---
name: FoodoralQ web order handoff
description: Approved boundary and testing constraints for web checkout orders entering the Telegram bot's existing workflow.
---

Web checkout submissions enter the PostgreSQL queue. The bot-side worker revalidates the current menu and writes accepted web orders using the existing bot order format. Keep phone numbers and coordinates out of public status responses; use a bearer tracking token for web status. Tests must use synthetic data and mocked notifications.

The user's current approval covers Development schema changes and synthetic tests only. Do not import existing real orders, change production schema, publish, or enable live polling/intake until separately approved and the old polling process is identified and stopped.

**Why:** The old polling process is not identified, and importing existing history or starting another live consumer risks lost order history or duplicate real orders.

**How to apply:** Preserve the Telegram order/status controls and order shape. Revalidate prices and availability at processing time, clear queued contact data after terminal processing, and use fake Telegram sends. Treat legacy data migration and live cutover as separately approved work.