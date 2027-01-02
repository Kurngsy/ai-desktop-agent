#!/usr/bin/env python3
"""AI-facing client for the resident desktop agent."""

import base64
import json
import math
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time


APP_ROOT = Path(__file__).resolve().parent
DAEMON = APP_ROOT / "desktop_agent" / "daemon.py"
RUNTIME_DIR = (
    Path(os.environ["DESKTOP_AGENT_RUNTIME_DIR"]).expanduser().resolve()
    if os.environ.get("DESKTOP_AGENT_RUNTIME_DIR")
    else APP_ROOT / "runtime"
)
TOKEN_FILE = RUNTIME_DIR / "token.txt"
PID_FILE = RUNTIME_DIR / "daemon.pid"
PYTHON = Path(os.environ.get("DESKTOP_AGENT_PYTHON") or sys.executable)
PYTHONW = Path(os.environ.get("DESKTOP_AGENT_PYTHONW") or PYTHON.with_name("pythonw.exe"))
DEFAULT_PORT = 17832
VERSION = "1.0.3"


class ClientInputError(ValueError):
    """A local CLI input error that can be returned as structured JSON."""

    def __init__(self, message, kind="client_input_error", hint=None):
        super().__init__(message)
        self.kind = kind
        self.hint = hint


class DaemonUnavailableError(OSError):
    """Connection failed before any request bytes were sent; retry is safe."""


def _decode_json_text(raw, source):
    if isinstance(raw, bytes):
        try:
            raw = raw.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ClientInputError(
                "%s is not valid UTF-8: %s" % (source, error),
                kind="invalid_encoding",
                hint="Write the JSON as UTF-8, or pass Unicode text through AGENT_PARAMS.",
            )
    if raw is None or not str(raw).strip():
        return {}
    try:
        parsed = json.loads(str(raw))
    except json.JSONDecodeError as error:
        raise ClientInputError(
            "invalid JSON parameters from %s: %s" % (source, error),
            kind="invalid_json",
            hint="Supply one JSON object encoded as UTF-8, for example through --params-file.",
        )
    if not isinstance(parsed, dict):
        raise ClientInputError(
            "parameter JSON from %s must be an object" % source,
            kind="invalid_params_shape",
            hint='Wrap RPC parameters in a JSON object such as {"region":[0,0,300,200]}.'
        )
    return parsed


def _reject_possible_pipe_mojibake(value, path="params"):
    if isinstance(value, str):
        if re.search(r"\?{2,}", value):
            raise ClientInputError(
                "unsafe parameter source produced repeated '?' at %s" % path,
                kind="possible_powershell_encoding_corruption",
                hint=(
                    "Do not pipe non-ASCII text through Windows PowerShell. Use agent.ps1 "
                    "with -ParamsObject/-ParamsJson, or agent.py --params-base64/--params-file."
                ),
            )
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _reject_possible_pipe_mojibake(item, "%s[%d]" % (path, index))
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _reject_possible_pipe_mojibake(item, "%s.%s" % (path, key))


def load_params(param_text=None, use_stdin=False, params_file=None, params_base64=None, trusted_unicode=False):
    """Load RPC parameters while preserving Unicode independently of the shell code page."""
    selected = [name for name, enabled in (
        ("inline parameters", param_text is not None),
        ("--stdin", bool(use_stdin)),
        ("--params-file", params_file is not None),
        ("--params-base64", params_base64 is not None),
    ) if enabled]
    if len(selected) > 1:
        raise ClientInputError(
            "multiple parameter sources supplied: %s" % ", ".join(selected),
            kind="conflicting_param_sources",
            hint="Choose exactly one of inline JSON, --stdin, --params-file, or --params-base64.",
        )
    if params_file is not None:
        try:
            raw = Path(params_file).expanduser().read_bytes()
        except OSError as error:
            raise ClientInputError(
                "cannot read parameter file %s: %s" % (params_file, error),
                kind="params_file_unreadable",
                hint="Check the path and ensure the file contains a UTF-8 JSON object.",
            )
        return _decode_json_text(raw, "--params-file")
    if params_base64 is not None:
        try:
            compact = "".join(str(params_base64).split())
            raw = base64.b64decode(compact, validate=True)
        except Exception as error:
            raise ClientInputError(
                "invalid --params-base64 value: %s" % error,
                kind="invalid_base64",
                hint="Base64-encode the UTF-8 bytes of a JSON object.",
            )
        return _decode_json_text(raw, "--params-base64")
    if use_stdin:
        parsed = _decode_json_text(sys.stdin.buffer.read(), "--stdin")
        _reject_possible_pipe_mojibake(parsed)
        return parsed
    parsed = _decode_json_text(param_text, "command line")
    if not trusted_unicode:
        _reject_possible_pipe_mojibake(parsed)
    return parsed


def client_error_payload(error):
    payload = {"type": type(error).__name__, "message": str(error)}
    if isinstance(error, ClientInputError):
        payload["kind"] = error.kind
        if error.hint:
            payload["hint"] = error.hint
    elif isinstance(error, socket.timeout):
        payload["kind"] = "rpc_timeout"
        payload["hint"] = "The RPC did not finish before --timeout; inspect status before retrying."
    elif isinstance(error, OSError):
        payload["kind"] = "daemon_unreachable"
        payload["hint"] = "Confirm the daemon is running and the configured port is correct."
    else:
        payload["kind"] = "client_error"
    return payload


def request(method, params=None, port=None, timeout=35.0, token=None):
    if not TOKEN_FILE.exists():
        raise DaemonUnavailableError("agent token missing; start the daemon first")
    actual_token = token or TOKEN_FILE.read_text(encoding="utf-8").strip()
    payload = {
        "request_id": secrets.token_hex(6),
        "token": actual_token,
        "method": method,
        "params": params or {},
    }
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    try:
        sock = socket.create_connection(("127.0.0.1", int(port or DEFAULT_PORT)), timeout=min(5.0, timeout))
    except socket.timeout:
        raise
    except OSError as error:
        raise DaemonUnavailableError("cannot connect to daemon: %s" % error) from error
    with sock:
        try:
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        sock.settimeout(timeout)
        sock.sendall(raw)
        chunks = []
        while True:
            chunk = sock.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)
            if b"\n" in chunk:
                break
    line = b"".join(chunks).split(b"\n", 1)[0]
    if not line:
        raise RuntimeError("daemon returned an empty response")
    return json.loads(line.decode("utf-8"))


def is_running(port):
    try:
        return request("ping", port=port, timeout=0.6).get("ok") is True
    except Exception:
        return False


def request_with_autostart(method, params=None, port=None, timeout=35.0, token=None):
    """Send one RPC; start the daemon only when no bytes reached a server."""
    actual_port = int(port or DEFAULT_PORT)
    try:
        return request(method, params, port=actual_port, timeout=timeout, token=token)
    except DaemonUnavailableError:
        if method == "shutdown":
            raise
        start_daemon(actual_port)
        return request(method, params, port=actual_port, timeout=timeout, token=token)


def start_daemon(port):
    try:
        ping = request("ping", port=port, timeout=0.6)
    except Exception:
        ping = None
    if ping and ping.get("ok") is True:
        return {"ok": True, "already_running": True, "pid": ping.get("pid")}
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    executable = str(PYTHONW if PYTHONW.exists() else PYTHON)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    process = subprocess.Popen(
        [executable, "-B", str(DAEMON), "--port", str(port), "--runtime-dir", str(RUNTIME_DIR)],
        cwd=str(APP_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        if is_running(port):
            return {"ok": True, "started": True, "pid": process.pid, "port": port}
        time.sleep(0.08)
    raise RuntimeError("daemon failed to start on port %s" % port)


def stop_daemon(port):
    if not is_running(port):
        return {"ok": True, "already_stopped": True}
    response = request("shutdown", port=port, timeout=2.0)
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if not is_running(port):
            return {"ok": True, "stopped": True, "response": response}
        time.sleep(0.08)
    return {"ok": False, "error": "daemon did not stop in time"}


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print("usage: agent.py start|stop|restart|status|<method> [json-params] [--port N] [--timeout S]")
        print("parameter sources: --stdin | --params-file PATH | --params-base64 B64 | AGENT_PARAMS")
        print("PowerShell Unicode: agent.ps1 -Method <method> -ParamsObject @{...} | -ParamsJson '<json>'")
        print("methods: ping, status, snapshot, ui_tree, action, wait, configure_draft_monitor,")
        print("         draft_status, acknowledge_draft, wait_draft, policy_status,")
        print("         window_status, prepare_window, focus_window,")
        print("         initialize_session, restore_session,")
        print("         record_history, motion_record_create, motion_record_run,")
        print("         motion_record_get, motion_record_list, motion_record_delete,")
        print("         configure_workspace_follower, workspace_follower_status,")
        print("         watch_start, watch_reference,")
        print("         watch_verify, watch_status, watch_stop, wait_watch, events, list_windows,")
        print("         activate_window, arrange_window, configure_stage, execution_stage,")
        print("         thinking_stage, batch, sleep, shutdown")
        print("Never pipe non-ASCII text through Windows PowerShell; use agent.ps1 or --params-base64/--params-file.")
        return 0
    if args[0] == "--version":
        print(json.dumps({"ok": True, "version": VERSION}, ensure_ascii=True, separators=(",", ":")))
        return 0
    port = DEFAULT_PORT
    timeout = 35.0
    params_stdin = False
    params_file = None
    params_base64 = None
    inline_params = None
    cleaned = []
    i = 0
    try:
        while i < len(args):
            if args[i] == "--port" and i + 1 < len(args):
                try:
                    port = int(args[i + 1])
                except ValueError:
                    raise ClientInputError("--port must be an integer", kind="invalid_port", hint="Use a TCP port between 1 and 65535.")
                i += 2
            elif args[i].startswith("--port="):
                try:
                    port = int(args[i].split("=", 1)[1])
                except ValueError:
                    raise ClientInputError("--port must be an integer", kind="invalid_port", hint="Use a TCP port between 1 and 65535.")
                i += 1
            elif args[i] == "--timeout" and i + 1 < len(args):
                try:
                    timeout = float(args[i + 1])
                except ValueError:
                    raise ClientInputError("--timeout must be a number", kind="invalid_timeout", hint="Use a positive timeout in seconds.")
                i += 2
            elif args[i].startswith("--timeout="):
                try:
                    timeout = float(args[i].split("=", 1)[1])
                except ValueError:
                    raise ClientInputError("--timeout must be a number", kind="invalid_timeout", hint="Use a positive timeout in seconds.")
                i += 1
            elif args[i] == "--stdin":
                params_stdin = True
                i += 1
            elif args[i] == "--params-file" and i + 1 < len(args):
                params_file = args[i + 1]
                i += 2
            elif args[i].startswith("--params-file="):
                params_file = args[i].split("=", 1)[1]
                i += 1
            elif args[i] == "--params-base64" and i + 1 < len(args):
                params_base64 = args[i + 1]
                i += 2
            elif args[i].startswith("--params-base64="):
                params_base64 = args[i].split("=", 1)[1]
                i += 1
            else:
                cleaned.append(args[i])
                i += 1
        if not 1 <= port <= 65535:
            raise ClientInputError("--port must be between 1 and 65535", kind="invalid_port", hint="Use a valid local TCP port such as 17832.")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ClientInputError("--timeout must be a positive finite number", kind="invalid_timeout", hint="Use a value such as 5 or 35.")
    except ClientInputError as error:
        response = {"ok": False, "error": client_error_payload(error)}
        print(json.dumps(response, ensure_ascii=True, separators=(",", ":")))
        return 2
    try:
        if not cleaned:
            raise ClientInputError("missing operation", kind="missing_operation", hint="Run agent.py --help for usage.")
        operation = cleaned[0]
        if operation == "start":
            response = start_daemon(port)
        elif operation == "stop":
            response = stop_daemon(port)
        elif operation == "restart":
            stop_daemon(port)
            response = start_daemon(port)
        else:
            if operation == "call":
                if len(cleaned) < 2:
                    raise ClientInputError("call requires a method", kind="missing_method", hint="Use agent.py call <method> <json-params>.")
                operation = cleaned[1]
                if len(cleaned) > 3:
                    raise ClientInputError("too many positional arguments after call", kind="unexpected_arguments")
                inline_params = cleaned[2] if len(cleaned) > 2 else None
            else:
                if len(cleaned) > 2:
                    raise ClientInputError("too many positional arguments", kind="unexpected_arguments")
                inline_params = cleaned[1] if len(cleaned) > 1 else None
            params_from_environment = False
            if inline_params is None and not params_stdin and params_file is None and params_base64 is None:
                inline_params = os.environ.get("AGENT_PARAMS")
                params_from_environment = inline_params is not None
            params = load_params(
                param_text=inline_params,
                use_stdin=params_stdin,
                params_file=params_file,
                params_base64=params_base64,
                trusted_unicode=params_from_environment,
            )
            if operation == "shutdown":
                response = request(operation, params, port=port, timeout=timeout)
            else:
                response = request_with_autostart(operation, params, port=port, timeout=timeout)
        print(json.dumps(response, ensure_ascii=True, separators=(",", ":")))
        return 0 if response.get("ok", True) else 1
    except Exception as error:
        response = {"ok": False, "error": client_error_payload(error)}
        print(json.dumps(response, ensure_ascii=True, separators=(",", ":")))
        return 2 if isinstance(error, ClientInputError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
