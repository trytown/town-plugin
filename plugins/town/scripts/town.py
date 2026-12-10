#!/usr/bin/env python3
"""Helper of the Town plugin for Claude Code. Standard library only; recording works from the plugin directory without installing anything.

  town.py setup [--source PATH_OR_URL]                        install the Town CLI (town-engine) in ~/.town/engine, once
  town.py doctor [--json] [--offline]                         check Town's prerequisites
  town.py engine -- <town-engine arguments ...>               run the Town CLI installed by setup, e.g.
      engine -- company build --desc "..."                    build a fictional company with planted truths for an agent
      engine -- company serve <slug> | company score <slug> --run <dir>
                                                              serve it to the agent over MCP; score a recorded session

  town.py run [--name NAME] [--no-values] -- <command ...>   run the agent's command with call recording on
  town.py summary [--json]                                    what the recorded runs did
  town.py install --python <interpreter>                      put the SDK in the agent's environment (for `town_sdk.install()`)
  town.py bundle                                              pack the traces for a full Town assessment

Traces are written under .town/ in the current directory, readable by this user only, and are never sent anywhere."""
import argparse
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path

SDK = Path(__file__).resolve().parent.parent / "sdk"
sys.path.insert(0, str(SDK))


def home():
    root = Path(".town")
    (root / "traces").mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(root, 0o700)
    os.chmod(root / "traces", 0o700)
    if not (root / ".gitignore").exists():
        (root / ".gitignore").write_text("*\n")      # traces hold request parameters; they do not belong in the repository
    return root


def run(args):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        sys.exit("give the agent's command after --, for example: town.py run -- python agent.py")
    name = re.sub(r"[^A-Za-z0-9_-]", "-", args.name or "")[:40]
    session = "-".join(p for p in (time.strftime("%m%d%H%M%S"), name, uuid.uuid4().hex[:6]) if p)
    trace = home() / "traces" / f"{session}.jsonl"
    os.close(os.open(trace, os.O_WRONLY | os.O_CREAT, 0o600))
    env = dict(os.environ, TOWN_TRACE_FILE=str(trace.resolve()), TOWN_TRACE_SESSION=session)
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(SDK / "town_sdk" / "auto"), str(SDK), env.get("PYTHONPATH")) if p)
    env.pop("TOWN_TRACE_URL", None)                  # this helper records locally only
    if args.no_values:
        env["TOWN_TRACE_VALUES"] = "0"
    try:
        code = subprocess.run(command, env=env).returncode
    except FileNotFoundError:
        sys.exit(f"command not found: {command[0]}")
    lines = trace.read_text(errors="replace").splitlines()
    calls = sum('"type": "aws_call"' in line or '"type": "db_call"' in line for line in lines)
    print(f"\n[town] exit code {code}; {calls} call(s) recorded in {trace}", file=sys.stderr)
    if not calls:
        print("[town] nothing was recorded: the SDK sees Python processes that call AWS through boto3/botocore or use a SQLite database", file=sys.stderr)
    sys.exit(code)


def summary(args):
    from town_sdk import summary as module
    result = module.summarise(home() / "traces")
    if args.json:
        import json
        print(json.dumps(result, indent=1))
    else:
        text = module.markdown(result)
        target = home() / "summary.md"
        fresh = target.with_name(f"summary.{uuid.uuid4().hex}.tmp")
        # a new file moved into place: a link left at either name is replaced, never written through
        with os.fdopen(os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(text + "\n")
        os.replace(fresh, target)
        print(text)


def install(args):
    sys.exit(subprocess.run([args.python, "-m", "pip", "install", "--quiet", str(SDK)]).returncode)


ENGINE = Path(os.environ.get("TOWN_ENGINE_HOME") or Path.home() / ".town" / "engine")
ENGINE_VERSION = "0.7.16"


def engine_binary():
    return ENGINE / ("Scripts" if os.name == "nt" else "bin") / ("town-engine.exe" if os.name == "nt" else "town-engine")


def _run_doctor(options=()):
    town = shutil.which("town")
    town_version = _town_cli_version(town) if town else None
    if town and town_version is not None and town_version >= (0, 7, 0):
        command = [town, "doctor", *options]
    elif engine_binary().exists():
        command = [str(engine_binary()), "doctor", *options]
    else:
        print("Town doctor is unavailable; run `town.py setup` first.", file=sys.stderr)
        return 1
    try:
        return subprocess.run(command).returncode
    except OSError as exc:
        print(f"Could not run Town doctor: {type(exc).__name__}.", file=sys.stderr)
        return 1


def _town_cli_version(town):
    try:
        result = subprocess.run([town, "--version"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    match = re.search(r"(?<!\d)(\d+)\.(\d+)\.(\d+)(?!\d)", result.stdout + result.stderr)
    return tuple(map(int, match.groups())) if match else None


def _resolve_engine_source(explicit, checkout):
    if explicit:
        return explicit
    if os.environ.get("TOWN_ENGINE_SOURCE") == "checkout":
        if not (checkout / "pyproject.toml").is_file():
            sys.exit("TOWN_ENGINE_SOURCE=checkout requires a checkout beside this plugin")
        return str(checkout)
    return None


def _engine_requirement(source):
    if source is None:
        return f"town-engine[bench,mcp]=={ENGINE_VERSION}"
    if source.startswith("git+"):
        return f"town-engine[bench,mcp] @ {source}#subdirectory=data-engine"
    path = Path(source)
    if (path / "data-engine" / "pyproject.toml").exists():
        path /= "data-engine"
    return f"{path}[bench,mcp]"


def _select_python(candidates, source):
    version_check = "version >= (3, 11)"
    if source is None:
        version_check += " and version <= (3, 13)"
    code = f"import sys; version=sys.version_info[:2]; sys.exit(0 if {version_check} else 1)"
    return next((p for p in candidates if p and
                 subprocess.run([p, "-c", code]).returncode == 0), None)


def setup(args):
    """The Town CLI in its own environment, so the agent's environment is not touched."""
    local = Path(__file__).resolve().parents[3] / "data-engine"
    source = _resolve_engine_source(args.source, local)
    needs_install = not engine_binary().exists() or args.upgrade
    if needs_install:
        managed = sorted((str(p) for p in Path.home().glob(".pyenv/versions/3.1[1-9]*/bin/python")), reverse=True)
        python = _select_python(
            [args.python, sys.executable] + [shutil.which(f"python3.{n}") for n in (13, 12, 11)] + managed,
            source,
        )
        if python is None:
            message = (
                "the PyPI Town CLI needs Python 3.11–3.13; none was found"
                if source is None else "the Town CLI needs Python 3.11 or newer; none was found"
            )
            sys.exit(f"{message}. Give one: town.py setup --python /path/to/python3.11")
        ENGINE.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        subprocess.run([python, "-m", "venv", str(ENGINE)], check=True)
        target = _engine_requirement(source)
        copy = Path(tempfile.mkdtemp(prefix="town-sdk-")) / "sdk"                  # built from a copy: nothing is written into the plugin
        shutil.copytree(SDK, copy, ignore=shutil.ignore_patterns("__pycache__", "build", "*.egg-info"))
        pip = [str(engine_binary().with_name("python")), "-m", "pip", "install", "--quiet", "--upgrade", target, str(copy)]   # the CLI records its own runs with the SDK
        code = subprocess.run(pip).returncode
        if code == 0 and args.upgrade:                                              # pip keeps an installed CLI of the same version
            code = subprocess.run(pip[:5] + ["--force-reinstall", "--no-deps"] + pip[6:]).returncode
        shutil.rmtree(copy.parent, ignore_errors=True)
        if code != 0:
            sys.exit("could not install the Town CLI. Check PyPI/network access, or give a checkout: "
                     "town.py setup --source /path/to/town")
    if subprocess.run([str(engine_binary()), "--help"], stdout=subprocess.DEVNULL).returncode != 0:
        sys.exit(f"the Town CLI in {ENGINE} does not start; run: town.py setup --upgrade")
    print(f"Town CLI ready: {engine_binary()}")
    _run_doctor()


def engine(args):
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not engine_binary().exists():
        sys.exit("the Town CLI is not installed yet; run: town.py setup")
    local = {k: v for k, v in os.environ.items() if k != "TOWN_TRACE_URL" and (k != "TOWN_TRACE_TOKEN" or command[:1] == ["sdk"])}
    # the plugin records locally only: an inherited collector is not passed on to agent runs; `sdk collect` itself keeps its token
    sys.exit(subprocess.run([str(engine_binary())] + command, env=local).returncode)


def doctor(args):
    options = (["--json"] if args.json else []) + (["--offline"] if args.offline else [])
    sys.exit(_run_doctor(options))


def bundle(args):
    root = home()
    files = sorted((root / "traces").glob("*.jsonl"))
    if not files:
        sys.exit("no traces yet; record a run first with: town.py run -- <command>")
    out = root / "town-traces.tar.gz"
    os.close(os.open(out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    with tarfile.open(out, "w:gz") as tar:
        for path in files:
            tar.add(path, arcname=f"sdk-traces/{path.name}")
    print(f"{len(files)} run(s) packed in {out}")


def main():
    parser = argparse.ArgumentParser(prog="town.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="name_", required=True)
    p = commands.add_parser("run")
    p.add_argument("--name", help="a short label for this run, e.g. the task")
    p.add_argument("--no-values", action="store_true", help="record parameter names only, no values")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(handler=run)
    p = commands.add_parser("summary")
    p.add_argument("--json", action="store_true")
    p.set_defaults(handler=summary)
    p = commands.add_parser("install")
    p.add_argument("--python", required=True)
    p.set_defaults(handler=install)
    p = commands.add_parser("setup")
    p.add_argument("--source", help="a checkout of the Town repository, or a git+https URL; default: the PyPI wheel")
    p.add_argument("--python", help="a Python 3.11+ interpreter to build the CLI's environment with")
    p.add_argument("--upgrade", action="store_true", help="install again over an existing one")
    p.set_defaults(handler=setup)
    p = commands.add_parser("engine")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p.set_defaults(handler=engine)
    p = commands.add_parser("doctor")
    p.add_argument("--json", action="store_true")
    p.add_argument("--offline", action="store_true")
    p.set_defaults(handler=doctor)
    p = commands.add_parser("bundle")
    p.set_defaults(handler=bundle)
    args = parser.parse_args()
    args.handler(args)


if __name__ == "__main__":
    main()
