---
name: FoodoralQ web order handoff
description: Approved boundary and testing constraints for web checkout orders entering the Telegram bot's existing workflow.
---

Web checkout submissions enter the PostgreSQL queue. The bot-side worker revalidates the current menu and writes accepted web orders using the existing bot order format. Keep phone numbers and coordinates out of public status responses; use a bearer tracking token for web status. Tests must use synthetic data and mocked notifications.

The user approved running the single main() Telegram polling consumer from the Development workflow after checking that no deployment or other poller was active and the Development lock was free. Keep web order intake disabled during read-only verification. Do not import existing real orders, change production schema, publish, or start a second poller without separate approval and a fresh poller/deployment check.

**Why:** A single PostgreSQL advisory lock prevents duplicate consumers sharing that database, but Development and production can use different databases; accepting web orders is a separate live-data action.

**How to apply:** Keep the normal Development workflow on main(), set its polling flag only after confirming no active deployment/worker, and leave FOODORALQ_WEB_ORDERS_ENABLED unset unless live web intake is separately approved. Preserve the Telegram order/status controls and order shape, revalidate prices and availability at processing time, and use fake Telegram sends for tests.