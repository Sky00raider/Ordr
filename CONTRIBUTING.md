# Working on Ordr

Read `CLAUDE.md` first. Using Antigravity or another AI tool? Tell it to read `CLAUDE.md` too.

## Setup (Windows, Python 3.11 or newer)

```
git clone https://github.com/Sky00raider/Ordr.git
cd Ordr
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
copy .env.example .env
pytest
```

## Who owns what

Full task list: `docs/TRD.md`, section 1.

| Folder | Owner | Job |
|---|---|---|
| `src/ordr/gate/` | Niranjan | Checks, hash, states, audit log, MCP server |
| `src/ordr/store/` | Niranjan (catalogue: Joel) | Dummy store and demo switches |
| `src/ordr/bot/` | Arya | Webhook, channels (Telegram, Meta), pipeline, outbox sender, LLM loop, voice |
| `src/ordr/matching/` | Arya | Item matching, household defaults |
| `src/ordr/contracts.py` | Niranjan and Arya | Shared types. **Both agree before changing** |
| Phones, accounts, manual tests | Joel | No code folder |
| PPT, video, interviews, submission | Farzin | No code folder |

## Run

One command starts the store, the gate and the bot, in that order:

```
python -m ordr.start            # check .env and ports, then start all three
python -m ordr.start --reset    # fresh database, store and household first
```

- It checks `.env` first, one line per key: `OK` or `MISSING` and the name, never the value. A missing key that `CHANNEL` needs (or `SERVER_KEY`, `INTERNAL_TOKEN`, `SAFE_PHRASE`, the model key) means nothing starts. An `LLM_PROVIDER` line shows the provider and model; an unknown provider, or a model of the other provider, also stops the start. Missing speech keys only turn voice off. Empty `CATALOGUE_PATH` uses the small built-in list, empty `STORE_APP_URL` turns Open in store off.
- It refuses to start if a port it needs is busy, and names the port.
- `--reset` needs `household.local.json`. Copy `household.local.example.json` and put in the real numbers. The real file is gitignored and never printed. Reset refuses while any of 8001 to 8006 is busy, deletes `ordr.db` (and `-wal`, `-shm`), resets the store and makes the household. `bot.db` is kept, so old updates are not replayed.
- Log lines start with `[store]`, `[gate]` or `[bot]`. Ctrl+C stops all three. If one stops on its own, the others are stopped and it says which one died.

### Manual start

The same thing, one terminal each:

```
python -m ordr.store.server      # store: MCP on port 8001, web app on port 8004
python -m ordr.gate.app          # gate, port 8002 (MCP at /mcp, /internal) and agent MCP, port 8005
python -m ordr.bot               # bot: starts the channel in CHANNEL (telegram, meta, vonage or console)
```

Ports. Everything binds to `127.0.0.1`.

| Port | What | Tunnel? |
|---|---|---|
| 8001 | Store (dummy store MCP) | **Never** |
| 8002 | Gate: bot's MCP and `/internal` | **Never** |
| 8003 | Bot webhook (Meta or Vonage) | Yes, for the channel |
| 8004 | Store app (Joel) | Yes, for Open in store |
| 8005 | Agent MCP, for outside AI agents (Phase 2) | Yes, only to demo an agent |
| 8006 | Console channel, dev only (`CHANNEL=console`) | **Never** |
| 8007 | Judge screen, read-only demo view (`python -m ordr.web.judge`) | **Never** |
| 8008 | Ordr home page (`python -m ordr.web`) | Yes, to share the page |
| 8009 | Observability dashboard, read-only (`python -m ordr.web.metrics`). Traffic, errors, latency (avg, P95) and active users, from requests recorded in `METRICS_DB_PATH` (default `metrics.db`). Also `/metrics` in Prometheus format | Only if judges need it off this laptop. No personal data: route templates, tool names, hashed device keys |

**Never tunnel 8001, 8002, 8006 or 8007.** The gate refuses an `AGENT_PORT` of 8001 to 8004. `AGENT_PORT=0` turns the agent endpoint off.

### Store app (the demo store's screen)
`python -m ordr.store.server` also serves the store's web pages on `STORE_APP_PORT` (8004). It runs in the same process as the store's MCP tools, so both show one cart. Open `http://127.0.0.1:8004/` on a phone or laptop: Search, Cart (`/cart`, the stable link for Open in store), Orders and order status (`/orders/IM-100001`). Pages refresh about every second.
- Anyone who opens it can add or remove items. That is the live test of "the cart changed after Confirm": add an item after the asker taps Confirm and the gate must refuse the order.
- Checking out on `/cart` places a demo order, marks it `CONFIRMED`, and empties the cart so queued orders can proceed after Open in store.
- There is no login. A tunnel makes it public to anyone with the link, so tunnel it only for the demo and stop the tunnel afterwards.
- The name is `STORE_APP_NAME`. Keep Swiggy's name, logo and colours out of it. The banner stays.
- Delivery tracking (PRD v1.5 s. 9C): a confirmed order moves `PLACED`, `PACKED`, `OUT_FOR_DELIVERY`, `DELIVERED`, one stage every `DELIVERY_STAGE_SECONDS` (default 20). The order page shows it; the store's `get_delivery_status` tool returns it; the gate's sweep sends each new stage to the asker and approver once.
- `STORE_APP_PORT=0` turns the app off. Set `CATALOGUE_PATH=catalogue.json` to load the full catalogue (about 320 products). To change it, edit the table in `scripts/build_catalogue.py` and run `python scripts/build_catalogue.py`; never hand-edit the 42 original products, the demo and tests use them.

### Ordr's web pages (home page and judge screen)
Neither page is a channel. They cannot confirm, approve or pay: every press stays in the chat.
- `python -m ordr.web` serves the home page on `HOME_PORT` (8008): what Ordr does, steps for approvers and askers with pictures of the real buttons, English and Kannada. Set `BOT_LINK` (a `https://t.me/` link for now, `https://wa.me/` later) to show the chat link and a QR code made at start. Static, no forms, no data, strict CSP. It may be tunnelled.
- `python -m ordr.web.judge` serves the judge screen on `JUDGE_PORT` (8007), for the demo laptop and projector: the current order, its states, the six final checks after Approve (from the audit log), checkout calls, queued orders and the last 10 audit events. It opens `DB_PATH` read-only, binds to 127.0.0.1 only and answers 403 to any request with a proxy or tunnel header. Labels only, never numbers. **Never tunnel 8007.**

Run the gate as one process. Never use `--workers` or start it twice: the per-account locks live in its memory.

**Open in store.** Set `STORE_APP_URL` in `.env` to the demo store app's cart page, as the approver's phone reaches it (the store app's own tunnel, never 8002). The gate checks it at start: `http` or `https`, no spaces, at most 200 characters. Empty means the approver's card has only Approve and Reject. The bot reads the same line.

**Installing the store app (PWA).** The store app installs like an app and opens full screen from the home screen, on the cart.
- **Use a fixed https address.** `STORE_APP_URL` must be https and must not change: a named Cloudflare tunnel or a static ngrok domain. A quick tunnel (`trycloudflare.com`) gets a new address each restart, and the installed app then points at a dead address. Install again after any change of address.
- **Android:** open the `STORE_APP_URL` link in Chrome, tap the menu (three dots), then Install app (or Add to Home screen). Links to the app usually open in it from then on.
- **iPhone:** open the link in Safari, tap Share, then Add to Home Screen. iPhone always opens links in Safari, so open the app from its home-screen icon.
- Offline it shows "No connection". Only the page shell is kept on the phone. The cart and orders always come live from the store.
- **Telegram:** with an https `STORE_APP_URL`, the "Open in store" messages also get a "🛒 Open store" button that opens the cart full screen inside Telegram (Mini App). It is a link only: it never confirms, approves or pays. Phones only: Telegram Web and Desktop show a blank page, because the app may not be put in a frame. Meta, Vonage and console get the link in the text, as before.
- The icons (`src/ordr/store/icons/`) show "DM" for Demo Mart. Make new ones if `STORE_APP_NAME` changes.

**Agent endpoint (Phase 2).** An asker sends "connect AI" and taps Get key. The key is shown once in the chat and only its hash is stored. "disconnect AI" ends it. The approver is told both times. Set `AGENT_PUBLIC_URL` to the 8005 tunnel address plus `/mcp`, so the key message shows the full `claude mcp add` line. How to connect Claude Code and Claude Desktop: `docs/agent-guide.md`.

**Database reset needed after the agent keys change.** It adds a prompt kind, and an existing `ordr.db` still has the old list in its `prompts` check. Stop the gate, delete `ordr.db` (and `-wal`, `-shm`), run setup again.

### Household setup (once)

People are not in `.env`. With the store running, make the household, its approver and its first askers:

```
python -m ordr.setup --approver 91XXXXXXXXXX --approver-label "Niranjan" \
    --asker "Amma,91XXXXXXXXXX,kn,voice" --asker "Lakshmi cook,91XXXXXXXXXX,kn,text"
```

- Numbers are digits only with the country code (Telegram: the chat id from `--whoami`).
- `--asker` is `label,number,lang[,voice|text]`. Up to 5 askers. One approver. A number can be in one household only.
- `--approver-lang` (`en` default, or `kn`) and `--approver-voice` are optional.
- The delivery address is the store's first saved address. The store account is the demo account.
- It refuses to run twice. To start again, stop the gate and delete `ordr.db` (and `ordr.db-wal`, `ordr.db-shm` if present).
- The gate starts without a household, but logs "run `python -m ordr.setup`" and answers no one.

`.env` is shared by the three processes, but each reads only its own names. The bot never needs `SERVER_KEY`, and the code is written so it cannot read it. The bot refuses to start if a key its channel needs is empty.

## Bot setup

The bot needs `INTERNAL_TOKEN` (same value as the gate), the model key and the keys of its channel. `CHANNEL=telegram` is for testing and backup. `CHANNEL=meta` is the WhatsApp demo. `CHANNEL=vonage` is WhatsApp through Vonage's sandbox, a fallback if Meta's test number is not working. `CHANNEL=console` is for development on one laptop, with no provider.

**Model.** `LLM_PROVIDER=gemini` (default) uses Gemini 4 Hydrogen and needs `GEMINI_API_KEY`. `LLM_PROVIDER=claude` uses Claude Opus 5.5 and needs `ANTHROPIC_API_KEY`. `LLM_MODEL` overrides the model and must belong to the chosen provider; empty uses the default. There is no backup model: an API error, refusal or no answer in 20 s gives the asker a fixed "please try again". Keys cost money: set a spending limit. The asker's words and search results go to the chosen provider; on Google's free tier they are used to improve Google's products. `python -m ordr.matching.eval` uses the same settings, so it measures the model the bot runs.

### Telegram (no public URL)

1. In Telegram, talk to `@BotFather`, send `/newbot`, copy the token into `TELEGRAM_BOT_TOKEN`.
2. Run `python -m ordr.bot --whoami`. From each phone, open the bot and send any message. It prints and replies with that chat's id. Use these ids as the numbers in `python -m ordr.setup`. Ctrl+C.
3. Set `CHANNEL=telegram`, start store, gate, then `python -m ordr.bot`. Both phones send "hi" first.

The bot uses long polling and private chats only. Buttons are inline buttons. To change a number later, delete `ordr.db` and run setup again (see above).

### Fixed tunnel address (port 8003)

Quick tunnels (`cloudflared tunnel --url ...`) get a new address on every restart, and each change means editing `BOT_PUBLIC_URL`, restarting the bot and re-entering the webhooks. Use an ngrok static domain instead. One is free with an ngrok account.

1. Sign up at ngrok.com. Install ngrok and run `ngrok config add-authtoken <token>` (the token stays on the laptop, never in git or chat).
2. In the ngrok dashboard, Domains, claim the free static domain. It looks like `<name>.ngrok-free.app`.
3. Start the bot, then: `ngrok http --url=<name>.ngrok-free.app 8003` (older ngrok versions: `--domain=` instead of `--url=`).
4. Put `https://<name>.ngrok-free.app` in `.env` as `BOT_PUBLIC_URL`, and set the webhooks once (Meta: `/webhook`; Vonage: `/vonage/inbound` and `/vonage/status`). They stay valid across restarts.
5. Check: `curl -s -o /dev/null -w "%{http_code}\n" -X POST https://<name>.ngrok-free.app/vonage/inbound` prints `403` (reached the bot, no valid JWT). A `404` from ngrok means the tunnel is down or points at the wrong port.

Tunnel 8003 only on this domain. For the store app (8004, Open in store) use a separate cloudflared quick tunnel: ngrok's free plan shows a warning page to phone browsers, which breaks the tap from the approver's card. Webhooks and Vonage's voice-note fetch are not browsers, so 8003 is fine on ngrok. Telegram needs no tunnel at all (long polling).

### WhatsApp (Meta Cloud API)

1. In the Meta developer dashboard, make a Business app with the WhatsApp product. Use the test number. Add both demo phones as recipients.
2. Put these in `.env`: `META_TOKEN` (a system user token, not the 24 hour test token), `META_APP_SECRET` (App settings, Basic), `META_PHONE_ID` (the phone number ID, not the phone number), and `META_VERIFY_TOKEN` (any string you choose). Set `CHANNEL=meta`.
3. Start store, gate, then `python -m ordr.bot`. It listens on `127.0.0.1:8003` and refuses to start if a Meta key is empty.
4. Start the fixed tunnel to the bot only (see "Fixed tunnel address" below). Its address stays the same across restarts.
5. In Meta, WhatsApp, Configuration, Webhook: Callback URL is `<tunnel address>/webhook`, Verify token is `META_VERIFY_TOKEN`. Click Verify and save. Subscribe to the `messages` field.
6. Both phones send "hi" to the test number first. Without a template, Meta only allows replies within 24 hours of the person's last message.

The webhook checks `X-Hub-Signature-256` on the raw body before reading it and answers 403 if it is wrong. With no `META_APP_SECRET` it answers 403 to everything.

### WhatsApp (Vonage Messages Sandbox)

Live test on 1 Dec, through the ngrok static domain: a typed "language" reached the bot with a valid JWT, the language buttons arrived on the phone, and the tap set the language. Voice notes and the full order flow are not yet tested live. If every send gets 401, the API key or secret in `.env` is wrong: check them against the dashboard (Vonage's account balance call answers 401 too).

1. In the Vonage dashboard, open the Messages API Sandbox and the WhatsApp tab. Copy the sandbox number into `VONAGE_FROM` (digits only, no `+`).
2. **Join step:** from each demo phone (parent and kid), send the join phrase shown on that page to the sandbox number. A phone that has not joined gets a 403 on every send. Both phones must join.
3. Put these in `.env`: `VONAGE_API_KEY`, `VONAGE_API_SECRET`, `VONAGE_SIGNATURE_SECRET` (the dashboard's API settings). Set `CHANNEL=vonage`. The bot refuses to start if one is empty. Secrets may contain `*`, `%` and `^`: paste them as shown.
4. Start the fixed tunnel (see "Fixed tunnel address" below) and put its address in `.env` as `BOT_PUBLIC_URL` (https, no path). Needed for voice notes only. Set it once: the address does not change on restart.
5. Start store, gate, then `python -m ordr.bot`.
6. In the sandbox page set the webhooks: Inbound URL `<tunnel address>/vonage/inbound`, Status URL `<tunnel address>/vonage/status`. Both are POST, JSON.
7. Both phones send "hi" first, then use the bot as usual.

The webhooks carry `Authorization: Bearer <JWT>`. The bot accepts the request only if the JWT is HS256 (nothing else), the signature matches `VONAGE_SIGNATURE_SECRET`, `api_key` is ours, `iat` is within 5 minutes, and `payload_hash` equals the SHA-256 of the raw body. Anything else gets 403, and nothing in the body is read. The two `/vonage/...` routes exist only when `CHANNEL=vonage`. In that mode `/webhook` answers 403 to everything.

Sandbox limits: **1 message per second and 100 per month**, then 429. The bot spaces its sends 1.1 s apart. Count rehearsal messages: the 100 is for the month. A 403 or 422 is a permanent failure for that message: the bot retries it with backoff anyway (the outbox does not read the flag), so fix the cause (join step) rather than wait. A 429 is retried the same way.

Voice notes (shapes from Vonage's OpenAPI spec, not yet tested on a phone):
- **In:** `message_type` "audio" carries `audio.url`. The bot downloads it (https only, 5 MB cap, at most one redirect) and passes it to speech-to-text. Our API key and secret go only to `*.nexmo.com` and `*.vonage.com`, never to a redirect. If the download answers 401 or 403, the log line names the status and host: the media URL may need a different login.
- **Out:** Vonage takes audio by URL only. The bot keeps each OGG Opus voice note in memory for 10 minutes under a random 43-character token and serves it at `BOT_PUBLIC_URL/vonage/media/<token>.opus`. Unknown or expired tokens get 404. Nothing is written to disk. Without `BOT_PUBLIC_URL` the voice note is skipped and the text still goes.
- **Message count:** each voice note is one more sandbox message. A voice-on asker uses about twice as many of the 100 a month. Rehearse with voice off, or on Telegram.

### Console phones (dev only, no provider)

Two terminals act as the asker's and the approver's phones. Same pipeline, outbox and gate as WhatsApp, same limits (3 buttons, 20 characters). Use it to rehearse flows without Meta, tunnels or phones. Not for the demo.

1. Set `CHANNEL=console`. It needs `INTERNAL_TOKEN` and the model key (`GEMINI_API_KEY` by default), no channel keys.
2. Start store, gate, then `python -m ordr.bot`. It listens on `127.0.0.1:8006` and writes a fresh random key to `console.key` (gitignored, removed on exit).
3. In two more terminals, using the numbers from `python -m ordr.setup`:
   ```
   python -m ordr.bot.phone --number 91XXXXXXXXXX    # asker
   python -m ordr.bot.phone --number 91YYYYYYYYYY    # approver
   ```
4. Type a message to send it. Buttons show as `[1] Confirm   [2] Stop`. Typing a number taps a button on the latest button message. `/say 2` sends "2" as text. `/voice note.ogg` sends a local audio file as a voice note (needs `ELEVENLABS_API_KEY` or `STT_API_KEY`). `/contact <number>` shares a contact. Voice notes from the bot show as `[voice note, 14 KB, audio/ogg]`.

Safety: it refuses to start unless bound to `127.0.0.1`. Every request must be signed with the key (HMAC-SHA256 of the body, there is no unsigned path), come from loopback, carry a `127.0.0.1:8006` or `localhost:8006` Host, and carry no proxy or tunnel headers (`X-Forwarded-For`, `CF-Connecting-IP` and the like). Anything else gets 403. Meta's `/webhook` is not mounted in this mode. **Never tunnel 8006.** Keep voice files for `/voice` out of the repo.

### Watching it work

The bot appends every MCP call (tool name, milliseconds, ok) to `mcp_calls.jsonl`, never the arguments. Show it in a second terminal for the demo: `Get-Content mcp_calls.jsonl -Wait`. Logs hold no numbers, tokens or message text. Do not turn on debug logging for `httpx`: Telegram URLs contain the bot token.

## Rules

- One branch per person or task, small pull requests. `main` always passes tests.
- Before pushing: `ruff check . --fix`, `ruff format .`, `pytest`
- If a test in `test_contracts.py` fails, fix the code, not the test. Change it only if the team agreed to change the rule. The webhook test there checks that an unsigned POST gets 403.
- Never commit tokens, phone numbers or voice notes.
