---
name: assess-agent
description: Assess the user's agent with Town - set up the Town engine, wrap the agent with the Town SDK, record what it does, then generate test data and scenarios, run the agent on a simulated environment and report a score. Use when the user says "use town to assess the agent", "assess my agent with town", "town assessment", "wrap my agent with town", "record my agent's traces with town", "town report", or asks to check an agent's changes with Town in CI.
---

# Assess an agent with Town

Town checks whether an agent really did what it says it did, by reading the state of the system it worked on.
This skill takes the user's agent from nothing to a report:

1. set up the Town engine (once);
2. wrap the agent with the Town SDK and record real runs;
3. let the CLI turn the recordings into a profile, frozen test data and qualified scenarios, run the agent on a
   simulated environment on this machine, and write the report;
4. optionally set up the pull-request check.

The helper is `python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py"`, called `town.py` below. Recording needs Python 3.9+
and nothing else. Traces stay in `.town/` in the project, readable by the user only.

What Town can assess today: a Python agent that works on a **SQLite database** or on **AWS EC2 through
boto3/botocore** (directly or through a child Python process). For anything else, record and summarise (steps 2 to 6),
say plainly that the simulated assessment does not cover that system yet, and stop there.

## Steps

0. **Set up and inspect prerequisites.** Run `town.py setup`; it installs the engine if needed and ends with doctor.
   Then run `town.py doctor --offline` for information. Explain any missing prerequisites and their fixes, but do not
   block recording or summarising: those steps do not use a model.

1. **Confirm the engine command.** The engine is in a private environment in `~/.town/engine`; setup does not touch the
   agent's environment. Every `town-engine ...` command below is run as `town.py engine -- ...`.

2. **Find the agent.** Read the project to find how the agent is started (README, `pyproject.toml` scripts, `Makefile`,
   `Dockerfile`, a `main`/`agent`/`cli` module) and which system it changes (a SQLite file, AWS). Confirm with the user
   if there is more than one candidate. The assessment needs a command that runs the agent on **one task given as
   text** and exits; if the agent only runs as a server or a chat loop, write a small entry script under `town/` that
   calls the agent's own code on one task, and show it to the user. Do not change the agent's code.

3. **Check where the calls will go.** Recording does not change what the agent does. If the agent would run against a
   real AWS account or a production database, tell the user plainly that its calls will be real, and ask before running
   it. Prefer a sandbox account, a test endpoint (`AWS_ENDPOINT_URL`), a copy of the database, or read-only tasks.

4. **Wrap it.** Offer the two ways and use the one the user picks. Default to the first.
   - **No code change:** run the agent's usual command through the helper. Child Python processes are recorded too.
     ```
     python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py" run --name <short-task-label> -- <the agent's usual command>
     ```
   - **Permanent:** install the SDK into the agent's own environment and add two lines at the top of its entry point.
     Show the diff and get the user's agreement before editing.
     ```
     python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py" install --python <the agent's python>
     ```
     ```python
     import town_sdk
     town_sdk.install()
     ```
     With this option create the directory first (`mkdir -p -m 700 .town/traces`; the SDK does not create it and
     records nothing without it) and set `TOWN_TRACE_FILE=.town/traces/<run>.jsonl` when running the agent.

   Set `TOWN_TRACE_RESPONSES=1` for the recorded runs if the user agrees: what the system answered is then kept in the
   local trace too, and Town can check that its simulated environment answers the same way. It stays in `.town/`.

   Add `--no-values` (or `TOWN_TRACE_VALUES=0`) if the user does not want parameter values recorded. Values under
   secret-looking names are removed either way, and credentials are never read.

5. **Record runs.** Run the agent on the tasks the user cares about, one `run` per task, with a `--name` that says what
   the task was. Three to six different tasks give a far better assessment than one task repeated. Do not invent tasks
   that change real infrastructure; ask the user which tasks are safe to run.

6. **Summarise.** Show the user the output of
   ```
   python3 "${CLAUDE_PLUGIN_ROOT}/scripts/town.py" summary
   ```
   Keep your own message short: the headline line, anything surprising (state-changing calls the user did not expect,
   repeated errors, calls to an endpoint they did not expect), and where the files are. Do not paste trace contents.
   Be clear that this shows what the agent called, not whether the result was correct.

7. **Describe the environment.** Before the simulated assessment begins, run `town.py doctor` with live checks. If
   `ready` is false or a required check fails, explain each failure and fix, then stop before setting up or running the
   simulated environment. If `town/town.json` already exists, the project was set up before. Read its
   agent command and environment: if they are the agent and system being assessed now, keep the file and skip this
   step. If they are another agent's, stop and ask the user: `sim init` overwrites the file (including settings edited
   by hand) and the earlier agent's results in `town/`, so either replace it with their agreement or assess the second
   agent from its own directory with `--root`. Never run `sim assess` on a setup that names a different agent. Otherwise ask the user before this step: the model that writes the test data sees the structure
   of the database (table and column names, types, the look of values), not its rows. Values of small-vocabulary
   columns (a status, a class) stay on this machine unless the user names the column with `--share-values`. Where a
   text column holds JSON objects, the field names they all have are structure and are seen too; what they hold is not.
   - SQLite agent:
     ```
     town.py engine -- sim init --environment sqlite --db <the agent's database> \
         --start-db <a copy of the database as it was before the recorded runs, if there is one> \
         --agent-command "<command that runs the agent on one task> {task}"
     ```
     The agent must open the database named by the `TOWN_DATABASE` environment variable when it is set; `{TOWN_DATABASE}`
     can also be written in the command.
   - EC2 agent: `town.py engine -- sim init --environment ec2 --option region=<region> --agent-command "... {task}"`.
     The simulated account is Moto on localhost. It is not AWS, and the report says so.
     Town points the agent at it through `AWS_ENDPOINT_URL` and test credentials in the environment. **Before
     assessing, read how the agent builds its AWS clients.** If any client is given an `endpoint_url`, access keys, a
     profile or a session in code, the environment is ignored and the generated tasks would run on the real account:
     stop, show the user the lines, and go on only once the agent takes its endpoint and credentials from the
     environment (in the entry script under `town/`, not by editing the agent, unless the user agrees).
   Add `--note "<fact>"` for anything fixed in the agent that test data must agree with (a hard-coded customer, a date).

8. **Assess.** This step calls a model to write the profile, the test data and the scenarios, so it needs
   `OPENAI_API_KEY` in the environment. Tell the user that table and column names and the recorded operations are sent
   to that model, and get their go-ahead. Then:
   ```
   town.py engine -- sim assess --name "<agent name>" --author gpt-5 --data-author gpt-4o-mini --reviewer gpt-4o-mini
   ```
   `sim assess` runs each scenario three times by default, or uses `repeat` from `town/town.json`; `--repeat N` overrides
   the count. A scenario passes only when all its runs pass. Report the per-scenario run counts, not only the score.
   The data author and reviewer are low-cost models; the scenario author uses `gpt-5`. The reviewer must differ from the author.
   It prints each stage. When it ends, open `town/assessment.md` and give the user: the score, how many scenarios
   qualified and how many were rejected, each failure in one line (what was asked, what the state showed), and the
   limits the report lists. Point them to `town/assessment.html` for the full report. Do not soften a failure and do not
   add findings the report does not contain.

9. **Pull-request check (only if the user asks).** The baseline is what a change is compared with, so it must come
   from the unchanged agent: run `town.py engine -- ci baseline` on the base branch (or a clean checkout of it), never
   on a branch that already holds the change, and commit it there. Then, on the change,
   `town.py engine -- ci plan --base <branch>` shows which scenarios it affects and
   `town.py engine -- ci run --base <branch>` runs them. If the base branch has no committed baseline, say so and make
   one first; a baseline taken from the changed code would hide a regression.
   To run it on every pull request in GitHub Actions, copy `templates/town-ci.yml` from this plugin to
   `.github/workflows/town.yml` and add a step that installs the agent's dependencies. The template installs the
   engine from PyPI and the SDK from the public Town plugin repository; no Town repository secret is needed.
   The check needs `town/` (not `.town/`) in the repository. Before committing it, tell the user what it holds for a
   SQLite agent: the structure of the database, the values of its small-vocabulary columns (shared with the model or
   not), and the frozen test states built from them. Commit it only with their agreement, and not to a repository
   whose readers may not see those values.

10. **No simulated environment for this agent?** Pack the traces with `town.py bundle` and tell the user to send
   `.town/town-traces.tar.gz` to their Town contact. Do not upload it anywhere yourself.

## Rules

- Never run the agent against real infrastructure without the user's explicit go-ahead for that task.
- Never print, copy or commit credentials or the contents of `.town/`. The helper keeps `.town/` out of git.
- Report only what the traces show. Do not state that the agent is correct, safe or reliable from traces alone.
- The simulated environment stands in for the user's real system. Never describe a result as proven on the real system.
- Use the Town CLI for the assessment. Do not write your own scenarios, test data or verdicts in its place.
