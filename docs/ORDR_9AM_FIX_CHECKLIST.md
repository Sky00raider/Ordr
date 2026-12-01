# ORDR: 9:00 AM Pre-Demo Fix Checklist

**Target demo deadline:** 9:00 AM IST  
**Baseline branch:** `origin/main` (`c6bce40`), working branch `council/edge-case-review`.  
**Baseline verification on `origin/main`:** `.venv\Scripts\ruff.exe check .` passed (`All checks passed!`); `.venv\Scripts\pytest.exe -q` ran **2,508 passed, 1 failed** (`tests/test_web_home.py::test_vendored_anime_is_the_pinned_file` due to Windows CRLF checkout changing SHA256 of `anime.umd.min.js`).

---

## Active Branch Conflict Check

Before editing any file, checked unmerged remote branches (`git branch -r --no-merged origin/main`):
- Merged into `origin/main` already: `origin/docs-tts-model` (#108), `origin/ux-c-names` (#107), plus earlier PRs (`after-delivery`, `ux-a-spoken`, `ux-b-tts-model`, `w1-talk-freely`, `w2-approver-edit`, `w2-change`, `w2-unfreeze`, `w3-judge-proof`, `w4-urgent`, `w5-sponsored-store`).
- Unmerged / active branches to avoid conflicting with: `origin/haiku-default`, `origin/llm-provider-gemini`, `origin/privacy-policy`, `origin/plan-83`, `origin/retest-69`, `origin/strata-readme-test`, `origin/strata/readme-trial`.
- **Conflict verdict:** None of the P0 fixes below touch LLM provider routing (`llm.py` / `gemini.py`), Haiku settings, privacy pages, or `bot/outbox.py`. They are isolated, reversible, and follow the one-PR-per-item discipline.

---

## P0 — Must Fix Now (Small, High-Leverage, Zero Schema Risk)

- [x] **P0-1: Sanitize `pack` in `gate/service.py:_for_model`**
  - **File:** `src/ordr/gate/service.py` (lines 1315-1323)
  - **Fix:** Apply `clean_product_text(product["pack"])` alongside `name` and `brand` so poisoned variation pack text cannot reach the LLM uncleaned.
  - **Test:** `tests/test_p0_council_fixes.py::test_for_model_cleans_pack_as_well_as_name_and_brand` (passed).

- [x] **P0-2: Include `review_url` in `_placed` `stopped_during_checkout -> NEEDS_REVIEW`**
  - **File:** `src/ordr/gate/actions.py` (lines 1756-1774)
  - **Fix:** Pass `review_url=self._order_url(placed.order_id)` on `transition(...)`, matching `_review()`.
  - **Test:** `tests/test_p0_council_fixes.py::test_placed_stopped_during_checkout_includes_review_url` (passed).

- [x] **P0-3: Update `HELP_ASKER` & `HELP_APPROVER` to list all shipped commands**
  - **File:** `src/ordr/bot/texts.py` (lines 17-59)
  - **Fix:** Mention `Change`, `urgent`/`ತುರ್ತು`, and `share`/`ಹಂಚಿಕೊಳ್ಳಿ` in `HELP_ASKER` (EN + KN) and `share`/`ಹಂಚಿಕೊಳ್ಳಿ` in `HELP_APPROVER` (EN + KN) within WhatsApp length limits.
  - **Test:** `tests/test_p0_council_fixes.py::test_help_texts_include_change_urgent_and_share` and `tests/test_talk_freely.py` (passed).

- [x] **P0-4: Reset reminder clock to latest confirm (`MAX(ts)`) after `Change`**
  - **File:** `src/ordr/gate/db.py` (line 1558, `reminders_due`)
  - **Fix:** Change `MIN(ts)` to `MAX(ts)` in `audit_log` subquery for `parent_confirmed` so `Change` + re-`Confirm` resets the 10-minute timer instead of counting from an older canceled confirmation (while preserving single-reminder DB trigger guarantees).
  - **Test:** `tests/test_p0_council_fixes.py::test_reminder_timer_resets_to_latest_confirm_after_change` (passed).

- [x] **P0-5: Guard `where_is` against multiple simultaneous active paid orders**
  - **Files:** `src/ordr/gate/db.py` (`recent_paid` helper), `src/ordr/gate/actions.py` (`where_is`)
  - **Fix:** Instead of silently picking `LIMIT 1` (`latest_paid`), inspect up to 5 recent paid orders within `TRACK_WINDOW`; if `>1` are still in flight (`stage != "DELIVERED"`), return `delivery_status` entries covering all active in-flight orders.
  - **Test:** `tests/test_p0_council_fixes.py::test_where_is_reports_all_in_flight_paid_orders` and `tests/test_tracking.py` (passed).

- [x] **P0-6: Fast-path bare asker confirmation words while `PREPARED` card awaits tap**
  - **Files:** `src/ordr/gate/db.py` (`prepared_open`), `src/ordr/gate/app.py` (`GET /internal/prepared`), `src/ordr/bot/gate_client.py` (`has_prepared`), `src/ordr/bot/texts.py` (`BARE_CONFIRM_WORDS`, `is_bare_confirm`, `TAP_CONFIRM_HINT`), `src/ordr/bot/pipeline.py`
  - **Fix:** Expose `GET /internal/prepared` (leaving `/internal/member`'s 7-key schema unchanged) and respond deterministically with `TAP_CONFIRM_HINT` if an active asker types bare confirmation text (`"yes"`, `"ok"`, `"confirm"`, `"ಹೌದು"`, `"ಸರಿ"`, etc.) while an unexpired `PREPARED` order waits.
  - **Test:** `tests/test_p0_council_fixes.py::test_bare_confirm_text_fast_paths_when_prepared_open` and `tests/test_app.py` (passed).

- [x] **P0-7 (Evaluated & Kept Intentional Contract): `FRESH_STATE` retains `kid_card` suppression without suppressing `sent_to_kid`**
  - **File:** `src/ordr/gate/app.py` (lines 62-70)
  - **Finding:** `tests/test_app.py::test_a_stale_kid_card_is_never_sent_after_stop` explicitly asserts only `kid_card` is dropped (`sent_to_kid` remains an informational confirmation notice). Reverted candidate change to keep the tested contract intact.
  - **Test:** `tests/test_app.py::test_a_stale_kid_card_is_never_sent_after_stop` and `tests/test_p0_council_fixes.py::test_fresh_state_keeps_kid_card_and_tts_strips_return_arrow` (passed).

- [x] **P0-8: TTS `↩` emoji strip & sync `docs/demo-script.md`**
  - **Files:** `src/ordr/bot/tts.py` (line 42, add `\u21A9` to `_EMOJI_RE`), `docs/demo-script.md` (lines 38-40 synced to `origin/main`).
  - **Test:** `tests/test_p0_council_fixes.py::test_fresh_state_keeps_kid_card_and_tts_strips_return_arrow` (passed).

---

## P1 — Demo Operations & Pre-8:30 AM Verification

- [ ] **Ops-1 (Primary Channel Lock):** Pre-pair **two Telegram phones** (Phone A EN/KN asker, Phone B approver) on the running bot, verify webhook/polling + voice notes + Mini App Store URL (`8004`) + `/judge` (`8007`) + `/home` (`8008`).
- [ ] **Ops-2 (Vonage Quota Guard):** Track monthly Vonage sandbox message count carefully; run scripted rehearsals on Telegram/Console and reserve Vonage strictly for Meta-fallback live shots.
- [ ] **Ops-3 (Windows Line-Ending Note):** Note `tests/test_web_home.py::test_vendored_anime_is_the_pinned_file` fails only when Windows Git checks out `src/ordr/web/static/vendor/anime.umd.min.js` with CRLF; verify or deploy from LF checkout on Linux/WSL if needed.
- [ ] **Ops-4 (Kannada Review & Eval):** Have Farzin spot-check `TODO(Farzin)` Kannada strings and run `python -m ordr.matching.eval` on recorded demo voice notes before 8:30 AM.
- [ ] **P1 Code (Post-Demo or only if 30+ mins spare after P0):** Add 1-tap `"Resume stopped order"` / `"Undo stop"` recovery from `STOPPED` snapshots (`gate/actions.py`, `bot/texts.py`), and expose sponsored funnel counts on `/judge`.

---

## P2 — Post-Hackathon Roadmap (Explicitly Deferred)

- [ ] **P2-1 (W4 Part 2):** Sequential backup approver (`backup_approver_after_minutes`, schema relaxation on `one_approver`, single-winner CAS lock).
- [ ] **P2-2 (Live Swiggy MCP):** OAuth session binding, geocoded `lat`/`lng` addresses for `track_order`, live store cart sync, verified Swiggy support handoff.
- [ ] **P2-3 (Custom Recurring Schedules):** `daily` / `alternate` / `weekly` + `skip` / `pause` + `>10%` price-delta alerts (still requiring `Confirm` + `Approve` by default).
- [ ] **P2-4 (Approver Chat Edits):** Structured approver item removal/swap in chat with cart-version increment and dual-party re-confirm cards.
