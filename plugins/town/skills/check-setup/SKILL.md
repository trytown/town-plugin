---
name: check-setup
description: Check Town prerequisites when the user asks whether Town is set up, a Town command fails, or before a first company build.
---

# Check Town setup

Run `town.py setup` first; it installs the engine (Python 3.11 to 3.13) if needed and ends with doctor. If pip cannot find `town-engine` for this machine, say that Town does not publish the engine for this platform yet, name it (`uname -sm`), and stop; do not install from a source checkout unless the user asks. Then use `town.py doctor` with live checks when the user asks whether Town is configured, a Town command fails, or before their first build. Explain each failed required check and its fix; mention optional warnings without treating them as blockers. Do not proceed with a build when `ready` is false. Never repeat, quote, or partially reveal a key or token value. A missing key is set by the user in their own terminal or shell profile (`ANTHROPIC_API_KEY` or `OPENAI_API_KEY`; with both, `TOWN_LLM_PROVIDER` chooses), never pasted into the chat.
