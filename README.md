<p align="center">
  <img src="docs/assets/ordr-banner.png" alt="Ordr — You say it. They approve it." width="100%">
</p>

<p align="center">
  <b>Voice-first grocery ordering with a deterministic MCP approval gate.</b><br>
  One person asks. Another approves and pays. The AI can shop, but it can't buy.
</p>

<p align="center">
  <a href="https://github.com/Sky00raider/Ordr/actions/workflows/test.yml"><img src="https://github.com/Sky00raider/Ordr/actions/workflows/test.yml/badge.svg?branch=main" alt="Tests"></a>
  <img src="https://img.shields.io/badge/python-3.11%2B-336699" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/MCP-FastMCP-12294A" alt="FastMCP">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-2ea44f" alt="MIT License"></a>
</p>

<p align="center">
  <a href="#quick-start">Quick Start</a> &nbsp;|&nbsp;
  <a href="#why-ordr">Why Ordr</a> &nbsp;|&nbsp;
  <a href="#architecture">Architecture</a> &nbsp;|&nbsp;
  <a href="#key-features">Features</a> &nbsp;|&nbsp;
  <a href="#see-it-work">Demo</a> &nbsp;|&nbsp;
  <a href="#project-structure">Structure</a> &nbsp;|&nbsp;
  <a href="#documentation">Docs</a>
</p>

---

## Why Ordr

People who cannot or should not use shopping apps directly—such as elderly parents, cooks, or house help—still need groceries ordered for them. Today, someone else has to take a call or list, search each item, build the cart, and pay.

Ordr separates the **asker** (who requests items by voice or text) from the **approver** (who reviews, approves, and pays).

Letting an AI agent fill someone else's cart requires hard safety boundaries. In Swiggy Instamart's published MCP interface, `checkout` takes an address and a payment method, but no item list—it buys whatever is currently in the server-side cart, with no cancel tool. What was agreed to and what gets purchased can silently drift apart.

**Ordr closes that gap** by sitting between the AI assistant and the store MCP server as a deterministic approval gate.

---

## Architecture

```mermaid
flowchart LR
    A["Asker / Approver<br/>WhatsApp · Telegram · Console"] -->|"voice, text, button taps"| B["Ordr Bot & Webhook<br/>STT/TTS · LLM · Outbox"]
    E["External AI Agents<br/>Claude Code · Desktop (MCP)"] -->|"per-member scoped key"| G
    B -->|"5 safe MCP tools"| G["Ordr MCP Gate<br/>FastMCP · SQLite · Policy Engine"]
    A -.->|"button taps (bypass LLM)"| G
    G -->|"verified checkout only"| S["Store MCP & PWA<br/>Demo Instamart"]
    G --> L["Tamper-Evident Audit Log"]
    G --> W["Web Dashboards<br/>Home · Judge · Metrics"]
```

### The Five AI Tools

The AI assistant never receives `checkout`, address IDs, or approval controls. It only has access to:

| Tool | Purpose |
|---|---|
| `search_products` | Search the store catalogue (results cached per household for 15 minutes) |
| `prepare_order` | Build a cart from verified search item IDs and trigger a code-generated read-back |
| `get_order_status` | Check the current state of an order |
| `abort_order` | Cancel an open order for this household |
| `get_audit_log` | Inspect the household's tamper-evident order history |

---

## Key Features

- **Deterministic Approval Gate:** Button presses (`Confirm`, `Approve and pay`, `Open in store`, `Stop`, `Reject`, `Pay`, `Don't pay`) are handled directly by code and never pass through the LLM. Every approval is cryptographically bound to exact items, quantities, delivery address, and a price ceiling. Before `checkout` is called, Ordr re-reads the live cart and aborts with zero checkout calls if anything drifted.
- **Voice-First & Multilingual:** Supports English and Kannada voice notes and text over WhatsApp (Meta Cloud API & Vonage) and Telegram, with speech-to-text and text-to-speech (ElevenLabs / Sarvam) and tap-to-choose disambiguation cards.
- **Household Controls:** Supports up to 5 askers, a primary approver, and an optional backup approver. Approvers can configure per-order and monthly spending caps directly in chat, enable opt-in emergency cash on delivery, manage daily lists and nudges, and review delivery tracking and arrival checks.
- **Demo Store PWA & Web Dashboards:** Includes an installable Demo Store web app (`Open in store` cart handoff), a static Home Page, a read-only Judge Demo Screen, and a live Observability Dashboard with a Prometheus `/metrics` endpoint.
- **External MCP Agent Support:** Connects external MCP clients (such as Claude Code or Claude Desktop) via per-member scoped keys on a dedicated endpoint—still enforcing human confirmation and approval in chat.

---

## See It Work

Recorded on two phones over WhatsApp:

| Normal Order | Cart Changed After Confirm |
|---|---|
| ![Two phones showing the paid receipt for Rs 213, simulated UPI](docs/assets/demo-paid.png) | ![Two phones showing Order blocked, store total now Rs 2,189, approved up to Rs 245](docs/assets/demo-blocked.png) |
| Asker confirms, approver approves and pays with simulated UPI. Receipts sent to both phones. | Live cart drifted to Rs 2,189 (approved ceiling Rs 245). Order blocked with zero checkout calls. |

---

## Quick Start

### 1. Zero-Config Interactive Demo

No WhatsApp account, API keys, or external services required. Requires **Python 3.11+**.

```bash
git clone https://github.com/Sky00raider/Ordr.git
cd Ordr
python -m venv .venv
.venv\Scripts\activate          # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
python -m ordr.demo
```

This starts the demo store and approval gate locally and runs six end-to-end scenarios over real MCP calls: the five AI tools, a normal order, a tampered cart after confirmation (blocked), a price jump (blocked), cancellation, and audit log verification. Pass `--pause` to step through interactively or `--lang kn` for Kannada output.

### 2. Full Local Stack

```bash
cp .env.example .env            # Configure CHANNEL, INTERNAL_TOKEN, SERVER_KEY, and LLM key
python -m ordr.start            # Validates config and starts Store, Gate, and Bot
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for household setup (`python -m ordr.setup`), channel configuration (WhatsApp, Telegram, Console), web dashboards, and tunneling instructions.

### 3. Development & Tests

```bash
ruff check .
ruff format --check .
pytest -q
```

---

## Project Structure

```text
├── src/ordr/
│   ├── gate/        # MCP approval gate, policy checks, state machine, SQLite store, audit log
│   ├── bot/         # WhatsApp (Meta/Vonage), Telegram, Console channels, LLM loop, STT/TTS
│   ├── store/       # Demo grocery store MCP server, catalogue, and installable PWA
│   ├── matching/    # Item matching evaluation harness
│   ├── web/         # Home page, Judge demo screen, and Observability metrics dashboard
│   ├── config.py    # Environment settings and policy.json loader
│   ├── contracts.py # Shared data contracts and invariants
│   ├── demo.py      # Self-contained 6-scene MCP demo runner
│   ├── setup.py     # Household bootstrap CLI
│   └── start.py     # Unified process launcher
├── scripts/         # Catalogue builder and utility scripts
├── tests/           # Unit, contract, and end-to-end test suite
├── docs/            # Architecture (TRD), product specs (PRD), and external agent guide
└── strata/          # Companion git-audit and README verification tool
```

---

## Documentation

- [Setup & Contributing Guide](CONTRIBUTING.md)
- [Technical Design Document (TRD)](docs/TRD.md)
- [Connecting External AI Agents (Claude Code / Desktop)](docs/agent-guide.md)
- [Product Requirements (PRD v1.4)](docs/Ordr-PRD-v1.4.md) & [v1.5 Changes](docs/PRD-v1.5-changes.md)

---

## Disclaimer & License

The included demo store is modelled on Swiggy Instamart's published MCP tool schemas for demonstration and testing purposes. Ordr is **not affiliated with Swiggy** and places **no real orders**.

Released under the [MIT License](LICENSE).
