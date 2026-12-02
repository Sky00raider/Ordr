# Ordr (wHACKiest 2026, Track 1: Make MCP Matter)

Full spec: `docs/Ordr-PRD-v1.4.md` (v1.4.2) plus `docs/PRD-v1.5-changes.md`, which wins where they differ. Plan and per-person prompts: `docs/plan-phase1.md`. If this file and the PRD differ, follow the PRD and flag it.

**Phase:** selected for the offline finals. Phase 1: finish the original idea (voice first, English and Kannada, many askers, store app). Phase 2 after that: any MCP agent can connect. Stack: Python 3.11+, FastMCP, FastAPI, SQLite. Built with tests: store, gate, checks, bot (Meta, Telegram, console), store app, voice in and out, tap choices, queue, item memory (saved after delivery), delivery tracking, "Did everything arrive?" and problem reports, Phase 2 agent keys. Setup: `CONTRIBUTING.md`.

## Team and style
- Niranjan and Joel (Claude Code), Arya (Antigravity Pro), Farzin (no coding). CSE AI&ML, 3rd year, MSRIT Bangalore.
- Output: dense, direct, plain markdown, **no em dashes**, metric units. Short sentences, no hype.
- Build something genuinely useful. Do not optimise for sponsor prizes.

## Deadlines
| When | What |
|---|---|
| **24 Nov 2026, 11:59 PM IST** | Devnovate submission: PPT (strict official template, no extra slides, named `TeamName_TrackNumber`, public Drive link), 3 to 5 min YouTube video with prototype walkthrough, public GitHub repo with MVP. Same repo until presentations. |
| 26 to 27 Nov | Online pitch: 5 min plus 3 min Q&A. Judged on problem understanding, reasoning, clarity, early progress |
| 1 to 2 Dec | 24 h offline build, judged on a live demo of the product. Pre-built code is allowed |

## What we are building
An **asker** (elder parent, cook, anyone who cannot or should not pay) sends a WhatsApp voice note in Kannada or English. The bot turns it into exact store items and reads the order back, as text and as a voice note. The asker taps Confirm. The **approver** gets a card and taps Approve and pay, then pays by UPI (simulated). Ordr places an order only if it is exactly the one approved. Someone who cannot read or type can use it with voice notes and taps alone. In code, asker is `parent` and approver is `kid`.

**Why it exists:** Swiggy Instamart's MCP `checkout` takes no items. It buys whatever is in the server-side cart, and there is no cancel tool.

**Why MCP:** stores already publish MCP servers. Our MCP server sits in between and gives the AI five safe tools and no checkout. "It can shop, but it can't buy."

**Flow:** voice note > item matching (ask if unclear) > cart built and read back > asker Confirm > approver's card (Approve and pay / Open in store / Reject) > re-check live cart at once > `checkout` > re-read order > UPI PIN (Pay / Don't pay) > receipt. No hold. Asker can Stop or Change until the approver approves. The approver can edit an open card by speech (PRD v1.5 s. 9E).

## Decisions (do not reopen)
- WhatsApp is Ordr's only channel for people. Telegram is for testing and backup (Meta appeal pending, Vonage sandbox hoped for the final demo). Ordr web pages may only explain and link into the chat (home page) or show the demo (local judge screen, read-only, 127.0.0.1). No sign-in, forms, setup, approvals or payments on the web. The demo store app is the store's UI, not Ordr's, so it is allowed.
- Phase 1: the WhatsApp bot is the only MCP client. Phase 2: outside MCP agents (Claude Code, Claude Desktop) connect with per-member keys on a separate endpoint (an asker's, or the approver's own for one tap). They still cannot Confirm, Approve or pay.
- Generic roles: asker and approver, no hard-coded types. Each member has a label, language (`en`, `kn`) and voice on or off. One approver per household plus an optional backup approver (max 2), up to 5 askers. One open order per approver; others wait in Ordr's queue, never in the store cart.
- Store account is the approver's, who pays. Delivery to the household's fixed saved address.
- Demo store is a dummy Swiggy Instamart: Swiggy's documented tool names, made-up products. Label it "Demo store modelled on Swiggy Instamart's published MCP tools. Not affiliated with Swiggy. No real orders. Live access pending." No Swiggy logo, colours or badge.
- Hoped-for vendors: Swiggy Instamart, Zepto. Access is pending. ONDC is a roadmap line only (no shopping MCP). A second dummy store is last priority.
- Groceries and essentials only. No prescription medicines.
- Safe-phrase kept on the approver's approve, pay, cart and key messages (PRD v1.5 s. 9E). Caps set by the approver in chat ("limits", then tap Save): defaults Rs 1,500 per order, Rs 6,000 per month (PRD v1.5 s. 9E).
- No emergency wallet or auto-pay: urgent flag, backup approver, and opt-in emergency cash on delivery (approver turns it on, low cap, only after every approver had the order, asker's tap) instead. Sponsored items only as a labelled first tap choice for vague requests (PRD v1.5 s. 9E).
- Dropped: Flatmate Gate. Roadmap: Razorpay, live vendors, cross-store checks.

## Rules the code must keep
1. The model never supplies a fact the gate checks. Cart, total, address and household come from the server.
2. Button presses (including join, language and item-choice presses) go straight from the webhook to code, never through the model. Text or voice "yes" does not count.
3. The read-back, cards, payment and status messages are written by code from store data. The model writes only clarifying questions to the asker. Voice notes speak code-written text.
4. Assistant tools are only `search_products`, `prepare_order`, `get_order_status`, `abort_order`, `get_audit_log`. No `address_id`, total or approval as input. The bot-side `ask_choice` step is not a server tool.
5. Item IDs must come from a store search for this household in the last 15 minutes. Never guess or silently swap.
6. A press counts only from the registered number and for the current `mandate_id` (or `invite_id`, `choice_id`). Checks use `member_id` and role. Verify the webhook signature and ignore repeated message IDs. Check household ownership and role on every tool call and press.
7. Never replace the approver's existing cart without their tap.
8. Right after approval, re-read the cart and check state, signature, hash, total, stock, caps. Any failure means zero order calls. Every state change is one atomic update.
9. Re-read the order before showing payment. Never retry `checkout` blindly; check `get_orders`. Never set `confirmDuplicate` automatically: only on the one checkout after the approver tapped Approve on a card Ordr marked as a duplicate. Unknown or mismatched result is `NEEDS_REVIEW`: no payment message, account blocked.
10. Price ceiling is quoted total plus Rs 30, never above the per-order cap or what is left of the monthly cap (demo: Rs 345, ceiling Rs 375). Only a total over a cap is refused. Prices and fees stay out of the cart hash.
11. No tokens, phone numbers or family voice notes in the repo.

**Build order:** priorities P0 to P3 in `docs/plan-phase1.md`. One PR per row. Only Niranjan changes `gate/db.py` tables. Required tests are in PRD section 8.

## Claims
- **Say:** "we found no...", "inspired by AP2 Cart Mandates", "tamper-evident", "the approval pattern is known; the new part is a family and a real grocery flow".
- **Never say:** first, only, proves, immutable, real orders, live Swiggy, fully automatic, stops scam calls, voice or WhatsApp ordering is new, any accuracy we have not measured.
- Say "applied to Swiggy" only after applying.
- RBI "trusted person" (Apr 2026 paper, publication 23810) is a proposal above Rs 50,000; merchant payments can be exempted.
- Evidence table and banned stats: PRD section 2. Competitors: PRD section 10.

## Known unknowns (full list: PRD section 12)
- WhatsApp provider: 90 min total: Meta's test number, then Twilio sandbox, then Telegram (and say so). Max 3 buttons, 20 characters each. Without a template, the person must have messaged in the last 24 h, so both phones send "hi" first.
- Kannada speech-to-text and text-to-speech: ElevenLabs by default (sponsor), Sarvam fallback. Neither tested on real notes yet. Does the audio play as a WhatsApp voice note after OGG Opus conversion.
- Whether an MCP-filled cart shows in the Swiggy app. "Open in store" depends on it.
- Team name.
- Store app name. Ask families for voice notes (at least 20, with consent).

## Docs
| File | What |
|---|---|
| `docs/Ordr-PRD-v1.4.md` | Base spec (v1.4.2) |
| `docs/PRD-v1.5-changes.md` | Changes for the finals: roles, members, voice first, languages, queue, store app, Phase 2. Wins over v1.4.2 |
| `docs/plan-phase1.md` | Priorities, owners, checkpoints, prompts for each person |
| `docs/TRD.md` | Tech stack, architecture, interfaces. Read before coding. Sections 1 and 10 replaced by `plan-phase1.md` |
| `docs/agent-guide.md` | Phase 2: agent keys, the 8005 endpoint, Claude Code and Desktop setup |
| `README.md` | Public summary for judges |
| Local only, not in git: `docs/research/elder-research.md`, `elder-deep-research.md` | Problem evidence, voice, privacy law |
| Local only: `docs/research/vendor-mcp-access.md` | Swiggy, Zepto, Zomato, ONDC access |
| Local only: `docs/research/prior-art.md`, `borrowed-mechanisms.md` | Similar projects, patterns to borrow and credit |
| Local only: `docs/research/track-landscape.md` | Early all-track report with sources |
| Local only, not in git: `docs/archive/old-CLAUDE-ideation.md` | Old ideas incl. the UPI shop map. Not current; do not follow |
