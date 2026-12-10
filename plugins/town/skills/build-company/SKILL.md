---
name: build-company
description: Run Town end to end for the user's agent - install Town, check the model key, describe the company, create a simulated world of it (CRM, calls, emails, Slack and every other system the description names, researched from public API docs), qualify it, connect the user's agent to it over MCP and score what the agent found. Use when the user says "build me a company like X", "simulate my company", "create a world for my agent", "synthetic company", "fake company", "fake CRM for my agent", "test my sales agent on a fake CRM", "town company create", "town company build", or asks how to connect their agent to a Town company or score it.
---

# Run Town end to end: from install to a scored agent session

Town creates a realistic fictional company: accounts, contacts, deals with stage history, calls with transcripts,
emails, Slack and signals, plus every other system the user's description names (a project tool, a support desk, a
billing or hiring system), researched from that vendor's public API docs and simulated. It plants findable facts with
answers computed in code, qualifies the world with a reference agent and two controls, serves it to the user's agent
over MCP and scores what the agent found.

The helper is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py"`, called `town.py` below. Every engine command is
`town.py engine -- <command>`. The engine itself is `$HOME/.town/engine/bin/town-engine` (or
`$TOWN_ENGINE_HOME/bin/town-engine`); an MCP client starts that binary directly.

Work in the user's project folder. The company is written to `town/companies/<slug>/v<N>/` under it; run every command
from that folder, or pass `--root <that folder>`.

## 1. Install and check

Run `town.py setup`. It installs the engine (Python 3.11 to 3.13) if needed and ends with doctor. Then run
`town.py doctor`.
- If pip cannot find `town-engine` for this machine, say that Town does not publish the engine for this platform
  yet, name the platform (`uname -sm`), and stop. Do not install from a source checkout unless the user asks for it.
- If a required check fails, explain it and its fix, and stop. Optional warnings are not blockers.

## 2. Model key

Town calls the models of the user's own key: `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` (with both set,
`TOWN_LLM_PROVIDER=anthropic|openai` chooses). If doctor reports no usable key, tell the user to set it in their own
terminal or shell profile and restart this session; never ask them to paste a key into the chat, and never print,
echo or write a key. `GITHUB_TOKEN` is optional; it raises the limit for researching systems Town has not seen.

## 3. Describe the company

Write `company.md` with the user, using only what they tell you. It needs, in a few sentences each:
- what the company sells, to whom (segment, buyer titles), how it sells (sales-led, product-led or hybrid, cycle length)
  and how customers pay;
- "Our go-to-market team uses:" and one line per system: its product name and what it holds there (for example
  "Wrike for customer onboarding: every new customer's onboarding project, its tasks, their status, the assignee and
  the due dates");
- the agent they want to test and what it combines.

A real company may be named as the model ("like X"); Town invents a fictional one and never reuses the real name.
Show the file to the user and get their OK before creating.

## 4. Tell the user what it costs and sends, then create

Before the first create, tell the user: the description, and any documents given with `--docs`, are sent to their
model provider; the run uses their key's credit; a company with one system Town has not seen takes about 35 to 75
minutes. Get their go-ahead. Then run it in the background (it outlives a single tool call) and wait for it to finish:

```
town.py engine -- company create --desc-file company.md --json
```

Optional: `--docs SYSTEM=URL_OR_PATH` for a system whose API docs the user has (an OpenAPI file, a Postman
collection or a docs URL), `--size small|medium|large`, `--cost-ceiling USD`.

It prints one JSON object. Read `status`, `verdict`, `slug`, `version`, `systems`, `stop`, `need` and `gaps`:
- `status` `needs_owner`: Town is missing a fact about the company. `need.questions` lists the questions and
  `need.answers_keys` the keys the answers need (`need.answers_example` shows their shape). Ask the user each question,
  write their answers to `answers.json` with exactly those keys, and resume the same run:
  ```
  town.py engine -- company create --resume <run id> --answers answers.json --json
  ```
  The run id is in `need.resume`. Never invent an answer.
- `verdict` `ready` or `degraded` with qualify `customer_ready`: the world is ready (step 5). `degraded` names its
  limits in `gaps`; say them.
- `verdict` `blocked`: say where it stopped (`stop.stage`, `stop.reason`, `stop.detail`) and the gaps, and stop. A
  system marked `unsupported_no_public_docs` can be given its docs with `--docs SYSTEM=URL_OR_PATH`.

## 5. Report the world

Tell the user: the slug and version; each system and its status (`extended`: researched and simulated;
`served_by_build`: built in; `missing`: not simulated, with its reason); the qualify status; and the named limits. For
the full report run `town.py engine -- company show <slug>` (terminal) or `town.py engine -- company show <slug> --ui`
(an offline dashboard in the browser). Never quote the planted facts or their answers.

## 6. Connect the user's agent over MCP

Ask which agent will work in the company, then connect it. Each session is recorded in
`town/companies/<slug>/v<N>/runs/<session_id>/`; the agent's writes stay in its session and never change the company.

- **Claude Code** (a separate session the user runs as the agent): with the user's OK (it changes their Claude Code
  configuration), add the server for this project:
  ```
  claude mcp add --scope project town-company -- "$HOME/.town/engine/bin/town-engine" company serve <slug> --root "$PWD" --transport stdio
  ```
  The user starts a new Claude Code session in this folder and approves the server; its tools appear there.
- **Another MCP client that starts servers** (Cursor, an agent framework): give the user this entry for its MCP config,
  with absolute paths filled in:
  ```json
  {"mcpServers": {"town-company": {"command": "<home>/.town/engine/bin/town-engine",
    "args": ["company", "serve", "<slug>", "--root", "<absolute project folder>", "--transport", "stdio"]}}}
  ```
- **An agent that connects by URL**: start the server in the background and give the user the endpoint:
  ```
  town.py engine -- company serve <slug> --transport http --port 8080
  ```
  The endpoint is `http://127.0.0.1:8080/mcp` (Streamable HTTP). From another machine a token is required: the user
  sets `TOWN_COMPANY_TOKEN` in their own terminal before starting the server with `--host 0.0.0.0`, and their agent sends
  it as `Authorization: Bearer <token>`. Never generate, print or store the token for them in the chat.

Then the user gives their agent the work they care about, in its own words ("which onboarding projects are at risk
and why", "who is the real champion on deal X", "update the CRM where it is wrong").

## 7. Score a session

List the sessions in `town/companies/<slug>/v<N>/runs/`, take the one the user means and, if they have the agent's
final answer as text, a file with it:
```
town.py engine -- company score <slug> --run town/companies/<slug>/v<N>/runs/<session_id> [--answer answer.md]
```
Give the user what it prints: which planted facts the agent found and missed, and whether each write was right. Do not
add findings the score does not contain. To rerun the world's own check: `town.py engine -- company qualify <slug>`.

## Rules

- Never show, quote or summarise `truths.json`, `truths.draft.json`, `gold.json`, `feedback.jsonl`, clues or hints to the
  user's agent, and never put them in its prompt, tools or config: the score is only worth something if the agent
  finds the facts itself. To the user, give counts; show facts only if the user asks, after their sessions are scored.
- Never invent owner answers, and never pass `--yes` for the user.
- The company is fictional. Never describe a result as how the agent does on the user's real systems.
- Use the Town CLI to create, serve and score. Do not write rows, facts or scores yourself in its place.
- Keys and tokens stay in the user's environment: never ask for them in chat, print them or write them to a file.
