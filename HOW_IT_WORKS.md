# Next Pump Radar Automation - How It Works

## 1) What this project does

This automation listens to Telegram group messages and turns them into formatted posts.

Pipeline:

1. `telegram_group_listener.py` listens to new messages from `@signalsolanaby4am`.
2. Message is parsed and mapped to:
   - **large template** (`📡 Radar Found One`) for full signal posts
   - **small template** (`Next Pump Alert 📡`) for short reply updates
3. Optional KOL enrichment runs through `gmgn_kols.py` (via GMGN holders API data).
4. Final formatted text is appended to `telegram_messages_modified.log`.
5. Queue worker posts to X using Node script `x_poster.mjs` (CloakBrowser + humanize).

---

## 2) Files and roles

- `telegram_group_listener.py`
  - Main listener
  - Parsing, template rendering, queue/worker, dedup, cooldown, auto-post trigger
- `gmgn_kols.py`
  - Opens GMGN token page with Playwright (Python)
  - Pulls KOL twitter usernames and returns tags
- `x_poster.mjs`
  - Posts to X with `cloakbrowser` using persistent profile + `humanize: true`
- `telegram_messages.log`
  - Raw listener logs
- `telegram_messages_modified.log`
  - Final formatted posts (text only)

---

## 3) Queue, dedup, and safety

The listener is configured to avoid duplicates and overlap:

- **Queue**: every incoming message is queued
- **Single worker**: one worker processes items one-by-one
- **Dedup by Telegram message id**: skips already queued/processed ids
- **Dedup by formatted text hash**: skips duplicate X post content
- **Timeouts**:
  - per-queue-item timeout
  - per-X-post timeout
- **Post cooldown**:
  - minimum delay between two X posts (default 300 seconds / 5 minutes)

---

## 4) Social links behavior

Social extraction is filtered to keep cleaner output:

- Prefers links from `Socials` section
- Keeps best candidates (Telegram/X/Website)
- Drops noisy links like X search pages and common non-social explorer/trading links

---

## 5) Small vs large template logic

- **Small template** is used when message matches move-update pattern like:
  - `x3.4 in 2h:10m`
  - `From $149,164 ↗ $508,763`
- Small alerts are usually replies, so token info (CA/name) is taken from replied message when needed.
- **Large template** is used for full signal messages and includes richer fields + optional KOL tags.

---

## 6) Setup (one-time)

From project directory:

```bash
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
npm install
```

Setup X login profile once:

```bash
npm run x:setup
```

---

## 7) Run daily

Run only the main listener:

```bash
python telegram_group_listener.py
```

This starts everything:
- Telegram listening
- Formatting
- KOL enrichment (if enabled)
- Queue processing
- Auto posting to X

---

## 8) Important environment variables

In `.env` (or shell env):

- `TG_API_ID`, `TG_API_HASH` (required)
- `TG_TARGET_GROUP` (default `@signalsolanaby4am`)
- `TG_ENABLE_KOL_FETCH` (`1`/`0`)
- `TG_KOL_TAG` (default `renowned`)
- `TG_KOL_TIMEOUT_MS` (default `90000`)
- `TG_ENABLE_X_POSTING` (`1`/`0`)
- `TG_X_POST_TIMEOUT_MS` (default `180000`)
- `TG_X_POST_MIN_INTERVAL_SECONDS` (default `300`)
- `TG_WORKER_ITEM_TIMEOUT_MS` (default `240000`)
- `TG_X_POST_SCRIPT` (default `x_poster.mjs`)

For X posting text, listener passes generated content via `POST_TEXT` automatically.

---

## 9) Troubleshooting quick tips

- If X setup fails, run again:
  - `npm run x:setup`
- If Node deps changed:
  - `npm install`
- If Python deps changed:
  - `pip install -r requirements.txt`
- If nothing posts to X, check:
  - `TG_ENABLE_X_POSTING=1`
  - existing login profile from setup
  - logs in terminal for timeout/errors

