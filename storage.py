import json
import logging
from pathlib import Path
import re
from typing import Any, Optional

import config

logger = logging.getLogger(__name__)

SETTINGS_FILE: Path = config.DATA_DIR / "settings.json"
BUTTON_STYLES: tuple[str, ...] = ("primary", "success", "danger")

_DURATION_TOKEN_RE = re.compile(
    r"(\d+)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes|s|sec|secs|second|seconds)?",
    re.IGNORECASE,
)


def format_duration(seconds: int) -> str:
    """Formats seconds into a compact human-readable duration."""
    secs = max(0, int(seconds))
    if secs == 0:
        return "Instant (0s)"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs_rem = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if mins:
        parts.append(f"{mins}m")
    if secs_rem and not days:
        parts.append(f"{secs_rem}s")
    return " ".join(parts) or "0s"


def parse_duration_seconds(raw: str) -> Optional[int]:
    """Parses strings like '0', 'instant', '30s', '5m', '1h 30m' into non-negative seconds."""
    text = (raw or "").strip().lower()
    if not text:
        return None
    if text in ("0", "0s", "instant", "now", "none", "off"):
        return 0

    cleaned = re.sub(r"[\s,]+", "", text)
    pos = 0
    total = 0
    matched_any = False

    for m in _DURATION_TOKEN_RE.finditer(cleaned):
        if m.start() != pos:
            return None
        pos = m.end()
        val = int(m.group(1))
        unit = (m.group(2) or "s").lower()
        if unit.startswith("h"):
            total += val * 3600
        elif unit.startswith("m"):
            total += val * 60
        else:
            total += val
        matched_any = True

    if not matched_any or pos != len(cleaned):
        return None
    return max(0, total)


class SettingsStore:
    """Persists bot preferences and auto-post watchlist locally and optionally in MongoDB."""

    def __init__(self) -> None:
        self._mongo_col = None
        if config.MONGO_URI:
            try:
                from pymongo import MongoClient

                client = MongoClient(config.MONGO_URI, serverSelectionTimeoutMS=5000)
                db = client[config.MONGO_DB_NAME]
                self._mongo_col = db["bot_settings"]
                logger.info("Connected to MongoDB for persistent settings.")
            except Exception as exc:
                logger.warning("MongoDB unavailable, falling back to local JSON store: %s", exc)
                self._mongo_col = None

        self._data: dict[str, Any] = self._load()

    def _defaults(self) -> dict[str, Any]:
        return {
            "caption_template": config.DEFAULT_CAPTION_TEMPLATE,
            "button_text": config.DEFAULT_BUTTON_TEXT,
            "channel_ids": list(config.DEFAULT_CHANNEL_IDS),
            "auto_post": config.AUTO_POST_DEFAULT,
            "button_style_index": 0,
            "post_delay": config.POST_DELAY_SECONDS,
            "api_base": config.ANIHOME_API_BASE,
            "watched_anime": [],
        }

    def _merge_loaded(self, data: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "caption_template",
            "button_text",
            "channel_ids",
            "auto_post",
            "button_style_index",
            "post_delay",
            "api_base",
            "watched_anime",
        )
        for key in keys:
            if key in raw and raw[key] is not None:
                data[key] = raw[key]
        return data

    def _load(self) -> dict[str, Any]:
        data = self._defaults()

        if self._mongo_col is not None:
            try:
                doc = self._mongo_col.find_one({"_id": "global"})
                if doc:
                    return self._merge_loaded(data, doc)
            except Exception as exc:
                logger.warning("Failed reading settings from MongoDB: %s", exc)

        if SETTINGS_FILE.exists():
            try:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return self._merge_loaded(data, raw)
            except Exception as exc:
                logger.warning("Failed reading local settings file: %s", exc)

        return data

    def _save(self) -> None:
        try:
            SETTINGS_FILE.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed saving local settings file: %s", exc)

        if self._mongo_col is not None:
            try:
                self._mongo_col.update_one(
                    {"_id": "global"},
                    {"$set": self._data},
                    upsert=True,
                )
            except Exception as exc:
                logger.warning("Failed saving settings to MongoDB: %s", exc)

    @property
    def caption_template(self) -> str:
        return str(self._data.get("caption_template") or config.DEFAULT_CAPTION_TEMPLATE)

    def set_caption_template(self, template: str) -> None:
        self._data["caption_template"] = template
        self._save()

    def reset_caption_template(self) -> str:
        self._data["caption_template"] = config.DEFAULT_CAPTION_TEMPLATE
        self._save()
        return self.caption_template

    @property
    def button_text(self) -> str:
        return str(self._data.get("button_text") or config.DEFAULT_BUTTON_TEXT)

    def set_button_text(self, text: str) -> None:
        self._data["button_text"] = text.strip()
        self._save()

    def peek_button_style(self) -> str:
        idx = int(self._data.get("button_style_index") or 0) % len(BUTTON_STYLES)
        return BUTTON_STYLES[idx]

    def next_button_style(self) -> str:
        """Rotates button color on every post so consecutive posts always use different colors."""
        idx = int(self._data.get("button_style_index") or 0) % len(BUTTON_STYLES)
        style = BUTTON_STYLES[idx]
        self._data["button_style_index"] = (idx + 1) % len(BUTTON_STYLES)
        self._save()
        return style

    @property
    def channel_ids(self) -> list[str]:
        channels = self._data.get("channel_ids")
        if isinstance(channels, list) and channels:
            return [str(c) for c in channels]
        return list(config.DEFAULT_CHANNEL_IDS)

    def set_channel_ids(self, channels: list[str]) -> None:
        self._data["channel_ids"] = channels
        self._save()

    @property
    def auto_post(self) -> bool:
        return bool(self._data.get("auto_post", config.AUTO_POST_DEFAULT))

    def toggle_auto_post(self) -> bool:
        self._data["auto_post"] = not self.auto_post
        self._save()
        return self.auto_post

    @property
    def post_delay(self) -> int:
        """Delay in seconds after a new episode is detected on AniHome before posting."""
        try:
            return max(0, int(self._data.get("post_delay", config.POST_DELAY_SECONDS)))
        except (TypeError, ValueError):
            return config.POST_DELAY_SECONDS

    def set_post_delay(self, seconds: int) -> int:
        clamped = max(0, int(seconds))
        self._data["post_delay"] = clamped
        self._save()
        return clamped

    @property
    def api_base(self) -> str:
        raw = str(self._data.get("api_base") or config.ANIHOME_API_BASE).strip()
        return raw.rstrip("/") or config.ANIHOME_API_BASE

    def set_api_base(self, url: str) -> str:
        cleaned = (url or "").strip().rstrip("/")
        if not cleaned.startswith(("http://", "https://")):
            raise ValueError("Render URL must start with https:// or http://")
        self._data["api_base"] = cleaned
        self._save()
        return cleaned

    def reset_api_base(self) -> str:
        self._data["api_base"] = config.ANIHOME_API_BASE
        self._save()
        return self.api_base

    @property
    def watched_anime(self) -> list[dict[str, Any]]:
        items = self._data.get("watched_anime")
        return list(items) if isinstance(items, list) else []

    def upsert_watch_item(self, item: dict[str, Any]) -> bool:
        """Adds or updates a watched anime entry. Returns True if newly added."""
        items = self.watched_anime
        key = item["key"]
        for i, existing in enumerate(items):
            if existing.get("key") == key or existing.get("url") == item.get("url"):
                items[i] = {**existing, **item}
                self._data["watched_anime"] = items
                self._save()
                return False

        items.append(item)
        self._data["watched_anime"] = items
        self._save()
        return True

    def update_watch_item_fields(self, key: str, fields: dict[str, Any]) -> None:
        items = self.watched_anime
        for existing in items:
            if existing.get("key") == key:
                existing.update(fields)
                self._data["watched_anime"] = items
                self._save()
                return

    def update_watch_progress(
        self,
        key: str,
        season: int,
        episode: int,
        title: str,
        checked_at: str,
        posted_at: Optional[str] = None,
    ) -> None:
        fields: dict[str, Any] = {
            "title": title,
            "last_season": season,
            "last_episode": episode,
            "last_checked_at": checked_at,
        }
        if posted_at:
            fields["last_posted_at"] = posted_at
            fields["pending_post"] = None
        self.update_watch_item_fields(key, fields)

    def remove_watch_item(self, identifier: str) -> Optional[dict[str, Any]]:
        """Removes a watched anime by 1-based index, key, URL, or slug/title match."""
        ident = (identifier or "").strip()
        items = self.watched_anime
        if not ident or not items:
            return None

        if ident.isdigit():
            idx = int(ident) - 1
            if 0 <= idx < len(items):
                removed = items.pop(idx)
                self._data["watched_anime"] = items
                self._save()
                return removed
            return None

        ident_lower = ident.lower()
        for i, item in enumerate(items):
            if (
                str(item.get("key", "")).lower() == ident_lower
                or str(item.get("url", "")).lower() == ident_lower
                or ident_lower in str(item.get("key", "")).lower()
                or ident_lower in str(item.get("title", "")).lower()
            ):
                removed = items.pop(i)
                self._data["watched_anime"] = items
                self._save()
                return removed
        return None
