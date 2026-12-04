import html
from io import BytesIO
import logging
from typing import Optional
import uuid

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
from formatter import TEMPLATE_HELP, format_caption
from scraper import AnimeInfo, USER_AGENT, extract_anihome_url, extract_overrides, fetch_anime_info
from storage import SettingsStore

logger = logging.getLogger(__name__)

PENDING_POSTS: dict[str, dict[str, str]] = {}


def is_owner(update: Update) -> bool:
    """Allows access strictly to configured OWNER_ID(s)."""
    user = update.effective_user
    if user is None or not config.OWNER_IDS:
        return False
    return user.id in config.OWNER_IDS


async def _reject_if_not_owner(update: Update) -> bool:
    """Returns True if the update was rejected."""
    if is_owner(update):
        return False
    chat = update.effective_chat
    if chat and chat.type == "private" and update.effective_message:
        await update.effective_message.reply_text("⛔ Unauthorized. This bot is restricted to the owner.")
    elif update.callback_query:
        await update.callback_query.answer("⛔ Unauthorized.", show_alert=True)
    return True


async def _download_poster_bytes(poster_url: str) -> Optional[BytesIO]:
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


async def _send_poster_message(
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
        buf = await _download_poster_bytes(poster_url)
        if buf is not None:
            return await bot.send_photo(
                chat_id=chat_id,
                photo=buf,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        raise


async def _publish_to_channels(
    bot,
    store: SettingsStore,
    poster_url: str,
    caption: str,
    page_url: str,
    button_text: str,
) -> tuple[list[str], list[str]]:
    channels = store.channel_ids
    if not channels:
        raise ValueError("No target channel configured. Use /setchannel <channel_id> or set CHANNEL_ID.")

    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(text=button_text, url=page_url)]])
    posted: list[str] = []
    errors: list[str] = []

    for ch in channels:
        target: str | int = int(ch) if ch.lstrip("-").isdigit() else ch
        try:
            await _send_poster_message(bot, target, poster_url, caption, keyboard)
            posted.append(ch)
        except Exception as exc:
            logger.error("Failed posting to channel %s: %s", ch, exc)
            errors.append(f"{ch}: {exc}")

    return posted, errors


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    channels = ", ".join(store.channel_ids) if store.channel_ids else "Not configured"
    mode_label = "Auto-Post (Instant)" if store.auto_post else "Preview & Confirm"
    text = (
        "⚡ <b>AniHome Channel Poster Bot</b>\n\n"
        "Send any <b>anihome.org</b> anime page link and I will detect the "
        "<b>Title</b>, <b>Season</b>, <b>Episode</b>, and <b>Poster</b>, format your caption, "
        "add a <b>Watch Now</b> button, and post it to your channel.\n\n"
        f"📢 <b>Channel(s):</b> <code>{html.escape(channels)}</code>\n"
        f"🔘 <b>Button Text:</b> <code>{html.escape(store.button_text)}</code>\n"
        f"🔄 <b>Mode:</b> <code>{mode_label}</code>\n\n"
        "<b>Commands:</b>\n"
        "• /set <code>&lt;template&gt;</code> — Set custom HTML caption (or reply /set to a message)\n"
        "• /template — View current caption template & placeholders\n"
        "• /resettemplate — Reset caption to default\n"
        "• /setbutton <code>&lt;text&gt;</code> — Set inline button text\n"
        "• /setchannel <code>&lt;id&gt;</code> — Set target channel ID(s)\n"
        "• /mode — Toggle Auto-Post vs Preview mode\n"
        "• /preview <code>&lt;url&gt;</code> — Preview without posting immediately\n"
        "• /help — Show help & episode override tips"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    text = (
        "📖 <b>How to Use</b>\n\n"
        "1️⃣ Just paste any <code>anihome.org</code> anime link:\n"
        "<code>https://anime.anihome.org/hin/anime/...</code>\n\n"
        "2️⃣ <b>Optional Episode / Season Override:</b>\n"
        "By default the bot auto-detects the latest season and episode from AniHome. "
        "To post a specific episode or season, add a hint next to the link:\n"
        "• <code>&lt;url&gt; S02E05</code>\n"
        "• <code>&lt;url&gt; ep 5</code>\n"
        "• <code>&lt;url&gt;?season=2&amp;ep=5</code>\n\n"
        "3️⃣ <b>Custom Caption:</b>\n"
        "Use <code>/set</code> followed by your template, or reply <code>/set</code> to any formatted message.\n\n"
        f"{TEMPLATE_HELP}"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_template(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    escaped = html.escape(store.caption_template)
    await update.effective_message.reply_text(
        f"📋 <b>Current Caption Template:</b>\n<pre>{escaped}</pre>\n\n{TEMPLATE_HELP}",
        parse_mode=ParseMode.HTML,
    )


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    msg = update.effective_message
    new_template = ""

    if msg.reply_to_message:
        replied = msg.reply_to_message
        new_template = (replied.caption_html or replied.text_html or "").strip()
    elif msg.text:
        raw_html = msg.text_html or msg.text
        parts = raw_html.split(None, 1)
        if len(parts) > 1:
            new_template = parts[1].strip()

    if not new_template:
        await msg.reply_text(
            "Usage: Send <code>/set &lt;your caption template&gt;</code> or reply <code>/set</code> to a message.\n"
            "Send /template to see all available placeholders.",
            parse_mode=ParseMode.HTML,
        )
        return

    store.set_caption_template(new_template)
    await msg.reply_text(
        f"✅ Caption template updated!\n\n<pre>{html.escape(new_template)}</pre>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_reset_template(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    tpl = store.reset_caption_template()
    await update.effective_message.reply_text(
        f"🔄 Reset caption template to default:\n<pre>{html.escape(tpl)}</pre>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_set_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    text = " ".join(context.args).strip()
    if not text:
        await update.effective_message.reply_text(
            f"Current button text: <code>{html.escape(store.button_text)}</code>\n"
            "Usage: <code>/setbutton Watch Now</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    store.set_button_text(text)
    await update.effective_message.reply_text(
        f"✅ Button text updated to: <code>{html.escape(text)}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_set_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    raw = " ".join(context.args).strip()
    if not raw:
        current = ", ".join(store.channel_ids) if store.channel_ids else "Not set"
        await update.effective_message.reply_text(
            f"Current channel(s): <code>{html.escape(current)}</code>\n"
            "Usage: <code>/setchannel -1001234567890</code> (or multiple separated by spaces)",
            parse_mode=ParseMode.HTML,
        )
        return

    channels = [c.strip() for c in raw.replace(",", " ").split() if c.strip()]
    store.set_channel_ids(channels)
    await update.effective_message.reply_text(
        f"✅ Target channel(s) updated: <code>{html.escape(', '.join(channels))}</code>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    new_auto = store.toggle_auto_post()
    label = "Auto-Post (posts directly to channel)" if new_auto else "Preview & Confirm (asks before posting)"
    await update.effective_message.reply_text(
        f"🔄 Mode switched to: <b>{label}</b>",
        parse_mode=ParseMode.HTML,
    )


async def _handle_anime_request(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    raw_text: str,
    force_preview: bool = False,
) -> None:
    store: SettingsStore = context.bot_data["store"]
    msg = update.effective_message

    url = extract_anihome_url(raw_text)
    if not url:
        await msg.reply_text("❌ Please provide a valid <code>anihome.org</code> anime link.", parse_mode=ParseMode.HTML)
        return

    status_msg = await msg.reply_text("🔍 Fetching anime details from AniHome...")

    try:
        season_ov, ep_ov = extract_overrides(raw_text, url)
        info: AnimeInfo = await fetch_anime_info(url, season_override=season_ov, episode_override=ep_ov)
        caption = format_caption(store.caption_template, info)
    except Exception as exc:
        logger.exception("Failed fetching anime info for %s", url)
        await status_msg.edit_text(f"❌ Failed to fetch anime details: {exc}")
        return

    button_text = store.button_text

    if force_preview or not store.auto_post:
        token = uuid.uuid4().hex[:10]
        PENDING_POSTS[token] = {
            "poster_url": info.poster_url,
            "caption": caption,
            "page_url": info.page_url,
            "button_text": button_text,
            "title": info.title,
        }
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(text=button_text, url=info.page_url)],
                [
                    InlineKeyboardButton(text="✅ Post to Channel", callback_data=f"post:{token}"),
                    InlineKeyboardButton(text="❌ Cancel", callback_data=f"cancel:{token}"),
                ],
            ]
        )
        try:
            await _send_poster_message(
                context.bot,
                update.effective_chat.id,
                info.poster_url,
                caption,
                keyboard,
            )
            await status_msg.delete()
        except Exception as exc:
            await status_msg.edit_text(f"❌ Failed to render preview: {exc}")
        return

    try:
        posted, errors = await _publish_to_channels(
            context.bot,
            store,
            info.poster_url,
            caption,
            info.page_url,
            button_text,
        )
    except Exception as exc:
        await status_msg.edit_text(f"❌ {exc}")
        return

    summary = (
        f"✅ <b>Posted!</b>\n"
        f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
        f"📺 <b>Detected:</b> Season {info.season:02d} | Episode {info.episode:02d}\n"
        f"📢 <b>Channels:</b> <code>{html.escape(', '.join(posted) or 'None')}</code>"
    )
    if errors:
        summary += f"\n\n⚠️ <b>Errors:</b>\n<code>{html.escape('; '.join(errors))}</code>"

    await status_msg.edit_text(summary, parse_mode=ParseMode.HTML)


async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    raw_text = " ".join(context.args).strip()
    await _handle_anime_request(update, context, raw_text, force_preview=False)


async def cmd_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    raw_text = " ".join(context.args).strip()
    await _handle_anime_request(update, context, raw_text, force_preview=True)


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    msg = update.effective_message
    text = (msg.text or msg.caption or "").strip()
    if extract_anihome_url(text):
        await _handle_anime_request(update, context, text, force_preview=False)


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    if ":" not in data:
        return
    action, token = data.split(":", 1)
    payload = PENDING_POSTS.pop(token, None)

    if action == "cancel":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text("❌ Post cancelled.")
        return

    if action == "post":
        if not payload:
            await query.message.reply_text("⚠️ This preview has expired. Please send the link again.")
            return
        store: SettingsStore = context.bot_data["store"]
        try:
            posted, errors = await _publish_to_channels(
                context.bot,
                store,
                payload["poster_url"],
                payload["caption"],
                payload["page_url"],
                payload["button_text"],
            )
            await query.edit_message_reply_markup(
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton(text=payload["button_text"], url=payload["page_url"])]]
                )
            )
            msg = f"✅ Posted <b>{html.escape(payload['title'])}</b> to <code>{html.escape(', '.join(posted))}</code>"
            if errors:
                msg += f"\n⚠️ Errors: <code>{html.escape('; '.join(errors))}</code>"
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML)
        except Exception as exc:
            await query.message.reply_text(f"❌ Failed posting: {exc}")


def build_application(store: SettingsStore) -> Application:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Please set BOT_TOKEN in your environment variables.")
    if not config.OWNER_IDS:
        raise RuntimeError("OWNER_ID is missing. Please set OWNER_ID so only you can use the bot.")

    app = Application.builder().token(config.BOT_TOKEN).build()
    app.bot_data["store"] = store

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("template", cmd_template))
    app.add_handler(CommandHandler("set", cmd_set))
    app.add_handler(CommandHandler("resettemplate", cmd_reset_template))
    app.add_handler(CommandHandler("setbutton", cmd_set_button))
    app.add_handler(CommandHandler("setchannel", cmd_set_channel))
    app.add_handler(CommandHandler("mode", cmd_mode))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CommandHandler("preview", cmd_preview))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            handle_text_message,
        )
    )

    return app
