import json
import logging
from pathlib import Path
from typing import Any

import config

logger = logging.getLogger(__name__)

SETTINGS_FILE: Path = config.DATA_DIR / "settings.json"


class SettingsStore:
    """Persists bot preferences locally and optionally in MongoDB for Render restarts."""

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
        }

    def _load(self) -> dict[str, Any]:
        data = self._defaults()

        if self._mongo_col is not None:
            try:
                doc = self._mongo_col.find_one({"_id": "global"})
                if doc:
                    for key in ("caption_template", "button_text", "channel_ids", "auto_post"):
                        if key in doc and doc[key] is not None:
                            data[key] = doc[key]
                    return data
            except Exception as exc:
                logger.warning("Failed reading settings from MongoDB: %s", exc)

        if SETTINGS_FILE.exists():
            try:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key in ("caption_template", "button_text", "channel_ids", "auto_post"):
                        if key in raw and raw[key] is not None:
                            data[key] = raw[key]
            except Exception as exc:
                logger.warning("Failed reading local settings file: %s", exc)

        # Env vars override if explicitly set and no saved override exists yet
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
