"""Retry saved cloud errors without modifying the original trials."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path

from benchmark import ROUTES, TARGETS, read_records, run_pending, trial_name


def error_slots(source):
    """Return sorted (positive round int, route str, target str) tuples from source Path."""
    slots = []
    for path in sorted(source.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record["status"] != "error":
            continue
        number, route, target = (record[key] for key in ("round", "route", "target"))
        if (type(number) is not int or number < 1 or route not in ROUTES or target not in TARGETS
                or path.name != trial_name(number, route, target)):
            raise ValueError(f"Invalid cloud error trial filename or fields in {path.name}.")
        slots.append((number, route, target))
    return sorted(slots)


def pending_slots(slots, output):
    """Return slot tuples from slots whose trial filename is absent from output Path."""
    return [slot for slot in slots if not os.path.lexists(output / trial_name(*slot))]


def main(argv=None):
    """Parse optional CLI argument strings and return an exit code without exposing the API key."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path, help="directory of original trials")
    parser.add_argument("--out", required=True, type=Path, help="separate directory for retry trials")
    parser.add_argument("--budget", required=True, type=float, help="total USD available for retries")
    parser.add_argument("--live", action="store_true", help="run paid retries via OPENROUTER_API_KEY")
    args = parser.parse_args(argv)
    if not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("--budget must be positive and finite")
    source = args.source.resolve()
    output = args.out.resolve()
    if not source.is_dir():
        parser.error("--source must be an existing directory")
    if source == output or output in source.parents:
        parser.error("--out must be separate from --source")
    if output.exists() and not output.is_dir():
        parser.error("--out must be a directory")

    try:
        slots = error_slots(source)
    except (OSError, ValueError, KeyError, TypeError):
        print("Cannot read cloud errors from the source directory.")
        return 1

    pending = pending_slots(slots, output)
    if not args.live:
        print(f"Dry run. {len(pending)} of {len(slots)} cloud errors pending retry. "
              f"Retry budget ${args.budget:g}.")
        return 0
    if not pending:
        print("No cloud errors pending retry.")
        return 0

    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        parser.error("--live requires OPENROUTER_API_KEY")

    from cloud import Client, CloudError
    from inventory import load_inventory
    from session import run_task

    try:
        output.mkdir(parents=True, exist_ok=True)
        with (output / ".benchmark.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("Another benchmark is using the retry directory.")
                return 1
            pending = pending_slots(slots, output)
            if not pending:
                print("No cloud errors pending retry.")
                return 0
            records = read_records(output)
            return run_pending(output, args.budget, pending, records, key,
                               Client, load_inventory, run_task, CloudError)
    except (OSError, ValueError, KeyError, TypeError):
        print("Cannot use the retry directory. Check for unresolved or invalid records.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
