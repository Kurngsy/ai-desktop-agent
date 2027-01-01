"""Validated configuration for resident background monitoring services."""

import math


DEFAULT_DRAFT_ACTIVE_INTERVAL_S = 1.0
DEFAULT_DRAFT_FOREGROUND_INTERVAL_S = 0.5
DEFAULT_DRAFT_IDLE_INTERVAL_S = None
MAX_DRAFT_IDLE_INTERVAL_S = 60.0
DEFAULT_VISUAL_AUTOPILOT_CONFIG = {
    "enabled": True,
    "interval_s": 0.5,
    "idle_interval_s": 2.0,
    "burst_interval_s": 0.10,
    "burst_duration_ms": 1500,
    "analysis_width": 256,
    "stable_ms": 250.0,
    "history": 120,
    "max_regions": 12,
    "max_watchers": 8,
    "pause_fullscreen": True,
    "include_in_snapshot": True,
}


def normalize_draft_monitor_config(config):
    normalized = dict(config)
    interval = float(normalized.get("interval", DEFAULT_DRAFT_ACTIVE_INTERVAL_S))
    normalized["interval"] = interval
    normalized["foreground_interval"] = float(
        normalized.get(
            "foreground_interval",
            DEFAULT_DRAFT_FOREGROUND_INTERVAL_S,
        )
    )
    raw_idle = normalized.get("idle_interval", DEFAULT_DRAFT_IDLE_INTERVAL_S)
    if raw_idle is None or raw_idle is False:
        normalized["idle_interval"] = None
    else:
        idle = float(raw_idle)
        normalized["idle_interval"] = None if idle == 0 else idle
    return normalized


def normalize_workspace_follower_config(config):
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


def normalize_visual_autopilot_config(config):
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
    burst_interval = float(normalized["burst_interval_s"])
    if not math.isfinite(burst_interval) or burst_interval < 0.05 or burst_interval > interval:
        raise ValueError("visual autopilot burst_interval_s must be 0.05..interval_s")
    burst_duration = float(normalized["burst_duration_ms"])
    if not math.isfinite(burst_duration) or burst_duration < 200 or burst_duration > 10000:
        raise ValueError("visual autopilot burst_duration_ms must be 200..10000")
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
        "burst_interval_s": burst_interval,
        "burst_duration_ms": burst_duration,
        "analysis_width": analysis_width,
        "stable_ms": stable_ms,
        "history": history,
        "max_regions": max_regions,
        "max_watchers": max_watchers,
        "pause_fullscreen": normalized["pause_fullscreen"],
        "include_in_snapshot": normalized["include_in_snapshot"],
    }
