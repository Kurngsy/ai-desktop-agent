"""AI-authored local visual reflexes.

A reflex binds a neutral Visual Memory condition to an already-defined local
visual skill. The daemon reacts to condition transitions without invoking a
model. Reflexes cannot define inline actions or arbitrary code.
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


MAX_REFLEXES = 32
MAX_DESCRIPTION = 512
MAX_BINDINGS_BYTES = 2048


def _replace_current_revision(value, revision):
    if value == "$current_rev":
        return int(revision)
    if isinstance(value, list):
        return [_replace_current_revision(item, revision) for item in value]
    if isinstance(value, dict):
        return {key: _replace_current_revision(item, revision) for key, item in value.items()}
    return value


def _uses_current_revision(value):
    if isinstance(value, str):
        return value == "$current_rev"
    if isinstance(value, list):
        return any(_uses_current_revision(item) for item in value)
    if isinstance(value, dict):
        return any(_uses_current_revision(item) for item in value.values())
    return False


def _name(value, field="name"):
    if not isinstance(value, str) or not value.strip() or len(value) > 128:
        raise ValueError("%s must be a non-empty string of at most 128 characters" % field)
    return value.strip()


class VisualReflexManager:
    def __init__(
        self,
        world_provider,
        skill_manager_provider,
        publish,
        runtime_path,
        now_ms=None,
        monotonic=None,
    ):
        self.world_provider = world_provider
        self.skill_manager_provider = skill_manager_provider
        self.publish = publish or (lambda event: None)
        self.runtime_path = Path(runtime_path)
        self.now_ms = now_ms or (lambda: time.time() * 1000.0)
        self.monotonic = monotonic or time.monotonic
        self.lock = threading.RLock()
        self.reflexes = collections.OrderedDict()
        self.world = None
        self.name_to_watch = {}
        self.watch_to_name = {}
        self.pending_name_to_watch = {}
        self.pending_watch_to_name = {}
        self.runtime_errors = {}
        self.last_fired = {}
        self.recent = collections.deque(maxlen=64)
        self.restore_error = None
        self._restore()

    def _restore(self):
        if not self.runtime_path.exists():
            return
        try:
            payload = json.loads(self.runtime_path.read_text(encoding="utf-8"))
            records = payload.get("reflexes") if isinstance(payload, dict) else None
            if not isinstance(records, list):
                raise ValueError("visual reflexes file has no reflexes list")
            skill_manager = self.skill_manager_provider()
            defined = getattr(skill_manager, "defined", None)
            if defined is None:
                # VisualSkillManager keeps definitions in its ordered mapping;
                # older test doubles expose the same names through `.defined`.
                defined = getattr(skill_manager, "skills", {})
            skills = set(defined)
            for record in records[:MAX_REFLEXES]:
                normalized = self._validate(record, require_skill=False)
                if normalized["skill"] not in skills:
                    normalized["enabled"] = False
                    self.runtime_errors[normalized["name"]] = "referenced_skill_missing"
                normalized["revision"] = int(record.get("revision", 1))
                normalized["updated_ms"] = float(record.get("updated_ms", self.now_ms()))
                self.reflexes[normalized["name"]] = normalized
        except Exception as error:
            self.restore_error = "%s: %s" % (type(error).__name__, error)
            self.reflexes.clear()

    def _persist(self):
        self.runtime_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.runtime_path.with_suffix(".tmp")
        payload = {
            "schemaVersion": 1,
            "reflexes": copy.deepcopy(list(self.reflexes.values())),
        }
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(str(temporary), str(self.runtime_path))

    def _validate(self, definition, require_skill=True):
        if not isinstance(definition, dict):
            raise ValueError("visual reflex definition must be an object")
        name = _name(definition.get("name"))
        description = definition.get("description", "")
        if not isinstance(description, str) or len(description) > MAX_DESCRIPTION:
            raise ValueError("description must be at most %d characters" % MAX_DESCRIPTION)
        condition = definition.get("condition")
        validate_condition(_replace_current_revision(condition, 0))
        skill = _name(definition.get("skill"), "skill")
        if require_skill:
            self.skill_manager_provider().get(skill)
        bindings = definition.get("bindings", {})
        if not isinstance(bindings, dict):
            raise ValueError("bindings must be an object")
        bindings = copy.deepcopy(bindings)
        if bindings.get("window_hwnd") is not None:
            bindings["window_hwnd"] = int(bindings["window_hwnd"])
        try:
            encoded_bindings = json.dumps(bindings, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError) as error:
            raise ValueError("bindings must be JSON serializable: %s" % error)
        if len(encoded_bindings.encode("utf-8")) > MAX_BINDINGS_BYTES:
            raise ValueError("bindings exceed %d bytes" % MAX_BINDINGS_BYTES)
        cooldown = definition.get("cooldown_s", 0.0)
        if isinstance(cooldown, bool) or not isinstance(cooldown, (int, float)) or not math.isfinite(float(cooldown)):
            raise ValueError("cooldown_s must be a finite number")
        cooldown = float(cooldown)
        if cooldown < 0 or cooldown > 3600:
            raise ValueError("cooldown_s must be between 0 and 3600")
        boolean_fields = {}
        for key, default in (
            ("once", False),
            ("fire_if_satisfied", False),
            ("enabled", True),
            ("allow_foreground_takeover", False),
        ):
            value = definition.get(key, default)
            if not isinstance(value, bool):
                raise ValueError("%s must be boolean" % key)
            boolean_fields[key] = value
        return {
            "name": name,
            "description": description,
            "condition": copy.deepcopy(condition),
            "skill": skill,
            "bindings": bindings,
            "cooldown_s": cooldown,
            **boolean_fields,
        }

    def _disarm_name_locked(self, name):
        watch_ids = []
        watch_id = self.name_to_watch.pop(name, None)
        if watch_id is not None:
            self.watch_to_name.pop(watch_id, None)
            watch_ids.append(watch_id)
        pending_id = self.pending_name_to_watch.pop(name, None)
        if pending_id is not None:
            self.pending_watch_to_name.pop(pending_id, None)
            watch_ids.append(pending_id)
        if not watch_ids:
            return
        world = self.world
        if world is not None:
            for item in watch_ids:
                try:
                    world.watch_stop(item)
                except Exception:
                    pass

    def _arm_locked(self, definition):
        name = definition["name"]
        self._disarm_name_locked(name)
        self.runtime_errors.pop(name, None)
        if not definition["enabled"]:
            return None
        world = self.world
        if world is None or not world.status().get("running"):
            return None
        try:
            try:
                scene = world.brief(max_regions=1, include_annotations=False)
            except ValueError:
                if not _uses_current_revision(definition["condition"]):
                    scene = {"rev": 0, "scene_rev": 0}
                else:
                    bootstrap = world.watch_when(
                        {"scene_rev": {"gte": 1}},
                        name="reflex-bootstrap:" + name,
                        once=True,
                        timeout_s=None,
                        fire_if_satisfied=True,
                    )
                    bootstrap_id = str(bootstrap["watch_id"])
                    self.pending_name_to_watch[name] = bootstrap_id
                    self.pending_watch_to_name[bootstrap_id] = name
                    try:
                        scene = world.brief(max_regions=1, include_annotations=False)
                    except ValueError:
                        return None
                    self._disarm_name_locked(name)
            revision = int(scene.get("rev", scene.get("scene_rev", 0)) or 0)
            condition = _replace_current_revision(definition["condition"], revision)
            watch = world.watch_when(
                condition,
                name="reflex:" + name,
                once=False,
                timeout_s=None,
                fire_if_satisfied=bool(definition["fire_if_satisfied"]),
            )
            watch_id = str(watch["watch_id"])
            self.name_to_watch[name] = watch_id
            self.watch_to_name[watch_id] = name
            return watch_id
        except Exception as error:
            self.runtime_errors[name] = "%s: %s" % (type(error).__name__, error)
            return None

    def define(self, definition):
        normalized = self._validate(definition, require_skill=True)
        with self.lock:
            previous = self.reflexes.get(normalized["name"])
            if previous is None and len(self.reflexes) >= MAX_REFLEXES:
                raise ValueError("visual reflex limit %d reached" % MAX_REFLEXES)
            self._disarm_name_locked(normalized["name"])
            normalized["revision"] = int(previous.get("revision", 0)) + 1 if previous else 1
            normalized["updated_ms"] = self.now_ms()
            self.reflexes[normalized["name"]] = normalized
            watch_id = self._arm_locked(normalized)
            self._persist()
            result = copy.deepcopy(normalized)
            result["runtime"] = {
                "watch_id": watch_id,
                "armed": watch_id is not None,
                "pending_first_scene": normalized["name"] in self.pending_name_to_watch,
                "error": self.runtime_errors.get(normalized["name"]),
            }
            return result

    def delete(self, name):
        name = _name(name)
        with self.lock:
            removed = self.reflexes.pop(name, None)
            self._disarm_name_locked(name)
            self.last_fired.pop(name, None)
            self.runtime_errors.pop(name, None)
            if removed is not None:
                self._persist()
            return {"deleted": removed is not None, "name": name}

    def get(self, name):
        name = _name(name)
        with self.lock:
            definition = self.reflexes.get(name)
            if definition is None:
                raise ValueError("visual reflex not found: %s" % name)
            result = copy.deepcopy(definition)
            watch_id = self.name_to_watch.get(name)
            result["runtime"] = {
                "watch_id": watch_id,
                "armed": watch_id is not None,
                "pending_first_scene": name in self.pending_name_to_watch,
                "error": self.runtime_errors.get(name),
                "cooldown_remaining_s": self._cooldown_remaining(name),
                "last_fired_monotonic": self.last_fired.get(name),
            }
            return result

    def _cooldown_remaining(self, name):
        definition = self.reflexes.get(name)
        last = self.last_fired.get(name)
        if definition is None or last is None or definition["cooldown_s"] <= 0:
            return 0.0
        return max(0.0, float(definition["cooldown_s"]) - (self.monotonic() - last))

    def list(self):
        with self.lock:
            items = []
            armed = 0
            for name, definition in self.reflexes.items():
                watch_id = self.name_to_watch.get(name)
                if watch_id is not None:
                    armed += 1
                items.append({
                    "name": name,
                    "description": definition["description"],
                    "skill": definition["skill"],
                    "enabled": definition["enabled"],
                    "once": definition["once"],
                    "cooldown_s": definition["cooldown_s"],
                    "revision": definition["revision"],
                    "watch_id": watch_id,
                    "armed": watch_id is not None,
                    "pending_first_scene": name in self.pending_name_to_watch,
                    "error": self.runtime_errors.get(name),
                    "cooldown_remaining_s": round(self._cooldown_remaining(name), 3),
                })
            return {
                "count": len(items),
                "defined": len(items),
                "armed": armed,
                "bound_world": self.world is not None,
                "reflexes": items,
                "restore_error": self.restore_error,
            }

    def set_enabled(self, name, enabled):
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be boolean")
        name = _name(name)
        with self.lock:
            definition = self.reflexes.get(name)
            if definition is None:
                raise ValueError("visual reflex not found: %s" % name)
            definition["enabled"] = enabled
            definition["updated_ms"] = self.now_ms()
            self._disarm_name_locked(name)
            if enabled:
                self._arm_locked(definition)
            self._persist()
            return self.get(name)

    def bind_world(self, world):
        with self.lock:
            old = self.world
            if old is not None and old is not world:
                for watch_id in list(self.name_to_watch.values()) + list(self.pending_name_to_watch.values()):
                    try:
                        old.watch_stop(watch_id)
                    except Exception:
                        pass
            self.name_to_watch.clear()
            self.watch_to_name.clear()
            self.pending_name_to_watch.clear()
            self.pending_watch_to_name.clear()
            self.world = world
            if world is not None:
                for name in list(self.reflexes):
                    self._arm_locked(self.reflexes[name])
            return self.list()

    def unbind_world(self, world=None):
        with self.lock:
            if world is not None and self.world is not world:
                return self.list()
            old = self.world
            if old is not None:
                for watch_id in list(self.name_to_watch.values()) + list(self.pending_name_to_watch.values()):
                    try:
                        old.watch_stop(watch_id)
                    except Exception:
                        pass
            self.name_to_watch.clear()
            self.watch_to_name.clear()
            self.pending_name_to_watch.clear()
            self.pending_watch_to_name.clear()
            self.world = None
            return self.list()

    def _record_event(self, event):
        self.recent.append(copy.deepcopy(event))
        self.publish(event)

    def handle_event(self, event):
        if not isinstance(event, dict) or event.get("type") != "visual_condition":
            return None
        if event.get("state") != "satisfied":
            return None
        watch_id = str(event.get("watch_id") or "")
        with self.lock:
            pending_name = self.pending_watch_to_name.pop(watch_id, None)
            if pending_name is not None:
                self.pending_name_to_watch.pop(pending_name, None)
                definition = self.reflexes.get(pending_name)
                if definition is not None and definition["enabled"]:
                    self._arm_locked(definition)
                return None
            name = self.watch_to_name.get(watch_id)
            if name is None:
                return None
            definition = self.reflexes.get(name)
            if definition is None or not definition["enabled"]:
                return None
            remaining = self._cooldown_remaining(name)
            if remaining > 0:
                payload = {
                    "type": "visual_reflex",
                    "name": name,
                    "skill": definition["skill"],
                    "state": "suppressed",
                    "reason": "cooldown",
                    "remaining_s": round(remaining, 3),
                    "scene_rev": event.get("scene_rev"),
                    "verification": {
                        "status": "unverified",
                        "level": 0,
                        "basis": ["suppressed_before_launch"],
                    },
                }
                self._record_event(payload)
                return payload
            self._record_event({
                "type": "visual_reflex",
                "name": name,
                "skill": definition["skill"],
                "state": "launching",
                "scene_rev": event.get("scene_rev"),
                "verification": {
                    "status": "unverified",
                    "level": 1,
                    "basis": ["launch_attempted"],
                },
            })
            try:
                run = self.skill_manager_provider().run(
                    definition["skill"],
                    bindings=copy.deepcopy(definition["bindings"]),
                    allow_foreground_takeover=bool(definition["allow_foreground_takeover"]),
                )
            except ValueError as error:
                payload = {
                    "type": "visual_reflex",
                    "name": name,
                    "skill": definition["skill"],
                    "state": "skipped",
                    "reason": "skill_busy_or_unavailable",
                    "message": str(error),
                    "scene_rev": event.get("scene_rev"),
                    "verification": {
                        "status": "unverified",
                        "level": 0,
                        "basis": ["skill_not_launched"],
                    },
                }
                self._record_event(payload)
                return payload
            except Exception as error:
                payload = {
                    "type": "visual_reflex",
                    "name": name,
                    "skill": definition["skill"],
                    "state": "error",
                    "message": "%s: %s" % (type(error).__name__, error),
                    "scene_rev": event.get("scene_rev"),
                    "verification": {
                        "status": "unverified",
                        "level": 0,
                        "basis": ["reflex_launch_error"],
                    },
                }
                self._record_event(payload)
                return payload
            now = self.monotonic()
            self.last_fired[name] = now
            payload = {
                "type": "visual_reflex",
                "name": name,
                "skill": definition["skill"],
                "state": "fired",
                "run_id": run.get("run_id"),
                "scene_rev": event.get("scene_rev"),
                "verification": {
                    "status": "unverified",
                    "level": 1,
                    "basis": ["skill_run_launched"],
                },
            }
            if definition["once"]:
                definition["enabled"] = False
                definition["updated_ms"] = self.now_ms()
                self._disarm_name_locked(name)
                self._persist()
            self._record_event(payload)
            return payload

    def status(self):
        result = self.list()
        with self.lock:
            result["recent"] = [copy.deepcopy(item) for item in list(self.recent)[-20:]]
        return result

    def shutdown(self):
        return self.unbind_world()


__all__ = ["VisualReflexManager"]
