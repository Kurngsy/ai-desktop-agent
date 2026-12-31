"""Task-scoped routing and automatic adoption of existing desktop capabilities.

The router is deterministic and model-free. It only observes structured RPC
facts; window titles, screen text and UIA names never drive a decision.
"""

import collections
import copy
import hashlib
import json
import threading
import time


TASK_IDLE_S = 90.0
AUTO_WAIT_WINDOW_S = 2.0
REPEAT_OBSERVATION_WINDOW_S = 10.0
REPEAT_BATCH_THRESHOLD = 3
MAP_REPEAT_THRESHOLD = 2
MAX_AUTO_WATCHERS = 2
UIA_PROJECTION_LIMIT = 24
UIA_PROBE_TIMEOUT_S = 1.5

LOADING_OUTCOMES = frozenset((
    "stable_loading_candidate",
    "unchanged_candidate",
    "timed_out",
))


def _digest(value):
    encoded = json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _region_key(region):
    if not isinstance(region, (list, tuple)) or len(region) != 4:
        return None
    try:
        return tuple(int(value) for value in region)
    except (TypeError, ValueError):
        return None


def _compact_uia_elements(elements):
    compact = []
    for item in list(elements or [])[:UIA_PROJECTION_LIMIT]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        compact.append({
            "element_id": str(item.get("element_id") or ""),
            "name": name[:240] + ("..." if len(name) > 240 else ""),
            "role": str(item.get("role") or ""),
            "control_type": int(item.get("control_type") or 0),
            "automation_id": str(item.get("automation_id") or "")[:160],
            "class_name": str(item.get("class_name") or "")[:160],
            "rect": list(item.get("rect") or []),
            "center": list(item.get("center") or []),
            "coordinate_space": "screen_px",
            "interactive": bool(item.get("interactive", False)),
            "enabled": bool(item.get("enabled", False)),
            "focusable": bool(item.get("focusable", False)),
            "focused": bool(item.get("focused", False)),
            "offscreen": bool(item.get("offscreen", False)),
        })
    return compact


class BoundedUIAProbe:
    """A single reusable UIA worker so abandoned COM calls cannot accumulate."""

    def __init__(self, timeout_s=UIA_PROBE_TIMEOUT_S, monotonic=None):
        self.timeout_s = float(timeout_s)
        self.monotonic = monotonic or time.monotonic
        self.condition = threading.Condition()
        self.stopped = False
        self.request = None
        self.result = None
        self.completed = None
        self.busy = False
        self.cache = collections.OrderedDict()
        self.thread = threading.Thread(
            target=self._worker, name="capability-uia-probe", daemon=True
        )
        self.thread.start()

    def _worker(self):
        inspector = None
        while True:
            with self.condition:
                while self.request is None and not self.stopped:
                    self.condition.wait()
                if self.stopped:
                    return
                request = self.request
                self.request = None
                self.busy = True
            completed = None
            try:
                inspector_factory, hwnd = request
                if inspector is None:
                    inspector = inspector_factory()
                tree = inspector.elements_for_hwnd(
                    int(hwnd),
                    max_elements=UIA_PROJECTION_LIMIT,
                    interactive_only=True,
                    include_offscreen=False,
                )
                elements = _compact_uia_elements(tree.get("elements") or [])
                completed = {
                    "backend": "uia",
                    "elements": elements,
                    "element_count": len(elements),
                    "truncated": bool(tree.get("truncated", False)),
                    "automatic": True,
                }
            except Exception as error:
                inspector = None
                completed = {
                    "backend": "uia",
                    "elements": [],
                    "element_count": 0,
                    "automatic": True,
                    "unavailable": "%s: %s" % (type(error).__name__, error),
                }
            with self.condition:
                self.result = completed
                self.completed = request
                self.busy = False
                self.condition.notify_all()

    def probe(self, inspector_factory, hwnd):
        hwnd = int(hwnd)
        now = self.monotonic()
        with self.condition:
            cached = self.cache.get(hwnd)
            if cached is not None and now - cached[0] <= 0.75:
                return copy.deepcopy(cached[1])
            if self.request is not None or self.busy:
                # A timed-out COM call is still occupying the one worker.
                return None
            if self.stopped or (self.thread is not None and not self.thread.is_alive()):
                return None
            self.result = None
            self.completed = None
            self.request = (inspector_factory, hwnd)
            self.condition.notify_all()
            deadline = self.monotonic() + self.timeout_s
            while self.result is None:
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    return None
                self.condition.wait(remaining)
            result = copy.deepcopy(self.result)
            self.cache[hwnd] = (self.monotonic(), copy.deepcopy(result))
            while len(self.cache) > 16:
                self.cache.popitem(last=False)
            return result

    def close(self):
        with self.condition:
            self.stopped = True
            self.condition.notify_all()


class CapabilityAssistManager:
    """Bounded in-memory task leases, trigger state and structured hints."""

    def __init__(self, monotonic=None):
        self.monotonic = monotonic or time.monotonic
        self.lock = threading.RLock()
        self.current = None
        self.next_task_id = 1
        self.batch_counts = collections.OrderedDict()
        self.map_counts = collections.OrderedDict()
        self.dedupe = collections.OrderedDict()
        self.counters = collections.Counter()
        self.uia_probe = BoundedUIAProbe()

    def _now(self, now):
        return self.monotonic() if now is None else float(now)

    @staticmethod
    def _public_lease(lease):
        if lease is None:
            return None
        return {
            "task_id": lease["task_id"],
            "scope": "active_task",
            "target_hwnd": lease["target_hwnd"],
            "region": list(lease["region"]) if lease.get("region") else None,
            "started_ms": lease["started_ms"],
            "last_activity_ms": lease["last_activity_ms"],
            "idle_expires_ms": lease["idle_expires_ms"],
            "auto_watchers": dict(lease["auto_watchers"]),
            "ephemeral_skills": list(lease["ephemeral_skills"]),
            "auto_maps": list(lease["auto_maps"]),
        }

    def _close_locked(self):
        lease = self.current
        self.current = None
        return copy.deepcopy(lease)

    def expire(self, now=None):
        now = self._now(now)
        with self.lock:
            lease = self.current
            if lease is None:
                return None
            if now - lease["last_activity_monotonic"] <= lease["idle_timeout_s"]:
                return None
            return self._close_locked()

    def close_task(self):
        with self.lock:
            return self._close_locked()

    def touch(self, target_hwnd, region=None, now=None):
        now = self._now(now)
        target_hwnd = int(target_hwnd)
        if target_hwnd <= 0:
            return None
        released = None
        with self.lock:
            expired = self.expire(now)
            if expired is not None:
                released = expired
            lease = self.current
            if lease is not None and lease["target_hwnd"] != target_hwnd:
                released = self._close_locked()
                lease = None
            if lease is None:
                lease = {
                    "task_id": "auto-task-%d" % self.next_task_id,
                    "target_hwnd": target_hwnd,
                    "region": list(region) if region else None,
                    "started_ms": int(time.time() * 1000),
                    "last_activity_ms": int(time.time() * 1000),
                    "last_activity_monotonic": now,
                    "idle_timeout_s": TASK_IDLE_S,
                    "idle_expires_ms": int(time.time() * 1000) + int(TASK_IDLE_S * 1000),
                    "auto_watchers": {},
                    "ephemeral_skills": [],
                    "auto_maps": [],
                    "last_action": None,
                    "observations": collections.OrderedDict(),
                    "waited_jobs": set(),
                }
                self.next_task_id += 1
                self.current = lease
            lease["last_activity_monotonic"] = now
            lease["last_activity_ms"] = int(time.time() * 1000)
            lease["idle_expires_ms"] = lease["last_activity_ms"] + int(TASK_IDLE_S * 1000)
            if region:
                lease["region"] = list(region)
            return released

    def note_action(self, target_hwnd, op, params, job_id, roi=None, now=None):
        now = self._now(now)
        self.touch(target_hwnd, region=roi, now=now)
        with self.lock:
            if self.current is None:
                return
            if str(op) not in ("click", "key", "type", "drag", "scroll"):
                return
            public_params = {
                key: value for key, value in dict(params or {}).items()
                if key not in ("token", "request_id")
            }
            self.current["last_action"] = {
                "job_id": str(job_id),
                "target_hwnd": int(target_hwnd),
                "roi": list(roi) if roi else None,
                "op": str(op),
                "params_digest": _digest(public_params),
                "monotonic": now,
            }
            self.counters["actions_observed"] += 1

    def should_auto_wait(self, target_hwnd, region, has_baseline, now=None):
        if target_hwnd is None or not has_baseline:
            return False
        now = self._now(now)
        with self.lock:
            lease = self.current
            if lease is None or lease["target_hwnd"] != int(target_hwnd):
                return False
            action = lease.get("last_action")
            if action is None or now - action["monotonic"] > AUTO_WAIT_WINDOW_S:
                return False
            if action["job_id"] in lease["waited_jobs"]:
                return False
            lease["waited_jobs"].add(action["job_id"])
            self.counters["auto_wait_ready"] += 1
            return True

    def note_observation(
        self, target_hwnd, region, image_digest=None, readiness=None, now=None
    ):
        now = self._now(now)
        key = (int(target_hwnd), _region_key(region))
        with self.lock:
            lease = self.current
            if lease is None or lease["target_hwnd"] != int(target_hwnd):
                return None
            history = lease["observations"]
            previous = history.get(key)
            outcome = "ready"
            if isinstance(readiness, dict):
                outcome = str(readiness.get("outcome") or "ready")
            loading = outcome in LOADING_OUTCOMES
            repeated = bool(
                previous is not None
                and now - previous["monotonic"] <= REPEAT_OBSERVATION_WINDOW_S
                and (
                    loading
                    or previous["loading"]
                    or (image_digest and previous["image_digest"] == image_digest)
                )
            )
            record = {
                "monotonic": now,
                "image_digest": image_digest,
                "outcome": outcome,
                "loading": loading,
            }
            history[key] = record
            history.move_to_end(key)
            while len(history) > 16:
                history.popitem(last=False)
            watcher_key = "%d:%s" % (int(target_hwnd), ",".join(str(v) for v in key[1] or ()))
            watcher_needed = bool(
                repeated
                and watcher_key not in lease["auto_watchers"]
                and len(lease["auto_watchers"]) < MAX_AUTO_WATCHERS
            )
            result = {
                "repeated": repeated,
                "outcome": outcome,
                "watcher_key": watcher_key,
                "watcher_needed": watcher_needed,
            }
            if watcher_needed:
                self.counters["auto_watcher_requested"] += 1
            return result

    def mark_auto_watcher(self, watcher_key, watch_id):
        with self.lock:
            if self.current is not None and watcher_key not in self.current["auto_watchers"]:
                self.current["auto_watchers"][watcher_key] = str(watch_id)
                self.counters["auto_watchers_created"] += 1

    def forget_auto_watcher(self, watch_id):
        watch_id = str(watch_id)
        with self.lock:
            if self.current is None:
                return
            for key, value in list(self.current["auto_watchers"].items()):
                if str(value) == watch_id:
                    self.current["auto_watchers"].pop(key, None)
                    return

    def map_observation(self, focus, now=None):
        entries = []
        for item in list(focus or [])[:4]:
            if not isinstance(item, dict) or not item.get("label"):
                continue
            if item.get("annotation_stale") or item.get("stale"):
                continue
            bbox = list(item.get("bbox_norm") or [])
            if len(bbox) != 4:
                continue
            entries.append({
                "label": str(item.get("label"))[:240],
                "bbox_norm": [round(float(value), 6) for value in bbox],
            })
        if not entries:
            return None
        signature = _digest(sorted(entries, key=lambda item: (item["label"], item["bbox_norm"])))
        name = "auto-%s" % signature[:16]
        now = self._now(now)
        with self.lock:
            record = self.map_counts.get(signature)
            if record is None:
                record = {"count": 0, "last_monotonic": now, "saved": False, "name": name}
            if now - record["last_monotonic"] > TASK_IDLE_S:
                record["count"] = 0
            record["count"] += 1
            record["last_monotonic"] = now
            self.map_counts[signature] = record
            while len(self.map_counts) > 32:
                self.map_counts.popitem(last=False)
            ready = record["count"] >= MAP_REPEAT_THRESHOLD and not record["saved"]
            return {
                "ready": ready,
                "known": bool(record.get("saved")),
                "name": name,
                "signature": signature,
            }

    def mark_map_saved(self, signature, name):
        with self.lock:
            record = self.map_counts.get(signature)
            if record is not None:
                record["saved"] = True
                record["name"] = name
            if self.current is not None and name not in self.current["auto_maps"]:
                self.current["auto_maps"].append(name)
            self.counters["auto_maps_created"] += 1

    def mark_map_loaded(self, signature, name):
        with self.lock:
            if self.current is not None and name not in self.current["auto_maps"]:
                self.current["auto_maps"].append(name)
                self.counters["auto_maps_loaded"] += 1

    @staticmethod
    def batch_fingerprint(steps):
        normalized = []
        for step in steps or []:
            if not isinstance(step, dict):
                return None
            if step.get("expect") or step.get("save"):
                return None
            method = str(step.get("method") or "")
            if method not in ("action", "act", "sleep"):
                return None
            params = copy.deepcopy(step.get("params") or {})
            if method in ("action", "act"):
                for key in ("wait", "wait_ms", "stage"):
                    params.pop(key, None)
            normalized.append({
                "method": "action" if method == "act" else method,
                "params": params,
            })
        if not normalized or len(normalized) > 32:
            return None
        if not any(item["method"] == "action" for item in normalized):
            return None
        return normalized, _digest(normalized)

    def note_batch(self, steps, succeeded, now=None):
        if not succeeded:
            return None
        compilation = self.batch_fingerprint(steps)
        if compilation is None:
            return None
        normalized, fingerprint = compilation
        now = self._now(now)
        with self.lock:
            if self.current is None:
                return {"count": 0, "ready": False}
            record = self.batch_counts.get(fingerprint)
            task_id = self.current["task_id"]
            if record is None:
                record = {
                    "count": 0,
                    "last_monotonic": now,
                    "compiled": False,
                    "name": "auto-seq-%s" % fingerprint[:16],
                    "task_id": task_id,
                }
            if (
                now - record["last_monotonic"] > TASK_IDLE_S
                or record.get("task_id") != task_id
            ):
                record["count"] = 0
                record["compiled"] = False
                record["task_id"] = task_id
            record["count"] += 1
            record["last_monotonic"] = now
            self.batch_counts[fingerprint] = record
            while len(self.batch_counts) > 32:
                self.batch_counts.popitem(last=False)
            ready = record["count"] >= REPEAT_BATCH_THRESHOLD and not record["compiled"]
            if not ready:
                return {"count": record["count"], "ready": False}
            record["compiled"] = True
            steps_definition = []
            for item in normalized:
                if item["method"] == "sleep":
                    steps_definition.append({
                        "type": "sleep",
                        "seconds": float(item["params"].get("seconds", 0.1)),
                    })
                else:
                    steps_definition.append({"type": "action", "params": item["params"]})
            self.counters["auto_skills_compiled"] += 1
            return {
                "count": record["count"],
                "ready": True,
                "name": record["name"],
                "definition": {
                    "name": record["name"],
                    "description": "Task-scoped deterministic skill compiled from repeated identical batches.",
                    "steps": steps_definition,
                    "require_confirmation": False,
                    "origin": "auto",
                    "ephemeral": True,
                },
            }

    def reusable_batch_skill(self, steps):
        compilation = self.batch_fingerprint(steps)
        if compilation is None:
            return None
        _normalized, fingerprint = compilation
        with self.lock:
            if self.current is None:
                return None
            record = self.batch_counts.get(fingerprint)
            if (
                record is None
                or not record.get("compiled")
                or record.get("task_id") != self.current["task_id"]
            ):
                return None
            return {
                "name": record["name"],
                "target_hwnd": self.current["target_hwnd"],
            }

    def mark_ephemeral_skill(self, name):
        with self.lock:
            if self.current is not None and name not in self.current["ephemeral_skills"]:
                self.current["ephemeral_skills"].append(str(name))

    def projection(self, inspector_factory, hwnd):
        result = self.uia_probe.probe(inspector_factory, int(hwnd))
        if result is not None:
            with self.lock:
                self.counters["auto_ui_projections"] += 1
        return result

    def hints_for(self, method, params, response, now=None):
        params = params or {}
        response = response or {}
        hints = []

        def add(target_method, target_params, reason):
            if len(hints) < 2 and all(
                item["method"] != target_method or item["params"] != target_params
                for item in hints
            ):
                hints.append({
                    "method": target_method,
                    "params": target_params,
                    "reason": reason,
                    "expires": "task_lease_or_state_change",
                })

        if method == "snapshot":
            snapshot = response.get("snapshot") or {}
            readiness = snapshot.get("readiness") or {}
            outcome = readiness.get("outcome")
            target = snapshot.get("target_window") or {}
            target_params = {}
            if target.get("hwnd") is not None:
                target_params["window_hwnd"] = int(target["hwnd"])
            if outcome in LOADING_OUTCOMES:
                add(
                    "snapshot",
                    dict(target_params, wait_ready=True, timeout=4.0),
                    "previous frame remained loading, unchanged, or timed out",
                )
            context = snapshot.get("visual_context") or {}
            if int(context.get("change_count") or 0) > 0 and context.get("scene_rev"):
                add(
                    "visual_diff",
                    {"since_rev": max(0, int(context["scene_rev"]) - 1)},
                    "the active task visual scene contains detected changes",
                )
        elif method == "ui_tree" and not response.get("elements"):
            add(
                "snapshot",
                {"window_hwnd": params.get("window_hwnd"), "wait_ready": True},
                "UIA exposed no usable elements; visual fallback is appropriate",
            )
        elif method in ("wait", "wait_job"):
            verification = response.get("verification") or {}
            if response.get("finished") and response.get("ok") and verification.get("status") != "confirmed":
                add(
                    "snapshot",
                    {"wait_ready": True, "timeout": 4.0},
                    "the action completed without a mechanical postcondition",
                )
        assist = response.get("capability_assist") or {}
        for adopted in assist.get("adopted") or []:
            if adopted.get("capability") == "ephemeral_skill_compiled":
                add(
                    "visual_skill_run",
                    {"name": adopted.get("name")},
                    "an identical action batch was observed three times in this task",
                )
            elif adopted.get("capability") == "auto_watcher" and adopted.get("watch_id"):
                add(
                    "wait_watch",
                    {"id": adopted["watch_id"], "condition": "motion_gt", "timeout": 5.0},
                    "a task-scoped watcher is now tracking the repeated ROI",
                )
        return hints

    def status(self, now=None):
        now = self._now(now)
        with self.lock:
            lease = self.current
            expired = bool(
                lease is not None
                and now - lease["last_activity_monotonic"] > lease["idle_timeout_s"]
            )
            return {
                "scope": "active_task_only",
                "storage": "memory_only",
                "model_calls": False,
                "idle_timeout_s": TASK_IDLE_S,
                "task": self._public_lease(self.current),
                "expired": expired,
                "counters": dict(self.counters),
            }

    def close(self):
        self.uia_probe.close()


__all__ = ["CapabilityAssistManager"]
