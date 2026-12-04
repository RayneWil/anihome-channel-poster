import json
import logging
from pathlib import Path
from typing import Any, Optional

import config

logger = logging.getLogger(__name__)

SETTINGS_FILE: Path = config.DATA_DIR / "settings.json"
BUTTON_STYLES: tuple[str, ...] = ("primary", "success", "danger")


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
            "watch_interval": config.WATCH_INTERVAL_SECONDS,
            "watched_anime": [],
        }

    def _merge_loaded(self, data: dict[str, Any], raw: dict[str, Any]) -> dict[str, Any]:
        keys = (
            "caption_template",
            "button_text",
            "channel_ids",
            "auto_post",
            "button_style_index",
            "watch_interval",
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
    def watch_interval(self) -> int:
        try:
            return max(60, int(self._data.get("watch_interval") or config.WATCH_INTERVAL_SECONDS))
        except (TypeError, ValueError):
            return config.WATCH_INTERVAL_SECONDS

    def set_watch_interval(self, seconds: int) -> int:
        clamped = max(60, int(seconds))
        self._data["watch_interval"] = clamped
        self._save()
        return clamped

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

    def update_watch_progress(
        self,
        key: str,
        season: int,
        episode: int,
        title: str,
        checked_at: str,
        posted_at: Optional[str] = None,
    ) -> None:
        items = self.watched_anime
        for existing in items:
            if existing.get("key") == key:
                existing["title"] = title
                existing["last_season"] = season
                existing["last_episode"] = episode
                existing["last_checked_at"] = checked_at
                if posted_at:
                    existing["last_posted_at"] = posted_at
                self._data["watched_anime"] = items
                self._save()
                return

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
