import asyncio
from datetime import datetime, timezone
import html
import logging
import time
from typing import Any, Optional
from weakref import WeakKeyDictionary

from telegram.constants import ParseMode
from telegram.ext import Application

import config
from publisher import STYLE_LABELS, publish_anime_info
from scraper import (
    AnimeInfo,
    ScheduleEntry,
    fetch_anime_info,
    fetch_schedule_entries,
    find_schedule_for_anime,
)
from storage import SettingsStore, format_duration

logger = logging.getLogger(__name__)

_WATCH_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()
_WAKE_EVENTS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Event] = WeakKeyDictionary()


def _get_watch_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _WATCH_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _WATCH_LOCKS[loop] = lock
    return lock


def _get_wake_event() -> asyncio.Event:
    loop = asyncio.get_running_loop()
    ev = _WAKE_EVENTS.get(loop)
    if ev is None:
        ev = asyncio.Event()
        _WAKE_EVENTS[loop] = ev
    return ev


def wake_watcher() -> None:
    """Wakes the background watcher immediately when watchlist or delay changes."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    ev = _WAKE_EVENTS.get(loop)
    if ev is not None:
        ev.set()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def is_newer_episode(info: AnimeInfo, last_season: int, last_episode: int) -> bool:
    """Returns True when the fetched anime has a newer (season, episode) than last posted."""
    return (info.season, info.episode) > (int(last_season), int(last_episode))


def compute_next_wakeup_seconds(items: list[dict[str, Any]], now_ts: Optional[int] = None) -> int:
    """Calculates optimal sleep duration from pending delayed posts and AniHome airing schedules."""
    if not items:
        return 300

    now = int(now_ts if now_ts is not None else time.time())
    soonest: Optional[int] = None
    has_due_or_unscheduled = False

    for item in items:
        pending = item.get("pending_post")
        if isinstance(pending, dict) and pending.get("post_at") is not None:
            wait = max(1, int(pending["post_at"]) - now)
            soonest = wait if soonest is None else min(soonest, wait)
            continue

        last_ep = int(item.get("last_episode") or 0)
        sched_ep = item.get("scheduled_episode")
        next_airing = item.get("next_airing_at")

        if (
            next_airing is not None
            and sched_ep is not None
            and int(sched_ep) > last_ep
            and int(next_airing) > now
        ):
            wait = min(int(next_airing) - now, 900)
            soonest = wait if soonest is None else min(soonest, wait)
        else:
            has_due_or_unscheduled = True

    if has_due_or_unscheduled:
        fallback = config.SCHEDULE_POLL_FALLBACK_SECONDS
        return fallback if soonest is None else min(soonest, fallback)

    return max(5, soonest if soonest is not None else 300)


async def notify_owners(bot, message_html: str, reply_markup=None) -> None:
    for owner_id in config.OWNER_IDS:
        try:
            await bot.send_message(
                chat_id=owner_id,
                text=message_html,
                parse_mode=ParseMode.HTML,
                disable_web_page_preview=True,
                reply_markup=reply_markup,
            )
        except Exception as exc:
            logger.warning("Failed notifying owner %s: %s", owner_id, exc)


async def _publish_and_record(
    bot,
    store: SettingsStore,
    key: str,
    info: AnimeInfo,
    now_str: str,
    summary: dict[str, Any],
    notify_owner: bool,
) -> None:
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
            await notify_owners(bot, msg)
    else:
        err_text = "; ".join(errors) or "Unknown channel error"
        summary["errors"].append(f"{info.title}: {err_text}")


async def check_watchlist_once(
    bot,
    store: SettingsStore,
    notify_owner: bool = True,
    force_site_check: bool = False,
) -> dict[str, Any]:
    """Checks AniHome schedule & site pages, applying post_delay after detection."""
    async with _get_watch_lock():
        items = store.watched_anime
        summary: dict[str, Any] = {"checked": 0, "posted": [], "scheduled": [], "errors": []}
        if not items:
            return summary

        if not store.channel_ids:
            logger.warning("Watchlist check skipped: no CHANNEL_ID configured.")
            summary["errors"].append("No CHANNEL_ID configured.")
            return summary

        schedule_entries: list[ScheduleEntry] = []
        try:
            schedule_entries = await fetch_schedule_entries("hin")
        except Exception as exc:
            logger.warning("Could not fetch AniHome schedule: %s", exc)

        now_ts = int(time.time())
        now_str = _utc_now_iso()

        for item in items:
            key = str(item.get("key") or item.get("url") or "")
            url = str(item.get("url") or "")
            if not url:
                continue

            summary["checked"] += 1
            last_season = int(item.get("last_season") or 1)
            last_episode = int(item.get("last_episode") or 0)
            anilist_id = item.get("anilist_id")
            title_hint = str(item.get("title") or "")

            sched = find_schedule_for_anime(schedule_entries, anilist_id, title_hint, last_episode)
            next_airing_at = item.get("next_airing_at")
            scheduled_ep = item.get("scheduled_episode")
            if sched is not None and sched.episode > last_episode:
                next_airing_at = sched.airing_at
                scheduled_ep = sched.episode
                store.update_watch_item_fields(
                    key,
                    {
                        "next_airing_at": next_airing_at,
                        "scheduled_episode": scheduled_ep,
                    },
                )

            pending = item.get("pending_post")
            if isinstance(pending, dict) and pending.get("post_at") is not None:
                post_at = int(pending["post_at"])
                if now_ts >= post_at:
                    try:
                        info = await fetch_anime_info(url)
                        await _publish_and_record(bot, store, key, info, now_str, summary, notify_owner)
                    except Exception as exc:
                        logger.warning("Failed delayed auto-post for %s: %s", url, exc)
                        summary["errors"].append(f"{title_hint or key}: {exc}")
                    await asyncio.sleep(1.0)
                    continue

                remaining = max(1, post_at - now_ts)
                summary["scheduled"].append(
                    {
                        "title": title_hint or key,
                        "season": int(pending.get("season") or last_season),
                        "episode": int(pending.get("episode") or last_episode),
                        "remaining": remaining,
                    }
                )
                continue

            is_airing_due = (
                next_airing_at is None
                or scheduled_ep is None
                or int(scheduled_ep) <= last_episode
                or now_ts >= int(next_airing_at)
            )
            if not force_site_check and not is_airing_due:
                store.update_watch_item_fields(key, {"last_checked_at": now_str})
                continue

            try:
                info = await fetch_anime_info(url)
                extra_fields: dict[str, Any] = {"last_checked_at": now_str, "title": info.title}
                if info.anilist_id is not None:
                    extra_fields["anilist_id"] = info.anilist_id
                store.update_watch_item_fields(key, extra_fields)

                if is_newer_episode(info, last_season, last_episode):
                    delay = store.post_delay
                    if delay <= 0:
                        await _publish_and_record(bot, store, key, info, now_str, summary, notify_owner)
                    else:
                        post_at = now_ts + delay
                        store.update_watch_item_fields(
                            key,
                            {
                                "pending_post": {
                                    "season": info.season,
                                    "episode": info.episode,
                                    "detected_at": now_ts,
                                    "post_at": post_at,
                                }
                            },
                        )
                        summary["scheduled"].append(
                            {
                                "title": info.title,
                                "season": info.season,
                                "episode": info.episode,
                                "remaining": delay,
                            }
                        )
                        if notify_owner:
                            msg = (
                                "⏳ <b>New Episode Detected on AniHome!</b>\n"
                                f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
                                f"📺 <b>Episode:</b> S{info.season:02d}E{info.episode:02d}\n"
                                f"🕒 <b>Auto-Posting in:</b> <code>{format_duration(delay)}</code>"
                            )
                            await notify_owners(bot, msg)
            except Exception as exc:
                logger.warning("Watcher failed checking %s: %s", url, exc)
                summary["errors"].append(f"{title_hint or key}: {exc}")

            await asyncio.sleep(1.0)

        return summary


async def watch_loop(app: Application) -> None:
    """Schedule-aware background loop that wakes up for airing times and delayed posts."""
    store: SettingsStore = app.bot_data["store"]
    wake_event = _get_wake_event()
    logger.info("Schedule-aware episode watcher started (post_delay=%ds).", store.post_delay)
    try:
        await asyncio.sleep(10)
        while True:
            wake_event.clear()
            try:
                if store.watched_anime:
                    result = await check_watchlist_once(app.bot, store, notify_owner=True)
                    logger.info(
                        "Watch check finished: checked=%d posted=%d scheduled=%d errors=%d",
                        result["checked"],
                        len(result["posted"]),
                        len(result["scheduled"]),
                        len(result["errors"]),
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Unexpected error in watch_loop: %s", exc)

            sleep_secs = compute_next_wakeup_seconds(store.watched_anime)
            try:
                await asyncio.wait_for(wake_event.wait(), timeout=sleep_secs)
            except asyncio.TimeoutError:
                pass
    except asyncio.CancelledError:
        logger.info("Schedule-aware episode watcher stopped.")
