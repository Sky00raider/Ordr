# Connecting an AI agent to Ordr (Phase 2)

Any MCP agent can shop for one member of a family: an asker, or the approver themself. It can search the store and send a list to WhatsApp. It cannot buy anything.

- **An asker's key:** the asker taps Confirm, and then the approver approves and pays, all on WhatsApp, the same as a voice order.
- **The approver's own key (one tap):** there is no asker step. The approver gets one card, "Your AI made this list. Please check it:", with the items, total, ceiling, address and safe phrase. Their own Approve tap places the order (the log still records the confirm and the approval, in one step), then they pay by UPI. Reject ends it. All the usual checks run: caps, price ceiling, the re-read of the cart, the re-read of the order.

## 1. Start the endpoint

The gate starts the agent endpoint itself on `127.0.0.1:8005` (`AGENT_PORT`). Tunnel that port, and never 8002:

```
cloudflared tunnel --url http://127.0.0.1:8005
```

Put the tunnel address plus `/mcp` in `.env` as `AGENT_PUBLIC_URL` (for example `https://abc.trycloudflare.com/mcp`), then restart the gate. The key message then shows the full setup line.

## 2. Get a key

1. The asker, or the approver, sends **connect AI** (or ಎಐ ಸಂಪರ್ಕಿಸಿ) to Ordr on WhatsApp.
2. They tap **🔑 Get key**.
3. Ordr sends the key once, as text, with the address and the `claude mcp add` line. Ordr keeps only a hash of the key, so a lost key cannot be shown again. Send connect AI again for a new key. The new key stops the old one.
4. When an asker connects, the approver gets a message saying an AI assistant was connected.

To stop the key, the same person sends **disconnect AI** and taps **🔌 Disconnect**. The key stops working at once, even in the middle of a session. Removing an asker also ends their key.

## 3. Claude Code

```
claude mcp add --transport http ordr https://<agent-tunnel>/mcp --header "Authorization: Bearer <key>"
```

Then in Claude Code: `Plan 5 dinners for 2 and order the ingredients.`

## 4. Claude Desktop

Claude Desktop's config file runs local servers, so it reaches a remote server through `mcp-remote` (needs Node.js). Edit `claude_desktop_config.json` (Settings, Developer, Edit Config):

```json
{
  "mcpServers": {
    "ordr": {
      "command": "npx",
      "args": ["mcp-remote", "https://<agent-tunnel>/mcp", "--header", "Authorization:${ORDR_AUTH}"],
      "env": { "ORDR_AUTH": "Bearer <key>" }
    }
  }
}
```

The header has no space after the colon because spaces inside `args` break on Windows, so the space goes in the env value. Restart Claude Desktop. We have not yet run this live on the demo laptop.

A claude.ai connector would need OAuth, which is on the roadmap.

## What the agent can and cannot do

| Can | Cannot |
|---|---|
| `search_products`, `prepare_order`, `get_order_status`, `abort_order`, `get_audit_log` | checkout, Confirm, Approve, pay, pick an address, set a total |
| See and stop the orders made with its own key | See another member's or another family's orders |

- Item IDs must come from a search made in the last 15 minutes. A made-up ID is refused with a reason.
- `prepare_order` answers with `"bought": false` and a `next` sentence saying what happens on WhatsApp.
- The asker's read-back, or the approver's one card, starts "Your AI made this list." so they know they did not say it themselves.
- With the approver's key the agent is no more powerful: the Approve, Pay and Reject taps still come only from the approver's own WhatsApp number, for that one order.
- Caps, the price ceiling and every final check are the same as for a voice order.

## Limits

- 60 HTTP requests a minute per key, then `429` with `Retry-After`. One tool call is one or two requests.
- 50 failed keys in a minute, from anyone, lock the endpoint for everyone for 30 s, also with `429`. A misconfigured client sending a wrong key triggers this too, so check the key first if you see 429s.
