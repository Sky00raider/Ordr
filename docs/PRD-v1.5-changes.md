# Ordr PRD v1.5: changes from v1.4.2

**Date:** 29 Nov 2026, updated 1 Dec 2026. **Base:** `Ordr-PRD-v1.4.md` (v1.4.2). Where this file and v1.4.2 differ, this file wins. Where it is silent, v1.4.2 stands. Plan and prompts: `docs/plan-phase1.md`.

## 1. Summary
- Generic roles: **asker** and **approver**, not only parent and kid.
- Many askers per approver. Each person has their own language and voice setting.
- Voice first: someone who cannot read or type can use Ordr fully with voice notes and taps.
- Full English and Kannada for both roles. The approver is no longer English only.
- A demo store app shows the cart and orders. It is the store, not Ordr, so "WhatsApp only" still holds for Ordr.
- Phase 2 (after Phase 1 is done): any MCP agent, such as Claude, can connect to Ordr. It still cannot buy.
- Speech: ElevenLabs is the default provider for speech-to-text and text-to-speech (event sponsor, credits). Sarvam stays as the fallback (section 5).

## 2. Roles and members
- **Asker:** the person who wants things. Elder parent, cook or house help, anyone who cannot or should not pay. Talks to the bot by voice or text. Taps Confirm or Stop.
- **Approver:** owns the store account, the delivery address and the caps, and pays by UPI. Taps Approve, Reject, Pay, Don't pay.
- No hard-coded types such as "elder" or "cook". The approver gives each asker a **label** ("Amma", "Lakshmi, cook"). Cards say "Order from {label}".
- Behaviour comes from each member's own settings: `lang` (`en` or `kn`) and `voice` (on or off). No special code per type of person.
- In code the roles stay `parent` (asker) and `kid` (approver) for now. New docs say asker and approver.
- **Askers can be any age** (team decision, 1 Dec; reverses 29 Nov). Example: a child asks, a parent approves. The approver adds every asker themselves, so a parent is in the loop from the start, and every order needs their tap. Same data as for any asker, including item memory. Known gap: India's DPDP Rules 2025 (Rule 10) ask for *verifiable* parental consent for children's data and ban behavioural tracking of children; most obligations phase in over about 18 months from Nov 2025 (to verify). Before a real launch: a verifiable-consent step (for example DigiLocker) and a review of item memory for children. If a judge asks, say this.

**Members table** (Niranjan, P0). One row per person: `member_id` (stable, random), `household_id`, `role`, `label`, `number`, `lang`, `voice`, `status`, `created_at`, `joined_at`.
- `status` is one of `invited`, `active`, `removed`, `expired`. Moves: invited to active (Join), removed (No, or the approver removes the invite) or expired (24 h), and active to removed. Nothing else (database trigger).
- One approver per household, plus an optional backup approver (2 Dec, max 2). Up to 5 askers, counting invited and active.
- One number belongs to one household only, counting invited and active. Labels are unique in a household (case blind).
- Removed and expired rows stay for the log. Their number and label are free again.
- Every check uses `member_id` and role, looked up from the number on each call. Never from a tool argument (rule 6).
- Phase 2 must be able to add agent keys as one new table linked to `member_id`, with no change to existing tables.
- `.env` no longer holds `PARENT_NUMBER` and `KID_NUMBER`. A setup command creates the household and the approver: `python -m ordr.setup`. Store account and address are set there too (for the demo, the dummy store's).

## 3. Joining over WhatsApp (P2)
WhatsApp only lets us start a chat if the person messaged us in the last 24 h (no templates in the demo). So:
1. The approver sends **"add"** and Ordr says how to share a contact card. The card gives the person's id: Meta's `wa_id`, or Telegram's `user_id`. The phone number typed in the card is never used. No id (not on WhatsApp, or not a Telegram user): Ordr asks the approver to have them message Ordr first and share the card again.
2. The card opens an `add` prompt for the approver (15 min), after checking the number is in no household and there is room. The approver's next text is taken as the label: cleaned, 1 to 40 characters, unique in the household. A bad or taken label is refused and the prompt stays open. Text with 7 or more digits is never a label (it would show on every card); a typed phone number with no add prompt open gets "share their contact card". "cancel", "stop", "no", "ನಿಲ್ಲಿಸಿ", "ಬೇಡ" or "ರದ್ದು" closes the add prompt. Text with no open add prompt is never read as a name. Only then is the member written, as `invited`.
3. Ordr replies: "Ask {label} to send hi to Ordr within 24 hours." (Voice note too if the approver has voice on.)
4. When that number sends anything, Ordr sends an invite (both languages) with "✅ Join / ಸೇರಿ" / "❌ No / ಬೇಡ". Never the model. The invite is a `join` prompt (section 5, "Presses"). The press counts only from the invited number, on the newest invite, within 24 h of the add.
5. Join moves them to active in the same step as using the prompt. Then "English" / "ಕನ್ನಡ" buttons, then "🔊 Voice on" / "📝 Text only". No: removed. Not accepted in 24 h: expired, and the approver is told.
6. The approver gets "{label} joined." The asker's last setup message says how to place a first order and names the approver ("Step 1 of 2" / "Step 2 of 2" on the setup questions).
7. The approver sends **"remove"** and gets a `remove` prompt: every invited or active asker, numbered, one button each (three per message). The tap does the removal. Removing an asker and stopping their open order are one step, with the normal Stop messages. A removed asker's order that was already approved is blocked at the final check, with zero checkout calls. No name is ever matched from free text.

No asker ever has to type a code.

## 4. Languages (P1)
- Each member picks `en` or `kn` at joining. Sending "language" or "ಭಾಷೆ" (or saying it in a voice note) shows the two buttons again. "voice" or "ಧ್ವನಿ" shows the voice buttons. The word only asks: nothing changes until the member taps a button (rule 2). Typing "English", "ಕನ್ನಡ" or "yes" changes nothing.
- The question "Choose your language. ನಿಮ್ಮ ಭಾಷೆ ಆಯ್ಕೆಮಾಡಿ." is shown in both languages, since the member may not read the current one. The reply comes in the new language.
- Every code-written message exists in both languages (`gate/messages.py`), for both roles. The approver gets their own language too (done in row 2). Each message is rendered in the member's language at send time, so a change counts at once.
- A cart is accepted only if every message that shows it fits in both languages (read-back, sent, approver card, payment).
- Speech-to-text is told the member's language, with code-mix allowed (Kannada with English words).
- The model writes clarifying questions in the asker's language.
- Kannada wording is checked by a native speaker before the demo (P3, Farzin).

## 5. Voice first (P0 to P2)
**Speech provider.** ElevenLabs by default: Scribe for speech-to-text, an ElevenLabs model that supports Kannada for text-to-speech, one chosen voice per language (`ELEVENLABS_VOICE_EN`, `ELEVENLABS_VOICE_KN`). Sarvam is the fallback. Each direction has its own switch (`STT_PROVIDER`, `TTS_PROVIDER`: `elevenlabs` or `sarvam`). If the chosen provider has no key and the other has one, the other is used and one log line says so. Neither key: voice is off and Ordr works by text. Audio is converted to OGG Opus before sending as a WhatsApp voice note. Providers' published accuracy figures are not ours; we quote only what we measure on our own notes.

**Voice in (P0).** A voice note goes to speech-to-text, then Ordr deletes its copy of the audio (the speech provider may keep it under its own policy). Ordr replies "I heard: {transcript}" (code-written frame, transcript as heard), then the model works on the text. A wrong transcript is visible before anything is matched. Limit: 60 s per note. Longer notes get "Please send shorter voice notes".

**Voice out (P1, P2).** For a member with voice on, each message Ordr sends also comes as a voice note of the same text, in their language. P1: read-back and clarifying questions. P2: every status, receipt and error.
- The voice note is text-to-speech of the text already written, with emoji removed and capped at 1,500 characters. Code writes everything except clarifying questions (rule 3 unchanged).
- Prices and item names are read from store data, as in the text.

**Buttons that work without reading (P1).**
- Emoji on every button: "✅ Confirm", "❌ Stop", "✅ Approve and pay", "❌ Reject". 20 characters maximum including emoji. Kannada labels must fit too. The full set in both languages is `LABELS` and `LABELS_KN` in `contracts.py`. Length is counted as UTF-16 code units (`label_units`): the strictest count, so an emoji outside the basic plane counts 2 and each Kannada vowel sign counts 1. No variation selectors. A test checks every label.
- The voice note says what each button does: "Tap the green tick to confirm. Tap the red cross to stop."
- Saying or typing "yes" still never counts (rule 2). The voice note tells them to tap.

**Presses: one mechanism for every button (P1).**
- Every press carries an opaque `ref`. For an order button (Confirm, Approve, Pay, ...) `ref` is the `mandate_id`, as before.
- Every other button (language, voice, join, item choice) carries a `prompt_id` from the gate's `prompts` table: `prompt_id` (random), `member_id`, `kind` (`lang`, `voice`, `join`, `choice`), `payload_json`, `created_at`, `expires_at`, `used_at`.
- A prompt press counts only if it comes from that prompt's member (invited for `join`, active for every other kind), the prompt is not used, not expired and the newest of its kind for that member, and the action fits the kind. An `add` prompt is answered by the approver's next text (the label) with the same checks. `remove` buttons carry an option, like `pick`. A handler that refuses rolls back, so the prompt stays unused. Marking it used is part of the same atomic update as the change it makes. This check lives in one place in the gate (rule 6).
- Expiry: `lang`, `voice` and `join` 24 h. `choice` 15 min, as long as the search results it came from.

**Tap choices for unclear items (P1).**
- When an item is unclear, the model asks with up to 3 options taken from its search results, plus "🎤 Say again". More than 3: a WhatsApp list (up to 10 rows). Telegram: inline buttons.
- The model offers options through a bot-side `ask_choice` step. It only sends a question; it is not an Ordr MCP tool, so rule 4 still holds (five tools on the server).
- **The gate holds choice prompts.** The bot asks the gate to make one from the item IDs the model picked. The gate takes each option (`sku_id`, `spin_id`, label) from this household's search cache (last 15 minutes) and refuses any other. Labels are written by code from the store's product name and pack size, never by the model.
- A choice press (`pick:{prompt_id}:{n}`) goes to code, never the model, like every press (rule 2). The gate resolves option `n` from the stored prompt, so the model never supplies the chosen ID. The bot then tells the model a fixed sentence: "The asker chose: {store name, pack}, sku {sku_id}."
- A choice press can never Confirm, Approve or pay. `prepare_order` still refuses an item ID not seen in a search in the last 15 minutes (rule 5).
- Two rounds of questions at most per order. After that: "Please say the order again."

**Add item on the read-back (1 Dec, P1).**
- The asker's read-back has 3 buttons: "✅ Confirm", "➕ Add item", "❌ Stop". Kannada label must fit 20 units.
- "➕ Add item" is an order button (`ref` = `mandate_id`, asker only, mandate must be this asker's and `PREPARED`). The press goes to code (rule 2). It opens an `add` window for that mandate (10 min) and sends fixed text plus voice: "Say or type what to add. The items above stay."
- The asker's next voice note or text goes to the model as usual. While the window is open, the model calls `prepare_order` with only the new items. The gate adds them to the old mandate's lines itself (same item: quantities add), so the model cannot drop or change an old item. Then the normal path: search cache check (rule 5), replace the asker's own draft, caps, new `mandate_id`. Old buttons stop working.
  - Built as: the window is an unused `add` prompt for the asker (payload `add_to` = the mandate_id), checked to be at most 10 min old, so there is no schema change. `Gate.prepare_order` uses it in the same transaction as the replace. Only new items count: an item already on the list (same `sku_id` and `spin_id`) is ignored and keeps its old quantity. Changing a quantity is plain speech (a normal replace), not Add item. If nothing new is left, the gate sends "Those items are already on your order. Nothing changed." (text and voice) and keeps the order and the window as they were. Rule 5 is checked on the new items only. The old read-back stays valid until the new one exists: while the store cart is exactly the old mandate's, the merged list is tried in the store cart first and the caps and checks run on what the store reads back. If any fails, the old lines are written back and the cart must hash like the old mandate again; the old mandate stays `PREPARED` with working buttons, the window stays open, and the asker gets "Adding that goes over the limit of {cap}. Your order above is unchanged." (or a general "I could not add that" text). If the old lines cannot be put back and checked, the old order is ended and the asker told. The old lines come from the old mandate's own `request_json` (the gate holds them, the model never types them), so they are not searched again; the store's cart read-back after the fill still checks stock and price for every line. An agent key and a reorder never use the window.
- The new read-back is code-written from the gate's own diff: "Added: {items}. Now {n} items, total {total}." then the full list in text. The voice note speaks only the added lines, the new total and the buttons, not the whole list.
- Saying "also add milk" without the button still works as before (model resends the full list, normal read-back).
- Only before Confirm. After Confirm the asker has "✏ Change" and Stop (section 9E, 2 Dec).

**Not clunky.** Each step is one voice note plus one text with buttons. Never a run of 4 messages.

## 6. One open order per approver, and a queue (P2)
The approver has one store cart. Only one order can be in it.
- While another asker's order is open (any state that is not an end state in `contracts.py`: `WAITING_FOR_CART` through `PLACED_PENDING_PAYMENT`), a new order is **held in Ordr** (state `HELD`), not in the store cart.
- **An unreviewed `NEEDS_REVIEW` holds new orders** (changed 2 Dec, section 9E; was: refused with `needs_review`). The asker hears "I have kept your order. Your family must first check the last order in the store app." Nothing goes in the store cart and nothing is released until the approver taps "I have checked it": then the held orders are released as usual (searched again, read back, Confirm). The last order may have been placed, so the approver checks it first; that is what stops a duplicate.
- The held order is the asker's matched item list (`sku_id`, `spin_id`, `qty`, `heard_as`). Nothing is filled and nothing is priced yet.
- The asker hears: "Your order is in line. I will tell you when it is your turn." The approver's card shows "1 more order waiting".
- When the open order ends, Ordr takes the oldest held order, searches each item again (rule 5), fills the cart and sends the normal read-back. The asker taps Confirm as usual. No new pricing logic: the read-back and all checks are the same as now. An item that is gone or out of stock ends that held order ("not available"), never a swap, and the next one gets its turn.
- One open or held order per asker: an asker with an order past the read-back, or already held, is refused (`order_already_open`). At most 3 held per approver (`queue_full`). The asker can Stop a held order. A held order expires `mandate_ttl_minutes` after it was held. Removing an asker stops their held order.
- Rule 7 is unchanged: the approver's own items in the cart still need their tap before Ordr replaces them.
- **Leftover carts (1 Dec, after test sheet checkpoint 2).** When an order that Ordr put in the store cart ends without going ahead (Stop, Reject, a cap, a failed read-back such as below the store minimum, expiry), Ordr empties the store cart with `clear_cart`, but only if the cart is still exactly the items Ordr wrote. Anything the approver added or changed is theirs and is left alone (rule 7). Each ended order is looked at once (audit `store_cart_cleared` or `store_cart_kept`). Not emptied: `BLOCKED` (left for the approver to look at), `HANDED_OFF` (theirs now), and ends after checkout.
- **After "Not now"**, releases for that store account pause for 30 minutes, or until the sweep sees the store cart empty, whichever comes first. At most one Replace prompt per 30 minutes. New orders in the pause are held too. The held askers hear nothing new; their orders still expire normally.

## 7. Item memory and reorder
**Memory (P2).** Defaults are kept **per asker**, not per household (the cook's "the usual" is not Amma's). Same rules as v1.4.2 section 6A, except when it is saved: after delivery, on the asker's All OK or 24 h after "Did everything arrive?" with no answer, never for an item reported as a problem (section 9D, 1 Dec; it was on Confirm). Used only if found in a fresh search and in stock, always shown in the read-back, cleared with "forget". A default is the **product** (brand and pack), not the quantity (1 Dec): "milk" means the usual milk, 1 packet unless the asker says a number. The saved quantity is used only for "the usual" or "same as before".

**Reorder (P3).** "Same as last time" or "ಹಿಂದಿನ ಸಲದ ಹಾಗೆ": take this asker's last `PAID` order, search each item again, normal read-back. Missing or changed items are asked about, never swapped.

## 8. Reminder (P3)
If the approver has not acted within a new policy key `approver_reminder_minutes` (demo: 10), one reminder goes to the approver and the asker hears "Still waiting for {approver label}." There is never a second reminder and never an automatic approval.

## 9. Demo store app (P0, Joel, built)
- Web pages served by the dummy store on port 8004: home (`/`), search (`/search`), aisles (`/categories`, `/c/{aisle}`), cart (`/cart`), orders (`/orders`) and order status (`/orders/{id}`). One page shell that switches views in the browser, so it feels like an app: bottom tab bar, add buttons that turn into - qty +, a pack picker sheet, a floating cart bar, light and dark. Working name "Demo Mart". It refreshes by itself (polling about every second) and says "Cart updated outside this app" when the AI or another screen changes the cart.
- Catalogue (2 Dec): about 320 made-up products in 24 aisles in `catalogue.json`, built by `scripts/build_catalogue.py`. The 42 original products keep their ids and prices. Pictures are drawn icons per aisle, no product photos or real brands. English and Kannada keywords. Groceries and essentials only.
- Search (2 Dec): each word must start a word of the product (name, keyword, brand), name hits rank first, ties keep catalogue order. "oil" no longer finds "boiled". Same ranking for the MCP `search_products` tool and the app.
- Bill (2 Dec): small cart fee Rs 20 when the item total is under Rs 99, store minimum lowered from Rs 99 to Rs 49. The demo order (Rs 345) is unchanged. Fees stay out of the cart hash (rule 10).
- It shows the approver's store account, the same cart the MCP tools fill. Anyone using it can add or remove items: that is the live tamper test.
- "Open in store" (N8, P2) links the approver to this app's cart page.
- Own name and colours. No Swiggy logo, colours or badge. Top banner: "Demo store modelled on Swiggy Instamart's published MCP tools. Not affiliated with Swiggy. No real orders."
- Phone width first. No login. Runs on its own port so only the app is tunnelled, never the gate (8002) or the store's MCP.
- This is the store's UI, not Ordr's. Ordr's users still use only WhatsApp.
- **Installable, opens without a browser (1 Dec, P2).** The store app is a PWA: manifest, icon, service worker, opens full screen from the home screen. On Telegram, "Open in store" also gets a Mini App button (`web_app`) that opens the cart full screen inside Telegram (phones only: the page may not be framed, so Telegram Web and Desktop show it blank). The button is a link only: it never confirms, approves or pays (rule 2). Android usually opens the link in the installed PWA; iPhone always opens Safari, so iPhone users open it from the home-screen icon. WhatsApp has no Mini App, so it stays a link there.
- **Needs a fixed https address** for the store app. Not ngrok's free plan: its warning page breaks the app on phones (ngrok's one free static domain goes to the bot, 8003). Options: Tailscale Funnel (free, fixed `*.ts.net` address, no warning page) or a named Cloudflare tunnel on our own domain. A quick tunnel changes address on restart and breaks the installed app. No native Android app (Bubblewrap) in this build.

## 9B. Payment page in the store app (1 Dec, P2)
- **The store takes the money, not Ordr.** After the order is placed and re-read (rule 9), the approver's payment message has "💳 Pay ₹{total}" (code-written, both languages) and "❌ Don't pay". On Telegram, Pay opens the store's payment page as a Mini App; elsewhere it is a link. The page is the store's `bridgeUrl` for that payment, served by the demo store app: `/pay/{paasId}`.
- **Razorpay test mode** when `RAZORPAY_KEY_ID` and `RAZORPAY_KEY_SECRET` (test keys, `rzp_test_`) are set: the page opens Razorpay Checkout (UPI, cards, netbanking). No real money. The store server creates the Razorpay order for the store's own total, verifies the checkout signature with the secret, and fetches the payment from Razorpay before marking it paid. The amount always comes from the store order, never from the page.
- **Simulated UPI** when no keys are set: the store's own page (choose GPay, PhonePe, Paytm or card, enter any PIN, success). The demo never depends on Razorpay being up.
- **Ordr learns the result only from the store:** the gate polls `check_payment_status` for orders in `PLACED_PENDING_PAYMENT` and moves them to `PAID` on a terminal success, then sends the receipt. Nothing the page or the chat says counts as paid. Failure or timeout: `UNPAID`, as today.
- "❌ Don't pay" stays a chat press (rule 2). Without an https `STORE_APP_URL`, the old in-chat "💳 Pay" (simulated PIN) is used.
- Claims: say "Razorpay test mode" and "no real money". Never "real payments".
- As built (1 Dec):
  - Store app `GET /pay/{paasId}` is the page; `GET /api/pay/{paasId}` gives order id, items and total from the store order (query string ignored). `bridgeUrl` is `<STORE_APP_URL origin>/pay/{paasId}` when that is https.
  - `paasId` is random (`paas` + 16 hex), so a payment page cannot be guessed.
  - Razorpay mode (`src/ordr/store/razorpay.py`): only `rzp_test_` keys start; one key without the other also refuses. The Razorpay order is made by the store server for the store total, once per payment. Paid only if: the checkout's order id is the one the store made, the HMAC SHA256 signature matches (constant-time compare), and the payment fetched from Razorpay has that order id, the store amount, INR, and `captured` or `authorized`. Razorpay down: not paid. In Razorpay mode the simulated PIN (page and the chat's `/demo/pay`) is off. The secret is a `SecretStr` and never logged.
  - Simulated mode: GPay, PhonePe, Paytm or card, any 4 to 6 digits (shape checked, never kept). The PIN only marks the store payment `SUCCESS`; the order stays `PENDING_PAYMENT` until the gate's `confirm_order`.
  - Page labels: the CLAUDE.md demo store label, then "Razorpay test mode. No real money." or "Simulated payment. No real money." No Swiggy branding. The page closes itself inside Telegram after paying.
  - Gate: the payment sweep also polls every `PLACED_PENDING_PAYMENT` order before its window ends and calls the existing `_complete` (confirm, re-read, one atomic move to `PAID`, receipts) only on the store's terminal success. Pending, failure or a silent store change nothing until the window ends; then `UNPAID` or `NEEDS_REVIEW` as before. Polls run under the account lock, so repeats send one receipt. A Stop, or a Pay press while the page is on, never marks paid.
  - Message: text "Test payment, no real money. Pay here: {url}" (en, kn; kn marked `TODO(Farzin)`), button "❌ Don't pay". The link is built by the gate from `STORE_APP_URL` and the stored `paasId`, never from the store's answer or the model. Telegram: "💳 Pay ₹{total}" is a Mini App (`web_app`) button under Don't pay, through the same link path as 9D's Report to store; it has no callback, so it can never be a press. WhatsApp cannot mix a link button with reply buttons, so there the link is in the text and Don't pay is a reply button. The receipt says "store's payment page, no real money".
  - The link must fit a 12-item message: at most 64 characters (origin up to 39). A longer link, or no https `STORE_APP_URL`: the old in-chat Pay (simulated PIN), unchanged.
  - Known gap: after Don't pay or Stop the store payment stays open (no cancel tool) until the store expires it after 5 minutes. A payment made on the page in that time leaves the order in `NEEDS_REVIEW` with no receipt; it is never marked `PAID`.

## 9C. Delivery tracking for the asker (1 Dec, P2)
- The demo store gets delivery stages after payment: `PLACED`, `PACKED`, `OUT_FOR_DELIVERY` (with minutes left), `DELIVERED`, moved on a timer (demo speed, set in the store). Modelled on Swiggy's published order tools where they have one; our assumption otherwise.
- **Ask any time:** the asker says or types "where is my order" / "ಆರ್ಡರ್ ಎಲ್ಲಿದೆ" (and close variants). Code answers from the store's order status, never the model; voice note if voice is on. No open paid order: says so.
- **Updates sent automatically:** each stage change for a paid order goes to the asker (voice note if voice is on) and a short line to the approver. Code-written, both languages, from store data. One message per stage, never repeated.
- Read only: tracking never changes an order and adds no assistant tool (rule 4).
- **As built (1 Dec):**
  - The store has a new tool, `get_delivery_status(orderId, addressId)`, shaped like Swiggy's documented one, plus our `stage` and `etaMinutes`. Swiggy documents no stage values, so the four stages and their timing are our assumption. `get_orders` carries the stage in `currentStatus` and `statusMessage`; `status` stays `CONFIRMED`.
  - `DELIVERY_STAGE_SECONDS` (default 20) sets the time per stage. The minutes left count down from a modelled 8 minutes during `OUT_FOR_DELIVERY`.
  - `PLACED` is recorded but not sent: the receipt already says the order is confirmed. Updates go for `PACKED`, `OUT_FOR_DELIVERY` and `DELIVERED`. If the gate misses a stage, only the latest is sent. A new minutes value within the same stage is not a new message.
  - The stage sent is an audit row (`delivery_stage`), so a restart never repeats one. No table change.
  - Tracking stops at `DELIVERED`, or 3 hours after payment.
  - Self-orders get one message, to the approver.
  - "Where is my order" is for askers only and reads their latest order paid in the last 3 hours. The approver gets the usual fixed reply.
  - Item names in the messages come from the saved quote, which was checked against the store order before `PAID`.
- Later (depends on the ElevenLabs challenge rules): a phone call to the asker when the order is out for delivery.

## 9D. After delivery: "Did everything arrive?" and problems (1 Dec, P2, after 9C)
- About 10 minutes after `DELIVERED`, the asker gets "Did everything arrive?" (voice note if voice is on) with "✅ All OK" / "⚠️ Problem". The asker can also say or type "problem" / "ಸಮಸ್ಯೆ" (TODO Farzin) about their latest delivered order. Code handles both, never the model.
- **All OK:** the approver gets "✅ {label} says everything arrived." Item memory is saved only after All OK or no answer in 24 h, never for an item reported as a problem.
- **Problem:** two taps, no typing. Which item (buttons or a list from the order's items, code-written from store data), then what is wrong: Missing / Wrong item / Damaged or expired / Other. Optional voice note (transcribed, shown as "{label} said: ...") and optional photo, forwarded to the approver and never stored. Presses are prompts, checked like every prompt (rule 6).
- **Approver:** gets "⚠️ Problem from {label}: {item}, {reason}" with "🛒 Report to store" (link to the store app's help page for that order, Mini App on Telegram) and "✅ Noted". The approver takes it up with the store: they paid, so any refund goes back to them.
- **Ordr only carries the complaint.** Swiggy's published MCP tools have no complaint, refund or cancel tool, so Ordr never files one and never moves money. The demo store app's help page can mark "Refund requested" (store side, demo only).
- The audit log records All OK and each problem (item, reason; no voice text, no photo).
- **As built (1 Dec):**
  - The wait after `DELIVERED` is a policy key, `arrival_check_minutes` (10; set it lower for a demo). The check goes once per order, only for a `PAID` order the store said was delivered in the last 48 h, only to an active asker. Never for a self-order, never for `UNPAID`, `BLOCKED` or a handed-off order. A restart never repeats it (audit row `arrival_asked`, no table change, as in 9C).
  - Button labels are "✅ All OK" and "⚠ Problem" (no variation selector, as for every label). All new labels fit 20 characters, list rows too.
  - "problem" (also "report a problem", "there is a problem", "ಸಮಸ್ಯೆ", "ಸಮಸ್ಯೆ ಇದೆ") goes straight to the item step for the asker's latest order delivered in the last 48 h; none: a fixed reply. Approvers get their usual fixed reply. A one-item order skips the item step. A list shows at most 10 lines.
  - After the reason, the report goes on the first of: "✅ Send", a voice note, or a photo. Nothing in 5 minutes: the sweep sends it as it is, so the approver always hears. Only voice notes count as a note; typed text goes on as usual.
  - The voice note passes the question filter's digit, link, handle and OTP/PIN checks, but not its money and order-status words: "refund" and "I paid for two" are normal in a complaint, and the approver sees whose words they are. A note that fails is not shown; the report still goes, and both people are told why. The note's text is in the approver's message (the outbox), like every message, and never in the audit log.
  - Photos: Telegram by its file id, Meta fetched into memory and uploaded again, Vonage fetched into memory and served by URL for 10 minutes (as voice out; not tested live). The bot keeps only the provider's reference, in memory, under a random token; the gate sees the token only. A photo outside a report gets a fixed reply. After a bot restart the report goes without the photo.
  - Item memory is saved once per order: on All OK, or 24 h after the check, or at delivery for a self-order. A problem reported after that deletes that product from the asker's memory. Orders that never arrive, and handed-off orders, are no longer remembered (they were, at Confirm).
  - "✅ Noted" is a press by the approver only; the asker hears "{approver} has seen your report." "🛒 Report to store" is a link (its URL is in the text on every channel; a Mini App button on Telegram), never a press. Without `STORE_APP_URL` the report says to use the store app.
  - Store help page `/orders/{id}/help`: each item with "Request refund", labelled "Demo store. No real refunds.". Only for a paid order. It marks the item in the store only: no money moves, Ordr is never told.
  - New prompt kinds: the gate needs a fresh database (`python -m ordr.setup`).

## 9E. Polish night decisions (2 Dec)
Judges asked for edge cases and polish. Demo goal: a judge holds the asker phone and orders anything. Work items W1 to W5 are in `docs/plan-phase1.md`, "Polish night".

**Decided**
- **Any wording works** for status, problems, help, settings, language and voice, typed or spoken. The exact phrases stay as the fast path. Otherwise the model may call `get_order_status` or a bot-side `report_problem` step (not a server tool, rule 4 holds). It takes no item or reason from the model: code runs the 9D buttons. Status answers cover every state, not only after payment.
- **"help" and "my settings"** for both roles, text and voice. The address shown is the store account's saved address, never typed in chat. Address changes happen in the store app (the approver's account), as with Swiggy.
- **Change after Confirm** (replaces "After Confirm the asker can only Stop" in section 5): "✏️ Change" ends the waiting mandate, stops the approver's card, and reads the same lines back for editing by speech. Approver Reject stays final.
- **Approver edits** (changed 2 Dec, team call): the approver's words never reach the model or the tools (`caller_for`, unchanged). Typed text while an asker's card waits gets a code-written answer: tap "🛒 Open in store" and edit the cart in the store app, then pay there (as in Swiggy's own app), or tap "❌ Reject" and ask the asker to tap "✏ Change". Pitch line: "the approver's chat never drives the AI, only taps".
- **No frozen asker** (changes section 6): after Reject, Don't pay or `NEEDS_REVIEW` the asker is told at once. During `NEEDS_REVIEW` new asker orders are held, never refused, and released after "I have checked it". The review message also gets "🛒 Open in store".
- **Wider demo catalogue**, about 1,000 made-up products with English, Hindi and Kannada synonyms. "Not in this store" offers close real items as tap choices, never a silent swap.
- **Urgent** flag: card marked urgent, earlier reminder. Never an automatic approval or payment.
- **Backup approver**: smallest version of 11A "More than one approver", if it fits by 06:30.
- **Sponsored pick**: only for vague requests with tap choices, as the first option, labelled "Ad" and said as "sponsored". Never picked for the asker, never for a named brand. Revenue line for the pitch: Ordr shows the store's paid slots honestly labelled.
- **Daily items**: the 11A daily nudge (Yes builds a normal order and card). No standing orders that skip the approver.
- **Recipe ask**: "I'm making X" gets a clarifying question listing the usual ingredients. Nothing added until the asker names items. Prompt only.

**As built: W1 (2 Dec)**
- "Where is my order" answers for every state from the gate's own data: in line, waiting for the cart, tap Confirm, with {approver}, approved and payment next, rejected, not paid, timed out, stopped, being checked, taken over in the store app. A paid order on the way and a newer order both answer (two messages). Read only, no store write.
- Fast path widened: a short message of only a "where" word, an order word (order, delivery, parcel, ಆರ್ಡರ್, ಡೆಲಿವರಿ) and filler counts. "where is the atta" does not: it goes to the model.
- Bot-side step `route_request` (not a server tool): the model only picks one kind (where_is_order, problem_after_delivery, help, my_settings, language, voice). No item, reason or ID goes through it. An unknown kind gets the fixed "did not understand" text. That turn is not kept in the model's history.
- "problem" (word or routed) while the newest paid order is not delivered yet answers with its tracking instead of "no delivered order".
- "help" / "commands" / "what can you do" / ಸಹಾಯ: code-written list per role, spoken for voice-on askers. "hi" still gets the welcome. "did not understand" now adds "or say help".
- "my settings" / ನನ್ನ ಸೆಟ್ಟಿಂಗ್ಸ್ (any member): label and role, language, voice, approver, the household address saved from the store account at setup, per-order cap, and what is left of the monthly cap.

**As built: W2 part A, Change after Confirm (2 Dec)**
- The asker's waiting message has "✏ Change" / "✏ ಬದಲಿಸಿ" and Stop. Change is an order button (asker only, own order, `PARENT_CONFIRMED`, not a self-order). New move `PARENT_CONFIRMED` to `PREPARED`, one transaction: the same mandate goes back to the read-back, any open Add item window is closed, the approver gets "{label} is changing their order. The card above no longer works." Approve and Reject on the old card then answer "no longer active". Nothing in the store changes, so rule 7 is untouched.
- The asker gets the read-back again with the head "Your order is back with you. Say what to add, remove or change, then tap Confirm again". Speech changes it as before Confirm (full new list, new mandate). The model prompt now names remove, quantity and swap; a swap searches the new product first (rule 5).
- Confirm again sends a new card. The mandate's expiry is unchanged.

**As built: W2 part C, no frozen asker (2 Dec)**
- Reject and Don't pay already told the asker at once (`rejected`, `unpaid`, `needs_review` to both). The asker's review text now says "You can still tell me what you need: I will keep it until they have checked." instead of "do not order again".
- During an unreviewed `NEEDS_REVIEW`, `prepare_order` holds the new order (`held` with `review: true`) instead of refusing. `account_busy` already stops releases until "I have checked it"; that tap's press releases the oldest held order.
- The approver's review message links to the order in the store app (`{STORE_APP_URL site}/orders/{order_id}`, in the text and as a link button on Telegram), next to "I have checked it". Built by code from settings, never the store's answer. The approver's text says "New orders wait until you tap ...".

**As built: W2 part B, approver asks for a change (2 Dec)**
- `Actions.command`: any approver text that is not a command (add, remove, a contact, a pending label) while an asker's order is `PARENT_CONFIRMED` (not a self-order) sends `edit_how` and answers `edit_how`. Nothing about the order changes, no store call. Without a store app link the text names only Reject and Change.
- Approver voice notes are still not transcribed (unchanged).

**As built: W4 part 1, Urgent (2 Dec)**
- The asker's waiting message has three buttons: "✏ Change", "⚡ Urgent" / "⚡ ತುರ್ತು", "❌ Stop". The words "urgent", "it is urgent", "emergency", "ಅರ್ಜೆಂಟ್", "ತುರ್ತು" (whole message) do the same for the asker's order waiting for approval.
- Urgent is an order button (asker only, own order, `PARENT_CONFIRMED`). The approver gets the same card again with the head "⚡ URGENT: {label} needs this order soon" and the same buttons. Once per order (audit `marked_urgent`); a second tap tells the asker "{approver} already knows". The asker hears "I have told {approver} it is urgent. Nothing is bought until they approve. If it cannot wait, please call them."
- No earlier timed reminder was added: the urgent card is itself the immediate nudge, and the normal reminder (section 8) still comes later. Never an automatic approval or payment.
- Backup approver (W4 part 2): built 2 Dec, see below.

**As built: Finals polish additions (2 Dec)**
- **Natural-speech routing & approver voice**: `route_request` now also handles `urgent`, `share`, and `daily`. Approver voice notes are transcribed and routed strictly through code-only commands (`help`, `my settings`, `language`, `voice`, `log`, `add`, `remove`, `edit_how`) without ever reaching the LLM. Voice-on approvers receive spoken replies.
- **3-tier Swiggy delivery fallback**: `StoreClient.delivery_status` parses Demo Mart stages strictly, falls back to Swiggy-shaped status/ETA fields (sanitized via `untrusted.py`), falls back to `get_orders`, and if the store is unreachable `where_is` answers with gate-known confirmation info (`track_fallback`) so the asker is never left hanging.
- **Multiple & backup approvers with separate Demo Mart carts**: `members` allows up to 2 approvers (`MAX_APPROVERS = 2`, configurable via `--backup-approver` or `backup_approver` in `household.local.json`). `DemoStore` supports per-account carts (`?account=` and `/api/accounts` in Demo Mart). Askers can pick a preferred approver (`"approver"`) or tap `"📨 Send to backup"` on reminders/urgent replies, which tidies Approver 1's cart (Rule 7), invalidates Approver 1's card, re-searches fresh (Rule 5), fills Approver 2's cart (Rule 7 + caps), and sends Approver 2 a fresh card.
- **Opt-in Emergency COD**: Off by default (`emergency_cod_cap_paise: 0` in `policy.json`). When an approver opts in (e.g. Rs 300 cap, 1 order/day, after `emergency_cod_after_minutes`), the asker gets an explicit `"💵 Cash on delivery"` button (never triggered by the LLM), verified with full Rule 8 cart checks and Rule 9 order read-back, alerting all active approvers.
- **Custom daily routine schedules**: `daily_routines` table stores per-asker items, cadence (`daily`, `weekdays`, `off`), and IST hour (`7`, `8`, `18`). Askers manage via `"daily list"` (`Schedule` / `Time` / `Clear`). Morning nudges include `"➕ Add more"` to open the 10-min add window on top of daily staples.

**Decided 2 Dec (team call): backup approver, emergency cash on delivery, approver-set limits**
- **Backup approver, optional.** The approver sends "add backup", shares the contact and types a name; the backup taps Join (same invite flow as an asker, role approver, own store account `<account>-backup`). Or `--backup-approver` at setup. Max 2 approvers (invited counts). No backup: everything works as before.
- **Sending to the backup is the asker's tap.** "📨 Send to backup" appears on the Urgent reply and the reminder. The first approver's card stops working at once (ABORTED, `reassigned`), their cart is cleared only if it is still exactly Ordr's (rule 7), every item is searched again (rule 5), and the backup's cart is filled after the rule 7 check. If the new total is within the ceiling the asker already confirmed, the order goes to the backup as confirmed (the asker's tap on Send to backup is that confirmation); else the asker gets a new read-back. The backup still approves and pays by tap.
- **Emergency cash on delivery, off by default.** Only the approver turns it on, by setting a cash cap ("cash cap 300"; max Rs 1,000, never above the per-order cap). It unlocks only when every approver had the order: with one approver, after the asker tapped Urgent; with a backup, only for the order the asker sent to the backup. Then, 15 minutes after the last Confirm, the asker gets "💵 Cash on delivery" (a tap, never voice or text). Once a day. Same final checks as an approved order (rule 8), one `checkout_cod`, read-back (rule 9), and every approver is told at once. No UPI, no money taken from anyone's account; the asker pays cash at the door. Demo store only: we have not checked that Swiggy's MCP offers cash on delivery.
- **The approver sets the limits.** "limits" shows per order, per month, cash on delivery and backup. "order cap 2000", "month cap 8000", "cash cap 300", "cash off" are read by code (never the model) and only propose: nothing changes until the approver taps "✅ Save" (rule 2). Ranges: per order Rs 100 to 10,000, per month Rs 100 to 50,000 and not below per order, cash Rs 0 to 1,000 and not above per order. One atomic write (`household_limits`, audit `limits_changed`). No row: policy.json defaults. Final checks at approval read the household's limits.
- **Kept out:** daily routines and the approver voice commands from #112 stay as Arya built them; the 3-tier delivery fallback too. A database made before 2 Dec gets the new columns at start (`_add_new_columns`).

**Fixed 2 Dec (phone test): Approve duplicate, and "I have checked it"**
- Bug: Ordr's duplicate window is 120 minutes, the store's is 10. Approving a duplicate within 10 minutes always hit the store's `DUPLICATE_ORDER` refusal, so the order went to NEEDS_REVIEW with no order ID and blocked the account.
- Now the one checkout sends `confirmDuplicate` only when the mandate is sealed `is_duplicate` (the card said "Approve duplicate" and the approver tapped it). This is the approver being asked (v1.4.2 s. 4, "the kid is asked"), not Ordr deciding. A store refusal Ordr did not warn about is still NEEDS_REVIEW, never retried.
- "I have checked it" now answers the approver ("Thank you for checking. Orders work again..."). Before, it said nothing, so a second tap showed "This button is no longer active".

**As built: UX-A, short spoken scripts (2 Dec)**
- A voice-on asker's voice note no longer reads the whole message. Code writes a short script for the read-back, "sent for approval", held, rejected, stopped, receipt and delivery status, in English and Kannada. The bot still adds one hint per button after it.
- Read-back script: "{asker}, your list: Annapurna Whole Wheat Atta, 5 kilo. 2 of Kaveri Toned Milk, 1 litre. Total 345 rupees." Units and money are spelled out. No address, no ceiling, no "x", no "Rs". Over 5 lines: the first 3 and "And N more items." A duplicate adds one warning sentence. Add item still says only the "Added" line.
- The asker's text total is now just "Total: Rs 345." The ceiling ("up to Rs 375") stays on the approver's card only (rule 10 unchanged).
- The read-back payload now carries the asker's label, so the script can start with their name.

**As built: UX-C, names instead of "your family" (2 Dec)**
- Main order messages name the person, not "your family". The asker reads the approver's label: read-back close, "Sent to {approver} for approval", held for review, waiting for the cart, rejected, and the three review texts. The approver reads the asker's label when an asker stops ("Amma stopped this order").
- The gate adds `approver_label` or `asker_label` to those payloads (service.py, actions.py, and the needs_review message in db.py's `transition`). No table change. A row without a label says "Your approver" or "The person who asked".
- Left as before: error-code texts (`order_failed`), setup and join texts, `handoff_warn`, `stopped_parent_dnp`, and `bot/texts.py`.

**Safe phrase trimmed (2 Dec, team call)**
- The safe phrase now shows only on the approver messages that ask them to act on money, their cart or a key: the approval card (with its reminder and urgent versions), the payment message, replace cart, the Open in store hand-off messages, and the agent key ask (`messages.PHRASE_KINDS`). Status, receipts, delivery, queue, help and settings go without it. Askers never see it (unchanged).
- Why: the payment page link (s. 9B) is the message a fake would copy, so the phrase stays there. Elsewhere it was one more line with no action behind it.

**Rejected or roadmap**
- **Emergency wallet or auto-pay**: rejected. It breaks the one promise ("it can shop, but it can't buy"). Real emergencies go by phone call. Pitch answer: urgent flag, backup approver, and opt-in cash on delivery (below), which spends no one's money without a tap.
- **Referral rewards**: roadmap. Ordr charges nothing per order, so "3 free orders" has no meaning yet. Built: "share" sends the home page link.
- **Live delivery status from Swiggy**: depends on live access. The demo store has the stages (9C).

**Test sheet (run on two phones, both languages, voice on)**
1. Approver ignores the card: reminder, urgent, backup.
2. Asker says it is urgent.
3. "Where is my delivery", "where is the atta", "ಹಾಲು ಬರಲಿಲ್ಲ" in every order state.
4. "Did everything arrive?" then Problem, then approver Report to store.
5. Add item before Confirm. Change after Confirm: add, remove, swap by brand, change quantity.
6. Daily nudge Yes and Not today.
7. Full join from scratch, language change, voice off and on, help and my settings for both roles.
8. Approver edits an open card by voice.
9. Reject, Don't pay, NEEDS_REVIEW: the asker is told and can order again.
10. Vague "ice cream": sponsored first option labelled Ad.
11. Monkey list from `scripts/monkey.py` by hand on the phone: medicines, alcohol, gibberish, Hindi, over the cap, typed "yes", old buttons, double taps.

## 9A. Home page and judge screen (1 Dec, Niranjan)
- **Home page:** explains Ordr and sends people into the chat. Phone first, large text, English and Kannada. Steps for approvers and askers with pictures of the real buttons, a link and QR code to the bot. No sign-in, forms, setup, approvals or payments: it never changes anything. Never shows numbers or household data. Built (#59). It has a try-it simulation: visitors tap the real buttons against a made-up cart, rendered from the real message templates, including a tamper test that blocks with 0 checkout calls. It runs on the page only, makes no requests, and is labelled "Simulation on this page only. Nothing is sent or ordered." `BOT_LINK` accepts only `https://t.me/<bot>` or `https://wa.me/message/<code>`, never a phone-number link.
- **Judge screen:** runs on the demo laptop only (127.0.0.1, never tunnelled), read-only. Shows the current order's state and, after Approve, each check (state, signature, cart hash, total, stock, caps) passing or failing, from the gate's audit log. Shows labels, never numbers. Built (#59). The gate writes no row per check, so the screen derives them: `committing` means all passed; `blocked` with a reason means that check failed and later ones did not run. The demo laptop needs Windows animation effects on.
- Neither page is a channel. Every press still happens in the chat (rule 2).

## 10. Rules 1 to 11: how they still hold
| Rule | Change |
|---|---|
| 1. Model never supplies a checked fact | Unchanged. Household, member, address, cart come from the server |
| 2. Presses never pass through the model | Extended: join, language and choice presses also go to code. A choice press only tells the model a fixed sentence, built by the gate from the stored option, and cannot approve anything |
| 3. Code writes what people approve | Unchanged. Voice notes speak code-written text |
| 4. Five assistant tools | Unchanged on the Ordr MCP server. `ask_choice` is a bot-side step, not a server tool |
| 5. IDs from a search in the last 15 min | Unchanged. Queue, memory and reorder all search again |
| 6. Presses from the right number, current ID | Extended to prompts (`join`, `lang`, `voice`, `choice`, `add`, `remove`, and after delivery `arrival`, `problem_item`, `problem_reason`, `problem_send`, `problem_noted`): the prompt's own member (invited for join, else active), unused, unexpired, newest, right kind, checked in one place. Checks use `member_id` and role |
| 7. Never replace the approver's cart without a tap | Unchanged. The queue never touches the store cart. Ordr empties only a cart that is still exactly what it wrote for an order that did not go ahead (section 6) |
| 8. Re-read and check after approval | Unchanged |
| 9. Re-read the order, no blind retry | Unchanged |
| 10. Ceiling = quote + Rs 30 | Lowered to the per-order cap and to what is left of the monthly cap. Only a total over a cap is refused (a Rs 1,480 order under a Rs 1,500 cap gets a Rs 1,500 ceiling) |
| 11. Nothing personal in the repo | Applies to family voice notes, labels and numbers. Voice dataset stays in the team Drive |

## 11. Phase 2: any MCP agent can connect (after Phase 1)
- An asker, or the approver, sends "connect AI" and gets a personal agent key. Only its hash is stored, linked to their `member_id`. "disconnect AI" cancels it.
- A **separate public MCP endpoint** with key auth. The internal endpoint on 8002 is still never tunnelled.
- Same five tools, with descriptions and replies written for outside agents ("this does not buy; the asker confirms on WhatsApp").
- Flow: the agent searches and calls `prepare_order`. The read-back and Confirm go to the asker's WhatsApp; then the approver's card. The agent can never Confirm, Approve or pay.
- Guides for Claude Code (`claude mcp add --transport http ... --header "Authorization: Bearer ..."`) and Claude Desktop. Demo: "Plan 5 dinners for 2 and order the ingredients."
- **One tap (built, 1 Dec):** when the approver connects their own AI, its order skips the asker step. After the cart is filled, the approver gets ONE card ("Your AI made this list. Please check it:" plus the usual items, total, ceiling, address, safe phrase) with Approve and pay / Open in store / Reject. Approve moves PREPARED to PARENT_CONFIRMED to APPROVED in one atomic update, with both audit rows, so the log reads as for two people; then the same final checks, checkout, re-read, Pay / Don't pay and receipt. Reject ends it as ABORTED (event `rejected`). Every message about it goes to the approver once, with the safe phrase; two-person orders are unchanged. It counts as an open order in the queue; while held it has a Stop button that counts only from the approver, for that mandate. The approver's typed chat still never reaches the model, so the agent key is the only way in. No new tool and no new argument.
- Later: claude.ai connector with OAuth.
- Last: a second dummy store, only if Zepto's published MCP tools differ enough from Swiggy's to prove something. ONDC stays a roadmap line (no shopping MCP; joining needs the Participant Portal and Beckn).

## 11B. Model (1 Dec, team decision)
- The bot's model is Gemini 4 Hydrogen (`gemini-4-hydrogen`), through Google's `generateContent` API, thinking level MEDIUM (Google's suggestion for latency-sensitive tool turns). There is no backup model. `LLM_PROVIDER=claude` switches the whole bot to Claude Opus 5.5 instead; the two are never mixed.
- A Gemini API error, refusal or no answer in 20 s gives the asker the fixed "please try again". Nothing is ordered.
- Tools, checks and rules 1 to 11 are unchanged: the model still supplies no checked fact, its questions still pass the unsafe-question filter, and the read-back is still written by code.
- Privacy: the asker's transcript and the search results go to Google. Say so if asked.
- Not yet measured on Farzin's test set (`ordr.matching.eval` uses the same setting).

## 11A. Parked ideas (not in this build)
- **Spending companion app** (1 Dec): orders, spend and trends across quick-commerce stores. Parked: no real order history to show in a demo, needs sign-in and household data on the web (ruled out in CLAUDE.md), and goes against "no new app to learn". Smaller version if wanted: an approver "spend" / "ಖರ್ಚು" summary in the chat, plus a read-only spending panel on the judge screen.
- **Daily items subscription** (1 Dec): approver sets standing orders such as milk 1 L daily. Parked: BBdaily, Country Delight and Milkbasket already do this, while Zepto, Blinkit and Instamart do not. Daily milk (about Rs 55) is under the store's Rs 99 minimum. Orders that go through without a tap break the per-order approval model. Roadmap line for the pitch: "standing approvals for daily items, with a daily cap". Smaller version if wanted: a "daily nudge" that asks the asker each morning "Need milk and eggs today?" (Yes / Not today). Yes builds a normal order from their usual items and sends a normal approver card.

- **More than one approver** (1 Dec, after the payment page if time, else roadmap): up to 2 approvers, each with their own store account, cart and caps, same household address. The asker picks with a tap when confirming, or "Send to {other} instead" at the reminder. Every check stays per approver. Needs table changes (Niranjan).

## 11C. What data Ordr keeps (1 Dec)
For judges and privacy questions. The same for every asker, any age.
- **People:** household address and store account; each member's label, number (or Telegram id), role, language, voice setting, join time. Agent keys as a hash only.
- **Orders:** who asked, items and quantities, prices, total, ceiling, state, approval signature, and the words heard for each item.
- **Search results:** store products from the last 15 minutes, so the model can only pick real items (rule 5).
- **Item memory:** each asker's usual pack per phrase, saved after a delivery is confirmed (9D). Cleared with "forget".
- **Problem reports (9D):** the item and reason in the audit log. The asker's voice note text only inside the approver's message. Photos are never stored: the bot holds the provider's reference in memory until it is forwarded.
- **Records:** the hash-chained audit log (labels and amounts), the outbox, and message IDs already handled.
- **Not kept:** voice recordings (our copy is deleted after speech-to-text), the model conversation (memory only, until the order ends), payment details (payment is simulated), raw keys and tokens.
- **Sent outside:** voice to ElevenLabs (may keep it under its own policy), text and search results to Google (Gemini), the order to the store.

## 11D. Latency plan (1 Dec, after phone tests)
Measured as slow on phones. Causes found in the code, fix in this order:
1. **Done.** Log the time of each step (speech-to-text, model, store, text-to-speech, send) to find the real bottleneck. One `timing` line per incoming message and per outbox row (step names and milliseconds only, never text, numbers or keys), plus `timing order` per order: asker message in to read-back text and voice note sent.
2. **Done.** Send the text and buttons first, the voice note after. Voice notes are made in the background, in a lane per person: one person's voice note never holds up another person's message, and one person's messages never overtake each other (text, its voice note, next text). If the person's next text is ready while their previous voice note is still being made, that voice note is dropped ("superseded") and the new text goes at once. A failed voice note is logged and skipped; the text is still sent and acked. The outbox tracks rows by id (in flight, or acked in the last 5 minutes, at most 500), so a row is never sent twice.
3. Faster model: Opus 5.5 was the default; moving to Gemini 4 Hydrogen (in progress). Prompt caching where the provider supports it.
3b. **Done (2 Dec).** Faster voice: text-to-speech model is a setting, `ELEVENLABS_TTS_MODEL` (default `eleven_v3`). The demo uses `eleven_v4_turbo` (Kannada listed on ElevenLabs' models page). One sample each, same text (`scripts/tts_check.py`): Kannada 7.1 s on `eleven_v3`, 2.3 s on `eleven_v4_turbo`; English 4.3 s and 3.3 s. Both checked by ear. `eleven_v3_conversational` was faster but its Kannada clip came out 40% shorter, so it was not used. Spoken scripts are also about a third as long (UX-A, section 9E).
4. Run the searches for all items at once, and cache voice notes of fixed texts by text and language.
5. **Half done.** Telegram "typing" while the model works and "recording a voice note" while one is made (other channels: nothing). Still open: skip audio conversion if the provider already returns OGG Opus.

Console run, 1 Dec, one English voice note ("five packets of Nandini toned milk, one litre each"), Claude Haiku 5.5, ElevenLabs:

| | Before (voice first) | After (text first) |
|---|---|---|
| Speech-to-text | 1.4 s | 0.8 s |
| Model (2 rounds, incl. tools) | 4.6 s | 8.8 s |
| Text-to-speech, read-back | 9.5 s | 11.7 s |
| Read-back text on the phone | 15.8 s | 10.0 s |
| Read-back voice note on the phone | 15.8 s | 21.7 s |

The read-back's text-to-speech (`eleven_v3`) was the biggest single step in both runs. The model time varies from run to run. Text first cuts the wait before the person can tap to about the model's end plus the outbox's 0.5 s poll.

## 12. Open
- **Channel for the demo (1 Dec).** Meta WhatsApp blocked, appeal pending (about 24 h). Telegram for testing and backup, and we say so if we demo on it. Vonage sandbox hoped for the final demo. Voice notes on Vonage are built (#45, not yet tested live): inbound audio is fetched from the signed webhook's media URL; outbound voice notes are kept in memory for 10 minutes under a random token and served at `BOT_PUBLIC_URL/vonage/media/...` through the bot's tunnel, since Vonage only sends audio from a public URL. 100 messages a month, so one live test only. If Meta approves, Meta.
- **Approver setup is a terminal command** (`python -m ordr.setup`). Real families cannot run it. Setup inside the chat is future work; for the demo we run setup ourselves.
- Store app name (team). Working name "Demo Mart".
- ElevenLabs on real Kannada notes: test Scribe and the Kannada voice on Farzin's voice notes, compare with Sarvam, keep the better one per direction (Arya). Which ElevenLabs text-to-speech model supports Kannada: confirm in their API docs.
- ElevenLabs challenge at the event: rules not yet read. Check what it judges before shaping the demo around it.
- Does the provider's audio play as a WhatsApp voice note after OGG Opus conversion (test on a phone).
- If Sarvam is used: its simple REST call has a 30 s limit, so longer notes need its batch call or splitting.
- Do Kannada button labels with emoji fit in 20 characters (Niranjan, Farzin).
