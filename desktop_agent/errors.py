"""Structured RPC and runtime errors shared by daemon subsystems."""

import json

try:
    from desktop_agent.clipboard_safety import ClipboardSafetyError
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from clipboard_safety import ClipboardSafetyError


WINDOW_HINT_LIMIT = 20


class AgentRequestError(RuntimeError):
    """Structured, recoverable RPC error intended for an AI caller."""

    def __init__(self, message, kind="request_error", details=None, hint=None, retryable=False):
        super().__init__(message)
        self.kind = kind
        self.details = details or {}
        self.hint = hint
        self.retryable = bool(retryable)


class WindowNotFoundError(AgentRequestError):
    def __init__(self, matcher, visible_windows):
        compact = [
            {
                "hwnd": int(item.get("hwnd", 0)),
                "title": item.get("title", ""),
                "pid": int(item.get("pid", 0) or 0),
                "rect": list(item.get("rect") or []),
                "foreground": bool(item.get("foreground", False)),
            }
            for item in visible_windows[:WINDOW_HINT_LIMIT]
        ]
        label = json.dumps(matcher, ensure_ascii=False, separators=(",", ":"))
        super().__init__(
            "window not found for matcher %s" % label,
            kind="window_not_found",
            details={
                "matcher": matcher,
                "visible_windows": compact,
                "visible_window_count": len(visible_windows),
                "visible_windows_truncated": len(visible_windows) > len(compact),
            },
            hint="Refresh with list_windows, then retry using window_hwnd for a stable identity.",
            retryable=True,
        )


class ExternalInterferenceError(RuntimeError):
    def __init__(self, message, telemetry=None):
        super().__init__(message)
        self.telemetry = telemetry or {}


class DraftInterventionError(AgentRequestError):
    """Raised when a new unsent draft supersedes the running plan."""

    def __init__(self, draft, checkpoint, position=None):
        details = {
            "checkpoint": str(checkpoint),
            "draft": dict(draft),
        }
        if position is not None:
            details["position"] = [int(position[0]), int(position[1])]
        super().__init__(
            "latest unsent draft changed during %s; execution paused" % checkpoint,
            kind="draft_intervention",
            details=details,
            hint=(
                "Read draft_status, follow the latest unsent draft, then call "
                "acknowledge_draft with that exact revision only if the revised task permits resuming."
            ),
            retryable=False,
        )


def serialize_error(error):
    payload = {"type": type(error).__name__, "message": str(error)}
    if isinstance(error, AgentRequestError):
        payload.update({
            "kind": error.kind,
            "retryable": error.retryable,
            "details": error.details,
        })
        if error.hint:
            payload["hint"] = error.hint
    elif isinstance(error, ExternalInterferenceError):
        payload["telemetry"] = error.telemetry
        payload["kind"] = error.telemetry.get("kind", "external_interference")
    elif isinstance(error, ClipboardSafetyError):
        payload.update({
            "kind": error.kind,
            "retryable": error.retryable,
            "details": error.details,
        })
        if error.hint:
            payload["hint"] = error.hint
    elif isinstance(error, KeyError):
        parameter = error.args[0] if error.args else None
        payload["kind"] = "missing_parameter"
        payload["details"] = {"parameter": parameter}
        payload["hint"] = "Add the missing parameter and retry the RPC."
    elif isinstance(error, json.JSONDecodeError):
        payload["kind"] = "invalid_json"
        payload["hint"] = "Send one UTF-8 JSON object followed by a newline."
    elif isinstance(error, UnicodeDecodeError):
        payload["kind"] = "invalid_encoding"
        payload["hint"] = "Encode the request body as UTF-8 JSON."
    elif isinstance(error, ValueError):
        payload["kind"] = "invalid_value"
        payload["hint"] = "Check the parameter type, shape, and numeric range."
    else:
        payload["kind"] = "internal_error"
        payload["retryable"] = False
    return payload
