"""Recompute discovery and classification from saved tool events offline."""

from copy import deepcopy

def called_distinct_software(events):
    """Return whether ordered session event dicts attempt software distinct before a successful filter."""
    for event in events:
        if event.get("kind") != "query":
            continue
        action = event.get("action")
        result = event.get("result")
        if not isinstance(action, dict) or not isinstance(result, dict):
            continue
        steps = action.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if not isinstance(step, dict):
                continue
            operation = step.get("op")
            if operation == "filter" and not result.get("error") and isinstance(result.get("dataset"), str):
                return False
            if operation == "distinct" and step.get("fields") in (["software"], "software"):
                return True
    return False


def saw_distinct_software(events):
    """Read ordered session event dictionaries and return whether names were inspected before filtering."""
    datasets = set()
    for event in events:
        if not isinstance(event, dict):
            continue
        result = event.get("result")
        action = event.get("action")
        if not isinstance(result, dict) or not isinstance(action, dict) or result.get("error"):
            continue
        if event.get("kind") == "query":
            dataset = result.get("dataset")
            steps = action.get("steps")
            if not isinstance(dataset, str) or not isinstance(steps, list):
                continue
            for step in steps:
                if not isinstance(step, dict):
                    continue
                operation = step.get("op")
                if operation == "filter":
                    return False
                if operation == "distinct" and step.get("fields") in (["software"], "software"):
                    datasets.add(dataset)
        if event.get("kind") == "inspect":
            dataset = action.get("dataset", result.get("dataset"))
            rows = result.get("rows")
            if isinstance(dataset, str) and dataset in datasets and isinstance(rows, list) and any(
                isinstance(row, dict) and isinstance(row.get("software"), str) for row in rows
            ):
                return True
    return False


def rescore(record, events, cards, gold, selected):
    """Return an independent copy of a trial summary with updated diagnostics.

    record (dict) is a saved trial summary with status and target. events
    (list[dict]) is the ordered native tool trace with kind, action and result.
    cards (list[dict]) is the synthetic inventory, with software titles as a
    newline-delimited string or list of strings per station. gold (dict) maps
    with, without and neutral to station ID lists. selected (set[str] | None)
    holds the submitted station IDs, or None if there was no submission.

    The returned dictionary preserves station scores and records discovery and
    classification under the offline rule. Inputs are never mutated.
    """
    updated = deepcopy(record)
    if record["status"] != "complete":
        return updated
    updated["distinct_called"] = called_distinct_software(events)
    if not updated["distinct_called"] or selected is None:
        updated["distinct_seen"] = saw_distinct_software(events)
        return updated

    queries = {}
    submitted = None
    for event in events:
        if event.get("result", {}).get("error"):
            continue
        if event["kind"] == "query":
            queries[event["result"]["dataset"]] = event["action"]
        elif event["kind"] == "submit" and "count" in event["result"]:
            submitted = event["action"]["dataset"]

    ancestry = set()
    pending = [submitted]
    while pending:
        handle = pending.pop()
        if handle not in queries or handle in ancestry:
            continue
        ancestry.add(handle)
        action = queries[handle]
        pending.append(action.get("dataset", "all"))
        pending.extend(step["dataset"] for step in action["steps"] if "dataset" in step)

    revised_events = deepcopy(events)
    for event in revised_events:
        if (event["kind"] == "query" and not event["result"].get("error")
                and event["result"]["dataset"] not in ancestry):
            event["action"]["steps"] = [
                step for step in event["action"]["steps"] if step["op"] != "filter"
            ]
    updated["distinct_seen"] = saw_distinct_software(revised_events)
    from diagnostics import diagnose

    audit = diagnose(cards, gold, record["target"], selected, revised_events)
    audit["filters"]["queries"] = [
        dict(dataset=action.get("dataset", "all"), handle=handle,
             steps=deepcopy(action["steps"]))
        for handle, action in queries.items()
    ]
    updated["diagnostics"] = audit
    updated.pop("diagnostics_error", None)
    return updated
