#!/usr/bin/env python3
"""Single-process desktop agent daemon with structured local RPC."""

import argparse
import collections
import ctypes
from ctypes import wintypes
import json
import math
import os
from pathlib import Path
import secrets
import socket
import socketserver
import sys
import threading
import time
import traceback

import numpy as np
from PIL import Image, ImageFilter


SKILL_SCRIPTS = Path(os.environ.get(
    "DESKTOP_CONTROL_SCRIPTS",
    str(Path(__file__).resolve().parent / "vendor"),
))
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import desktop_control as BASE  # noqa: E402

try:
    from desktop_agent.visual_world import VisualWorld
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from visual_world import VisualWorld

try:
    from desktop_agent.visual_skills import VisualSkillManager
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from visual_skills import VisualSkillManager

try:
    from desktop_agent.visual_reflexes import VisualReflexManager
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from visual_reflexes import VisualReflexManager

try:
    from desktop_agent.visual_maps import VisualMapStore
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from visual_maps import VisualMapStore

try:
    from desktop_agent.clipboard_safety import (
        ClipboardSafetyError,
        finish_clipboard_text,
        replace_clipboard_text,
    )
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from clipboard_safety import (
        ClipboardSafetyError,
        finish_clipboard_text,
        replace_clipboard_text,
    )

try:
    from desktop_agent.window_policy import (
        choose_unoccupied_layout,
        foreground_occupancy,
        layout_rect,
        rect_is_fullscreen as policy_rect_is_fullscreen,
        safe_caption_focus_points,
        select_follow_workspace_mode,
        two_window_partition_metrics,
        window_layout_state,
    )
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from window_policy import (
        choose_unoccupied_layout,
        foreground_occupancy,
        layout_rect,
        rect_is_fullscreen as policy_rect_is_fullscreen,
        safe_caption_focus_points,
        select_follow_workspace_mode,
        two_window_partition_metrics,
        window_layout_state,
    )

try:
    from desktop_agent.workspace_follower import WorkspaceFollower
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from workspace_follower import WorkspaceFollower

# Explicit prototypes are required on 64-bit Python for pseudo-handles such as
# HWND_TOPMOST (-1) and HWND_NOTOPMOST (-2). Without argtypes ctypes truncates
# them and SetWindowPos fails with ERROR_INVALID_WINDOW_HANDLE.
BASE.user32.SetWindowPos.argtypes = [
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, wintypes.UINT,
]
BASE.user32.SetWindowPos.restype = wintypes.BOOL
BASE.user32.WindowFromPoint.argtypes = [wintypes.POINT]
BASE.user32.WindowFromPoint.restype = wintypes.HWND
BASE.user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
BASE.user32.GetAncestor.restype = wintypes.HWND
for _function_name in ("IsWindow", "IsWindowVisible", "IsIconic", "IsZoomed"):
    _function = getattr(BASE.user32, _function_name)
    _function.argtypes = [wintypes.HWND]
    _function.restype = wintypes.BOOL


class WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", BASE.POINT),
        ("ptMaxPosition", BASE.POINT),
        ("rcNormalPosition", BASE.RECT),
    ]


BASE.user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
BASE.user32.GetWindowPlacement.restype = wintypes.BOOL
BASE.user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
BASE.user32.SetWindowPlacement.restype = wintypes.BOOL


DEFAULT_PORT = 17832
MAX_REQUEST_BYTES = 8 * 1024 * 1024
VERSION = "0.9.0"
WINDOW_HINT_LIMIT = 20
MAX_FINGERPRINT_CELLS = 4096
MAX_RETAINED_FINISHED_JOBS = 500
MAX_PENDING_JOBS = 64
MAX_ACTIVE_WATCHERS = 8
MAX_OBSERVATION_BASELINES = 32
DEFAULT_WATCHER_TTL_S = 300.0
MIN_WATCHER_TTL_S = 0.05
MAX_WATCHER_TTL_S = 86400.0
DEFAULT_DRAFT_IDLE_INTERVAL_S = 1.0
MAX_DRAFT_IDLE_INTERVAL_S = 60.0
DEFAULT_VISUAL_AUTOPILOT_CONFIG = {
    "enabled": True,
    "interval_s": 0.5,
    "idle_interval_s": 2.0,
    "analysis_width": 256,
    "stable_ms": 250.0,
    "history": 120,
    "max_regions": 12,
    "max_watchers": 8,
    "pause_fullscreen": True,
    "include_in_snapshot": True,
}
DRAFT_ACTIVITY_EXEMPT_METHODS = frozenset((
    "ping",
    "status",
    "draft_status",
    "get_context",
    "visual_start",
    "visual_stop",
    "visual_status",
    "visual_brief",
    "visual_inspect",
    "visual_diff",
    "visual_annotate",
    "visual_unannotate",
    "visual_watch_when",
    "visual_watch_status",
    "visual_watch_stop",
    "visual_wait",
    "visual_clear",
    "visual_focus",
    "visual_timeline",
    "visual_keyframe",
    "visual_contact_sheet",
    "visual_map_save",
    "visual_map_load",
    "visual_map_list",
    "visual_map_get",
    "visual_map_delete",
    "configure_visual_autopilot",
    "visual_autopilot_status",
    "visual_skill_define",
    "visual_skill_list",
    "visual_skill_get",
    "visual_skill_delete",
    "visual_skill_run",
    "visual_skill_status",
    "visual_skill_stop",
    "visual_skill_receipts",
    "visual_reflex_define",
    "visual_reflex_list",
    "visual_reflex_get",
    "visual_reflex_delete",
    "visual_reflex_enable",
    "visual_reflex_disable",
    "visual_reflex_status",
    "configure_context",
    "configure_draft_monitor",
    "acknowledge_draft",
    "policy_status",
    "window_status",
    "configure_workspace_follower",
    "workspace_follower_status",
    "configure_stage",
    "shutdown",
))


def now_ms():
    return int(time.time() * 1000)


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


def root_window_at(x, y):
    user32 = ctypes.windll.user32
    child = user32.WindowFromPoint(wintypes.POINT(int(round(x)), int(round(y))))
    if not child:
        return 0
    root = user32.GetAncestor(child, 2)  # GA_ROOT
    return int(root or child)


def window_availability(hwnd):
    """Return (available, reason) for a tracked top-level window handle."""
    user32 = BASE.user32
    handle = wintypes.HWND(int(hwnd))
    if not user32.IsWindow(handle):
        return False, "window_closed"
    if not user32.IsWindowVisible(handle):
        return False, "window_hidden"
    if user32.IsIconic(handle):
        return False, "window_minimized"
    return True, None


def restore_maximized_without_activation(user32, hwnd):
    """Restore a maximized window to its normal rectangle without activating it."""
    handle = wintypes.HWND(int(hwnd))
    if not user32.IsZoomed(handle):
        return {"restored": False, "reason": None}
    placement = WINDOWPLACEMENT()
    placement.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(handle, ctypes.byref(placement)):
        return {"restored": False, "reason": "get_window_placement_failed"}
    previous_show_cmd = int(placement.showCmd)
    # SW_SHOWNOACTIVATE uses the normal placement without taking foreground.
    placement.showCmd = 4
    if not user32.SetWindowPlacement(handle, ctypes.byref(placement)):
        return {
            "restored": False,
            "reason": "set_window_placement_failed",
            "previous_show_cmd": previous_show_cmd,
        }
    return {"restored": True, "reason": None, "previous_show_cmd": previous_show_cmd}


def restore_minimized_without_activation(user32, hwnd):
    """Restore a minimized window with SW_SHOWNOACTIVATE."""
    handle = wintypes.HWND(int(hwnd))
    if not user32.IsIconic(handle):
        return {"restored": False, "reason": None}
    shown = bool(user32.ShowWindow(int(hwnd), 4))  # SW_SHOWNOACTIVATE
    time.sleep(0.05)
    return {
        "restored": bool(shown and not user32.IsIconic(handle)),
        "reason": None if shown else "show_window_noactivate_failed",
    }


def rect_fits_arrangement(rect, work_area, layout, tolerance=3):
    """Return whether the observed outer window rectangle satisfies a layout."""
    if not rect or len(rect) != 4 or not work_area or len(work_area) != 4:
        return False
    left, top, right, bottom = [int(v) for v in rect]
    wa_left, wa_top, wa_right, wa_bottom = [int(v) for v in work_area]
    if right <= left or bottom <= top:
        return False
    if (
        left < wa_left - tolerance
        or top < wa_top - tolerance
        or right > wa_right + tolerance
        or bottom > wa_bottom + tolerance
    ):
        return False
    if layout == "right_half":
        return abs(right - wa_right) <= tolerance
    if layout == "left_half":
        return abs(left - wa_left) <= tolerance
    if layout == "full":
        return (
            abs(left - wa_left) <= tolerance
            and abs(top - wa_top) <= tolerance
            and abs(right - wa_right) <= tolerance
            and abs(bottom - wa_bottom) <= tolerance
        )
    return False


def compute_split_agent_rect(work_area, target_rect, minimum_width=200):
    """Fit the agent into the full complement of a left/right anchored target."""
    wa_left, wa_top, wa_right, wa_bottom = [int(v) for v in work_area]
    work_width = max(1, wa_right - wa_left)
    default_rect = [wa_left, wa_top, wa_left + work_width // 2, wa_bottom]
    details = {
        "strategy": "default_half",
        "adaptive": False,
        "target_side": None,
        "target_right_anchored": False,
        "target_left_anchored": False,
        "available_left_px": None,
        "available_right_px": None,
        "target_rect": list(target_rect) if target_rect and len(target_rect) == 4 else None,
        "reason": "target_rect_unavailable",
    }
    if not target_rect or len(target_rect) != 4:
        return default_rect, details
    target_left, target_top, target_right, target_bottom = [int(v) for v in target_rect]
    if target_right <= target_left or target_bottom <= target_top:
        return default_rect, details
    tolerance = max(8, min(40, int(round(work_width * 0.015))))
    right_anchored = abs(target_right - wa_right) <= tolerance
    left_anchored = abs(target_left - wa_left) <= tolerance
    available_left = max(0, min(work_width, target_left - wa_left))
    available_right = max(0, min(work_width, wa_right - target_right))
    details["target_right_anchored"] = bool(right_anchored)
    details["target_left_anchored"] = bool(left_anchored)
    details["available_left_px"] = int(available_left)
    details["available_right_px"] = int(available_right)
    if right_anchored and not left_anchored:
        if available_left < int(minimum_width):
            details["reason"] = "available_left_too_small"
            return default_rect, details
        fitted = [wa_left, wa_top, target_left, wa_bottom]
        details.update({
            "strategy": "right_target_left_complement",
            "adaptive": True,
            "target_side": "right",
            "reason": "full_right_target_complement",
        })
        return fitted, details
    if left_anchored and not right_anchored:
        if available_right < int(minimum_width):
            details["reason"] = "available_right_too_small"
            return default_rect, details
        fitted = [target_right, wa_top, wa_right, wa_bottom]
        details.update({
            "strategy": "left_target_right_complement",
            "adaptive": True,
            "target_side": "left",
            "reason": "full_left_target_complement",
        })
        return fitted, details
    if right_anchored and left_anchored:
        details["reason"] = "target_spans_work_width"
        return default_rect, details
    details["reason"] = "target_not_edge_anchored"
    return default_rect, details


def rect_horizontal_overlap_px(first, second):
    if not first or len(first) != 4 or not second or len(second) != 4:
        return 0
    overlap = min(int(first[2]), int(second[2])) - max(int(first[0]), int(second[0]))
    return max(0, int(overlap))


def force_foreground(hwnd):
    """Best-effort foreground activation that also works under focus contention."""
    user32 = BASE.user32
    kernel32 = ctypes.windll.kernel32
    hwnd = int(hwnd)
    if int(user32.GetForegroundWindow() or 0) == hwnd:
        return
    # SW_RESTORE changes a maximized/fullscreen window back to its normal
    # placement. Only minimize-state windows need restoration.
    if bool(user32.IsIconic(hwnd)):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    elif not bool(user32.IsWindowVisible(hwnd)):
        user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
    # A topmost/non-topmost round trip raises the window above overlapping apps.
    flags = 0x0001 | 0x0002 | 0x0040  # NOSIZE | NOMOVE | SHOWWINDOW
    user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, flags)  # HWND_TOPMOST
    user32.SetWindowPos(hwnd, -2, 0, 0, 0, 0, flags)  # HWND_NOTOPMOST
    foreground = int(user32.GetForegroundWindow() or 0)
    current_thread = int(kernel32.GetCurrentThreadId())
    foreground_thread = int(user32.GetWindowThreadProcessId(foreground, None)) if foreground else 0
    target_thread = int(user32.GetWindowThreadProcessId(hwnd, None))
    attached = []
    for thread_id in {foreground_thread, target_thread}:
        if thread_id and thread_id != current_thread:
            try:
                if user32.AttachThreadInput(current_thread, thread_id, True):
                    attached.append(thread_id)
            except Exception:
                pass
    try:
        # A harmless Alt tap helps release the foreground-lock heuristic.
        user32.keybd_event(0x12, 0, 0, 0)
        user32.keybd_event(0x12, 0, 2, 0)
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        try:
            user32.SetFocus(hwnd)
        except Exception:
            pass
    finally:
        for thread_id in attached:
            try:
                user32.AttachThreadInput(current_thread, thread_id, False)
            except Exception:
                pass


def interruptible_sleep(seconds, interrupt_check=None, quantum=0.02):
    """Sleep in short slices so high-priority draft changes can stop work."""
    deadline = time.perf_counter() + max(0.0, float(seconds))
    while True:
        if interrupt_check is not None:
            interrupt_check()
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return
        time.sleep(min(max(0.001, float(quantum)), remaining))


def instrumented_move_to(
    x, y, duration, settle_ms=80.0, deviation_tolerance=20.0, final_tolerance=8.0,
    interrupt_check=None,
):
    """Move continuously while comparing observed cursor positions to the planned path."""
    if interrupt_check is not None:
        interrupt_check()
    target_x, target_y = int(round(float(x))), int(round(float(y)))
    duration = max(0.0, float(duration))
    start_x, start_y = BASE.cursor_position()
    steps = max(1, int(round(duration * 60.0))) if duration > 0 else 1
    interval = duration / steps if duration > 0 else 0.0
    expected_previous = (start_x, start_y)
    samples = []
    max_deviation = 0.0
    deviation_events = 0
    started = time.perf_counter()
    for index in range(1, steps + 1):
        if interrupt_check is not None:
            interrupt_check()
        if duration > 0:
            target_time = started + interval * (index - 1)
            delay = target_time - time.perf_counter()
            if delay > 0:
                interruptible_sleep(delay, interrupt_check)
        if index > 1:
            actual_x, actual_y = BASE.cursor_position()
            deviation = math.hypot(actual_x - expected_previous[0], actual_y - expected_previous[1])
            max_deviation = max(max_deviation, deviation)
            if deviation > deviation_tolerance:
                deviation_events += 1
                if len(samples) < 20:
                    samples.append({"step": index - 1, "expected": list(expected_previous), "actual": [int(actual_x), int(actual_y)], "deviation": round(deviation, 2)})
        t = index / float(steps)
        eased = t * t * (3.0 - 2.0 * t)
        planned_x = int(round(start_x + (target_x - start_x) * eased))
        planned_y = int(round(start_y + (target_y - start_y) * eased))
        if not BASE.user32.SetCursorPos(planned_x, planned_y):
            raise OSError("SetCursorPos failed during instrumented movement")
        expected_previous = (planned_x, planned_y)
        if index < steps and interval > 0:
            interruptible_sleep(interval, interrupt_check)
    # Wait one final interval so a concurrent human movement can be observed.
    if interval > 0:
        interruptible_sleep(interval, interrupt_check)
    final_x, final_y = BASE.cursor_position()
    final_deviation = math.hypot(final_x - target_x, final_y - target_y)
    max_deviation = max(max_deviation, final_deviation)
    post_samples = [{"t_ms": 0, "position": [int(final_x), int(final_y)]}]
    monitor_started = time.perf_counter()
    monitor_seconds = max(0.0, float(settle_ms)) / 1000.0
    while time.perf_counter() - monitor_started < monitor_seconds:
        interruptible_sleep(
            min(0.02, max(0.0, monitor_seconds - (time.perf_counter() - monitor_started))),
            interrupt_check,
        )
        px, py = BASE.cursor_position()
        deviation = math.hypot(px - target_x, py - target_y)
        max_deviation = max(max_deviation, deviation)
        post_samples.append({"t_ms": round((time.perf_counter() - monitor_started) * 1000.0, 1), "position": [int(px), int(py)]})
        final_x, final_y = px, py
        final_deviation = deviation
    if interrupt_check is not None:
        interrupt_check()
    telemetry = {
        "start_position": [int(start_x), int(start_y)],
        "target_position": [target_x, target_y],
        "end_position": [int(final_x), int(final_y)],
        "duration_ms": round(duration * 1000.0, 2),
        "steps": steps,
        "max_path_deviation_px": round(max_deviation, 2),
        "deviation_events": deviation_events,
        "final_deviation_px": round(final_deviation, 2),
        "deviation_samples": samples,
        "post_samples": post_samples,
        "external_pointer_interference": bool(max_deviation > deviation_tolerance or final_deviation > final_tolerance),
        "pointer_on_target": bool(final_deviation <= final_tolerance),
    }
    return telemetry


def smooth_scroll(steps, duration, horizontal=False, deviation_tolerance=20.0, interrupt_check=None):
    """Send wheel movement continuously, one notch at a time."""
    requested_steps = int(steps)
    if interrupt_check is not None:
        interrupt_check()
    if requested_steps == 0:
        x, y = BASE.cursor_position()
        telemetry = {
            "start_position": [int(x), int(y)],
            "end_position": [int(x), int(y)],
            "max_pointer_deviation_px": 0.0,
            "deviation_samples": [],
            "external_pointer_interference": False,
        }
        return 0, 0.0, telemetry
    count = abs(requested_steps)
    duration = max(0.0, float(duration))
    interval = duration / count if duration > 0 else 0.0
    flag = BASE.MOUSEEVENTF_HWHEEL if horizontal else BASE.MOUSEEVENTF_WHEEL
    delta = -120 if requested_steps < 0 else 120
    started = time.perf_counter()
    start_x, start_y = BASE.cursor_position()
    max_deviation = 0.0
    samples = []
    for index in range(count):
        if interrupt_check is not None:
            interrupt_check()
        BASE.mouse_event(flag, delta)
        if interval > 0:
            target = started + interval * (index + 1)
            delay = target - time.perf_counter()
            if delay > 0:
                interruptible_sleep(delay, interrupt_check)
        px, py = BASE.cursor_position()
        deviation = math.hypot(px - start_x, py - start_y)
        max_deviation = max(max_deviation, deviation)
        if deviation > deviation_tolerance and len(samples) < 20:
            samples.append({"event": index + 1, "position": [int(px), int(py)], "deviation": round(deviation, 2)})
    interruptible_sleep(0.05, interrupt_check)
    end_x, end_y = BASE.cursor_position()
    max_deviation = max(max_deviation, math.hypot(end_x - start_x, end_y - start_y))
    telemetry = {
        "start_position": [int(start_x), int(start_y)],
        "end_position": [int(end_x), int(end_y)],
        "max_pointer_deviation_px": round(max_deviation, 2),
        "deviation_samples": samples,
        "external_pointer_interference": bool(max_deviation > deviation_tolerance),
    }
    return count, interval, telemetry


def interruptible_drag(x1, y1, x2, y2, duration=0.6, button="left", interrupt_check=None):
    """Drag continuously while always releasing the mouse button on interruption."""
    if interrupt_check is not None:
        interrupt_check()
    down_flag, up_flag = BASE.BUTTON_FLAGS[button]
    start_telemetry = instrumented_move_to(
        x1, y1, 0.0, settle_ms=0.0, interrupt_check=interrupt_check
    )
    BASE.mouse_event(down_flag)
    try:
        interruptible_sleep(0.08, interrupt_check)
        motion = instrumented_move_to(
            x2, y2, duration,
            settle_ms=40.0,
            interrupt_check=interrupt_check,
        )
        interruptible_sleep(0.04, interrupt_check)
    finally:
        BASE.mouse_event(up_flag)
    x, y = BASE.cursor_position()
    return {
        "ok": True,
        "x": int(x),
        "y": int(y),
        "dragged": True,
        "button": button,
        "start_telemetry": start_telemetry,
        "motion_telemetry": motion,
    }


def parse_region(value, default=None):
    if value is None:
        return default
    if isinstance(value, str):
        parts = [int(p.strip()) for p in value.split(",")]
    else:
        parts = [int(v) for v in value]
    if len(parts) != 4:
        raise ValueError("region must be [x, y, width, height]")
    return parts


def parse_grid(value):
    if isinstance(value, str):
        parts = [int(p.strip()) for p in value.split(",")]
    else:
        parts = [int(v) for v in value]
    if len(parts) != 2 or parts[0] < 2 or parts[1] < 2:
        raise ValueError("grid must contain two integers >= 2")
    if parts[0] * parts[1] > MAX_FINGERPRINT_CELLS:
        raise ValueError("grid product must be at most %d cells" % MAX_FINGERPRINT_CELLS)
    return parts


def parse_center_rect(value):
    """Return the geometric center of a non-empty [left,top,right,bottom] box."""
    if value is None:
        raise ValueError("center_of is required")
    parts = [float(v) for v in value]
    if len(parts) != 4:
        raise ValueError("center_of must be [left, top, right, bottom]")
    left, top, right, bottom = parts
    if right <= left or bottom <= top:
        raise ValueError("center_of requires right > left and bottom > top")
    return ((left + right) / 2.0, (top + bottom) / 2.0, parts)


def cursor_coordinates(cursor, region=None, image_size=None, window_rect=None):
    """Describe one cursor in the coordinate spaces returned with a snapshot."""
    x, y = int(cursor[0]), int(cursor[1])
    result = {"x": x, "y": y, "space": "screen_px"}
    if region is not None and len(region) == 4:
        rx, ry, rw, rh = [int(v) for v in region]
        local_x, local_y = x - rx, y - ry
        inside_region = rw > 0 and rh > 0 and 0 <= local_x < rw and 0 <= local_y < rh
        result["region_local"] = {
            "x": local_x,
            "y": local_y,
            "space": "source_px",
            "inside": bool(inside_region),
        }
        if image_size is not None and rw > 0 and rh > 0:
            image_width, image_height = int(image_size[0]), int(image_size[1])
            image_x = round(local_x * image_width / float(rw), 2)
            image_y = round(local_y * image_height / float(rh), 2)
            result["image"] = {
                "x": image_x,
                "y": image_y,
                "space": "image_px",
                "inside": bool(
                    inside_region
                    and 0 <= image_x < image_width
                    and 0 <= image_y < image_height
                ),
            }
    if window_rect is not None and len(window_rect) == 4:
        wx, wy, wr, wb = [int(v) for v in window_rect]
        local_x, local_y = x - wx, y - wy
        result["window_local"] = {
            "x": local_x,
            "y": local_y,
            "space": "window_px",
            "inside": bool(wr > wx and wb > wy and wx <= x < wr and wy <= y < wb),
        }
    return result


def fingerprint_array(frame, region, grid):
    x, y, width, height = region
    sh, sw = frame.shape[:2]
    if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > sw or y + height > sh:
        raise ValueError("region lies outside %dx%d desktop frame" % (sw, sh))
    roi = np.ascontiguousarray(frame[y:y + height, x:x + width], dtype=np.uint8)
    return fingerprint_array_from_roi(roi, grid)


def fingerprint_array_from_roi(roi, grid):
    contiguous = roi if roi.flags.c_contiguous else np.ascontiguousarray(roi, dtype=np.uint8)
    image = Image.fromarray(contiguous, mode="RGB")
    gray = image.convert("L").resize(tuple(grid), Image.Resampling.BILINEAR)
    gray = gray.filter(ImageFilter.GaussianBlur(radius=0.7))
    return np.asarray(gray, dtype=np.uint8).reshape(-1).copy()


def fingerprint_region(frame, region, grid):
    return fingerprint_array(frame, region, grid).tolist()


def _readiness_sample(frame):
    array = np.asarray(frame)
    if array.ndim != 3 or array.shape[2] != 3:
        raise ValueError("frame readiness requires an RGB image")
    image = Image.fromarray(array.astype(np.uint8, copy=False), mode="RGB")
    width, height = image.size
    sample_width = 160
    sample_height = max(16, int(round(height * sample_width / max(1, width))))
    return np.asarray(
        image.resize((sample_width, sample_height), Image.Resampling.BILINEAR),
        dtype=np.float32,
    )


def _readiness_transition_delta(reference, current):
    """Measure material frame change against the previous observation."""
    first = np.asarray(reference, dtype=np.float32)
    second = np.asarray(current, dtype=np.float32)
    if first.shape != second.shape:
        return {
            "mae": None,
            "changed_ratio": 1.0,
            "material": True,
            "reason": "shape_changed",
        }
    delta = np.abs(first - second)
    mae = float(delta.mean())
    changed_ratio = float((delta.mean(axis=2) >= 12.0).mean())
    return {
        "mae": round(mae, 4),
        "changed_ratio": round(changed_ratio, 6),
        "material": bool(changed_ratio >= 0.004 or mae >= 2.0),
        "reason": "pixel_difference",
    }


def _largest_flat_component_ratio(mask):
    rows, cols = mask.shape
    seen = np.zeros(mask.shape, dtype=bool)
    largest = 0
    for y, x in zip(*np.where(mask)):
        if seen[y, x]:
            continue
        stack = [(int(y), int(x))]
        seen[y, x] = True
        size = 0
        while stack:
            cy, cx = stack.pop()
            size += 1
            for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                ny, nx = cy + dy, cx + dx
                if 0 <= ny < rows and 0 <= nx < cols and mask[ny, nx] and not seen[ny, nx]:
                    seen[ny, nx] = True
                    stack.append((ny, nx))
        largest = max(largest, size)
    return float(largest) / float(max(1, mask.size))


def _analyze_readiness_sample(small):
    sample_height, sample_width = small.shape[:2]
    rgb_mean = small.mean(axis=(0, 1))
    rgb_std = small.std(axis=(0, 1))
    gray = (
        small[:, :, 0] * 0.299
        + small[:, :, 1] * 0.587
        + small[:, :, 2] * 0.114
    )
    dx = np.abs(gray[:, 1:] - gray[:, :-1])
    dy = np.abs(gray[1:, :] - gray[:-1, :])
    grad = np.zeros_like(gray)
    grad[:, 1:] += dx * 0.5
    grad[1:, :] += dy * 0.5
    edge_density = float((grad >= 12.0).mean())
    uniform_ratio = float((grad < 2.0).mean())
    mean = float(gray.mean())
    std = float(gray.std())
    p05, p50, p95, p99 = [float(v) for v in np.percentile(gray, [5, 50, 95, 99])]
    # Large, near-black rectangular regions are the common shape of an empty
    # video player or freshly navigated content pane. Normal dark UI chrome is
    # split into smaller cells by text and cards, so connected-component size
    # separates the two without depending on any application identity.
    block_size = 8
    grid_height = (gray.shape[0] // block_size) * block_size
    grid_width = (gray.shape[1] // block_size) * block_size
    if grid_height >= block_size and grid_width >= block_size:
        blocks = gray[:grid_height, :grid_width].reshape(
            grid_height // block_size, block_size, grid_width // block_size, block_size
        )
        block_means = blocks.mean(axis=(1, 3))
        block_stds = blocks.std(axis=(1, 3))
        flat_black = (block_means <= 20.0) & (block_stds <= 3.5)
        large_black_region_ratio = _largest_flat_component_ratio(flat_black)
    else:
        large_black_region_ratio = 0.0
    reasons = []
    if mean < 6.0 and p99 < 24.0:
        reasons.append("nearly_black")
    if std < 3.0:
        reasons.append("flat_image")
    if mean <= 38.0 and uniform_ratio >= 0.92 and edge_density <= 0.014:
        reasons.append("dark_loading_like")
    if uniform_ratio >= 0.965 and edge_density <= 0.010:
        reasons.append("mostly_uniform_spinner_or_blank")
    if mean >= 125.0 and uniform_ratio >= 0.86 and edge_density <= 0.012:
        reasons.append("skeleton_or_light_placeholder")
    if large_black_region_ratio >= 0.20:
        reasons.append("large_black_content_region")
    loading_candidate = bool(reasons)
    return {
        "loading_candidate": loading_candidate,
        "reasons": reasons,
        "mean": round(mean, 3),
        "std": round(std, 3),
        "percentiles": {"p05": round(p05, 3), "p50": round(p50, 3), "p95": round(p95, 3), "p99": round(p99, 3)},
        "edge_density": round(edge_density, 5),
        "uniform_ratio": round(uniform_ratio, 5),
        "large_black_region_ratio": round(large_black_region_ratio, 5),
        "rgb_mean": [round(float(v), 3) for v in rgb_mean],
        "rgb_std": [round(float(v), 3) for v in rgb_std],
        "sample_size": [sample_width, sample_height],
    }


def analyze_frame_readiness(frame):
    """Classify likely loading/blank/skeleton frames from pixels without OCR."""
    return _analyze_readiness_sample(_readiness_sample(frame))


class FingerprintComparator:
    """Precompute reference statistics for low-overhead watcher verification."""

    def __init__(self, reference):
        self.reference = np.asarray(reference, dtype=np.float64).reshape(-1)
        if self.reference.size == 0:
            raise ValueError("fingerprint reference is empty")
        self.mean = float(self.reference.mean())
        self.centered = self.reference - self.mean
        self.variance = float(np.dot(self.centered, self.centered))

    def compare(self, current):
        values = np.asarray(current, dtype=np.float64).reshape(-1)
        if values.size != self.reference.size:
            raise ValueError("fingerprint shape mismatch")
        mean_b = float(values.mean())
        centered_b = values - mean_b
        variance_b = float(np.dot(centered_b, centered_b))
        if self.variance == 0.0 or variance_b == 0.0:
            corr = 1.0 if self.variance == 0.0 and variance_b == 0.0 and self.mean == mean_b else 0.0
        else:
            corr = float(np.dot(self.centered, centered_b) / math.sqrt(self.variance * variance_b))
        mae = float(np.abs(self.reference - values).mean())
        return {
            "mae": round(mae, 3),
            "correlation": round(corr, 5),
            "similarity": round(1.0 - mae / 255.0, 5),
        }


def fingerprint_stats(reference, current):
    return FingerprintComparator(reference).compare(current)


_EXPECTATION_MISSING = object()
_EXPECTATION_OPERATORS = frozenset((
    "$eq", "$ne", "$exists", "$in", "$contains",
    "$gt", "$gte", "$lt", "$lte",
))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_result_path(path):
    if not isinstance(path, str) or not path:
        raise AgentRequestError(
            "expectation paths must be non-empty strings",
            kind="invalid_expectation",
            details={"path": path, "reason": "invalid_path"},
            hint="Use a dot path relative to the step result, for example readiness.outcome.",
        )
    for part in path.split("."):
        if not part or part.startswith("$"):
            raise AgentRequestError(
                "expectation path contains an empty or reserved segment",
                kind="invalid_expectation",
                details={"path": path, "reason": "invalid_path"},
                hint="Use dot-separated object keys or non-negative list indexes.",
            )


def _validate_expectation(expectation):
    if not isinstance(expectation, dict) or not expectation:
        raise AgentRequestError(
            "expect must be a non-empty object of result paths",
            kind="invalid_expectation",
            details={"reason": "expectation_must_be_nonempty_object"},
            hint='Example: {"readiness.outcome":"ready"} or {"satisfied":{"$eq":true}}.',
        )
    for path, spec in expectation.items():
        _validate_result_path(path)
        if isinstance(spec, dict) and spec:
            if any(not isinstance(key, str) for key in spec):
                raise AgentRequestError(
                    "expectation operators must use string keys",
                    kind="invalid_expectation",
                    details={"path": path, "reason": "non_string_operator"},
                )
            operator_keys = [key for key in spec if key.startswith("$")]
            if operator_keys and len(operator_keys) != len(spec):
                raise AgentRequestError(
                    "an expectation object cannot mix operators and literal keys",
                    kind="invalid_expectation",
                    details={"path": path, "reason": "mixed_operator_and_literal_object"},
                    hint="Wrap literal object equality in {$eq: {...}}.",
                )
            for operator in operator_keys:
                if operator not in _EXPECTATION_OPERATORS:
                    raise AgentRequestError(
                        "unsupported expectation operator: %s" % operator,
                        kind="invalid_expectation",
                        details={
                            "path": path,
                            "operator": operator,
                            "supported_operators": sorted(_EXPECTATION_OPERATORS),
                        },
                        hint="Use an explicit operator or a shorthand literal equality value.",
                    )
                expected = spec[operator]
                if operator == "$exists" and not isinstance(expected, bool):
                    raise AgentRequestError(
                        "$exists expects a boolean",
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )
                if operator == "$in" and not isinstance(expected, list):
                    raise AgentRequestError(
                        "$in expects a list",
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )
                if operator in ("$gt", "$gte", "$lt", "$lte") and not _is_number(expected):
                    raise AgentRequestError(
                        "%s expects a number" % operator,
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )


def validate_batch_expectations(steps):
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or "expect" not in step:
            continue
        try:
            _validate_expectation(step.get("expect"))
        except AgentRequestError as error:
            error.details = dict(error.details)
            error.details["step_index"] = index
            raise


def _lookup_result_path(result, path):
    current = result
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return False, _EXPECTATION_MISSING
            current = current[part]
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return False, _EXPECTATION_MISSING
            current = current[index]
        else:
            return False, _EXPECTATION_MISSING
    return True, current


def _json_values_equal(first, second):
    if isinstance(first, bool) or isinstance(second, bool):
        return isinstance(first, bool) and isinstance(second, bool) and first == second
    if _is_number(first) or _is_number(second):
        return _is_number(first) and _is_number(second) and first == second
    if first is None or second is None:
        return first is None and second is None
    if isinstance(first, str) or isinstance(second, str):
        return isinstance(first, str) and isinstance(second, str) and first == second
    if isinstance(first, list) or isinstance(second, list):
        return (
            isinstance(first, list)
            and isinstance(second, list)
            and len(first) == len(second)
            and all(_json_values_equal(left, right) for left, right in zip(first, second))
        )
    if isinstance(first, dict) or isinstance(second, dict):
        return (
            isinstance(first, dict)
            and isinstance(second, dict)
            and set(first) == set(second)
            and all(_json_values_equal(first[key], second[key]) for key in first)
        )
    return type(first) is type(second) and first == second


def _json_subset_match(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _json_subset_match(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(_json_subset_match(left, right) for left, right in zip(actual, expected))
        )
    return _json_values_equal(actual, expected)


def _json_contains(actual, expected):
    if isinstance(actual, str):
        return isinstance(expected, str) and expected in actual
    if isinstance(actual, list):
        return any(_json_subset_match(item, expected) for item in actual)
    if isinstance(actual, dict):
        return isinstance(expected, dict) and _json_subset_match(actual, expected)
    return False


def _compact_verification_value(value):
    try:
        encoded = json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
    except (TypeError, ValueError):
        text = repr(value)
        return {
            "preview": text[:600],
            "truncated": len(text) > 600,
            "non_json": True,
        }
    if len(encoded) <= 600:
        return value
    return {
        "preview": encoded[:600],
        "truncated": True,
        "original_chars": len(encoded),
    }


def evaluate_expectations(result, expectation):
    checks = []
    for path, spec in expectation.items():
        exists, actual = _lookup_result_path(result, path)
        if isinstance(spec, dict) and spec and any(key.startswith("$") for key in spec):
            operators = spec
        else:
            operators = {"$eq": spec}
        for operator, expected in operators.items():
            passed = False
            reason = None
            if operator == "$exists":
                passed = exists is expected
                if not passed:
                    reason = "existence_mismatch"
            elif not exists:
                reason = "path_missing"
            elif operator == "$eq":
                passed = _json_values_equal(actual, expected)
                if not passed:
                    reason = "value_mismatch"
            elif operator == "$ne":
                passed = not _json_values_equal(actual, expected)
                if not passed:
                    reason = "values_equal"
            elif operator == "$in":
                passed = any(_json_values_equal(actual, item) for item in expected)
                if not passed:
                    reason = "value_not_in_expected_list"
            elif operator == "$contains":
                passed = _json_contains(actual, expected)
                if not passed:
                    reason = "value_not_contained"
            elif operator in ("$gt", "$gte", "$lt", "$lte"):
                passed = _is_number(actual) and not isinstance(actual, bool) and {
                    "$gt": actual > expected,
                    "$gte": actual >= expected,
                    "$lt": actual < expected,
                    "$lte": actual <= expected,
                }[operator]
                if not passed:
                    reason = "comparison_false_or_incompatible_type"
            checks.append({
                "path": path,
                "operator": operator,
                "expected": _compact_verification_value(expected),
                "actual": (
                    _compact_verification_value(actual)
                    if exists else {"missing": True}
                ),
                "passed": bool(passed),
                "reason": reason,
            })
    return checks, all(check["passed"] for check in checks)


def verify_step_result(result, expectation=_EXPECTATION_MISSING, semantic_failure=False):
    declared = expectation is not _EXPECTATION_MISSING
    checks = []
    expectations_passed = True
    if declared:
        checks, expectations_passed = evaluate_expectations(result, expectation)
    result_failed = not isinstance(result, dict) or result.get("ok") is False or semantic_failure
    if result_failed or (declared and not expectations_passed):
        status = "failed"
    elif declared:
        status = "confirmed"
    else:
        status = "unverified"
    verification = {
        "status": status,
        "declared": declared,
        "checks": checks,
    }
    if result_failed:
        verification["reason"] = "step_failed"
    return verification


def resolve_step_refs(value, variables):
    if isinstance(value, str) and value.startswith("$"):
        current = variables
        for part in value[1:].split("."):
            if isinstance(current, dict):
                current = current[part]
            elif isinstance(current, list):
                current = current[int(part)]
            else:
                raise KeyError("cannot resolve reference: %s" % value)
        return current
    if isinstance(value, list):
        return [resolve_step_refs(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: resolve_step_refs(item, variables) for key, item in value.items()}
    return value


class EventBus:
    def __init__(self, max_events=2000):
        self.events = collections.deque(maxlen=max_events)
        self.condition = threading.Condition()
        self.next_id = 1

    def publish(self, event):
        with self.condition:
            event = dict(event)
            event["event_id"] = self.next_id
            self.next_id += 1
            self.events.append(event)
            self.condition.notify_all()
            return event["event_id"]

    def read(self, since=0, timeout=0.0, limit=500):
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.condition:
            while True:
                selected = [dict(e) for e in self.events if int(e.get("event_id", 0)) > since]
                if selected or time.monotonic() >= deadline:
                    return selected[:max(1, int(limit))], self.next_id - 1
                self.condition.wait(max(0.02, deadline - time.monotonic()))


class DraftMonitor:
    """Resident UIA monitor for the latest unsent editable draft."""

    def __init__(self, daemon, config):
        self.daemon = daemon
        self.window_hwnd = int(config["window_hwnd"]) if config.get("window_hwnd") is not None else None
        self.window_title_contains = str(config.get("window_title_contains") or "").strip() or None
        if self.window_hwnd is None and self.window_title_contains is None:
            raise AgentRequestError(
                "draft monitor requires window_hwnd or window_title_contains",
                kind="window_matcher_required",
                hint="Provide the target chat window by stable handle or title.",
            )
        self.interval = float(config.get("interval", 0.10))
        if not math.isfinite(self.interval) or self.interval < 0.10 or self.interval > 10.0:
            raise ValueError("draft monitor interval must be between 0.10 and 10.0 seconds")
        self.idle_interval = float(config.get(
            "idle_interval",
            max(DEFAULT_DRAFT_IDLE_INTERVAL_S, self.interval),
        ))
        if (
            not math.isfinite(self.idle_interval)
            or self.idle_interval < self.interval
            or self.idle_interval > MAX_DRAFT_IDLE_INTERVAL_S
        ):
            raise ValueError(
                "draft monitor idle_interval must be between interval and %.1f seconds"
                % MAX_DRAFT_IDLE_INTERVAL_S
            )
        self.condition = threading.Condition()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="draft-monitor", daemon=True)
        self.revision = 0
        self.acknowledged_revision = 0
        self.current = None
        self.samples = 0
        self.last_error = None
        self.selection = {}
        self.resolved_hwnd = self.window_hwnd
        self.started_ms = now_ms()
        self.polling_mode = "active"
        self.current_interval = self.interval
        self._wake_generation = 0
        self._waiters = 0

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)

    def wake_for_activity(self):
        """Wake an idle poll sleep so active work gets the fast cadence immediately."""
        with self.condition:
            self._wake_generation += 1
            self.condition.notify_all()

    def _daemon_work_active(self):
        checker = getattr(self.daemon, "draft_monitor_should_poll_fast", None)
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            return False

    def _poll_policy(self):
        with self.condition:
            waiters = self._waiters
        if waiters > 0 or self.unacknowledged_draft() is not None or self._daemon_work_active():
            return "active", self.interval
        return "idle", self.idle_interval

    def _run(self):
        inspector = None
        previous_error = None
        while not self.stop_event.is_set():
            started = time.perf_counter()
            event = None
            error_text = None
            try:
                info = self.daemon.find_window_info(
                    title_contains=self.window_title_contains,
                    window_hwnd=self.window_hwnd,
                )
                resolved_hwnd = int(info["hwnd"])
                self.resolved_hwnd = resolved_hwnd
                if inspector is None:
                    inspector = BASE.UIAInspector()
                editable = inspector.editable_projection_for_hwnd(resolved_hwnd)
                if not editable:
                    raise RuntimeError("no visible non-password editable control found")

                # Chromium exposes the whole page as a large Document node.
                # Prefer actual Edit controls so a composer is not displaced by
                # the page/document value; fall back to Document only for apps
                # that expose no Edit control at all.
                edit_controls = [
                    item for item in editable
                    if int(item.get("control_type", 50004) or 0) == 50004
                ]
                candidates = edit_controls or [
                    item for item in editable
                    if int(item.get("control_type", 0) or 0) == 50030
                ]
                if not candidates:
                    raise RuntimeError("no usable visible edit control found")

                def area(item):
                    rect = item.get("rect") or [0, 0, 0, 0]
                    return max(0, rect[2] - rect[0]) * max(0, rect[3] - rect[1])

                window_rect = list(info.get("rect") or [0, 0, 0, 0])
                win_left, win_top, win_right, win_bottom = [int(v) for v in window_rect]
                win_width = max(1, win_right - win_left)
                win_height = max(1, win_bottom - win_top)

                def visible_area(item):
                    rect = item.get("rect") or [0, 0, 0, 0]
                    left = max(win_left, int(rect[0]))
                    top = max(win_top, int(rect[1]))
                    right = min(win_right, int(rect[2]))
                    bottom = min(win_bottom, int(rect[3]))
                    return max(0, right - left) * max(0, bottom - top)

                rows = []
                for item in candidates:
                    full_area = area(item)
                    shown_area = visible_area(item)
                    coverage = float(shown_area) / float(full_area) if full_area else 0.0
                    rows.append((item, shown_area, coverage))
                focused_rows = [row for row in rows if row[0].get("focused") and row[1] > 0]
                fully_visible = [row for row in rows if row[2] >= 0.85 and row[1] > 0]
                bottom_threshold = win_bottom - max(160.0, win_height * 0.20)
                bottom_rows = []
                for item, shown_area, _coverage in fully_visible:
                    rect = item.get("rect") or [0, 0, 0, 0]
                    if int(rect[3]) >= bottom_threshold and int(rect[2]) - int(rect[0]) >= 80:
                        bottom_rows.append((item, shown_area, _coverage))
                if focused_rows:
                    pool = focused_rows
                    selection_reason = "focused_edit"
                elif bottom_rows:
                    pool = bottom_rows
                    selection_reason = "bottom_docked_edit"
                elif fully_visible:
                    pool = fully_visible
                    selection_reason = "fully_visible_edit"
                else:
                    pool = rows
                    selection_reason = "largest_edit_fallback"
                selected, selected_visible_area, selected_coverage = max(pool, key=lambda row: row[1])
                self.selection = {
                    "reason": selection_reason,
                    "rect": list(selected.get("rect") or []),
                    "focused": bool(selected.get("focused", False)),
                    "visible_area": int(selected_visible_area),
                    "visible_coverage": round(float(selected_coverage), 4),
                    "candidate_count": len(rows),
                }
                raw_value = str(selected.get("value") or "")
                value = raw_value.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
                captured_ms = now_ms()
                with self.condition:
                    self.samples += 1
                    previous = self.current or {}
                    changed = self.current is None or value != previous.get("value")
                    if changed:
                        self.revision += 1
                        event = {
                            "type": "draft",
                            "window_hwnd": resolved_hwnd,
                            "revision": self.revision,
                            "priority": 1000,
                            "priority_class": "latest_unsent_draft",
                            "is_latest": True,
                            "is_unstable_draft": True,
                            "supersedes_previous": bool(self.current is not None),
                            "value": value,
                            "length": len(value),
                            "focused": bool(selected.get("focused", False)),
                            "rect": list(selected.get("rect") or []),
                            "center": list(selected.get("center") or []),
                            "truncated": bool(selected.get("value_truncated", False)),
                            "captured_ms": captured_ms,
                        }
                        self.current = dict(event)
                    else:
                        self.current = dict(previous)
                        self.current.update({
                            "focused": bool(selected.get("focused", False)),
                            "rect": list(selected.get("rect") or []),
                            "center": list(selected.get("center") or []),
                            "last_seen_ms": captured_ms,
                            "samples": self.samples,
                        })
                    self.last_error = None
                    self.condition.notify_all()
                previous_error = None
            except Exception as error:
                error_text = "%s: %s" % (type(error).__name__, error)
                with self.condition:
                    self.last_error = error_text
                    self.condition.notify_all()
                if error_text != previous_error:
                    self.daemon.events.publish({
                        "type": "draft_monitor_error",
                        "window_hwnd": self.window_hwnd,
                        "window_title_contains": self.window_title_contains,
                        "error": error_text,
                    })
                previous_error = error_text
                inspector = None
            if event is not None:
                self.daemon.events.publish(event)
            polling_mode, poll_interval = self._poll_policy()
            with self.condition:
                self.polling_mode = polling_mode
                self.current_interval = poll_interval
                wake_generation = self._wake_generation
                if self._waiters > 0:
                    self.condition.notify_all()
            delay = poll_interval - (time.perf_counter() - started)
            if delay > 0 and not self.stop_event.is_set():
                with self.condition:
                    if self._wake_generation == wake_generation:
                        self.condition.wait(delay)

    def wait_for_draft(self, after_revision, timeout):
        after_revision = int(after_revision)
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.condition:
            self._waiters += 1
            self._wake_generation += 1
            self.condition.notify_all()
            try:
                while True:
                    if self.current is not None and self.revision > after_revision:
                        return {
                            "satisfied": True,
                            "draft": dict(self.current),
                            "revision": self.revision,
                        }
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or self.stop_event.is_set():
                        return {
                            "satisfied": False,
                            "draft": dict(self.current) if self.current else None,
                            "revision": self.revision,
                        }
                    self.condition.wait(remaining)
            finally:
                self._waiters = max(0, self._waiters - 1)
                self.condition.notify_all()

    def acknowledge_current(self, revision=None):
        with self.condition:
            target = self.revision if revision is None else min(self.revision, int(revision))
            if target > self.acknowledged_revision:
                self.acknowledged_revision = target
            return self.acknowledged_revision

    def unacknowledged_draft(self):
        with self.condition:
            current = dict(self.current) if self.current else None
            if (
                current is not None
                and str(current.get("value") or "").strip()
                and self.revision > self.acknowledged_revision
            ):
                return current
            return None

    def status(self):
        with self.condition:
            current = dict(self.current) if self.current else None
            return {
                "enabled": True,
                "window_hwnd": self.window_hwnd,
                "resolved_hwnd": self.resolved_hwnd,
                "window_title_contains": self.window_title_contains,
                "interval": self.interval,
                "active_interval": self.interval,
                "idle_interval": self.idle_interval,
                "polling_mode": self.polling_mode,
                "current_interval": self.current_interval,
                "revision": self.revision,
                "acknowledged_revision": self.acknowledged_revision,
                "pending_intervention": bool(
                    current is not None
                    and str(current.get("value") or "").strip()
                    and self.revision > self.acknowledged_revision
                ),
                "current": current,
                "selection": dict(self.selection),
                "samples": self.samples,
                "last_error": self.last_error,
                "running": self.thread.is_alive(),
                "started_ms": self.started_ms,
            }


class RegionWatcher:
    def __init__(self, daemon, watch_id, params):
        self.daemon = daemon
        self.id = watch_id
        requested_region = parse_region(params.get("region"))
        if requested_region is None:
            raise AgentRequestError(
                "watch_start requires region",
                kind="missing_parameter",
                details={"parameter": "region"},
                hint="Provide [x,y,width,height]; coordinates are screen-absolute unless a window matcher is also supplied.",
            )
        self.window_title_contains = params.get("window_title_contains")
        self.window_hwnd = int(params["window_hwnd"]) if params.get("window_hwnd") is not None else None
        self.follow_window = bool(params.get("follow_window", True))
        self.window_relative_region = list(requested_region) if (self.window_hwnd is not None or self.window_title_contains) else None
        self.region = list(requested_region)
        self.tracked_hwnd = None
        self.target_window = None
        self.window_binding_revision = 0
        if self.window_hwnd is not None or self.window_title_contains:
            info = daemon.find_window_info(self.window_title_contains, window_hwnd=self.window_hwnd)
            self._apply_window_info(info, emit_rebind=False)
        self.grid = parse_grid(params.get("grid", [16, 10]))
        self.interval = max(0.03, float(params.get("interval", 0.1)))
        self.ttl_s = float(params.get("ttl_s", DEFAULT_WATCHER_TTL_S))
        if (
            not math.isfinite(self.ttl_s)
            or self.ttl_s < MIN_WATCHER_TTL_S
            or self.ttl_s > MAX_WATCHER_TTL_S
        ):
            raise ValueError(
                "watcher ttl_s must be between %.2f and %.0f seconds"
                % (MIN_WATCHER_TTL_S, MAX_WATCHER_TTL_S)
            )
        self.started_monotonic = time.monotonic()
        self.expires_monotonic = self.started_monotonic + self.ttl_s
        self.emit_every = max(0, int(params.get("emit_every", 1)))
        self.min_corr = float(params.get("min_corr", 0.45))
        self.max_mae = float(params.get("max_mae", 24.0))
        self.lock = threading.Condition()
        self.stop_event = threading.Event()
        self.thread = threading.Thread(target=self._run, name="watch-%s" % watch_id, daemon=True)
        self.seq = 0
        self.reference = None
        self._reference_array = None
        self._comparator = None
        self.reference_meta = None
        self.verify_enabled = False
        self.last = None
        self.last_match = None
        self.last_error = None
        self.fatal_error = None
        self.started_ms = now_ms()
        self.stopped_reason = None
        self._idle_cursor = None
        self._idle_foreground_hwnd = None
        self._idle_foreground_title = None

    def _apply_window_info(self, info, emit_rebind=True):
        left, top = int(info["rect"][0]), int(info["rect"][1])
        old_region = list(self.region)
        self.region = [
            left + self.window_relative_region[0],
            top + self.window_relative_region[1],
            self.window_relative_region[2],
            self.window_relative_region[3],
        ]
        self.tracked_hwnd = int(info["hwnd"])
        previous_target = self.target_window or {}
        matched_by = info.get("matched_by") or previous_target.get("matched_by")
        if not matched_by:
            matched_by = "window_hwnd" if self.window_hwnd is not None else "window_title_contains"
        self.target_window = {
            "hwnd": self.tracked_hwnd,
            "title": info.get("title", ""),
            "pid": int(info.get("pid", 0) or 0),
            "rect": list(info.get("rect") or []),
            "foreground": bool(info.get("foreground", False)),
            "matched_by": matched_by,
            "match_count": int(info.get("match_count", previous_target.get("match_count", 1)) or 1),
        }
        if old_region != self.region:
            if emit_rebind:
                self.window_binding_revision += 1
                self.daemon.events.publish({
                    "type": "watch_rebind",
                    "watch_id": self.id,
                    "target_hwnd": self.tracked_hwnd,
                    "old_region": old_region,
                    "new_region": list(self.region),
                    "revision": self.window_binding_revision,
                })

    def _refresh_tracked_window(self):
        if self.tracked_hwnd is None or not self.follow_window:
            return None
        available, reason = window_availability(self.tracked_hwnd)
        if not available:
            return {"reason": reason}
        try:
            info = BASE.describe_window(self.tracked_hwnd)
        except Exception as error:
            return {"reason": "window_describe_failed", "error": str(error)}
        rect = list(info.get("rect") or [])
        if len(rect) != 4 or rect[2] <= rect[0] or rect[3] <= rect[1]:
            return {"reason": "window_geometry_unavailable", "window": info}
        self._apply_window_info(info, emit_rebind=True)
        return None

    def _window_lost_error(self, unavailable):
        details = dict(unavailable)
        details["target_hwnd"] = self.tracked_hwnd
        details["target_window"] = self.target_window
        return AgentRequestError(
            "watched window is unavailable: %s" % unavailable.get("reason"),
            kind="watched_window_unavailable",
            details=details,
            hint="Refresh list_windows and start a new watcher after the target is visible.",
            retryable=True,
        )

    def start(self):
        self.thread.start()

    def stop(self, reason="manual"):
        with self.lock:
            if self.stopped_reason is None:
                self.stopped_reason = reason
        self.stop_event.set()
        with self.lock:
            self.lock.notify_all()
        if self.thread.is_alive():
            self.thread.join(timeout=1.5)
        with self.lock:
            self.lock.notify_all()

    def _run(self):
        try:
            self._run_loop()
        finally:
            remover = getattr(self.daemon, "_remove_watcher_if_current", None)
            if callable(remover):
                remover(self.id, self)

    def _expire(self):
        error = AgentRequestError(
            "watcher exceeded ttl_s=%.3f" % self.ttl_s,
            kind="watcher_expired",
            details={
                "watch_id": self.id,
                "ttl_s": self.ttl_s,
                "age_ms": int((time.monotonic() - self.started_monotonic) * 1000.0),
            },
            hint="Start a new watcher when verification is needed again, or request a larger ttl_s when starting it.",
            retryable=True,
        )
        serialized = serialize_error(error)
        with self.lock:
            self.fatal_error = serialized
            self.last_error = serialized["message"]
            self.stopped_reason = "ttl_expired"
            self.stop_event.set()
            self.lock.notify_all()
        self.daemon.events.publish({
            "type": "watch_expired",
            "watch_id": self.id,
            "ttl_s": self.ttl_s,
            "error": serialized,
        })

    def _run_loop(self):
        previous = None
        while not self.stop_event.is_set():
            started = time.perf_counter()
            if time.monotonic() >= self.expires_monotonic:
                self._expire()
                break
            try:
                unavailable = self._refresh_tracked_window()
                if unavailable:
                    lost_error = self._window_lost_error(unavailable)
                    serialized = serialize_error(lost_error)
                    with self.lock:
                        self.fatal_error = serialized
                        self.last_error = serialized["message"]
                        self.stopped_reason = "watched_window_unavailable"
                        self.stop_event.set()
                        self.lock.notify_all()
                    self.daemon.events.publish({
                        "type": "watch_error",
                        "watch_id": self.id,
                        "error": serialized,
                    })
                    break
                pixels = self.daemon.capture_fingerprint_array(self.region, self.grid)
                mean = float(pixels.mean())
                if previous is None or previous.shape != pixels.shape:
                    motion = 0.0
                else:
                    motion = float(
                        np.abs(pixels.astype(np.int16) - previous.astype(np.int16)).mean()
                    )
                previous = pixels
                cursor = BASE.cursor_position()
                foreground_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
                if self.daemon.is_idle_from_agent_input(0.18):
                    if foreground_hwnd == self._idle_foreground_hwnd and self._idle_foreground_title is not None:
                        foreground_title = self._idle_foreground_title
                    else:
                        foreground_title = BASE.window_title(foreground_hwnd) if foreground_hwnd else ""
                    current_cursor = (int(cursor[0]), int(cursor[1]))
                    if self._idle_cursor is not None and current_cursor != self._idle_cursor:
                        dx = current_cursor[0] - self._idle_cursor[0]
                        dy = current_cursor[1] - self._idle_cursor[1]
                        if abs(dx) + abs(dy) >= 2:
                            event = {
                                "type": "interference",
                                "kind": "idle_pointer_motion",
                                "watch_id": self.id,
                                "from": list(self._idle_cursor),
                                "to": list(current_cursor),
                                "delta": [dx, dy],
                                "foreground_title": foreground_title,
                            }
                            self.daemon.events.publish(self.daemon.decorate_idle_interference_event(event))
                    if self._idle_foreground_hwnd is not None and foreground_hwnd != self._idle_foreground_hwnd:
                        event = {
                            "type": "interference",
                            "kind": "idle_foreground_change",
                            "watch_id": self.id,
                            "from_title": self._idle_foreground_title,
                            "to_title": foreground_title,
                            "to_hwnd": foreground_hwnd,
                        }
                        self.daemon.events.publish(self.daemon.decorate_idle_interference_event(event))
                    self._idle_cursor = current_cursor
                    self._idle_foreground_hwnd = foreground_hwnd
                    self._idle_foreground_title = foreground_title
                else:
                    # Reset baseline after agent input so our own motion is never classified as external.
                    foreground_title = BASE.window_title(foreground_hwnd) if foreground_hwnd else ""
                    self._idle_cursor = (int(cursor[0]), int(cursor[1]))
                    self._idle_foreground_hwnd = foreground_hwnd
                    self._idle_foreground_title = foreground_title
                event = None
                iteration_error = None
                with self.lock:
                    self.seq += 1
                    seq = self.seq
                    result = None
                    matched = None
                    if self.verify_enabled and self._comparator is not None:
                        if self._reference_array is not None and len(self._reference_array) == len(pixels):
                            result = self._comparator.compare(pixels)
                            matched = result["correlation"] >= self.min_corr and result["mae"] <= self.max_mae
                        else:
                            iteration_error = "fingerprint shape mismatch"
                    self.last_match = matched
                    self.last = {
                        "id": self.id,
                        "seq": seq,
                        "t_ms": now_ms(),
                        "region": list(self.region),
                        "grid": list(self.grid),
                        "mean": round(mean, 3),
                        "motion": round(motion, 3),
                        "position": [int(cursor[0]), int(cursor[1])],
                        "verify_enabled": self.verify_enabled,
                        "reference": self.reference_meta,
                        "metrics": result,
                        "match": matched,
                    }
                    changed = matched != getattr(self, "_last_emitted_match", None) and matched is not None
                    self._last_emitted_match = matched
                    should_emit = self.emit_every > 0 and (seq % self.emit_every == 0 or changed)
                    if should_emit:
                        event = {
                            "type": "watch",
                            "watch_id": self.id,
                            "seq": seq,
                            "t_ms": now_ms(),
                            "mean": round(mean, 3),
                            "motion": round(motion, 3),
                            "position": [int(cursor[0]), int(cursor[1])],
                        }
                        if self.tracked_hwnd is not None:
                            event["target_hwnd"] = self.tracked_hwnd
                        if result is not None:
                            event.update({
                                "mae": result["mae"],
                                "correlation": result["correlation"],
                                "similarity": result["similarity"],
                                "match": bool(matched),
                            })
                    self.lock.notify_all()
                if event is not None:
                    self.daemon.publish_watch_event(event)
                self.last_error = iteration_error
            except Exception as error:
                error_text = "%s: %s" % (type(error).__name__, error)
                changed = error_text != self.last_error
                self.last_error = error_text
                if changed:
                    self.daemon.events.publish({
                        "type": "watch_error",
                        "watch_id": self.id,
                        "error": serialize_error(error),
                    })
            delay = self.interval - (time.perf_counter() - started)
            remaining_ttl = max(0.0, self.expires_monotonic - time.monotonic())
            delay = min(delay, remaining_ttl)
            if delay > 0:
                self.stop_event.wait(delay)

    def set_reference(self):
        unavailable = self._refresh_tracked_window()
        if unavailable:
            raise self._window_lost_error(unavailable)
        deadline = time.monotonic() + 2.0
        with self.lock:
            while self.last is None and time.monotonic() < deadline:
                self.lock.wait(0.05)
            if self.last is None:
                raise RuntimeError("watcher has not captured a frame yet")
            region = list(self.region)
            grid = list(self.grid)
        # Capture outside the watcher lock so status/wait calls stay responsive.
        pixels = self.daemon.capture_fingerprint_array(region, grid)
        comparator = FingerprintComparator(pixels)
        with self.lock:
            self._reference_array = pixels
            self._comparator = comparator
            self.reference = pixels.tolist()
            self.reference_meta = {
                "seq": self.seq,
                "t_ms": now_ms(),
                "position": list(self.last["position"]),
                "mean": round(float(pixels.mean()), 3),
                "region": region,
                "grid": grid,
            }
            return dict(self.reference_meta)

    def configure_verify(self, enabled, min_corr=None, max_mae=None, emit_every=None):
        with self.lock:
            if enabled and self.reference is None:
                raise AgentRequestError(
                    "watch_reference is required before enabling verification",
                    kind="watch_reference_required",
                    hint="Call watch_reference with this watcher id first, then enable watch_verify.",
                )
            self.verify_enabled = bool(enabled)
            if min_corr is not None:
                self.min_corr = float(min_corr)
            if max_mae is not None:
                self.max_mae = float(max_mae)
            if emit_every is not None:
                self.emit_every = max(0, int(emit_every))
            self._last_emitted_match = None
            return {
                "watch_id": self.id,
                "verify_enabled": self.verify_enabled,
                "min_corr": self.min_corr,
                "max_mae": self.max_mae,
                "emit_every": self.emit_every,
            }

    def _status_unlocked(self):
        return {
            "id": self.id,
            "coordinate_space": "screen_px",
            "region": list(self.region),
            "window_relative_region": list(self.window_relative_region) if self.window_relative_region else None,
            "follow_window": self.follow_window,
            "target_window": dict(self.target_window) if self.target_window else None,
            "window_binding_revision": self.window_binding_revision,
            "grid": list(self.grid),
            "interval": self.interval,
            "ttl_s": self.ttl_s,
            "age_ms": max(0, int((time.monotonic() - self.started_monotonic) * 1000.0)),
            "remaining_ms": max(0, int((self.expires_monotonic - time.monotonic()) * 1000.0)),
            "emit_every": self.emit_every,
            "verify_enabled": self.verify_enabled,
            "min_corr": self.min_corr,
            "max_mae": self.max_mae,
            "reference": self.reference_meta,
            "last": self.last,
            "last_error": self.last_error,
            "fatal_error": self.fatal_error,
            "running": self.thread.is_alive(),
            "stopped_reason": self.stopped_reason,
        }

    def status(self):
        with self.lock:
            return self._status_unlocked()

    @staticmethod
    def _condition_satisfied(state, condition, threshold):
        if state is None:
            return False
        if condition == "match":
            return state.get("match") is True
        if condition == "mismatch":
            return state.get("match") is False
        if condition == "motion_gt":
            return state.get("motion", 0.0) > float(threshold if threshold is not None else 1.0)
        if condition == "mean_gt":
            return state.get("mean", 0.0) > float(threshold if threshold is not None else 100.0)
        if condition == "mean_lt":
            return state.get("mean", 255.0) < float(threshold if threshold is not None else 100.0)
        return False

    def wait_for_condition(self, condition, threshold, timeout, interrupt_check=None):
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.lock:
            while True:
                if interrupt_check is not None:
                    interrupt_check()
                fatal = self.fatal_error if (self.fatal_error and self.stop_event.is_set()) else None
                satisfied = self._condition_satisfied(self.last, condition, threshold)
                remaining = deadline - time.monotonic()
                if satisfied or fatal is not None or remaining <= 0:
                    return {
                        "satisfied": bool(satisfied),
                        "fatal_error": fatal,
                        "watcher": self._status_unlocked(),
                    }
                self.lock.wait(min(remaining, 0.05))


class AgentDaemon:
    def __init__(self, host, port, runtime_dir):
        self.host = host
        self.port = int(port)
        self.runtime_dir = Path(runtime_dir)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        self.started_at = time.time()
        self.stop_event = threading.Event()
        self.events = EventBus()
        self.camera = None
        self.last_frame = None
        self.camera_lock = threading.RLock()
        self.jobs_lock = threading.RLock()
        self.jobs = {}
        self.next_job_id = 1
        self.jobs_evicted = 0
        self.action_lock = threading.Lock()
        self._execution_context = threading.local()
        self.watchers_lock = threading.RLock()
        self.watchers = {}
        self.next_watch_id = 1
        self.watchers_auto_removed = 0
        self.server = None
        self.input_state_lock = threading.RLock()
        self.input_active_count = 0
        self.request_active_count = 0
        self.visual_background_keepalive_count = 0
        self.last_agent_input_end = 0.0
        self.window_policy_lock = threading.RLock()
        self.bound_window = None
        self.stage_lock = threading.RLock()
        self.stage_config = {
            "agent_size": [610, 750],
            "agent_anchor": "bottom_left",
            "agent_margins": [0, 0],
            "agent_position": [0, 630],
        }
        self._stage_target_attempted = False
        self.stage_mode = None
        self.stage_resume_cursor = None
        self.stage_cursor_at_agent = False
        self.context_lock = threading.RLock()
        self.context_config = {
            "enabled": True,
            "max_width": 640,
            "quality": 35,
            "grid": [96, 54],
            "change_threshold": 18.0,
            "idle_throttle_s": 0.8,
        }
        self.next_context_id = 1
        self.context_records = collections.OrderedDict()
        self.last_action_context = None
        self.last_idle_context_monotonic = 0.0
        self.observation_lock = threading.RLock()
        self.observation_baselines = collections.OrderedDict()
        self.draft_monitor_lock = threading.RLock()
        self.draft_monitor = None
        self.draft_monitor_config = {}
        self.draft_monitor_path = self.runtime_dir / "draft_monitor.json"
        self.draft_monitor_restore_error = None
        self.visual_lock = threading.RLock()
        self.visual_world = None
        self.visual_config = {}
        self.visual_world_owner = None
        self.visual_autopilot_bound_hwnd = None
        self.visual_skill_manager = VisualSkillManager(
            world_provider=lambda: self.visual_world,
            action_call=lambda params, auto_stage=True: self.action(
                params, _rpc_auto_stage=bool(auto_stage)
            ),
            wait_job=self.wait_job,
            enter_stage=lambda params: self.execution_stage(params),
            exit_stage=lambda params: self.thinking_stage(params),
            draft_check=self._draft_check,
            publish=self.events.publish,
            runtime_path=self.runtime_dir / "visual_skills.json",
            serialize_error=serialize_error,
        )
        self.visual_reflex_manager = VisualReflexManager(
            world_provider=lambda: self.visual_world,
            skill_manager_provider=lambda: self.visual_skill_manager,
            publish=self.events.publish,
            runtime_path=self.runtime_dir / "visual_reflexes.json",
        )
        self.visual_map_store = VisualMapStore(self.runtime_dir / "visual_maps.json")
        self.workspace_follower_lock = threading.RLock()
        self.workspace_follower = None
        self.workspace_follower_config = {}
        self.workspace_follower_path = (
            self.runtime_dir / "workspace_follower.json"
        )
        self.workspace_follower_restore_error = None
        self.visual_autopilot_lock = threading.RLock()
        self.visual_autopilot_config = {}
        self.visual_autopilot_path = self.runtime_dir / "visual_autopilot.json"
        self.visual_autopilot_last_error = None
        self._restore_visual_autopilot()
        self._restore_draft_monitor()
        self._restore_workspace_follower()

    def _persist_draft_monitor_config(self):
        with self.draft_monitor_lock:
            config = dict(self.draft_monitor_config)
        temporary = self.draft_monitor_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.draft_monitor_path))

    @staticmethod
    def _normalize_draft_monitor_config(config):
        normalized = dict(config)
        interval = float(normalized.get("interval", 0.10))
        normalized["interval"] = interval
        normalized["idle_interval"] = float(normalized.get(
            "idle_interval",
            max(DEFAULT_DRAFT_IDLE_INTERVAL_S, interval),
        ))
        return normalized

    def _stop_draft_monitor_locked(self):
        monitor = self.draft_monitor
        self.draft_monitor = None
        if monitor is not None:
            monitor.stop()

    @staticmethod
    def _normalize_workspace_follower_config(config):
        normalized = dict(config)
        normalized["enabled"] = bool(normalized.get("enabled", True))
        if normalized.get("agent_hwnd") is not None:
            normalized["agent_hwnd"] = int(normalized["agent_hwnd"])
            if normalized["agent_hwnd"] <= 0:
                raise ValueError("agent_hwnd must be a positive window handle")
        title = str(normalized.get("agent_title_contains") or "").strip()
        normalized["agent_title_contains"] = title or None
        normalized["interval"] = float(normalized.get("interval", 0.25))
        if (
            not math.isfinite(normalized["interval"])
            or normalized["interval"] < 0.10
            or normalized["interval"] > 5.0
        ):
            raise ValueError("workspace follower interval must be 0.10..5.0 seconds")
        normalized["stable_polls"] = int(normalized.get("stable_polls", 2))
        if normalized["stable_polls"] < 1 or normalized["stable_polls"] > 10:
            raise ValueError("workspace follower stable_polls must be 1..10")
        normalized["right_edge_tolerance"] = int(
            normalized.get("right_edge_tolerance", 40)
        )
        if (
            normalized["right_edge_tolerance"] < 4
            or normalized["right_edge_tolerance"] > 80
        ):
            raise ValueError(
                "workspace follower right_edge_tolerance must be 4..80"
            )
        return normalized

    def _persist_workspace_follower_config(self):
        with self.workspace_follower_lock:
            config = dict(self.workspace_follower_config)
        temporary = self.workspace_follower_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(config, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.workspace_follower_path))

    def _stop_workspace_follower_locked(self):
        follower = self.workspace_follower
        self.workspace_follower = None
        if follower is not None:
            follower.stop()

    def _restore_workspace_follower(self):
        if not self.workspace_follower_path.exists():
            return
        try:
            config = json.loads(
                self.workspace_follower_path.read_text(encoding="utf-8")
            )
            config = self._normalize_workspace_follower_config(config)
            self.workspace_follower_config = dict(config)
            if config.get("enabled"):
                if (
                    config.get("agent_hwnd") is None
                    and not config.get("agent_title_contains")
                ):
                    raise ValueError(
                        "workspace follower requires agent_hwnd or agent_title_contains"
                    )
                follower = WorkspaceFollower(self, config)
                self.workspace_follower = follower
                follower.start()
        except Exception as error:
            self.workspace_follower_restore_error = "%s: %s" % (
                type(error).__name__, error
            )

    def configure_workspace_follower(self, params):
        params = params or {}
        with self.workspace_follower_lock:
            existing = dict(self.workspace_follower_config)
            enabled = bool(params.get("enabled", True))
            if not enabled:
                self._stop_workspace_follower_locked()
                existing["enabled"] = False
                self.workspace_follower_config = existing
                self._persist_workspace_follower_config()
                with self.stage_lock:
                    self.stage_config["follow_right_half"] = False
                return {
                    "ok": True,
                    "workspace_follower": self.workspace_follower_status(),
                }
            config = {
                "enabled": True,
                "agent_hwnd": existing.get("agent_hwnd"),
                "agent_title_contains": existing.get("agent_title_contains"),
                "interval": existing.get("interval", 0.25),
                "stable_polls": existing.get("stable_polls", 2),
                "right_edge_tolerance": existing.get("right_edge_tolerance", 40),
            }
            for key in (
                "agent_hwnd",
                "agent_title_contains",
                "interval",
                "stable_polls",
                "right_edge_tolerance",
            ):
                if key in params:
                    config[key] = params[key]
            config = self._normalize_workspace_follower_config(config)
            if (
                config.get("agent_hwnd") is None
                and not config.get("agent_title_contains")
            ):
                raise AgentRequestError(
                    "workspace follower requires agent_hwnd or agent_title_contains",
                    kind="window_matcher_required",
                    hint="Pass agent_hwnd (preferred) or a unique agent_title_contains.",
                )
            self._stop_workspace_follower_locked()
            follower = WorkspaceFollower(self, config)
            self.workspace_follower_config = config
            self.workspace_follower = follower
            self.workspace_follower_restore_error = None
            with self.stage_lock:
                if config.get("agent_hwnd") is not None:
                    self.stage_config["agent_hwnd"] = int(config["agent_hwnd"])
                if config.get("agent_title_contains"):
                    self.stage_config["agent_title_contains"] = config[
                        "agent_title_contains"
                    ]
                self.stage_config["follow_right_half"] = True
            follower.start()
            self._persist_workspace_follower_config()
            return {
                "ok": True,
                "workspace_follower": self.workspace_follower_status(),
            }

    def workspace_follower_status(self):
        with self.workspace_follower_lock:
            follower = self.workspace_follower
            config = dict(self.workspace_follower_config)
        if follower is None:
            return {
                "enabled": bool(config.get("enabled", False)),
                "running": False,
                "config": config,
                "restore_error": self.workspace_follower_restore_error,
            }
        status = follower.status()
        status["restore_error"] = self.workspace_follower_restore_error
        return status

    @staticmethod
    def _normalize_visual_autopilot_config(config):
        normalized = dict(DEFAULT_VISUAL_AUTOPILOT_CONFIG)
        source = dict(config or {})
        unknown = set(source) - set(normalized)
        if unknown:
            raise ValueError("unknown visual autopilot settings: %s" % ", ".join(sorted(unknown)))
        normalized.update(source)
        for key in ("enabled", "pause_fullscreen", "include_in_snapshot"):
            if not isinstance(normalized[key], bool):
                raise ValueError("%s must be boolean" % key)
        interval = float(normalized["interval_s"])
        idle = float(normalized["idle_interval_s"])
        if not math.isfinite(interval) or interval < 0.20 or interval > 5.0:
            raise ValueError("visual autopilot interval_s must be 0.20..5.0")
        if not math.isfinite(idle) or idle < interval or idle > 30.0:
            raise ValueError("visual autopilot idle_interval_s must be interval_s..30.0")
        analysis_width = int(normalized["analysis_width"])
        if analysis_width < 64 or analysis_width > 960:
            raise ValueError("visual autopilot analysis_width must be 64..960")
        stable_ms = float(normalized["stable_ms"])
        if not math.isfinite(stable_ms) or stable_ms < 0 or stable_ms > 3600000:
            raise ValueError("visual autopilot stable_ms must be 0..3600000")
        history = int(normalized["history"])
        if history < 1 or history > 2000:
            raise ValueError("visual autopilot history must be 1..2000")
        max_regions = int(normalized["max_regions"])
        if max_regions < 1 or max_regions > 48:
            raise ValueError("visual autopilot max_regions must be 1..48")
        max_watchers = int(normalized["max_watchers"])
        if max_watchers < 1 or max_watchers > 32:
            raise ValueError("visual autopilot max_watchers must be 1..32")
        return {
            "enabled": normalized["enabled"],
            "interval_s": interval,
            "idle_interval_s": idle,
            "analysis_width": analysis_width,
            "stable_ms": stable_ms,
            "history": history,
            "max_regions": max_regions,
            "max_watchers": max_watchers,
            "pause_fullscreen": normalized["pause_fullscreen"],
            "include_in_snapshot": normalized["include_in_snapshot"],
        }

    def _persist_visual_autopilot_config(self):
        with self.visual_autopilot_lock:
            config = dict(self.visual_autopilot_config)
        temporary = self.visual_autopilot_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(str(temporary), str(self.visual_autopilot_path))

    def _restore_visual_autopilot(self):
        config = dict(DEFAULT_VISUAL_AUTOPILOT_CONFIG)
        if self.visual_autopilot_path.exists():
            try:
                stored = json.loads(self.visual_autopilot_path.read_text(encoding="utf-8"))
                config = self._normalize_visual_autopilot_config(stored)
            except Exception as error:
                self.visual_autopilot_last_error = "%s: %s" % (
                    type(error).__name__, error
                )
                config = dict(DEFAULT_VISUAL_AUTOPILOT_CONFIG)
        self.visual_autopilot_config = config

    def _release_autopilot_world(self, reason):
        with self.visual_autopilot_lock:
            with self.visual_lock:
                owned = self.visual_world_owner == "autopilot" and self.visual_world is not None
                target = self.visual_autopilot_bound_hwnd
            if not owned:
                return False
            self.visual_reflex_manager.unbind_world()
            self.visual_skill_manager.stop()
            self._stop_visual_world()
            self.events.publish({
                "type": "visual_autopilot",
                "state": "released",
                "reason": reason,
                "target_hwnd": target,
            })
            return True

    def _autopilot_bind_target(self, target_hwnd):
        target_hwnd = int(target_hwnd)
        if target_hwnd <= 0:
            return False
        with self.visual_autopilot_lock:
            config = dict(self.visual_autopilot_config)
            if not config.get("enabled"):
                return False
            with self.visual_lock:
                if self.visual_world_owner == "manual":
                    return False
                if (
                    self.visual_world_owner == "autopilot"
                    and self.visual_autopilot_bound_hwnd == target_hwnd
                    and self.visual_world is not None
                    and self.visual_world.status().get("running")
                ):
                    return False
            self._release_autopilot_world("target_changed")
            self.visual_reflex_manager.unbind_world()
            self.visual_skill_manager.stop()
            self._stop_visual_world()
            world_config = {
                "window_hwnd": target_hwnd,
                "interval_s": config["interval_s"],
                "idle_interval_s": config["idle_interval_s"],
                "analysis_width": config["analysis_width"],
                "stable_ms": config["stable_ms"],
                "history": config["history"],
                "max_regions": config["max_regions"],
                "max_watchers": config["max_watchers"],
            }
            world = self._create_visual_world(world_config)
            with self.visual_lock:
                self.visual_config = dict(world_config)
                self.visual_world = world
                self.visual_world_owner = "autopilot"
                self.visual_autopilot_bound_hwnd = target_hwnd
            status = world.start()
            self.visual_reflex_manager.bind_world(world)
            self.visual_autopilot_last_error = None
            self.events.publish({
                "type": "visual_autopilot",
                "state": "started",
                "target_hwnd": target_hwnd,
                "status": status,
                "config": dict(config),
            })
            return True

    def on_workspace_follow_result(self, result):
        with self.visual_autopilot_lock:
            config = dict(self.visual_autopilot_config)
        if not config.get("enabled"):
            return
        mode = result.get("mode")
        status = result.get("status")
        target_hwnd = result.get("target_hwnd")
        if status != "applied":
            if config.get("pause_fullscreen"):
                self._release_autopilot_world("workspace_%s" % status)
            return
        if mode == "split" and target_hwnd:
            try:
                self._autopilot_bind_target(int(target_hwnd))
            except Exception as error:
                self.visual_autopilot_last_error = "%s: %s" % (
                    type(error).__name__, error
                )
            return
        if config.get("pause_fullscreen"):
            self._release_autopilot_world("fullscreen_overlay")

    def configure_visual_autopilot(self, params):
        params = params or {}
        with self.visual_autopilot_lock:
            merged = dict(self.visual_autopilot_config)
            for key in DEFAULT_VISUAL_AUTOPILOT_CONFIG:
                if key in params:
                    merged[key] = params[key]
            config = self._normalize_visual_autopilot_config(merged)
            self.visual_autopilot_config = config
            self._persist_visual_autopilot_config()
            if not config["enabled"]:
                self._release_autopilot_world("disabled")
            else:
                follower = self.workspace_follower_status()
                if (
                    follower.get("enabled")
                    and follower.get("last_result", {}).get("mode") == "split"
                    and follower.get("current_target_hwnd")
                ):
                    self._autopilot_bind_target(follower["current_target_hwnd"])
            return {"ok": True, "visual_autopilot": self.visual_autopilot_status()}

    def visual_autopilot_status(self):
        with self.visual_autopilot_lock:
            config = dict(self.visual_autopilot_config)
        with self.visual_lock:
            owner = self.visual_world_owner
            target = self.visual_autopilot_bound_hwnd
            world = self.visual_world
        return {
            "enabled": bool(config.get("enabled", False)),
            "config": config,
            "owner": owner,
            "bound_target_hwnd": target,
            "world_running": bool(world is not None and world.status().get("running")),
            "last_error": self.visual_autopilot_last_error,
        }

    def _ensure_visual_autopilot_target(self, target_hwnd):
        if target_hwnd is None:
            return
        with self.visual_autopilot_lock:
            enabled = bool(self.visual_autopilot_config.get("enabled"))
        if enabled:
            try:
                self._autopilot_bind_target(int(target_hwnd))
            except Exception as error:
                self.visual_autopilot_last_error = "%s: %s" % (
                    type(error).__name__, error
                )

    def _visual_context_summary(self, window_hwnd=None):
        with self.visual_lock:
            world = self.visual_world
            config = dict(self.visual_config)
            owner = self.visual_world_owner
        if world is None or not world.status().get("running"):
            return None
        if window_hwnd is not None and config.get("window_hwnd") is not None:
            if int(config["window_hwnd"]) != int(window_hwnd):
                return None
        with self.visual_autopilot_lock:
            autopilot = dict(self.visual_autopilot_config)
        if owner == "autopilot" and not autopilot.get("include_in_snapshot", True):
            return None
        try:
            focus = world.focus(max_regions=4)
        except Exception:
            return None
        scene = getattr(world, "current_scene", None) or {}
        if not scene:
            return None
        captured_ms = scene.get("captured_ms")
        age_ms = None
        if captured_ms is not None:
            age_ms = max(0.0, round(time.time() * 1000.0 - float(captured_ms), 1))
        compact_focus = []
        for item in focus.get("focus_regions") or []:
            annotation = item.get("annotation") or {}
            compact_focus.append({
                "id": item.get("id"),
                "bbox_norm": item.get("bbox_norm"),
                "label": annotation.get("label"),
                "annotation_stale": annotation.get("stale"),
                "reasons": item.get("reasons") or [],
                "priority_score": item.get("priority_score"),
            })
        interval_ms = float(config.get("interval_s", 0.35)) * 1000.0
        stale = bool(age_ms is not None and age_ms > max(1500.0, interval_ms * 4.0))
        return {
            "owner": owner,
            "scene_rev": scene.get("rev"),
            "captured_ms": captured_ms,
            "scene_age_ms": age_ms,
            "stale": stale,
            "stable": scene.get("stable"),
            "stable_for_ms": scene.get("stable_for_ms"),
            "motion_score": (scene.get("motion") or {}).get("score"),
            "change_count": len(scene.get("changes") or []),
            "annotation_count": len(scene.get("annotations") or []),
            "focus": compact_focus,
            "history_frames": len(getattr(world, "scenes", {}) or {}),
            "active_skill": bool(self.visual_skill_manager.status().get("active")),
            "armed_reflexes": int(self.visual_reflex_manager.list().get("armed", 0)),
            "has_image": False,
            "source_image": "none",
            "memory_only": True,
        }

    def _restore_draft_monitor(self):
        if not self.draft_monitor_path.exists():
            return
        try:
            config = json.loads(self.draft_monitor_path.read_text(encoding="utf-8"))
            if not isinstance(config, dict):
                raise ValueError("draft monitor config must be an object")
            config = self._normalize_draft_monitor_config(config)
            self.draft_monitor_config = dict(config)
            if config.get("enabled", False):
                monitor = DraftMonitor(self, config)
                self.draft_monitor = monitor
                monitor.start()
        except Exception as error:
            self.draft_monitor_restore_error = "%s: %s" % (type(error).__name__, error)

    def configure_draft_monitor(self, params):
        with self.draft_monitor_lock:
            enabled = bool(params.get("enabled", True))
            existing = dict(self.draft_monitor_config)
            if not enabled:
                self._stop_draft_monitor_locked()
                existing["enabled"] = False
                self.draft_monitor_config = existing
                self._persist_draft_monitor_config()
                return {"ok": True, "draft_monitor": self._draft_monitor_status()}

            config = {
                "enabled": True,
                "window_hwnd": existing.get("window_hwnd"),
                "window_title_contains": existing.get("window_title_contains"),
                "interval": existing.get("interval", 0.10),
                "idle_interval": existing.get(
                    "idle_interval",
                    max(DEFAULT_DRAFT_IDLE_INTERVAL_S, float(existing.get("interval", 0.10))),
                ),
            }
            if "window_hwnd" in params:
                config["window_hwnd"] = int(params["window_hwnd"]) if params["window_hwnd"] is not None else None
            if "window_title_contains" in params:
                title = str(params["window_title_contains"] or "").strip()
                config["window_title_contains"] = title or None
            if "interval" in params:
                config["interval"] = float(params["interval"])
                if "idle_interval" not in params:
                    config["idle_interval"] = max(
                        float(config["interval"]),
                        float(config["idle_interval"]),
                    )
            if "idle_interval" in params:
                config["idle_interval"] = float(params["idle_interval"])
            config = self._normalize_draft_monitor_config(config)
            if config["window_hwnd"] is None and not config["window_title_contains"]:
                raise AgentRequestError(
                    "configure_draft_monitor requires window_hwnd or window_title_contains",
                    kind="window_matcher_required",
                    hint="Use window_title_contains for a persistent chat identity, or a stable window_hwnd.",
                )
            self._stop_draft_monitor_locked()
            monitor = DraftMonitor(self, config)
            self.draft_monitor_config = config
            self.draft_monitor = monitor
            monitor.start()
            self.draft_monitor_restore_error = None
            self._persist_draft_monitor_config()
            return {"ok": True, "draft_monitor": self._draft_monitor_status()}

    def _draft_monitor_status(self):
        with self.draft_monitor_lock:
            monitor = self.draft_monitor
            config = dict(self.draft_monitor_config)
        if monitor is None:
            return {
                "enabled": bool(config.get("enabled", False)),
                "running": False,
                "config": config,
                "restore_error": self.draft_monitor_restore_error,
            }
        status = monitor.status()
        status["config"] = config
        status["restore_error"] = self.draft_monitor_restore_error
        return status

    def _pending_draft(self):
        lock = getattr(self, "draft_monitor_lock", None)
        if lock is None:
            return None
        with lock:
            monitor = getattr(self, "draft_monitor", None)
        if monitor is None:
            return None
        checker = getattr(monitor, "unacknowledged_draft", None)
        if not callable(checker):
            return None
        return checker()

    def _raise_if_draft_pending(self, checkpoint):
        draft = self._pending_draft()
        if draft is None:
            return
        try:
            position = BASE.cursor_position()
        except Exception:
            position = None
        raise DraftInterventionError(draft, checkpoint, position=position)

    def _draft_check(self, checkpoint):
        return lambda: self._raise_if_draft_pending(checkpoint)

    def draft_status(self, params=None):
        return {"ok": True, "draft_monitor": self._draft_monitor_status()}

    def acknowledge_draft(self, params):
        """Explicitly acknowledge one observed draft revision without racing a newer one."""
        if "revision" not in params:
            raise AgentRequestError(
                "acknowledge_draft requires the observed revision",
                kind="missing_parameter",
                details={"parameter": "revision"},
                hint=(
                    "Inspect draft_status, incorporate that exact draft revision, then "
                    "pass revision to acknowledge_draft."
                ),
            )
        try:
            revision = int(params["revision"])
        except (TypeError, ValueError):
            raise AgentRequestError(
                "draft revision must be a non-negative integer",
                kind="invalid_draft_revision",
            )
        with self.draft_monitor_lock:
            monitor = self.draft_monitor
        if monitor is None:
            raise AgentRequestError(
                "draft monitor is not enabled",
                kind="draft_monitor_not_configured",
                hint="Call configure_draft_monitor before acknowledging a draft.",
            )
        current_revision = int(monitor.status().get("revision", 0))
        if revision < 0 or revision > current_revision:
            raise AgentRequestError(
                "draft revision does not exist",
                kind="invalid_draft_revision",
                details={
                    "requested_revision": revision,
                    "current_revision": current_revision,
                },
                hint="Refresh draft_status and acknowledge only the revision you actually observed.",
            )
        acknowledged = monitor.acknowledge_current(revision)
        return {
            "ok": True,
            "acknowledged_revision": int(acknowledged),
            "current_revision": current_revision,
            "draft_monitor": self._draft_monitor_status(),
        }

    def wait_draft(self, params):
        with self.draft_monitor_lock:
            monitor = self.draft_monitor
        if monitor is None:
            raise AgentRequestError(
                "draft monitor is not enabled",
                kind="draft_monitor_not_configured",
                hint="Call configure_draft_monitor with window_title_contains or window_hwnd first.",
            )
        after_revision = params.get("after_revision", -1)
        timeout = min(60.0, max(0.0, float(params.get("timeout", 10.0))))
        outcome = monitor.wait_for_draft(int(after_revision), timeout)
        return {"ok": True, **outcome}

    def configure_context(self, params):
        with self.context_lock:
            config = dict(self.context_config)
            if "enabled" in params:
                config["enabled"] = bool(params["enabled"])
            if "max_width" in params:
                value = int(params["max_width"])
                if value < 160 or value > 2560:
                    raise ValueError("context max_width must be 160..2560")
                config["max_width"] = value
            if "quality" in params:
                value = int(params["quality"])
                if value < 1 or value > 100:
                    raise ValueError("context quality must be 1..100")
                config["quality"] = value
            if "grid" in params:
                value = [int(v) for v in params["grid"]]
                if len(value) != 2 or value[0] < 16 or value[1] < 16:
                    raise ValueError("context grid must be [w>=16,h>=16]")
                config["grid"] = value
            if "change_threshold" in params:
                value = float(params["change_threshold"])
                if value < 0 or value > 255:
                    raise ValueError("context change_threshold must be 0..255")
                config["change_threshold"] = value
            if "idle_throttle_s" in params:
                value = float(params["idle_throttle_s"])
                if value < 0 or value > 30:
                    raise ValueError("context idle_throttle_s must be 0..30")
                config["idle_throttle_s"] = value
            self.context_config = config
            return {"ok": True, "config": dict(config)}

    def _store_context_record(self, record):
        with self.context_lock:
            record["id"] = "context-%d" % self.next_context_id
            self.next_context_id += 1
            self.context_records[record["id"]] = record
            while len(self.context_records) > 40:
                self.context_records.popitem(last=False)
            return record

    def _capture_observation_context(self, label, metadata=None):
        with self.context_lock:
            config = dict(self.context_config)
        timeout = 2.5
        with self.camera_lock:
            frame = self._copy_capture_region_locked(None, timeout)
        encoded = BASE.encode_frame(
            frame, region=None,
            max_width=int(config["max_width"]),
            quality=int(config["quality"]),
            fmt="JPEG",
        )
        thumb_image = Image.fromarray(frame, mode="RGB").resize(
            tuple(config["grid"]), Image.Resampling.BILINEAR
        )
        thumb = np.asarray(thumb_image, dtype=np.float32)
        cursor = BASE.cursor_position()
        fg_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
        record = {
            "kind": "observation_context",
            "label": str(label),
            "captured_ms": now_ms(),
            "image": encoded["image"],
            "image_width": int(encoded["image_width"]),
            "image_height": int(encoded["image_height"]),
            "source_width": int(encoded["source_width"]),
            "source_height": int(encoded["source_height"]),
            "cursor": [int(cursor[0]), int(cursor[1])],
            "foreground": BASE.describe_window(fg_hwnd) if fg_hwnd else None,
            "metadata": metadata or {},
            "file_written": False,
            "_thumb": thumb,
        }
        return self._store_context_record(record)

    def _compare_observation_contexts(self, before, after):
        with self.context_lock:
            threshold = float(self.context_config["change_threshold"])
        a = before["_thumb"]
        b = after["_thumb"]
        if a.shape != b.shape:
            raise ValueError("context thumbnail shape mismatch")
        delta = np.abs(b - a)
        pixel_delta = delta.mean(axis=2)
        changed = pixel_delta >= threshold
        changed_ratio = float(changed.mean())
        mae = float(pixel_delta.mean())
        gray_a = (a * np.array([0.299, 0.587, 0.114], dtype=np.float32)).sum(axis=2)
        gray_b = (b * np.array([0.299, 0.587, 0.114], dtype=np.float32)).sum(axis=2)
        flat_a = gray_a.reshape(-1) - float(gray_a.mean())
        flat_b = gray_b.reshape(-1) - float(gray_b.mean())
        denom = float(np.sqrt((flat_a * flat_a).sum() * (flat_b * flat_b).sum()))
        correlation = float((flat_a * flat_b).sum() / denom) if denom > 1e-9 else (1.0 if mae < 1e-9 else 0.0)
        ys, xs = np.where(changed)
        height, width = changed.shape
        if len(xs):
            bbox_thumb = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]
            sx = float(after["source_width"]) / float(width)
            sy = float(after["source_height"]) / float(height)
            bbox_source = [
                int(round(bbox_thumb[0] * sx)), int(round(bbox_thumb[1] * sy)),
                int(round(bbox_thumb[2] * sx)), int(round(bbox_thumb[3] * sy)),
            ]
            bbox_norm = [
                round(bbox_thumb[0] / width, 4), round(bbox_thumb[1] / height, 4),
                round(bbox_thumb[2] / width, 4), round(bbox_thumb[3] / height, 4),
            ]
        else:
            bbox_thumb = bbox_source = bbox_norm = None
        row_labels = ["top", "middle", "bottom"]
        col_labels = ["left", "center", "right"]
        cells = []
        for row in range(3):
            y0, y1 = row * height // 3, (row + 1) * height // 3
            for col in range(3):
                x0, x1 = col * width // 3, (col + 1) * width // 3
                ratio = float(changed[y0:y1, x0:x1].mean())
                if ratio >= 0.02:
                    cells.append({"cell": "%s_%s" % (row_labels[row], col_labels[col]), "changed_ratio": round(ratio, 4)})
        fg_a = (before.get("foreground") or {}).get("hwnd")
        fg_b = (after.get("foreground") or {}).get("hwnd")
        cursor_a = before.get("cursor")
        cursor_b = after.get("cursor")
        cursor_delta = None
        if cursor_a and cursor_b:
            cursor_delta = [int(cursor_b[0] - cursor_a[0]), int(cursor_b[1] - cursor_a[1])]
        elapsed_ms = max(0, int(after.get("captured_ms", 0)) - int(before.get("captured_ms", 0)))
        if fg_a != fg_b:
            hint = "foreground_window_changed"
        elif elapsed_ms >= 2500 and changed_ratio >= 0.02:
            hint = "visual_change_over_long_gap_may_include_dynamic_content_inspect_images_and_cursor_delta"
        elif changed_ratio >= 0.45:
            hint = "large_screen_change_possible_window_reconfiguration_or_app_transition"
        elif changed_ratio >= 0.08:
            hint = "regional_visual_change_inspect_changed_cells_and_images"
        elif changed_ratio >= 0.002:
            hint = "localized_visual_change"
        elif cursor_delta and (abs(cursor_delta[0]) + abs(cursor_delta[1]) > 0):
            hint = "cursor_motion_only_content_mostly_stable"
        else:
            hint = "no_material_visual_change"
        return {
            "mae": round(mae, 3),
            "correlation": round(correlation, 5),
            "changed_ratio": round(changed_ratio, 5),
            "change_threshold": threshold,
            "elapsed_ms": elapsed_ms,
            "changed_bbox_thumb": bbox_thumb,
            "changed_bbox_normalized": bbox_norm,
            "changed_bbox_source_px": bbox_source,
            "changed_cells": cells,
            "foreground_changed": bool(fg_a != fg_b),
            "foreground_before": (before.get("foreground") or {}).get("title"),
            "foreground_after": (after.get("foreground") or {}).get("title"),
            "cursor_before": cursor_a,
            "cursor_after": cursor_b,
            "cursor_delta": cursor_delta,
            "interpretation_hint": hint,
        }

    @staticmethod
    def _public_context(context):
        return {key: value for key, value in context.items() if not str(key).startswith("_")}

    def _record_context_comparison(self, reason, before, after, metadata=None):
        comparison = self._compare_observation_contexts(before, after)
        record = {
            "kind": "context_comparison",
            "reason": str(reason),
            "captured_ms": now_ms(),
            "before": self._public_context(before),
            "after": self._public_context(after),
            "comparison": comparison,
            "metadata": metadata or {},
        }
        return self._store_context_record(record)

    def get_context(self, params):
        context_id = params.get("id")
        with self.context_lock:
            if context_id is None:
                if not self.context_records:
                    return {"ok": False, "error": "no context records"}
                context_id, record = next(reversed(self.context_records.items()))
            else:
                record = self.context_records.get(str(context_id))
        if record is None:
            return {"ok": False, "error": "context not found", "id": context_id}
        return {"ok": True, "context": self._public_context(record)}

    def _visual_world_should_yield(self):
        """Give real input and queued actions priority over optional perception."""
        with self.input_state_lock:
            if self.input_active_count > 0:
                return True
            if self.request_active_count > self.visual_background_keepalive_count:
                return True
        with self.jobs_lock:
            if any(job.get("status") in ("queued", "running") for job in self.jobs.values()):
                return True
        return False

    def _publish_visual_event(self, event):
        event_id = self.events.publish(event)
        try:
            self.visual_reflex_manager.handle_event(event)
        except Exception as error:
            self.events.publish({
                "type": "visual_reflex_internal_error",
                "message": "%s: %s" % (type(error).__name__, error),
                "source_event_id": event_id,
            })
        return event_id

    def _create_visual_world(self, config):
        world_config = {}
        for key in (
            "interval_s", "idle_interval_s", "analysis_width", "stable_ms", "history",
            "max_regions", "max_watchers",
        ):
            if key in config:
                world_config[key] = config[key]
        world = VisualWorld(
            capture=lambda: self._capture_visual_frame(config),
            publish=self._publish_visual_event,
            should_yield=self._visual_world_should_yield,
        )
        world.configure(world_config)
        return world

    def _capture_visual_frame(self, config):
        screen_width = max(1, int(BASE.user32.GetSystemMetrics(0)))
        screen_height = max(1, int(BASE.user32.GetSystemMetrics(1)))
        target = None
        if config.get("region") is not None:
            requested = list(config["region"])
        else:
            target = self.find_window_info(
                config.get("window_title_contains"),
                window_hwnd=config.get("window_hwnd"),
                exact_title=config.get("exact_title"),
                pid=config.get("pid"),
            )
            left, top, right, bottom = [int(value) for value in target["rect"]]
            requested = [left, top, right - left, bottom - top]
        x, y, width, height = [int(value) for value in requested]
        x1, y1 = max(0, x), max(0, y)
        x2, y2 = min(screen_width, x + width), min(screen_height, y + height)
        if width <= 0 or height <= 0 or x2 <= x1 or y2 <= y1:
            raise ValueError("visual region has no visible intersection with the primary screen")
        visible_region = [x1, y1, x2 - x1, y2 - y1]
        with self.camera_lock:
            frame = self._copy_capture_region_locked(visible_region, timeout=2.5)
        foreground_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
        foreground = BASE.describe_window(foreground_hwnd) if foreground_hwnd else None
        centre_x = x1 + (x2 - x1) / 2.0
        centre_y = y1 + (y2 - y1) / 2.0
        try:
            topmost_hwnd = int(root_window_at(centre_x, centre_y) or 0)
        except Exception:
            topmost_hwnd = 0
        if target is not None:
            target_hwnd = int(target.get("hwnd", 0) or 0)
            target_foreground = bool(foreground_hwnd and foreground_hwnd == target_hwnd)
            topmost_at_centre = bool(topmost_hwnd and topmost_hwnd == target_hwnd)
        else:
            target_hwnd = 0
            target_foreground = bool(foreground_hwnd)
            topmost_at_centre = bool(topmost_hwnd and topmost_hwnd == foreground_hwnd)
        meta = {
            "offset": [x1, y1],
            "foreground": foreground,
            "target": target,
            "target_foreground": target_foreground,
            "target_topmost_at_center": topmost_at_centre,
        }
        return frame, meta

    def _stop_visual_world(self):
        with self.visual_lock:
            world = self.visual_world
            self.visual_world = None
            self.visual_config = {}
            self.visual_world_owner = None
            self.visual_autopilot_bound_hwnd = None
        if world is not None:
            return world.stop()
        return None

    def visual_start(self, params):
        region = params.get("region")
        matcher_keys = ("window_hwnd", "window_title_contains", "exact_title", "pid")
        if region is None and not any(params.get(key) is not None for key in matcher_keys):
            raise AgentRequestError(
                "visual_start requires region or a window matcher",
                kind="visual_target_required",
                hint="Provide region:[x,y,w,h] or window_hwnd/window_title_contains.",
            )
        config = {}
        if region is not None:
            parsed = parse_region(region)
            if parsed[2] <= 0 or parsed[3] <= 0:
                raise ValueError("visual region width and height must be positive")
            config["region"] = parsed
        else:
            if params.get("window_hwnd") is not None:
                config["window_hwnd"] = int(params["window_hwnd"])
            if params.get("window_title_contains"):
                config["window_title_contains"] = str(params["window_title_contains"])
            if params.get("exact_title"):
                config["exact_title"] = str(params["exact_title"])
            if params.get("pid") is not None:
                config["pid"] = int(params["pid"])
            initial = self.find_window_info(
                config.get("window_title_contains"),
                window_hwnd=config.get("window_hwnd"),
                exact_title=config.get("exact_title"),
                pid=config.get("pid"),
            )
            # Bind the selected top-level handle once; later title changes do
            # not make an established visual world drift to another window.
            config["window_hwnd"] = int(initial["hwnd"])
            config.pop("window_title_contains", None)
            config.pop("exact_title", None)
            config.pop("pid", None)
            config["target_initial"] = initial
        for key in (
            "interval_s", "idle_interval_s", "analysis_width", "stable_ms", "history",
            "max_regions", "max_watchers",
        ):
            if key in params:
                config[key] = params[key]
        self.visual_reflex_manager.unbind_world()
        self.visual_skill_manager.stop()
        previous = self._stop_visual_world()
        world = self._create_visual_world(config)
        with self.visual_lock:
            self.visual_config = dict(config)
            self.visual_world = world
            self.visual_world_owner = "manual"
            self.visual_autopilot_bound_hwnd = (
                int(config["window_hwnd"]) if config.get("window_hwnd") is not None else None
            )
        status = world.start()
        self.visual_reflex_manager.bind_world(world)
        return {"ok": True, "visual_world": status, "config": self._public_visual_config(config)}

    @staticmethod
    def _public_visual_config(config):
        public = {key: value for key, value in config.items() if key != "target_initial"}
        return public

    def _require_visual_world(self):
        with self.visual_lock:
            world = self.visual_world
        if world is None:
            raise AgentRequestError(
                "visual world is not configured",
                kind="visual_world_unavailable",
                hint="Call visual_start with a window or region first.",
            )
        return world

    def visual_stop(self, params=None):
        self.visual_reflex_manager.unbind_world()
        self.visual_skill_manager.stop()
        stopped = self._stop_visual_world()
        if stopped is None:
            stopped = {
                "configured": False,
                "running": False,
                "memory_only": True,
            }
        return {"ok": True, "visual_world": stopped}

    def visual_status(self, params=None):
        with self.visual_lock:
            world = self.visual_world
            config = self._public_visual_config(self.visual_config)
        if world is None:
            return {
                "ok": True,
                "configured": False,
                "visual_world": {"configured": False, "running": False, "memory_only": True},
                "config": {},
            }
        return {"ok": True, "configured": True, "visual_world": world.status(), "config": config}

    def visual_brief(self, params):
        result = self._require_visual_world().brief(
            max_regions=params.get("max_regions"),
            max_changes=int(params.get("max_changes", 8)),
            include_annotations=bool(params.get("include_annotations", True)),
        )
        return {"ok": True, **result}

    def visual_focus(self, params):
        result = self._require_visual_world().focus(
            max_regions=int(params.get("max_regions", 8))
        )
        return {"ok": True, **result}

    def visual_timeline(self, params):
        result = self._require_visual_world().timeline(
            since_rev=int(params.get("since_rev", 0)),
            limit=int(params.get("limit", 100)),
        )
        return {"ok": True, **result}

    def visual_keyframe(self, params):
        result = self._require_visual_world().keyframe(
            rev=params.get("rev"),
            max_width=int(params.get("max_width", 960)),
            quality=int(params.get("quality", 65)),
            image_format=str(params.get("format", "JPEG")).upper(),
        )
        return {"ok": True, **result}

    def visual_contact_sheet(self, params):
        result = self._require_visual_world().contact_sheet(
            since_rev=int(params.get("since_rev", 0)),
            max_frames=int(params.get("max_frames", 12)),
            columns=int(params.get("columns", 4)),
            cell_width=int(params.get("cell_width", 240)),
            quality=int(params.get("quality", 65)),
        )
        return {"ok": True, **result}

    def visual_map_save(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_map_save requires name")
        result = self.visual_map_store.save(
            str(name),
            self._require_visual_world(),
            description=params.get("description", ""),
        )
        return {"ok": True, "map": result}

    def visual_map_load(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_map_load requires name")
        result = self.visual_map_store.load(str(name), self._require_visual_world())
        return {"ok": True, **result}

    def visual_map_list(self, params=None):
        return {"ok": True, **self.visual_map_store.list()}

    def visual_map_get(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_map_get requires name")
        return {"ok": True, "map": self.visual_map_store.get(str(name))}

    def visual_map_delete(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_map_delete requires name")
        return {"ok": True, **self.visual_map_store.delete(str(name))}

    def visual_inspect(self, params):
        result = self._require_visual_world().inspect(
            region_id=params.get("region_id"),
            bbox=params.get("bbox"),
            max_width=int(params.get("max_width", 960)),
            quality=int(params.get("quality", 72)),
            image_format=str(params.get("format", "JPEG")).upper(),
            include_image=bool(params.get("include_image", True)),
        )
        return {"ok": True, **result}

    def visual_diff(self, params):
        if "since_rev" not in params:
            raise AgentRequestError(
                "visual_diff requires since_rev",
                kind="missing_parameter",
                details={"parameter": "since_rev"},
            )
        result = self._require_visual_world().diff(
            since_rev=int(params["since_rev"]),
            include_images=bool(params.get("include_images", False)),
            max_changes=int(params.get("max_changes", 8)),
        )
        return {"ok": True, **result}

    def visual_annotate(self, params):
        annotation = self._require_visual_world().annotate(
            label=params.get("label"),
            region_id=params.get("region_id"),
            bbox=params.get("bbox"),
            note=params.get("note", ""),
        )
        return {"ok": True, "annotation": annotation}

    def visual_unannotate(self, params):
        if not params.get("region_id"):
            raise ValueError("visual_unannotate requires region_id")
        result = self._require_visual_world().unannotate(str(params["region_id"]))
        return {"ok": True, **result}

    def visual_watch_when(self, params):
        expression = params.get("expr", params.get("condition"))
        if expression is None:
            raise ValueError("visual_watch_when requires expr")
        watch = self._require_visual_world().watch_when(
            expression=expression,
            name=params.get("name"),
            once=params.get("once", True),
            timeout_s=params.get("timeout_s", params.get("timeout")),
            fire_if_satisfied=params.get("fire_if_satisfied", True),
        )
        return {"ok": True, **watch}

    def visual_watch_status(self, params):
        result = self._require_visual_world().watch_status(params.get("watch_id"))
        if params.get("watch_id") is not None:
            return {"ok": True, "watch": result}
        return {"ok": True, "watches": result}

    def visual_watch_stop(self, params):
        watch_id = params.get("watch_id")
        if not watch_id:
            raise ValueError("visual_watch_stop requires watch_id")
        return {"ok": True, "watch": self._require_visual_world().watch_stop(str(watch_id))}

    def visual_wait(self, params):
        expression = params.get("expr", params.get("condition"))
        if expression is None:
            raise ValueError("visual_wait requires expr")
        self._begin_visual_background_keepalive()
        try:
            result = self._require_visual_world().wait_condition(
                expression,
                timeout_s=float(params.get("timeout_s", params.get("timeout", 10.0))),
            )
        finally:
            self._end_visual_background_keepalive()
        return {"ok": True, **result}

    def visual_clear(self, params):
        world = self._require_visual_world()
        restart = bool(params.get("restart", True))
        if not restart:
            world.stop()
        result = world.clear(restart=restart)
        if not restart:
            self.visual_reflex_manager.unbind_world()
            with self.visual_lock:
                self.visual_world = None
                self.visual_config = {}
        else:
            self.visual_reflex_manager.bind_world(world)
        return {"ok": True, "visual_world": result}

    def visual_skill_define(self, params):
        return {"ok": True, "skill": self.visual_skill_manager.define(params)}

    def visual_skill_list(self, params=None):
        return {"ok": True, **self.visual_skill_manager.list()}

    def visual_skill_get(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_skill_get requires name")
        return {"ok": True, "skill": self.visual_skill_manager.get(str(name))}

    def visual_skill_delete(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_skill_delete requires name")
        return {"ok": True, **self.visual_skill_manager.delete(str(name))}

    def visual_skill_run(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_skill_run requires name")
        run = self.visual_skill_manager.run(
            str(name),
            bindings=params.get("bindings") or {},
            allow_foreground_takeover=bool(params.get("allow_foreground_takeover", False)),
        )
        return {"ok": True, "run": run}

    def visual_skill_status(self, params=None):
        params = params or {}
        run_id = params.get("run_id")
        if run_id is not None:
            return {"ok": True, "run": self.visual_skill_manager.status(str(run_id))}
        return {"ok": True, "visual_skills": self.visual_skill_manager.status()}

    def visual_skill_stop(self, params=None):
        params = params or {}
        run_id = params.get("run_id")
        result = self.visual_skill_manager.stop(
            str(run_id) if run_id is not None else None
        )
        return {"ok": True, "stopped_run": result}

    def visual_skill_receipts(self, params=None):
        params = params or {}
        run_id = params.get("run_id")
        if run_id is not None:
            return {
                "ok": True,
                "receipt": self.visual_skill_manager.receipts(str(run_id)),
            }
        return {"ok": True, "receipts": self.visual_skill_manager.receipts()}

    def visual_reflex_define(self, params):
        return {"ok": True, "reflex": self.visual_reflex_manager.define(params)}

    def visual_reflex_list(self, params=None):
        return {"ok": True, **self.visual_reflex_manager.list()}

    def visual_reflex_get(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_reflex_get requires name")
        return {"ok": True, "reflex": self.visual_reflex_manager.get(str(name))}

    def visual_reflex_delete(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_reflex_delete requires name")
        return {"ok": True, **self.visual_reflex_manager.delete(str(name))}

    def visual_reflex_enable(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_reflex_enable requires name")
        return {
            "ok": True,
            "reflex": self.visual_reflex_manager.set_enabled(str(name), True),
        }

    def visual_reflex_disable(self, params):
        name = params.get("name")
        if not name:
            raise ValueError("visual_reflex_disable requires name")
        return {
            "ok": True,
            "reflex": self.visual_reflex_manager.set_enabled(str(name), False),
        }

    def visual_reflex_status(self, params=None):
        return {"ok": True, "visual_reflexes": self.visual_reflex_manager.status()}

    def _context_capture_enabled(self, params):
        if params.get("context_capture") is False:
            return False
        with self.context_lock:
            return bool(self.context_config["enabled"])

    def decorate_idle_interference_event(self, event):
        """Attach a throttled before/after full-screen comparison to idle interference."""
        if not self._context_capture_enabled({}):
            return event
        now_mono = time.monotonic()
        with self.context_lock:
            throttle = float(self.context_config["idle_throttle_s"])
            if now_mono - self.last_idle_context_monotonic < throttle:
                event["context_throttled"] = True
                if getattr(self, "last_idle_context_id", None):
                    event["context_id"] = self.last_idle_context_id
                return event
            self.last_idle_context_monotonic = now_mono
            before = self.last_action_context
        try:
            after = self._capture_observation_context(
                "after_idle_external_interference",
                metadata={"event": event},
            )
            if before is not None:
                record = self._record_context_comparison(
                    event.get("kind", "idle_interference"),
                    before, after, metadata={"event": event},
                )
                event["context_id"] = record["id"]
                event["context_summary"] = record["comparison"]
                with self.context_lock:
                    self.last_idle_context_id = record["id"]
            else:
                event["context_id"] = after["id"]
                event["context_summary"] = {"before_available": False, "interpretation_hint": "no_prior_action_baseline"}
        except Exception as error:
            event["context_capture_error"] = "%s: %s" % (type(error).__name__, error)
        return event

    def _notify_draft_monitor_activity(self):
        lock = getattr(self, "draft_monitor_lock", None)
        if lock is None:
            return
        with lock:
            monitor = getattr(self, "draft_monitor", None)
        if monitor is not None and hasattr(monitor, "wake_for_activity"):
            monitor.wake_for_activity()

    def begin_request_activity(self):
        with self.input_state_lock:
            self.request_active_count += 1
        self._notify_draft_monitor_activity()

    def end_request_activity(self):
        with self.input_state_lock:
            self.request_active_count = max(0, self.request_active_count - 1)

    def _begin_visual_background_keepalive(self):
        with self.input_state_lock:
            self.visual_background_keepalive_count += 1

    def _end_visual_background_keepalive(self):
        with self.input_state_lock:
            self.visual_background_keepalive_count = max(
                0, self.visual_background_keepalive_count - 1
            )

    def draft_monitor_should_poll_fast(self):
        with self.input_state_lock:
            if self.input_active_count > 0 or self.request_active_count > 0:
                return True
        with self.jobs_lock:
            if any(job.get("status") in ("queued", "running") for job in self.jobs.values()):
                return True
        with self.watchers_lock:
            return bool(self.watchers)

    def begin_agent_input(self):
        with self.input_state_lock:
            self.input_active_count += 1
        self._notify_draft_monitor_activity()

    def end_agent_input(self):
        with self.input_state_lock:
            self.input_active_count = max(0, self.input_active_count - 1)
            self.last_agent_input_end = time.monotonic()

    def is_idle_from_agent_input(self, grace=0.18):
        with self.input_state_lock:
            return self.input_active_count == 0 and (time.monotonic() - self.last_agent_input_end) >= grace

    def publish_watch_event(self, event):
        self.events.publish(event)

    def visible_window_infos(self, include_minimized=False):
        windows = []
        for hwnd in BASE.visible_top_windows(include_minimized=include_minimized):
            try:
                info = BASE.describe_window(hwnd)
            except Exception:
                continue
            if info.get("title"):
                windows.append(info)
        return windows

    @staticmethod
    def describe_window(hwnd):
        return BASE.describe_window(int(hwnd))

    @staticmethod
    def foreground_hwnd():
        return int(BASE.user32.GetForegroundWindow() or 0)

    def find_window_info(
        self,
        title_contains=None,
        window_hwnd=None,
        exact_title=None,
        pid=None,
        include_minimized=False,
    ):
        matcher = {}
        if window_hwnd is not None:
            matcher["window_hwnd"] = int(window_hwnd)
        if title_contains:
            matcher["window_title_contains"] = str(title_contains)
        if exact_title:
            matcher["exact_title"] = str(exact_title)
        if pid is not None:
            matcher["pid"] = int(pid)
        if not matcher:
            raise AgentRequestError(
                "a window matcher is required",
                kind="window_matcher_required",
                hint="Provide window_hwnd, window_title_contains, or exact_title.",
            )
        windows = None
        matches = []
        if window_hwnd is not None:
            wanted = int(window_hwnd)
            try:
                available, reason = window_availability(wanted)
                if include_minimized and reason == "window_minimized":
                    available = True
            except Exception:
                available = False
            if available:
                try:
                    direct = BASE.describe_window(wanted)
                except Exception:
                    direct = None
                rect = list((direct or {}).get("rect") or [])
                if (
                    direct
                    and direct.get("title")
                    and len(rect) == 4
                    and rect[2] > rect[0]
                    and rect[3] > rect[1]
                ):
                    matches = [direct]
            if not matches:
                # Preserve the visible-window contract for stale/hidden handles
                # and for callers that mock enumeration in tests.
                windows = self.visible_window_infos(
                    include_minimized=include_minimized
                )
                matches = [info for info in windows if int(info.get("hwnd", 0) or 0) == wanted]
            matched_by = "window_hwnd"
        else:
            windows = self.visible_window_infos(
                include_minimized=include_minimized
            )
            needle = str(title_contains or "").strip().casefold()
            exact = str(exact_title or "").strip().casefold()
            for info in windows:
                title = str(info.get("title", "")).strip().casefold()
                if pid is not None and int(info.get("pid", -1) or -1) != int(pid):
                    continue
                if exact and title != exact:
                    continue
                if needle and needle not in title:
                    continue
                matches.append(info)
            if exact:
                matched_by = "exact_title"
            elif needle:
                matched_by = "window_title_contains"
            else:
                matched_by = "pid"
        if not matches:
            raise WindowNotFoundError(matcher, windows or [])
        result = dict(matches[0])
        result["match_count"] = len(matches)
        result["matched_by"] = matched_by
        return result

    def resolve_point(self, params, x_key="x", y_key="y", window_info=None):
        if params.get(x_key) is not None and params.get(y_key) is not None:
            window_title = params.get("window_title_contains")
            window_hwnd = params.get("window_hwnd")
            if window_title or window_hwnd is not None:
                info = window_info or self.find_window_info(window_title, window_hwnd=window_hwnd)
                return params, info
            return params, None
        if params.get("center_of") is not None and x_key == "x" and y_key == "y":
            center_x, center_y, box = parse_center_rect(params["center_of"])
            window_title = params.get("window_title_contains")
            window_hwnd = params.get("window_hwnd")
            resolved = dict(params)
            if window_title or window_hwnd is not None:
                info = window_info or self.find_window_info(window_title, window_hwnd=window_hwnd)
                relative = bool(params.get("center_of_relative", True))
                if relative:
                    left, top = float(info["rect"][0]), float(info["rect"][1])
                    center_x += left
                    center_y += top
                resolved["resolved_window"] = {
                    "hwnd": int(info["hwnd"]),
                    "title": info.get("title"),
                    "rect": list(info.get("rect") or []),
                    "matched_by": info.get("matched_by"),
                    "match_count": int(info.get("match_count", 1)),
                }
            else:
                info = None
                relative = False
            resolved["x"] = center_x
            resolved["y"] = center_y
            resolved["center_resolution"] = {
                "source": "center_of",
                "rect": box,
                "rect_space": "window_px" if relative else "screen_px",
                "center": [center_x, center_y],
            }
            return resolved, info
        window_title = params.get("window_title_contains")
        window_hwnd = params.get("window_hwnd")
        if not window_title and window_hwnd is None:
            return params, None
        info = window_info or self.find_window_info(window_title, window_hwnd=window_hwnd)
        left, top, right, bottom = [float(v) for v in info["rect"]]
        width = right - left
        height = bottom - top
        resolved = dict(params)

        def axis_names(axis, key):
            suffix = "" if key in ("x", "y") else key[1:]
            if axis == "x":
                fractions = ("fx%s" % suffix, "%s_fx" % key)
                near_names = ("%s_from_left" % key if suffix else "x_from_left",)
                far_names = ("%s_from_right" % key if suffix else "x_from_right",)
            else:
                fractions = ("fy%s" % suffix, "%s_fy" % key)
                near_names = ("%s_from_top" % key if suffix else "y_from_top",)
                far_names = ("%s_from_bottom" % key if suffix else "y_from_bottom",)
            return fractions, near_names, far_names

        if resolved.get(x_key) is None:
            fractions, near_names, far_names = axis_names("x", x_key)
            for name in fractions:
                if name in params:
                    resolved[x_key] = left + width * float(params[name])
                    break
            else:
                for name in near_names:
                    if name in params:
                        resolved[x_key] = left + float(params[name])
                        break
                else:
                    for name in far_names:
                        if name in params:
                            resolved[x_key] = right + float(params[name])
                            break
        if resolved.get(y_key) is None:
            fractions, near_names, far_names = axis_names("y", y_key)
            for name in fractions:
                if name in params:
                    resolved[y_key] = top + height * float(params[name])
                    break
            else:
                for name in near_names:
                    if name in params:
                        resolved[y_key] = top + float(params[name])
                        break
                else:
                    for name in far_names:
                        if name in params:
                            resolved[y_key] = bottom + float(params[name])
                            break
        resolved["resolved_window"] = {
            "hwnd": int(info["hwnd"]),
            "title": info.get("title"),
            "rect": list(info.get("rect") or []),
            "matched_by": info.get("matched_by"),
            "match_count": int(info.get("match_count", 1)),
        }
        return resolved, info

    def validate_action_params(self, op, params):
        allowed = ("move", "click", "drag", "scroll", "key", "type")
        if op not in allowed:
            raise AgentRequestError(
                "unsupported action: %s" % op,
                kind="unsupported_action",
                details={"op": op, "supported_ops": list(allowed)},
                hint="Use move, click, drag, scroll, key, or type.",
            )

        def axis_supplied(axis, key):
            if params.get(key) is not None:
                return True
            if key in ("x", "y") and params.get("center_of") is not None:
                return True
            suffix = "" if key in ("x", "y") else key[1:]
            if axis == "x":
                names = ("fx%s" % suffix, "%s_fx" % key, "%s_from_left" % key if suffix else "x_from_left", "%s_from_right" % key if suffix else "x_from_right")
            else:
                names = ("fy%s" % suffix, "%s_fy" % key, "%s_from_top" % key if suffix else "y_from_top", "%s_from_bottom" % key if suffix else "y_from_bottom")
            return any(name in params for name in names)

        def require_point(x_key, y_key, label):
            missing = []
            if not axis_supplied("x", x_key):
                missing.append("x")
            if not axis_supplied("y", y_key):
                missing.append("y")
            if missing:
                raise AgentRequestError(
                    "%s requires both x and y coordinates" % label,
                    kind="missing_coordinates",
                    details={"missing_axes": missing, "x_key": x_key, "y_key": y_key},
                    hint="Provide screen x/y, or a window matcher plus relative coordinates such as fx/fy or x_from_left/y_from_top.",
                )

        has_window_matcher = params.get("window_hwnd") is not None or bool(params.get("window_title_contains"))
        relative_names = (
            "fx", "x_fx", "x_from_left", "x_from_right", "fy", "y_fy", "y_from_top", "y_from_bottom",
            "fx1", "x1_fx", "x1_from_left", "x1_from_right", "fy1", "y1_fy", "y1_from_top", "y1_from_bottom",
            "fx2", "x2_fx", "x2_from_left", "x2_from_right", "fy2", "y2_fy", "y2_from_top", "y2_from_bottom",
        )
        if not has_window_matcher and any(name in params for name in relative_names):
            raise AgentRequestError(
                "relative coordinates require a window matcher",
                kind="window_matcher_required",
                details={"provided_relative_keys": [name for name in relative_names if name in params]},
                hint="Add window_hwnd (preferred) or window_title_contains, or replace relative keys with screen x/y coordinates.",
            )

        if op == "move":
            require_point("x", "y", "move")
        elif op == "click":
            coordinate_hint = any(name in params for name in (
                "x", "y", "fx", "x_fx", "x_from_left", "x_from_right",
                "fy", "y_fy", "y_from_top", "y_from_bottom", "center_of",
            ))
            if coordinate_hint:
                require_point("x", "y", "click")
                if params.get("center_of") is not None:
                    parse_center_rect(params.get("center_of"))
        elif op == "drag":
            require_point("x1", "y1", "drag start")
            require_point("x2", "y2", "drag end")
        elif op == "scroll":
            if params.get("steps") is None:
                raise AgentRequestError(
                    "scroll requires steps",
                    kind="missing_parameter",
                    details={"parameter": "steps"},
                    hint="Use a signed integer such as -8 for scrolling down.",
                )
            coordinate_hint = any(name in params for name in (
                "x", "y", "fx", "x_fx", "x_from_left", "x_from_right",
                "fy", "y_fy", "y_from_top", "y_from_bottom",
            ))
            if coordinate_hint:
                require_point("x", "y", "scroll position")
        elif op == "key" and not params.get("combo"):
            raise AgentRequestError(
                "key requires combo",
                kind="missing_parameter",
                details={"parameter": "combo"},
                hint='Provide a shortcut such as "ctrl+l".',
            )
        elif op == "type" and "text" not in params:
            raise AgentRequestError(
                "type requires text",
                kind="missing_parameter",
                details={"parameter": "text"},
                hint="Provide text, and consider use_clipboard:true for CJK input in Chromium/Electron.",
            )

    def window_state(self, params):
        window_title = params.get("window_title_contains")
        window_hwnd = params.get("window_hwnd")
        if not window_title and window_hwnd is None:
            return None
        foreground_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
        foreground = BASE.describe_window(foreground_hwnd) if foreground_hwnd else None
        try:
            target = self.find_window_info(window_title, window_hwnd=window_hwnd)
        except WindowNotFoundError:
            target = None
        return {"target": target, "foreground": foreground}

    def grab_raw(self):
        with self.camera_lock:
            if self.camera is None:
                self.camera = BASE.make_camera(0)
            frame = BASE.grab_dxgi_frame(self.camera, last_frame=self.last_frame, timeout=2.5)
            self.last_frame = frame
            return frame.copy()

    def _copy_capture_region_locked(self, region, timeout):
        if self.camera is None:
            self.camera = BASE.make_camera(0)
        frame = BASE.grab_dxgi_frame(self.camera, last_frame=self.last_frame, timeout=timeout)
        self.last_frame = frame
        if region is None:
            return np.array(frame, dtype=np.uint8, copy=True, order="C")
        x, y, width, height = [int(v) for v in region]
        frame_height, frame_width = frame.shape[:2]
        if x < 0 or y < 0 or width <= 0 or height <= 0 or x + width > frame_width or y + height > frame_height:
            raise ValueError(
                "region lies outside %dx%d desktop frame" % (frame_width, frame_height)
            )
        # Copy only the requested ROI while BetterCam's staging texture is
        # protected, then release the shared camera before PIL/NumPy work.
        return np.array(frame[y:y + height, x:x + width], dtype=np.uint8, copy=True, order="C")

    def capture_fingerprint_array(self, region, grid):
        with self.camera_lock:
            roi = self._copy_capture_region_locked(region, timeout=2.5)
        return fingerprint_array_from_roi(roi, grid)

    def capture_fingerprint(self, region, grid):
        return self.capture_fingerprint_array(region, grid).tolist()

    @staticmethod
    def _observation_baseline_key(window_hwnd, region):
        return (int(window_hwnd), tuple(int(v) for v in region))

    def _remember_observation_baseline(self, window_hwnd, region, frame):
        sample = np.asarray(_readiness_sample(frame), dtype=np.float32).copy()
        key = self._observation_baseline_key(window_hwnd, region)
        with self.observation_lock:
            self.observation_baselines.pop(key, None)
            self.observation_baselines[key] = sample
            while len(self.observation_baselines) > MAX_OBSERVATION_BASELINES:
                self.observation_baselines.popitem(last=False)

    def _get_observation_baseline(self, window_hwnd, region):
        key = self._observation_baseline_key(window_hwnd, region)
        with self.observation_lock:
            sample = self.observation_baselines.get(key)
            if sample is None:
                return None
            self.observation_baselines.move_to_end(key)
            return sample.copy()

    def _capture_ready_frame(self, region, timeout, params, reference_sample=None):
        poll_interval = float(params.get("poll_interval", 0.12))
        wait_timeout = float(params.get("wait_timeout", 4.0))
        min_ready_frames = int(params.get("min_ready_frames", 2))
        ready_quiet_ms = float(params.get("ready_quiet_ms", 250.0))
        require_transition_value = params.get("require_transition")
        require_transition = (
            reference_sample is not None
            if require_transition_value is None
            else bool(require_transition_value)
        )
        stable_loading_value = params.get("stable_loading_grace", 1.25)
        stable_loading_grace = None if stable_loading_value is None else float(stable_loading_value)
        if not math.isfinite(poll_interval) or poll_interval < 0.02 or poll_interval > 2.0:
            raise ValueError("poll_interval must be between 0.02 and 2.0 seconds")
        if not math.isfinite(wait_timeout) or wait_timeout < 0.0 or wait_timeout > 30.0:
            raise ValueError("wait_timeout must be between 0 and 30 seconds")
        if min_ready_frames < 1 or min_ready_frames > 20:
            raise ValueError("min_ready_frames must be between 1 and 20")
        if not math.isfinite(ready_quiet_ms) or ready_quiet_ms < 0.0 or ready_quiet_ms > 5000.0:
            raise ValueError("ready_quiet_ms must be between 0 and 5000 milliseconds")
        if stable_loading_grace is not None and (
            not math.isfinite(stable_loading_grace) or stable_loading_grace < 0.0 or stable_loading_grace > 30.0
        ):
            raise ValueError("stable_loading_grace must be null or between 0 and 30 seconds")
        started = time.monotonic()
        deadline = started + wait_timeout
        attempts = 0
        ready_streak = 0
        ready_streak_started_at = None
        skipped_loading_frames = 0
        loading_motion_events = 0
        reason_counts = {}
        last_frame = None
        last_metrics = None
        previous_sample = None
        stable_loading_since = None
        ready = False
        timed_out = False
        stable_loading_candidate = False
        ready_candidate_seen = False
        reference_available = reference_sample is not None
        transition_observed = not require_transition
        transition_delta = None
        draft_check = self._draft_check("snapshot_wait_ready")
        while True:
            draft_check()
            with self.camera_lock:
                frame = self._copy_capture_region_locked(region, timeout)
            sample = _readiness_sample(frame)
            metrics = _analyze_readiness_sample(sample)
            attempts += 1
            last_frame = frame
            last_metrics = metrics
            if (
                require_transition
                and not transition_observed
                and reference_sample is not None
            ):
                transition_delta = _readiness_transition_delta(
                    reference_sample, sample
                )
                if transition_delta["material"]:
                    transition_observed = True
            if metrics["loading_candidate"]:
                skipped_loading_frames += 1
                ready_streak = 0
                ready_streak_started_at = None
                captured_at = time.monotonic()
                if previous_sample is None or previous_sample.shape != sample.shape:
                    stable_loading_since = captured_at
                else:
                    pixel_delta = np.abs(sample - previous_sample)
                    changed_ratio = float((pixel_delta.mean(axis=2) >= 4.0).mean())
                    if changed_ratio > 0.00015:
                        loading_motion_events += 1
                        stable_loading_since = captured_at
                if stable_loading_since is None:
                    stable_loading_since = captured_at
                for reason in metrics["reasons"]:
                    reason_counts[reason] = reason_counts.get(reason, 0) + 1
                if (
                    stable_loading_grace is not None
                    and captured_at - stable_loading_since >= stable_loading_grace
                ):
                    stable_loading_candidate = True
                    break
            else:
                ready_streak_at = time.monotonic()
                if ready_streak == 0 or ready_streak_started_at is None:
                    ready_streak_started_at = ready_streak_at
                ready_streak += 1
                stable_loading_since = None
                quiet_elapsed_ms = (ready_streak_at - ready_streak_started_at) * 1000.0
                stable_ready_candidate = bool(
                    ready_streak >= min_ready_frames
                    and quiet_elapsed_ms >= ready_quiet_ms
                )
                if stable_ready_candidate:
                    ready_candidate_seen = True
                if stable_ready_candidate and transition_observed:
                    ready = True
                    break
            previous_sample = sample
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                break
            interruptible_sleep(min(poll_interval, remaining), draft_check)
        if ready:
            outcome = "ready"
        elif stable_loading_candidate:
            outcome = "stable_loading_candidate"
        elif require_transition and not transition_observed and ready_candidate_seen:
            outcome = "unchanged_candidate"
        else:
            outcome = "timed_out"
        report = {
            "requested": True,
            "outcome": outcome,
            "ready": bool(ready),
            "timed_out": bool(timed_out and not ready),
            "stable_loading_candidate": bool(stable_loading_candidate),
            "ready_candidate": bool(ready_candidate_seen),
            "reference_available": bool(reference_available),
            "require_transition": bool(require_transition),
            "transition_observed": bool(transition_observed),
            "transition_delta": transition_delta,
            "attempts": attempts,
            "skipped_loading_frames": skipped_loading_frames,
            "loading_motion_events": loading_motion_events,
            "ready_streak": ready_streak,
            "min_ready_frames": min_ready_frames,
            "ready_quiet_ms": round(ready_quiet_ms, 2),
            "ready_streak_elapsed_ms": (
                round((time.monotonic() - ready_streak_started_at) * 1000.0, 2)
                if ready_streak_started_at is not None else 0.0
            ),
            "poll_interval_ms": round(poll_interval * 1000.0, 2),
            "wait_timeout_ms": round(wait_timeout * 1000.0, 2),
            "stable_loading_grace_ms": None if stable_loading_grace is None else round(stable_loading_grace * 1000.0, 2),
            "waited_ms": round((time.monotonic() - started) * 1000.0, 2),
            "loading_reason_counts": reason_counts,
            "last_frame": last_metrics,
        }
        return last_frame, report

    def snapshot(self, params):
        region = parse_region(params.get("region"))
        window_rect = None
        target_window = None
        if params.get("window_title_contains") or params.get("window_hwnd") is not None:
            info = self.find_window_info(
                params.get("window_title_contains"),
                window_hwnd=params.get("window_hwnd"),
            )
            target_window = info
            self._ensure_visual_autopilot_target(int(info["hwnd"]))
            left, top, right, bottom = [int(v) for v in info["rect"]]
            window_rect = info["rect"]
            if region is None:
                region = [left, top, right - left, bottom - top]
            else:
                region = [left + region[0], top + region[1], region[2], region[3]]
            # Windows may be partly outside the primary DXGI output. Capture only
            # the physically visible portion instead of failing encode_frame().
            screen_w = max(1, int(BASE.user32.GetSystemMetrics(0)))
            screen_h = max(1, int(BASE.user32.GetSystemMetrics(1)))
            rx, ry, rw, rh = region
            x1 = max(0, rx)
            y1 = max(0, ry)
            x2 = min(screen_w, rx + rw)
            y2 = min(screen_h, ry + rh)
            if x2 <= x1 or y2 <= y1:
                raise ValueError("window has no visible intersection with the primary screen")
            region = [x1, y1, x2 - x1, y2 - y1]
        timeout = float(params.get("timeout", 2.5))
        max_width = int(params.get("max_width", 960))
        quality = int(params.get("quality", 58))
        fmt = str(params.get("format", "JPEG")).upper()
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        if max_width < 0 or max_width > 8192:
            raise ValueError("max_width must be between 0 and 8192")
        if quality < 1 or quality > 100:
            raise ValueError("quality must be between 1 and 100")
        if fmt not in ("JPEG", "PNG"):
            raise ValueError("format must be JPEG or PNG")
        include_image = bool(params.get("include_image", True))
        encoded = None
        readiness = None
        observation_hwnd = int(target_window["hwnd"]) if target_window else None
        if include_image:
            if params.get("wait_ready") or params.get("skip_loading_frames"):
                reference_sample = None
                if observation_hwnd is not None and region is not None:
                    reference_sample = self._get_observation_baseline(
                        observation_hwnd, region
                    )
                frame_copy, readiness = self._capture_ready_frame(
                    region,
                    timeout,
                    params,
                    reference_sample=reference_sample,
                )
            else:
                with self.camera_lock:
                    frame_copy = self._copy_capture_region_locked(region, timeout=timeout)
            encoded = BASE.encode_frame(
                frame_copy, region=None, max_width=max_width, quality=quality, fmt=fmt
            )
            if observation_hwnd is not None and region is not None:
                if readiness is None or readiness.get("ready"):
                    self._remember_observation_baseline(
                        observation_hwnd, region, frame_copy
                    )
        cursor = BASE.cursor_position()
        foreground = BASE.describe_window(BASE.user32.GetForegroundWindow() or 0)
        screen = BASE.screen_info(include_cursor=False)
        primary_screen = screen.get("primary_screen") or {}
        if encoded is not None:
            source_width = int(encoded["source_width"])
            source_height = int(encoded["source_height"])
            image_size = (encoded["image_width"], encoded["image_height"])
        else:
            source_width = int(region[2]) if region is not None else int(primary_screen.get("width", 0))
            source_height = int(region[3]) if region is not None else int(primary_screen.get("height", 0))
            image_size = None
        snapshot = {
            "has_image": encoded is not None,
            "encoding": fmt.lower() if encoded is not None else None,
            "storage": "memory_only",
            "source_width": source_width,
            "source_height": source_height,
            "region": region,
            "window_rect": window_rect,
            "target_window": target_window,
            "cursor": cursor_coordinates(cursor, region=region, image_size=image_size, window_rect=window_rect),
            "foreground": foreground,
            "screen": screen,
            "captured_ms": now_ms(),
            "file_written": False,
        }
        if readiness is not None:
            snapshot["readiness"] = readiness
        visual_context = self._visual_context_summary(
            int(target_window["hwnd"]) if target_window is not None else None
        )
        if visual_context is not None:
            snapshot["visual_context"] = visual_context
        if encoded is not None:
            snapshot.update({
                "image": encoded["image"],
                "image_width": encoded["image_width"],
                "image_height": encoded["image_height"],
            })
        return {"ok": True, "snapshot": snapshot}

    def list_windows(self):
        return {"ok": True, "windows": self.visible_window_infos()}

    def ui_tree(self, params):
        """Return a bounded UIA projection for one window.

        This is an optional semantic observation path. Custom-drawn canvases
        often expose few useful elements, so snapshot() remains the fallback.
        """
        title = params.get("window_title_contains", params.get("title_contains", ""))
        exact = params.get("exact_title", "")
        pid = params.get("pid")
        window_hwnd = params.get("window_hwnd", params.get("hwnd"))
        if not title and not exact and pid is None and window_hwnd is None:
            raise AgentRequestError(
                "ui_tree requires a window matcher",
                kind="window_matcher_required",
                hint="Provide window_hwnd, window_title_contains, exact_title, or pid.",
            )
        info = self.find_window_info(
            title_contains=title,
            window_hwnd=window_hwnd,
            exact_title=exact,
            pid=pid,
        )
        try:
            inspector = BASE.UIAInspector()
            tree = inspector.elements_for_hwnd(
                int(info["hwnd"]),
                max_elements=int(params.get("max_elements", 200)),
                interactive_only=bool(params.get("interactive_only", False)),
                include_offscreen=bool(params.get("include_offscreen", False)),
                query=params.get("query"),
            )
        except Exception as error:
            raise AgentRequestError(
                "UI Automation could not inspect this window: %s" % error,
                kind="ui_automation_unavailable",
                details={"window": info},
                hint="Continue with snapshot() for visual control; UIA is optional and app-dependent.",
            )
        result = {
            "ok": True,
            "backend": "uia",
            "window": info,
            "coordinate_space": "screen_px",
            "captured_ms": now_ms(),
        }
        result.update(tree)
        if not tree["elements"]:
            result["hint"] = (
                "No matching visible UIA elements were exposed. This is common for canvas, "
                "game, remote-desktop, and some Electron surfaces; use snapshot()."
            )
        return result

    @staticmethod
    def _window_matcher_present(params):
        return any(
            params.get(key) is not None
            for key in (
                "window_hwnd", "hwnd", "window_title_contains",
                "title_contains", "exact_title", "pid",
            )
        )

    def _resolve_window_for_policy(self, params, bind=True, require_unique=True):
        """Resolve an explicit matcher or the daemon's last bound target."""
        params = params or {}
        if self._window_matcher_present(params):
            target = self.find_window_info(
                title_contains=params.get(
                    "window_title_contains", params.get("title_contains")
                ),
                window_hwnd=params.get("window_hwnd", params.get("hwnd")),
                exact_title=params.get("exact_title"),
                pid=params.get("pid"),
                include_minimized=True,
            )
            if (
                require_unique
                and params.get("window_hwnd", params.get("hwnd")) is None
                and int(target.get("match_count", 1)) > 1
            ):
                raise AgentRequestError(
                    "window matcher is ambiguous",
                    kind="window_match_ambiguous",
                    details={
                        "match_count": int(target.get("match_count", 1)),
                        "resolved_hwnd": int(target["hwnd"]),
                        "resolved_title": target.get("title"),
                    },
                    hint=(
                        "Call list_windows and pass a specific window_hwnd before "
                        "persisting or arranging the target."
                    ),
                )
        else:
            with self.window_policy_lock:
                bound = dict(self.bound_window or {})
            hwnd = bound.get("hwnd")
            with self.stage_lock:
                stage = dict(self.stage_config)
            title = stage.get("target_title_contains")
            if hwnd is None and stage.get("target_hwnd") is not None:
                hwnd = stage.get("target_hwnd")
            if hwnd is None and not title:
                raise AgentRequestError(
                    "window policy requires a matcher or an existing bound window",
                    kind="window_matcher_required",
                    hint=(
                        "Call list_windows and pass window_hwnd to prepare_window "
                        "once; subsequent window calls can reuse the binding."
                    ),
                )
            target = self.find_window_info(
                title_contains=title if hwnd is None else None,
                window_hwnd=int(hwnd) if hwnd is not None else None,
                include_minimized=True,
            )
            if (
                require_unique
                and hwnd is None
                and int(target.get("match_count", 1)) > 1
            ):
                raise AgentRequestError(
                    "configured stage target matches multiple windows",
                    kind="window_match_ambiguous",
                    details={"match_count": int(target.get("match_count", 1))},
                    hint="Pass a specific window_hwnd to prepare_window once.",
                )
        if bind:
            with self.window_policy_lock:
                self.bound_window = {
                    "hwnd": int(target["hwnd"]),
                    "title": target.get("title"),
                    "pid": int(target.get("pid", 0) or 0),
                }
        return target

    def _resolve_agent_window(self, params=None):
        params = params or {}
        with self.stage_lock:
            config = dict(self.stage_config)
        explicit_hwnd = params.get("agent_hwnd")
        explicit_title = params.get("agent_title_contains")
        explicit_identity = explicit_hwnd is not None or bool(explicit_title)
        if explicit_hwnd is not None:
            hwnd = explicit_hwnd
            title = explicit_title
        elif explicit_title:
            hwnd = None
            title = explicit_title
        else:
            hwnd = config.get("agent_hwnd")
            title = config.get("agent_title_contains")
        if hwnd is None and not title:
            return None
        try:
            return self.find_window_info(
                title_contains=title,
                window_hwnd=hwnd,
                include_minimized=True,
            )
        except WindowNotFoundError:
            if explicit_identity:
                raise
            return None

    def _foreground_classification(self, target, agent=None):
        fg_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
        fg_info = BASE.describe_window(fg_hwnd) if fg_hwnd else None
        with self.stage_lock:
            config = dict(self.stage_config)
        agent_hwnd = int(agent["hwnd"]) if agent else config.get("agent_hwnd")
        agent_title = str(config.get("agent_title_contains") or "").casefold()
        title_casefold = str((fg_info or {}).get("title") or "").casefold()
        if fg_hwnd and fg_hwnd == int(target["hwnd"]):
            role = "target"
        elif fg_hwnd and (
            (agent_hwnd is not None and fg_hwnd == int(agent_hwnd))
            or (agent_title and agent_title in title_casefold)
        ):
            role = "agent"
        elif fg_hwnd:
            role = "external"
        else:
            role = "none"
        return {
            "role": role,
            "hwnd": fg_hwnd,
            "info": fg_info,
            "rect": list((fg_info or {}).get("rect") or []),
            "title": (fg_info or {}).get("title"),
        }

    def _workspace_obstacles(self, target, agent=None):
        """Return titled windows above the target, excluding the agent panel."""
        infos = self.visible_window_infos()
        target_hwnd = int(target["hwnd"])
        agent_hwnd = int(agent["hwnd"]) if agent else None
        obstacles = []
        for info in infos:
            hwnd = int(info.get("hwnd", 0) or 0)
            if hwnd == target_hwnd:
                break
            if hwnd == agent_hwnd:
                continue
            if info.get("rect"):
                obstacles.append(dict(info))
        return obstacles

    def _bind_stage_window(self, target, agent=None, preferred_layout=None):
        with self.window_policy_lock:
            self.bound_window = {
                "hwnd": int(target["hwnd"]),
                "title": target.get("title"),
                "pid": int(target.get("pid", 0) or 0),
            }
        with self.stage_lock:
            config = dict(self.stage_config)
            config["target_hwnd"] = int(target["hwnd"])
            if agent is not None:
                config["agent_hwnd"] = int(agent["hwnd"])
            elif config.get("agent_hwnd") is not None:
                config["agent_hwnd"] = None
            if preferred_layout in ("left_half", "right_half"):
                config["preferred_layout"] = preferred_layout
            elif config.get("preferred_layout") not in ("left_half", "right_half"):
                config["preferred_layout"] = "right_half"
            self.stage_config = config
            self._stage_target_attempted = True
            self.stage_mode = None
            self.stage_resume_cursor = None
            self.stage_cursor_at_agent = False
        return config

    def window_status(self, params=None):
        params = params or {}
        target = self._resolve_window_for_policy(params, bind=False, require_unique=True)
        try:
            agent = self._resolve_agent_window(params)
        except Exception:
            agent = None
        work_area = self._work_area_bounds()
        layout = window_layout_state(target.get("rect"), work_area)
        foreground = self._foreground_classification(target, agent=agent)
        with self.stage_lock:
            config = dict(self.stage_config)
        with self.window_policy_lock:
            bound = dict(self.bound_window or {})
        return {
            "ok": True,
            "target": target,
            "bound_window": bound,
            "agent": agent,
            "work_area": work_area,
            "layout": layout,
            "foreground": foreground,
            "safe_focus_points": safe_caption_focus_points(target.get("rect")),
            "stage_config": {
                key: config.get(key)
                for key in (
                    "agent_title_contains", "target_title_contains",
                    "agent_hwnd", "target_hwnd", "preferred_layout",
                )
                if key in config
            },
        }

    def prepare_window(self, params):
        """Resolve, classify, arrange and optionally focus one target window."""
        params = params or {}
        target = self._resolve_window_for_policy(params, bind=True, require_unique=True)
        agent = self._resolve_agent_window(params)
        hwnd = int(target["hwnd"])
        if agent is not None and int(agent["hwnd"]) == hwnd:
            raise AgentRequestError(
                "agent and target resolve to the same window",
                kind="agent_target_same_window",
                hint="Provide a distinct agent panel window and target window.",
            )
        before_rect = list(target.get("rect") or [])
        work_area = self._work_area_bounds()
        before_layout = window_layout_state(before_rect, work_area)
        foreground_before = self._foreground_classification(target, agent=agent)
        with self.stage_lock:
            preferred = str(params.get(
                "preferred_layout",
                self.stage_config.get("preferred_layout", "right_half"),
            )).lower()
        if preferred not in ("left_half", "right_half"):
            raise ValueError("preferred_layout must be right_half or left_half")
        keep_valid = bool(params.get("keep_valid_layout", True))
        respect_fullscreen = bool(params.get("respect_fullscreen", True))
        dry_run = bool(params.get("dry_run", False))
        gap = int(params.get("gap", 0))
        occupied = {}
        obstacles = []
        plan_reason = None
        chosen_layout = None
        fullscreen_respected = bool(
            respect_fullscreen and before_layout["kind"] == "fullscreen"
        )
        if not fullscreen_respected and (
            agent is not None
            or not keep_valid
            or before_layout["kind"] not in ("left_half", "right_half")
        ):
            external_fg = foreground_before["role"] == "external"
            obstacles = self._workspace_obstacles(target, agent=agent)
            for layout_name in ("left_half", "right_half"):
                foreground_info = foreground_occupancy(
                    foreground_before["rect"],
                    work_area,
                    layout_name,
                ) if external_fg else {
                    "layout": layout_name,
                    "occupied": False,
                    "overlap_ratio": 0.0,
                    "candidate_rect": layout_rect(work_area, layout_name),
                }
                obstacle_matches = []
                for obstacle in obstacles:
                    match = foreground_occupancy(
                        obstacle.get("rect"),
                        work_area,
                        layout_name,
                    )
                    if match["occupied"]:
                        obstacle_matches.append({
                            "hwnd": int(obstacle.get("hwnd", 0) or 0),
                            "title": obstacle.get("title"),
                            "overlap_ratio": match["overlap_ratio"],
                        })
                occupied[layout_name] = {
                    "layout": layout_name,
                    "occupied": bool(
                        foreground_info["occupied"] or obstacle_matches
                    ),
                    "overlap_ratio": foreground_info["overlap_ratio"],
                    "candidate_rect": foreground_info["candidate_rect"],
                    "obstacles": obstacle_matches,
                }
        if fullscreen_respected:
            chosen_layout = "full"
            plan_reason = "fullscreen_respected"
        else:
            occupied_layouts = [
                name for name in ("left_half", "right_half")
                if (occupied.get(name) or {}).get("occupied")
            ]
            if agent is not None and occupied_layouts:
                return {
                    "ok": False,
                    "deferred": True,
                    "reason": "paired_workspace_occupied",
                    "occupied_layouts": occupied_layouts,
                    "target": target,
                    "work_area": work_area,
                    "layout_before": before_layout,
                    "foreground_before": foreground_before,
                    "obstacles": obstacles,
                    "occupancy": occupied,
                    "hint": (
                        "A full paired split needs both halves. Wait until the "
                        "external foreground/obstacle leaves before arranging."
                    ),
                }
            if keep_valid and before_layout["kind"] in ("left_half", "right_half"):
                chosen_layout = before_layout["kind"]
                plan_reason = "valid_layout_preserved"
            else:
                chosen_layout, plan_reason = choose_unoccupied_layout(
                    preferred, occupied
                )
                if chosen_layout is None:
                    return {
                        "ok": False,
                        "deferred": True,
                        "reason": plan_reason,
                        "target": target,
                        "work_area": work_area,
                        "layout_before": before_layout,
                        "foreground_before": foreground_before,
                        "obstacles": obstacles,
                        "occupancy": occupied,
                        "hint": (
                            "An external foreground window covers both half-screen "
                            "candidates; wait or let the human finish before arranging."
                        ),
                    }
        planned_rect = None
        if chosen_layout in ("left_half", "right_half"):
            planned_rect = layout_rect(work_area, chosen_layout, gap=gap)
        if dry_run:
            self._bind_stage_window(target, agent=agent, preferred_layout=chosen_layout)
            return {
                "ok": True,
                "dry_run": True,
                "reason": plan_reason,
                "target": target,
                "work_area": work_area,
                "layout_before": before_layout,
                "chosen_layout": chosen_layout,
                "planned_rect": planned_rect,
                "foreground_before": foreground_before,
                "obstacles": obstacles,
                "occupancy": occupied,
            }
        arrangement = None
        if chosen_layout in ("left_half", "right_half") and plan_reason != "valid_layout_preserved":
            arrangement = self.arrange_window({
                "window_hwnd": hwnd,
                "layout": chosen_layout,
                "gap": gap,
            })
            target_after = arrangement.get("target") or BASE.describe_window(hwnd)
            arranged = True
        else:
            target_after = BASE.describe_window(hwnd)
            arranged = False
        after_rect = list(target_after.get("rect") or [])
        after_layout = window_layout_state(after_rect, work_area)
        effective = bool(
            chosen_layout == "full"
            and after_layout["kind"] == "fullscreen"
            or chosen_layout in ("left_half", "right_half")
            and after_layout["kind"] == chosen_layout
        )
        stage_config = self._bind_stage_window(
            target_after,
            agent=agent,
            preferred_layout=chosen_layout,
        )
        agent_after = None
        planned_agent_rect = None
        split_fit = None
        partition = None
        partition_ok = True
        agent_placed = None
        if (
            effective
            and chosen_layout in ("left_half", "right_half")
            and agent is not None
        ):
            agent_placed, planned_agent_rect, split_fit = self._place_agent(
                int(agent["hwnd"]),
                hwnd,
                stage_config,
                "split",
                target_rect=after_rect,
            )
            time.sleep(0.08)
            agent_placed, planned_agent_rect, split_fit, target_after = (
                self._reconcile_split_placement(
                    int(agent["hwnd"]),
                    hwnd,
                    stage_config,
                    "split",
                    hwnd,
                    agent_placed,
                    planned_agent_rect,
                    split_fit,
                )
            )
            target_after = target_after or BASE.describe_window(hwnd)
            agent_after = BASE.describe_window(int(agent["hwnd"]))
            after_rect = list(target_after.get("rect") or [])
            after_layout = window_layout_state(after_rect, work_area)
            partition = two_window_partition_metrics(
                agent_after.get("rect"),
                target_after.get("rect"),
                work_area,
            )
            split_fit = dict(split_fit or {})
            split_fit["observed_partition"] = partition
            split_fit["observed_no_overlap"] = bool(
                partition.get("no_overlap")
            )
            split_fit["observed_full_coverage"] = bool(
                partition.get("covered")
            )
            split_fit["observed_coverage_ratio"] = partition.get(
                "coverage_ratio"
            )
            split_fit["observed_horizontal_gap_px"] = partition.get(
                "horizontal_gap_px"
            )
            partition_ok = bool(partition.get("ok"))
        focus_result = None
        if params.get("focus") and effective and partition_ok:
            focus_result = self._focus_window_internal(
                target_after,
                agent=agent,
                params=params,
            )
        result = {
            "ok": bool(
                effective
                and partition_ok
                and (arrangement is None or arrangement.get("ok", True))
            ),
            "reason": plan_reason,
            "arranged": arranged,
            "mode": "fullscreen" if chosen_layout == "full" else "split",
            "chosen_layout": chosen_layout,
            "planned_rect": planned_rect,
            "target_before": target,
            "target_after": target_after,
            "work_area": work_area,
            "layout_before": before_layout,
            "layout_after": after_layout,
            "foreground_before": foreground_before,
            "obstacles": obstacles,
            "occupancy": occupied,
            "arrangement": arrangement,
            "agent_before": agent,
            "agent_after": agent_after,
            "agent_placed": agent_placed,
            "planned_agent_rect": planned_agent_rect,
            "split_fit": split_fit,
            "partition": partition,
            "focus": focus_result,
        }
        if not result["ok"]:
            result["hint"] = (
                "The observed target geometry or two-window partition did not "
                "satisfy the selected policy. Inspect layout_after, partition, "
                "and arrangement before continuing."
            )
        return result

    def _focus_window_internal(self, target, agent=None, params=None):
        params = params or {}
        hwnd = int(target["hwnd"])
        foreground = self._foreground_classification(target, agent=agent)
        if foreground["role"] == "target":
            return {
                "ok": True,
                "focused": True,
                "method": "already_foreground",
                "foreground": foreground,
            }
        allow_steal = bool(
            params.get("allow_foreground_steal")
            or params.get("respect_external_foreground") is False
        )
        if foreground["role"] == "external" and not allow_steal:
            return {
                "ok": False,
                "deferred": True,
                "reason": "external_foreground_active",
                "foreground": foreground,
            }
        focus_method = str(params.get("focus_method", "visible_click")).lower()
        if focus_method == "set_foreground":
            if foreground["role"] == "external" and not allow_steal:
                return {
                    "ok": False,
                    "deferred": True,
                    "reason": "external_foreground_active",
                    "foreground": foreground,
                }
            force_foreground(hwnd)
            current = self._foreground_classification(target, agent=agent)
            return {
                "ok": current["role"] == "target",
                "focused": current["role"] == "target",
                "method": "set_foreground",
                "foreground": current,
            }
        rect_before = list(BASE.describe_window(hwnd).get("rect") or [])
        points = safe_caption_focus_points(rect_before)
        selected = None
        for point in points:
            if root_window_at(point[0], point[1]) == hwnd:
                selected = point
                break
        if selected is None:
            if allow_steal:
                force_foreground(hwnd)
                current = self._foreground_classification(target, agent=agent)
                return {
                    "ok": current["role"] == "target",
                    "focused": current["role"] == "target",
                    "method": "set_foreground_fallback",
                    "foreground": current,
                }
            return {
                "ok": False,
                "deferred": True,
                "reason": "no_visible_caption_focus_point",
                "foreground": foreground,
                "candidate_points": points,
            }
        self.begin_agent_input()
        try:
            self._raise_if_draft_pending("before_focus_click")
            draft_check = self._draft_check("during_focus_click")
            telemetry = instrumented_move_to(
                float(selected[0]),
                float(selected[1]),
                float(params.get("focus_move_duration", 0.3)),
                settle_ms=float(params.get("focus_settle_ms", 80.0)),
                deviation_tolerance=20.0,
                final_tolerance=8.0,
                interrupt_check=draft_check,
            )
            current_fg = self._foreground_classification(target, agent=agent)
            rect_now = list(BASE.describe_window(hwnd).get("rect") or [])
            if (
                not telemetry.get("pointer_on_target")
                or current_fg["role"] == "external"
                or rect_now != rect_before
                or root_window_at(selected[0], selected[1]) != hwnd
            ):
                return {
                    "ok": False,
                    "deferred": True,
                    "reason": "focus_click_suppressed",
                    "point": selected,
                    "motion": telemetry,
                    "foreground": current_fg,
                    "rect_before": rect_before,
                    "rect_now": rect_now,
                }
            draft_check()
            BASE.mouse_button("left", count=1, interval=0.08)
            time.sleep(0.18)
        finally:
            self.end_agent_input()
        current = self._foreground_classification(target, agent=agent)
        return {
            "ok": current["role"] == "target",
            "focused": current["role"] == "target",
            "method": "visible_caption_click",
            "point": selected,
            "motion": telemetry,
            "foreground": current,
        }

    def focus_window(self, params):
        params = params or {}
        target = self._resolve_window_for_policy(params, bind=True, require_unique=True)
        agent = self._resolve_agent_window(params)
        self._bind_stage_window(target, agent=agent)
        return self._focus_window_internal(target, agent=agent, params=params)

    def activate_window(self, params):
        title = str(params.get("title_contains", "")).strip()
        pid = params.get("pid")
        exact = str(params.get("exact_title", "")).strip()
        window_hwnd = params.get("window_hwnd", params.get("hwnd"))
        if not title and not exact and pid is None and window_hwnd is None:
            raise AgentRequestError(
                "activate_window requires a window matcher",
                kind="window_matcher_required",
                hint="Provide hwnd/window_hwnd, title_contains, exact_title, or pid.",
            )
        match = self.find_window_info(
            title_contains=title,
            window_hwnd=window_hwnd,
            exact_title=exact,
            pid=pid,
        )
        hwnd = int(match["hwnd"])
        before = int(BASE.user32.GetForegroundWindow() or 0)
        force_foreground(hwnd)
        deadline = time.monotonic() + 1.2
        while time.monotonic() < deadline:
            if int(BASE.user32.GetForegroundWindow() or 0) == hwnd:
                break
            time.sleep(0.04)
        current = int(BASE.user32.GetForegroundWindow() or 0)
        after = BASE.describe_window(current)
        return {
            "ok": current == hwnd or bool(BASE.describe_window(hwnd).get("foreground")),
            "target": BASE.describe_window(hwnd),
            "before_hwnd": before,
            "foreground": after,
        }

    def arrange_window(self, params):
        """Place a window without changing foreground or sending mouse input."""
        title = params.get("title_contains")
        exact = params.get("exact_title")
        pid = params.get("pid")
        window_hwnd = params.get("window_hwnd", params.get("hwnd"))
        if not title and not exact and pid is None and window_hwnd is None:
            raise AgentRequestError(
                "arrange_window requires a window matcher",
                kind="window_matcher_required",
                hint="Provide hwnd/window_hwnd, title_contains, exact_title, or pid.",
            )
        target = self.find_window_info(
            title_contains=title,
            window_hwnd=window_hwnd,
            exact_title=exact,
            pid=pid,
        )
        hwnd = int(target["hwnd"])
        before = list(target.get("rect") or [])
        foreground_before_hwnd = int(BASE.user32.GetForegroundWindow() or 0)

        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        work = RECT()
        user32 = BASE.user32
        try:
            ok_work = user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
        except Exception:
            ok_work = False
        if ok_work:
            wa_left, wa_top, wa_right, wa_bottom = int(work.left), int(work.top), int(work.right), int(work.bottom)
        else:
            wa_left, wa_top = 0, 0
            wa_right, wa_bottom = int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1))
        layout = str(params.get("layout", "right_half")).lower()
        gap = int(params.get("gap", 0))
        work_width = wa_right - wa_left - gap * 2
        work_height = wa_bottom - wa_top - gap * 2
        half = work_width // 2
        layouts = {
            "left_half": [wa_left + gap, wa_top + gap, half],
            "right_half": [wa_left + gap + work_width - half, wa_top + gap, half],
            "full": [wa_left + gap, wa_top + gap, work_width],
        }
        if layout not in layouts:
            raise AgentRequestError(
                "unknown layout: %s" % layout,
                kind="invalid_layout",
                details={"layout": layout, "allowed_layouts": sorted(layouts)},
                hint="Use left_half, right_half, or full.",
            )
        x, y, width = layouts[layout]
        height = work_height
        minimized_restore = restore_minimized_without_activation(user32, hwnd)
        restore_state = restore_maximized_without_activation(user32, hwnd)
        if restore_state["restored"]:
            time.sleep(0.05)
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020
        SWP_SHOWWINDOW = 0x0040
        placed = user32.SetWindowPos(hwnd, 0, x, y, width, height, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
        time.sleep(0.2)
        after = BASE.describe_window(hwnd)
        after_rect = list(after.get("rect") or [])
        # Some apps enforce a minimum width larger than the requested half.
        # Reposition using the actual size so a right-half layout still remains
        # fully inside the work area instead of overflowing past its right edge.
        if placed and len(after_rect) == 4 and after_rect[2] > wa_right and layout == "right_half":
            actual_width = after_rect[2] - after_rect[0]
            actual_height = after_rect[3] - after_rect[1]
            fitted_x = max(wa_left, wa_right - actual_width)
            placed = user32.SetWindowPos(hwnd, 0, fitted_x, wa_top, actual_width, actual_height, SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED | SWP_SHOWWINDOW)
            time.sleep(0.15)
            after = BASE.describe_window(hwnd)
        after_rect = list(after.get("rect") or [])
        work_area = [wa_left, wa_top, wa_right, wa_bottom]
        placement_effective = rect_fits_arrangement(after_rect, work_area, layout)
        foreground_after_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
        response = {
            "ok": bool(placed and placement_effective),
            "layout": layout,
            "rect_before": before,
            "rect_after": after_rect,
            "work_area": work_area,
            "placement_effective": bool(placement_effective),
            "minimized_restore": minimized_restore,
            "maximized_restore": restore_state,
            "foreground_before_hwnd": foreground_before_hwnd,
            "foreground_after_hwnd": foreground_after_hwnd,
            "foreground_changed": bool(foreground_after_hwnd != foreground_before_hwnd),
            "target": after,
        }
        if not response["ok"]:
            response["hint"] = (
                "The observed window rectangle does not satisfy the requested layout. "
                "Read placement_effective, target.rect, and maximized_restore before retrying."
            )
        return response

    def configure_stage(self, params):
        with self.stage_lock:
            config = dict(self.stage_config)
            for key in ("agent_title_contains", "target_title_contains"):
                if key in params and str(params[key]).strip():
                    config[key] = str(params[key]).strip()
            for key in ("agent_hwnd", "target_hwnd"):
                if key in params:
                    value = params.get(key)
                    config[key] = None if value is None else int(value)
                    if config[key] is not None and config[key] <= 0:
                        raise ValueError("%s must be a positive window handle" % key)
            if "preferred_layout" in params:
                preferred = str(params["preferred_layout"]).strip().lower()
                if preferred not in ("right_half", "left_half"):
                    raise ValueError("preferred_layout must be right_half or left_half")
                config["preferred_layout"] = preferred
            if "agent_size" in params:
                size = [int(v) for v in params["agent_size"]]
                if len(size) != 2 or size[0] < 200 or size[1] < 200:
                    raise ValueError("agent_size must be [width>=200, height>=200]")
                config["agent_size"] = size
            if "agent_position" in params:
                pos = [int(v) for v in params["agent_position"]]
                if len(pos) != 2:
                    raise ValueError("agent_position must be [x,y]")
                config["agent_position"] = pos
                config["agent_anchor"] = "custom"
            if "agent_anchor" in params:
                anchor = str(params["agent_anchor"]).strip().lower()
                if anchor not in ("bottom_left", "custom"):
                    raise ValueError("agent_anchor must be bottom_left or custom")
                config["agent_anchor"] = anchor
            if "agent_margins" in params:
                margins = [int(v) for v in params["agent_margins"]]
                if len(margins) != 2 or margins[0] < 0 or margins[1] < 0:
                    raise ValueError("agent_margins must be [x>=0,y>=0]")
                config["agent_margins"] = margins
            self.stage_config = config
            self._stage_target_attempted = False
            self.stage_mode = None
            self.stage_resume_cursor = None
            self.stage_cursor_at_agent = False
            return {"ok": True, "config": dict(config)}

    def _work_area_bounds(self):
        class RECT(ctypes.Structure):
            _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

        work = RECT()
        try:
            ok = BASE.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
        except Exception:
            ok = False
        if ok:
            return [int(work.left), int(work.top), int(work.right), int(work.bottom)]
        return [0, 0, int(BASE.user32.GetSystemMetrics(0)), int(BASE.user32.GetSystemMetrics(1))]

    def _is_fullscreen_rect(self, rect, work_area):
        return policy_rect_is_fullscreen(rect, work_area)

    def _agent_rect(self, config):
        width, height = [int(v) for v in config["agent_size"]]
        anchor = str(config.get("agent_anchor", "custom")).lower()
        if anchor == "bottom_left":
            class RECT(ctypes.Structure):
                _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

            work = RECT()
            ok = False
            try:
                ok = BASE.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(work), 0)
            except Exception:
                ok = False
            if ok:
                wa_left, wa_bottom = int(work.left), int(work.bottom)
            else:
                wa_left, wa_bottom = 0, int(BASE.user32.GetSystemMetrics(1))
            margin_x, margin_y = [int(v) for v in config.get("agent_margins", [40, 40])]
            x = wa_left + margin_x
            y = wa_bottom - height - margin_y
            return x, y, width, height
        x, y = [int(v) for v in config["agent_position"]]
        return x, y, width, height

    def _stage_windows(self):
        with self.stage_lock:
            config = dict(self.stage_config)
        if (
            not config.get("agent_title_contains")
            and config.get("agent_hwnd") is None
        ) or (
            not config.get("target_title_contains")
            and config.get("target_hwnd") is None
        ):
            raise AgentRequestError(
                "stage requires agent and target window identity",
                kind="stage_not_configured",
                hint=(
                    "Call configure_stage or prepare_window with agent/target window "
                    "handles or title matchers before using stage methods."
                ),
            )
        agent = self.find_window_info(
            title_contains=config.get("agent_title_contains"),
            window_hwnd=config.get("agent_hwnd"),
            include_minimized=True,
        )
        target = self.find_window_info(
            title_contains=config.get("target_title_contains"),
            window_hwnd=config.get("target_hwnd"),
            include_minimized=True,
        )
        if int(agent["hwnd"]) == int(target["hwnd"]):
            raise AgentRequestError(
                "stage agent and target resolve to the same window",
                kind="agent_target_same_window",
                hint="Configure distinct agent and target window identities.",
            )
        return config, agent, target

    def _place_agent(
        self,
        agent_hwnd,
        insert_after_hwnd,
        config,
        mode,
        target_rect=None,
        preserve_zorder=False,
    ):
        split_fit = None
        if mode == "split":
            work_area = self._work_area_bounds()
            planned_split, split_fit = compute_split_agent_rect(work_area, target_rect)
            x, y, right, bottom = planned_split
            width = right - x
            height = bottom - y
        else:
            x, y, width, height = self._agent_rect(config)
        minimized_restore = restore_minimized_without_activation(
            BASE.user32, agent_hwnd
        )
        maximized_restore = restore_maximized_without_activation(
            BASE.user32, agent_hwnd
        )
        if minimized_restore.get("restored") or maximized_restore.get("restored"):
            time.sleep(0.05)
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        SWP_NOZORDER = 0x0004 if preserve_zorder else 0
        placed = BASE.user32.SetWindowPos(
            int(agent_hwnd), int(insert_after_hwnd), int(x), int(y), int(width), int(height),
            SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOZORDER,
        )
        if split_fit is not None:
            split_fit = dict(split_fit)
            split_fit["agent_restore"] = {
                "minimized": minimized_restore,
                "maximized": maximized_restore,
            }
        return bool(placed), [int(x), int(y), int(x) + int(width), int(y) + int(height)], split_fit

    def _reconcile_split_placement(
        self, agent_hwnd, insert_after_hwnd, config, mode, target_hwnd,
        placed, planned_rect, split_fit,
    ):
        """Re-apply split until the observed windows cover the workspace without overlap."""
        if mode != "split" or split_fit is None or target_hwnd is None:
            return placed, planned_rect, split_fit, None
        target_live = BASE.describe_window(int(target_hwnd))
        work_area = self._work_area_bounds()
        replanned, refreshed_fit = compute_split_agent_rect(work_area, target_live.get("rect"))
        refreshed_fit = dict(refreshed_fit)
        if split_fit.get("agent_restore") is not None:
            refreshed_fit["agent_restore"] = split_fit["agent_restore"]
        agent_live = BASE.describe_window(int(agent_hwnd))
        partition = two_window_partition_metrics(
            agent_live.get("rect"),
            target_live.get("rect"),
            work_area,
        )

        def with_observed_partition(fit, metrics):
            enriched = dict(fit or {})
            enriched["observed_partition"] = metrics
            enriched["observed_overlap_px"] = int(
                metrics.get("horizontal_overlap_px", 0)
            )
            enriched["observed_no_overlap"] = bool(
                metrics.get("no_overlap")
            )
            enriched["observed_full_coverage"] = bool(
                metrics.get("covered")
            )
            enriched["observed_coverage_ratio"] = metrics.get(
                "coverage_ratio"
            )
            enriched["observed_horizontal_gap_px"] = metrics.get(
                "horizontal_gap_px"
            )
            return enriched

        refreshed_fit = with_observed_partition(refreshed_fit, partition)
        needs_refresh = replanned != planned_rect
        if refreshed_fit.get("adaptive") and not partition.get("ok"):
            needs_refresh = True
        if not needs_refresh:
            return placed, planned_rect, refreshed_fit, target_live
        replanted = False
        for _attempt in range(2):
            replanted, replanned, refreshed_fit = self._place_agent(
                agent_hwnd,
                insert_after_hwnd,
                config,
                mode,
                target_rect=target_live.get("rect"),
            )
            time.sleep(0.10)
            agent_live = BASE.describe_window(int(agent_hwnd))
            target_live = BASE.describe_window(int(target_hwnd))
            partition = two_window_partition_metrics(
                agent_live.get("rect"),
                target_live.get("rect"),
                work_area,
            )
            refreshed_fit = with_observed_partition(
                refreshed_fit, partition
            )
            if partition.get("ok"):
                break
        return (
            bool(placed and replanted),
            replanned,
            refreshed_fit,
            target_live,
        )

    def _move_pointer_smooth(self, target, minimum_duration=0.15):
        start = BASE.cursor_position()
        tx, ty = int(round(target[0])), int(round(target[1]))
        distance = math.hypot(tx - start[0], ty - start[1])
        duration = max(float(minimum_duration), distance / 2100.0) if distance > 0.5 else 0.0
        if duration > 0:
            BASE.move_cursor(tx, ty, duration=duration)
        end = BASE.cursor_position()
        return {
            "from": [int(start[0]), int(start[1])],
            "to": [int(end[0]), int(end[1])],
            "planned": [tx, ty],
            "distance_px": round(distance, 2),
            "duration_ms": round(duration * 1000.0, 2),
        }

    def _agent_hover_point(self, rect):
        left, top, right, bottom = [int(v) for v in rect]
        return [left + max(1, (right - left)) // 2, top + max(1, (bottom - top)) * 55 // 100]

    def _sync_followed_right_target(self, agent=None):
        with self.stage_lock:
            config = dict(self.stage_config)
        if not config.get("follow_right_half"):
            return None
        if agent is None:
            agent = self.find_window_info(
                title_contains=config.get("agent_title_contains"),
                window_hwnd=config.get("agent_hwnd"),
                include_minimized=True,
            )
        agent_hwnd = int(agent["hwnd"])
        work_area = self._work_area_bounds()
        follower_status = self.workspace_follower_status()
        current_mode = follower_status.get("current_mode")
        current_target = follower_status.get("current_target_hwnd")
        selection = select_follow_workspace_mode(
            self.visible_window_infos(),
            work_area,
            foreground_hwnd=self.foreground_hwnd(),
            agent_hwnd=agent_hwnd,
            edge_tolerance=int(config.get("right_edge_tolerance", 40)),
            min_agent_width=200,
            keep_fullscreen=current_mode == "fullscreen" and bool(
                follower_status.get("running")
            ),
            fullscreen_hwnd=(
                current_target if current_mode == "fullscreen" else None
            ),
        )
        if selection is None:
            return {
                "configured": True,
                "changed": False,
                "reason": "no_right_anchored_window",
            }
        target = selection["window"]
        target_hwnd = int(target["hwnd"])
        with self.stage_lock:
            previous = self.stage_config.get("target_hwnd")
            self.stage_config["agent_hwnd"] = agent_hwnd
            self.stage_config["target_hwnd"] = target_hwnd
            if selection["mode"] == "split":
                self.stage_config["preferred_layout"] = "right_half"
            changed = previous != target_hwnd
            if changed:
                self._stage_target_attempted = True
                self.stage_mode = (
                    "fullscreen"
                    if selection["mode"] == "fullscreen"
                    else "split"
                )
                self.stage_resume_cursor = None
                self.stage_cursor_at_agent = False
        return {
            "configured": True,
            "changed": bool(changed),
            "mode": selection["mode"],
            "target_hwnd": target_hwnd,
            "target_title": target.get("title"),
            "target_rect": target.get("rect"),
            "agent_complement_rect": selection.get("agent_complement_rect"),
            "selection": selection,
        }

    def execution_stage(self, params=None):
        """Position configured stage windows for the execution phase."""
        params = params or {}
        follow_sync = self._sync_followed_right_target()
        config, agent, target = self._stage_windows()
        agent_hwnd = int(agent["hwnd"])
        target_hwnd = int(target["hwnd"])
        before_fg = int(BASE.user32.GetForegroundWindow() or 0)
        foreground_before = self._foreground_classification(target, agent=agent)
        allow_takeover = bool(
            params.get("allow_foreground_takeover", False)
            or params.get("respect_external_foreground") is False
        )
        if foreground_before["role"] == "external" and not allow_takeover:
            return {
                "ok": False,
                "deferred": True,
                "deferred_reason": "external_foreground_active",
                "mode": "deferred",
                "foreground_before": foreground_before,
                "foreground_before_hwnd": before_fg,
                "agent_before": agent,
                "target_after": BASE.describe_window(target_hwnd),
                "config": config,
            }
        with self.stage_lock:
            already_attempted = bool(self._stage_target_attempted)
        work_area = self._work_area_bounds()
        target_before = BASE.describe_window(target_hwnd)
        layout_before = window_layout_state(target_before.get("rect"), work_area)
        target_arranged = None
        repair_reason = None
        preferred_layout = str(
            config.get("preferred_layout", "right_half")
        ).lower()
        if preferred_layout not in ("left_half", "right_half"):
            preferred_layout = "right_half"
        retry_layout = bool(params.get("retry_layout"))
        respect_fullscreen = bool(params.get("respect_fullscreen", True))
        should_arrange = False
        if retry_layout:
            should_arrange = True
            repair_reason = "explicit_retry_layout"
        elif not already_attempted:
            if layout_before["kind"] == "fullscreen" and respect_fullscreen:
                repair_reason = "fullscreen_respected"
            else:
                should_arrange = True
                repair_reason = "first_stage_layout"
        elif layout_before["needs_repair"]:
            if layout_before["kind"] == "fullscreen" and respect_fullscreen:
                repair_reason = "fullscreen_respected"
            else:
                should_arrange = True
                repair_reason = "window_layout_repaired"
        if should_arrange:
            target_arranged = self.arrange_window({
                "window_hwnd": target_hwnd,
                "layout": preferred_layout,
                "gap": 0,
            })
            with self.stage_lock:
                self._stage_target_attempted = True
            time.sleep(0.25)
        elif not already_attempted:
            with self.stage_lock:
                self._stage_target_attempted = True
        target_after = BASE.describe_window(target_hwnd)
        layout_after = window_layout_state(target_after.get("rect"), work_area)
        fullscreen = layout_after["kind"] == "fullscreen"
        mode = "fullscreen" if fullscreen else "split"
        agent_restore = restore_minimized_without_activation(
            BASE.user32, agent_hwnd
        )
        placed, planned_rect, split_fit = self._place_agent(
            agent_hwnd, target_hwnd, config, mode, target_rect=target_after.get("rect")
        )
        time.sleep(0.08)
        foreground_now = self._foreground_classification(target, agent=agent)
        if foreground_now["role"] == "external" and not allow_takeover:
            return {
                "ok": False,
                "deferred": True,
                "deferred_reason": "external_foreground_active",
                "mode": "deferred",
                "foreground_before": foreground_before,
                "foreground_now": foreground_now,
                "agent_before": agent,
                "agent_after": BASE.describe_window(agent_hwnd),
                "target_after": target_after,
                "config": config,
            }
        force_foreground(target_hwnd)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and int(BASE.user32.GetForegroundWindow() or 0) != target_hwnd:
            time.sleep(0.03)
        placed, planned_rect, split_fit, refreshed_target = self._reconcile_split_placement(
            agent_hwnd, target_hwnd, config, mode, target_hwnd,
            placed, planned_rect, split_fit,
        )
        if refreshed_target is not None:
            target_after = refreshed_target
        cursor_restore = None
        if self.stage_cursor_at_agent and self.stage_resume_cursor is not None:
            cursor_restore = self._move_pointer_smooth(self.stage_resume_cursor, minimum_duration=0.15)
            self.stage_cursor_at_agent = False
        agent_after = BASE.describe_window(agent_hwnd)
        target_after = BASE.describe_window(target_hwnd)
        current_fg = int(BASE.user32.GetForegroundWindow() or 0)
        split_fit_ok = True
        if split_fit is not None:
            partition = two_window_partition_metrics(
                agent_after.get("rect"),
                target_after.get("rect"),
                work_area,
            )
            split_fit = dict(split_fit)
            split_fit["observed_partition"] = partition
            split_fit["observed_overlap_px"] = int(
                partition.get("horizontal_overlap_px", 0)
            )
            split_fit["observed_no_overlap"] = bool(
                partition.get("no_overlap")
            )
            split_fit["observed_full_coverage"] = bool(
                partition.get("covered")
            )
            split_fit["observed_coverage_ratio"] = partition.get(
                "coverage_ratio"
            )
            split_fit["observed_horizontal_gap_px"] = partition.get(
                "horizontal_gap_px"
            )
            split_fit_ok = bool(partition.get("ok"))
        with self.stage_lock:
            self.stage_mode = mode
        return {
            "ok": bool(placed) and current_fg == target_hwnd and split_fit_ok,
            "mode": mode,
            "target_fullscreen": fullscreen,
            "target_layout_before": layout_before,
            "target_layout_after": layout_after,
            "layout_decision": repair_reason,
            "agent_minimized_restore": agent_restore,
            "target_arranged": target_arranged,
            "planned_agent_rect": planned_rect,
            "split_fit": split_fit,
            "cursor_restore": cursor_restore,
            "foreground_before_hwnd": before_fg,
            "foreground_before": foreground_before,
            "foreground_after_hwnd": current_fg,
            "foreground_after_title": BASE.window_title(current_fg) if current_fg else "",
            "agent_before": agent,
            "agent_after": agent_after,
            "target_after": target_after,
            "config": config,
            "workspace_follow_sync": follow_sync,
        }

    def thinking_stage(self, params=None):
        """Position and focus the configured stage windows for the thinking phase."""
        follow_sync = self._sync_followed_right_target()
        with self.stage_lock:
            config = dict(self.stage_config)
        agent = self.find_window_info(
            title_contains=config.get("agent_title_contains"),
            window_hwnd=config.get("agent_hwnd"),
            include_minimized=True,
        )
        try:
            target = self.find_window_info(
                title_contains=config.get("target_title_contains"),
                window_hwnd=config.get("target_hwnd"),
                include_minimized=True,
            )
        except Exception:
            target = None
        agent_hwnd = int(agent["hwnd"])
        before_fg = int(BASE.user32.GetForegroundWindow() or 0)
        foreground_before = self._foreground_classification(
            target or {"hwnd": 0}, agent=agent
        )
        allow_takeover = bool(
            params.get("allow_foreground_takeover", False)
            or params.get("respect_external_foreground") is False
        )
        if foreground_before["role"] == "external" and not allow_takeover:
            return {
                "ok": False,
                "deferred": True,
                "deferred_reason": "external_foreground_active",
                "mode": "deferred",
                "display_mode": "yielded_external_foreground",
                "foreground_before": foreground_before,
                "foreground_before_hwnd": before_fg,
                "foreground_after_hwnd": before_fg,
                "foreground_after_title": (foreground_before.get("info") or {}).get("title"),
                "agent_after": BASE.describe_window(agent_hwnd),
                "target_after": (
                    BASE.describe_window(int(target["hwnd"])) if target else None
                ),
                "target": target,
                "config": config,
            }
        cursor_before = BASE.cursor_position()
        if not self.stage_cursor_at_agent:
            self.stage_resume_cursor = [int(cursor_before[0]), int(cursor_before[1])]
        work_area = self._work_area_bounds()
        if target is None:
            mode = "no_target"
            target_rect = None
        else:
            target_live = BASE.describe_window(int(target["hwnd"]))
            target_rect = target_live.get("rect")
            mode = "fullscreen" if self._is_fullscreen_rect(target_rect, work_area) else "split"
        if mode in ("fullscreen", "no_target"):
            # Show the compact panel above a fullscreen target without taking
            # keyboard focus; focus loss can make some fullscreen apps exit.
            # Snap/maximized agent windows ignore a simultaneous move+resize.
            # Explicit SW_RESTORE clears the snap state; focus is immediately
            # returned to the fullscreen target below before exposing the agent.
            BASE.user32.ShowWindow(agent_hwnd, 9)  # SW_RESTORE
            time.sleep(0.05)
            if mode == "fullscreen" and target is not None:
                force_foreground(int(target["hwnd"]))
                time.sleep(0.05)
            placed, planned_rect, split_fit = self._place_agent(
                agent_hwnd, -1, config, mode, target_rect=target_rect
            )
            display_mode = "topmost_no_activate"
        else:
            force_foreground(agent_hwnd)
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and int(BASE.user32.GetForegroundWindow() or 0) != agent_hwnd:
                time.sleep(0.03)
            # Geometry must be applied after SW_RESTORE, otherwise ShowWindow()
            # restores the previous normal-window rect and overrides this placement.
            placed, planned_rect, split_fit = self._place_agent(
                agent_hwnd, -2, config, mode, target_rect=target_rect
            )  # HWND_NOTOPMOST
            display_mode = "active_foreground"
        time.sleep(0.05)
        if mode == "split" and target is not None:
            placed, planned_rect, split_fit, _ = self._reconcile_split_placement(
                agent_hwnd, -2, config, mode, int(target["hwnd"]),
                placed, planned_rect, split_fit,
            )
        agent_after = BASE.describe_window(agent_hwnd)
        target_after = None
        split_fit_ok = True
        if target is not None:
            target_after = BASE.describe_window(int(target["hwnd"]))
        if split_fit is not None:
            partition = two_window_partition_metrics(
                agent_after.get("rect"),
                (target_after or {}).get("rect"),
                work_area,
            )
            split_fit = dict(split_fit)
            split_fit["observed_partition"] = partition
            split_fit["observed_overlap_px"] = int(
                partition.get("horizontal_overlap_px", 0)
            )
            split_fit["observed_no_overlap"] = bool(
                partition.get("no_overlap")
            )
            split_fit["observed_full_coverage"] = bool(
                partition.get("covered")
            )
            split_fit["observed_coverage_ratio"] = partition.get(
                "coverage_ratio"
            )
            split_fit["observed_horizontal_gap_px"] = partition.get(
                "horizontal_gap_px"
            )
            split_fit_ok = bool(partition.get("ok"))
        if not split_fit_ok:
            current_fg = int(BASE.user32.GetForegroundWindow() or 0)
            with self.stage_lock:
                self.stage_mode = mode
            return {
                "ok": False,
                "geometry_failed": True,
                "mode": mode,
                "display_mode": "split_geometry_invalid",
                "planned_agent_rect": planned_rect,
                "split_fit": split_fit,
                "cursor_before": [int(cursor_before[0]), int(cursor_before[1])],
                "cursor_move": None,
                "foreground_before_hwnd": before_fg,
                "foreground_after_hwnd": current_fg,
                "foreground_after_title": BASE.window_title(current_fg) if current_fg else "",
                "agent_after": agent_after,
                "target_after": target_after,
                "target": target,
                "config": config,
                "workspace_follow_sync": follow_sync,
            }
        hover_point = self._agent_hover_point(agent_after.get("rect"))
        cursor_move = self._move_pointer_smooth(hover_point, minimum_duration=0.15)
        self.stage_cursor_at_agent = True
        current_fg = int(BASE.user32.GetForegroundWindow() or 0)
        with self.stage_lock:
            self.stage_mode = mode
        return {
            "ok": bool(placed) and split_fit_ok and (mode in ("fullscreen", "no_target") or current_fg == agent_hwnd),
            "mode": mode,
            "display_mode": display_mode,
            "planned_agent_rect": planned_rect,
            "split_fit": split_fit,
            "cursor_before": [int(cursor_before[0]), int(cursor_before[1])],
            "cursor_resume": list(self.stage_resume_cursor) if self.stage_resume_cursor else None,
            "cursor_move": cursor_move,
            "cursor_after": cursor_move["to"],
            "foreground_before_hwnd": before_fg,
            "foreground_after_hwnd": current_fg,
            "foreground_after_title": BASE.window_title(current_fg) if current_fg else "",
            "agent_after": agent_after,
            "target_after": target_after,
            "target": target,
            "config": config,
            "workspace_follow_sync": follow_sync,
        }

    def _prune_finished_jobs_locked(self):
        removable = [
            job_id for job_id, job in self.jobs.items()
            if job.get("status") in ("done", "error")
        ]
        excess = len(removable) - MAX_RETAINED_FINISHED_JOBS
        if excess <= 0:
            return 0
        removed = 0
        for job_id in removable[:excess]:
            if self.jobs.pop(job_id, None) is not None:
                removed += 1
        self.jobs_evicted += removed
        return removed

    def _in_staged_execution(self):
        return int(getattr(self._execution_context, "staged_depth", 0)) > 0

    def _new_job(self, op, params, auto_stage=False):
        with self.jobs_lock:
            pending = sum(
                1 for job in self.jobs.values()
                if job.get("status") in ("queued", "running")
            )
            if pending >= MAX_PENDING_JOBS:
                raise AgentRequestError(
                    "action queue is full (%d pending jobs)" % pending,
                    kind="action_queue_full",
                    details={"pending_jobs": pending, "limit": MAX_PENDING_JOBS},
                    hint="Wait for queued actions to finish or inspect status before submitting more work.",
                    retryable=True,
                )
            job_id = "job-%d" % self.next_job_id
            self.next_job_id += 1
            job = {
                "id": job_id,
                "op": op,
                "params": params,
                "status": "queued",
                "created_ms": now_ms(),
                "started_ms": None,
                "finished_ms": None,
                "result": None,
                "error": None,
                "auto_stage": bool(auto_stage and not self._in_staged_execution()),
                "stage": None,
                "event": threading.Event(),
            }
            self.jobs[job_id] = job
        thread = threading.Thread(target=self._run_job, args=(job,), name=job_id, daemon=True)
        thread.start()
        self._notify_draft_monitor_activity()
        return job

    def _run_job(self, job):
        # A daemon has one physical cursor and keyboard. Serialize complete
        # actions so concurrent async requests cannot interleave input streams.
        with self.action_lock:
            try:
                self._run_job_serialized(job)
            finally:
                if job.get("auto_stage"):
                    stage = dict(job.get("stage") or {})
                    try:
                        stage_params = job.get("params") or {}
                        thinking_params = {}
                        for key in (
                            "allow_foreground_takeover",
                            "respect_external_foreground",
                        ):
                            if key in stage_params:
                                thinking_params[key] = stage_params[key]
                        stage["thinking"] = self.thinking_stage(thinking_params)
                    except Exception as error:
                        stage["thinking"] = {
                            "ok": False,
                            "error": serialize_error(error),
                        }
                    job["stage"] = stage
                job["event"].set()
                self.events.publish({
                    "type": "job",
                    "job_id": job["id"],
                    "op": job["op"],
                    "status": job["status"],
                    "stage_managed": bool(job.get("auto_stage")),
                })

    def _run_job_serialized(self, job):
        params = job["params"]
        started = time.perf_counter()
        input_started = False
        try:
            with self.jobs_lock:
                job["status"] = "running"
                job["started_ms"] = now_ms()
            op = job["op"]
            if job.get("auto_stage"):
                self._raise_if_draft_pending("before_action_stage")
                stage_params = {}
                for key in (
                    "allow_foreground_takeover",
                    "respect_external_foreground",
                ):
                    if key in params:
                        stage_params[key] = params[key]
                stage_enter = self.execution_stage(stage_params)
                job["stage"] = {"entered": stage_enter}
                if not stage_enter.get("ok"):
                    raise AgentRequestError(
                        "automatic execution stage did not become ready",
                        kind="stage_not_ready",
                        details={"execution_stage": stage_enter},
                        hint=(
                            "Check the configured agent/target windows and make sure the "
                            "target is visible before retrying the action."
                        ),
                    )
            self._raise_if_draft_pending("before_%s" % op)
            resolved_info = None
            if op in ("move", "click"):
                params, resolved_info = self.resolve_point(params)
            elif op == "scroll" and (params.get("window_title_contains") or params.get("window_hwnd") is not None) and (params.get("x") is None or params.get("y") is None):
                params, resolved_info = self.resolve_point(params, "x", "y")
            elif op == "drag":
                params, resolved_info = self.resolve_point(params, "x1", "y1")
                params, resolved_info_2 = self.resolve_point(
                    params, "x2", "y2", window_info=resolved_info
                )
                if resolved_info is None:
                    resolved_info = resolved_info_2
            with self.jobs_lock:
                job["params"] = params
            previous_action_context = None
            action_context = None
            context_capture_error = None
            if self._context_capture_enabled(params):
                try:
                    with self.context_lock:
                        previous_action_context = self.last_action_context
                    action_context = self._capture_observation_context(
                        "before_action",
                        metadata={"job_id": job["id"], "op": op},
                    )
                    with self.context_lock:
                        self.last_action_context = action_context
                except Exception as error:
                    context_capture_error = "%s: %s" % (type(error).__name__, error)
            target_hwnd = int(resolved_info["hwnd"]) if resolved_info else None
            if target_hwnd is not None:
                self._ensure_visual_autopilot_target(target_hwnd)
            foreground_before_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
            foreground_before_title = BASE.window_title(foreground_before_hwnd) if foreground_before_hwnd else ""
            visible_focus_click = False
            if target_hwnd is not None and foreground_before_hwnd != target_hwnd:
                if op == "click" and params.get("focus_if_visible") and params.get("x") is not None and params.get("y") is not None:
                    root = root_window_at(params["x"], params["y"])
                    if root == target_hwnd:
                        visible_focus_click = True
                    else:
                        raise ExternalInterferenceError(
                            "target window is obscured at the requested click point",
                            {
                                "kind": "target_obscured_at_point",
                                "click_point": [float(params["x"]), float(params["y"])],
                                "root_hwnd_at_point": root,
                                "target_hwnd": target_hwnd,
                                "foreground_title": foreground_before_title,
                            },
                        )
                else:
                    raise ExternalInterferenceError(
                        "target window is not foreground; view left unchanged",
                        {
                            "kind": "foreground_not_target",
                            "target_title": resolved_info.get("title"),
                            "foreground_title": foreground_before_title,
                        },
                    )

            def window_after_state():
                if target_hwnd is None:
                    return None
                info = BASE.describe_window(target_hwnd)
                current_fg = int(BASE.user32.GetForegroundWindow() or 0)
                before_rect = list(resolved_info.get("rect") or [])
                after_rect = list(info.get("rect") or [])
                translated = len(before_rect) == 4 and before_rect[:2] != after_rect[:2]
                resized = len(before_rect) == 4 and before_rect[2:] != after_rect[2:]
                return {
                    "target_hwnd": target_hwnd,
                    "rect_before": before_rect,
                    "rect_after": after_rect,
                    "translated": bool(translated),
                    "resized": bool(resized),
                    "foreground_before_hwnd": foreground_before_hwnd,
                    "foreground_before_title": foreground_before_title,
                    "foreground_after_hwnd": current_fg,
                    "foreground_after_title": BASE.window_title(current_fg) if current_fg else "",
                    "foreground_changed": bool(target_hwnd is not None and current_fg != target_hwnd),
                }

            if op == "scroll":
                sx, sy = BASE.cursor_position()
                target_rect = list(resolved_info.get("rect") or []) if resolved_info else []
                if params.get("require_cursor_in_window") and len(target_rect) == 4:
                    inside = target_rect[0] <= sx < target_rect[2] and target_rect[1] <= sy < target_rect[3]
                    if not inside:
                        raise ExternalInterferenceError(
                            "pointer is outside target window before scroll; wheel suppressed",
                            {"kind": "pointer_outside_window_before_scroll", "cursor": [int(sx), int(sy)], "window_rect": target_rect},
                        )
                if params.get("cursor_region") is not None:
                    region = [float(v) for v in params["cursor_region"]]
                    if params.get("cursor_region_relative", True) and len(target_rect) == 4:
                        region = [target_rect[0] + region[0], target_rect[1] + region[1], region[2], region[3]]
                    inside = region[0] <= sx < region[0] + region[2] and region[1] <= sy < region[1] + region[3]
                    if not inside:
                        raise ExternalInterferenceError(
                            "pointer is outside required region before scroll; wheel suppressed",
                            {"kind": "pointer_outside_region_before_scroll", "cursor": [int(sx), int(sy)], "required_region": region, "window_rect": target_rect},
                        )

            self.begin_agent_input()
            input_started = True
            action_draft_check = self._draft_check("during_%s" % op)
            action_draft_check()
            if op == "move":
                telemetry = instrumented_move_to(
                    float(params["x"]), float(params["y"]), float(params.get("duration", 0.6)),
                    settle_ms=float(params.get("settle_ms", 80.0)),
                    deviation_tolerance=float(params.get("deviation_tolerance_px", 20.0)),
                    final_tolerance=float(params.get("final_tolerance_px", 8.0)),
                    interrupt_check=action_draft_check,
                )
                result = {"ok": True, "x": telemetry["end_position"][0], "y": telemetry["end_position"][1], "moved": True, "motion_telemetry": telemetry}
            elif op == "click":
                interval = float(params.get("interval", 0.08))
                if params.get("x") is not None and params.get("y") is not None:
                    telemetry = instrumented_move_to(
                        float(params["x"]), float(params["y"]), float(params.get("duration", 0.3)),
                        settle_ms=float(params.get("settle_ms", 80.0)),
                        deviation_tolerance=float(params.get("deviation_tolerance_px", 20.0)),
                        final_tolerance=float(params.get("final_tolerance_px", 8.0)),
                        interrupt_check=action_draft_check,
                    )
                else:
                    cx, cy = BASE.cursor_position()
                    telemetry = {"start_position": [int(cx), int(cy)], "target_position": [int(cx), int(cy)], "end_position": [int(cx), int(cy)], "external_pointer_interference": False, "pointer_on_target": True}
                if not telemetry["pointer_on_target"]:
                    raise ExternalInterferenceError("pointer left target before click; click suppressed", {"kind": "pointer_off_target", "motion": telemetry})
                wstate = window_after_state()
                if wstate and (wstate["translated"] or wstate["resized"] or (wstate["foreground_changed"] and not visible_focus_click)):
                    raise ExternalInterferenceError("target window changed during movement; click suppressed", {"kind": "window_state_changed", "motion": telemetry, "window": wstate})
                action_draft_check()
                BASE.mouse_button(params.get("button", "left"), count=int(params.get("count", 1)), interval=interval)
                action_draft_check()
                if telemetry.get("post_samples"):
                    px, py = BASE.cursor_position()
                    telemetry["end_position"] = [int(px), int(py)]
                result = {"ok": True, "x": telemetry["end_position"][0], "y": telemetry["end_position"][1], "clicked": params.get("button", "left"), "count": int(params.get("count", 1)), "motion_telemetry": telemetry}
                if visible_focus_click:
                    result["focus_method"] = "visible_click"
            elif op == "drag":
                result = interruptible_drag(
                    float(params["x1"]), float(params["y1"]), float(params["x2"]), float(params["y2"]),
                    duration=float(params.get("duration", 0.6)), button=params.get("button", "left"),
                    interrupt_check=action_draft_check,
                )
            elif op == "scroll":
                steps = int(params["steps"])
                duration = float(params.get("duration", 0.0))
                horizontal = bool(params.get("horizontal", False))
                if params.get("x") is not None and params.get("y") is not None:
                    instrumented_move_to(
                        float(params["x"]), float(params["y"]), duration,
                        settle_ms=0.0,
                        interrupt_check=action_draft_check,
                    )
                count, interval, telemetry = smooth_scroll(
                    steps, duration, horizontal=horizontal,
                    deviation_tolerance=float(params.get("deviation_tolerance_px", 20.0)),
                    interrupt_check=action_draft_check,
                )
                if telemetry["external_pointer_interference"]:
                    raise ExternalInterferenceError("pointer moved during scroll; scroll may be contaminated", {"kind": "pointer_moved_during_scroll", "motion": telemetry})
                wstate = window_after_state()
                if wstate and (wstate["translated"] or wstate["resized"] or wstate["foreground_changed"]):
                    raise ExternalInterferenceError("target window changed during scroll", {"kind": "window_state_changed", "motion": telemetry, "window": wstate})
                cx, cy = BASE.cursor_position()
                result = {
                    "ok": True,
                    "x": int(cx),
                    "y": int(cy),
                    "scroll_steps": steps,
                    "horizontal": horizontal,
                    "wheel_events": count,
                    "wheel_interval_ms": round(interval * 1000.0, 3),
                    "motion_telemetry": telemetry,
                }
            elif op == "key":
                action_draft_check()
                BASE.press_combo(str(params["combo"]))
                action_draft_check()
                result = {"ok": True, "combo": params["combo"]}
            elif op == "type":
                text = str(params["text"])
                if params.get("use_clipboard"):
                    action_draft_check()
                    clipboard_transaction = replace_clipboard_text(text)
                    clipboard_restore = None
                    try:
                        interruptible_sleep(0.04, action_draft_check)
                        BASE.press_combo("ctrl+v")
                        action_draft_check()
                    finally:
                        clipboard_restore = finish_clipboard_text(clipboard_transaction)
                    result = {
                        "ok": True,
                        "typed_chars": len(text),
                        "input_method": "clipboard",
                        "clipboard_restore": clipboard_restore,
                    }
                else:
                    for character in text:
                        action_draft_check()
                        BASE.type_text(character)
                    result = {"ok": True, "typed_chars": len(text), "input_method": "unicode_sendinput"}
            else:
                raise ValueError("unsupported action: %s" % op)
            action_draft_check()
            cursor = BASE.cursor_position()
            result = dict(result or {})
            if params.get("center_resolution") is not None:
                result["center_resolution"] = params["center_resolution"]
            if action_context is not None:
                result["context_before_id"] = action_context["id"]
            if context_capture_error:
                result["context_capture_error"] = context_capture_error
            result["position_after"] = [int(cursor[0]), int(cursor[1])]
            if target_hwnd is not None and "window_telemetry" not in result:
                result["window_telemetry"] = window_after_state()
            result["elapsed_ms"] = round((time.perf_counter() - started) * 1000.0, 2)
            with self.jobs_lock:
                job["result"] = result
                job["status"] = "done"
                job["finished_ms"] = now_ms()
        except ExternalInterferenceError as error:
            error_payload = serialize_error(error)
            if self._context_capture_enabled(job.get("params") or {}):
                try:
                    if input_started:
                        baseline = action_context or previous_action_context
                    else:
                        baseline = previous_action_context or action_context
                    after_context = self._capture_observation_context(
                        "after_external_interference",
                        metadata={"job_id": job["id"], "op": job.get("op"), "error_kind": (error.telemetry or {}).get("kind")},
                    )
                    if baseline is not None:
                        record = self._record_context_comparison(
                            (error.telemetry or {}).get("kind", "external_interference"),
                            baseline,
                            after_context,
                            metadata={"job_id": job["id"], "op": job.get("op")},
                        )
                        error_payload["context_id"] = record["id"]
                        error_payload["context"] = self._public_context(record)
                    else:
                        error_payload["context_id"] = after_context["id"]
                        error_payload["context_summary"] = {"before_available": False, "interpretation_hint": "no_prior_action_baseline"}
                except Exception as context_error:
                    error_payload["context_capture_error"] = "%s: %s" % (type(context_error).__name__, context_error)
            with self.jobs_lock:
                job["error"] = error_payload
                job["status"] = "interference"
                job["finished_ms"] = now_ms()
        except Exception as error:
            with self.jobs_lock:
                job["error"] = serialize_error(error)
                job["status"] = "error"
                job["finished_ms"] = now_ms()
        finally:
            if input_started:
                self.end_agent_input()
            with self.jobs_lock:
                self._prune_finished_jobs_locked()

    def _job_view(self, job, include_event=False):
        view = {k: job[k] for k in (
            "id", "op", "params", "status", "created_ms", "started_ms",
            "finished_ms", "result", "error", "stage",
        )}
        if include_event:
            view["event"] = job["event"]
        return view

    def wait_job(self, job_id, timeout):
        with self.jobs_lock:
            job = self.jobs.get(job_id)
        if job is None:
            return {
                "ok": False,
                "finished": False,
                "job_id": job_id,
                "error": {
                    "type": "JobNotFoundError",
                    "kind": "job_not_found",
                    "message": "job not found: %s" % job_id,
                    "hint": "Retain the job_id returned by action, or inspect active jobs through status.",
                },
            }
        finished = job["event"].wait(max(0.0, float(timeout)))
        view = self._job_view(job)
        view["ok"] = job["status"] not in ("error", "interference")
        view["finished"] = finished
        error = view.get("error") or {}
        if not finished:
            view["timed_out"] = True
            view["hint"] = "The job is still running; call wait again with a longer timeout."
        return view

    def action(self, params, _rpc_auto_stage=True):
        op = str(params.get("op", "")).strip()
        if not op:
            raise AgentRequestError(
                "action requires op",
                kind="missing_parameter",
                details={"parameter": "op"},
                hint="Use move, click, drag, scroll, key, or type.",
            )
        self.validate_action_params(op, params)
        job = self._new_job(op, dict(params), auto_stage=bool(_rpc_auto_stage))
        wait = bool(params.get("wait", False))
        wait_ms = params.get("wait_ms")
        if wait or wait_ms is not None:
            return self.wait_job(job["id"], float(wait_ms if wait_ms is not None else 30.0))
        return {
            "ok": True,
            "accepted": True,
            "job_id": job["id"],
            "status": job["status"],
            "op": op,
            "stage_managed": bool(job.get("auto_stage")),
        }

    def watch_start(self, params):
        with self.watchers_lock:
            if len(self.watchers) >= MAX_ACTIVE_WATCHERS:
                raise AgentRequestError(
                    "maximum active watchers reached (%d)" % MAX_ACTIVE_WATCHERS,
                    kind="watcher_limit_reached",
                    details={"active_watchers": len(self.watchers), "limit": MAX_ACTIVE_WATCHERS},
                    hint="Stop an existing watcher with watch_stop before starting another.",
                    retryable=True,
                )
            watch_id = "watch-%d" % self.next_watch_id
            self.next_watch_id += 1
            watcher = RegionWatcher(self, watch_id, params)
            self.watchers[watch_id] = watcher
            watcher.start()
        return {
            "ok": True,
            "watch_id": watch_id,
            "region": watcher.region,
            "window_relative_region": watcher.window_relative_region,
            "follow_window": watcher.follow_window,
            "target_window": watcher.target_window,
            "interval": watcher.interval,
            "ttl_s": watcher.ttl_s,
            "expires_ms": now_ms() + int(round(max(
                0.0,
                watcher.expires_monotonic - time.monotonic(),
            ) * 1000.0)),
            "grid": watcher.grid,
        }

    def _remove_watcher_if_current(self, watch_id, watcher):
        with self.watchers_lock:
            if self.watchers.get(watch_id) is not watcher:
                return False
            if watcher.stopped_reason != "ttl_expired":
                return False
            self.watchers.pop(watch_id, None)
            self.watchers_auto_removed += 1
            return True

    def _watcher(self, watch_id):
        with self.watchers_lock:
            watcher = self.watchers.get(watch_id)
        if watcher is None:
            raise AgentRequestError(
                "watcher not found: %s" % watch_id,
                kind="watcher_not_found",
                details={"watch_id": watch_id},
                hint="Watchers are removed after stop; call status or watch_start again.",
                retryable=False,
            )
        return watcher

    def watch_reference(self, params):
        watcher = self._watcher(str(params["id"]))
        return {"ok": True, "reference": watcher.set_reference()}

    def watch_verify(self, params):
        watcher = self._watcher(str(params["id"]))
        cfg = watcher.configure_verify(
            bool(params.get("enabled", True)),
            min_corr=params.get("min_corr"), max_mae=params.get("max_mae"), emit_every=params.get("emit_every"),
        )
        return {"ok": True, **cfg}

    def watch_status(self, params):
        watcher = self._watcher(str(params["id"]))
        return {"ok": True, "watcher": watcher.status()}

    def watch_stop(self, params):
        watch_id = str(params["id"])
        with self.watchers_lock:
            watcher = self.watchers.pop(watch_id, None)
        if watcher is None:
            return {
                "ok": False,
                "watch_id": watch_id,
                "error": {
                    "type": "WatcherNotFoundError",
                    "kind": "watcher_not_found",
                    "message": "watcher not found: %s" % watch_id,
                    "hint": "The watcher may already have been stopped; inspect status.watchers.",
                },
            }
        watcher.stop("manual")
        return {"ok": True, "watch_id": watch_id, "stopped": True}

    def wait_watch(self, params):
        watcher = self._watcher(str(params["id"]))
        condition = str(params.get("condition", "match"))
        if condition not in ("match", "mismatch", "motion_gt", "mean_gt", "mean_lt"):
            raise AgentRequestError(
                "unsupported wait condition: %s" % condition,
                kind="invalid_wait_condition",
                details={"condition": condition},
                hint="Use match, mismatch, motion_gt, mean_gt, or mean_lt.",
            )
        threshold = params.get("threshold")
        outcome = watcher.wait_for_condition(
            condition, threshold, float(params.get("timeout", 5.0)),
            interrupt_check=self._draft_check("wait_watch"),
        )
        if outcome["fatal_error"] is not None:
            return {
                "ok": False,
                "satisfied": False,
                "condition": condition,
                "error": outcome["fatal_error"],
                "watcher": outcome["watcher"],
            }
        return {
            "ok": True,
            "satisfied": outcome["satisfied"],
            "condition": condition,
            "watcher": outcome["watcher"],
        }

    def status(self):
        cursor = BASE.cursor_position()
        foreground_hwnd = BASE.user32.GetForegroundWindow() or 0
        with self.jobs_lock:
            jobs = {}
            for job in self.jobs.values():
                jobs[job["status"]] = jobs.get(job["status"], 0) + 1
            pending_jobs = jobs.get("queued", 0) + jobs.get("running", 0)
            jobs_evicted = int(self.jobs_evicted)
        with self.watchers_lock:
            watches = [w.status() for w in self.watchers.values()]
            watchers_auto_removed = int(self.watchers_auto_removed)
        with self.input_state_lock:
            input_active = int(self.input_active_count)
            request_active = int(self.request_active_count)
        with self.context_lock:
            context_state = {
                "config": dict(self.context_config),
                "records": len(self.context_records),
                "last_action_context_id": self.last_action_context.get("id") if self.last_action_context else None,
                "last_idle_context_id": getattr(self, "last_idle_context_id", None),
            }
        return {
            "ok": True,
            "version": VERSION,
            "pid": os.getpid(),
            "host": self.host,
            "port": self.port,
            "uptime_s": round(time.time() - self.started_at, 2),
            "cursor": {"x": int(cursor[0]), "y": int(cursor[1]), "space": "screen_px"},
            "foreground": BASE.describe_window(foreground_hwnd),
            "jobs": jobs,
            "job_queue": {
                "pending": pending_jobs,
                "limit": MAX_PENDING_JOBS,
            },
            "job_retention": {
                "finished_limit": MAX_RETAINED_FINISHED_JOBS,
                "evicted_total": jobs_evicted,
                "interference_retention": "until_restart",
            },
            "input_active": input_active,
            "runtime": {
                "active_requests": request_active,
                "threads": threading.active_count(),
            },
            "watchers": watches,
            "watcher_policy": {
                "max_active": MAX_ACTIVE_WATCHERS,
                "default_ttl_s": DEFAULT_WATCHER_TTL_S,
                "max_ttl_s": MAX_WATCHER_TTL_S,
                "auto_removed": watchers_auto_removed,
            },
            "draft_monitor": self._draft_monitor_status(),
            "workspace_follower": self.workspace_follower_status(),
            "context": context_state,
            "visual_world": self.visual_status()["visual_world"],
            "visual_autopilot": self.visual_autopilot_status(),
            "visual_context": self._visual_context_summary(
                self.visual_autopilot_bound_hwnd
            ),
            "visual_maps": self.visual_map_store.list(),
            "visual_skills": self.visual_skill_manager.status(),
            "visual_reflexes": self.visual_reflex_manager.status(),
            "events_next": self.events.next_id,
        }

    def policy_status(self):
        """Expose which formerly prompt-only rules are enforced by code."""
        return {
            "ok": True,
            "version": VERSION,
            "policy": {
                "rpc_action_lifecycle": "automatic_execution_and_thinking_stage",
                "action_batch_stage": "required; external stage:false is rejected",
                "draft_acknowledgement": (
                    "explicit acknowledge_draft revision only; status, events, "
                    "wait_draft, and intervention responses never acknowledge"
                ),
                "clipboard_input": (
                    "history/cloud exclusion requested; prior text restored only "
                    "if no other process changed the clipboard"
                ),
                "wait_ready": (
                    "a prior same-window same-ROI snapshot requires observed "
                    "transition evidence from a real visual change before ready; "
                    "loading-like appearance alone is not transition evidence"
                ),
                "visual_skills": (
                    "AI-authored bounded deterministic step lists; one active run, "
                    "one execution/thinking stage cycle around input steps, and "
                    "existing draft, action serialization and interference checks apply"
                ),
                "visual_reflexes": (
                    "AI-authored neutral condition to registered-skill bindings; "
                    "the daemon may launch a skill on a false-to-true condition "
                    "transition without invoking a model, subject to one active "
                    "skill, optional cooldown/once semantics and all skill safety checks"
                ),
                "evidence_grades": (
                    "input skills default to requiring visual_assert after the last "
                    "input; best-effort overrides are unverified; confirmed requires "
                    "a qualifying postcondition or local-only deterministic completion; "
                    "receipts are SHA-256 hashed and persisted locally"
                ),
                "visual_maps": (
                    "persistent AI-authored labels, normalized geometry and appearance "
                    "signatures only; no screenshots or raw pixels are stored"
                ),
                "temporal_visual_memory": (
                    "timeline/keyframes/contact sheets come from the bounded in-memory "
                    "scene ring; expired revisions are reported rather than fabricated"
                ),
                "visual_autopilot": (
                    "enabled by default with low-frequency adaptive sampling; follows "
                    "the follower split target, pauses for fullscreen overlays, and "
                    "never replaces a manually started visual world"
                ),
                "window_policy": (
                    "prepare_window resolves and binds a target, preserves a valid "
                    "half layout or fullscreen, chooses a half not covered by "
                    "windows above the target for an invalid layout, and verifies "
                    "the observed rectangle"
                ),
                "foreground_ownership": (
                    "automatic stages and visible-click focus yield when a third-party "
                    "foreground window is active unless explicit takeover is requested"
                ),
                "window_repair": (
                    "automatic execution repairs a bound target moved to an invalid "
                    "size/position while preserving valid left/right half and fullscreen; "
                    "split placement allows at most a 1px boundary tolerance and requires "
                    "at least 99.9% workspace coverage"
                ),
                "right_workspace_following": (
                    "optional resident follower reads the topmost right-anchored "
                    "application's own width and resizes only the agent to its left "
                    "complement after a stable debounce; the right app is never resized. "
                    "A foreground fullscreen app switches the agent to the configured "
                    "bottom-left topmost no-activate small window and exiting fullscreen "
                    "restores split"
                ),
                "desktop_scope": "primary DXGI output only",
                "semantic_confirmation": (
                    "expectations are mechanical; visual semantics still require "
                    "an independent model readback"
                ),
            },
        }

    def handle(self, request):
        method = str(request.get("method") or "") if isinstance(request, dict) else ""
        if method in DRAFT_ACTIVITY_EXEMPT_METHODS:
            return self._handle(request)
        self.begin_request_activity()
        try:
            return self._handle(request)
        finally:
            self.end_request_activity()

    def _handle(self, request):
        method = request.get("method")
        params = request.get("params") or {}
        if method == "ping":
            return {"ok": True, "version": VERSION, "pid": os.getpid()}
        if method == "status":
            return self.status()
        if method == "policy_status":
            return self.policy_status()
        if method == "snapshot":
            return self.snapshot(params)
        if method == "list_windows":
            return self.list_windows()
        if method == "configure_context":
            return self.configure_context(params)
        if method == "get_context":
            return self.get_context(params)
        if method == "visual_start":
            return self.visual_start(params)
        if method == "visual_stop":
            return self.visual_stop(params)
        if method == "visual_status":
            return self.visual_status(params)
        if method == "visual_brief":
            return self.visual_brief(params)
        if method == "visual_focus":
            return self.visual_focus(params)
        if method == "visual_timeline":
            return self.visual_timeline(params)
        if method == "visual_keyframe":
            return self.visual_keyframe(params)
        if method == "visual_contact_sheet":
            return self.visual_contact_sheet(params)
        if method == "visual_map_save":
            return self.visual_map_save(params)
        if method == "visual_map_load":
            return self.visual_map_load(params)
        if method == "visual_map_list":
            return self.visual_map_list(params)
        if method == "visual_map_get":
            return self.visual_map_get(params)
        if method == "visual_map_delete":
            return self.visual_map_delete(params)
        if method == "visual_inspect":
            return self.visual_inspect(params)
        if method == "visual_diff":
            return self.visual_diff(params)
        if method == "visual_annotate":
            return self.visual_annotate(params)
        if method == "visual_unannotate":
            return self.visual_unannotate(params)
        if method == "visual_watch_when":
            return self.visual_watch_when(params)
        if method == "visual_watch_status":
            return self.visual_watch_status(params)
        if method == "visual_watch_stop":
            return self.visual_watch_stop(params)
        if method == "visual_wait":
            return self.visual_wait(params)
        if method == "visual_clear":
            return self.visual_clear(params)
        if method == "visual_skill_define":
            return self.visual_skill_define(params)
        if method == "visual_skill_list":
            return self.visual_skill_list(params)
        if method == "visual_skill_get":
            return self.visual_skill_get(params)
        if method == "visual_skill_delete":
            return self.visual_skill_delete(params)
        if method == "visual_skill_run":
            return self.visual_skill_run(params)
        if method == "visual_skill_status":
            return self.visual_skill_status(params)
        if method == "visual_skill_stop":
            return self.visual_skill_stop(params)
        if method == "visual_skill_receipts":
            return self.visual_skill_receipts(params)
        if method == "visual_reflex_define":
            return self.visual_reflex_define(params)
        if method == "visual_reflex_list":
            return self.visual_reflex_list(params)
        if method == "visual_reflex_get":
            return self.visual_reflex_get(params)
        if method == "visual_reflex_delete":
            return self.visual_reflex_delete(params)
        if method == "visual_reflex_enable":
            return self.visual_reflex_enable(params)
        if method == "visual_reflex_disable":
            return self.visual_reflex_disable(params)
        if method == "visual_reflex_status":
            return self.visual_reflex_status(params)
        if method == "configure_draft_monitor":
            return self.configure_draft_monitor(params)
        if method == "configure_workspace_follower":
            return self.configure_workspace_follower(params)
        if method == "workspace_follower_status":
            return {
                "ok": True,
                "workspace_follower": self.workspace_follower_status(),
            }
        if method == "configure_visual_autopilot":
            return self.configure_visual_autopilot(params)
        if method == "visual_autopilot_status":
            return {"ok": True, "visual_autopilot": self.visual_autopilot_status()}
        if method == "draft_status":
            return self.draft_status(params)
        if method == "acknowledge_draft":
            return self.acknowledge_draft(params)
        if method == "wait_draft":
            return self.wait_draft(params)
        if method == "ui_tree":
            return self.ui_tree(params)
        if method == "window_status":
            return self.window_status(params)
        if method == "prepare_window":
            return self.prepare_window(params)
        if method == "focus_window":
            return self.focus_window(params)
        if method == "activate_window":
            return self.activate_window(params)
        if method == "arrange_window":
            return self.arrange_window(params)
        if method == "configure_stage":
            return self.configure_stage(params)
        if method == "execution_stage":
            return self.execution_stage(params)
        if method == "thinking_stage":
            return self.thinking_stage(params)
        if method in ("action", "act"):
            return self.action(params, _rpc_auto_stage=True)
        if method in ("wait", "wait_job"):
            return self.wait_job(str(params["job_id"]), float(params.get("timeout", 30.0)))
        if method == "watch_start":
            return self.watch_start(params)
        if method == "watch_reference":
            return self.watch_reference(params)
        if method == "watch_verify":
            return self.watch_verify(params)
        if method == "watch_status":
            return self.watch_status(params)
        if method == "watch_stop":
            return self.watch_stop(params)
        if method == "wait_watch":
            return self.wait_watch(params)
        if method == "events":
            self._begin_visual_background_keepalive()
            try:
                items, cursor = self.events.read(
                    since=int(params.get("since", 0)),
                    timeout=float(params.get("timeout", 0.0)),
                    limit=int(params.get("limit", 500)),
                )
            finally:
                self._end_visual_background_keepalive()
            return {"ok": True, "events": items, "cursor": cursor}
        if method == "sleep":
            seconds = max(0.0, float(params.get("seconds", 0.1)))
            interruptible_sleep(seconds, self._draft_check("sleep"))
            return {"ok": True, "slept_s": seconds}
        if method == "batch":
            batch_action_steps = any(
                isinstance(step, dict) and step.get("method") in ("action", "act")
                for step in (params.get("steps") or [])
            )
            if (
                "stage" in params
                and not params.get("stage")
                and batch_action_steps
                and not self._in_staged_execution()
            ):
                raise AgentRequestError(
                    "input action batches cannot disable stage orchestration",
                    kind="stage_required_for_action_batch",
                    details={"stage": params.get("stage")},
                    hint=(
                        "Remove stage:false or omit stage so the daemon can manage "
                        "execution_stage and thinking_stage automatically."
                    ),
                )
            if "stage" not in params:
                if batch_action_steps:
                    params = dict(params)
                    params["stage"] = True
            preview_steps = params.get("steps")
            if isinstance(preview_steps, list):
                # Validate assertions before stage setup or any step can cause
                # side effects. The inner recursive batch validates again after
                # stage parameters are stripped, which is intentionally cheap.
                validate_batch_expectations(preview_steps)
            if params.get("stage"):
                self._raise_if_draft_pending("before_batch_stage")
                stage_enter = None
                stage_thinking = None
                stage_error = None
                stage_previous_state = None
                stage_call_params = {}
                try:
                    if isinstance(params.get("stage"), dict):
                        with self.stage_lock:
                            stage_previous_state = (
                                dict(self.stage_config),
                                bool(self._stage_target_attempted),
                                self.stage_mode,
                                list(self.stage_resume_cursor) if self.stage_resume_cursor else None,
                                bool(self.stage_cursor_at_agent),
                            )
                        self.configure_stage(params["stage"])
                    for key in (
                        "allow_foreground_takeover",
                        "respect_external_foreground",
                    ):
                        if key in params:
                            stage_call_params[key] = params[key]
                    stage_enter = self.execution_stage(stage_call_params)
                    if not stage_enter.get("ok"):
                        raise AgentRequestError(
                            "execution stage did not become ready",
                            kind="stage_not_ready",
                            details={"execution_stage": stage_enter},
                            hint=(
                                "Resolve the stage_deferred_reason or inspect the "
                                "reported window state before submitting input."
                            ),
                        )
                    inner_params = dict(params)
                    inner_params["stage"] = False
                    previous_depth = int(
                        getattr(self._execution_context, "staged_depth", 0)
                    )
                    self._execution_context.staged_depth = previous_depth + 1
                    try:
                        response = self.handle({
                            "method": "batch",
                            "params": inner_params,
                        })
                    finally:
                        self._execution_context.staged_depth = previous_depth
                except Exception as error:
                    response = {"ok": False, "error": serialize_error(error)}
                    stage_error = serialize_error(error)
                finally:
                    try:
                        stage_thinking = self.thinking_stage(
                            dict(stage_call_params)
                        )
                    except Exception as error:
                        stage_error = serialize_error(error)
                    finally:
                        if stage_previous_state is not None:
                            with self.stage_lock:
                                (
                                    self.stage_config,
                                    self._stage_target_attempted,
                                    self.stage_mode,
                                    self.stage_resume_cursor,
                                    self.stage_cursor_at_agent,
                                ) = stage_previous_state
                response["stage"] = {
                    "entered": stage_enter,
                    "thinking": stage_thinking,
                    "error": stage_error,
                }
                return response
            steps = params.get("steps")
            if not isinstance(steps, list):
                raise ValueError("batch requires a steps list")
            if len(steps) > 100:
                raise ValueError("batch supports at most 100 steps")
            stop_on_error = bool(params.get("stop_on_error", True))
            results = []
            variables = {}
            started = time.perf_counter()
            aborted = False
            failed_count = 0
            draft_intervention = None
            for index, step in enumerate(steps):
                try:
                    self._raise_if_draft_pending("before_batch_step_%d" % index)
                except DraftInterventionError as error:
                    error_payload = serialize_error(error)
                    results.append({
                        "index": index,
                        "ok": False,
                        "error": error_payload,
                        "verification": verify_step_result({"ok": False}),
                    })
                    draft_intervention = error_payload
                    failed_count += 1
                    aborted = True
                    break
                if not isinstance(step, dict):
                    results.append({
                        "index": index,
                        "ok": False,
                        "error": {
                            "type": "ValueError",
                            "kind": "invalid_batch_step",
                            "message": "step must be an object",
                        },
                        "verification": verify_step_result({"ok": False}),
                    })
                    failed_count += 1
                    if stop_on_error:
                        aborted = True
                        break
                    continue
                step_method = step.get("method")
                try:
                    step_params = resolve_step_refs(step.get("params") or {}, variables)
                except Exception as error:
                    step_params = {}
                    result = {"ok": False, "error": serialize_error(error)}
                    verification = verify_step_result(
                        result,
                        step.get("expect") if "expect" in step else _EXPECTATION_MISSING,
                    )
                    results.append({
                        "index": index,
                        "method": step_method,
                        "result": result,
                        "verification": verification,
                    })
                    if stop_on_error:
                        aborted = True
                        failed_count += 1
                        break
                    failed_count += 1
                    continue
                if step_method == "batch":
                    result = {"ok": False, "error": {"type": "ValueError", "kind": "nested_batch_not_allowed", "message": "nested batch is not allowed"}}
                else:
                    try:
                        result = self.handle({"method": step_method, "params": step_params})
                    except DraftInterventionError as error:
                        error_payload = serialize_error(error)
                        result = {"ok": False, "error": error_payload}
                        draft_intervention = error_payload
                    except Exception as error:
                        result = {"ok": False, "error": serialize_error(error)}
                if step.get("save"):
                    variables[str(step["save"])] = result
                semantic_failure = (
                    step_method == "wait_watch" and result.get("satisfied") is False
                )
                verification = verify_step_result(
                    result,
                    step.get("expect") if "expect" in step else _EXPECTATION_MISSING,
                    semantic_failure=semantic_failure,
                )
                results.append({
                    "index": index,
                    "method": step_method,
                    "result": result,
                    "verification": verification,
                })
                failed = verification["status"] == "failed"
                step_error = result.get("error") or {}
                if step_error.get("kind") == "draft_intervention":
                    draft_intervention = step_error
                if failed:
                    failed_count += 1
                if draft_intervention is not None:
                    aborted = True
                    break
                if failed and stop_on_error:
                    aborted = True
                    break
            status_counts = {"confirmed": 0, "unverified": 0, "failed": 0}
            for item in results:
                status = (item.get("verification") or {}).get("status")
                if status in status_counts:
                    status_counts[status] += 1
            if failed_count:
                overall_verification = "failed"
            elif results and (results[-1].get("verification") or {}).get("status") == "confirmed":
                overall_verification = "confirmed"
            else:
                overall_verification = "unverified"
            response = {
                "ok": not aborted,
                "aborted": aborted,
                "failed_count": failed_count,
                "elapsed_ms": round((time.perf_counter() - started) * 1000.0, 2),
                "results": results,
                "verification": {
                    "status": overall_verification,
                    "confirmed_count": status_counts["confirmed"],
                    "unverified_count": status_counts["unverified"],
                    "failed_count": status_counts["failed"],
                    "last_step_status": (
                        (results[-1].get("verification") or {}).get("status")
                        if results else None
                    ),
                },
            }
            if draft_intervention is not None:
                draft = ((draft_intervention.get("details") or {}).get("draft") or {})
                response["error"] = draft_intervention
                response["draft_intervention"] = draft
            return response
        if method == "shutdown":
            self.stop_event.set()
            threading.Timer(0.15, self._shutdown_server).start()
            return {"ok": True, "shutting_down": True}
        raise AgentRequestError(
            "unknown method: %s" % method,
            kind="unknown_method",
            details={"method": method},
            hint="Call status or run agent.py --help to see available RPC methods.",
        )

    def _shutdown_server(self):
        if self.server is not None:
            self.server.shutdown()

    def close(self):
        self.visual_reflex_manager.shutdown()
        self.visual_skill_manager.shutdown()
        self._stop_visual_world()
        with self.workspace_follower_lock:
            self._stop_workspace_follower_locked()
        with self.draft_monitor_lock:
            self._stop_draft_monitor_locked()
        with self.watchers_lock:
            watchers = list(self.watchers.values())
            self.watchers.clear()
        for watcher in watchers:
            watcher.stop()
        with self.camera_lock:
            camera = self.camera
            self.camera = None
            self.last_frame = None
        if camera is not None:
            try:
                BASE.release_camera(camera)
            except Exception:
                pass


class AgentRequestHandler(socketserver.StreamRequestHandler):
    def setup(self):
        socketserver.StreamRequestHandler.setup(self)
        try:
            self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

    def _write_response(self, response):
        encoded = json.dumps(response, ensure_ascii=True, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            self.wfile.write(encoded)
            self.wfile.flush()
        except OSError:
            pass

    def handle(self):
        daemon = self.server.daemon
        raw = self.rfile.readline(MAX_REQUEST_BYTES + 1)
        if not raw:
            return
        if len(raw) > MAX_REQUEST_BYTES:
            self._write_response({
                "ok": False,
                "request_id": None,
                "error": {
                    "type": "AgentRequestError",
                    "kind": "request_too_large",
                    "message": "request exceeds %d bytes" % MAX_REQUEST_BYTES,
                    "hint": "Reduce embedded text or split the operation into smaller requests.",
                    "retryable": False,
                },
            })
            return
        request_id = None
        try:
            request = json.loads(raw)
            if not isinstance(request, dict):
                raise AgentRequestError(
                    "request body must be a JSON object",
                    kind="invalid_params_shape",
                    hint="Send one JSON object containing method, params, token, and request_id.",
                )
            request_id = request.get("request_id")
            token = request.get("token")
            if not secrets.compare_digest(str(token or ""), daemon.token):
                response = {
                    "ok": False,
                    "request_id": request_id,
                    "error": {
                        "type": "AuthenticationError",
                        "kind": "authentication_failed",
                        "message": "invalid token",
                        "hint": "Use agent.py so the local runtime token is loaded automatically.",
                    },
                }
            else:
                response = daemon.handle(request)
                response["request_id"] = request_id
        except Exception as error:
            if isinstance(error, json.JSONDecodeError):
                error_payload = {
                    "type": "InvalidRequestError",
                    "kind": "invalid_json",
                    "message": "request body is not valid JSON: %s" % error,
                }
            else:
                error_payload = serialize_error(error)
            if error_payload.get("kind") == "draft_intervention":
                error_payload["details"]["next_action"] = (
                    "Call acknowledge_draft with this exact revision after incorporating the draft."
                )
            response = {
                "ok": False,
                "request_id": request_id,
                "error": error_payload,
                "traceback": traceback.format_exc(limit=4) if daemon.debug else None,
            }
        self._write_response(response)


class AgentTCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 64


def token_path(runtime_dir):
    return Path(runtime_dir) / "token.txt"


def pid_path(runtime_dir):
    return Path(runtime_dir) / "daemon.pid"


def load_or_create_token(runtime_dir):
    runtime_dir = Path(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    path = token_path(runtime_dir)
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    token = secrets.token_urlsafe(32)
    path.write_text(token, encoding="utf-8")
    return token


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--runtime-dir", default=str(Path(__file__).resolve().parent.parent / "runtime"))
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()
    runtime_dir = Path(args.runtime_dir).resolve()
    daemon = AgentDaemon(args.host, args.port, runtime_dir)
    daemon.token = load_or_create_token(runtime_dir)
    daemon.debug = bool(args.debug)
    server = AgentTCPServer((daemon.host, daemon.port), AgentRequestHandler)
    server.daemon = daemon
    daemon.server = server
    pid_path(runtime_dir).write_text(str(os.getpid()), encoding="utf-8")
    try:
        server.serve_forever(poll_interval=0.1)
    finally:
        daemon.close()
        server.server_close()
        try:
            if pid_path(runtime_dir).exists() and pid_path(runtime_dir).read_text(encoding="utf-8").strip() == str(os.getpid()):
                pid_path(runtime_dir).unlink()
        except OSError:
            pass


if __name__ == "__main__":
    main()
