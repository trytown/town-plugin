---
name: build-company
description: Build a fictional company with Town for the user's sales agent to work in - a CRM (accounts, contacts, deals, notes), Slack and signals with planted truths - serve it to the agent over MCP and score what the agent found. Use when the user says "build me a company like X", "synthetic company", "fake company", "fake CRM for my agent", "test my sales agent on a fake CRM", "town company build", or asks how to connect their agent to a Town company or score it.
---

# Build a fictional company for an agent

Town builds a fictional company that looks like the user's customers: accounts, contacts, reps, deals, call notes,
Slack messages and signals, with a few truths planted in them (who the champion of a deal is, what blocks it, which
competitor is in it, when budget opens, a risk, a CRM field that is wrong). The user's agent talks to the company over
MCP, and Town then scores which planted truths it found and whether its CRM writes were right.

1. build the company from a description (once per version);
2. connect the user's agent to it with `company serve`;
3. score each session with `company score`.

The helper is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py"`, called `town.py` below. Every `town-engine ...`
command is run as `town.py engine -- ...`. The Town CLI (`town company ...`) runs the same engine, so a user who has
`town` installed can run the same commands as `town company build ...`.

## Steps

0. **Install and check prerequisites before a build.** Run `town.py setup`; it installs the engine if needed and ends
   with doctor. Then run `town.py doctor` with live checks. If it reports `ready: no` or a required check fails,
   explain the failures and fixes, then stop. Builds use live model calls, so do not substitute the offline check.

1. **Confirm the company commands.** Check the installed engine with `town.py engine -- company build --help`; if it
   answers `invalid choice`, the install predates them: run `town.py setup --upgrade`.

2. **Gather what the company should look like.** Ask for, and use only what the user gives you:
   - a description of the company the agent sells to or works for, in a few sentences (industry, product, pricing,
     who buys it, sales motion, region, CRM and chat tools). A real company may be named as the model ("like X"); Town
     invents a fictional one and never reuses the real name;
   - documents or URLs about it (`--docs PATH_OR_URL ...`). URLs are fetched; with `--offline` nothing is fetched and
     only local files are read;
   - the agent's tool list, if the agent already has one (a JSON file, `--agent-tools FILE`), so the company is shaped
     around the tools the agent really calls.
   Size is `--size small` (default) or `medium`.

3. **Tell the user what is sent to a model.** The build calls the models of the user's own key: an OpenAI or
   Anthropic API key (`OPENAI_API_KEY`: `--model` default `gpt-5.4`, `--bulk-model` default `gpt-5.4-mini`;
   `ANTHROPIC_API_KEY`: `claude-opus-5-5` and `claude-haiku-5-5`; with both keys set, `TOWN_LLM_PROVIDER` chooses).
   The description, the documents and the tool list are sent to that provider. Get the user's go-ahead.

4. **Build, and get the owner's approval.** Run, without `--yes`:
   ```
   town.py engine -- company build --desc "<description>" [--docs ...] [--agent-tools FILE] --lake local
   ```
   It prints a JSON summary. The first run stops with `"status": "blocked"` and a `need`:
   - `owner questions`: an essential fact is missing. Read `questions.json` in the printed `version` directory, ask the
     user each question, write their answers to a JSON file (`{"<field>": <answer>, ...}`) and run the same command
     again with `--answers FILE`. Each answer must have the brief's shape: `name`, `industry`, `product`, `region` are
     strings; `motion` is exactly `"plg"`, `"sales_led"` or `"hybrid"`; `icp` is
     `{"segments": [...], "titles": [...]}`; `pricing` is `{"model": "...", "acv_range": {"min": N, "max": N}}`;
     `systems` is `{"crm": "...", "chat": "..."}`; `sales_stages` and `competitors` are non-empty lists of strings.
   - `owner review`: read `review.md` in the `version` directory and show it to the user in full: the brief (and
     where each field came from), the facts, the counts, the stages, blockers and risks. Ask whether it is right.
     If they want changes, put their words in the answers file as `"corrections": ["<correction>", ...]` and run again.
     When they approve, add `"review": "continue"` and `"spec_sha256": "<the spec_sha256 printed in review.md>"` to the
     answers file and run again with `--answers FILE`. Never pass `--yes` for the user: it skips their review. Use it
     only if the user says so for this build.
   - any other `need` (a `Town defect`, a blocked fetch): show it to the user with the files it names and stop.

5. **Report the result.** When the status is `complete` (or `complete_with_limits`, say so and name the limits), give
   the user: the company slug and version, the row counts per table from the summary, how many truths were planted
   (the length of `truths.json`, never its contents; the printed summary's `solver_results` hold the truths' answers,
   so do not paste the summary), and where it is stored (`town/companies/<slug>/v<N>/`, and the
   lake keys when `--lake` published it). The same description, documents and options build the same version again
   without new model calls.

6. **Connect the user's agent.** `company serve` serves the company over MCP. Reads: `search_accounts`, `get_account`,
   `list_deals`, `get_deal`, `search_notes`, `list_slack_channels`, `read_slack_channel`, `search_slack`,
   `search_signals`, `list_reps`. Writes: `update_deal`, `create_note`, `post_slack`; they land in the session only,
   never in the company version. Each session is recorded in `town/companies/<slug>/v<N>/runs/<session_id>/`.
   - **stdio** (Claude Code, Cursor and other MCP clients that start the server): add to the client's MCP config
     (`.mcp.json`, `.cursor/mcp.json`, ...), with absolute paths:
     ```json
     {
       "mcpServers": {
         "town-company": {
           "command": "/home/<user>/.town/engine/bin/town-engine",
           "args": ["company", "serve", "<slug>", "--root", "<absolute project dir>", "--transport", "stdio"]
         }
       }
     }
     ```
     (`"command": "town", "args": ["company", "serve", ...]` works the same when the Town CLI is installed.)
   - **HTTP** (an agent running elsewhere): set a token and start the server, then give the agent the URL and the token
     as a bearer token:
     ```
     export TOWN_COMPANY_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
     town.py engine -- company serve <slug> --transport http --host 127.0.0.1 --port 8765
     ```
     Keep `--host 127.0.0.1` unless the user wants it reachable from other machines.
   Then let the user (or their agent) work on the tasks they care about, for example "which deals at risk this quarter,
   and why", "who is the real champion on deal X", "update the CRM where it is wrong".

7. **Score.** After a session, take the run directory it was recorded in and, if the user has the agent's final
   answer as text, a file with it:
   ```
   town.py engine -- company score <slug> --run town/companies/<slug>/v<N>/runs/<session_id> [--answer answer.md]
   ```
   Give the user what it prints: which planted truths the agent found and which it missed, and whether each CRM write
   was right. Do not add findings the score does not contain.

8. **Qualify the company.** Run the reference, no-op and broken-agent controls before relying on a company:
   ```
   town.py engine -- company qualify <slug> [--reference-model NAME] [--model JUDGE_MODEL] [--attempts N]
   ```
   The reference model defaults to `gpt-5.4`; `--model` selects the score judge, and `--judge-model` is its alias.

## Rules

- Never show, quote or summarise `truths.json`, `truths.draft.json`, `feedback.jsonl`, clues or hints to the user's
  agent, and never put them in its prompt, tools or config: the score is only worth something if the agent finds the
  truths itself. To the user, give the truth count; show the truths themselves only if the user asks, after the agent's
  sessions are scored.
- Never pass `--yes` on the user's behalf; their approval of `review.md` is the build's owner review.
- The company is fictional. Never describe a result as how the agent does on the user's real CRM.
- Use the Town CLI to build, serve and score. Do not write rows, truths or scores yourself in its place.
