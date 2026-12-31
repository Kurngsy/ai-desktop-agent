"""Validation and evaluation for neutral visual-memory conditions."""

import copy
import json
import math

import numpy as np


MAX_CONDITION_CHARS = 8192
MAX_CONDITION_DEPTH = 8
MAX_CONDITION_NODES = 64


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _require_number(value, name, minimum=None, maximum=None):
    if not _is_number(value):
        raise ValueError("%s must be a finite number" % name)
    value = float(value)
    if minimum is not None and value < minimum:
        raise ValueError("%s must be >= %s" % (name, minimum))
    if maximum is not None and value > maximum:
        raise ValueError("%s must be <= %s" % (name, maximum))


def _require_revision(value, name):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("%s must be a non-negative integer" % name)


def _require_region_id(value, name="region_id"):
    if not isinstance(value, str) or not value or len(value) > 32:
        raise ValueError("%s must be a non-empty string of at most 32 characters" % name)


def _validate_numeric_ops(spec, name, minimum, maximum, keys):
    if not isinstance(spec, dict):
        raise ValueError("%s must be an object" % name)
    unknown = set(spec) - set(keys) - {"region_id"}
    if unknown:
        raise ValueError("unknown %s fields: %s" % (name, ", ".join(sorted(unknown))))
    matched = False
    for key in keys:
        if key in spec:
            matched = True
            _require_number(spec[key], "%s.%s" % (name, key), minimum, maximum)
    if not matched:
        raise ValueError("%s requires at least one numeric bound" % name)
    if "region_id" in spec:
        _require_region_id(spec["region_id"])


def validate_condition(expression):
    """Validate an AI-authored condition without storing or executing it."""
    try:
        encoded = json.dumps(expression, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as error:
        raise ValueError("condition must be JSON-serializable: %s" % error)
    if len(encoded) > MAX_CONDITION_CHARS:
        raise ValueError("condition exceeds %d JSON characters" % MAX_CONDITION_CHARS)
    counter = [0]

    def walk(node, depth):
        if depth > MAX_CONDITION_DEPTH:
            raise ValueError("condition exceeds maximum depth %d" % MAX_CONDITION_DEPTH)
        counter[0] += 1
        if counter[0] > MAX_CONDITION_NODES:
            raise ValueError("condition exceeds maximum node count %d" % MAX_CONDITION_NODES)
        if not isinstance(node, dict) or len(node) != 1:
            raise ValueError("each condition node must be an object with exactly one operator")
        operator, spec = next(iter(node.items()))
        if operator in ("all", "any"):
            if not isinstance(spec, list) or not spec or len(spec) > MAX_CONDITION_NODES:
                raise ValueError("%s requires a non-empty list" % operator)
            for child in spec:
                walk(child, depth + 1)
            return
        if operator == "not":
            if not isinstance(spec, dict):
                raise ValueError("not requires one condition object")
            walk(spec, depth + 1)
            return
        if operator == "stable":
            if not isinstance(spec, dict) or set(spec) - {"for_ms", "region_id"}:
                raise ValueError("stable accepts for_ms and optional region_id")
            _require_number(spec.get("for_ms", 0), "stable.for_ms", 0, 3600000)
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "changed":
            if not isinstance(spec, dict) or set(spec) - {"since_rev", "region_id"}:
                raise ValueError("changed accepts since_rev and optional region_id")
            _require_revision(spec.get("since_rev"), "changed.since_rev")
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "motion":
            _validate_numeric_ops(spec, "motion", 0, 1, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "brightness":
            _validate_numeric_ops(spec, "brightness", 0, 255, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "edge_density":
            _validate_numeric_ops(spec, "edge_density", 0, 1, ("gt", "gte", "lt", "lte", "min", "max"))
            return
        if operator == "color":
            if not isinstance(spec, dict) or set(spec) - {"rgb", "max_distance", "region_id"}:
                raise ValueError("color accepts rgb, max_distance and optional region_id")
            rgb = spec.get("rgb")
            if not isinstance(rgb, list) or len(rgb) != 3:
                raise ValueError("color.rgb must contain three numbers")
            for index, value in enumerate(rgb):
                _require_number(value, "color.rgb[%d]" % index, 0, 255)
            _require_number(spec.get("max_distance"), "color.max_distance", 0, 442.0)
            if "region_id" in spec:
                _require_region_id(spec["region_id"])
            return
        if operator == "region_exists":
            if not isinstance(spec, dict) or set(spec) - {"region_id", "annotated"}:
                raise ValueError("region_exists accepts region_id and optional annotated")
            _require_region_id(spec.get("region_id"))
            if "annotated" in spec and not isinstance(spec["annotated"], bool):
                raise ValueError("region_exists.annotated must be boolean")
            return
        if operator == "annotation":
            if not isinstance(spec, dict) or set(spec) - {"region_id", "label_contains", "stale"}:
                raise ValueError("annotation accepts region_id, label_contains and stale")
            _require_region_id(spec.get("region_id"))
            if "label_contains" in spec and (not isinstance(spec["label_contains"], str) or len(spec["label_contains"]) > 256):
                raise ValueError("annotation.label_contains must be a string of at most 256 characters")
            if "stale" in spec and not isinstance(spec["stale"], bool):
                raise ValueError("annotation.stale must be boolean")
            return
        if operator == "scene_rev":
            if not isinstance(spec, dict) or not spec or set(spec) - {"gte", "gt", "eq"}:
                raise ValueError("scene_rev accepts gte, gt or eq")
            for key, value in spec.items():
                _require_revision(value, "scene_rev.%s" % key)
            return
        raise ValueError("unknown condition operator: %s" % operator)

    walk(expression, 0)


def _find_scene_region(scene, region_id):
    for region in scene.get("regions") or []:
        if region.get("id") == region_id:
            return region
    return None


def _numeric_matches(actual, spec):
    checks = []
    for key, op in (
        ("gt", lambda value: actual > value),
        ("gte", lambda value: actual >= value),
        ("lt", lambda value: actual < value),
        ("lte", lambda value: actual <= value),
        ("min", lambda value: actual >= value),
        ("max", lambda value: actual <= value),
    ):
        if key in spec:
            checks.append(bool(op(float(spec[key]))))
    return all(checks)


def evaluate_condition(expression, scene):
    """Evaluate neutral facts; no branch assigns application semantics."""
    validate_condition(expression)

    def evaluate(node):
        operator, spec = next(iter(node.items()))
        if operator == "all":
            children = [evaluate(child) for child in spec]
            return {"satisfied": all(child["satisfied"] for child in children),
                    "evidence": {"all": [child["evidence"] for child in children]}}
        if operator == "any":
            children = [evaluate(child) for child in spec]
            return {"satisfied": any(child["satisfied"] for child in children),
                    "evidence": {"any": [child["evidence"] for child in children]}}
        if operator == "not":
            child = evaluate(spec)
            return {"satisfied": not child["satisfied"], "evidence": {"not": child["evidence"]}}
        region = _find_scene_region(scene, spec.get("region_id")) if spec.get("region_id") else None
        region_required = bool(spec.get("region_id"))
        if operator == "stable":
            actual = float(region.get("stable_for_ms", 0.0)) if region else float(scene.get("stable_for_ms", 0.0))
            satisfied = (not region_required or region is not None) and actual >= float(spec.get("for_ms", 0))
            return {"satisfied": satisfied, "evidence": {"stable_for_ms": round(actual, 2)}}
        if operator == "changed":
            changed_rev = int(region.get("last_changed_rev", 0)) if region else int(scene.get("last_change_rev", 0))
            satisfied = (not region_required or region is not None) and changed_rev > int(spec["since_rev"])
            return {"satisfied": satisfied, "evidence": {"last_changed_rev": changed_rev}}
        if operator in ("motion", "brightness", "edge_density"):
            if region_required and region is None:
                return {"satisfied": False, "evidence": {operator: None, "region_exists": False}}
            if operator == "motion":
                actual = region["signals"]["motion"] if region else scene.get("motion", {}).get("score", 0.0)
            elif region:
                actual = region["signals"][operator]
            else:
                actual = scene.get("metrics", {}).get(operator, 0.0)
            return {"satisfied": _numeric_matches(float(actual), spec), "evidence": {operator: round(float(actual), 6)}}
        if operator == "color":
            if region_required and region is None:
                return {"satisfied": False, "evidence": {"color_rgb": None}}
            actual = region["signals"]["mean_rgb"] if region else scene.get("metrics", {}).get("mean_rgb", [0, 0, 0])
            distance = float(np.linalg.norm(np.asarray(actual, dtype=np.float32) - np.asarray(spec["rgb"], dtype=np.float32)))
            return {"satisfied": distance <= float(spec["max_distance"]),
                    "evidence": {"mean_rgb": list(actual), "distance": round(distance, 3)}}
        if operator == "region_exists":
            satisfied = region is not None
            if satisfied and "annotated" in spec:
                satisfied = bool(region.get("annotation")) is bool(spec["annotated"])
            return {"satisfied": satisfied, "evidence": {"region_id": spec["region_id"], "exists": region is not None}}
        if operator == "annotation":
            annotation = region.get("annotation") if region else None
            if annotation is None:
                annotation = next(
                    (item for item in scene.get("annotations") or []
                     if item.get("region_id") == spec["region_id"]),
                    None,
                )
            satisfied = bool(annotation)
            if satisfied and "label_contains" in spec:
                satisfied = spec["label_contains"] in str(annotation.get("label", ""))
            if satisfied and "stale" in spec:
                satisfied = bool(annotation.get("stale")) is bool(spec["stale"])
            return {"satisfied": satisfied,
                    "evidence": {"annotation": copy.deepcopy(annotation) if annotation else None}}
        if operator == "scene_rev":
            actual = int(scene.get("rev", 0))
            checks = []
            if "gte" in spec:
                checks.append(actual >= int(spec["gte"]))
            if "gt" in spec:
                checks.append(actual > int(spec["gt"]))
            if "eq" in spec:
                checks.append(actual == int(spec["eq"]))
            return {"satisfied": all(checks), "evidence": {"scene_rev": actual}}
        raise ValueError("unknown condition operator: %s" % operator)

    return evaluate(expression)
