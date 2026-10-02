---
name: FoodoralQ catalog source
description: User-approved source of truth and isolation boundary for the FoodoralQ web catalog.
---

The public web catalog must read the active restaurant and menu data through the read-only web API. Do not use legacy `data/` files or fabricate catalog fallbacks. Public web requests must not write directly to the bot's order store.

**Why:** The user approved this approach to show current bot-managed restaurants and menus while keeping the public catalog API read-only.

**How to apply:** Expose only public restaurant and product fields from the catalog API. Keep order intake and bot-side order processing on the separate queued path described in [FoodoralQ web order handoff](foodoralq-web-order-handoff.md).