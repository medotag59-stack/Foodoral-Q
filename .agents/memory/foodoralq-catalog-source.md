---
name: FoodoralQ catalog source
description: User-approved source of truth and isolation boundary for the FoodoralQ web catalog.
---

The web catalog must read the active root `restaurants.json` and `restaurant_menus.json` files through a separate read-only API. Do not use legacy `data/` files or fabricate catalog fallbacks. Keep `main.py` and the Telegram bot runtime isolated from the web API.

**Why:** The user approved this approach to show the actual bot-managed restaurants and menus without risking bot behavior or allowing the web catalog to write into bot data.

**How to apply:** For web catalog changes, read those root files directly and expose only public restaurant and product fields. Do not import or edit `main.py` for catalog access.