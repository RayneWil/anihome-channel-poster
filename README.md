# AniHome Channel Poster Bot

An owner-only Telegram bot that takes an `anihome.org` anime page URL, automatically detects the **Title**, **Season**, **Episode**, and **Poster**, formats them into your custom caption template, attaches a **Watch Now** inline button linking back to the page, and posts it directly to your Telegram channel.

Built for **Render** free-tier deployment out of the box (includes an HTTP `/health` check server on `$PORT` and `render.yaml`).

---

## Features

- **Interactive `/start` Dashboard**: Manage posting, Auto-Post Watchlist, captions, button text, channel IDs, mode, and intervals with inline buttons — no need to type commands repeatedly.
- **Automatic AniHome Metadata Detection**: Queries the AniHome backend API with SEO HTML prerender fallback to extract Title, Season (automatically pulling season numbers out of titles like `Black Clover Season 2`), Latest Episode, Episode Range, Poster, Genres, Year, Status, Rating, and Language.
- **Schedule-Aware Auto-Post Watcher (`/watch`)**: Reads AniHome's `/api/schedule` to know exactly when the next episode of each watched anime arrives. Once the new episode is live on AniHome, it waits your configured **Post Delay** (preset or custom time like `5m`, `30m`, `1h 30m`, or `0` for instant) and automatically posts it to your channel!
- **Rotating Colored Watch Button**: Automatically cycles Telegram inline button colors (`primary` Blue → `success` Green → `danger` Red) on every post so no two consecutive posts have the same button color.
- **Custom Caption Engine (`/set`)**: Set any HTML caption template directly from Telegram (including replying `/set` to an existing formatted message) or via `CAPTION_TEMPLATE` in Render environment variables.
- **Owner-Only Access**: Strictly restricted to your `OWNER_ID`.
- **Optional Episode/Season Override**: Auto-detects the latest season/episode by default, or lets you specify `<url> S02E05`, `<url> ep 5`, or `?season=2&ep=5`.
- **Direct Post or Preview Mode**: Posts directly to your channel by default; switch anytime with `/mode` or `/preview <url>`.
- **Reliable Poster Delivery**: Uploads via URL first and automatically falls back to direct byte upload if Telegram fails to fetch the remote image.
- **Render-Ready**: Runs an embedded HTTP health endpoint on `0.0.0.0:$PORT` alongside Telegram polling. *(Tip: On Render free tier, ping `/health` every 5–10 minutes with UptimeRobot and set `MONGO_URI` so your watchlist stays awake and persistent 24/7.)*

---

## Deploy on Render

1. Fork or connect this repository (`RayneWil/anihome-channel-poster`) on [Render](https://render.com/).
2. Create a **New Web Service** (or use **Blueprint** with `render.yaml`).
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `python main.py`
   - **Health Check Path**: `/health`
3. Add the required **Environment Variables**:
   - `BOT_TOKEN`: Your Telegram bot token from `@BotFather`
   - `OWNER_ID`: Your numeric Telegram user ID (e.g. from `@userinfobot`)
   - `CHANNEL_ID`: Target channel ID (e.g. `-1001234567890`) or `@channelusername`
   - `BUTTON_TEXT`: `Watch Now` *(optional, defaults to `Watch Now`)*
   - `CAPTION_TEMPLATE`: *(optional)* Your custom HTML caption template (`\n` for newlines)
   - `MONGO_URI`: *(optional)* MongoDB URI if you want `/set`, `/setbutton`, and `/setchannel` edits from Telegram to persist across Render restarts
4. Make sure your bot is added as an **Administrator** in your Telegram channel with **Post Messages** permission.

---

## Bot Commands

| Command | Description |
| :--- | :--- |
| `/start` | Show bot status, active channel, mode, watchlist count, and commands |
| `/help` | Usage guide and episode/season override examples |
| `/watch <url>` | Add an anime to the Auto-Post Watchlist for automatic new-episode posts |
| `/watchlist` | List all currently watched anime and their latest posted episode |
| `/unwatch <num\|name>` | Remove an anime from the Auto-Post Watchlist |
| `/checknow` | Immediately check AniHome schedule and watched anime |
| `/delay <time>` | Set post delay after episode detection (e.g. `0`, `5m`, `1h 30m`) |
| `/set <template>` | Set a custom HTML caption template (or reply `/set` to any message) |
| `/template` | View current caption template and all placeholders |
| `/resettemplate` | Reset caption template back to default |
| `/setbutton <text>` | Change the inline button label (default: `Watch Now`) |
| `/setchannel <id>` | Update target channel ID(s) |
| `/setrender <url>` | View, change, or auto-detect the AniHome Render backend URL |
| `/mode` | Toggle between **Auto-Post** and **Preview & Confirm** |
| `/post <url>` | Fetch and post an AniHome link |
| `/preview <url>` | Preview the poster, caption, and button before posting |

### Available Caption Placeholders

| Placeholder | Example |
| :--- | :--- |
| `{title}` | `Hello, I am a Witch and my Crush Wants me to Make a Love Potion!` |
| `{season}` / `{season_num}` | `01` / `1` |
| `{episode}` / `{episode_num}` | `09` / `9` |
| `{episodes}` | `01 - 09` |
| `{total_episodes}` | `9` |
| `{season_episode}` / `{se}` | `S01E09` |
| `{genres}` | `Fantasy, Romance` |
| `{language}` | `Hindi Subbed` |
| `{year}` | `2026` |
| `{status}` | `Airing` |
| `{rating}` | `7.5` |
| `{release_season}` | `Fall` |
| `{url}` | Submitted AniHome URL |

---

## Run Locally

```bash
git clone https://github.com/RayneWil/anihome-channel-poster.git
cd anihome-channel-poster
cp .env.example .env
# Edit .env with BOT_TOKEN, OWNER_ID, and CHANNEL_ID
pip install -r requirements.txt
python main.py
```
