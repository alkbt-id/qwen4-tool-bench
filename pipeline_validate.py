"""Validate collection pipeline steps and derive the resulting field schema."""

import json
import re


MAX_STEPS = 12
MAX_TEXT_LENGTH = 4096
MAX_IN_VALUES = 1000

_ARGUMENTS = {
    "split": {"field", "separator"},
    "select": {"fields"},
    "distinct": {"fields"},
    "filter": {"field", "test", "value"},
    "lower": {"field"},
    "trim": {"field"},
    "union": {"dataset"},
    "intersect": {"dataset"},
    "difference": {"dataset"},
}


class PipelineError(ValueError):
    """Expose a concise diagnostic for a malformed tool operation."""
    def __init__(self, original, feedback):
        """original (str) is the internal error, feedback (str) the tool diagnostic.
        Initialize the exception in place and return None.
        """
        super().__init__(original)
        self.feedback = feedback


def describe(fields):
    """fields maps column names to type strings. Return a schema string in column order."""
    return ", ".join(f"{name}: {kind}" for name, kind in fields.items())


def label(value):
    """value is a JSON argument. Return a short quoted name or its type, never row contents."""
    return json.dumps(value[:48], ensure_ascii=False) if isinstance(value, str) else type(value).__name__


def _name(value):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= MAX_TEXT_LENGTH


def _text(value):
    return isinstance(value, str) and len(value) <= MAX_TEXT_LENGTH


def _schema(fields):
    if not isinstance(fields, dict) or any(
        not _name(name) or kind not in ("text", "array") for name, kind in fields.items()
    ):
        raise ValueError("field schema must map names to text or array")


def _filter(step):
    """Return None after validating the test and value in step (dict), or raise ValueError.
    """
    test = step["test"]
    value = step["value"]
    if not isinstance(step.get("negate", False), bool):
        raise ValueError("negate must be a boolean")
    if test == "in":
        if not isinstance(value, list) or len(value) > MAX_IN_VALUES or not all(map(_text, value)):
            raise PipelineError("in requires an array of at most 1000 bounded strings",
                                f"in expects value as an array of up to {MAX_IN_VALUES} strings of at most {MAX_TEXT_LENGTH} characters each.")
        return
    if test not in ("equals", "contains", "matches") or not _text(value):
        if test in ("equals", "contains", "matches"):
            detail = f"{test} expects one string of up to {MAX_TEXT_LENGTH} characters."
        else:
            detail = f"Unknown test {label(test)}. Use equals, contains, matches or in."
        raise PipelineError("equals, contains, and matches require a bounded string", detail)
    if test == "matches":
        try:
            re.compile(value, re.IGNORECASE | re.DOTALL)
        except (re.error, OverflowError, RecursionError) as exc:
            raise ValueError(f"invalid regular expression: {exc}") from exc


def _step(fields, schemas, step):
    """Validate one step (JSON dict) using fields and schemas, and return its output schema.

    fields (dict[str, str]) maps current names to types. schemas maps existing
    handles to dicts with the same structure.
    """
    if not isinstance(step, dict):
        hint = ('Put "negate": true inside the filter object.' if step == "negate"
                else 'Each step must be a JSON object containing op and its arguments.')
        raise PipelineError("step must be an object", hint)
    op = step.get("op")
    if op == "expand":
        raise PipelineError("unknown operation", 'Unknown step "expand".')
    if not isinstance(op, str) or op not in _ARGUMENTS:
        raise PipelineError("unknown operation", f"Unknown step {label(op)}. Use one of: {', '.join(_ARGUMENTS)}.")
    required = _ARGUMENTS[op] | {"op"}
    optional = {"negate"} if op == "filter" else set()
    if required - step.keys() or step.keys() - required - optional:
        issues = []
        if required - step.keys():
            issues.append("Missing: " + ", ".join(sorted(required - step.keys())))
        extra = step.keys() - required - optional
        if extra:
            issues.append("Unexpected: " + ", ".join(sorted(label(k) for k in extra)[:3]))
        if op == "distinct":
            issues.append(f"distinct requires a nonempty fields array and returns only those columns. Available: {', '.join(fields)}")
        raise PipelineError(f"invalid arguments for {op}", ". ".join(issues) + ".")

    if "field" in step:
        field = step["field"]
        accepted = ("text", "array") if op in ("filter", "lower", "trim") else ("text",)
        if not _name(field) or fields.get(field) not in accepted:
            types = " or ".join(accepted)
            raise PipelineError(f"{op} requires an existing {types} field",
                                f"Choose a {types} field for {op}. Available fields: {describe(fields)}.")
        if field == "id" and op != "filter":
            raise ValueError(f"{op} cannot transform id")

    if op == "split":
        if not _text(step["separator"]) or not step["separator"]:
            raise ValueError("split requires a nonempty bounded separator string")
        fields[field] = "array"
    elif op in ("select", "distinct"):
        names = step["fields"]
        if not isinstance(names, list) or not names or any(
            not _name(name) or name not in fields for name in names
        ):
            unknown = next((label(n) for n in names if not _name(n) or n not in fields), None) if isinstance(names, list) else None
            reason = f"Unknown field {unknown}. " if unknown else ""
            raise PipelineError(f"{op} requires a nonempty array of existing fields",
                                reason + f"Supply fields as a nonempty array of names from: {describe(fields)}.")
        if len(names) != len(set(names)):
            raise ValueError(f"{op} fields must be unique")
        if op == "distinct":
            return dict.fromkeys(names, "text")
        return {name: fields[name] for name in names}
    elif op == "filter":
        _filter(step)
    elif "dataset" in step:
        dataset = step["dataset"]
        if not _name(dataset) or dataset not in schemas:
            raise PipelineError("unknown dataset", f"Unknown dataset {label(dataset)}. Available: {', '.join(schemas)}.")
        if fields != schemas[dataset]:
            detail = f"Current fields: {describe(fields)}. {dataset}: {describe(schemas[dataset])}."
            raise PipelineError(f"{op} requires identical field names and types", detail)
    return fields


def validate(steps, fields, schemas):
    """Validate step arguments and field types without accessing dataset rows.

    steps — list[dict], one to twelve JSON objects in execution order. Each
        object contains an op string and that operation's named arguments.
    fields — dict[str, str], input field names mapped to "text" or "array".
    schemas — dict[str, dict[str, str]], existing dataset handles mapped to
        schemas with the same structure as fields.

    Returns a new dict[str, str] of output field names and types in field order.
    select and distinct set the order to their field lists. Distinct
    changes array columns to text by expanding each selected array. Raises ValueError on
    invalid input.
    """
    if not isinstance(steps, list) or not 1 <= len(steps) <= MAX_STEPS:
        detail = f"query.steps must be a JSON array of 1 to {MAX_STEPS} objects."
        raise PipelineError("pipeline requires 1 to 12 steps", detail)
    _schema(fields)
    if not isinstance(schemas, dict):
        raise ValueError("schemas must map dataset handles to field schemas")
    for dataset, schema in schemas.items():
        if not _name(dataset):
            raise ValueError("invalid dataset handle")
        _schema(schema)

    output = fields.copy()
    for index, step in enumerate(steps, start=1):
        try:
            output = _step(output, schemas, step)
        except ValueError as exc:
            op = step.get("op") if isinstance(step, dict) else None
            name = f" ({op})" if isinstance(op, str) and op in _ARGUMENTS else ""
            detail = getattr(exc, "feedback", str(exc))
            raise PipelineError(f"step {index}: {exc}", f"step {index}{name}: {detail}") from exc
    return output
