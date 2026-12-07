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

### Build a fictional company for a sales agent

Say "build me a company like X" or run `/town:build-company`. Claude describes the company with you (description,
documents or URLs, your agent's tool list), runs `company build`, shows you `review.md` and builds only once you approve
it, then reports the row counts and how many truths were planted. The company is stored in
`town/companies/<slug>/v<N>/`. Connect your agent to it over MCP with `company serve` (stdio, or HTTP with
`TOWN_COMPANY_TOKEN`), and score each session with `company score`. The same commands are `town company build|serve|score`
in the Town CLI. Building calls the models of your own key: an OpenAI or Anthropic API key (`OPENAI_API_KEY` or
`ANTHROPIC_API_KEY`; with both set, choose with `TOWN_LLM_PROVIDER`).

## What it does and does not do

- Records Python agents that use SQLite or reach AWS through boto3/botocore, including child Python processes.
- Assesses agents that work on a SQLite database or on EC2. The simulated EC2 account is Moto on localhost, not AWS.
- The assessment step calls a model (needs `OPENAI_API_KEY`). It is sent structure and recorded operations, not rows.
- Needs Python 3.11+ for the CLI. The engine installs from the compiled `town-engine` wheel on PyPI; no repository access is needed.
- Developers can install a checkout with `town.py setup --source /path/to/town`.
- Does not judge correctness from traces alone.

`sdk/` is a copy of `sdk/python` from the repository root; a test keeps the two identical.
