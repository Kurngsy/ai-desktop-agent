"""Bounded region watchers with fingerprint verification and interference checks."""

from ctypes import wintypes
import math
import threading
import time

import numpy as np

try:
    from desktop_agent.runtime_api import BASE
    from desktop_agent.errors import AgentRequestError, serialize_error
    from desktop_agent.frame_observation import (
        FingerprintComparator,
        parse_grid,
        parse_region,
    )
    from desktop_agent.time_utils import now_ms
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from runtime_api import BASE
    from errors import AgentRequestError, serialize_error
    from frame_observation import (
        FingerprintComparator,
        parse_grid,
        parse_region,
    )
    from time_utils import now_ms


DEFAULT_WATCHER_TTL_S = 300.0
MIN_WATCHER_TTL_S = 0.05
MAX_WATCHER_TTL_S = 86400.0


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
        available, reason = self.daemon.window_availability(self.tracked_hwnd)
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
