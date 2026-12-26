import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

import config  # noqa: E402
from formatter import format_caption, truncate_telegram_html  # noqa: E402
from scraper import (  # noqa: E402
    AnimeInfo,
    _compute_season_and_episode,
    extract_anihome_url,
    extract_overrides,
    extract_season_from_title,
    parse_anihome_path,
    parse_html_fallback,
)


class ScraperTests(unittest.TestCase):
    def test_extract_url_and_path(self) -> None:
        msg = "Post this https://anime.anihome.org/hin/anime/hello-i-am-a-witch-and-my-crush-wants-me-to-make-a-love-potion-hindi-subbed!"
        url = extract_anihome_url(msg)
        self.assertEqual(
            url,
            "https://anime.anihome.org/hin/anime/hello-i-am-a-witch-and-my-crush-wants-me-to-make-a-love-potion-hindi-subbed",
        )
        lang, slug, label = parse_anihome_path(url)
        self.assertEqual(lang, "hin")
        self.assertEqual(slug, "hello-i-am-a-witch-and-my-crush-wants-me-to-make-a-love-potion-hindi-subbed")
        self.assertEqual(label, "Hindi Subbed")

    def test_extract_overrides(self) -> None:
        url = "https://anime.anihome.org/eng/anime/solo-leveling-english-subbed"
        self.assertEqual(extract_overrides(f"{url} S02E08", url), (2, 8))
        self.assertEqual(extract_overrides(f"{url} ep 5", url), (None, 5))
        q_url = f"{url}?season=3&ep=12"
        self.assertEqual(extract_overrides(q_url, q_url), (3, 12))

    def test_compute_season_and_episode_multi_season(self) -> None:
        data = {"season": "FALL", "latestAiredEpisode": 9}
        episodes = [
            {"season": 1, "number": 1},
            {"season": 1, "number": 12},
            {"season": 2, "number": 1},
            {"season": 2, "number": 2},
            {"season": 2, "number": 3},
            {"season": 2, "number": 4},
        ]
        season, ep, ep_range, total = _compute_season_and_episode(
            data, episodes, "Some Anime", None, None
        )
        self.assertEqual(season, 2)
        self.assertEqual(ep, 4)
        self.assertEqual(ep_range, "01 - 04")
        self.assertEqual(total, 4)

    def test_html_fallback_parsing(self) -> None:
        sample_html = """
        <!doctype html>
        <html><head>
        <meta property="og:title" content="Test &amp; Witch (Hindi Subbed) Watch Online in HD | AniHome" />
        <meta property="og:image" content="https://example.com/poster.jpg" />
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"TVSeries","name":"Test & Witch Season 2","image":"https://example.com/poster.jpg","genre":["Fantasy","Romance"],"startDate":"2026","numberOfEpisodes":12}
        </script>
        </head><body>
        <ul class="seo-facts"><li><strong>Status:</strong> Airing</li></ul>
        </body></html>
        """
        info = parse_html_fallback(sample_html, "https://anime.anihome.org/hin/anime/test-witch", "Hindi Subbed")
        self.assertEqual(info.title, "Test & Witch")
        self.assertEqual(info.season, 2)
        self.assertEqual(info.episode, 12)
        self.assertEqual(info.poster_url, "https://example.com/poster.jpg")
        self.assertEqual(info.genres, ["Fantasy", "Romance"])
        self.assertEqual(info.status, "Airing")

    def test_html_fallback_rejects_generic_spa_and_favicon(self) -> None:
        generic_html = """
        <!doctype html>
        <html><head>
        <meta property="og:title" content="AniHome - Watch Free HD Anime Online with Sub and Dub" />
        <meta property="og:image" content="https://anime.anihome.org/favicon.jpg" />
        </head><body><div id="root"></div></body></html>
        """
        with self.assertRaises(ValueError):
            parse_html_fallback(generic_html, "https://anime.anihome.org/hin/anime/missing", "Hindi Subbed")

        no_eps_html = """
        <!doctype html>
        <html><head>
        <meta name="anihome-prerender" content="1" />
        <script type="application/ld+json">
        {"@context":"https://schema.org","@type":"TVSeries","name":"Aristocrat Season 3","image":"https://example.com/p.jpg"}
        </script>
        </head><body></body></html>
        """
        with self.assertRaises(ValueError):
            parse_html_fallback(no_eps_html, "https://anime.anihome.org/hin/anime/aristocrat", "Hindi Subbed")

    def test_extract_season_from_title_variants(self) -> None:
        cases = [
            ("Black Clover Season 2", ("Black Clover", 2)),
            ("Jujutsu Kaisen 2nd Season", ("Jujutsu Kaisen", 2)),
            ("My Hero Academia (Season 7)", ("My Hero Academia", 7)),
            ("Solo Leveling Season 2: Arise from the Shadow", ("Solo Leveling: Arise from the Shadow", 2)),
            ("Attack on Titan S03", ("Attack on Titan", 3)),
            ("Re:ZERO -Starting Life in Another World- Season 3", ("Re:ZERO -Starting Life in Another World-", 3)),
            ("Attack on Titan Final Season", ("Attack on Titan Final Season", None)),
            ("Hello, I am a Witch and my Crush Wants me to Make a Love Potion!", ("Hello, I am a Witch and my Crush Wants me to Make a Love Potion!", None)),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(extract_season_from_title(raw), expected)

    def test_title_season_overrides_default_episode_season_1(self) -> None:
        clean_title, title_season = extract_season_from_title("Black Clover Season 2")
        self.assertEqual(clean_title, "Black Clover")
        self.assertEqual(title_season, 2)
        episodes = [{"season": 1, "number": i} for i in range(1, 10)]
        season, ep, ep_range, total = _compute_season_and_episode(
            {"season": "FALL"}, episodes, clean_title, None, None, title_season=title_season
        )
        self.assertEqual(season, 2)
        self.assertEqual(ep, 9)
        self.assertEqual(ep_range, "01 - 09")
        self.assertEqual(total, 9)


class FormatterTests(unittest.TestCase):
    def test_format_caption_escapes_html(self) -> None:
        info = AnimeInfo(
            title="Fate/Zero <Special> & More",
            season=1,
            episode=9,
            episodes_range="01 - 09",
            total_episodes=9,
            poster_url="https://example.com/p.jpg",
            genres=["Action", "Fantasy"],
            year="2026",
            status="Airing",
            rating="8.1",
            language="Hindi Subbed",
            release_season="Fall",
            page_url="https://anime.anihome.org/hin/anime/fate-zero",
        )
        rendered = format_caption(config.DEFAULT_CAPTION_TEMPLATE, info)
        self.assertIn("<blockquote><b>〄 Fate/Zero &lt;Special&gt; &amp; More •</b></blockquote>", rendered)
        self.assertEqual(rendered.count("<blockquote>"), 1)
        self.assertIn("<b>╭━━━━━━━━━━━━━━━━━━━━━", rendered)
        self.assertIn("➣ Season: 01", rendered)
        self.assertIn("➣ Episodes: 09 [ Latest Episode ]", rendered)
        self.assertIn("➣ Genres : Action, Fantasy", rendered)
        self.assertIn('<a href="https://t.me/DarkSoulAcademy">DαɾƙSσυʅAƈαԃҽɱყ</a>', rendered)
        self.assertTrue(rendered.endswith("╰━━━━━━━━━━━━━━━━━╯</b>"))

    def test_truncate_balances_tags(self) -> None:
        long_html = "<b>" + ("A" * 1100) + "</b>"
        out = truncate_telegram_html(long_html, max_len=1024)
        self.assertLessEqual(len(out), 1024)
        self.assertTrue(out.endswith("...</b>"))


class ButtonAndWatcherTests(unittest.TestCase):
    def _make_store(self, tmp_dir: str):
        import storage

        self._orig_settings_file = storage.SETTINGS_FILE
        self._orig_mongo_uri = config.MONGO_URI
        storage.SETTINGS_FILE = Path(tmp_dir) / "settings.json"
        config.MONGO_URI = ""
        return storage.SettingsStore(), storage

    def test_button_color_rotates_every_post(self) -> None:
        from publisher import build_watch_keyboard

        with tempfile.TemporaryDirectory() as tmp:
            store, storage = self._make_store(tmp)
            try:
                styles = [store.next_button_style() for _ in range(4)]
                self.assertEqual(styles, ["primary", "success", "danger", "primary"])
                kb = build_watch_keyboard("Watch Now", "https://anime.anihome.org/hin/anime/test", styles[1])
                self.assertEqual(kb.inline_keyboard[0][0].style, "success")
            finally:
                storage.SETTINGS_FILE = self._orig_settings_file
                config.MONGO_URI = self._orig_mongo_uri

    def test_watchlist_crud_and_auto_post(self) -> None:
        import watcher

        with tempfile.TemporaryDirectory() as tmp:
            store, storage = self._make_store(tmp)
            try:
                store.set_channel_ids(["-1001234567890"])
                added = store.upsert_watch_item(
                    {
                        "key": "hin:black-clover-season-2-hindi-subbed",
                        "url": "https://anime.anihome.org/hin/anime/black-clover-season-2-hindi-subbed",
                        "title": "Black Clover",
                        "last_season": 2,
                        "last_episode": 9,
                    }
                )
                self.assertTrue(added)

                new_info = AnimeInfo(
                    title="Black Clover",
                    season=2,
                    episode=10,
                    episodes_range="01 - 10",
                    total_episodes=10,
                    poster_url="https://example.com/bc.jpg",
                    genres=["Action"],
                    year="2026",
                    status="Airing",
                    rating="8.8",
                    language="Hindi Subbed",
                    release_season="Fall",
                    page_url="https://anime.anihome.org/hin/anime/black-clover-season-2-hindi-subbed",
                )
                self.assertTrue(watcher.is_newer_episode(new_info, 2, 9))
                self.assertFalse(watcher.is_newer_episode(new_info, 2, 10))

                mock_bot = AsyncMock()
                mock_bot.send_photo = AsyncMock()
                mock_bot.send_message = AsyncMock()

                async def _run_checks():
                    with (
                        patch.object(watcher, "fetch_anime_info", AsyncMock(return_value=new_info)),
                        patch.object(watcher, "fetch_schedule_entries", AsyncMock(return_value=[])),
                    ):
                        # With delay > 0, first detection schedules pending_post instead of posting immediately
                        store.set_post_delay(120)
                        res_sched = await watcher.check_watchlist_once(mock_bot, store, notify_owner=False)
                        self.assertEqual(len(res_sched["posted"]), 0)
                        self.assertEqual(len(res_sched["scheduled"]), 1)
                        self.assertIsNotNone(store.watched_anime[0].get("pending_post"))

                        # Simulate delay elapsed -> now posts to channel
                        pending = dict(store.watched_anime[0]["pending_post"])
                        pending["post_at"] = 1
                        store.update_watch_item_fields("hin:black-clover-season-2-hindi-subbed", {"pending_post": pending})
                        res1 = await watcher.check_watchlist_once(mock_bot, store, notify_owner=False)
                        self.assertEqual(len(res1["posted"]), 1)
                        self.assertEqual(store.watched_anime[0]["last_episode"], 10)
                        self.assertIsNone(store.watched_anime[0].get("pending_post"))

                        # Second run with same episode must NOT double-post
                        res2 = await watcher.check_watchlist_once(mock_bot, store, notify_owner=False)
                        self.assertEqual(len(res2["posted"]), 0)

                asyncio.run(_run_checks())

                removed = store.remove_watch_item("1")
                self.assertIsNotNone(removed)
                self.assertEqual(len(store.watched_anime), 0)
            finally:
                storage.SETTINGS_FILE = self._orig_settings_file
                config.MONGO_URI = self._orig_mongo_uri

    def test_duration_parser_and_schedule_wakeup(self) -> None:
        from scraper import ScheduleEntry, find_schedule_for_anime
        from storage import format_duration, parse_duration_seconds
        import watcher

        self.assertEqual(parse_duration_seconds("0"), 0)
        self.assertEqual(parse_duration_seconds("instant"), 0)
        self.assertEqual(parse_duration_seconds("45s"), 45)
        self.assertEqual(parse_duration_seconds("5m"), 300)
        self.assertEqual(parse_duration_seconds("1h 30m"), 5400)
        self.assertIsNone(parse_duration_seconds("abc"))
        self.assertEqual(format_duration(0), "Instant (0s)")
        self.assertEqual(format_duration(5400), "1h 30m")

        entries = [
            ScheduleEntry(anime_id=195604, episode=10, airing_at=2000, title="Black Clover Season 2"),
            ScheduleEntry(anime_id=207191, episode=9, airing_at=900, title="Witch"),
        ]
        found = find_schedule_for_anime(entries, 195604, "Black Clover", last_episode=9)
        self.assertIsNotNone(found)
        self.assertEqual(found.episode, 10)

        wake_future = watcher.compute_next_wakeup_seconds(
            [{"last_episode": 9, "scheduled_episode": 10, "next_airing_at": 1500}],
            now_ts=1000,
        )
        self.assertEqual(wake_future, 500)

        wake_pending = watcher.compute_next_wakeup_seconds(
            [{"last_episode": 9, "pending_post": {"post_at": 1042}}],
            now_ts=1000,
        )
        self.assertEqual(wake_pending, 42)

    def test_start_menu_keyboard_and_watchlist_view(self) -> None:
        import bot as bot_mod

        with tempfile.TemporaryDirectory() as tmp:
            store, storage = self._make_store(tmp)
            try:
                store.upsert_watch_item(
                    {
                        "key": "hin:test-anime",
                        "url": "https://anime.anihome.org/hin/anime/test-anime",
                        "title": "Test Anime",
                        "last_season": 1,
                        "last_episode": 5,
                    }
                )
                menu_text = bot_mod.build_main_menu_text(store)
                kb = bot_mod.build_main_menu_keyboard(store)
                all_callbacks = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertIn("Watchlist:</b> <code>1</code>", menu_text)
                self.assertIn("menu:post", all_callbacks)
                self.assertIn("menu:watch", all_callbacks)
                self.assertIn("menu:watchlist", all_callbacks)
                self.assertIn("menu:setcaption", all_callbacks)
                self.assertIn("menu:togglemode", all_callbacks)
                self.assertIn("menu:setapi", all_callbacks)

                wl_text, wl_kb = bot_mod._build_watchlist_view(store)
                wl_callbacks = [b.callback_data for row in wl_kb.inline_keyboard for b in row]
                self.assertIn("Test Anime", wl_text)
                self.assertIn("unwatch:1", wl_callbacks)
                self.assertIn("menu:home", wl_callbacks)
            finally:
                storage.SETTINGS_FILE = self._orig_settings_file
                config.MONGO_URI = self._orig_mongo_uri

    def test_startup_notification_sent_to_owner(self) -> None:
        from types import SimpleNamespace
        import bot as bot_mod

        orig_owners = config.OWNER_IDS
        with tempfile.TemporaryDirectory() as tmp:
            store, storage = self._make_store(tmp)
            try:
                config.OWNER_IDS = [123456]
                mock_bot = AsyncMock()
                mock_bot.send_message = AsyncMock()
                fake_app = SimpleNamespace(bot=mock_bot, bot_data={"store": store})
                asyncio.run(bot_mod._send_startup_notification(fake_app))
                mock_bot.send_message.assert_awaited_once()
                kwargs = mock_bot.send_message.await_args.kwargs
                self.assertEqual(kwargs["chat_id"], 123456)
                self.assertIn("Bot Restarted", kwargs["text"])
            finally:
                config.OWNER_IDS = orig_owners
                storage.SETTINGS_FILE = self._orig_settings_file
                config.MONGO_URI = self._orig_mongo_uri

    def test_render_api_base_persistence_and_menu(self) -> None:
        import bot as bot_mod
        import scraper

        with tempfile.TemporaryDirectory() as tmp:
            store, storage = self._make_store(tmp)
            try:
                updated = store.set_api_base("https://anihome-guj8.onrender.com/")
                self.assertEqual(updated, "https://anihome-guj8.onrender.com")
                scraper.set_runtime_api_base(updated)
                self.assertEqual(scraper.get_api_base(), "https://anihome-guj8.onrender.com")

                with self.assertRaises(ValueError):
                    store.set_api_base("not-a-url")

                text, kb = bot_mod._build_api_menu_view(store)
                cbs = [b.callback_data for row in kb.inline_keyboard for b in row]
                self.assertIn("anihome-guj8.onrender.com", text)
                self.assertIn("menu:changeapi", cbs)
                self.assertIn("menu:autodetectapi", cbs)
                self.assertIn("menu:testapi", cbs)
                self.assertIn("menu:resetapi", cbs)
            finally:
                scraper.set_runtime_api_base(None)
                storage.SETTINGS_FILE = self._orig_settings_file
                config.MONGO_URI = self._orig_mongo_uri


if __name__ == "__main__":
    unittest.main()
