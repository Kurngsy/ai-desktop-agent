"""In-memory action history and parameterized recorded motion blocks."""

import collections
import copy
import math
import threading
import time

try:
    from desktop_agent.errors import AgentRequestError
except ImportError:
    from errors import AgentRequestError


MAX_ACTION_RECORDS = 256
MAX_BLOCK_ACTIONS = 128
MAX_BLOCK_PARAMETERS = 64
MAX_DIRECT_POINTS = 4096


def _record_number(value, label, minimum=-1000000.0, maximum=1000000.0):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number" % label)
    value = float(value)
    if not math.isfinite(value) or value < minimum or value > maximum:
        raise ValueError("%s must be between %s and %s" % (label, minimum, maximum))
    return value


def _coordinate_fields(op):
    if op in ("move", "click", "scroll"):
        return ("x", "y")
    if op == "drag":
        return ("x1", "y1", "x2", "y2")
    return ()


def replay_params(params):
    op = str(params.get("op") or "").strip().lower()
    common = ("op", "button", "count", "combo", "text", "use_clipboard", "steps", "horizontal")
    copied = {key: copy.deepcopy(params[key]) for key in common if key in params}
    copied["op"] = op
    for field in _coordinate_fields(op):
        if params.get(field) is not None:
            copied[field] = float(params[field])
    if op == "click":
        copied.setdefault("button", "left")
        copied.setdefault("count", 1)
    if op == "drag":
        copied.setdefault("button", "left")
    if op == "scroll":
        copied.setdefault("horizontal", False)
        copied.setdefault("steps", int(params.get("steps", 0)))
    return copied


class ActionHistory:
    def __init__(self, max_records=MAX_ACTION_RECORDS):
        self.max_records = int(max_records)
        self.lock = threading.RLock()
        self.next_sequence = 1
        self.records = collections.OrderedDict()

    def record(self, job_id, params, target_hwnd=None, input_surface_hwnd=None,
               target_pid=None, input_surface_pid=None,
               foreground_relation=None, input_routing=None, result=None):
        op = str(params.get("op") or "").strip().lower()
        if op not in ("move", "click", "drag", "scroll", "key", "type"):
            return None
        with self.lock:
            sequence = self.next_sequence
            self.next_sequence += 1
            record_id = "ar-%d" % sequence
            compact_result = {}
            for key in ("x", "y", "clicked", "count", "scroll_steps", "horizontal", "typed_chars"):
                if isinstance(result, dict) and key in result:
                    compact_result[key] = copy.deepcopy(result[key])
            record = {
                "record_id": record_id,
                "sequence": sequence,
                "captured_ms": int(time.time() * 1000),
                "job_id": job_id,
                "op": op,
                "params": replay_params(params),
                "target_hwnd": int(target_hwnd) if target_hwnd is not None else None,
                "target_pid": int(target_pid) if target_pid is not None else None,
                "input_surface_hwnd": (
                    int(input_surface_hwnd) if input_surface_hwnd is not None else None
                ),
                "input_surface_pid": (
                    int(input_surface_pid) if input_surface_pid is not None else None
                ),
                "foreground_relation": foreground_relation,
                "input_routing": input_routing,
                "result": compact_result,
            }
            record["parameterizable_fields"] = sorted(
                key for key in record["params"] if key != "op"
            )
            self.records[record_id] = record
            while len(self.records) > self.max_records:
                self.records.popitem(last=False)
            return copy.deepcopy(record)

    def history(self, limit=50):
        limit = max(1, min(self.max_records, int(limit)))
        with self.lock:
            items = list(self.records.values())[-limit:]
            return {
                "ok": True,
                "count": len(items),
                "retained": len(self.records),
                "next_sequence": self.next_sequence,
                "actions": copy.deepcopy(items),
            }

    def select(self, record_ids=None, start_record_id=None, end_record_id=None):
        with self.lock:
            ordered = list(self.records.values())
        if record_ids:
            if not isinstance(record_ids, list):
                raise ValueError("record_ids must be a list")
            index = {item["record_id"]: item for item in ordered}
            selected = []
            for record_id in record_ids:
                item = index.get(str(record_id))
                if item is None:
                    raise ValueError("action record is missing or expired: %s" % record_id)
                selected.append(copy.deepcopy(item))
            return selected
        if start_record_id is None or end_record_id is None:
            raise ValueError(
                "record block create requires record_ids or start_record_id plus end_record_id"
            )
        start_id = str(start_record_id)
        end_id = str(end_record_id)
        ids = [item["record_id"] for item in ordered]
        if start_id not in ids or end_id not in ids:
            raise ValueError("start_record_id or end_record_id is missing or expired")
        start = ids.index(start_id)
        end = ids.index(end_id)
        if start > end:
            raise ValueError("start_record_id must not come after end_record_id")
        return copy.deepcopy(ordered[start:end + 1])


class MotionBlockStore:
    def __init__(self):
        self.lock = threading.RLock()
        self.blocks = collections.OrderedDict()

    @staticmethod
    def _public(block):
        return copy.deepcopy(block)

    def create(self, params, selected_records):
        name = str(params.get("name") or "").strip()
        if not name or len(name) > 128:
            raise ValueError("motion block name must be non-empty and at most 128 characters")
        if not selected_records:
            raise ValueError("motion block requires at least one action record")
        if len(selected_records) > MAX_BLOCK_ACTIONS:
            raise ValueError("motion block exceeds %d actions" % MAX_BLOCK_ACTIONS)
        origin = params.get("origin")
        if origin is None:
            origin = [0.0, 0.0]
            for record in selected_records:
                p = record.get("params") or {}
                for x_key, y_key in (("x", "y"), ("x1", "y1")):
                    if p.get(x_key) is not None and p.get(y_key) is not None:
                        origin = [float(p[x_key]), float(p[y_key])]
                        break
                else:
                    continue
                break
        if not isinstance(origin, (list, tuple)) or len(origin) != 2:
            raise ValueError("origin must be [x, y]")
        origin = [
            _record_number(origin[0], "origin[0]"),
            _record_number(origin[1], "origin[1]"),
        ]

        parameter_specs = {}
        declared = params.get("parameters") or {}
        if not isinstance(declared, dict):
            raise ValueError("parameters must be an object")
        for key, spec in declared.items():
            key = str(key).strip()
            if not key:
                raise ValueError("parameter names cannot be empty")
            spec = dict(spec or {}) if isinstance(spec, dict) else {"default": spec}
            parameter_type = str(spec.get("type") or "number").strip().lower()
            if parameter_type == "number":
                if "default" in spec:
                    default = _record_number(spec["default"], "parameters.%s.default" % key)
                else:
                    default = 0.0
                minimum = _record_number(spec.get("min", -1000000.0), "parameters.%s.min" % key)
                maximum = _record_number(spec.get("max", 1000000.0), "parameters.%s.max" % key)
                if minimum > maximum:
                    raise ValueError("parameter %s min exceeds max" % key)
                if default < minimum or default > maximum:
                    raise ValueError("parameter %s default is outside min/max" % key)
                parameter_specs[key] = {
                    "type": "number",
                    "default": default,
                    "min": minimum,
                    "max": maximum,
                }
            elif parameter_type == "string":
                default = str(spec.get("default", ""))
                max_length = int(spec.get("max_length", 512))
                if max_length < 1 or max_length > 4096 or len(default) > max_length:
                    raise ValueError("parameter %s string length is invalid" % key)
                parameter_specs[key] = {
                    "type": "string",
                    "default": default,
                    "max_length": max_length,
                }
            elif parameter_type == "choice":
                raw_choices = spec.get("choices")
                if isinstance(raw_choices, dict):
                    choices = [str(item) for item in raw_choices.keys()]
                elif isinstance(raw_choices, list):
                    choices = [str(item) for item in raw_choices]
                else:
                    raise ValueError("choice parameter %s requires choices" % key)
                if not choices or len(choices) > 128:
                    raise ValueError("choice parameter %s has invalid choices" % key)
                default = str(spec.get("default", choices[0]))
                if default not in choices:
                    raise ValueError("choice parameter %s default is not in choices" % key)
                parameter_specs[key] = {
                    "type": "choice",
                    "default": default,
                    "choices": choices,
                }
            elif parameter_type == "boolean":
                default = spec.get("default", False)
                if not isinstance(default, bool):
                    raise ValueError("boolean parameter %s default must be boolean" % key)
                parameter_specs[key] = {
                    "type": "boolean",
                    "default": default,
                }
            else:
                raise ValueError("unsupported parameter type for %s: %s" % (key, parameter_type))
        parameter_specs.setdefault("origin_x", {"type": "number", "default": origin[0], "min": -1000000.0, "max": 1000000.0})
        parameter_specs.setdefault("origin_y", {"type": "number", "default": origin[1], "min": -1000000.0, "max": 1000000.0})

        edits = {}
        raw_offsets = params.get("offsets") or params.get("edits") or []
        if not isinstance(raw_offsets, list):
            raise ValueError("offsets must be a list")
        for edit in raw_offsets:
            if not isinstance(edit, dict) or not edit.get("record_id"):
                raise ValueError("each offset entry requires record_id")
            record_id = str(edit["record_id"])
            if record_id not in {item["record_id"] for item in selected_records}:
                raise ValueError("offset references an unselected record: %s" % record_id)
            normalized = {}
            for axis in ("dx", "dy"):
                if edit.get(axis) is not None:
                    normalized[axis] = _record_number(edit[axis], "%s.%s" % (record_id, axis))
            for axis, param_key in (("dx", "dx_param"), ("dy", "dy_param")):
                if edit.get(param_key):
                    key = str(edit[param_key]).strip()
                    if not key:
                        raise ValueError("%s cannot be empty" % param_key)
                    normalized[param_key] = key
                    parameter_specs.setdefault(
                        key,
                        {"type": "number", "default": 0.0, "min": -1000000.0, "max": 1000000.0},
                    )
            edits[record_id] = normalized

        binding_entries = []
        bindings_by_record = {}
        raw_bindings = params.get("bindings") or params.get("expose") or []
        if not isinstance(raw_bindings, list):
            raise ValueError("bindings must be a list")
        record_index = {item["record_id"]: item for item in selected_records}
        bindable_fields = {
            "text", "combo", "button", "count", "steps", "horizontal", "use_clipboard",
        }
        for binding in raw_bindings:
            if not isinstance(binding, dict) or not binding.get("record_id") or not binding.get("field") or not binding.get("parameter"):
                raise ValueError("each binding requires record_id, field and parameter")
            record_id = str(binding["record_id"])
            field = str(binding["field"])
            parameter = str(binding["parameter"]).strip()
            record = record_index.get(record_id)
            if record is None:
                raise ValueError("binding references an unselected record: %s" % record_id)
            if field in _coordinate_fields(record.get("op")):
                raise ValueError("coordinate bindings use offsets dx_param/dy_param")
            if field not in bindable_fields or field not in (record.get("params") or {}):
                raise ValueError("field %s is not recorded for %s" % (field, record_id))
            if not parameter:
                raise ValueError("binding parameter cannot be empty")
            value = (record.get("params") or {}).get(field)
            if field in ("count", "steps"):
                minimum = 0.0 if field == "count" else -1000000.0
                maximum = 100.0 if field == "count" else 1000000.0
                inferred = {
                    "type": "number",
                    "default": float(value),
                    "min": minimum,
                    "max": maximum,
                }
            elif field in ("horizontal", "use_clipboard"):
                inferred = {"type": "boolean", "default": bool(value)}
            else:
                inferred = {
                    "type": "string",
                    "default": str(value),
                    "max_length": 4096,
                }
            existing = parameter_specs.get(parameter)
            if existing is None:
                parameter_specs[parameter] = inferred
            elif not (
                existing.get("type") == inferred["type"]
                or (inferred["type"] == "string" and existing.get("type") == "choice")
            ):
                raise ValueError(
                    "binding parameter %s has type %s but field %s needs %s"
                    % (parameter, existing.get("type"), field, inferred["type"])
                )
            normalized = {
                "record_id": record_id,
                "field": field,
                "parameter": parameter,
            }
            binding_entries.append(normalized)
            bindings_by_record.setdefault(record_id, {})[field] = parameter

        if len(parameter_specs) > MAX_BLOCK_PARAMETERS:
            raise ValueError("motion block exceeds %d parameters" % MAX_BLOCK_PARAMETERS)

        actions = []
        sensitive = False
        for record in selected_records:
            p = copy.deepcopy(record.get("params") or {})
            op = p.get("op")
            if op == "type":
                sensitive = True
            edit = edits.get(record["record_id"], {})
            field_parameters = dict(bindings_by_record.get(record["record_id"], {}))
            axes = {}
            for field in _coordinate_fields(op):
                if p.get(field) is None:
                    continue
                value = float(p[field])
                axis = "x" if field.startswith("x") else "y"
                base = origin[0] if axis == "x" else origin[1]
                axes[field] = {
                    "relative": value - base,
                    "fixed": float(edit.get("d%s" % axis, 0.0)),
                    "parameter": edit.get("d%s_param" % axis),
                }
                p.pop(field, None)
            actions.append({
                "record_id": record["record_id"],
                "op": op,
                "params": p,
                "axes": axes,
                "field_parameters": field_parameters,
            })

        first = selected_records[0]
        block = {
            "name": name,
            "description": str(params.get("description") or "")[:512],
            "purpose": str(params.get("purpose") or "workflow_template")[:128],
            "input_mode": "direct",
            "origin": origin,
            "parameters": parameter_specs,
            "actions": actions,
            "bindings": binding_entries,
            "action_count": len(actions),
            "source_record_ids": [item["record_id"] for item in selected_records],
            "source_target_hwnd": first.get("target_hwnd"),
            "source_target_pid": first.get("target_pid"),
            "sensitive": sensitive,
            "persistent": False,
            "storage": "session",
            "revision": 1,
            "updated_ms": int(time.time() * 1000),
        }
        with self.lock:
            previous = self.blocks.get(name)
            if previous:
                block["revision"] = int(previous.get("revision", 1)) + 1
            self.blocks[name] = block
            return self._public(block)

    @staticmethod
    def _resolved_parameters(block, values):
        supplied = dict(values or {})
        unknown = set(supplied) - set(block.get("parameters") or {})
        if unknown:
            raise ValueError("unknown motion block parameters: %s" % ", ".join(sorted(unknown)))
        resolved = {}
        for name, spec in (block.get("parameters") or {}).items():
            value = supplied.get(name, spec.get("default"))
            if value is None:
                raise ValueError("motion block parameter is required: %s" % name)
            parameter_type = str(spec.get("type") or "number")
            if parameter_type == "number":
                value = _record_number(value, "parameters.%s" % name)
                if value < float(spec.get("min", -1000000.0)) or value > float(spec.get("max", 1000000.0)):
                    raise ValueError("motion block parameter out of range: %s" % name)
            elif parameter_type == "string":
                if not isinstance(value, str):
                    raise ValueError("motion block parameter %s must be a string" % name)
                if len(value) > int(spec.get("max_length", 4096)):
                    raise ValueError("motion block parameter %s is too long" % name)
            elif parameter_type == "choice":
                value = str(value)
                if value not in (spec.get("choices") or []):
                    raise ValueError("motion block parameter %s is not a valid choice" % name)
            elif parameter_type == "boolean":
                if not isinstance(value, bool):
                    raise ValueError("motion block parameter %s must be boolean" % name)
            else:
                raise ValueError("unsupported motion block parameter type: %s" % parameter_type)
            resolved[name] = value
        return resolved

    def resolve_run(self, name, values):
        with self.lock:
            block = self.blocks.get(str(name))
            if block is None:
                raise ValueError("motion block not found: %s" % name)
            block = copy.deepcopy(block)
        parameters = self._resolved_parameters(block, values)
        origin_x = parameters.get("origin_x", float(block["origin"][0]))
        origin_y = parameters.get("origin_y", float(block["origin"][1]))
        resolved_actions = []
        for action in block["actions"]:
            params = copy.deepcopy(action.get("params") or {})
            for field, parameter in (action.get("field_parameters") or {}).items():
                params[field] = copy.deepcopy(parameters[parameter])
            for field, axis in (action.get("axes") or {}).items():
                base = origin_x if field.startswith("x") else origin_y
                value = base + float(axis.get("relative", 0.0)) + float(axis.get("fixed", 0.0))
                if axis.get("parameter"):
                    value += parameters[axis["parameter"]]
                params[field] = value
            resolved_actions.append({"record_id": action.get("record_id"), "op": action["op"], "params": params})
        return block, parameters, resolved_actions

    def list(self):
        with self.lock:
            items = [self._public(item) for item in self.blocks.values()]
        return {
            "ok": True,
            "count": len(items),
            "blocks": items,
            "storage": "session",
        }

    def get(self, name):
        with self.lock:
            block = self.blocks.get(str(name))
            if block is None:
                raise ValueError("motion block not found: %s" % name)
            return {"ok": True, "block": self._public(block)}

    def delete(self, name):
        with self.lock:
            removed = self.blocks.pop(str(name), None)
        return {"ok": True, "deleted": bool(removed), "name": str(name)}

    def clear(self):
        with self.lock:
            count = len(self.blocks)
            self.blocks.clear()
        return count


__all__ = [
    "ActionHistory",
    "MotionBlockStore",
    "MAX_DIRECT_POINTS",
    "replay_params",
]
