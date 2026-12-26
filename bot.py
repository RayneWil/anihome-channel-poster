import asyncio
import html
import logging
import time
from typing import Optional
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
    auto_detect_api_base,
    extract_anihome_url,
    extract_overrides,
    fetch_anime_info,
    fetch_schedule_entries,
    find_schedule_for_anime,
    get_api_base,
    parse_anihome_path,
    set_runtime_api_base,
    test_api_base,
)
from storage import SettingsStore, format_duration, parse_duration_seconds
from watcher import _utc_now_iso, check_watchlist_once, notify_owners, wake_watcher, watch_loop

logger = logging.getLogger(__name__)

PENDING_POSTS: dict[str, dict[str, str]] = {}
PENDING_WATCH_POSTS: dict[str, AnimeInfo] = {}

DELAY_PRESETS_ROW1: tuple[tuple[str, int], ...] = (
    ("⚡ Instant", 0),
    ("1m", 60),
    ("5m", 300),
    ("10m", 600),
)
DELAY_PRESETS_ROW2: tuple[tuple[str, int], ...] = (
    ("15m", 900),
    ("30m", 1800),
    ("1h", 3600),
)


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


def _clear_pending_action(context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.user_data is not None:
        context.user_data.pop("pending_action", None)


def build_main_menu_text(store: SettingsStore) -> str:
    channels = ", ".join(store.channel_ids) if store.channel_ids else "Not configured"
    mode_label = "Auto-Post (Instant)" if store.auto_post else "Preview & Confirm"
    next_color = STYLE_LABELS.get(store.peek_button_style(), "Blue")
    watch_count = len(store.watched_anime)
    delay_label = format_duration(store.post_delay)
    active_api = get_api_base()
    return (
        "⚡ <b>AniHome Channel Poster Bot</b>\n\n"
        "Use the buttons below to manage everything without typing commands, "
        "or paste any <b>anihome.org</b> link directly anytime.\n\n"
        f"📢 <b>Channel(s):</b> <code>{html.escape(channels)}</code>\n"
        f"🔘 <b>Button:</b> <code>{html.escape(store.button_text)}</code> (Next color: <b>{next_color}</b>)\n"
        f"🔄 <b>Post Mode:</b> <code>{mode_label}</code>\n"
        f"👀 <b>Watchlist:</b> <code>{watch_count}</code> anime (schedule-synced)\n"
        f"⏱ <b>Post Delay:</b> <code>{html.escape(delay_label)}</code> after episode detected\n"
        f"🌐 <b>Render URL:</b> <code>{html.escape(active_api)}</code>"
    )


def build_main_menu_keyboard(store: SettingsStore) -> InlineKeyboardMarkup:
    mode_btn_label = "⚙️ Mode: Auto-Post" if store.auto_post else "⚙️ Mode: Preview"
    watch_count = len(store.watched_anime)
    delay_label = format_duration(store.post_delay)
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📤 Post Anime Link", callback_data="menu:post", style="primary"),
                InlineKeyboardButton("👀 Watch New Anime", callback_data="menu:watch", style="success"),
            ],
            [
                InlineKeyboardButton(f"📋 Watchlist ({watch_count})", callback_data="menu:watchlist"),
                InlineKeyboardButton("🔄 Check Now", callback_data="menu:checknow"),
            ],
            [
                InlineKeyboardButton("📝 Set Caption", callback_data="menu:setcaption"),
                InlineKeyboardButton("👁 View Template", callback_data="menu:template"),
            ],
            [
                InlineKeyboardButton("🔘 Button Text", callback_data="menu:setbutton"),
                InlineKeyboardButton("📢 Channel ID", callback_data="menu:setchannel"),
            ],
            [
                InlineKeyboardButton(mode_btn_label, callback_data="menu:togglemode"),
                InlineKeyboardButton(f"⏱ Post Delay ({delay_label})", callback_data="menu:setdelay"),
            ],
            [
                InlineKeyboardButton("🌐 Render URL", callback_data="menu:setapi"),
                InlineKeyboardButton("❓ Help & Placeholders", callback_data="menu:help"),
            ],
        ]
    )


def _back_home_keyboard(extra_rows: Optional[list[list[InlineKeyboardButton]]] = None) -> InlineKeyboardMarkup:
    rows = list(extra_rows) if extra_rows else []
    rows.append([InlineKeyboardButton("⬅️ Main Menu", callback_data="menu:home")])
    return InlineKeyboardMarkup(rows)


def _build_delay_keyboard() -> InlineKeyboardMarkup:
    row1 = [InlineKeyboardButton(label, callback_data=f"delay:{secs}") for label, secs in DELAY_PRESETS_ROW1]
    row2 = [InlineKeyboardButton(label, callback_data=f"delay:{secs}") for label, secs in DELAY_PRESETS_ROW2]
    row3 = [InlineKeyboardButton("✏️ Custom Time", callback_data="menu:customdelay", style="primary")]
    return _back_home_keyboard([row1, row2, row3])


def _describe_watch_status(item: dict, now_ts: int) -> str:
    pending = item.get("pending_post")
    if isinstance(pending, dict) and pending.get("post_at") is not None:
        rem = max(0, int(pending["post_at"]) - now_ts)
        ep = int(pending.get("episode") or item.get("last_episode") or 0)
        return f"⏳ Ep {ep:02d} detected → posting in <b>{format_duration(rem)}</b>"

    last_ep = int(item.get("last_episode") or 0)
    sched_ep = item.get("scheduled_episode")
    next_air = item.get("next_airing_at")
    if next_air is not None and sched_ep is not None and int(sched_ep) > last_ep:
        rem = int(next_air) - now_ts
        if rem > 0:
            return f"🗓 Ep {int(sched_ep):02d} airs in <b>{format_duration(rem)}</b>"
        return f"🔍 Ep {int(sched_ep):02d} due — checking site"

    return "🔍 Monitoring site"


def _build_watchlist_view(store: SettingsStore) -> tuple[str, InlineKeyboardMarkup]:
    items = store.watched_anime
    if not items:
        text = (
            "📭 <b>Auto-Post Watchlist is Empty</b>\n\n"
            "Tap <b>👀 Watch New Anime</b> below and send an <code>anihome.org</code> link "
            "to automatically track its AniHome schedule and post new episodes."
        )
        kb = _back_home_keyboard(
            [[InlineKeyboardButton("👀 Watch New Anime", callback_data="menu:watch", style="success")]]
        )
        return text, kb

    now_ts = int(time.time())
    delay_label = format_duration(store.post_delay)
    lines = [
        f"👀 <b>Auto-Post Watchlist ({len(items)})</b> · Post Delay: <code>{html.escape(delay_label)}</code>\n"
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for idx, item in enumerate(items, start=1):
        raw_title = str(item.get("title") or item.get("key") or "Anime")
        season = int(item.get("last_season") or 1)
        ep = int(item.get("last_episode") or 0)
        status_line = _describe_watch_status(item, now_ts)
        lines.append(f"{idx}. <b>{html.escape(raw_title)}</b> (<code>S{season:02d}E{ep:02d}</code>)\n   {status_line}")
        short_name = raw_title if len(raw_title) <= 22 else raw_title[:20] + "…"
        rows.append(
            [InlineKeyboardButton(f"🗑 Remove #{idx}: {short_name}", callback_data=f"unwatch:{idx}", style="danger")]
        )

    rows.append(
        [
            InlineKeyboardButton("👀 Add Anime", callback_data="menu:watch", style="success"),
            InlineKeyboardButton("🔄 Check Now", callback_data="menu:checknow", style="primary"),
        ]
    )
    return "\n".join(lines), _back_home_keyboard(rows)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    await update.effective_message.reply_text(
        build_main_menu_text(store),
        parse_mode=ParseMode.HTML,
        reply_markup=build_main_menu_keyboard(store),
    )


def _help_text() -> str:
    return (
        "📖 <b>How to Use</b>\n\n"
        "1️⃣ <b>Instant Post:</b> Tap <b>📤 Post Anime Link</b> or paste any <code>anihome.org</code> link:\n"
        "<code>https://anime.anihome.org/hin/anime/...</code>\n\n"
        "2️⃣ <b>Schedule-Aware Auto-Post:</b>\n"
        "Tap <b>👀 Watch New Anime</b> — the bot reads AniHome's airing schedule for when the next episode arrives. "
        "Once detected live on AniHome, it waits your configured <b>Post Delay</b> (e.g. <code>5m</code>, <code>30m</code>, "
        "or <code>0s</code>) and auto-posts to your channel with a rotating colored button.\n\n"
        "3️⃣ <b>Optional Episode / Season Override:</b>\n"
        "• <code>&lt;url&gt; S02E05</code> · <code>&lt;url&gt; ep 5</code> · <code>&lt;url&gt;?season=2&amp;ep=5</code>\n\n"
        f"{TEMPLATE_HELP}"
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    await update.effective_message.reply_text(
        _help_text(),
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def cmd_template(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    escaped = html.escape(store.caption_template)
    kb = _back_home_keyboard(
        [
            [
                InlineKeyboardButton("📝 Change Caption", callback_data="menu:setcaption", style="primary"),
                InlineKeyboardButton("🔄 Reset Default", callback_data="menu:resetcaption"),
            ]
        ]
    )
    await update.effective_message.reply_text(
        f"📋 <b>Current Caption Template:</b>\n<pre>{escaped}</pre>\n\n{TEMPLATE_HELP}",
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
    )


async def cmd_set(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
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
        if context.user_data is not None:
            context.user_data["pending_action"] = "setcaption"
        kb = _back_home_keyboard([[InlineKeyboardButton("🔄 Reset Default", callback_data="menu:resetcaption")]])
        await msg.reply_text(
            "📝 Send your new HTML caption template now (or reply <code>/set</code> to any formatted message).",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    store.set_caption_template(new_template)
    await msg.reply_text(
        f"✅ Caption template updated!\n\n<pre>{html.escape(new_template)}</pre>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def cmd_reset_template(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    tpl = store.reset_caption_template()
    await update.effective_message.reply_text(
        f"🔄 Reset caption template to default:\n<pre>{html.escape(tpl)}</pre>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def cmd_set_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    text = " ".join(context.args).strip()
    if not text:
        if context.user_data is not None:
            context.user_data["pending_action"] = "setbutton"
        await update.effective_message.reply_text(
            f"Current button text: <code>{html.escape(store.button_text)}</code>\n"
            "Send the new button text now (button color rotates automatically on every post: Blue → Green → Red).",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return
    store.set_button_text(text)
    await update.effective_message.reply_text(
        f"✅ Button text updated to: <code>{html.escape(text)}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


def _build_api_menu_view(store: SettingsStore) -> tuple[str, InlineKeyboardMarkup]:
    active_url = get_api_base()
    text = (
        "🌐 <b>AniHome Render Backend URL</b>\n\n"
        f"Current: <code>{html.escape(active_url)}</code>\n\n"
        "Use the buttons below to update, auto-detect, test, or reset the backend URL:"
    )
    kb = _back_home_keyboard(
        [
            [
                InlineKeyboardButton("✏️ Change URL", callback_data="menu:changeapi", style="primary"),
                InlineKeyboardButton("🔍 Auto-Detect", callback_data="menu:autodetectapi", style="success"),
            ],
            [
                InlineKeyboardButton("🩺 Test Render", callback_data="menu:testapi"),
                InlineKeyboardButton("🔄 Reset Default", callback_data="menu:resetapi"),
            ],
        ]
    )
    return text, kb


async def cmd_set_api(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    raw = " ".join(context.args).strip()
    if not raw:
        text, kb = _build_api_menu_view(store)
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    try:
        updated = store.set_api_base(raw)
        set_runtime_api_base(updated)
        wake_watcher()
    except ValueError as exc:
        await update.effective_message.reply_text(f"❌ {exc}", reply_markup=_back_home_keyboard())
        return

    await update.effective_message.reply_text(
        f"✅ Render backend URL updated to:\n<code>{html.escape(updated)}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def cmd_set_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    raw = " ".join(context.args).strip()
    if not raw:
        current = ", ".join(store.channel_ids) if store.channel_ids else "Not set"
        if context.user_data is not None:
            context.user_data["pending_action"] = "setchannel"
        await update.effective_message.reply_text(
            f"Current channel(s): <code>{html.escape(current)}</code>\n"
            "Send the target channel ID (e.g. <code>-1001234567890</code> or <code>@channel</code>) now.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    channels = [c.strip() for c in raw.replace(",", " ").split() if c.strip()]
    store.set_channel_ids(channels)
    await update.effective_message.reply_text(
        f"✅ Target channel(s) updated: <code>{html.escape(', '.join(channels))}</code>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def cmd_mode(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    new_auto = store.toggle_auto_post()
    label = "Auto-Post (posts directly to channel)" if new_auto else "Preview & Confirm (asks before posting)"
    await update.effective_message.reply_text(
        f"🔄 Mode switched to: <b>{label}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


async def _add_to_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_text: str) -> None:
    store: SettingsStore = context.bot_data["store"]
    msg = update.effective_message
    url = extract_anihome_url(raw_text)
    if not url:
        await msg.reply_text(
            "❌ Please send a valid <code>anihome.org</code> anime link.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    status_msg = await msg.reply_text("🔍 Checking AniHome anime details & schedule...")
    try:
        info = await fetch_anime_info(url)
    except Exception as exc:
        logger.exception("Failed adding watch item %s", url)
        await status_msg.edit_text(f"❌ Failed to fetch anime details: {exc}", reply_markup=_back_home_keyboard())
        return

    lang, slug, _ = parse_anihome_path(url)
    key = f"{lang}:{slug}"
    now_ts = int(time.time())
    now_str = _utc_now_iso()

    next_airing_at: Optional[int] = None
    scheduled_ep: Optional[int] = None
    try:
        entries = await fetch_schedule_entries(lang)
        sched = find_schedule_for_anime(entries, info.anilist_id, info.title, info.episode)
        if sched is not None and sched.episode > info.episode:
            next_airing_at = sched.airing_at
            scheduled_ep = sched.episode
    except Exception as exc:
        logger.warning("Schedule lookup failed while adding %s: %s", url, exc)

    is_new = store.upsert_watch_item(
        {
            "key": key,
            "url": url,
            "title": info.title,
            "anilist_id": info.anilist_id,
            "last_season": info.season,
            "last_episode": info.episode,
            "next_airing_at": next_airing_at,
            "scheduled_episode": scheduled_ep,
            "pending_post": None,
            "added_at": now_str,
            "last_checked_at": now_str,
        }
    )
    wake_watcher()

    token = uuid.uuid4().hex[:10]
    PENDING_WATCH_POSTS[token] = info

    if next_airing_at is not None and scheduled_ep is not None:
        rem = next_airing_at - now_ts
        if rem > 0:
            sched_line = f"🗓 <b>Next Episode (Ep {scheduled_ep:02d}):</b> Airs in <code>{format_duration(rem)}</code>"
        else:
            sched_line = f"🗓 <b>Next Episode (Ep {scheduled_ep:02d}):</b> Due now — monitoring site"
    else:
        sched_line = "🗓 <b>Schedule:</b> Not in this week's schedule yet (monitoring automatically)"

    action_text = "Added to Auto-Post Watchlist!" if is_new else "Updated in Auto-Post Watchlist!"
    text = (
        f"👀 <b>{action_text}</b>\n"
        f"🎬 <b>Title:</b> {html.escape(info.title)}\n"
        f"📺 <b>Current Baseline:</b> S{info.season:02d}E{info.episode:02d}\n"
        f"{sched_line}\n"
        f"⏱ <b>Post Delay:</b> <code>{html.escape(format_duration(store.post_delay))}</code> after episode detected"
    )
    keyboard = _back_home_keyboard(
        [[InlineKeyboardButton(text="📤 Post Current Ep Now", callback_data=f"watchpost:{token}", style="primary")]]
    )
    await status_msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)


async def cmd_watch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    raw_text = " ".join(context.args).strip()
    if not raw_text:
        if context.user_data is not None:
            context.user_data["pending_action"] = "watch"
        await update.effective_message.reply_text(
            "👀 Send the <code>anihome.org</code> anime link you want to watch for new episodes.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return
    await _add_to_watchlist(update, context, raw_text)


async def cmd_watchlist(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    text, kb = _build_watchlist_view(store)
    await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_unwatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    ident = " ".join(context.args).strip()
    if not ident:
        text, kb = _build_watchlist_view(store)
        await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    removed = store.remove_watch_item(ident)
    if not removed:
        await update.effective_message.reply_text(
            "❌ No matching anime found in your watchlist.",
            reply_markup=_back_home_keyboard(),
        )
        return

    wake_watcher()
    await update.effective_message.reply_text(
        f"🗑 Removed <b>{html.escape(str(removed.get('title') or removed.get('key')))}</b> from watchlist.",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
    )


def _format_check_result(result: dict) -> str:
    lines = [
        "✅ <b>Watchlist Check Complete</b>",
        f"🔍 <b>Checked:</b> {result['checked']}",
        f"📤 <b>Posted Now:</b> {len(result['posted'])}",
        f"⏳ <b>Scheduled (Delay Wait):</b> {len(result.get('scheduled', []))}",
    ]
    for post in result["posted"]:
        color_name = STYLE_LABELS.get(post["style"], post["style"])
        lines.append(
            f"  • <b>{html.escape(post['title'])}</b> — S{post['season']:02d}E{post['episode']:02d} ({color_name} button)"
        )
    for sched in result.get("scheduled", []):
        lines.append(
            f"  • ⏳ <b>{html.escape(sched['title'])}</b> — S{sched['season']:02d}E{sched['episode']:02d} "
            f"(posting in {format_duration(sched['remaining'])})"
        )
    if result["errors"]:
        lines.append(f"⚠️ <b>Errors:</b> <code>{html.escape('; '.join(result['errors']))}</code>")
    return "\n".join(lines)


async def cmd_checknow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    if not store.watched_anime:
        await update.effective_message.reply_text(
            "📭 Watchlist is empty. Tap <b>👀 Watch New Anime</b> first.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(
                [[InlineKeyboardButton("👀 Watch New Anime", callback_data="menu:watch", style="success")]]
            ),
        )
        return

    status_msg = await update.effective_message.reply_text("🔄 Checking AniHome schedule & anime pages now...")
    result = await check_watchlist_once(context.bot, store, notify_owner=False, force_site_check=True)
    wake_watcher()
    kb = _back_home_keyboard([[InlineKeyboardButton("📋 View Watchlist", callback_data="menu:watchlist")]])
    await status_msg.edit_text(_format_check_result(result), parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_delay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    store: SettingsStore = context.bot_data["store"]
    raw = " ".join(context.args).strip()
    if not raw:
        await update.effective_message.reply_text(
            f"⏱ <b>Post Delay</b>\n\n"
            f"Current: <code>{html.escape(format_duration(store.post_delay))}</code>\n"
            "After a new episode is detected on AniHome, the bot waits this long before posting to your channel.\n\n"
            "Choose a preset or tap <b>✏️ Custom Time</b>:",
            parse_mode=ParseMode.HTML,
            reply_markup=_build_delay_keyboard(),
        )
        return

    parsed = parse_duration_seconds(raw)
    if parsed is None:
        await update.effective_message.reply_text(
            "❌ Invalid time format. Examples: <code>0</code>, <code>30s</code>, <code>5m</code>, <code>1h</code>, <code>1h 30m</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=_build_delay_keyboard(),
        )
        return

    updated = store.set_post_delay(parsed)
    wake_watcher()
    await update.effective_message.reply_text(
        f"✅ Post delay updated to <code>{html.escape(format_duration(updated))}</code>.",
        parse_mode=ParseMode.HTML,
        reply_markup=_back_home_keyboard(),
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
        await msg.reply_text(
            "❌ Please provide a valid <code>anihome.org</code> anime link.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    status_msg = await msg.reply_text("🔍 Fetching anime details from AniHome...")

    try:
        season_ov, ep_ov = extract_overrides(raw_text, url)
        info: AnimeInfo = await fetch_anime_info(url, season_override=season_ov, episode_override=ep_ov)
        caption = format_caption(store.caption_template, info)
    except Exception as exc:
        logger.exception("Failed fetching anime info for %s", url)
        await status_msg.edit_text(f"❌ Failed to fetch anime details: {exc}", reply_markup=_back_home_keyboard())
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
                    InlineKeyboardButton(text="✅ Post to Channel", callback_data=f"post:{token}", style="success"),
                    InlineKeyboardButton(text="❌ Cancel", callback_data=f"cancel:{token}", style="danger"),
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
            await status_msg.edit_text(f"❌ Failed to render preview: {exc}", reply_markup=_back_home_keyboard())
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
        await status_msg.edit_text(f"❌ {exc}", reply_markup=_back_home_keyboard())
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

    await status_msg.edit_text(summary, parse_mode=ParseMode.HTML, reply_markup=_back_home_keyboard())


async def cmd_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    raw_text = " ".join(context.args).strip()
    if not raw_text:
        if context.user_data is not None:
            context.user_data["pending_action"] = "post"
        await update.effective_message.reply_text(
            "📤 Send the <code>anihome.org</code> anime link you want to post.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return
    await _handle_anime_request(update, context, raw_text, force_preview=False)


async def cmd_preview(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    _clear_pending_action(context)
    raw_text = " ".join(context.args).strip()
    await _handle_anime_request(update, context, raw_text, force_preview=True)


async def handle_text_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    msg = update.effective_message
    store: SettingsStore = context.bot_data["store"]
    pending = context.user_data.get("pending_action") if context.user_data is not None else None
    text = (msg.text or msg.caption or "").strip()

    if pending == "setcaption":
        new_template = (msg.caption_html or msg.text_html or text).strip()
        if not new_template:
            await msg.reply_text("❌ Caption cannot be empty. Send your caption or tap Main Menu.", reply_markup=_back_home_keyboard())
            return
        _clear_pending_action(context)
        store.set_caption_template(new_template)
        await msg.reply_text(
            f"✅ Caption template updated!\n\n<pre>{html.escape(new_template)}</pre>",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if pending == "setbutton":
        if not text:
            await msg.reply_text("❌ Button text cannot be empty.", reply_markup=_back_home_keyboard())
            return
        _clear_pending_action(context)
        store.set_button_text(text)
        await msg.reply_text(
            f"✅ Button text updated to: <code>{html.escape(text)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if pending == "setchannel":
        channels = [c.strip() for c in text.replace(",", " ").split() if c.strip()]
        if not channels:
            await msg.reply_text("❌ Send a valid channel ID (e.g. <code>-1001234567890</code>).", parse_mode=ParseMode.HTML, reply_markup=_back_home_keyboard())
            return
        _clear_pending_action(context)
        store.set_channel_ids(channels)
        await msg.reply_text(
            f"✅ Target channel(s) updated: <code>{html.escape(', '.join(channels))}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if pending == "setdelay":
        parsed = parse_duration_seconds(text)
        if parsed is None:
            await msg.reply_text(
                "❌ Invalid time format.\nExamples: <code>0</code> (instant), <code>30s</code>, <code>5m</code>, <code>1h</code>, <code>1h 30m</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=_back_home_keyboard(),
            )
            return
        _clear_pending_action(context)
        updated = store.set_post_delay(parsed)
        wake_watcher()
        await msg.reply_text(
            f"✅ Post delay updated to <code>{html.escape(format_duration(updated))}</code>.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if pending == "setapi":
        try:
            updated = store.set_api_base(text)
        except ValueError:
            await msg.reply_text(
                "❌ Please send a valid URL starting with <code>https://</code> (e.g. <code>https://anihome-guj8.onrender.com</code>).",
                parse_mode=ParseMode.HTML,
                reply_markup=_back_home_keyboard(),
            )
            return
        _clear_pending_action(context)
        set_runtime_api_base(updated)
        wake_watcher()
        await msg.reply_text(
            f"✅ Render backend URL updated to:\n<code>{html.escape(updated)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if pending == "watch":
        _clear_pending_action(context)
        await _add_to_watchlist(update, context, text)
        return

    if pending == "post":
        _clear_pending_action(context)
        await _handle_anime_request(update, context, text, force_preview=False)
        return

    if extract_anihome_url(text):
        await _handle_anime_request(update, context, text, force_preview=False)


async def _handle_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, action: str) -> None:
    query = update.callback_query
    store: SettingsStore = context.bot_data["store"]

    if action == "home":
        _clear_pending_action(context)
        await query.edit_message_text(
            build_main_menu_text(store),
            parse_mode=ParseMode.HTML,
            reply_markup=build_main_menu_keyboard(store),
        )
        return

    if action == "togglemode":
        _clear_pending_action(context)
        store.toggle_auto_post()
        await query.edit_message_text(
            build_main_menu_text(store),
            parse_mode=ParseMode.HTML,
            reply_markup=build_main_menu_keyboard(store),
        )
        return

    if action == "post":
        if context.user_data is not None:
            context.user_data["pending_action"] = "post"
        await query.edit_message_text(
            "📤 <b>Post Anime Link</b>\n\n"
            "Send any <code>anihome.org</code> link now (e.g. <code>https://anime.anihome.org/hin/anime/...</code>).\n"
            "Optional: add <code>S02E05</code> or <code>ep 5</code> next to the link.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "watch":
        if context.user_data is not None:
            context.user_data["pending_action"] = "watch"
        await query.edit_message_text(
            "👀 <b>Add Anime to Auto-Post Watchlist</b>\n\n"
            "Send the <code>anihome.org</code> anime link now. The bot checks AniHome's airing schedule, "
            "detects when the new episode arrives, waits your Post Delay, and auto-posts to your channel!",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "watchlist":
        _clear_pending_action(context)
        text, kb = _build_watchlist_view(store)
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if action == "checknow":
        _clear_pending_action(context)
        if not store.watched_anime:
            kb = _back_home_keyboard(
                [[InlineKeyboardButton("👀 Watch New Anime", callback_data="menu:watch", style="success")]]
            )
            await query.edit_message_text("📭 Watchlist is empty. Add an anime first!", reply_markup=kb)
            return
        await query.edit_message_text("🔄 Checking AniHome schedule & anime pages now...")
        result = await check_watchlist_once(context.bot, store, notify_owner=False, force_site_check=True)
        wake_watcher()
        kb = _back_home_keyboard([[InlineKeyboardButton("📋 View Watchlist", callback_data="menu:watchlist")]])
        await query.edit_message_text(_format_check_result(result), parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if action == "setcaption":
        if context.user_data is not None:
            context.user_data["pending_action"] = "setcaption"
        kb = _back_home_keyboard(
            [
                [
                    InlineKeyboardButton("👁 View Placeholders", callback_data="menu:template"),
                    InlineKeyboardButton("🔄 Reset Default", callback_data="menu:resetcaption"),
                ]
            ]
        )
        await query.edit_message_text(
            "📝 <b>Set Custom Caption Template</b>\n\n"
            "Send your formatted caption message now (supports bold, italic, quotes, and variables like "
            "<code>{title}</code>, <code>{season}</code>, <code>{episode}</code>, <code>{genres}</code>, <code>{language}</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "resetcaption":
        _clear_pending_action(context)
        tpl = store.reset_caption_template()
        await query.edit_message_text(
            f"🔄 Reset caption template to default:\n<pre>{html.escape(tpl)}</pre>",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "template":
        _clear_pending_action(context)
        escaped = html.escape(store.caption_template)
        kb = _back_home_keyboard(
            [
                [
                    InlineKeyboardButton("📝 Change Caption", callback_data="menu:setcaption", style="primary"),
                    InlineKeyboardButton("🔄 Reset Default", callback_data="menu:resetcaption"),
                ]
            ]
        )
        await query.edit_message_text(
            f"📋 <b>Current Caption Template:</b>\n<pre>{escaped}</pre>\n\n{TEMPLATE_HELP}",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "setbutton":
        if context.user_data is not None:
            context.user_data["pending_action"] = "setbutton"
        await query.edit_message_text(
            f"🔘 <b>Button Text</b>\n\nCurrent: <code>{html.escape(store.button_text)}</code>\n"
            "Send the new button text now (color rotates automatically on every post: Blue → Green → Red).",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "setchannel":
        if context.user_data is not None:
            context.user_data["pending_action"] = "setchannel"
        current = ", ".join(store.channel_ids) if store.channel_ids else "Not set"
        await query.edit_message_text(
            f"📢 <b>Target Channel ID</b>\n\nCurrent: <code>{html.escape(current)}</code>\n"
            "Send the new channel ID (e.g. <code>-1001234567890</code> or <code>@channel</code>) now.",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "setdelay":
        _clear_pending_action(context)
        await query.edit_message_text(
            f"⏱ <b>Auto-Post Delay</b>\n\n"
            f"Current: <code>{html.escape(format_duration(store.post_delay))}</code>\n"
            "When a new episode arrives on AniHome and gets detected, the bot waits this long before posting to your channel.\n\n"
            "Choose a preset or tap <b>✏️ Custom Time</b>:",
            parse_mode=ParseMode.HTML,
            reply_markup=_build_delay_keyboard(),
        )
        return

    if action == "customdelay":
        if context.user_data is not None:
            context.user_data["pending_action"] = "setdelay"
        await query.edit_message_text(
            "✏️ <b>Custom Post Delay</b>\n\n"
            "Send how long to wait after detecting a new episode before posting:\n"
            "• <code>0</code> or <code>instant</code> — Post immediately\n"
            "• <code>45s</code> — 45 seconds\n"
            "• <code>12m</code> — 12 minutes\n"
            "• <code>1h 30m</code> — 1 hour 30 minutes",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "setapi":
        _clear_pending_action(context)
        text, kb = _build_api_menu_view(store)
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if action == "changeapi":
        if context.user_data is not None:
            context.user_data["pending_action"] = "setapi"
        await query.edit_message_text(
            "✏️ <b>Change AniHome Render Backend URL</b>\n\n"
            f"Current: <code>{html.escape(get_api_base())}</code>\n\n"
            "Send the new Render backend URL now (e.g. <code>https://anihome-guj8.onrender.com</code>).",
            parse_mode=ParseMode.HTML,
            reply_markup=_back_home_keyboard(),
        )
        return

    if action == "autodetectapi":
        _clear_pending_action(context)
        await query.edit_message_text("🔍 Detecting active Render backend URL from anime.anihome.org...")
        discovered = await auto_detect_api_base()
        if discovered:
            store.set_api_base(discovered)
            set_runtime_api_base(discovered)
            wake_watcher()
            kb = _back_home_keyboard([[InlineKeyboardButton("🌐 Render URL", callback_data="menu:setapi")]])
            await query.edit_message_text(
                f"✅ Auto-detected &amp; saved Render URL:\n<code>{html.escape(discovered)}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        else:
            await query.edit_message_text(
                "❌ Could not auto-detect backend URL from anime.anihome.org. Try changing it manually.",
                reply_markup=_back_home_keyboard([[InlineKeyboardButton("✏️ Change URL", callback_data="menu:changeapi", style="primary")]]),
            )
        return

    if action == "testapi":
        _clear_pending_action(context)
        active_url = get_api_base()
        await query.edit_message_text(f"🩺 Testing Render backend...\n<code>{html.escape(active_url)}</code>", parse_mode=ParseMode.HTML)
        ok, _, detail = await test_api_base(active_url)
        status_line = f"🟢 <b>Online</b> — <code>{html.escape(detail)}</code>" if ok else f"🔴 <b>Offline</b> — <code>{html.escape(detail)}</code>"
        kb = _back_home_keyboard(
            [
                [
                    InlineKeyboardButton("✏️ Change URL", callback_data="menu:changeapi", style="primary"),
                    InlineKeyboardButton("🔍 Auto-Detect", callback_data="menu:autodetectapi", style="success"),
                ],
                [InlineKeyboardButton("🌐 Render Menu", callback_data="menu:setapi")],
            ]
        )
        await query.edit_message_text(
            f"🩺 <b>Render Connection Test</b>\n\nURL: <code>{html.escape(active_url)}</code>\nStatus: {status_line}",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "resetapi":
        _clear_pending_action(context)
        reset_url = store.reset_api_base()
        set_runtime_api_base(reset_url)
        wake_watcher()
        kb = _back_home_keyboard([[InlineKeyboardButton("🌐 Render URL", callback_data="menu:setapi")]])
        await query.edit_message_text(
            f"🔄 Reset Render URL to default:\n<code>{html.escape(reset_url)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )
        return

    if action == "help":
        _clear_pending_action(context)
        await query.edit_message_text(_help_text(), parse_mode=ParseMode.HTML, reply_markup=_back_home_keyboard())


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if await _reject_if_not_owner(update):
        return
    query = update.callback_query
    await query.answer()

    data = query.data or ""
    if ":" not in data:
        return
    prefix, value = data.split(":", 1)
    store: SettingsStore = context.bot_data["store"]

    if prefix == "menu":
        await _handle_menu_callback(update, context, value)
        return

    if prefix == "delay":
        if value.isdigit():
            updated = store.set_post_delay(int(value))
            wake_watcher()
            await query.edit_message_text(
                f"✅ Post delay updated to <code>{html.escape(format_duration(updated))}</code>.\n"
                "New episodes detected on AniHome will auto-post after this delay.",
                parse_mode=ParseMode.HTML,
                reply_markup=_back_home_keyboard(),
            )
        return

    if prefix == "unwatch":
        removed = store.remove_watch_item(value)
        wake_watcher()
        text, kb = _build_watchlist_view(store)
        if removed:
            title = html.escape(str(removed.get("title") or removed.get("key") or "Anime"))
            text = f"🗑 Removed <b>{title}</b>.\n\n{text}"
        await query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if prefix == "watchpost":
        info = PENDING_WATCH_POSTS.pop(value, None)
        if not info:
            await query.message.reply_text("⚠️ Request expired. Send the link directly to post.")
            return
        try:
            posted, errors, style = await publish_anime_info(context.bot, store, info)
            await query.edit_message_reply_markup(reply_markup=_back_home_keyboard())
            color_name = STYLE_LABELS.get(style, style)
            msg = (
                f"✅ Posted <b>{html.escape(info.title)}</b> (S{info.season:02d}E{info.episode:02d}, "
                f"{color_name} button) to <code>{html.escape(', '.join(posted))}</code>"
            )
            if errors:
                msg += f"\n⚠️ Errors: <code>{html.escape('; '.join(errors))}</code>"
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML, reply_markup=_back_home_keyboard())
        except Exception as exc:
            await query.message.reply_text(f"❌ Failed posting: {exc}")
        return

    payload = PENDING_POSTS.pop(value, None)

    if prefix == "cancel":
        await query.edit_message_reply_markup(reply_markup=None)
        await query.message.reply_text("❌ Post cancelled.", reply_markup=_back_home_keyboard())
        return

    if prefix == "post":
        if not payload:
            await query.message.reply_text("⚠️ This preview has expired. Please send the link again.")
            return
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
            await query.message.reply_text(msg, parse_mode=ParseMode.HTML, reply_markup=_back_home_keyboard())
        except Exception as exc:
            await query.message.reply_text(f"❌ Failed posting: {exc}")


async def _send_startup_notification(app: Application) -> None:
    store: SettingsStore = app.bot_data["store"]
    channels = ", ".join(store.channel_ids) if store.channel_ids else "Not configured"
    mode_label = "Auto-Post" if store.auto_post else "Preview"
    delay_label = format_duration(store.post_delay)
    watch_count = len(store.watched_anime)
    msg = (
        "🟢 <b>Bot Restarted &amp; Online!</b>\n\n"
        f"📢 <b>Channel(s):</b> <code>{html.escape(channels)}</code>\n"
        f"🔄 <b>Mode:</b> <code>{mode_label}</code>\n"
        f"👀 <b>Watchlist:</b> <code>{watch_count}</code> anime\n"
        f"⏱ <b>Post Delay:</b> <code>{html.escape(delay_label)}</code>\n"
        f"🌐 <b>Render URL:</b> <code>{html.escape(get_api_base())}</code>\n"
        f"🕒 <b>Time:</b> <code>{_utc_now_iso()}</code>"
    )
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🏠 Open Main Menu", callback_data="menu:home")]])
    await notify_owners(app.bot, msg, reply_markup=kb)


async def _on_startup(app: Application) -> None:
    app.bot_data["watch_task"] = asyncio.create_task(watch_loop(app))
    await _send_startup_notification(app)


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

    set_runtime_api_base(store.api_base)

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
    app.add_handler(CommandHandler(["setapi", "setrender"], cmd_set_api))
    app.add_handler(CommandHandler("mode", cmd_mode))
    app.add_handler(CommandHandler("post", cmd_post))
    app.add_handler(CommandHandler("preview", cmd_preview))
    app.add_handler(CommandHandler(["watch", "autoadd"], cmd_watch))
    app.add_handler(CommandHandler(["watchlist", "watching"], cmd_watchlist))
    app.add_handler(CommandHandler(["unwatch", "remove"], cmd_unwatch))
    app.add_handler(CommandHandler("checknow", cmd_checknow))
    app.add_handler(CommandHandler(["delay", "interval"], cmd_delay))
    app.add_handler(CallbackQueryHandler(handle_callback))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            handle_text_message,
        )
    )

    return app
