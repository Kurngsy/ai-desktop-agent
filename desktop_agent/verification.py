"""Mechanical verification of action results and declared expectations."""

import json

try:
    from desktop_agent.errors import AgentRequestError
except ImportError:  # Direct script execution keeps desktop_agent/ on sys.path.
    from errors import AgentRequestError


_EXPECTATION_MISSING = object()
_EXPECTATION_OPERATORS = frozenset((
    "$eq", "$ne", "$exists", "$in", "$contains",
    "$gt", "$gte", "$lt", "$lte",
))


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _validate_result_path(path):
    if not isinstance(path, str) or not path:
        raise AgentRequestError(
            "expectation paths must be non-empty strings",
            kind="invalid_expectation",
            details={"path": path, "reason": "invalid_path"},
            hint="Use a dot path relative to the step result, for example readiness.outcome.",
        )
    for part in path.split("."):
        if not part or part.startswith("$"):
            raise AgentRequestError(
                "expectation path contains an empty or reserved segment",
                kind="invalid_expectation",
                details={"path": path, "reason": "invalid_path"},
                hint="Use dot-separated object keys or non-negative list indexes.",
            )


def _validate_expectation(expectation):
    if not isinstance(expectation, dict) or not expectation:
        raise AgentRequestError(
            "expect must be a non-empty object of result paths",
            kind="invalid_expectation",
            details={"reason": "expectation_must_be_nonempty_object"},
            hint='Example: {"readiness.outcome":"ready"} or {"satisfied":{"$eq":true}}.',
        )
    for path, spec in expectation.items():
        _validate_result_path(path)
        if isinstance(spec, dict) and spec:
            if any(not isinstance(key, str) for key in spec):
                raise AgentRequestError(
                    "expectation operators must use string keys",
                    kind="invalid_expectation",
                    details={"path": path, "reason": "non_string_operator"},
                )
            operator_keys = [key for key in spec if key.startswith("$")]
            if operator_keys and len(operator_keys) != len(spec):
                raise AgentRequestError(
                    "an expectation object cannot mix operators and literal keys",
                    kind="invalid_expectation",
                    details={"path": path, "reason": "mixed_operator_and_literal_object"},
                    hint="Wrap literal object equality in {$eq: {...}}.",
                )
            for operator in operator_keys:
                if operator not in _EXPECTATION_OPERATORS:
                    raise AgentRequestError(
                        "unsupported expectation operator: %s" % operator,
                        kind="invalid_expectation",
                        details={
                            "path": path,
                            "operator": operator,
                            "supported_operators": sorted(_EXPECTATION_OPERATORS),
                        },
                        hint="Use an explicit operator or a shorthand literal equality value.",
                    )
                expected = spec[operator]
                if operator == "$exists" and not isinstance(expected, bool):
                    raise AgentRequestError(
                        "$exists expects a boolean",
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )
                if operator == "$in" and not isinstance(expected, list):
                    raise AgentRequestError(
                        "$in expects a list",
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )
                if operator in ("$gt", "$gte", "$lt", "$lte") and not _is_number(expected):
                    raise AgentRequestError(
                        "%s expects a number" % operator,
                        kind="invalid_expectation",
                        details={"path": path, "operator": operator},
                    )


def validate_batch_expectations(steps):
    for index, step in enumerate(steps):
        if not isinstance(step, dict) or "expect" not in step:
            continue
        try:
            _validate_expectation(step.get("expect"))
        except AgentRequestError as error:
            error.details = dict(error.details)
            error.details["step_index"] = index
            raise


def _lookup_result_path(result, path):
    current = result
    for part in path.split("."):
        if isinstance(current, dict):
            if part not in current:
                return False, _EXPECTATION_MISSING
            current = current[part]
        elif isinstance(current, list) and part.isdigit():
            index = int(part)
            if index >= len(current):
                return False, _EXPECTATION_MISSING
            current = current[index]
        else:
            return False, _EXPECTATION_MISSING
    return True, current


def _json_values_equal(first, second):
    if isinstance(first, bool) or isinstance(second, bool):
        return isinstance(first, bool) and isinstance(second, bool) and first == second
    if _is_number(first) or _is_number(second):
        return _is_number(first) and _is_number(second) and first == second
    if first is None or second is None:
        return first is None and second is None
    if isinstance(first, str) or isinstance(second, str):
        return isinstance(first, str) and isinstance(second, str) and first == second
    if isinstance(first, list) or isinstance(second, list):
        return (
            isinstance(first, list)
            and isinstance(second, list)
            and len(first) == len(second)
            and all(_json_values_equal(left, right) for left, right in zip(first, second))
        )
    if isinstance(first, dict) or isinstance(second, dict):
        return (
            isinstance(first, dict)
            and isinstance(second, dict)
            and set(first) == set(second)
            and all(_json_values_equal(first[key], second[key]) for key in first)
        )
    return type(first) is type(second) and first == second


def _json_subset_match(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(
            key in actual and _json_subset_match(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(_json_subset_match(left, right) for left, right in zip(actual, expected))
        )
    return _json_values_equal(actual, expected)


def _json_contains(actual, expected):
    if isinstance(actual, str):
        return isinstance(expected, str) and expected in actual
    if isinstance(actual, list):
        return any(_json_subset_match(item, expected) for item in actual)
    if isinstance(actual, dict):
        return isinstance(expected, dict) and _json_subset_match(actual, expected)
    return False


def _compact_verification_value(value):
    try:
        encoded = json.dumps(
            value, ensure_ascii=True, sort_keys=True, separators=(",", ":")
        )
    except (TypeError, ValueError):
        text = repr(value)
        return {
            "preview": text[:600],
            "truncated": len(text) > 600,
            "non_json": True,
        }
    if len(encoded) <= 600:
        return value
    return {
        "preview": encoded[:600],
        "truncated": True,
        "original_chars": len(encoded),
    }


def evaluate_expectations(result, expectation):
    checks = []
    for path, spec in expectation.items():
        exists, actual = _lookup_result_path(result, path)
        if isinstance(spec, dict) and spec and any(key.startswith("$") for key in spec):
            operators = spec
        else:
            operators = {"$eq": spec}
        for operator, expected in operators.items():
            passed = False
            reason = None
            if operator == "$exists":
                passed = exists is expected
                if not passed:
                    reason = "existence_mismatch"
            elif not exists:
                reason = "path_missing"
            elif operator == "$eq":
                passed = _json_values_equal(actual, expected)
                if not passed:
                    reason = "value_mismatch"
            elif operator == "$ne":
                passed = not _json_values_equal(actual, expected)
                if not passed:
                    reason = "values_equal"
            elif operator == "$in":
                passed = any(_json_values_equal(actual, item) for item in expected)
                if not passed:
                    reason = "value_not_in_expected_list"
            elif operator == "$contains":
                passed = _json_contains(actual, expected)
                if not passed:
                    reason = "value_not_contained"
            elif operator in ("$gt", "$gte", "$lt", "$lte"):
                passed = _is_number(actual) and not isinstance(actual, bool) and {
                    "$gt": actual > expected,
                    "$gte": actual >= expected,
                    "$lt": actual < expected,
                    "$lte": actual <= expected,
                }[operator]
                if not passed:
                    reason = "comparison_false_or_incompatible_type"
            checks.append({
                "path": path,
                "operator": operator,
                "expected": _compact_verification_value(expected),
                "actual": (
                    _compact_verification_value(actual)
                    if exists else {"missing": True}
                ),
                "passed": bool(passed),
                "reason": reason,
            })
    return checks, all(check["passed"] for check in checks)


def verify_step_result(result, expectation=_EXPECTATION_MISSING, semantic_failure=False):
    declared = expectation is not _EXPECTATION_MISSING
    checks = []
    expectations_passed = True
    if declared:
        checks, expectations_passed = evaluate_expectations(result, expectation)
    result_failed = not isinstance(result, dict) or result.get("ok") is False or semantic_failure
    if result_failed or (declared and not expectations_passed):
        status = "failed"
    elif declared:
        status = "confirmed"
    else:
        status = "unverified"
    verification = {
        "status": status,
        "declared": declared,
        "checks": checks,
    }
    if result_failed:
        verification["reason"] = "step_failed"
    return verification


def resolve_step_refs(value, variables):
    if isinstance(value, str) and value.startswith("$"):
        current = variables
        for part in value[1:].split("."):
            if isinstance(current, dict):
                current = current[part]
            elif isinstance(current, list):
                current = current[int(part)]
            else:
                raise KeyError("cannot resolve reference: %s" % value)
        return current
    if isinstance(value, list):
        return [resolve_step_refs(item, variables) for item in value]
    if isinstance(value, dict):
        return {key: resolve_step_refs(item, variables) for key, item in value.items()}
    return value
