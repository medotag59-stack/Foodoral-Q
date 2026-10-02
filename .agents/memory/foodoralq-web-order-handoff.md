---
name: FoodoralQ web order handoff
description: Approved boundary and testing constraints for web checkout orders entering the Telegram bot's existing workflow.
---

Web checkout submissions enter a private SQLite queue. The bot-side worker revalidates the current menu and is the only path that writes accepted web orders using the existing bot order format. Keep phone numbers and coordinates out of public status responses; use a bearer tracking token for web status. Do not start Telegram polling or send real messages during tests; use temporary storage and mocked notifications.

**Why:** The existing order store is rewritten as a whole file without cross-process locking, while web customers have no Telegram user ID. A queue avoids competing writers, preserves manager controls, and enables status tracking without exposing delivery details.

**How to apply:** Preserve the existing Telegram order flow. Validate prices and availability again at processing time, clear queued contact data after terminal processing, and test notification routing with a fake bot rather than the live Telegram API.