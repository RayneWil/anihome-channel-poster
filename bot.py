import asyncio
import html
import logging
import uuid

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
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
from publisher import (
    STYLE_LABELS,
    build_watch_keyboard,
    publish_anime_info,
    publish_to_channels,
    send_poster_message,
)
from scraper import (
    AnimeInfo,
    extract_anihome_url,
    extract_overrides,
    fetch_anime_info,
    parse_anihome_path,
)
from storage import SettingsStore
from watcher import _utc_now_iso, check_watchlist_once, watch_loop

logger = logging.getLogger(__name__)

PENDING_POSTS: dict[str, dict[str, str]] = {}
PENDING_WATCH_POSTS: dict[str, AnimeInfo] = {}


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


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    channels = ", ".join(store.channel_ids) if store.channel_ids else "Not configured"
    mode_label = "Auto-Post (Instant)" if store.auto_post else "Preview & Confirm"
    next_color = STYLE_LABELS.get(store.peek_button_style(), "Blue")
    watch_count = len(store.watched_anime)
    text = (
        "⚡ <b>AniHome Channel Poster Bot</b>\n\n"
        "Send any <b>anihome.org</b> anime page link to post it right away, or use "
        "<b>/watch &lt;url&gt;</b> to automatically post whenever a new episode arrives!\n\n"
        f"📢 <b>Channel(s):</b> <code>{html.escape(channels)}</code>\n"
        f"🔘 <b>Button Text:</b> <code>{html.escape(store.button_text)}</code> (Next color: <b>{next_color}</b>)\n"
        f"🔄 <b>Post Mode:</b> <code>{mode_label}</code>\n"
        f"👀 <b>Auto-Watchlist:</b> <code>{watch_count}</code> anime (every <code>{store.watch_interval}s</code>)\n\n"
        "<b>Auto-Post Watcher Commands:</b>\n"
        "• /watch <code>&lt;url&gt;</code> — Watch anime &amp; auto-post new episodes\n"
        "• /watchlist — View all watched anime\n"
        "• /unwatch <code>&lt;number|name&gt;</code> — Stop watching an anime\n"
        "• /checknow — Check all watched anime right now\n"
        "• /interval <code>&lt;seconds&gt;</code> — Change check interval (min 60s)\n\n"
        "<b>Caption &amp; Channel Commands:</b>\n"
        "• /set <code>&lt;template&gt;</code> — Set custom HTML caption (or reply /set to a message)\n"
        "• /template — View current caption template &amp; placeholders\n"
        "• /resettemplate — Reset caption to default\n"
        "• /setbutton <code>&lt;text&gt;</code> — Set inline button text\n"
        "• /setchannel <code>&lt;id&gt;</code> — Set target channel ID(s)\n"
        "• /mode — Toggle Auto-Post vs Preview mode\n"
        "• /preview <code>&lt;url&gt;</code> — Preview without posting immediately\n"
        "• /help — Show help &amp; episode override tips"
    )
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    text = (
        "📖 <b>How to Use</b>\n\n"
        "1️⃣ <b>Instant Post:</b> Paste any <code>anihome.org</code> anime link:\n"
        "<code>https://anime.anihome.org/hin/anime/...</code>\n\n"
        "2️⃣ <b>Auto-Post New Episodes:</b>\n"
        "Send <code>/watch &lt;url&gt;</code> — whenever a new episode comes on AniHome, "
        "the bot automatically posts it to your channel with your caption and a rotating colored button.\n\n"
        "3️⃣ <b>Optional Episode / Season Override:</b>\n"
        "• <code>&lt;url&gt; S02E05</code>\n"
        "• <code>&lt;url&gt; ep 5</code>\n"
        "• <code>&lt;url&gt;?season=2&amp;ep=5</code>\n\n"
        "4️⃣ <b>Custom Caption:</b>\n"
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
            "Button color rotates automatically on every post (Blue → Green → Red).\n"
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


async def cmd_watch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    msg = update.effective_message
    raw_text = " ".join(context.args).strip()
    url = extract_anihome_url(raw_text)
    if not url:
        await msg.reply_text(
            "Usage: <code>/watch https://anime.anihome.org/hin/anime/...</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    status_msg = await msg.reply_text("🔍 Adding anime to Auto-Post Watchlist...")
    try:
        info = await fetch_anime_info(url)
    except Exception as exc:
        logger.exception("Failed adding watch item %s", url)
        await status_msg.edit_text(f"❌ Failed to fetch anime details: {exc}")
        return

    lang, slug, _ = parse_anihome_path(url)
    key = f"{lang}:{slug}"
    now_str = _utc_now_iso()
    is_new = store.upsert_watch_item(
        {
            "key": key,
            "url": url,
            "title": info.title,
            "last_season": info.season,
            "last_episode": info.episode,
            "added_at": now_str,
            "last_checked_at": now_str,
        }
    )

    token = uuid.uuid4().hex[:10]
    PENDING_WATCH_POSTS[token] = info

    action_text = "Added to Auto-Post Watchlist!" if is_new else "Updated in Auto-Post Watchlist!"
    text = (
        f"👀 <b>{action_text}</b>\n"
        f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
        f"📺 <b>Current Baseline:</b> S{info.season:02d}E{info.episode:02d}\n"
        f"⏱ <b>Check Interval:</b> Every <code>{store.watch_interval}s</code>\n\n"
        f"Whenever Episode {info.episode + 1}+ appears on AniHome, I will automatically post it to your channel."
    )
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton(text="📤 Post Current Ep Now", callback_data=f"watchpost:{token}")]]
    )
    await status_msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    items = store.watched_anime
    if not items:
        await update.effective_message.reply_text(
            "📭 Your Auto-Post Watchlist is empty.\n"
            "Add one with <code>/watch &lt;anihome_url&gt;</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    lines = [f"👀 <b>Auto-Post Watchlist ({len(items)})</b> · Check every <code>{store.watch_interval}s</code>\n"]
    for idx, item in enumerate(items, start=1):
        title = html.escape(str(item.get("title") or item.get("key") or "Anime"))
        season = int(item.get("last_season") or 1)
        ep = int(item.get("last_episode") or 0)
        checked = html.escape(str(item.get("last_checked_at") or "Never"))
        lines.append(f"{idx}. <b>{title}</b> — <code>S{season:02d}E{ep:02d}</code> (checked: {checked})")

    lines.append("\nRemove: <code>/unwatch &lt;number or name&gt;</code> · Check now: /checknow")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_unwatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    ident = " ".join(context.args).strip()
    if not ident:
        await update.effective_message.reply_text(
            "Usage: <code>/unwatch &lt;number or anime name&gt;</code>\nSee numbers with /watchlist.",
            parse_mode=ParseMode.HTML,
        )
        return

    removed = store.remove_watch_item(ident)
    if not removed:
        await update.effective_message.reply_text("❌ No matching anime found in your watchlist.")
        return

    await update.effective_message.reply_text(
        f"🗑 Removed <b>{html.escape(str(removed.get('title') or removed.get('key')))}</b> from watchlist.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_checknow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    if not store.watched_anime:
        await update.effective_message.reply_text("📭 Watchlist is empty. Use /watch <url> first.")
        return

    status_msg = await update.effective_message.reply_text("🔄 Checking all watched anime for new episodes...")
    result = await check_watchlist_once(context.bot, store, notify_owner=False)

    lines = [
        "✅ <b>Watchlist Check Complete</b>",
        f"🔍 <b>Checked:</b> {result['checked']}",
        f"📤 <b>New Episodes Posted:</b> {len(result['posted'])}",
    ]
    for post in result["posted"]:
        color_name = STYLE_LABELS.get(post["style"], post["style"])
        lines.append(
            f"  • <b>{html.escape(post['title'])}</b> — S{post['season']:02d}E{post['episode']:02d} ({color_name} button)"
        )
    if result["errors"]:
        lines.append(f"⚠️ <b>Errors:</b> <code>{html.escape('; '.join(result['errors']))}</code>")

    await status_msg.edit_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_interval(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    store: SettingsStore = context.bot_data["store"]
    raw = " ".join(context.args).strip()
    if not raw or not raw.isdigit():
        await update.effective_message.reply_text(
            f"Current check interval: <code>{store.watch_interval}s</code>\n"
            "Usage: <code>/interval 300</code> (minimum 60 seconds)",
            parse_mode=ParseMode.HTML,
        )
        return

    updated = store.set_watch_interval(int(raw))
    await update.effective_message.reply_text(
        f"✅ Auto-post check interval updated to <code>{updated}s</code>.",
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
        upcoming_style = store.peek_button_style()
        keyboard = InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(text=button_text, url=info.page_url, style=upcoming_style)],
                [
                    InlineKeyboardButton(text="✅ Post to Channel", callback_data=f"post:{token}"),
                    InlineKeyboardButton(text="❌ Cancel", callback_data=f"cancel:{token}"),
                ],
            ]
        )
        try:
            await send_poster_message(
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
        posted, errors, style = await publish_to_channels(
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

    color_name = STYLE_LABELS.get(style, style)
    summary = (
        f"✅ <b>Posted!</b>\n"
        f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
        f"📺 <b>Detected:</b> Season {info.season:02d} | Episode {info.episode:02d}\n"
        f"🎨 <b>Button Color:</b> {html.escape(color_name)}\n"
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

    if action == "watchpost":
        info = PENDING_WATCH_POSTS.pop(token, None)
        if not info:
            await query.message.reply_text("⚠️ Request expired. Send the link directly to post.")
            return
        store: SettingsStore = context.bot_data["store"]
        try:
            posted, errors, style = await publish_anime_info(context.bot, store, info)
            await query.edit_message_reply_markup(reply_markup=None)
            color_name = STYLE_LABELS.get(style, style)
            msg = (
                f"✅ Posted <b>{html.escape(info.title)}</b> (S{info.season:02d}E{info.episode:02d}, "
                f"{color_name} button) to <code>{html.escape(', '.join(posted))}</code>"
            )
            if errors:
                msg += f"\n⚠️ Errors: <code>{html.escape('; '.join(errors))}</code>"
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML)
        except Exception as exc:
            await query.message.reply_text(f"❌ Failed posting: {exc}")
        return

    payload = PENDING_POSTS.pop(token, None)

    if action == "cancel":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text("❌ Post cancelled.")
        return

    if action == "post":
        if not payload:
            await query.message.reply_text("⚠️ This preview has expired. Please send the link again.")
            return
        store = context.bot_data["store"]
        try:
            posted, errors, style = await publish_to_channels(
                context.bot,
                store,
                payload["poster_url"],
                payload["caption"],
                payload["page_url"],
                payload["button_text"],
            )
            await query.edit_message_reply_markup(
                reply_markup=build_watch_keyboard(payload["button_text"], payload["page_url"], style)
            )
            color_name = STYLE_LABELS.get(style, style)
            msg = (
                f"✅ Posted <b>{html.escape(payload['title'])}</b> ({color_name} button) "
                f"to <code>{html.escape(', '.join(posted))}</code>"
            )
            if errors:
                msg += f"\n⚠️ Errors: <code>{html.escape('; '.join(errors))}</code>"
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML)
        except Exception as exc:
            await query.message.reply_text(f"❌ Failed posting: {exc}")


async def _on_startup(app: Application) -> None:
    app.bot_data["watch_task"] = asyncio.create_task(watch_loop(app))


async def _on_shutdown(app: Application) -> None:
    task = app.bot_data.get("watch_task")
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def build_application(store: SettingsStore) -> Application:
    if not config.BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is missing. Please set BOT_TOKEN in your environment variables.")
    if not config.OWNER_IDS:
        raise RuntimeError("OWNER_ID is missing. Please set OWNER_ID so only you can use the bot.")

    app = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .post_init(_on_startup)
        .post_shutdown(_on_shutdown)
        .build()
    )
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
    app.add_handler(CommandHandler(["watch", "autoadd"], cmd_watch))
    app.add_handler(CommandHandler(["watchlist", "watching"], cmd_watchlist))
    app.add_handler(CommandHandler(["unwatch", "remove"], cmd_unwatch))
    app.add_handler(CommandHandler("checknow", cmd_checknow))
    app.add_handler(CommandHandler("interval", cmd_interval))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            handle_text_message,
        )
    )

    return app
