# Town plugin for Claude Code

Assesses your agent with Town from inside Claude Code: installs the Town CLI, wraps the agent with the Town SDK, records what it does, then generates test data and scenarios, runs the agent on a simulated environment and reports a score.

## Install

```
claude plugin marketplace add trytown/town-plugin
claude plugin install town@town
```

or, inside a session, `/plugin marketplace add trytown/town-plugin` and `/plugin install town@town`.

## Use

In the agent's repository, say:

> use town to assess the agent

or run `/town:assess-agent`. Claude installs the Town CLI in `~/.town/engine` (once), finds how the agent is started,
wraps it with the Town SDK (no code change by default), records runs on the tasks you choose, and then has the CLI
build the test data and scenarios, run the agent on a simulated environment on your machine, and write
`town/assessment.html`. Traces stay in `.town/`.

### Create a simulated company and test your agent in it

Say "build me a company like X" or run `/town:build-company`. Claude runs the whole flow with you: checks the
install and your model key, writes `company.md` with you (what the company sells, every system your team uses and
what it holds, the agent under test), runs `company create` (the CRM, calls, emails and Slack, plus every other system
you named, researched from its public API docs and simulated), answers any questions it stops on with you, reports
the world and its qualify status, connects your agent over MCP (Claude Code, another MCP client, or by URL) and
scores each session. The company is stored in `town/companies/<slug>/v<N>/`. The same commands are
`town company create|show|serve|score` in the Town CLI. Model calls use your own key: an OpenAI or Anthropic API key
(`OPENAI_API_KEY` or `ANTHROPIC_API_KEY`; with both set, choose with `TOWN_LLM_PROVIDER`).

## What it does and does not do

- Records Python agents that use SQLite or reach AWS through boto3/botocore, including child Python processes.
- Assesses agents that work on a SQLite database or on EC2. The simulated EC2 account is Moto on localhost, not AWS.
- The assessment step calls a model (needs `OPENAI_API_KEY`). It is sent structure and recorded operations, not rows.
- Needs Python 3.11+ for the CLI. The engine installs from the compiled `town-engine` wheel on PyPI; no repository access is needed.
- Developers can install a checkout with `town.py setup --source /path/to/town`.
- Does not judge correctness from traces alone.

`sdk/` is a copy of `sdk/python` from the repository root; a test keeps the two identical.
