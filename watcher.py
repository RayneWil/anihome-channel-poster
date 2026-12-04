import asyncio
from datetime import datetime, timezone
import html
import logging
from typing import Any
from weakref import WeakKeyDictionary

from telegram.constants import ParseMode
from telegram.ext import Application

import config
from publisher import STYLE_LABELS, publish_anime_info
from scraper import AnimeInfo, fetch_anime_info
from storage import SettingsStore

logger = logging.getLogger(__name__)

_WATCH_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_watch_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _WATCH_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _WATCH_LOCKS[loop] = lock
    return lock


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def is_newer_episode(info: AnimeInfo, last_season: int, last_episode: int) -> bool:
    """Returns True when the fetched anime has a newer (season, episode) than last posted."""
    return (info.season, info.episode) > (int(last_season), int(last_episode))


async def _notify_owners(bot, message_html: str) -> None:
    for owner_id in config.OWNER_IDS:
        try:
            await bot.send_message(
                chat_id=owner_id,
                text=message_html,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
            )
        except Exception as exc:
            logger.warning("Failed notifying owner %s: %s", owner_id, exc)


async def check_watchlist_once(
    bot,
    store: SettingsStore,
    notify_owner: bool = True,
) -> dict[str, Any]:
    """Checks all watched anime for new episodes and auto-posts updates to channels."""
    async with _get_watch_lock():
        items = store.watched_anime
        summary: dict[str, Any] = {"checked": 0, "posted": [], "errors": []}
        if not items:
            return summary

        if not store.channel_ids:
            logger.warning("Watchlist check skipped: no CHANNEL_ID configured.")
            summary["errors"].append("No CHANNEL_ID configured.")
            return summary

        for item in items:
            key = str(item.get("key") or item.get("url") or "")
            url = str(item.get("url") or "")
            if not url:
                continue

            summary["checked"] += 1
            now_str = _utc_now_iso()
            last_season = int(item.get("last_season") or 1)
            last_episode = int(item.get("last_episode") or 0)

            try:
                info = await fetch_anime_info(url)
                if is_newer_episode(info, last_season, last_episode):
                    posted_channels, errors, style = await publish_anime_info(bot, store, info)
                    if posted_channels:
                        store.update_watch_progress(
                            key=key,
                            season=info.season,
                            episode=info.episode,
                            title=info.title,
                            checked_at=now_str,
                            posted_at=now_str,
                        )
                        summary["posted"].append(
                            {
                                "title": info.title,
                                "season": info.season,
                                "episode": info.episode,
                                "channels": posted_channels,
                                "style": style,
                            }
                        )
                        if notify_owner:
                            color_name = STYLE_LABELS.get(style, style)
                            msg = (
                                "🤖 <b>Auto-Posted New Episode!</b>\n"
                                f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
                                f"📺 <b>Episode:</b> S{info.season:02d}E{info.episode:02d}\n"
                                f"🎨 <b>Button Color:</b> {html.escape(color_name)}\n"
                                f"📢 <b>Channels:</b> <code>{html.escape(', '.join(posted_channels))}</code>"
                            )
                            if errors:
                                msg += f"\n⚠️ <b>Partial Errors:</b> <code>{html.escape('; '.join(errors))}</code>"
                            await _notify_owners(bot, msg)
                    else:
                        err_text = "; ".join(errors) or "Unknown channel error"
                        summary["errors"].append(f"{item.get('title', key)}: {err_text}")
                else:
                    store.update_watch_progress(
                        key=key,
                        season=last_season,
                        episode=last_episode,
                        title=info.title,
                        checked_at=now_str,
                    )
            except Exception as exc:
                logger.warning("Watcher failed checking %s: %s", url, exc)
                summary["errors"].append(f"{item.get('title', key)}: {exc}")

            await asyncio.sleep(1.5)

        return summary


async def watch_loop(app: Application) -> None:
    """Periodic background loop that polls AniHome for new episodes."""
    store: SettingsStore = app.bot_data["store"]
    logger.info("Auto-post episode watcher started (interval=%ds).", store.watch_interval)
    try:
        await asyncio.sleep(15)
        while True:
            try:
                if store.watched_anime:
                    result = await check_watchlist_once(app.bot, store, notify_owner=True)
                    logger.info(
                        "Watch check finished: checked=%d posted=%d errors=%d",
                        result["checked"],
                        len(result["posted"]),
                        len(result["errors"]),
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Unexpected error in watch_loop: %s", exc)

            await asyncio.sleep(store.watch_interval)
    except asyncio.CancelledError:
        logger.info("Auto-post episode watcher stopped.")
