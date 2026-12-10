# Town for Onfire: from install to value

Town builds a realistic fictional version of your company, plants facts with answers computed in code, connects your agents to it over MCP, and scores every answer against evidence. You test Brain, Ember, or any agent on your benchmark questions before a customer sees a wrong answer, without touching your tenant.

## 1. Install (about 5 minutes)

```sh
curl -fsSL https://get.trytown.dev | sh     # Town CLI (Node 18+ is installed if missing)
# If `town` is not found:
export PATH="$HOME/.local/bin:$PATH"
town setup
```

`town setup` installs the engine from PyPI; the Town plugin setup step is an alternative. Run `town doctor` after installation:

| Check | Required? |
| --- | --- |
| Node 18+, Python 3.11–3.13, engine extras, an OpenAI or Anthropic API key, writable build directory | Yes |
| Live key validation (OpenAI or Anthropic) and company-model access | Key rejection or no credit fails; network or model access warns |
| Both keys set without `TOWN_LLM_PROVIDER` | Fails, with the command that chooses one |
| `GITHUB_TOKEN` for researching systems Town has not seen | No; optional (anonymous GitHub access covers a few unseen systems an hour) |
| CLI on PATH, CLI/engine versions, Claude plugin and port 8080 | No; warnings only |
| Optional storage, HTTP-auth and trace-import configuration | No; reports only whether each is set |

Use `town doctor --offline` to skip network checks. Doctor output never includes key or token values.

In Claude Code you can use the Town plugin instead:

```text
/plugin marketplace add trytown/town-plugin
/plugin install town@town
```

The plugin's setup step installs `town-engine[bench,mcp]==0.7.18`, a compiled wheel from PyPI. Set an OpenAI or Anthropic API key in your environment (`OPENAI_API_KEY` or `ANTHROPIC_API_KEY`). If both are set, choose one with `export TOWN_LLM_PROVIDER=openai` or `export TOWN_LLM_PROVIDER=anthropic`. If your Anthropic key is not scoped to a workspace, also set `ANTHROPIC_WORKSPACE_ID` to the workspace's ID. No Onfire credentials, traces, or GitHub repository access are needed.

## 2. Build your company (about 10 minutes, about $1)

```sh
town company build --desc-file onfire.md --docs https://<your public pages> --size small
```

If the description leaves out something Town needs (for example the company's industry), the command stops with `needs_owner`, names the missing answers and prints the exact command to continue: put the answers in a JSON file and run `town company create --resume <run id> --answers answers.json`.

Town writes a versioned company: accounts, contacts, deals with stage history, calls with transcripts, emails, Slack, product signals and outside-in data. It plants findable facts (champions, blockers, objections, competitors, budget timing, CRM drift, budget freezes, quiet champions …) and computes the gold answer for each benchmark question from the data itself:

- Stages come only from CRM history or explicit stage fields, never from reading free text.
- Every planted transcript cue is checked by a classifier. A cue that can't be verified is regenerated, or dropped and named in the report. It is never kept with a wrong answer.
- Each version is frozen, so a score change comes from your agent, not the data.

## 3. Qualify it (about 6 minutes, about $1.30)

```sh
town company qualify <slug>
```

A reference agent, a do-nothing agent and a broken agent run against the company through MCP. The version is marked `customer_ready` only if the reference agent fully answers every question in a single attempt and both controls fail. This is the gate that keeps a wrong answer key out of your report.

## 4. Connect your agents

```sh
town company serve <slug> --transport http --port 8080
```

The Streamable HTTP MCP endpoint is `http://127.0.0.1:8080/mcp`. For example, connect it from Claude Code with:

```sh
claude mcp add --transport http town http://127.0.0.1:8080/mcp
```

For another MCP client, use the printed endpoint URL and Streamable HTTP transport. Every session is recorded under `runs/`.

## 5. Benchmark setups A/B/C

```sh
town company bench <slug> --setup A=reference --setup B=<your Brain adapter> --setup C=<your Ember adapter> --repeats 3
```

For each setup, class and question you get:

- checklist coverage;
- wrong facts, each tied to a gold item or an exact source field;
- agreement across the 3 repeats;
- cost and time against your targets (A $9.75 / 63 min, B $3.10 / 26 min, C $3.60 / 30 min);
- the one-time ingest cost, reported separately;
- the thresholds you named: A above 60% on class 6, B/C below 60% on class 8, B/C losing items 16–17.

The first run on a 40-call company: setup A (reference agent on raw tools) scored 98% of checklist items for $0.74 in 2.8 minutes. The do-nothing control scored 0%.

## 6. CI on every change

Your benchmark questions become a regression suite. When you change a prompt, retrieval or a tool, CI reruns only the scenarios that change touches, then passes or blocks with the failing question, the answer and the evidence.

## What you get

- **Failures before production:** a named question with evidence, not a customer complaint.
- **Decisions with numbers:** B/C vs A for each class, plus cost and time.
- **No data risk:** realistic data, without access to your tenant.
- **Repeatable results:** the same frozen company on every run.

## Current limits

- A build currently yields a sample of your benchmark questions (10 for `--size small`), not all 40. `--size` sets data volume (40 calls for small), not question count. The full 40-item set, including the last 13 items still being validated live, is not yet selectable.
- Builds at about 500 calls work ($5.16, 63 minutes), but qualifying at that size needs call search or a larger agent tool budget.
- Setups B and C run through adapters for your products. Town can't run them without your access.
- Nothing has run on your real data yet. That needs your access and permission.
