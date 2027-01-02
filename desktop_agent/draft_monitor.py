"""Resident UIA draft monitoring for the latest unsent editable text."""

import math
import threading
import time

try:
    from desktop_agent.runtime_api import BASE
    from desktop_agent.errors import AgentRequestError
    from desktop_agent.monitoring_config import (
        DEFAULT_DRAFT_ACTIVE_INTERVAL_S,
        DEFAULT_DRAFT_FOREGROUND_INTERVAL_S,
        DEFAULT_DRAFT_IDLE_INTERVAL_S,
        MAX_DRAFT_IDLE_INTERVAL_S,
    )
    from desktop_agent.time_utils import now_ms
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from runtime_api import BASE
    from errors import AgentRequestError
    from monitoring_config import (
        DEFAULT_DRAFT_ACTIVE_INTERVAL_S,
        DEFAULT_DRAFT_FOREGROUND_INTERVAL_S,
        DEFAULT_DRAFT_IDLE_INTERVAL_S,
        MAX_DRAFT_IDLE_INTERVAL_S,
    )
    from time_utils import now_ms


DRAFT_FOREGROUND_WATCH_INTERVAL_S = 0.25
INTERNAL_COMPOSER_ROUTES = ("app://-/index.html?initialRoute=",)


def normalize_draft_value(raw_value):
    value = str(raw_value or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if any(value.startswith(prefix) for prefix in INTERNAL_COMPOSER_ROUTES):
        return ""
    return value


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
        self.interval = float(config.get("interval", DEFAULT_DRAFT_ACTIVE_INTERVAL_S))
        if not math.isfinite(self.interval) or self.interval < 0.10 or self.interval > 10.0:
            raise ValueError("draft monitor interval must be between 0.10 and 10.0 seconds")
        self.foreground_interval = float(config.get(
            "foreground_interval",
            DEFAULT_DRAFT_FOREGROUND_INTERVAL_S,
        ))
        if (
            not math.isfinite(self.foreground_interval)
            or self.foreground_interval < 0.10
            or self.foreground_interval > 10.0
        ):
            raise ValueError(
                "draft monitor foreground_interval must be between 0.10 and 10.0 seconds"
            )
        raw_idle = config.get("idle_interval", DEFAULT_DRAFT_IDLE_INTERVAL_S)
        if raw_idle is None or raw_idle is False:
            self.idle_interval = None
        else:
            idle_interval = float(raw_idle)
            if (
                not math.isfinite(idle_interval)
                or idle_interval < max(self.interval, self.foreground_interval)
                or idle_interval > MAX_DRAFT_IDLE_INTERVAL_S
            ):
                raise ValueError(
                    "draft monitor idle_interval must be null or no shorter than both active intervals and no more than %.1f seconds"
                % MAX_DRAFT_IDLE_INTERVAL_S
                )
            self.idle_interval = idle_interval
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
        self.foreground_active = False
        self.pointer_takeover_active = False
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

    def _pointer_takeover_active(self):
        checker = getattr(
            self.daemon, "draft_monitor_pointer_takeover_active", None
        )
        if not callable(checker):
            return False
        try:
            return bool(checker())
        except Exception:
            return False

    def _target_is_foreground(self):
        try:
            foreground_hwnd = int(BASE.user32.GetForegroundWindow() or 0)
            if not foreground_hwnd:
                return False
            if self.resolved_hwnd is not None and foreground_hwnd == int(self.resolved_hwnd):
                return True
            if self.window_hwnd is not None and foreground_hwnd == int(self.window_hwnd):
                return True
            if self.window_title_contains:
                title = str(BASE.window_title(foreground_hwnd) or "").casefold()
                return self.window_title_contains.casefold() in title
        except Exception:
            return False
        return False

    def _poll_policy(self):
        foreground_active = self._target_is_foreground()
        pointer_takeover_active = self._pointer_takeover_active()
        with self.condition:
            waiters = self._waiters
            self.foreground_active = foreground_active
            self.pointer_takeover_active = pointer_takeover_active
        if (
            foreground_active
            or pointer_takeover_active
            or waiters > 0
            or self.unacknowledged_draft() is not None
            or self._daemon_work_active()
        ):
            return "active", (
                self.foreground_interval
                if foreground_active or pointer_takeover_active
                else self.interval
            )
        return "idle", self.idle_interval

    def _run(self):
        inspector = None
        previous_error = None
        while not self.stop_event.is_set():
            polling_mode, poll_interval = self._poll_policy()
            with self.condition:
                self.polling_mode = polling_mode
                self.current_interval = poll_interval
                wake_generation = self._wake_generation
            if poll_interval is None:
                with self.condition:
                    if (
                        not self.stop_event.is_set()
                        and wake_generation == self._wake_generation
                    ):
                        self.condition.wait(DRAFT_FOREGROUND_WATCH_INTERVAL_S)
                continue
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
                value = normalize_draft_value(selected.get("value"))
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
            with self.condition:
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
                "foreground_interval": self.foreground_interval,
                "active_interval": self.interval,
                "idle_interval": self.idle_interval,
                "polling_mode": self.polling_mode,
                "current_interval": self.current_interval,
                "foreground_active": bool(self.foreground_active),
                "pointer_takeover_active": bool(
                    self.pointer_takeover_active
                ),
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
