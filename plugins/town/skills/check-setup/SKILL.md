---
name: check-setup
description: Check Town prerequisites when the user asks whether Town is set up, a Town command fails, or before a first company build.
---

# Check Town setup

Run `town.py setup` first; it installs the engine if needed and ends with doctor. Then use `town.py doctor` with live checks when the user asks whether Town is configured, a Town command fails, or before their first build. Explain each failed required check and its fix; mention optional warnings without treating them as blockers. Do not proceed with a build when `ready` is false. Never repeat, quote, or partially reveal a key or token value.
