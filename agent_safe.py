#!/usr/bin/env python3
"""Unicode-safe PowerShell-facing RPC wrapper for the resident desktop agent.

PowerShell passes native command-line arguments to Python as Unicode. Parsing
the JSON in this process avoids the lossy Windows PowerShell native *pipe*
code-page conversion that turns non-ASCII text into question marks.
"""

import json
from pathlib import Path
import sys

import agent


class SafeClientInputError(ValueError):
    def __init__(self, message, kind="invalid_params", hint=None):
        super().__init__(message)
        self.kind = kind
        self.hint = hint


def parse_params(text):
    if text is None or not str(text).strip():
        return {}
    raw = str(text)
    if raw.startswith("@"):
        path = Path(raw[1:]).expanduser()
        try:
            raw = path.read_bytes().decode("utf-8-sig")
        except (OSError, UnicodeDecodeError) as error:
            raise SafeClientInputError(
                "cannot read UTF-8 params file %s: %s" % (path, error),
                kind="params_file_unreadable",
                hint="Use an existing UTF-8 JSON file after @, or pass the JSON object directly.",
            )
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as error:
        raise SafeClientInputError(
            "invalid JSON parameters: %s" % error,
            kind="invalid_json",
            hint="Pass one JSON object as a PowerShell single-quoted native argument.",
        )
    if not isinstance(parsed, dict):
        raise SafeClientInputError(
            "parameter JSON must be an object",
            kind="invalid_params_shape",
            hint='Wrap parameters in a JSON object such as {"seconds":0.1}.',
        )
    try:
        agent._reject_possible_pipe_mojibake(parsed)
    except agent.ClientInputError as error:
        raise SafeClientInputError(str(error), kind=error.kind, hint=error.hint)
    return parsed


def _parse_assignment_value(raw):
    value = str(raw).strip()
    lower = value.lower()
    if lower == "true":
        return True
    if lower == "false":
        return False
    if lower in ("null", "none"):
        return None
    if "," in value:
        return [_parse_assignment_value(part) for part in value.split(",")]
    try:
        if any(character in value for character in ".eE"):
            return float(value)
        return int(value)
    except ValueError:
        return value


def parse_assignments(tokens):
    params = {}
    for token in tokens:
        if "=" not in token:
            raise SafeClientInputError(
                "parameter token must be key=value: %s" % token,
                kind="invalid_parameter_token",
                hint="Use key=value tokens such as text=动物世界 use_clipboard=true, or @UTF8-file for complex JSON.",
            )
        key, raw_value = token.split("=", 1)
        key = key.strip()
        if not key:
            raise SafeClientInputError("parameter key cannot be empty", kind="invalid_parameter_token")
        params[key] = _parse_assignment_value(raw_value)
    try:
        agent._reject_possible_pipe_mojibake(params)
    except agent.ClientInputError as error:
        raise SafeClientInputError(str(error), kind=error.kind, hint=error.hint)
    return params


def parse_args(argv):
    port = agent.DEFAULT_PORT
    timeout = 35.0
    positional = []
    parameter_tokens = []
    method = None
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--port" and index + 1 < len(argv):
            port = int(argv[index + 1])
            index += 2
        elif token.startswith("--port="):
            port = int(token.split("=", 1)[1])
            index += 1
        elif token == "--timeout" and index + 1 < len(argv):
            timeout = float(argv[index + 1])
            index += 2
        elif token.startswith("--timeout="):
            timeout = float(token.split("=", 1)[1])
            index += 1
        else:
            if method is None:
                method = token
            else:
                parameter_tokens.append(token)
            index += 1
    if method is None:
        raise SafeClientInputError(
            "missing RPC method",
            kind="missing_method",
            hint="Usage: agent_safe.py <method> '<JSON object>' [--port N] [--timeout S]",
        )
    if not parameter_tokens:
        params = {}
    elif len(parameter_tokens) == 1 and parameter_tokens[0].startswith(("{", "@")):
        params = parse_params(parameter_tokens[0])
    else:
        params = parse_assignments(parameter_tokens)
    if not 1 <= port <= 65535:
        raise SafeClientInputError("invalid port", kind="invalid_port")
    if timeout <= 0:
        raise SafeClientInputError("invalid timeout", kind="invalid_timeout")
    return method, params, port, timeout


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        method, params, port, timeout = parse_args(argv)
        if method == "shutdown":
            response = agent.request(method, params, port=port, timeout=timeout)
        else:
            response = agent.request_with_autostart(method, params, port=port, timeout=timeout)
        print(json.dumps(response, ensure_ascii=True, separators=(",", ":")))
        return 0 if response.get("ok", True) else 1
    except Exception as error:
        if isinstance(error, SafeClientInputError):
            payload = {"type": type(error).__name__, "kind": error.kind, "message": str(error)}
            if error.hint:
                payload["hint"] = error.hint
            code = 2
        else:
            payload = agent.client_error_payload(error)
            payload["message"] = str(error)
            code = 1
        print(json.dumps({"ok": False, "error": payload}, ensure_ascii=True, separators=(",", ":")))
        return code


if __name__ == "__main__":
    raise SystemExit(main())
