# Town SDK (Python)

Records the AWS API calls, the SQLite statements and the other HTTP requests an agent makes, from inside the agent's
process, and sends them to a Town collector. It has no dependencies.

## Install

```
pip install ./sdk/python
```

## Switch it on

Either one line in the agent's entry point:

```python
import town_sdk
town_sdk.install()
```

or no code change at all, which also records child Python processes (for example an MCP server or the AWS CLI):

```
town-run python agent.py
```

## Where events go

| Variable | Meaning |
| --- | --- |
| `TOWN_TRACE_URL` | Collector address. Start one with `town-engine sdk collect --out <dir>`. |
| `TOWN_TRACE_TOKEN` | Bearer token the collector requires. |
| `TOWN_TRACE_FILE` | Append events to this file as well, or instead. |
| `TOWN_TRACE_SESSION` | Id of this agent run. Generated if not set; child processes inherit it. |
| `TOWN_TRACE_VALUES=0` | Record parameter names only, no values. |
| `TOWN_TRACE_RAN=1` | Also list every file and function of the agent whose code ran, and the agent's other files it opened (names only). Town sets it when it runs a scenario; leave it unset in production. |
| `TOWN_TRACE_HTTP=0` | Do not record HTTP requests. |
| `TOWN_TRACE_RESPONSES=1` | Also record what the service answered (secret-named values removed). `shape` records only the structure. Off by default. |

## What is recorded

One event per boto3/botocore call: service, operation, parameters, outcome, error code, duration, endpoint and region.
Credentials are never read. Values under names that look like secrets (`password`, `token`, `secret`, `UserData`, ...)
are replaced with `[removed]`, strings are cut at 300 characters and binary values are replaced by their length.

One event per other HTTP request (`http_call`): host, method, path, status and duration. It covers `http.client`
(so `urllib`, `requests` and `urllib3`) and `httpx` when installed (the OpenAI and Anthropic clients use it). The query
string, the headers and the body are not read. A path segment longer than 32 characters is replaced with `[removed]`,
and with `TOWN_TRACE_VALUES=0` so is every segment holding a digit. An AWS call is recorded once, as the AWS call.

Once per system and endpoint a `system` event notes what made the calls and what answered: the client library and
its version, the API version the library speaks, and what the server said it is (`server`, `server_version`). The
three are kept apart. One that the system does not report is left empty; it is never filled in from another.

Recording never raises into the agent. If the collector cannot be reached the event is dropped after two seconds.

## Limits

- Python agents only. An HTTP request made through another client (`aiohttp`, `pycurl`, a raw socket) is not recorded.
- Of an HTTP request only where it went and how it ended is recorded: no body, so no model prompt or response.
- A call made by a process that was not started under `town-run`, and did not call `install()`, is not seen. Town
  compares the SDK's trace with what the test endpoint received and reports any difference.
