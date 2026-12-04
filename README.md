# AniHome Channel Poster Bot

An owner-only Telegram bot that takes an `anihome.org` anime page URL, automatically detects the **Title**, **Season**, **Episode**, and **Poster**, formats them into your custom caption template, attaches a **Watch Now** inline button linking back to the page, and posts it directly to your Telegram channel.

Built for **Render** free-tier deployment out of the box (includes an HTTP `/health` check server on `$PORT` and `render.yaml`).

---

## Features

- **Automatic AniHome Metadata Detection**: Queries the AniHome backend API with SEO HTML prerender fallback to extract Title, Season, Latest Episode, Episode Range, Poster, Genres, Year, Status, Rating, and Language.
- **Custom Caption Engine (`/set`)**: Set any HTML caption template directly from Telegram (including replying `/set` to an existing formatted message) or via `CAPTION_TEMPLATE` in Render environment variables.
- **Inline Watch Button**: Automatically attaches a **`Watch Now`** button linking directly to the submitted AniHome page (customizable via `/setbutton` or `BUTTON_TEXT`).
- **Owner-Only Access**: Strictly restricted to your `OWNER_ID`.
- **Optional Episode/Season Override**: Auto-detects the latest season/episode by default, or lets you specify `<url> S02E05`, `<url> ep 5`, or `?season=2&ep=5`.
- **Direct Post or Preview Mode**: Posts directly to your channel by default; switch anytime with `/mode` or `/preview <url>`.
- **Reliable Poster Delivery**: Uploads via URL first and automatically falls back to direct byte upload if Telegram fails to fetch the remote image.
- **Render-Ready**: Runs an embedded HTTP health endpoint on `0.0.0.0:$PORT` alongside Telegram polling.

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
| `/start` | Show bot status, active channel, mode, and commands |
| `/help` | Usage guide and episode/season override examples |
| `/set <template>` | Set a custom HTML caption template (or reply `/set` to any message) |
| `/template` | View current caption template and all placeholders |
| `/resettemplate` | Reset caption template back to default |
| `/setbutton <text>` | Change the inline button label (default: `Watch Now`) |
| `/setchannel <id>` | Update target channel ID(s) |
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
