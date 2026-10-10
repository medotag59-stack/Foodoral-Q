---
name: FoodoralQ web order handoff
description: Approved boundary and testing constraints for web checkout orders entering the Telegram bot's existing workflow.
---

Web checkout submissions enter the PostgreSQL queue. The bot-side worker revalidates the current menu and writes accepted web orders using the existing bot order format. Keep phone numbers and coordinates out of public status responses; use a bearer tracking token for web status. Tests must use synthetic data and mocked notifications.

The user approved running the single main() Telegram polling consumer and enabling web order intake in Development after confirming there is no deployment/other poller, the lock is held by main(), and the queue is empty. Do not place a real test order. Production intake/cutover, importing old orders, production schema changes, publishing, or starting a second poller require separate approval and a fresh poller/deployment check.

**Why:** A single PostgreSQL advisory lock prevents duplicate consumers sharing that database, but Development and production can use different databases; accepting orders in one environment does not authorize a production cutover.

**How to apply:** Keep the normal Development workflow on main(), verify the lock and queue before enabling FOODORALQ_WEB_ORDERS_ENABLED there, and use mocked queue/Telegram sends for tests. Keep production settings untouched unless the user separately approves cutover. Preserve existing order/status controls and revalidate prices and availability at processing time.