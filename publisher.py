from io import BytesIO
import logging
from typing import Optional

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message
from telegram.constants import ParseMode
from telegram.error import TelegramError

from formatter import format_caption
from scraper import AnimeInfo, USER_AGENT
from storage import SettingsStore

logger = logging.getLogger(__name__)

STYLE_LABELS: dict[str, str] = {
    "primary": "Blue",
    "success": "Green",
    "danger": "Red",
}


async def download_poster_bytes(poster_url: str) -> Optional[BytesIO]:
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(20.0),
            follow_redirects=True,
            headers={"User-Agent": USER_AGENT},
        ) as client:
            resp = await client.get(poster_url)
            resp.raise_for_status()
            buf = BytesIO(resp.content)
            buf.name = "poster.jpg"
            return buf
    except Exception as exc:
        logger.warning("Failed downloading poster fallback from %s: %s", poster_url, exc)
        return None


def build_watch_keyboard(button_text: str, page_url: str, style: Optional[str]) -> InlineKeyboardMarkup:
    btn = (
        InlineKeyboardButton(text=button_text, url=page_url, style=style)
        if style
        else InlineKeyboardButton(text=button_text, url=page_url)
    )
    return InlineKeyboardMarkup([[btn]])


async def send_poster_message(
    bot,
    chat_id: str | int,
    poster_url: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup,
) -> Message:
    """Sends photo with URL first, falling back to direct bytes upload if Telegram fetch fails."""
    if not poster_url:
        return await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=False,
        )

    try:
        return await bot.send_photo(
            chat_id=chat_id,
            photo=poster_url,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
        )
    except TelegramError as exc:
        logger.warning("Telegram rejected remote poster URL (%s); trying byte upload fallback.", exc)
        buf = await download_poster_bytes(poster_url)
        if buf is not None:
            return await bot.send_photo(
                chat_id=chat_id,
                photo=buf,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        raise


async def publish_to_channels(
    bot,
    store: SettingsStore,
    poster_url: str,
    caption: str,
    page_url: str,
    button_text: str,
) -> tuple[list[str], list[str], str]:
    """Publishes a formatted poster card with a rotating colored Watch Now button."""
    channels = store.channel_ids
    if not channels:
        raise ValueError("No target channel configured. Use /setchannel <channel_id> or set CHANNEL_ID.")

    style = store.next_button_style()
    keyboard = build_watch_keyboard(button_text, page_url, style)
    posted: list[str] = []
    errors: list[str] = []

    for ch in channels:
        target: str | int = int(ch) if ch.lstrip("-").isdigit() else ch
        try:
            try:
                await send_poster_message(bot, target, poster_url, caption, keyboard)
            except TelegramError as exc:
                if "style" in str(exc).lower():
                    logger.warning("Telegram rejected button style '%s'; retrying default style.", style)
                    fallback_kb = build_watch_keyboard(button_text, page_url, None)
                    await send_poster_message(bot, target, poster_url, caption, fallback_kb)
                else:
                    raise
            posted.append(ch)
        except Exception as exc:
            logger.error("Failed posting to channel %s: %s", ch, exc)
            errors.append(f"{ch}: {exc}")

    return posted, errors, style


async def publish_anime_info(
    bot,
    store: SettingsStore,
    info: AnimeInfo,
) -> tuple[list[str], list[str], str]:
    """Formats caption from AnimeInfo and publishes to all configured channels."""
    caption = format_caption(store.caption_template, info)
    return await publish_to_channels(
        bot=bot,
        store=store,
        poster_url=info.poster_url,
        caption=caption,
        page_url=info.page_url,
        button_text=store.button_text,
    )
