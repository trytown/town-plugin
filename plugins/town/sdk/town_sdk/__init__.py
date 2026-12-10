"""Town SDK: record what an agent does to AWS, from inside the agent's own process.

Two ways to switch it on, neither changes the agent's logic:

    import town_sdk; town_sdk.install()          # one line in the agent's entry point
    town-run python agent.py                     # no code change; child Python processes are recorded too

Every boto3/botocore call (the AWS CLI included) becomes one event: service, operation, parameters, outcome, duration.
Events go to TOWN_TRACE_URL (a Town collector) and/or are appended to TOWN_TRACE_FILE. Recording never raises into the
agent and never blocks it for more than two seconds per event.

Parameter values are recorded because scenario data is derived from them. Values under names that look like secrets
are replaced, long values are cut, and TOWN_TRACE_VALUES=0 records parameter names only.

Responses are not recorded unless asked for: TOWN_TRACE_RESPONSES=1 records what the service answered (same removal of
secrets), TOWN_TRACE_RESPONSES=shape records only its structure. Town uses them to check that a simulated environment
answers the way the real one did. A response over 48 KB is dropped and the event says so.
"""
import ipaddress
import hashlib
import json
import io
import os
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
import uuid

__version__ = "0.1.0"
SECRET = re.compile(r"secret|password|token|credential|private|userdata|authorization", re.I)
MODEL_HOSTS = frozenset({
    "api.openai.com", "api.anthropic.com", "generativelanguage.googleapis.com", "api.mistral.ai",
    "api.groq.com", "api.cohere.com", "openrouter.ai",
})
MODEL_BODY_LIMIT = 8 * 1024 * 1024     # a model request is read only to fingerprint it, then dropped
_MODEL_PARAMS = ("temperature", "top_p", "top_k", "max_tokens", "max_completion_tokens", "max_output_tokens",
                 "reasoning", "reasoning_effort", "thinking", "tool_choice", "response_format", "seed", "stop",
                 "parallel_tool_calls", "generationConfig", "inferenceConfig")


def is_model_host(host):
    """A host that serves model inference: the known providers, Azure OpenAI and Bedrock, and any host listed in
    TOWN_TRACE_MODEL_HOSTS (a gateway or proxy in front of a model)."""
    host = str(host or "").split(":")[0].casefold()
    extra = {item.strip().casefold() for item in os.environ.get("TOWN_TRACE_MODEL_HOSTS", "").split(",") if item.strip()}
    return (host in MODEL_HOSTS or host in extra or host.endswith(".openai.azure.com")
            or host.startswith("bedrock-runtime.") and host.endswith(".amazonaws.com"))


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def model_fingerprint(target, body):
    """What a model request asked for, as fingerprints only: the model, a SHA-256 of the rendered prompt (system and
    messages as sent), of the tool definitions the model could see, and of the inference parameters, plus the tool
    names. No prompt text and no tool description is kept. None when the body is not a JSON object."""
    raw = _body_bytes(body)
    if raw is None or len(raw) > MODEL_BODY_LIMIT:
        return None
    try:
        request = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(request, dict):
        return None
    model = request.get("model") or request.get("modelId")
    if not model:      # Gemini and Bedrock name the model in the path: /v1beta/models/<model>:generateContent
        found = re.search(r"/models?/([^/:?]+)", str(target))
        model = urllib.parse.unquote(found.group(1)) if found else None
    prompt = {key: request[key] for key in ("system", "messages", "input", "instructions", "contents",
                                            "systemInstruction", "prompt") if key in request}
    tools = request.get("tools") or request.get("functions") or []
    names = []
    for tool in tools if isinstance(tools, list) else []:
        if isinstance(tool, dict):
            name = tool.get("name") or (tool.get("function") or {}).get("name") or \
                ((tool.get("functionDeclarations") or [{}])[0] or {}).get("name")
            if name:
                names.append(str(name)[:120])
    # The system prompt alone is stable across runs of one agent version; the whole prompt also holds the
    # conversation (tool results), which differs from run to run.
    messages = request.get("messages") if isinstance(request.get("messages"), list) else []
    system = {key: request[key] for key in ("system", "instructions", "systemInstruction") if key in request}
    system["messages"] = [message for message in messages
                          if isinstance(message, dict) and message.get("role") in ("system", "developer")]
    return {"model": str(model)[:200] if model else None, "prompt_sha256": _digest(prompt),
            "system_sha256": _digest(system),
            "tools_sha256": _digest(tools), "tool_names": sorted(names)[:200],
            "params_sha256": _digest({key: request[key] for key in _MODEL_PARAMS if key in request})}


_state = {"installed": False, "seq": 0}
_quiet = threading.local()          # set while a call already recorded another way (an AWS call, our own delivery) is on the wire
_statement_local = threading.local()
_statement_pid = os.getpid()
_statement_prefix = uuid.uuid4().hex[:8]
_statement_counter = 0
_statement_lock = threading.Lock()


def _reset_statement_ids():
    global _statement_pid, _statement_prefix, _statement_counter, _statement_lock, _statement_local
    _statement_pid = os.getpid()
    _statement_prefix = uuid.uuid4().hex[:8]
    _statement_counter = 0
    _statement_lock = threading.Lock()
    _statement_local = threading.local()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_statement_ids)


def _new_statement_id():
    global _statement_pid, _statement_prefix, _statement_counter
    with _statement_lock:
        if _statement_pid != os.getpid():
            _statement_pid = os.getpid()
            _statement_prefix = uuid.uuid4().hex[:8]
            _statement_counter = 0
        _statement_counter += 1
        return f"{_statement_prefix}-{_statement_counter}"


def _statement_ids_enabled():
    return os.environ.get("TOWN_WORLD_STATEMENTS") == "1"


def session():
    """One id per agent run, shared with child processes through the environment."""
    return os.environ.setdefault("TOWN_TRACE_SESSION", "s-" + uuid.uuid4().hex[:16])


def clean(value, name="", depth=0, deep=5, limit=40, string_limit=300, truncated=None):
    if SECRET.search(name):
        return "[removed]"
    if isinstance(value, dict):
        if depth >= deep:
            if truncated is not None:
                truncated[0] = True
            return "[nested]"
        # a tag or filter is {"Key"/"Name": ..., "Value"/"Values": ...}: the name that says "secret" is itself a value
        label = next((str(value[k]) for k in ("Key", "Name") if isinstance(value.get(k), str)), "")
        items = list(value.items())
        if limit is not None and len(items) > limit:
            if truncated is not None:
                truncated[0] = True
            items = items[:limit]
        return {str(k): clean(v, label if str(k) in ("Value", "Values") and SECRET.search(label) else str(k),
                              depth + 1, deep, limit, string_limit, truncated) for k, v in items}
    if isinstance(value, (list, tuple)):
        if depth >= deep:
            if truncated is not None:
                truncated[0] = True
            return "[nested]"
        items = list(value)
        if limit is not None and len(items) > limit:
            if truncated is not None:
                truncated[0] = True
            items = items[:limit]
        return [clean(v, name, depth + 1, deep, limit, string_limit, truncated) for v in items]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, bytes):
        return f"[{len(value)} bytes]"
    value = str(value)
    if string_limit is not None and len(value) > string_limit:
        if truncated is not None:
            truncated[0] = True
        value = value[:string_limit]
    return value


def shape(value):
    """The structure of a cleaned value with every leaf replaced by its type."""
    if isinstance(value, dict):
        return {k: shape(v) for k, v in value.items()}
    if isinstance(value, list):
        return [shape(v) for v in value]
    return "[removed]" if value == "[removed]" else f"<{type(value).__name__}>"


ANSWER_SECRET = re.compile(r"plaintext|keymaterial|passworddata", re.I)


def sealed(value):
    """Answers carry secrets under names requests never use: a decrypted parameter, a decrypted blob, a new private key."""
    if isinstance(value, dict):
        hidden = value.get("Type") == "SecureString"
        return {k: "[removed]" if ANSWER_SECRET.search(str(k)) or (hidden and k == "Value") else sealed(v) for k, v in value.items()}
    return [sealed(v) for v in value] if isinstance(value, (list, tuple)) else value


def answer(response):
    """What to keep of a service's answer, by TOWN_TRACE_RESPONSES: nothing (default), its structure, or its values."""
    mode = os.environ.get("TOWN_TRACE_RESPONSES", "")
    if mode not in ("1", "shape"):
        return {}
    marked = {"response_values": mode == "1"}        # on every call, so a reader knows how the whole run was recorded
    if not isinstance(response, dict):
        return marked
    kept = clean(sealed({k: v for k, v in response.items() if k != "ResponseMetadata"}), deep=12)
    kept = shape(kept) if mode == "shape" else kept
    if len(json.dumps(kept, default=str)) > 48 * 1024:
        return {"response_dropped": "over 48 KB", **marked}
    return {"response": kept, **marked}


HTTP_BODY_LIMIT = 48 * 1024
HTTP_EVENT_LIMIT = 60000


def _response_mode():
    mode = os.environ.get("TOWN_TRACE_RESPONSES")
    if mode not in ("1", "shape"):
        return None
    return "shape" if os.environ.get("TOWN_TRACE_VALUES") == "0" else mode


def _is_json(content_type):
    media_type = str(content_type or "").split(";", 1)[0].strip().casefold()
    return media_type == "application/json" or media_type.endswith("+json")


def _header(headers, name):
    if headers is None:
        return None
    getter = getattr(headers, "getheader", None)
    if getter:
        return getter(name)
    try:
        return headers.get(name)
    except Exception:
        return None


def _normalize_response_headers(response, length):
    seen = set()
    for name in ("msg", "headers"):
        headers = getattr(response, name, None)
        if headers is None or id(headers) in seen:
            continue
        seen.add(id(headers))
        try:
            del headers["Transfer-Encoding"]
        except KeyError:
            pass
        if hasattr(headers, "replace_header") and "Content-Length" in headers:
            headers.replace_header("Content-Length", str(length))
        else:
            headers["Content-Length"] = str(length)


def _body_bytes(value):
    if isinstance(value, str):
        return value.encode("utf-8")
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    return None


class _ResponseReadTee:
    def __init__(self, stream, limit=None):
        self.stream = stream
        self.limit = limit
        self.data = bytearray()

    def _capture(self, value):
        if not value:
            return
        if self.limit is None:
            self.data.extend(value)
        else:
            remaining = max(0, self.limit - len(self.data))
            self.data.extend(value[:remaining])

    def read(self, amount=-1):
        try:
            value = self.stream.read(amount)
        except Exception as exc:
            self._capture(getattr(exc, "partial", b"") or b"")
            raise
        self._capture(value)
        return value

    def close(self):
        return self.stream.close()

    def __getattr__(self, name):
        return getattr(self.stream, name)


class _ResponseReadReplay:
    def __init__(self, data, error):
        self.data = bytearray(data)
        self.error = error
        self.error_raised = False

    def read(self, amount=-1):
        if self.data:
            if amount is None or amount < 0:
                amount = len(self.data)
            value = bytes(self.data[:amount])
            del self.data[:amount]
            return value
        if not self.error_raised:
            self.error_raised = True
            raise self.error
        return b""

    def close(self):
        self.data.clear()


class _ResponsePrefixReplay:
    def __init__(self, data, stream):
        self.data = bytearray(data)
        self.stream = stream

    def read(self, amt=None):
        if not self.data:
            return self.stream.read() if amt is None else self.stream.read(amt)
        if amt is None or amt < 0:
            value = bytes(self.data)
            self.data.clear()
            return value + self.stream.read()
        value = bytes(self.data[:amt])
        del self.data[:len(value)]
        if len(value) < amt:
            value += self.stream.read(amt - len(value))
        return value

    def read1(self, n=-1):
        if self.data:
            if n is None or n < 0:
                n = len(self.data)
            value = bytes(self.data[:n])
            del self.data[:len(value)]
            return value
        read1 = getattr(self.stream, "read1", None)
        return read1(n) if read1 else self.stream.read(n)

    def readinto(self, b):
        view = memoryview(b).cast("B")
        size = min(len(self.data), view.nbytes)
        if size:
            view[:size] = self.data[:size]
            del self.data[:size]
        if size == view.nbytes:
            return size
        readinto = getattr(self.stream, "readinto", None)
        if readinto:
            return size + readinto(view[size:])
        value = self.stream.read(view.nbytes - size)
        view[size:size + len(value)] = value
        return size + len(value)

    def readline(self, limit=-1):
        if limit == 0:
            return b""
        line = bytearray()
        while True:
            newline = self.data.find(b"\n")
            size = newline + 1 if newline >= 0 else len(self.data)
            if limit >= 0:
                size = min(size, limit - len(line))
            if size:
                line.extend(self.data[:size])
                del self.data[:size]
                if line.endswith(b"\n") or limit >= 0 and len(line) >= limit:
                    return bytes(line)
            if self.data:
                continue
            read = self.stream.readline
            rest = read(-1 if limit < 0 else limit - len(line))
            return bytes(line) + rest

    def close(self):
        return self.stream.close()

    def __getattr__(self, name):
        return getattr(self.stream, name)


class _ResponseBodyReplay:
    def __init__(self, read, read1, readinto):
        self.buffer = bytearray()
        self.original_read = read
        self.original_read1 = read1
        self.original_readinto = readinto

    def read(self, amt=None):
        if amt is None or amt < 0:
            value = bytes(self.buffer)
            self.buffer.clear()
            return value + self.original_read()
        if amt == 0:
            return b""
        value = bytes(self.buffer[:amt])
        del self.buffer[:len(value)]
        if len(value) < amt:
            value += self.original_read(amt - len(value))
        return value

    def read1(self, n=-1):
        if self.buffer:
            if n is None or n < 0:
                n = len(self.buffer)
            value = bytes(self.buffer[:n])
            del self.buffer[:len(value)]
            return value
        if self.original_read1 is not None:
            return self.original_read1(n)
        return self.original_read(n)

    def readinto(self, b):
        view = memoryview(b).cast("B")
        size = min(len(self.buffer), view.nbytes)
        if size:
            view[:size] = self.buffer[:size]
            del self.buffer[:size]
        if size == view.nbytes:
            return size
        if self.original_readinto is not None:
            return size + self.original_readinto(view[size:])
        value = self.original_read(view.nbytes - size)
        view[size:size + len(value)] = value
        return size + len(value)

    def readline(self, limit=-1):
        if limit == 0:
            return b""
        line = bytearray()
        while True:
            newline = self.buffer.find(b"\n")
            size = newline + 1 if newline >= 0 else len(self.buffer)
            if limit >= 0:
                size = min(size, limit - len(line))
            if size:
                line.extend(self.buffer[:size])
                del self.buffer[:size]
                if line.endswith(b"\n") or limit >= 0 and len(line) >= limit:
                    return bytes(line)
            amount = 8192 if limit < 0 else min(8192, limit - len(line))
            if amount <= 0:
                return bytes(line)
            reader = self.original_read1 or self.original_read
            chunk = reader(amount)
            if not chunk:
                return bytes(line)
            self.buffer.extend(chunk)


def _httpx_target(url):
    raw = getattr(url, "raw_path", None)
    if isinstance(raw, bytes):
        return raw.decode("ascii", "replace")
    if isinstance(raw, str):
        return raw
    path = str(getattr(url, "path", "/"))
    query = getattr(url, "query", "")
    if isinstance(query, bytes):
        query = query.decode("ascii", "replace")
    return path + (f"?{query}" if query else "")


def _trace_value(value, mode, truncated=None):
    was_truncated = [False]
    kept = clean(sealed(value), deep=12, limit=None, string_limit=None, truncated=was_truncated)
    if truncated is not None and was_truncated[0]:
        truncated[0] = True
    return shape(kept) if mode == "shape" else kept


def http_trace_data(target, request_headers=None, request_body=None, response_headers=None,
                    response_body=None, response_dropped=None):
    mode = _response_mode()
    if not mode:
        return {}
    try:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(str(target)).query, keep_blank_values=True)
    except ValueError:
        query = {}
    truncated = [False]
    request = {"path": route(target), "query": _trace_value(query, mode, truncated)}
    raw_request = _body_bytes(request_body)
    if (_is_json(_header(request_headers, "content-type"))
            and "chunked" not in str(_header(request_headers, "transfer-encoding") or "").casefold()
            and raw_request is not None and len(raw_request) <= HTTP_BODY_LIMIT):
        try:
            request["body"] = _trace_value(json.loads(raw_request), mode, truncated)
        except (ValueError, UnicodeDecodeError):
            pass
    kept_headers = {name: str(value)[:300] for name in ("content-type", "retry-after")
                    if (value := _header(response_headers, name)) is not None}
    event = {"request": request, "response_headers": kept_headers, "response_values": mode == "1"}
    if response_dropped:
        event["response_dropped"] = response_dropped
    elif not _is_json(_header(response_headers, "content-type")):
        event["response_dropped"] = "not json"
    elif response_body is None:
        event["response_dropped"] = "streaming"
    elif len(response_body) > HTTP_BODY_LIMIT:
        event["response_dropped"] = "over 48 KB"
    else:
        try:
            event["response"] = _trace_value(json.loads(response_body), mode, truncated)
        except (ValueError, UnicodeDecodeError):
            event["response_dropped"] = "not json"
    if truncated[0]:
        event["response_truncated"] = True
    return event


def emit(event):
    if _state.get("ran") and event.get("type") != "ran":
        _state["ran"]()                                  # what ran up to here goes first, so a run that is stopped later still shows it
    _state["seq"] += 1
    event = {"sdk": __version__, "session": session(), "pid": os.getpid(), "seq": _state["seq"], "time": round(time.time(), 3), **event}
    if event.get("type") == "http_call":
        line = json.dumps(event, default=str)
        if len(line.encode("utf-8")) > HTTP_EVENT_LIMIT:
            event.pop("response", None)
            line = json.dumps(event, default=str)
            if len(line.encode("utf-8")) > HTTP_EVENT_LIMIT:
                event.pop("request", None)
            event["response_dropped"] = "event over collector limit"
    line = json.dumps(event, default=str)
    try:
        if os.environ.get("TOWN_TRACE_FILE"):
            with open(os.environ["TOWN_TRACE_FILE"], "a") as out:
                out.write(line + "\n")
    except Exception:
        pass                                             # an unwritable file must not stop delivery to the collector
    try:
        if os.environ.get("TOWN_TRACE_URL"):
            request = urllib.request.Request(os.environ["TOWN_TRACE_URL"], line.encode(), headers={
                "content-type": "application/json", "authorization": "Bearer " + os.environ.get("TOWN_TRACE_TOKEN", "")})
            _quiet.depth = getattr(_quiet, "depth", 0) + 1      # the trace's own delivery is not a call of the agent
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2).close()
            finally:
                _quiet.depth -= 1
    except Exception:
        pass                                             # the agent's work matters more than its trace


def system(service, endpoint, client, api_version=None, server=None, server_version=None):
    """Once per system and endpoint: which client library made the calls and what the far side said it is. The version of
    the library, the version of the API it speaks and what the server reports are three things, kept apart; one that is
    not known is left empty, never guessed from another."""
    key = (service, endpoint)
    if key in _state.setdefault("systems", set()):
        return
    _state["systems"].add(key)
    emit({"type": "system", "service": service, "endpoint": endpoint, "client": client, "api_version": api_version,
          "server": str(server)[:120] if server else None, "server_version": server_version})


def objective(text):
    """Optional: tell Town what the agent was asked to do in this run."""
    emit({"type": "objective", "text": str(text)[:4000]})


HERE = os.path.dirname(os.path.abspath(__file__))
STATEMENT = re.compile(r"\s*(?:WITH\b.*?\)\s*)?(INSERT\s+(?:OR\s+\w+\s+)?INTO|REPLACE\s+INTO|UPDATE(?:\s+OR\s+\w+)?|DELETE\s+FROM|SELECT|CREATE\s+(?:TEMP\w*\s+)?(?:TABLE|INDEX|VIEW)"
                       r"(?:\s+IF\s+NOT\s+EXISTS)?|DROP\s+(?:TABLE|INDEX|VIEW)(?:\s+IF\s+EXISTS)?|ALTER\s+TABLE|PRAGMA|BEGIN|COMMIT|ROLLBACK)\b", re.I | re.S)
NAME = r'["`\[]?([A-Za-z_][\w.]*)["`\]]?'


def own(path, root):
    """The path inside the agent's source folder, or None for an installed package, the SDK itself, or anything outside."""
    if path.startswith("<"):                             # <frozen importlib._bootstrap>, <string>: not a file
        return None
    path = os.path.realpath(path)
    if path.startswith(root) and not path.startswith(HERE) and "site-packages" not in path and os.sep + ".venv" + os.sep not in path:
        return path[len(root):].replace(os.sep, "/")


def caller():
    """The agent's own code that made the call: the nearest frame under the working directory that is not an installed
    package. Town uses it to tell which recorded behaviour a source change can affect."""
    import sys
    root, frame, found = os.path.realpath(os.environ.get("TOWN_SOURCE_ROOT") or os.getcwd()) + os.sep, sys._getframe(2), None
    while frame:
        file = own(frame.f_code.co_filename, root)
        if file:
            found = found or {"file": file, "function": frame.f_code.co_name, "files": [], "functions": []}
            if file not in found["files"]:
                found["files"].append(file)                       # every file and function of the agent on the way to this call
            name = f"{file}:{frame.f_code.co_name}"
            if name not in found["functions"] and not frame.f_code.co_name.startswith("<"):
                found["functions"].append(name)
        frame = frame.f_back
    return found


def install_ran():
    """With TOWN_TRACE_RAN=1 (Town sets it when it runs a scenario, never in production): note every file and function of
    the agent whose code runs, also code that returns before any recorded call. Names only, sent as `ran` events before each
    recorded call and at exit. `whole` is false when something could have run unseen: threads that were already running,
    agent modules already loaded before this hook started, or a profiler of the agent's that took this one's place. `reads`
    lists the other files of the agent it opened (a prompt, a config file) and the folders it listed; `reads_whole` is false
    once it started another program, which could read unseen."""
    if os.environ.get("TOWN_TRACE_RAN") != "1" or _state.get("ran"):
        return
    import atexit
    import sys
    import threading
    root = os.path.realpath(os.environ.get("TOWN_SOURCE_ROOT") or os.getcwd()) + os.sep
    seen, files, new = {}, set(), {"files": [], "functions": [], "reads": []}
    lock = [threading.Lock()]
    whole = [threading.active_count() == 1 and sys.getprofile() is None]
    for mod in list(sys.modules.values()):
        mod_file = getattr(mod, "__file__", None)
        if isinstance(mod_file, str):
            file = own(mod_file, root)
            if file:
                whole[0] = False
                if file not in files:
                    files.add(file)
                    new["files"].append(file)
    import importlib.metadata
    import platform
    reads, alone, looking = set(), [True], os.path.dirname(importlib.metadata.__file__)

    def opened(event, args):
        if event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn"):
            frame, depth = sys._getframe(1), 0
            while frame and depth < 8 and frame.f_code.co_filename != platform.__file__:
                frame, depth = frame.f_back, depth + 1
            if not frame or depth == 8:                      # Python asking `uname` for the processor name reads nothing of the agent's
                alone[0] = False
        if event not in ("open", "sqlite3.connect", "os.listdir", "os.scandir"):
            return
        path = args[0] if args and args[0] is not None else "."      # listing with no argument lists the working folder
        if isinstance(path, int):                            # a file descriptor: it was opened earlier, by name
            return
        try:
            by = sys._getframe(1).f_code.co_filename
            # Python looking for a module or an installed package, or this SDK writing the trace: not the agent's doing.
            # A database the agent connects to comes through this SDK's wrapper and is the agent's doing.
            if by.startswith(("<frozen importlib", looking)) or event == "open" and by.startswith(HERE):
                return
            path = os.fsdecode(path)
            if event in ("open", "sqlite3.connect"):
                file = own(path, root)
            else:                                            # a folder is noted with a closing slash, the source folder itself as ""
                inside = own(os.path.join(path, "x"), root)
                file = inside[:-1] if inside else None
        except Exception:
            return
        if file is not None and not file.endswith((".py", ".pyc")):
            with lock[0]:
                if file not in reads:
                    reads.add(file)
                    new["reads"].append(file)

    def note(frame, event, arg):
        code = frame.f_code
        if event != "call" or id(code) in seen:              # by identity: the same function text in two files compares equal
            return
        file = own(code.co_filename, root)
        with lock[0]:
            if id(code) in seen:
                return
            seen[id(code)] = code                            # kept, so the id is not given to another code object
            if file:
                if file not in files:
                    files.add(file)
                    new["files"].append(file)
                if not code.co_name.startswith("<"):
                    new["functions"].append(f"{file}:{code.co_name}")

    def flush(end=False):
        if sys.getprofile() is not note:
            whole[0] = False
        with lock[0]:
            if not end and not any(new.values()):
                return
            sent = dict(new)
            for kind in new:
                new[kind] = []
        emit({"type": "ran", **sent, "whole": whole[0], "reads_whole": alone[0], "end": end})

    def after_fork():
        lock[0] = threading.Lock()
        emit({"type": "ran", "files": [], "functions": [], "reads": [], "whole": whole[0], "reads_whole": alone[0], "end": False})

    _state["ran"] = flush
    atexit.register(flush, True)
    if hasattr(os, "register_at_fork"):                      # a forked worker leaves through os._exit: its pid is in the trace with a list it never closes
        os.register_at_fork(after_in_child=after_fork)
    sys.addaudithook(opened)
    threading.setprofile(note)
    sys.setprofile(note)


def statement(sql):
    """`UPDATE tickets`, `SELECT flights`: the kind of statement and the first table it names, never its values."""
    found = STATEMENT.match(sql or "")
    if not found:
        return "OTHER", None
    verb = re.sub(r"\s+", " ", found.group(1).upper())
    verb = {"INSERT INTO": "INSERT", "REPLACE INTO": "INSERT", "DELETE FROM": "DELETE", "ALTER TABLE": "ALTER"}.get(verb, verb.split(" IF ")[0])
    verb = "INSERT" if verb.startswith("INSERT") else "UPDATE" if verb.startswith("UPDATE") else verb
    rest = sql[found.end():]
    table = re.search(r"\bFROM\s+" + NAME, rest, re.I) if verb == "SELECT" else re.match(r"\s*" + NAME, rest)
    return verb, (table.group(1) if table else None)


def bare(sql):
    """A statement without the values written into it, for traces that must hold names only."""
    return re.sub(r"\b\d+(\.\d+)?\b", "?", re.sub(r"'(?:[^']|'')*'", "?", re.sub(r"\s+", " ", str(sql)).strip()))[:600]


def install_sqlite():
    """Record every statement the agent runs on a SQLite database: statement kind, table, bound values, rows changed."""
    try:
        import sqlite3
    except Exception:
        return False
    connect = sqlite3.connect

    def with_dml(sql):
        code = str(sql or "").lstrip()
        while code.startswith("--") or code.startswith("/*"):
            if code.startswith("--"):
                code = code.partition("\n")[2].lstrip()
            else:
                code = code.partition("*/")[2].lstrip()
        found = re.match(r"[A-Za-z]+", code)
        if not found or found.group(0).upper() != "WITH":
            return False
        code = re.sub(r"'(?:''|[^'])*'|/\*.*?\*/|--[^\r\n]*", " ", code, flags=re.DOTALL)
        return bool(re.search(r"\)\s*(?:INSERT|UPDATE|DELETE|REPLACE)\b", code, re.IGNORECASE))

    def taggable(sql):
        code = str(sql or "").lstrip()
        while code.startswith("--") or code.startswith("/*"):
            if code.startswith("--"):
                code = code.partition("\n")[2].lstrip()
            else:
                code = code.partition("*/")[2].lstrip()
        found = re.match(r"[A-Za-z]+", code)
        return bool(found and found.group(0).upper() in ("INSERT", "UPDATE", "DELETE", "REPLACE")
                    or with_dml(code))

    def statement_table_available(connection):
        available = getattr(connection, "_town_statement_available", None)
        if available is None:
            probe = None
            try:
                probe = sqlite3.Cursor(connection)
                available = probe.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='town_world_statement'"
                ).fetchone() is not None
            except Exception:
                available = False
            finally:
                if probe:
                    probe.close()
            connection._town_statement_available = available
        return available

    def statement_cursor(connection, statement_id):
        if not statement_table_available(connection):
            return None
        cursor = None
        try:
            cursor = sqlite3.Cursor(connection)
            cursor.execute('UPDATE "town_world_statement" SET id = ?', (statement_id,))
            return cursor
        except Exception:
            if cursor:
                cursor.close()
            return None

    def recording(base):
        class Cursor(base):
            @property
            def rowcount(self):
                rows = getattr(self, "_town_returning_rows", None)
                index = getattr(self, "_town_returning_index", 0)
                if rows is not None and index < len(rows):
                    return self._town_returning_rowcount
                return super().rowcount

            def fetchone(self):
                rows = getattr(self, "_town_returning_rows", None)
                if rows is None:
                    return super().fetchone()
                index = self._town_returning_index
                if index >= len(rows):
                    return None
                self._town_returning_index = index + 1
                return rows[index]

            def fetchmany(self, size=None):
                rows = getattr(self, "_town_returning_rows", None)
                if rows is None:
                    return super().fetchmany() if size is None else super().fetchmany(size)
                if size is None:
                    size = self.arraysize
                start = self._town_returning_index
                end = min(len(rows), start + max(0, size))
                self._town_returning_index = end
                return rows[start:end]

            def fetchall(self):
                rows = getattr(self, "_town_returning_rows", None)
                if rows is None:
                    return super().fetchall()
                start = self._town_returning_index
                self._town_returning_index = len(rows)
                return rows[start:]

            def __iter__(self):
                return self

            def __next__(self):
                rows = getattr(self, "_town_returning_rows", None)
                if rows is None:
                    return super().__next__()
                index = self._town_returning_index
                if index >= len(rows):
                    raise StopIteration
                self._town_returning_index = index + 1
                return rows[index]

            def _run(self, how, sql, *rest):
                started, error = time.time(), None
                statement_id = _new_statement_id() if _statement_ids_enabled() else None
                tag_cursor = None
                wrapped = False
                handled_error_transaction = False
                commit_error = None
                self._town_returning_rows = None
                self._town_returning_index = 0
                self._town_returning_rowcount = None
                try:
                    if statement_id and taggable(sql) and statement_table_available(self.connection):
                        autocommit = getattr(self.connection, "autocommit", None)
                        legacy = autocommit == getattr(sqlite3, "LEGACY_TRANSACTION_CONTROL", None)
                        should_wrap = not self.connection.in_transaction and (
                            self.connection.isolation_level is None or autocommit is True or legacy and with_dml(sql)
                        )
                        if should_wrap:
                            try:
                                tag_cursor = sqlite3.Cursor(self.connection)
                                tag_cursor.execute("BEGIN IMMEDIATE")
                                wrapped = True
                            except Exception:
                                if tag_cursor:
                                    try:
                                        tag_cursor.close()
                                    except Exception:
                                        pass
                                tag_cursor = None
                            if wrapped:
                                try:
                                    tag_cursor.execute('UPDATE "town_world_statement" SET id = ?', (statement_id,))
                                except Exception:
                                    pass
                        else:
                            tag_cursor = statement_cursor(self.connection, statement_id)
                    result = how(sql, *rest)
                    if wrapped and self.description is not None:
                        self._town_returning_rowcount = self.rowcount
                        self._town_returning_rows = super().fetchall()
                except Exception as exc:
                    error = type(exc).__name__
                    if wrapped:
                        if self.connection.in_transaction:
                            try:
                                tag_cursor.execute('UPDATE "town_world_statement" SET id = NULL')
                            except Exception:
                                pass
                            if self.connection.in_transaction:
                                try:
                                    tag_cursor.execute("COMMIT")
                                except Exception:
                                    try:
                                        tag_cursor.execute("ROLLBACK")
                                    except Exception:
                                        pass
                        wrapped = False
                        handled_error_transaction = True
                    raise
                finally:
                    if tag_cursor:
                        if not handled_error_transaction:
                            try:
                                tag_cursor.execute('UPDATE "town_world_statement" SET id = NULL')
                            except Exception:
                                pass
                        if wrapped:
                            try:
                                tag_cursor.execute("COMMIT")
                            except Exception as exc:
                                error = type(exc).__name__
                                commit_error = exc
                                try:
                                    tag_cursor.execute("ROLLBACK")
                                except Exception:
                                    pass
                            wrapped = False
                        try:
                            tag_cursor.close()
                        except Exception:
                            pass
                    try:
                        verb, table = statement(sql if isinstance(sql, str) else "")
                        if verb not in ("PRAGMA", "BEGIN", "COMMIT", "ROLLBACK"):
                            names = os.environ.get("TOWN_TRACE_VALUES") == "0"
                            bound = rest[0] if rest else ()
                            event = {"type": "db_call", "service": "sqlite", "operation": f"{verb} {table}" if table else verb,
                                     "statement": bare(sql) if names else re.sub(r"\s+", " ", str(sql)).strip()[:600], "table": table,
                                     "parameters": len(bound) if names else list(clean(bound).values()) if isinstance(bound, dict) else clean(list(bound)),
                                     "rows_changed": self.rowcount if verb in ("INSERT", "UPDATE", "DELETE") and not error else None,
                                     "columns": [bare(d[0]) if names else str(d[0])[:200] for d in self.description][:80] if self.description and not error else None,   # names only, never a row
                                     "outcome": "error" if error else "ok", "error": error, "ms": int((time.time() - started) * 1000),
                                     "endpoint": "sqlite:" + os.path.basename(str(getattr(self.connection, "_town_name", "")))[:80], "caller": caller()}
                            if statement_id:
                                event["statement_id"] = statement_id
                            emit(event)
                            system("sqlite", "sqlite:" + os.path.basename(str(getattr(self.connection, "_town_name", "")))[:80], {"library": "sqlite3", "version": __import__("platform").python_version()}, server="SQLite", server_version=sqlite3.sqlite_version)
                    except Exception:
                        pass
                    if commit_error:
                        raise commit_error
                return result

            def execute(self, sql, *rest):
                return self._run(super().execute, sql, *rest)

            def executemany(self, sql, *rest):
                return self._run(super().executemany, sql, *rest)
        return Cursor

    def recorded_connect(database, *args, **kwargs):
        base = kwargs.pop("factory", sqlite3.Connection)

        class Connection(base):
            def cursor(self, factory=sqlite3.Cursor):
                return super().cursor(recording(factory))

            # the shortcuts make their cursor in C on some Python versions and through cursor() on others: go through ours on all
            def execute(self, sql, *rest):
                return self.cursor().execute(sql, *rest)

            def executemany(self, sql, *rest):
                return self.cursor().executemany(sql, *rest)
        connection = connect(database, *args, factory=Connection, **kwargs)
        connection._town_name = database
        return connection

    sqlite3.connect = recorded_connect
    return True


def route(target):
    """The path of a request as it is recorded: no query string (it may carry a key), and a segment that is long enough
    to be a key or an opaque id replaced. With TOWN_TRACE_VALUES=0 every segment holding a digit is replaced too."""
    names = os.environ.get("TOWN_TRACE_VALUES") == "0"
    path = re.sub(r"^[a-z][a-z0-9+.-]*://[^/]*", "", str(target).split("?")[0].split("#")[0], flags=re.I)
    parts = ["[removed]" if len(part) > 32 or SECRET.search(part) and len(part) > 16 else "?" if names and re.search(r"\d", part) else part for part in path.split("/")[:24]]
    return "/".join(parts)[:300] or "/"


def http_event(method, host, port, secure, target, started, status=None, error=None, server=None, library="http.client", replica=False,
               trace_data=None):
    """One HTTP request the agent's process made: where to, which method and path, and how it ended. No header and no
    body is read, so no key and no content is recorded."""
    if getattr(_quiet, "depth", 0) or os.environ.get("TOWN_TRACE_HTTP") == "0":
        return
    default = 443 if secure else 80
    endpoint = f"{'https' if secure else 'http'}://{host}" + (f":{port}" if port and int(port) != default else "")
    event = {"type": "http_call", "service": str(host)[:200], "operation": f"{str(method).upper()[:12]} {route(target)}", "status": status,
             "outcome": "error" if error or (status or 0) >= 400 else "ok", "error": error or (f"HTTP {status}" if (status or 0) >= 400 else None),
             "ms": int((time.time() - started) * 1000), "endpoint": endpoint, "caller": caller()}
    if replica:
        event["replica"] = True
    event.update(trace_data or {})
    emit(event)
    if status:      # something answered
        system(str(host)[:200], endpoint, {"library": library, "version": __import__("platform").python_version() if library == "http.client" else None}, server=server)


def install_http():
    """Record and optionally redirect HTTP requests made through supported clients."""
    import http.client

    try:
        configured = json.loads(os.environ.get("TOWN_HTTP_REPLICA", "{}"))
    except (TypeError, ValueError):
        configured = {}
    replicas = {}
    default_replica = None
    if isinstance(configured, dict):
        for host, base_url in configured.items():
            if not isinstance(host, str) or not isinstance(base_url, str) or ("*" in host and host != "*"):
                continue
            try:
                target = urllib.parse.urlsplit(base_url)
            except ValueError:
                continue
            if target.scheme not in ("http", "https") or not target.hostname or target.username or target.password or target.query or target.fragment:
                continue
            if host == "*":
                default_replica = target
            else:
                replicas[host.casefold().rstrip(".")] = target
    try:
        allowed = json.loads(os.environ.get("TOWN_HTTP_ALLOW", "[]"))
    except (TypeError, ValueError):
        allowed = []
    if not isinstance(allowed, list):
        allowed = []
    allowed_hosts = {
        host.casefold().rstrip(".")
        for host in allowed if isinstance(host, str)
    }
    configured_proxy_hosts = set()
    for variable in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        value = os.environ.get(variable)
        if value:
            try:
                proxy_host = urllib.parse.urlsplit(value).hostname
            except ValueError:
                proxy_host = None
            if proxy_host:
                configured_proxy_hosts.add(proxy_host.casefold().rstrip("."))
    trace_host = None
    if os.environ.get("TOWN_TRACE_URL"):
        try:
            trace_host = urllib.parse.urlsplit(os.environ["TOWN_TRACE_URL"]).hostname
        except ValueError:
            pass
        if trace_host:
            trace_host = trace_host.casefold().rstrip(".")
    replica_targets = list(replicas.values()) + ([default_replica] if default_replica else [])
    replica_target_hosts = {
        target.hostname.casefold().rstrip(".") for target in replica_targets if target.hostname
    }
    if replicas or default_replica:
        bypass_hosts = [
            value
            for host, target in replicas.items()
            for value in (host, target.hostname.casefold().rstrip("."))
            if value
        ]
        bypass_hosts.extend(target.hostname.casefold().rstrip(".") for target in replica_targets if target.hostname)
        bypass_hosts = list(dict.fromkeys(bypass_hosts))
        no_proxy_hosts, seen = [], set()
        for variable in ("NO_PROXY", "no_proxy"):
            for host in os.environ.get(variable, "").split(","):
                host = host.strip()
                if host and host.casefold() not in seen:
                    seen.add(host.casefold())
                    no_proxy_hosts.append(host)
        for host in bypass_hosts:
            if host.casefold() not in seen:
                seen.add(host.casefold())
                no_proxy_hosts.append(host)
        exclusions = ",".join(no_proxy_hosts)
        os.environ["NO_PROXY"] = exclusions
        os.environ["no_proxy"] = exclusions

    def host_header(host, port, secure):
        default = 443 if secure else 80
        return str(host) + (f":{port}" if port and int(port) != default else "")

    def normalized_host(host):
        return str(host).strip("[]").casefold().rstrip(".")

    def loopback(host):
        if host == "localhost" or host.endswith(".localhost"):
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False

    def model_host(host):
        return is_model_host(host)

    def replica_for(host):
        host = normalized_host(host)
        explicit = replicas.get(host)
        if explicit is not None:
            return explicit
        if default_replica is None:
            return None
        if (loopback(host) or host in replica_target_hosts or host in allowed_hosts or host in configured_proxy_hosts
                or host == trace_host
                or model_host(host)):
            return None
        return default_replica

    def mapped_path(target, base_path):
        if not base_path:
            return target
        try:
            parsed = urllib.parse.urlsplit(str(target))
            if parsed.scheme or parsed.netloc:
                return target
            path = base_path.rstrip("/") + (parsed.path if parsed.path.startswith("/") else "/" + parsed.path)
            return urllib.parse.urlunsplit(("", "", path or "/", parsed.query, parsed.fragment))
        except ValueError:
            return target

    base = http.client.HTTPConnection
    http_init, putrequest, putheader, endheaders, getresponse, http_connect, http_send = (
        base.__init__, base.putrequest, base.putheader, base.endheaders, base.getresponse, base.connect, base.send
    )
    http_set_tunnel = base.set_tunnel
    https_connect = http.client.HTTPSConnection.connect

    def set_replica_info(self, original_host, original_port, original_secure, target):
        self._town_replica_info = {
            "original_host": original_host,
            "original_port": original_port,
            "original_secure": original_secure,
            "host_header": host_header(original_host, original_port, original_secure),
            "target_scheme": target.scheme,
            "target_host": target.hostname,
            "target_port": target.port or (443 if target.scheme == "https" else 80),
            "base_path": target.path,
        }
        self.host, self.port = self._town_replica_info["target_host"], self._town_replica_info["target_port"]
        return self._town_replica_info

    def recorded_set_tunnel(self, host, port=None, headers=None):
        if self.sock is not None:
            return http_set_tunnel(self, host, port, headers)
        original_host, original_port = self._get_hostport(host, port)
        target = replica_for(original_host)
        if not target:
            return http_set_tunnel(self, host, port, headers)
        original_secure = (isinstance(self, http.client.HTTPSConnection)
                           or original_port == 443)
        set_replica_info(self, original_host, original_port, original_secure, target)
        self._tunnel_host = None
        self._tunnel_port = None
        self._tunnel_headers.clear()

    def note(self, error=None, response=None):
        try:
            asked = self.__dict__.pop("_town_asked", None)
            if asked:
                replica = self.__dict__.get("_town_replica_info")
                if replica:
                    host, port, secure = replica["original_host"], replica["original_port"], replica["original_secure"]
                else:
                    secure = isinstance(self, http.client.HTTPSConnection)
                    host, port = (self._tunnel_host, self._tunnel_port) if getattr(self, "_tunnel_host", None) else (self.host, self.port)
                    if re.match(r"[a-z][a-z0-9+.-]*://", str(asked[1]), re.I):      # asked of a proxy by full address: the address names the destination
                        there = urllib.parse.urlsplit(str(asked[1]).split("?")[0])
                        host, port, secure = there.hostname or host, there.port, there.scheme.lower() == "https"
                trace_data = {}
                if _response_mode():
                    dropped, body = None, None
                    try:
                        status = int(getattr(response, "status", 0) or 0)
                    except (TypeError, ValueError):
                        status = 0
                    if response is None:
                        dropped = "no response"
                    elif (str(asked[0]).upper() == "HEAD" or status in (204, 304)
                          or 100 <= status < 200):
                        dropped = "no body"
                    elif not _is_json(response.getheader("content-type")):
                        dropped = "not json"
                    else:
                        chunked = "chunked" in str(response.getheader("transfer-encoding", "")).casefold()
                        try:
                            content_length = response.getheader("content-length")
                            length = int(content_length) if content_length is not None else None
                        except (TypeError, ValueError):
                            length = None
                        if length is not None and length > HTTP_BODY_LIMIT:
                            dropped = "over 48 KB"
                        elif length is not None and length < 0:
                            dropped = "streaming"
                        else:
                            unknown_length = chunked or length is None
                            reader = _ResponseReadTee(
                                response.fp, HTTP_BODY_LIMIT + 1 if unknown_length else None
                            )
                            response.fp = reader
                            try:
                                if unknown_length:
                                    initial = response.read(HTTP_BODY_LIMIT + 1)
                                    body = initial
                                    if len(body) > HTTP_BODY_LIMIT:
                                        dropped = "over 48 KB"
                                        if chunked:
                                            chunk_left = int(getattr(response, "chunk_left", 0) or 0)
                                            chunk_size = len(body) + chunk_left
                                            prefix = f"{chunk_size:X}\r\n".encode() + body
                                            response.fp = _ResponsePrefixReplay(prefix, response.fp)
                                            response.chunk_left = None
                                            replay = _ResponseBodyReplay(
                                                response.read, getattr(response, "read1", None),
                                                getattr(response, "readinto", None),
                                            )
                                            response.read = replay.read
                                            response.read1 = replay.read1
                                            response.readinto = replay.readinto
                                            response.readline = replay.readline
                                        else:
                                            response.fp = _ResponsePrefixReplay(body, response.fp)
                                else:
                                    body = response.read()
                                if dropped != "over 48 KB":
                                    response.fp = io.BytesIO(body)
                                    response.chunked = False
                                    response.length = len(body)
                                    _normalize_response_headers(response, len(body))
                                    if len(body) > HTTP_BODY_LIMIT:
                                        dropped = "over 48 KB"
                            except Exception as exc:
                                dropped = "incomplete"
                                partial = bytes(getattr(exc, "partial", b"") or b"") or bytes(reader.data)
                                response.fp = io.BytesIO(partial)
                                if unknown_length:
                                    response.chunked = False
                                if isinstance(exc, http.client.IncompleteRead):
                                    if unknown_length:
                                        response.length = len(partial) + max(1, int(exc.expected or 0))
                                    else:
                                        response.length = length
                                else:
                                    response.length = length
                                    response.fp = _ResponseReadReplay(partial, exc)
                                    original_read = response.read

                                    def replay_read(amount=None, error=exc):
                                        if amount is None:
                                            raise error
                                        return original_read(amount)

                                    response.read = replay_read
                    trace_data = http_trace_data(
                        asked[1], self.__dict__.get("_town_request_headers"),
                        self.__dict__.get("_town_request_body"), response, body, dropped,
                    )
                if self.__dict__.get("_town_model_body"):
                    fingerprint = model_fingerprint(asked[1], self._town_model_body)
                    if fingerprint:
                        trace_data = {**trace_data, "model_request": fingerprint}
                self._town_model_body = None
                http_event(asked[0], host, port, secure, asked[1], asked[2], status=getattr(response, "status", None),
                           error=error, server=None, replica=bool(replica), trace_data=trace_data)
        except Exception:
            pass

    def recorded_init(self, host, port=None, *args, **kwargs):
        result = http_init(self, host, port, *args, **kwargs)
        self.__dict__.pop("_town_replica_info", None)
        original_host = str(self.host)
        target = replica_for(original_host)
        if target:
            original_port = self.port
            original_secure = (isinstance(self, http.client.HTTPSConnection)
                               or str(getattr(self, "scheme", "")).lower() == "https"
                               or type(self).__name__.lower().startswith("https"))
            set_replica_info(self, original_host, original_port, original_secure, target)
        return result

    def absolute_destination(url):
        try:
            absolute = urllib.parse.urlsplit(str(url))
            if absolute.scheme not in ("http", "https") or not absolute.hostname:
                return None
            original_secure = absolute.scheme == "https"
            original_port = absolute.port or (443 if original_secure else 80)
            return absolute, absolute.hostname, original_port, original_secure
        except ValueError:
            return None

    def drop_socket(conn):
        sock, conn.sock = conn.sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def recorded_putrequest(self, method, url, *args, **kwargs):
        self._town_asked = (method, url, time.time())
        self._town_request_headers, self._town_request_body = {}, None
        self._town_capture_request_body = False
        destination = absolute_destination(url)
        self._town_model_body = b"" if is_model_host(
            destination[1] if destination else (getattr(self, "_tunnel_host", None) or self.host)) else None
        self._town_capture_model_body = False
        replica = self.__dict__.get("_town_replica_info")
        absolute = absolute_destination(url)
        if replica and replica.get("via_absolute") and absolute:
            parsed, original_host, original_port, original_secure = absolute
            target = replica_for(original_host)
            if target:
                proxy_host, proxy_port = replica["proxy_host"], replica["proxy_port"]
                target_port = target.port or (443 if target.scheme == "https" else 80)
                if (self.host, self.port, replica["target_scheme"]) != (
                    target.hostname, target_port, target.scheme
                ):
                    drop_socket(self)
                replica = set_replica_info(self, original_host, original_port, original_secure, target)
                replica.update(via_absolute=True, proxy_host=proxy_host, proxy_port=proxy_port)
                path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
                url = mapped_path(path, replica["base_path"])
            else:
                drop_socket(self)
                self.host, self.port = replica["proxy_host"], replica["proxy_port"]
                self.__dict__.pop("_town_replica_info", None)
                replica = None
        elif not replica and absolute:
            parsed, original_host, original_port, original_secure = absolute
            target = replica_for(original_host)
            if target:
                if self.sock is not None:
                    drop_socket(self)
                proxy_host, proxy_port = self.host, self.port
                replica = set_replica_info(self, original_host, original_port, original_secure, target)
                replica.update(via_absolute=True, proxy_host=proxy_host, proxy_port=proxy_port)
                path = urllib.parse.urlunsplit(("", "", parsed.path or "/", parsed.query, ""))
                url = mapped_path(path, replica["base_path"])
        if not replica:
            return putrequest(self, method, url, *args, **kwargs)
        local_host, local_port = self.host, self.port
        self.host, self.port = replica["original_host"], replica["original_port"]
        try:
            return putrequest(self, method, mapped_path(url, replica["base_path"]), *args, **kwargs)
        finally:
            self.host, self.port = local_host, local_port

    def recorded_putheader(self, header, *values):
        name = str(header).casefold()
        if name in ("content-type", "transfer-encoding"):
            self._town_request_headers[name] = " ".join(
                value.decode("ascii", "replace") if isinstance(value, bytes) else str(value) for value in values
            )
        replica = self.__dict__.get("_town_replica_info")
        if replica and str(header).casefold() == "host":
            replica["request_host_header"] = " ".join(
                value.decode("ascii", "replace") if isinstance(value, bytes) else str(value) for value in values
            ) or replica["host_header"]
        elif replica and str(header).casefold() == "x-town-original-host":
            replica["original_header_sent"] = True
        return putheader(self, header, *values)

    def recorded_endheaders(self, *args, **kwargs):
        try:
            replica = self.__dict__.get("_town_replica_info")
            body = args[0] if args else kwargs.get("message_body")
            raw_body = _body_bytes(body)
            if _response_mode() and raw_body is not None and len(raw_body) <= HTTP_BODY_LIMIT:
                self._town_request_body = raw_body
            model_request = self.__dict__.get("_town_model_body") is not None
            if model_request and raw_body is not None:
                self._town_model_body = raw_body if len(raw_body) <= MODEL_BODY_LIMIT else None
            if replica:
                if not replica.get("request_host_header"):
                    replica["request_host_header"] = replica["host_header"]
                    self.putheader("Host", replica["host_header"])
                if not replica.get("original_header_sent"):
                    self.putheader("X-Town-Original-Host", replica["request_host_header"])
            result = endheaders(self, *args, **kwargs)
            self._town_capture_request_body = bool(_response_mode() and raw_body is None)
            # the header block goes out through send() too: collect the body only after it, and only when it is sent
            # separately (urllib3 streams it in chunks)
            self._town_capture_model_body = bool(model_request and raw_body is None)
            return result
        except Exception as exc:                          # never sent: refused, no route, no such host
            note(self, error=type(exc).__name__)
            raise

    def recorded_send(self, data):
        model_body = self.__dict__.get("_town_model_body")
        if model_body is not None and self.__dict__.get("_town_capture_model_body"):
            raw = _body_bytes(data)
            if raw:
                self._town_model_body = model_body + raw if len(model_body) + len(raw) <= MODEL_BODY_LIMIT else None
        if _response_mode() and self.__dict__.get("_town_capture_request_body"):
            raw = _body_bytes(data)
            if raw:
                previous = self.__dict__.get("_town_request_body") or b""
                if len(previous) + len(raw) <= HTTP_BODY_LIMIT:
                    self._town_request_body = previous + raw
                else:
                    self._town_request_body = None
                    self._town_capture_request_body = False
        return http_send(self, data)

    def recorded_getresponse(self, *args, **kwargs):
        try:
            response = getresponse(self, *args, **kwargs)
        except Exception as exc:
            note(self, error=type(exc).__name__)
            raise
        note(self, response=response)
        return response

    def recorded_connect(self):
        replica = self.__dict__.get("_town_replica_info")
        if not replica:
            return http_connect(self)
        http_connect(self)
        if replica["target_scheme"] == "https" and not isinstance(self, http.client.HTTPSConnection):
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=replica["target_host"])

    def recorded_https_connect(self):
        replica = self.__dict__.get("_town_replica_info")
        if replica and replica["target_scheme"] == "http":
            return http_connect(self)
        return https_connect(self)

    base.__init__, base.putrequest, base.putheader = recorded_init, recorded_putrequest, recorded_putheader
    base.endheaders, base.getresponse, base.connect, base.send = recorded_endheaders, recorded_getresponse, recorded_connect, recorded_send
    base.set_tunnel = recorded_set_tunnel
    http.client.HTTPSConnection.connect = recorded_https_connect

    try:
        import urllib3.connection
        urllib3_https = urllib3.connection.HTTPSConnection
        urllib3_https_connect = urllib3_https.connect

        def recorded_urllib3_connect(self):
            replica = self.__dict__.get("_town_replica_info")
            if replica and replica["target_scheme"] == "http":
                return http_connect(self)
            return urllib3_https_connect(self)

        urllib3_https.connect = recorded_urllib3_connect
    except Exception:
        pass

    def redirect_request(request):
        try:
            url = request.url
            original_host = url.host
            target = replica_for(original_host)
            if not target:
                return None
            original_secure = url.scheme == "https"
            original_port = url.port or (443 if original_secure else 80)
            original_header = host_header(original_host, original_port, original_secure)
            base_path = target.path.rstrip("/")
            new_path = base_path + (url.path if url.path.startswith("/") else "/" + url.path)
            request.url = url.copy_with(scheme=target.scheme, host=target.hostname, port=target.port,
                                        path=new_path or "/", query=url.query)
            request.headers["Host"] = original_header
            request.headers["X-Town-Original-Host"] = original_header
            request._town_replica_info = {
                "original_host": original_host, "original_port": original_port, "original_secure": original_secure,
                "original_path": url.path, "original_target": _httpx_target(url),
                "host_header": original_header,
            }
            return request._town_replica_info
        except Exception:
            return None

    def told(request, started, library, response=None, error=None):
        try:
            replica = getattr(request, "_town_replica_info", None)
            if replica:
                host, port, secure, target = (replica["original_host"], replica["original_port"],
                                               replica["original_secure"], replica["original_target"])
            else:
                url = request.url
                host, port, secure, target = url.host, url.port, url.scheme == "https", _httpx_target(url)
            trace_data = {}
            if _response_mode():
                response_headers = getattr(response, "headers", None) if response is not None else None
                if response is None:
                    body, dropped = None, "no response"
                elif not getattr(response, "is_stream_consumed", False):
                    body, dropped = None, "streaming"
                else:
                    try:
                        body, dropped = response.content, None
                    except Exception:
                        body, dropped = None, "streaming"
                request_body = getattr(request, "_content", None)
                trace_data = http_trace_data(
                    target, request.headers, request_body, response_headers, body, dropped,
                )
            if is_model_host(host):
                fingerprint = model_fingerprint(target, getattr(request, "_content", None))
                if fingerprint:
                    trace_data = {**trace_data, "model_request": fingerprint}
            http_event(request.method, host, port, secure, target, started, status=getattr(response, "status_code", None), error=error,
                       server=None, library=library, replica=bool(replica), trace_data=trace_data)
        except Exception:
            pass

    patched_sync, patched_async = set(), set()

    def patch_clients(module, library):
        client, async_client = module.Client, module.AsyncClient
        if client not in patched_sync:
            send = client.send

            def recorded_send(self, request, *args, **kwargs):
                started = time.time()
                redirect_request(request)
                try:
                    response = send(self, request, *args, **kwargs)
                except Exception as exc:
                    told(request, started, library, error=type(exc).__name__)
                    raise
                for step in (*getattr(response, "history", ()), response):      # each address a followed redirect went through
                    told(getattr(step, "_request", None) or request, started, library, step)
                return response

            client.send = recorded_send
            single_request = getattr(client, "_send_single_request", None)
            if single_request:
                def wrap_single_request(original):
                    def recorded_single_request(self, request, *args, **kwargs):
                        if not getattr(request, "_town_replica_info", None):
                            redirect_request(request)
                        return original(self, request, *args, **kwargs)

                    return recorded_single_request

                client._send_single_request = wrap_single_request(single_request)
            patched_sync.add(client)
        if async_client not in patched_async:
            asend = async_client.send

            async def recorded_asend(self, request, *args, **kwargs):
                started = time.time()
                redirect_request(request)
                try:
                    response = await asend(self, request, *args, **kwargs)
                except Exception as exc:
                    told(request, started, library, error=type(exc).__name__)
                    raise
                for step in (*getattr(response, "history", ()), response):      # each address a followed redirect went through
                    told(getattr(step, "_request", None) or request, started, library, step)
                return response

            async_client.send = recorded_asend
            single_request = getattr(async_client, "_send_single_request", None)
            if single_request:
                def wrap_async_single_request(original):
                    async def recorded_async_single_request(self, request, *args, **kwargs):
                        if not getattr(request, "_town_replica_info", None):
                            redirect_request(request)
                        return await original(self, request, *args, **kwargs)

                    return recorded_async_single_request

                async_client._send_single_request = wrap_async_single_request(single_request)
            patched_async.add(async_client)

    for module_name in ("httpx", "httpx2"):
        try:
            module = __import__(module_name)
            patch_clients(module, module_name)
        except Exception:
            pass
    return True


def install():
    """Record every botocore API call, every SQLite statement and every other HTTP request made by this process. Safe to
    call more than once."""
    if _state["installed"]:
        return False
    _state["installed"] = True
    install_ran()
    databases = install_sqlite()
    try:
        databases = install_http() or databases
    except Exception:
        pass
    try:
        from botocore.client import BaseClient
    except Exception:
        if databases:
            emit({"type": "start", "program": os.path.basename(str(__import__("sys").argv[0]))[:120]})
        return databases
    original = BaseClient._make_api_call

    def statement_header(request, **kwargs):
        statement_id = getattr(_statement_local, "statement_id", None)
        if statement_id:
            request.headers["X-Town-Statement"] = statement_id

    def recorded(self, operation_name, api_params):
        started, error, result, refused = time.time(), None, None, None
        statement_id = _new_statement_id() if _statement_ids_enabled() else None
        previous_statement_id = getattr(_statement_local, "statement_id", None)
        if statement_id:
            try:
                if not getattr(self, "_town_statement_handler", False):
                    self.meta.events.register("before-send", statement_header, unique_id="town-world-statement")
                    self._town_statement_handler = True
            except Exception:
                pass
            _statement_local.statement_id = statement_id
        _quiet.depth = getattr(_quiet, "depth", 0) + 1          # recorded here as an AWS call, not again as the HTTP request under it
        try:
            result = original(self, operation_name, api_params)
            return result
        except Exception as exc:
            refused = getattr(exc, "response", None)
            error = ((getattr(exc, "response", None) or {}).get("Error") or {}).get("Code") or type(exc).__name__
            raise
        finally:
            _quiet.depth -= 1
            if statement_id:
                if previous_statement_id is None:
                    try:
                        del _statement_local.statement_id
                    except AttributeError:
                        pass
                else:
                    _statement_local.statement_id = previous_statement_id
            try:
                names = os.environ.get("TOWN_TRACE_VALUES") == "0"
                event = {"type": "aws_call", "service": self.meta.service_model.service_name, "operation": operation_name,
                         "parameters": sorted(api_params or {}) if names else clean(api_params or {}),
                         "outcome": "error" if error else "ok", "error": error, "ms": int((time.time() - started) * 1000),
                         "endpoint": self.meta.endpoint_url, "region": self.meta.region_name, "caller": caller(), **answer(result)}
                if statement_id:
                    event["statement_id"] = statement_id
                emit(event)
                import botocore
                headers = ((result if isinstance(result, dict) else refused or {}).get("ResponseMetadata") or {}).get("HTTPHeaders") or {}
                if isinstance(result, dict) or refused:      # something answered; a call refused before it was sent says nothing of the server
                    system(self.meta.service_model.service_name, self.meta.endpoint_url, {"library": "botocore", "version": botocore.__version__},
                           api_version=self.meta.service_model.api_version, server=headers.get("server"))
            except Exception:
                pass

    BaseClient._make_api_call = recorded
    emit({"type": "start", "program": os.path.basename(str(__import__("sys").argv[0]))[:120]})   # arguments may hold credentials
    return True
