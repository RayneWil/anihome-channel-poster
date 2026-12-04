import html
import re
from typing import Mapping

from scraper import AnimeInfo

TELEGRAM_CAPTION_LIMIT = 1024

TEMPLATE_HELP = (
    "<b>Available Caption Placeholders:</b>\n"
    "• <code>{title}</code> — Anime Title\n"
    "• <code>{season}</code> — Season padded (e.g. <code>01</code>)\n"
    "• <code>{season_num}</code> — Season number (e.g. <code>1</code>)\n"
    "• <code>{episode}</code> — Latest episode padded (e.g. <code>09</code>)\n"
    "• <code>{episode_num}</code> — Episode number (e.g. <code>9</code>)\n"
    "• <code>{episodes}</code> — Episode range (e.g. <code>01 - 09</code>)\n"
    "• <code>{total_episodes}</code> — Total episodes count\n"
    "• <code>{season_episode}</code> / <code>{se}</code> — Tag (e.g. <code>S01E09</code>)\n"
    "• <code>{genres}</code> — Genres list\n"
    "• <code>{language}</code> — Audio/Sub language\n"
    "• <code>{year}</code> — Release year\n"
    "• <code>{status}</code> — Airing status\n"
    "• <code>{rating}</code> — Rating\n"
    "• <code>{release_season}</code> — Release season (e.g. <code>Fall</code>)\n"
    "• <code>{url}</code> — AniHome page URL"
)


class _SafeFormatDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def truncate_telegram_html(text: str, max_len: int = TELEGRAM_CAPTION_LIMIT) -> str:
    """Truncates HTML safely under Telegram's photo caption limit without unclosed tags."""
    if not text or len(text) <= max_len:
        return text

    cut = text[: max_len - 32]

    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]

    last_amp = cut.rfind("&")
    last_semi = cut.rfind(";")
    if last_amp > last_semi and (len(cut) - last_amp) < 8:
        cut = cut[:last_amp]

    cut = cut.rstrip() + "..."

    open_tags: list[str] = []
    for match in re.finditer(r"<(/?)([a-z0-9]+)(?:\s+[^>]*)?>", cut, flags=re.IGNORECASE):
        is_closing = bool(match.group(1))
        tag = match.group(2).lower()
        if is_closing:
            for idx in range(len(open_tags) - 1, -1, -1):
                if open_tags[idx] == tag:
                    open_tags.pop(idx)
                    break
        else:
            open_tags.append(tag)

    while open_tags:
        cut += f"</{open_tags.pop()}>"

    return cut


def build_template_context(info: AnimeInfo) -> Mapping[str, str]:
    season_padded = f"{info.season:02d}"
    episode_padded = f"{info.episode:02d}"
    se_tag = f"S{season_padded}E{episode_padded}"
    genres_text = ", ".join(info.genres) if info.genres else "Anime"

    return _SafeFormatDict(
        title=html.escape(info.title),
        season=season_padded,
        season_num=str(info.season),
        episode=episode_padded,
        episode_num=str(info.episode),
        episodes=html.escape(info.episodes_range),
        total_episodes=str(info.total_episodes),
        season_episode=se_tag,
        se=se_tag,
        genres=html.escape(genres_text),
        language=html.escape(info.language),
        audio=html.escape(info.language),
        year=html.escape(info.year),
        status=html.escape(info.status),
        rating=html.escape(info.rating),
        release_season=html.escape(info.release_season),
        url=html.escape(info.page_url),
    )


def format_caption(template: str, info: AnimeInfo) -> str:
    """Renders the HTML caption for Telegram and enforces the 1024-char photo caption limit."""
    context = build_template_context(info)
    rendered = template.format_map(context)
    return truncate_telegram_html(rendered, TELEGRAM_CAPTION_LIMIT)
