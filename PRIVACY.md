# Ordr privacy policy

Last updated: 30 November 2026

Ordr is a student hackathon project (wHACKiest 2026). It is a demo. It places no real orders and takes no real payments. It talks only to people a household's approver has added.

## What Ordr keeps

On the team's own machine, in local SQLite files:

- Each member's WhatsApp number, label (a name such as "Amma"), role (asker or approver), language and voice setting.
- Orders made in the demo store: items, quantities, totals, and their state (asked, confirmed, approved, paid, stopped).
- An audit log of who pressed which button and when.
- Message IDs, only to ignore repeated messages.

Ordr does not keep voice notes. It does not sell or share data for advertising.

## Who else sees it

- **Meta (WhatsApp Cloud API)** carries the messages. See WhatsApp's own privacy policy.
- **Anthropic** receives an asker's text request so the bot can match it to store items.
- **Sarvam** turns text into speech for voice replies, and may turn voice notes into text.
- The **demo store** is our own dummy store. It is not connected to any real shop.

## Deletion

Ask the household's approver to send `remove` for a member, or open an issue at https://github.com/Sky00raider/Ordr/issues asking us to delete your data. We delete it from the local files. All demo data is deleted after the hackathon.
