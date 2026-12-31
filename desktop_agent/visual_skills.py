"""AI-authored deterministic visual skills executed inside the local daemon.

A skill contains only bounded, neutral steps. It cannot call a model, infer
business meaning, or create nested skills. All real input still goes through
the daemon's existing action, stage, draft-intervention and interference path.
"""

import collections
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import secrets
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
    "visual_wait", "visual_assert", "visual_click", "visual_annotate",
    "action", "sleep", "emit",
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


def _materialize_revision_refs(value, current_revision, last_input_revision=None):
    if value == "$current_rev":
        return int(current_revision)
    if value == "$last_input_rev":
        if last_input_revision is None:
            raise _SkillFailure(
                "missing_last_input_revision",
                "$last_input_rev is only available after an input step",
            )
        return int(last_input_revision)
    if isinstance(value, list):
        return [
            _materialize_revision_refs(item, current_revision, last_input_revision)
            for item in value
        ]
    if isinstance(value, dict):
        return {
            key: _materialize_revision_refs(item, current_revision, last_input_revision)
            for key, item in value.items()
        }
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
        self.receipt_path = self.runtime_path.with_name("visual_skill_receipts.json")
        self.lock = threading.RLock()
        self.skills = collections.OrderedDict()
        self.next_run_id = 1
        self.run_namespace = secrets.token_hex(4)
        self.active_run = None
        self.active_stop = None
        self.active_thread = None
        self.finished_runs = collections.deque(maxlen=MAX_FINISHED_RUNS)
        self.receipts_store = collections.deque(maxlen=MAX_FINISHED_RUNS)
        self.restore_error = None
        self.receipt_restore_error = None
        self._restore()
        self._restore_receipts()

    def _restore(self):
        if not self.runtime_path.exists():
            return
        try:
            payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
            records = payload.get("skills") if isinstance(payload, dict) else None
            if not isinstance(records, list):
                raise ValueError("visual skills file has no skills list")
            for record in records[:MAX_SKILLS]:
                legacy_record = copy.deepcopy(record)
                if "require_confirmation" not in legacy_record:
                    # Legacy definitions remain loadable, but any input skill
                    # without the evidence field is treated as best-effort.
                    legacy_record["require_confirmation"] = False
                normalized = self._validate_definition(legacy_record)
                normalized["revision"] = int(record.get("revision", 1))
                normalized["updated_ms"] = float(record.get("updated_ms", self.now_ms()))
                self.skills[normalized["name"]] = normalized
        except Exception as error:
            self.restore_error = "%s: %s" % (type(error).__name__, error)
            self.skills.clear()

    def _restore_receipts(self):
        if not self.receipt_path.exists():
            return
        try:
            payload = json.loads(self.receipt_path.read_text(encoding="utf-8"))
            items = payload.get("receipts") if isinstance(payload, dict) else None
            if not isinstance(items, list):
                self.receipt_restore_error = "receipts file has no receipts list"
                return
            invalid = 0
            for item in items[-MAX_FINISHED_RUNS:]:
                if not isinstance(item, dict):
                    invalid += 1
                    continue
                stored = str(item.get("sha256") or "")
                if item.get("algorithm") != "sha256" or len(stored) != 64:
                    invalid += 1
                    continue
                body = {
                    key: value for key, value in item.items()
                    if key not in ("algorithm", "sha256")
                }
                canonical = json.dumps(
                    body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
                computed = hashlib.sha256(canonical).hexdigest()
                if not secrets.compare_digest(stored, computed):
                    invalid += 1
                    continue
                self.receipts_store.append(copy.deepcopy(item))
            if invalid:
                self.receipt_restore_error = (
                    "rejected %d receipt(s) with invalid SHA-256 integrity" % invalid
                )
        except Exception as error:
            self.receipt_restore_error = "%s: %s" % (type(error).__name__, error)

    def _persist(self):
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.runtime_path.with_suffix(".tmp")
        payload = {
            "schemaVersion": 1,
            "skills": copy.deepcopy([
                item for item in self.skills.values()
                if not item.get("ephemeral", False)
            ]),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.runtime_path))

    def _persist_receipts(self):
        self.receipt_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.receipt_path.with_suffix(".tmp")
        payload = {
            "schemaVersion": 1,
            "receipts": copy.deepcopy(list(self.receipts_store)),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.receipt_path))

    def _validate_step(self, step):
        if not isinstance(step, dict):
            raise ValueError("visual skill step must be an object")
        kind = step.get("type")
        if kind not in STEP_TYPES:
            raise ValueError("unsupported visual skill step type: %s" % kind)
        normalized = copy.deepcopy(step)
        normalized["type"] = kind
        if kind in ("visual_wait", "visual_assert"):
            condition = normalized.get("condition")
            validate_condition(_materialize_revision_refs(condition, 0, 0))
            normalized.setdefault("timeout_s", 10.0)
            normalized["timeout_s"] = _finite_number(
                normalized["timeout_s"], "%s.timeout_s" % kind, 0.01, 86400.0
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
        require_confirmation = definition.get("require_confirmation", True)
        if not isinstance(require_confirmation, bool):
            raise ValueError("require_confirmation must be boolean")
        origin = definition.get("origin", "ai")
        if origin not in ("ai", "auto"):
            raise ValueError("skill.origin must be ai or auto")
        ephemeral = definition.get("ephemeral", False)
        if not isinstance(ephemeral, bool):
            raise ValueError("skill.ephemeral must be boolean")
        normalized_steps = [self._validate_step(step) for step in steps]
        input_indexes = [
            index for index, step in enumerate(normalized_steps)
            if step["type"] in ("action", "visual_click")
        ]
        if require_confirmation and input_indexes:
            last_input = max(input_indexes)
            if not any(
                index > last_input and step["type"] == "visual_assert"
                for index, step in enumerate(normalized_steps)
            ):
                raise ValueError(
                    "state-changing visual skill requires visual_assert after its last input"
                )
        normalized = {
            "name": name,
            "description": description,
            "steps": normalized_steps,
            "step_count": len(normalized_steps),
            "require_confirmation": require_confirmation,
        }
        if origin != "ai" or ephemeral:
            normalized["origin"] = origin
            normalized["ephemeral"] = ephemeral
        return normalized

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
                    "origin": item.get("origin", "ai"),
                    "ephemeral": bool(item.get("ephemeral", False)),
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
            run_id = "vs-%s-%d" % (self.run_namespace, self.next_run_id)
            self.next_run_id += 1
            run = {
                "run_id": run_id,
                "name": name,
                "definition_revision": definition["revision"],
                "status": "running",
                "started_ms": self.now_ms(),
                "finished_ms": None,
                "step_count": definition["step_count"],
                "step_index": None,
                "current_step": None,
                "results": [],
                "verification": None,
                "receipt": None,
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

    @staticmethod
    def _definition_digest(definition):
        canonical = {
            "name": definition["name"],
            "description": definition["description"],
            "steps": definition["steps"],
            "require_confirmation": definition["require_confirmation"],
            "revision": definition["revision"],
        }
        encoded = json.dumps(
            canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _input_result_clean(result):
        outer = result if isinstance(result, dict) else {}
        nested = outer.get("result") if isinstance(outer.get("result"), dict) else outer
        motion = nested.get("motion_telemetry") or {}
        if motion:
            if motion.get("external_pointer_interference"):
                return False
            if motion.get("pointer_on_target") is False:
                return False
        start = nested.get("start_telemetry") or {}
        if start and (
            start.get("external_pointer_interference") or start.get("pointer_on_target") is False
        ):
            return False
        return nested.get("ok", True) is not False

    @staticmethod
    def _verification_summary(state, evidence, require_confirmation=True):
        inputs = evidence["inputs"]
        clean_inputs = sum(1 for item in inputs if item["clean"])
        postcondition = evidence.get("confirming_postcondition")
        if state == "failed":
            return {
                "status": "failed",
                "level": 0,
                "domain": "desktop_visual" if inputs else "local",
                "inputs_executed": len(inputs),
                "clean_inputs": clean_inputs,
                "last_input_step": evidence.get("last_input_step"),
                "postcondition": copy.deepcopy(postcondition),
                "basis": ["execution_failed"],
            }
        if state == "stopped":
            return {
                "status": "unverified",
                "level": 1 if inputs else 0,
                "domain": "desktop_visual" if inputs else "local",
                "inputs_executed": len(inputs),
                "clean_inputs": clean_inputs,
                "last_input_step": evidence.get("last_input_step"),
                "postcondition": None,
                "basis": ["stopped_before_completion"],
            }
        if not inputs:
            return {
                "status": "confirmed",
                "level": 3,
                "domain": "local",
                "inputs_executed": 0,
                "clean_inputs": 0,
                "last_input_step": None,
                "postcondition": None,
                "basis": ["local_daemon_steps_completed"],
            }
        basis = ["clean_inputs_%d_of_%d" % (clean_inputs, len(inputs))]
        if clean_inputs != len(inputs):
            basis.append("input_telemetry_dirty")
            if postcondition is not None:
                basis.append("postcondition_observed_without_clean_inputs")
            return {
                "status": "unverified",
                "level": 1,
                "domain": "desktop_visual",
                "inputs_executed": len(inputs),
                "clean_inputs": clean_inputs,
                "last_input_step": evidence.get("last_input_step"),
                "postcondition": copy.deepcopy(postcondition),
                "basis": basis,
            }
        if not require_confirmation:
            basis.append("require_confirmation_false")
            if postcondition is not None:
                basis.append("visual_assert_recorded_but_not_confirming")
            else:
                basis.append("postcondition_missing_after_last_input")
            return {
                "status": "unverified",
                "level": 2,
                "domain": "desktop_visual",
                "inputs_executed": len(inputs),
                "clean_inputs": clean_inputs,
                "last_input_step": evidence.get("last_input_step"),
                "postcondition": copy.deepcopy(postcondition),
                "basis": basis,
            }
        if postcondition is not None:
            basis.append("visual_assert_after_last_input_%d" % postcondition["step_index"])
            return {
                "status": "confirmed",
                "level": 3,
                "domain": "desktop_visual",
                "inputs_executed": len(inputs),
                "clean_inputs": clean_inputs,
                "last_input_step": evidence.get("last_input_step"),
                "postcondition": copy.deepcopy(postcondition),
                "basis": basis,
            }
        basis.append("postcondition_missing_after_last_input")
        return {
            "status": "unverified",
            "level": 2 if clean_inputs == len(inputs) else 1,
            "domain": "desktop_visual",
            "inputs_executed": len(inputs),
            "clean_inputs": clean_inputs,
            "last_input_step": evidence.get("last_input_step"),
            "postcondition": None,
            "basis": basis,
        }

    def _build_receipt(self, run, definition, verification, evidence, state, stage_exit):
        body = {
            "receipt_id": "vr-" + run["run_id"],
            "run_id": run["run_id"],
            "skill": definition["name"],
            "skill_revision": definition["revision"],
            "definition_sha256": self._definition_digest(definition),
            "started_ms": run["started_ms"],
            "finished_ms": run["finished_ms"],
            "state": state,
            "verification": copy.deepcopy(verification),
            "step_count": run["step_count"],
            "step_types": [step["type"] for step in definition["steps"]],
            "inputs": copy.deepcopy(evidence["inputs"]),
            "postconditions": copy.deepcopy(evidence["postconditions"]),
            "stage_exit_ok": bool(stage_exit.get("ok")) if isinstance(stage_exit, dict) else None,
        }
        canonical = json.dumps(
            body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
        body["algorithm"] = "sha256"
        body["sha256"] = hashlib.sha256(canonical).hexdigest()
        return body

    def _run_worker(self, run, definition, bindings, world, allow_takeover, stop_event):
        entered = False
        state = "completed"
        error_payload = None
        evidence = {
            "inputs": [],
            "postconditions": [],
            "confirming_postcondition": None,
            "last_input_step": None,
            "last_input_rev": None,
        }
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
                pending_input_rev = None
                if step["type"] in ("action", "visual_click"):
                    scene = world.brief(max_regions=1, include_annotations=False)
                    pending_input_rev = int(scene.get("rev", scene.get("scene_rev", 0)) or 0)
                result = self._execute_step(
                    run, definition, step, bindings, world, stop_event,
                    evidence.get("last_input_rev"),
                )
                if step["type"] in ("action", "visual_click"):
                    evidence["last_input_rev"] = pending_input_rev
                    evidence["last_input_step"] = index
                    evidence["confirming_postcondition"] = None
                    evidence["inputs"].append({
                        "step_index": index,
                        "type": step["type"],
                        "job_id": result.get("job_id"),
                        "start_rev": pending_input_rev,
                        "clean": self._input_result_clean(result),
                    })
                elif step["type"] == "visual_assert":
                    assertion = {
                        "step_index": index,
                        "condition": copy.deepcopy(result.get("materialized_condition") or step["condition"]),
                        "scene_rev": result.get("scene_rev"),
                        "evidence": copy.deepcopy(result.get("evidence")),
                        "after_last_input": (
                            evidence["last_input_step"] is not None
                            and index > evidence["last_input_step"]
                        ),
                    }
                    evidence["postconditions"].append(assertion)
                    if assertion["after_last_input"]:
                        evidence["confirming_postcondition"] = assertion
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
            require_confirmation = bool(definition["require_confirmation"])
            verification = self._verification_summary(
                state, evidence, require_confirmation=require_confirmation
            )
            verification["require_confirmation"] = require_confirmation
            receipt = None
            with self.lock:
                run["status"] = state
                run["finished_ms"] = finished_ms
                run["finished_in_ms"] = round(finished_ms - run["started_ms"], 2)
                run["error"] = error_payload
                run["stage_exit"] = copy.deepcopy(stage_exit)
                run["verification"] = verification
                receipt = self._build_receipt(
                    run, definition, verification, evidence, state, stage_exit
                )
                run["receipt"] = receipt
                public = self._public_run(run)
                self.active_run = None
                self.active_stop = None
                self.active_thread = None
                self.finished_runs.append(public)
                self.receipts_store.append(copy.deepcopy(receipt))
                self._persist_receipts()
            self.publish({
                "type": "visual_skill_run",
                "run_id": run["run_id"],
                "name": run["name"],
                "state": state,
                "step_index": run.get("step_index"),
                "step_count": run["step_count"],
                "finished_in_ms": run["finished_in_ms"],
                "error": copy.deepcopy(error_payload),
                "verification": copy.deepcopy(verification),
                "receipt_id": receipt["receipt_id"],
                "receipt_sha256": receipt["sha256"],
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

    def _execute_visual_wait(self, step, world, stop_event, last_input_rev=None):
        scene = world.brief(max_regions=1, include_annotations=False)
        condition = _materialize_revision_refs(
            step["condition"],
            scene.get("rev", scene.get("scene_rev", 0)),
            last_input_rev,
        )
        validate_condition(condition)
        deadline = self.monotonic() + float(step["timeout_s"])
        while True:
            if stop_event.is_set():
                raise _SkillStopped()
            self.draft_check("visual_skill_visual_wait")
            remaining = deadline - self.monotonic()
            if remaining <= 0:
                raise _SkillFailure(
                    "visual_assertion_timeout" if step["type"] == "visual_assert" else "visual_condition_timeout",
                    "visual skill postcondition timed out" if step["type"] == "visual_assert" else "visual skill condition timed out",
                    details={"condition": condition, "timeout_s": step["timeout_s"]},
                )
            result = world.wait_condition(condition, timeout_s=min(0.25, remaining))
            if stop_event.is_set():
                raise _SkillStopped()
            if result.get("satisfied"):
                result = {
                    "scene_rev": result.get("scene_rev"),
                    "evidence": copy.deepcopy(result.get("evidence")),
                    "materialized_condition": copy.deepcopy(condition),
                }
                if step["type"] == "visual_assert":
                    result["assertion_satisfied"] = True
                return result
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

    def _execute_step(
        self, run, definition, step, bindings, world, stop_event, last_input_rev=None
    ):
        kind = step["type"]
        if kind in ("visual_wait", "visual_assert"):
            return self._execute_visual_wait(
                step, world, stop_event, last_input_rev=last_input_rev
            )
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

    def receipts(self, run_id=None):
        with self.lock:
            if run_id is not None:
                item = next(
                    (receipt for receipt in self.receipts_store if receipt["run_id"] == run_id),
                    None,
                )
                if item is None:
                    raise ValueError("visual skill receipt not found: %s" % run_id)
                return copy.deepcopy(item)
            return {
                "count": len(self.receipts_store),
                "receipts": [copy.deepcopy(item) for item in self.receipts_store],
                "restore_error": self.receipt_restore_error,
            }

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
                "receipt_restore_error": self.receipt_restore_error,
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
