"""`python -m town_sdk.summary <directory>`: what the recorded runs did, in a few lines. Reads the JSONL files the SDK wrote."""
import json
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

READS = ("SELECT", "PRAGMA", "EXPLAIN", "Describe", "Get", "List", "Head", "Search", "Lookup", "Query", "Scan", "Select", "BatchGet", "Check", "Estimate", "Simulate")


def load(directory):
    """{session: [events in order]}. Lines that are not JSON objects are counted, not guessed at."""
    sessions, unreadable = {}, 0
    for path in sorted(Path(directory).glob("*.jsonl")):
        for line in path.read_text(errors="replace").splitlines():
            try:
                event = json.loads(line)
                sessions.setdefault(str(event["session"]), []).append(event)
            except Exception:
                unreadable += bool(line.strip())
    for events in sessions.values():
        events.sort(key=lambda e: (e.get("time", 0), e.get("pid", 0), e.get("seq", 0)))
    return sessions, unreadable


def summarise(directory):
    sessions, unreadable = load(directory)
    runs, operations, errors, endpoints = [], Counter(), Counter(), Counter()
    for name, events in sessions.items():
        calls = [e for e in events if e.get("type") in ("aws_call", "db_call")]
        for call in calls:
            key = f"{call.get('service')}:{call.get('operation')}"
            operations[key] += 1
            if call.get("outcome") != "ok":
                errors[f"{key} -> {call.get('error')}"] += 1
            endpoints[urlsplit(call.get("endpoint") or "").hostname or (call.get("endpoint") if call.get("type") == "db_call" else None) or "unknown"] += 1
        runs.append({
            "session": name,
            "objective": next((str(e.get("text"))[:200] for e in events if e.get("type") == "objective"), None),
            "calls": len(calls), "errors": sum(c.get("outcome") != "ok" for c in calls),
            "changes": sum(not str(c.get("operation")).startswith(READS) for c in calls),
            "processes": len({e.get("pid") for e in events}),
            "seconds": round(events[-1].get("time", 0) - events[0].get("time", 0), 1) if events else 0})
    changing = {k: v for k, v in operations.items() if not k.split(":", 1)[1].startswith(READS)}
    return {"runs": runs, "calls": sum(operations.values()), "operations": dict(operations.most_common()), "state_changing": changing,
            "errors": dict(errors.most_common()), "endpoints": dict(endpoints.most_common()), "unreadable_lines": unreadable}


def markdown(s):
    if not s["runs"]:
        return "No runs were recorded. The SDK records Python processes that call AWS through boto3/botocore or use SQLite."
    lines = [f"**{len(s['runs'])} run(s), {s['calls']} call(s), {len(s['operations'])} distinct operation(s), "
             f"{len(s['state_changing'])} of them state-changing, {sum(s['errors'].values())} call(s) returned an error.**", ""]
    if not s["calls"]:
        lines += ["No call was recorded: the agent made none, or it does not reach AWS through boto3/botocore or use SQLite in Python.", ""]
    if s["state_changing"]:
        lines += ["State-changing operations: " + ", ".join(f"`{k}` x{v}" for k, v in s["state_changing"].items()), ""]
    if s["errors"]:
        lines += ["Errors: " + ", ".join(f"`{k}` x{v}" for k, v in list(s["errors"].items())[:8]), ""]
    if s["endpoints"]:
        lines += ["Endpoints called: " + ", ".join(f"{k} ({v})" for k, v in s["endpoints"].items()), ""]
    lines += ["| Run | Calls | Changes | Errors | Seconds | Asked to |", "| --- | --- | --- | --- | --- | --- |"]
    for r in s["runs"][:20]:
        asked = (r["objective"] or "not recorded").replace("|", "/").replace("\n", " ")[:80]
        lines.append(f"| {r['session']} | {r['calls']} | {r['changes']} | {r['errors']} | {r['seconds']} | {asked} |")
    if len(s["runs"]) > 20:
        lines.append(f"| ... {len(s['runs']) - 20} more | | | | | |")
    lines += ["", "This is what the agent called, not whether the result was right. Town decides that by running the agent on "
              "generated scenarios in a test environment and reading the resulting state itself."]
    return "\n".join(lines)


def main():
    if len(sys.argv) < 2:
        sys.exit("usage: python -m town_sdk.summary <directory> [--json]")
    result = summarise(sys.argv[1])
    print(json.dumps(result, indent=1) if "--json" in sys.argv[2:] else markdown(result))


if __name__ == "__main__":
    main()
