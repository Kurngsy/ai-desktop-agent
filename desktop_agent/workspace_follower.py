"""Resident follower that resizes the agent to complement the right-half app."""

import threading
import time

try:
    from desktop_agent.window_policy import (
        select_follow_workspace_mode,
        two_window_partition_metrics,
        window_layout_state,
    )
except ImportError:
    from window_policy import (
        select_follow_workspace_mode,
        two_window_partition_metrics,
        window_layout_state,
    )


class WorkspaceFollower:
    def __init__(self, daemon, config):
        self.daemon = daemon
        self.config = dict(config)
        self.interval = float(config.get("interval", 0.25))
        self.stable_polls = int(config.get("stable_polls", 2))
        self.edge_tolerance = int(config.get("right_edge_tolerance", 40))
        self.stop_event = threading.Event()
        self.condition = threading.Condition()
        self.thread = threading.Thread(
            target=self._run,
            name="workspace-follower",
            daemon=True,
        )
        self.revision = 0
        self.current_target = None
        self.current_mode = None
        self.current_signature = None
        self.pending_signature = None
        self.pending_polls = 0
        self.last_result = None
        self.last_error = None
        self.last_poll_ms = None
        self.applied_count = 0
        self.started_ms = int(time.time() * 1000)

    def start(self):
        self.thread.start()

    def stop(self):
        self.stop_event.set()
        with self.condition:
            self.condition.notify_all()
        if self.thread.is_alive():
            self.thread.join(timeout=2.0)

    def wake(self):
        with self.condition:
            self.condition.notify_all()

    def _resolve_agent(self):
        return self.daemon.find_window_info(
            title_contains=self.config.get("agent_title_contains"),
            window_hwnd=self.config.get("agent_hwnd"),
            include_minimized=True,
        )

    def _commit_binding(self, signature, agent, selection):
        target = selection["window"]
        target_hwnd = int(target["hwnd"])
        target_rect = [int(v) for v in target["rect"]]
        mode = selection.get("mode", "split")
        with self.daemon.stage_lock:
            stage_config = dict(self.daemon.stage_config)
        stage_config.setdefault("agent_size", [610, 750])
        stage_config.setdefault("agent_anchor", "bottom_left")
        stage_config.setdefault("agent_margins", [0, 0])
        planned_agent_rect = selection.get(
            "planned_agent_rect", selection.get("agent_complement_rect")
        )
        if signature == self.pending_signature:
            self.pending_polls += 1
        else:
            self.pending_signature = signature
            self.pending_polls = 1
        if self.pending_polls < self.stable_polls:
            self.last_result = {
                "status": "candidate_stabilizing",
                "target_hwnd": target_hwnd,
                "target_title": target.get("title"),
                "target_rect": target_rect,
                "mode": mode,
                "planned_agent_rect": planned_agent_rect,
                "stable_polls": self.pending_polls,
                "required_polls": self.stable_polls,
            }
            return stage_config, False, False, self.current_mode

        if signature == self.current_signature:
            return stage_config, True, False, self.current_mode
        previous_target = int(self.current_target or 0)
        previous_mode = self.current_mode
        self.current_target = target_hwnd
        self.current_mode = mode
        self.current_signature = signature
        self.revision += 1
        with self.daemon.stage_lock:
            config = dict(self.daemon.stage_config)
            config["agent_hwnd"] = int(agent["hwnd"])
            config["target_hwnd"] = target_hwnd
            target_layout = selection.get("target_layout", "right_half")
            if target_layout not in ("left_half", "right_half"):
                target_layout = "right_half"
            config["preferred_layout"] = target_layout
            config["follow_right_half"] = True
            self.daemon.stage_config = config
            self.daemon._stage_target_attempted = True
            self.daemon.stage_mode = (
                "fullscreen" if mode == "fullscreen" else "split"
            )
            if (
                previous_target
                and previous_target != target_hwnd
                or previous_mode != mode
            ):
                self.daemon.stage_resume_cursor = None
                self.daemon.stage_cursor_at_agent = False
        return stage_config, True, True, previous_mode

    def _commit_yield(
        self,
        signature,
        agent,
        selection,
        work_area,
        foreground_hwnd,
    ):
        if signature == self.pending_signature:
            self.pending_polls += 1
        else:
            self.pending_signature = signature
            self.pending_polls = 1
        reason = selection.get("reason", "follow_yield")
        if self.pending_polls < self.stable_polls:
            self.last_result = {
                "status": "candidate_stabilizing",
                "mode": "yield",
                "reason": reason,
                "stable_polls": self.pending_polls,
                "required_polls": self.stable_polls,
            }
            return
        if self.current_mode == "yield" and self.current_signature == signature:
            if isinstance(self.last_result, dict):
                steady = dict(self.last_result)
                steady["revision"] = self.revision
                steady["agent_rect_after"] = list(agent.get("rect") or [])
                steady["foreground_hwnd"] = int(foreground_hwnd or 0)
                self.last_result = steady
            return
        agent_hwnd = int(agent["hwnd"])
        released = bool(self.daemon._release_window_topmost(agent_hwnd))
        if released:
            time.sleep(0.05)
        agent_after = self.daemon.describe_window(agent_hwnd)
        self.current_target = None
        self.current_mode = "yield"
        self.current_signature = signature
        self.revision += 1
        with self.daemon.stage_lock:
            config = dict(self.daemon.stage_config)
            config["agent_hwnd"] = agent_hwnd
            config["follow_right_half"] = False
            self.daemon.stage_config = config
            self.daemon.stage_mode = None
            self.daemon.stage_resume_cursor = None
            self.daemon.stage_cursor_at_agent = False
        result = {
            "status": "yielded",
            "mode": "yield",
            "reason": reason,
            "revision": self.revision,
            "agent_hwnd": agent_hwnd,
            "agent_rect_before": agent.get("rect"),
            "agent_rect_after": agent_after.get("rect"),
            "topmost_released": released,
            "occupied_windows": list(selection.get("occupied_windows") or []),
            "foreground_hwnd": int(foreground_hwnd or 0),
            "work_area": list(work_area),
            "stable_polls": self.pending_polls,
        }
        self._publish_result(result, True)

    @staticmethod
    def _rect_close(actual, planned, tolerance=3):
        if not actual or not planned or len(actual) != 4 or len(planned) != 4:
            return False
        return all(
            abs(int(actual[index]) - int(planned[index])) <= int(tolerance)
            for index in range(4)
        )

    def _publish_result(self, result, success):
        self.last_result = result
        if success:
            self.applied_count += 1
        self.daemon.events.publish({
            "type": "workspace_follow",
            "priority": 500,
            **result,
        })
        handler = getattr(self.daemon, "on_workspace_follow_result", None)
        if handler is not None:
            try:
                handler(result)
            except Exception as error:
                self.daemon.events.publish({
                    "type": "visual_autopilot_error",
                    "message": "%s: %s" % (type(error).__name__, error),
                    "target_hwnd": result.get("target_hwnd"),
                })

    def _poll_locked(self):
        agent = self._resolve_agent()
        agent_hwnd = int(agent["hwnd"])
        work_area = self.daemon._work_area_bounds()
        foreground_hwnd = self.daemon.foreground_hwnd()
        windows = self.daemon.visible_window_infos()
        selection = select_follow_workspace_mode(
            windows,
            work_area,
            foreground_hwnd=foreground_hwnd,
            agent_hwnd=agent_hwnd,
            edge_tolerance=self.edge_tolerance,
            min_agent_width=200,
            keep_fullscreen=self.current_mode == "fullscreen",
            fullscreen_hwnd=(
                self.current_target
                if self.current_mode == "fullscreen"
                else None
            ),
        )
        if selection is None:
            selection = {
                "mode": "yield",
                "reason": "no_followable_window",
                "occupied_windows": [],
            }
        if selection.get("mode") == "yield":
            reason = selection.get("reason")
            occupied = tuple(
                (
                    int(item.get("hwnd", 0) or 0),
                    tuple(int(v) for v in (item.get("rect") or [])),
                )
                for item in (selection.get("occupied_windows") or [])
            )
            self._commit_yield(
                ("yield", reason, occupied),
                agent,
                selection,
                work_area,
                foreground_hwnd,
            )
            return
        target = selection["window"]
        mode = selection["mode"]
        if mode == "fullscreen":
            with self.daemon.stage_lock:
                config_snapshot = dict(self.daemon.stage_config)
            config_snapshot.setdefault("agent_size", [610, 750])
            config_snapshot.setdefault("agent_anchor", "bottom_left")
            config_snapshot.setdefault("agent_margins", [0, 0])
            x, y, width, height = self.daemon._agent_rect(config_snapshot)
            planned = [int(x), int(y), int(x + width), int(y + height)]
            selection["planned_agent_rect"] = planned
            signature = (
                mode,
                int(target["hwnd"]),
                tuple(int(v) for v in target["rect"]),
                tuple(planned),
            )
        else:
            planned = selection["agent_complement_rect"]
            signature = (
                mode,
                int(target["hwnd"]),
                tuple(int(v) for v in target["rect"]),
                tuple(int(v) for v in planned),
            )
        (
            stage_config,
            stable,
            binding_changed,
            previous_mode,
        ) = self._commit_binding(signature, agent, selection)
        if not stable:
            return
        target_hwnd = int(target["hwnd"])
        target_rect = [int(v) for v in target["rect"]]
        agent_before = self.daemon.describe_window(agent_hwnd)
        if mode == "fullscreen":
            foreground_before = self.daemon.foreground_hwnd()
            small_ok = self._rect_close(
                agent_before.get("rect"), planned, tolerance=3
            )
            if not binding_changed and small_ok:
                steady = dict(self.last_result or {})
                previous_after = steady.get("foreground_after_hwnd")
                steady.update({
                    "status": "steady",
                    "mode": "fullscreen_small",
                    "display_mode": "topmost_no_activate",
                    "revision": self.revision,
                    "target_hwnd": target_hwnd,
                    "target_title": target.get("title"),
                    "target_rect": target_rect,
                    "agent_rect": agent_before.get("rect"),
                    "planned_agent_rect": planned,
                    "foreground_hwnd": foreground_before,
                    "foreground_preserved": bool(
                        previous_after is None
                        or int(previous_after) == int(foreground_before)
                    ),
                    "stable_polls": self.pending_polls,
                })
                self.last_result = steady
                return
            placed = False
            attempts = 0
            foreground_after = foreground_before
            if not small_ok or previous_mode != "fullscreen":
                for attempts in range(1, 3):
                    foreground_before = self.daemon.foreground_hwnd()
                    placed, planned, full_fit = self.daemon._place_agent(
                        agent_hwnd,
                        -1,
                        stage_config,
                        "fullscreen",
                        target_rect=target_rect,
                        preserve_zorder=False,
                    )
                    time.sleep(0.10)
                    agent_after = self.daemon.describe_window(agent_hwnd)
                    foreground_after = self.daemon.foreground_hwnd()
                    small_ok = bool(
                        self._rect_close(
                            agent_after.get("rect"), planned, tolerance=3
                        )
                        and foreground_after == foreground_before
                    )
                    if small_ok:
                        break
            agent_after = self.daemon.describe_window(agent_hwnd)
            target_after = self.daemon.describe_window(target_hwnd)
            result = {
                "status": (
                    "applied" if small_ok else "fullscreen_overlay_failed"
                ),
                "mode": "fullscreen_small",
                "display_mode": "topmost_no_activate",
                "revision": self.revision,
                "target_hwnd": target_hwnd,
                "target_title": target_after.get("title"),
                "target_rect": target_after.get("rect"),
                "agent_hwnd": agent_hwnd,
                "agent_rect_before": agent_before.get("rect"),
                "agent_rect_after": agent_after.get("rect"),
                "planned_agent_rect": planned,
                "foreground_before_hwnd": foreground_before,
                "foreground_after_hwnd": foreground_after,
                "foreground_preserved": bool(
                    foreground_after == foreground_before
                ),
                "placement_attempts": attempts,
                "placed": bool(placed),
                "stable_polls": self.pending_polls,
            }
            self._publish_result(result, small_ok)
            return
        partition = two_window_partition_metrics(
            agent_before.get("rect"), target_rect, work_area
        )
        if not binding_changed and partition.get("ok"):
            self.last_result = {
                "status": "steady",
                "mode": "split",
                "revision": self.revision,
                "target_hwnd": target_hwnd,
                "target_title": target.get("title"),
                "target_rect": target_rect,
                "target_width_px": selection["target_width_px"],
                "agent_rect": agent_before.get("rect"),
                "agent_width_px": (
                    int(agent_before["rect"][2])
                    - int(agent_before["rect"][0])
                    if agent_before.get("rect")
                    else None
                ),
                "partition": partition,
                "stable_polls": self.pending_polls,
            }
            return
        placed = False
        attempts = 0
        preserve_zorder = previous_mode != "fullscreen"
        if not partition.get("ok") or previous_mode == "fullscreen":
            for attempts in range(1, 3):
                placed, planned, split_fit = self.daemon._place_agent(
                    agent_hwnd,
                    target_hwnd,
                    stage_config,
                    "split",
                    target_rect=target_rect,
                    preserve_zorder=preserve_zorder,
                )
                time.sleep(0.10)
                agent_after = self.daemon.describe_window(agent_hwnd)
                target_after = self.daemon.describe_window(target_hwnd)
                target_rect = list(target_after.get("rect") or target_rect)
                partition = two_window_partition_metrics(
                    agent_after.get("rect"), target_rect, work_area
                )
                if partition.get("ok"):
                    break
        else:
            attempts = 0
            planned = selection["agent_complement_rect"]
        agent_after = self.daemon.describe_window(agent_hwnd)
        target_after = self.daemon.describe_window(target_hwnd)
        result = {
            "status": "applied" if partition.get("ok") else "geometry_failed",
            "mode": "split",
            "revision": self.revision,
            "target_hwnd": target_hwnd,
            "target_title": target_after.get("title"),
            "target_rect": target_after.get("rect"),
            "target_layout": window_layout_state(
                target_after.get("rect"), work_area
            ),
            "agent_hwnd": agent_hwnd,
            "agent_rect_before": agent_before.get("rect"),
            "agent_rect_after": agent_after.get("rect"),
            "planned_agent_rect": planned,
            "partition": partition,
            "placement_attempts": attempts,
            "placed": bool(placed),
            "stable_polls": self.pending_polls,
            "target_width_px": selection["target_width_px"],
            "agent_width_px": (
                int(agent_after["rect"][2]) - int(agent_after["rect"][0])
                if agent_after.get("rect")
                else None
            ),
        }
        self._publish_result(result, partition.get("ok"))

    def _run(self):
        while not self.stop_event.is_set():
            started = time.perf_counter()
            try:
                with self.daemon.action_lock:
                    if not self.stop_event.is_set():
                        self._poll_locked()
                self.last_error = None
            except Exception as error:
                self.last_error = "%s: %s" % (type(error).__name__, error)
                self.last_result = {
                    "status": "error",
                    "error": self.last_error,
                }
                self.daemon.events.publish({
                    "type": "workspace_follow_error",
                    "priority": 500,
                    "error": self.last_error,
                })
            self.last_poll_ms = round(
                (time.perf_counter() - started) * 1000.0, 2
            )
            with self.condition:
                if not self.stop_event.is_set():
                    self.condition.wait(self.interval)

    def status(self):
        with self.condition:
            return {
                "enabled": True,
                "running": self.thread.is_alive(),
                "config": dict(self.config),
                "revision": self.revision,
                "current_target_hwnd": self.current_target,
                "current_mode": self.current_mode,
                "pending_polls": self.pending_polls,
                "stable_polls": self.stable_polls,
                "applied_count": self.applied_count,
                "last_poll_ms": self.last_poll_ms,
                "last_result": dict(self.last_result) if self.last_result else None,
                "last_error": self.last_error,
            }
