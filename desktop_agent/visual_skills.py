"""AI-authored deterministic visual skills executed inside the local daemon.

A skill contains only bounded, neutral steps. It cannot call a model, infer
business meaning, or create nested skills. All real input still goes through
the daemon's existing action, stage, draft-intervention and interference path.
"""

import collections
import copy
import json
import math
import os
from pathlib import Path
import threading
import time

try:
    from desktop_agent.visual_world import validate_condition
except ImportError:
    from visual_world import validate_condition


MAX_SKILLS = 64
MAX_STEPS = 32
MAX_FINISHED_RUNS = 32
MAX_DESCRIPTION = 512
MAX_EMIT_BYTES = 4096
ACTION_OPS = frozenset(("move", "click", "drag", "scroll", "key", "type"))
STEP_TYPES = frozenset((
    "visual_wait", "visual_click", "visual_annotate", "action", "sleep", "emit",
))


class _SkillStopped(Exception):
    pass


class _SkillFailure(Exception):
    def __init__(self, kind, message, details=None, hint=None):
        super().__init__(message)
        self.kind = kind
        self.details = details or {}
        self.hint = hint


def _now_ms():
    return time.time() * 1000.0


def _default_serialize_error(error):
    payload = {
        "type": type(error).__name__,
        "message": str(error),
    }
    if getattr(error, "kind", None):
        payload["kind"] = error.kind
    if getattr(error, "details", None):
        payload["details"] = copy.deepcopy(error.details)
    if getattr(error, "hint", None):
        payload["hint"] = error.hint
    return payload


def _finite_number(value, name, minimum, maximum):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError("%s must be a finite number" % name)
    value = float(value)
    if value < minimum or value > maximum:
        raise ValueError("%s must be between %s and %s" % (name, minimum, maximum))
    return value


def _identifier(value, name):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("%s must be a non-empty string of at most 128 characters" % name)
    return value.strip()


def _replace_current_revision(value, revision):
    if value == "$current_rev":
        return int(revision)
    if isinstance(value, list):
        return [_replace_current_revision(item, revision) for item in value]
    if isinstance(value, dict):
        return {key: _replace_current_revision(item, revision) for key, item in value.items()}
    return value


class VisualSkillManager:
    def __init__(
        self,
        world_provider,
        action_call,
        wait_job,
        enter_stage,
        exit_stage,
        draft_check,
        publish,
        runtime_path,
        serialize_error=None,
        now_ms=None,
        monotonic=None,
    ):
        self.world_provider = world_provider
        self.action_call = action_call
        self.wait_job = wait_job
        self.enter_stage = enter_stage
        self.exit_stage = exit_stage
        self.draft_check = draft_check
        self.publish = publish or (lambda event: None)
        self.serialize_error = serialize_error or _default_serialize_error
        self.now_ms = now_ms or _now_ms
        self.monotonic = monotonic or time.monotonic
        self.runtime_path = Path(runtime_path)
        self.lock = threading.RLock()
        self.skills = collections.OrderedDict()
        self.next_run_id = 1
        self.active_run = None
        self.active_stop = None
        self.active_thread = None
        self.finished_runs = collections.deque(maxlen=MAX_FINISHED_RUNS)
        self.restore_error = None
        self._restore()

    def _restore(self):
        if not self.runtime_path.exists():
            return
        try:
            payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
            records = payload.get("skills") if isinstance(payload, dict) else None
            if not isinstance(records, list):
                raise ValueError("visual skills file has no skills list")
            for record in records[:MAX_SKILLS]:
                normalized = self._validate_definition(record)
                normalized["revision"] = int(record.get("revision", 1))
                normalized["updated_ms"] = float(record.get("updated_ms", self.now_ms()))
                self.skills[normalized["name"]] = normalized
        except Exception as error:
            self.restore_error = "%s: %s" % (type(error).__name__, error)
            self.skills.clear()

    def _persist(self):
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.runtime_path.with_suffix(".tmp")
        payload = {
            "schemaVersion": 1,
            "skills": copy.deepcopy(list(self.skills.values())),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.runtime_path))

    def _validate_step(self, step):
        if not isinstance(step, dict):
            raise ValueError("visual skill step must be an object")
        kind = step.get("type")
        if kind not in STEP_TYPES:
            raise ValueError("unsupported visual skill step type: %s" % kind)
        normalized = copy.deepcopy(step)
        normalized["type"] = kind
        if kind == "visual_wait":
            condition = normalized.get("condition")
            validate_condition(_replace_current_revision(condition, 0))
            normalized.setdefault("timeout_s", 10.0)
            normalized["timeout_s"] = _finite_number(
                normalized["timeout_s"], "visual_wait.timeout_s", 0.01, 86400.0
            )
        elif kind == "visual_click":
            selectors = [key for key in ("region_id", "annotation_label") if normalized.get(key)]
            if len(selectors) != 1:
                raise ValueError("visual_click requires exactly one of region_id or annotation_label")
            for key in selectors:
                normalized[key] = _identifier(normalized[key], key)
            normalized["require_stable_ms"] = _finite_number(
                normalized.get("require_stable_ms", 0), "visual_click.require_stable_ms", 0, 3600000
            )
            normalized["duration"] = _finite_number(
                normalized.get("duration", 0.18), "visual_click.duration", 0.01, 5.0
            )
            normalized["button"] = str(normalized.get("button", "left")).lower()
            if normalized["button"] not in ("left", "right", "middle"):
                raise ValueError("visual_click.button must be left, right or middle")
            count = normalized.get("count", 1)
            if isinstance(count, bool) or not isinstance(count, int) or count < 1 or count > 5:
                raise ValueError("visual_click.count must be an integer between 1 and 5")
            normalized["count"] = count
        elif kind == "visual_annotate":
            normalized["region_id"] = _identifier(normalized.get("region_id"), "visual_annotate.region_id")
            normalized["label"] = _identifier(normalized.get("label"), "visual_annotate.label")
            note = normalized.get("note", "")
            if not isinstance(note, str) or len(note) > 2000:
                raise ValueError("visual_annotate.note must be at most 2000 characters")
            normalized["note"] = note
        elif kind == "action":
            params = normalized.get("params")
            if not isinstance(params, dict) or params.get("op") not in ACTION_OPS:
                raise ValueError("action step requires params.op in %s" % sorted(ACTION_OPS))
            if "stage" in params:
                raise ValueError("action step params cannot override daemon stage orchestration")
            normalized["timeout_s"] = _finite_number(
                normalized.get("timeout_s", 30.0), "action.timeout_s", 0.01, 300.0
            )
        elif kind == "sleep":
            normalized["seconds"] = _finite_number(
                normalized.get("seconds"), "sleep.seconds", 0.0, 30.0
            )
        elif kind == "emit":
            payload = normalized.get("payload", {})
            try:
                encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            except (TypeError, ValueError) as error:
                raise ValueError("emit.payload must be JSON serializable: %s" % error)
            if len(encoded.encode("utf-8")) > MAX_EMIT_BYTES:
                raise ValueError("emit.payload exceeds %d bytes" % MAX_EMIT_BYTES)
            normalized["payload"] = copy.deepcopy(payload)
        return normalized

    def _validate_definition(self, definition):
        if not isinstance(definition, dict):
            raise ValueError("visual skill definition must be an object")
        name = _identifier(definition.get("name"), "skill.name")
        description = definition.get("description", "")
        if not isinstance(description, str) or len(description) > MAX_DESCRIPTION:
            raise ValueError("skill.description must be at most %d characters" % MAX_DESCRIPTION)
        steps = definition.get("steps")
        if not isinstance(steps, list) or not steps or len(steps) > MAX_STEPS:
            raise ValueError("skill.steps must contain between 1 and %d steps" % MAX_STEPS)
        normalized_steps = [self._validate_step(step) for step in steps]
        return {
            "name": name,
            "description": description,
            "steps": normalized_steps,
            "step_count": len(normalized_steps),
        }

    def define(self, definition):
        normalized = self._validate_definition(definition)
        with self.lock:
            previous = self.skills.get(normalized["name"])
            if previous is None and len(self.skills) >= MAX_SKILLS:
                raise ValueError("visual skill limit %d reached" % MAX_SKILLS)
            normalized["revision"] = int(previous.get("revision", 0)) + 1 if previous else 1
            normalized["updated_ms"] = self.now_ms()
            self.skills[normalized["name"]] = normalized
            self._persist()
            return copy.deepcopy(normalized)

    def delete(self, name):
        name = _identifier(name, "skill.name")
        with self.lock:
            removed = self.skills.pop(name, None)
            if removed is not None:
                self._persist()
            return {"deleted": removed is not None, "name": name}

    def get(self, name):
        name = _identifier(name, "skill.name")
        with self.lock:
            definition = self.skills.get(name)
            if definition is None:
                raise ValueError("visual skill not found: %s" % name)
            return copy.deepcopy(definition)

    def list(self):
        with self.lock:
            items = [
                {
                    "name": item["name"],
                    "description": item["description"],
                    "step_count": item["step_count"],
                    "revision": item["revision"],
                    "updated_ms": item["updated_ms"],
                }
                for item in self.skills.values()
            ]
            return {"count": len(items), "skills": items, "restore_error": self.restore_error}

    def _public_run(self, run):
        return {key: copy.deepcopy(value) for key, value in run.items() if not key.startswith("_")}

    def run(self, name, bindings=None, allow_foreground_takeover=False):
        name = _identifier(name, "skill.name")
        if bindings is None:
            bindings = {}
        if not isinstance(bindings, dict):
            raise ValueError("bindings must be an object")
        if "window_hwnd" in bindings and bindings["window_hwnd"] is not None:
            bindings["window_hwnd"] = int(bindings["window_hwnd"])
        world = self.world_provider()
        if world is None or not world.status().get("running"):
            raise ValueError("visual world must be running before a visual skill can start")
        with self.lock:
            definition = self.skills.get(name)
            if definition is None:
                raise ValueError("visual skill not found: %s" % name)
            if self.active_run is not None and self.active_run.get("status") in ("running", "stopping"):
                raise ValueError("another visual skill run is already active")
            run_id = "vs-%d" % self.next_run_id
            self.next_run_id += 1
            run = {
                "run_id": run_id,
                "name": name,
                "status": "running",
                "started_ms": self.now_ms(),
                "finished_ms": None,
                "step_count": definition["step_count"],
                "step_index": None,
                "current_step": None,
                "results": [],
                "error": None,
                "stop_requested": False,
            }
            stop_event = threading.Event()
            self.active_run = run
            self.active_stop = stop_event
            thread = threading.Thread(
                target=self._run_worker,
                args=(
                    run,
                    copy.deepcopy(definition),
                    copy.deepcopy(bindings),
                    world,
                    bool(allow_foreground_takeover),
                    stop_event,
                ),
                name="visual-skill-" + run_id,
                daemon=True,
            )
            self.active_thread = thread
            thread.start()
            return copy.deepcopy(run)

    def _set_run(self, run, **updates):
        with self.lock:
            run.update(updates)

    def _run_worker(self, run, definition, bindings, world, allow_takeover, stop_event):
        entered = False
        state = "completed"
        error_payload = None
        stage_params = {"allow_foreground_takeover": bool(allow_takeover)}
        try:
            self.draft_check("before_visual_skill")
            if stop_event.is_set():
                raise _SkillStopped()
            for index, step in enumerate(definition["steps"]):
                if stop_event.is_set():
                    raise _SkillStopped()
                self.draft_check("visual_skill_step_%d" % index)
                self._set_run(run, step_index=index, current_step=step["type"])
                if not entered and step["type"] in ("action", "visual_click"):
                    entered_status = self.enter_stage(dict(stage_params))
                    if not entered_status.get("ok"):
                        raise _SkillFailure(
                            "stage_not_ready",
                            "execution stage did not become ready for visual skill",
                            details={"execution_stage": entered_status},
                        )
                    entered = True
                result = self._execute_step(
                    run, definition, step, bindings, world, stop_event
                )
                with self.lock:
                    run["results"].append({"index": index, "type": step["type"], "result": result})
        except _SkillStopped:
            state = "stopped"
        except Exception as error:
            state = "failed"
            if isinstance(error, _SkillFailure):
                error_payload = {
                    "type": "VisualSkillFailure",
                    "kind": error.kind,
                    "message": str(error),
                    "details": copy.deepcopy(error.details),
                    "hint": error.hint,
                }
            else:
                error_payload = self.serialize_error(error)
                error_payload.setdefault("kind", "skill_execution_failed")
                if error_payload["kind"] == "invalid_value":
                    error_payload["kind"] = "skill_execution_failed"
        finally:
            stage_exit = None
            if entered:
                try:
                    stage_exit = self.exit_stage(dict(stage_params))
                except Exception as error:
                    stage_exit = {"ok": False, "error": self.serialize_error(error)}
            if isinstance(stage_exit, dict) and stage_exit.get("ok") is False:
                exit_error = {
                    "type": "VisualSkillStageExitError",
                    "kind": "stage_exit_failed",
                    "message": "visual skill could not return to the thinking stage",
                    "details": {"stage_exit": copy.deepcopy(stage_exit)},
                }
                if state == "completed":
                    state = "failed"
                    error_payload = exit_error
                elif error_payload is not None:
                    error_payload.setdefault("details", {})["stage_exit"] = exit_error["details"]["stage_exit"]
            finished_ms = self.now_ms()
            with self.lock:
                run["status"] = state
                run["finished_ms"] = finished_ms
                run["finished_in_ms"] = round(finished_ms - run["started_ms"], 2)
                run["error"] = error_payload
                run["stage_exit"] = copy.deepcopy(stage_exit)
                public = self._public_run(run)
                self.active_run = None
                self.active_stop = None
                self.active_thread = None
                self.finished_runs.append(public)
            self.publish({
                "type": "visual_skill_run",
                "run_id": run["run_id"],
                "name": run["name"],
                "state": state,
                "step_index": run.get("step_index"),
                "step_count": run["step_count"],
                "finished_in_ms": run["finished_in_ms"],
                "error": copy.deepcopy(error_payload),
            })

    def _select_region(self, world, step):
        scene = world.brief(max_regions=48, include_annotations=True)
        if step.get("region_id"):
            matches = [item for item in scene.get("regions", []) if item.get("id") == step["region_id"]]
        else:
            label = step.get("annotation_label")
            matches = []
            for item in scene.get("regions", []):
                annotation = item.get("annotation") or {}
                if annotation.get("label") == label and not annotation.get("stale"):
                    matches.append(item)
        if not matches:
            raise _SkillFailure(
                "visual_region_not_found",
                "visual skill could not find the selected region",
                details={"selector": step.get("region_id") or step.get("annotation_label")},
            )
        if len(matches) > 1:
            raise _SkillFailure(
                "visual_region_ambiguous",
                "visual skill region selector matched multiple regions",
                details={"matches": [item.get("id") for item in matches]},
            )
        return matches[0]

    def _execute_visual_wait(self, step, world, stop_event):
        scene = world.brief(max_regions=1, include_annotations=False)
        condition = _replace_current_revision(step["condition"], scene.get("rev", scene.get("scene_rev", 0)))
        validate_condition(condition)
        deadline = self.monotonic() + float(step["timeout_s"])
        while True:
            if stop_event.is_set():
                raise _SkillStopped()
            self.draft_check("visual_skill_visual_wait")
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise _SkillFailure(
                    "visual_condition_timeout",
                    "visual skill condition timed out",
                    details={"condition": condition, "timeout_s": step["timeout_s"]},
                )
            result = world.wait_condition(condition, timeout_s=min(0.25, remaining))
            if stop_event.is_set():
                raise _SkillStopped()
            if result.get("satisfied"):
                return {
                    "scene_rev": result.get("scene_rev"),
                    "evidence": copy.deepcopy(result.get("evidence")),
                }
            if result.get("timed_out") and remaining <= 0.01:
                continue

    def _run_action(self, params, timeout_s):
        params = copy.deepcopy(params)
        params.pop("wait_ms", None)
        params["wait"] = False
        response = self.action_call(params, auto_stage=False)
        if not response.get("ok"):
            raise _SkillFailure(
                "skill_action_failed",
                "visual skill action was rejected",
                details={"response": copy.deepcopy(response)},
            )
        job_id = response.get("job_id")
        if not job_id:
            return response
        job = self.wait_job(str(job_id), float(timeout_s))
        if not job.get("finished"):
            raise _SkillFailure(
                "skill_action_timeout",
                "visual skill action did not finish before timeout",
                details={"job_id": job_id, "timeout_s": timeout_s},
            )
        nested_result = job.get("result") if isinstance(job.get("result"), dict) else {}
        result_ok = nested_result.get("ok", True) if nested_result else True
        if not job.get("ok") or job.get("status") != "done" or result_ok is not True:
            raise _SkillFailure(
                "skill_action_failed",
                "visual skill action failed",
                details={"job": copy.deepcopy(job)},
            )
        return {
            "job_id": job_id,
            "status": job.get("status"),
            "result": copy.deepcopy(nested_result or job.get("result")),
        }

    def _execute_step(self, run, definition, step, bindings, world, stop_event):
        kind = step["type"]
        if kind == "visual_wait":
            return self._execute_visual_wait(step, world, stop_event)
        if kind == "visual_click":
            region = self._select_region(world, step)
            if float(region.get("stable_for_ms", 0.0)) < float(step["require_stable_ms"]):
                raise _SkillFailure(
                    "visual_region_not_stable",
                    "visual skill region has not been stable for the required duration",
                    details={
                        "region_id": region.get("id"),
                        "stable_for_ms": region.get("stable_for_ms", 0.0),
                        "required_ms": step["require_stable_ms"],
                    },
                )
            x, y, width, height = [int(value) for value in region["bbox"]]
            params = {
                "op": "click",
                "center_of": [x, y, x + width, y + height],
                "center_of_relative": False,
                "duration": float(step["duration"]),
                "button": step["button"],
                "count": int(step["count"]),
            }
            window_hwnd = bindings.get("window_hwnd")
            if window_hwnd is not None:
                params["window_hwnd"] = int(window_hwnd)
            result = self._run_action(params, step.get("timeout_s", 30.0))
            result["region_id"] = region.get("id")
            result["center"] = [round((x + x + width) / 2.0, 2), round((y + y + height) / 2.0, 2)]
            return result
        if kind == "visual_annotate":
            return world.annotate(
                label=step["label"],
                region_id=step["region_id"],
                note=step.get("note", ""),
            )
        if kind == "action":
            params = copy.deepcopy(step["params"])
            if "window_hwnd" not in params and bindings.get("window_hwnd") is not None:
                params["window_hwnd"] = int(bindings["window_hwnd"])
            return self._run_action(params, step["timeout_s"])
        if kind == "sleep":
            deadline = self.monotonic() + float(step["seconds"])
            while True:
                if stop_event.is_set():
                    raise _SkillStopped()
                self.draft_check("visual_skill_sleep")
                remaining = deadline - self.monotonic()
                if remaining <= 0:
                    return {"slept_s": step["seconds"]}
                stop_event.wait(min(0.05, remaining))
        if kind == "emit":
            payload = {
                "type": "visual_skill_note",
                "run_id": run["run_id"],
                "name": definition["name"],
                "payload": copy.deepcopy(step["payload"]),
            }
            self.publish(payload)
            return {"emitted": True}
        raise _SkillFailure("unsupported_step", "unsupported visual skill step: %s" % kind)

    def status(self, run_id=None):
        with self.lock:
            if run_id is not None:
                if self.active_run is not None and self.active_run["run_id"] == run_id:
                    return self._public_run(self.active_run)
                found = next((item for item in self.finished_runs if item["run_id"] == run_id), None)
                if found is None:
                    raise ValueError("visual skill run not found: %s" % run_id)
                return copy.deepcopy(found)
            return {
                "active": self._public_run(self.active_run) if self.active_run is not None else None,
                "recent": [copy.deepcopy(item) for item in list(self.finished_runs)[-10:]],
                "defined": len(self.skills),
                "max_steps": MAX_STEPS,
                "max_skills": MAX_SKILLS,
                "restore_error": self.restore_error,
            }

    def stop(self, run_id=None, timeout=3.0):
        with self.lock:
            run = self.active_run
            stop_event = self.active_stop
            thread = self.active_thread
            if run is None or (run_id is not None and run["run_id"] != run_id):
                if run_id is not None:
                    found = next((item for item in self.finished_runs if item["run_id"] == run_id), None)
                    if found is not None:
                        return copy.deepcopy(found)
                    raise ValueError("visual skill run not found: %s" % run_id)
                return {"stopped": False, "active": None}
            run["stop_requested"] = True
            run["status"] = "stopping"
            stop_event.set()
            requested_run_id = run["run_id"]
        if thread is not None and thread is not threading.current_thread():
            thread.join(max(0.0, float(timeout)))
        with self.lock:
            if self.active_run is not None and self.active_run["run_id"] == requested_run_id:
                return self._public_run(self.active_run)
            finished = next(
                (item for item in self.finished_runs if item["run_id"] == requested_run_id),
                None,
            )
            if finished is not None:
                return copy.deepcopy(finished)
            return {"run_id": requested_run_id, "status": "stopped", "stop_requested": True}

    def shutdown(self, timeout=3.0):
        self.stop(timeout=timeout)
        return self.status()


__all__ = ["VisualSkillManager"]
