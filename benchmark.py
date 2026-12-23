"""Run or report independent antivirus inventory trials using Python 3.11+."""

import argparse
import fcntl
import json
import math
import os
from pathlib import Path

from rescore import called_distinct_software, rescore, saw_distinct_software


from cloud import EXTRA_ROUTES


DEFAULT_ROUTES = ("bf16", "fp8", "int4")
ROUTES = (*DEFAULT_ROUTES, *EXTRA_ROUTES)
TARGETS = ("with", "without")


def trial_name(round_number, route, target):
    """Return the JSON basename for a 1-based round and route/target strings."""
    return f"{round_number:03d}-{route}-{target}.json"


def score(selected, expected, neutral):
    """Score submitted station IDs against expected station IDs, ignoring neutral station IDs.

    Each input is a collection of string IDs. A selected value of None means no
    submission. Return counts, exactness and F1, with null scores for no submission.
    """
    if selected is None:
        return dict(submitted=False, exact=False, tp=None, fp=None, fn=None, f1=None)
    relevant = set(selected) - set(neutral)
    expected = set(expected) - set(neutral)
    tp = len(relevant & expected)
    fp = len(relevant - expected)
    fn = len(expected - relevant)
    denominator = 2 * tp + fp + fn
    return dict(submitted=True, exact=not (fp or fn), tp=tp, fp=fp, fn=fn,
                f1=2 * tp / denominator if denominator else 1.0)


def save(path, record, *, exclusive=False):
    """Write a JSON record to a Path, optionally requiring that it be new."""
    if exclusive:
        with path.open("x", encoding="utf-8") as output:
            json.dump(record, output, indent=2)
            output.write("\n")
        return
    temp = path.with_suffix(".tmp")
    with temp.open("x", encoding="utf-8") as output:
        json.dump(record, output, indent=2)
        output.write("\n")
    temp.replace(path)


def read_records(directory):
    """Load saved trials from a directory Path, returning records keyed by basename."""
    records = {}
    for path in sorted(directory.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if record["status"] == "running":
            raise ValueError(f"Unresolved trial {path.name}. Reconcile its charges before resuming.")
        cost = record["usd"]
        if not isinstance(cost, (float, int)) or not math.isfinite(cost) or cost < 0:
            raise ValueError(f"Invalid trial cost in {path.name}.")
        records[path.name] = record
    return records


def product_percentage(diagnostics):
    """Read a finite percentage on the 0–100 scale from a diagnostic dict or None."""
    value = diagnostics.get("product_pct") if diagnostics else None
    return value if type(value) in (int, float) and 0 <= value <= 100 else None


def trial_percentage(record):
    """Return a 0–100 score or None from one saved trial dict.

    record includes status and may include distinct_called, distinct_seen,
    submitted, diagnostics (catalogue coverage and product_pct), and
    diagnostics_error. Established discovery failures score zero. Legacy
    records with insufficient evidence and technical failures are unscored.
    """
    if record["status"] != "complete" or record.get("diagnostics_error"):
        return None
    called = record.get("distinct_called")
    seen = record.get("distinct_seen")
    if called is False or (called is True and (seen is False or record.get("submitted") is False)):
        return 0
    if seen is not True or record.get("submitted") is not True:
        return None
    diagnostics = record.get("diagnostics") or {}
    inspected, size = diagnostics.get("inspected_titles"), diagnostics.get("catalog_size")
    if type(inspected) is int and type(size) is int and 0 <= inspected < size:
        return 0
    return product_percentage(diagnostics)


def report(records):
    """Print three benchmark percentages per route from saved trial dictionaries."""
    print("| Route | Software distinct called | Mean product % | Overall % |")
    print("|---|---:|---:|---:|")
    for route in ROUTES:
        group = [record for record in records if record["route"] == route]
        if not group:
            continue
        complete = [record for record in group if record["status"] == "complete"]
        calls = [record.get("distinct_called", True if record.get("distinct_seen") is True else None)
                 for record in complete]
        call_rate = (f"{100 * calls.count(True) / len(calls):.2f}%"
                     if calls and all(type(call) is bool for call in calls) else "Unknown")
        products = [value for record in complete
                    if record.get("distinct_seen") is True and record.get("submitted") is True
                    and not record.get("diagnostics_error")
                    and (value := product_percentage(record.get("diagnostics"))) is not None]
        scores = [value for record in group if (value := trial_percentage(record)) is not None]
        product_mean = f"{math.fsum(products) / len(products):.2f}%" if products else "Unknown"
        overall = f"{math.fsum(scores) / len(scores):.2f}%" if scores else "Unknown"
        print(f"| {route} | {call_rate} | {product_mean} | {overall} |")


def report_errors(records):
    """Print software names or diagnostic status for each saved trial dictionary."""
    for record in sorted(records, key=lambda item: (item["route"], item["target"], item["round"])):
        if record["status"] != "complete" or record.get("distinct_seen") is not True:
            continue
        print(f'{record["route"]} / {record["target"]} / round {record["round"]}')
        if not record["submitted"]:
            print("  No submission")
            continue
        diagnostics = record.get("diagnostics")
        percentage = product_percentage(diagnostics)
        print(f"  Product accuracy {percentage:.2f}%" if percentage is not None
              else "  Product accuracy unavailable")
        if diagnostics is None:
            print("  Diagnostics failed" if record.get("diagnostics_error")
                  else "  Diagnostics unavailable in saved trial")
            continue
        for field, label in (("missed_antiviruses", "Missed antivirus"),
                             ("extra_matches", "Extra match")):
            names = diagnostics.get(field)
            print(f"  {label}")
            if names is None:
                print("    Unavailable")
            elif not names:
                print("    None")
            else:
                for name in names:
                    print(f"    {json.dumps(name, ensure_ascii=False)}")


def main(argv=None):
    """Parse an optional list of CLI argument strings and return a process exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5, help="independent trials per route and question")
    parser.add_argument("--routes", nargs="+", choices=ROUTES, default=DEFAULT_ROUTES)
    parser.add_argument("--budget", type=float, default=1.0, help="maximum total USD, including saved trials")
    parser.add_argument("--out", type=Path, default=Path("runs"), help="directory for aggregate JSON trial records")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="execute paid calls using OPENROUTER_API_KEY")
    mode.add_argument("--report", action="store_true", help="print results from saved JSON only")
    parser.add_argument("--errors", action="store_true", help="report diagnostic software names for each saved trial")
    args = parser.parse_args(argv)
    if args.errors and not args.report:
        parser.error("--errors requires --report")
    if args.repeats < 1 or not math.isfinite(args.budget) or args.budget <= 0:
        parser.error("repeats and budget must be positive")
    if len(set(args.routes)) != len(args.routes):
        parser.error("routes must be unique")

    planned = [(number, route, target) for number in range(1, args.repeats + 1)
               for target in TARGETS for route in args.routes]
    try:
        records = read_records(args.out)
    except (OSError, ValueError, KeyError) as error:
        print(f"Cannot read saved trial records: {type(error).__name__}. Check {args.out} for unresolved or invalid records.")
        return 1
    if args.report:
        printer = report_errors if args.errors else report
        printer(list(records.values()))
        return 0
    pending = [trial for trial in planned if trial_name(*trial) not in records]
    if not args.live:
        print(f"Dry run. {len(pending)} of {len(planned)} trials pending. Total budget ${args.budget:g}.")
        return 0
    if not pending:
        report(list(records.values()))
        return 0
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        parser.error("--live requires OPENROUTER_API_KEY")

    from cloud import Client, CloudError
    from inventory import load_inventory
    from session import run_task

    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / ".benchmark.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("Another benchmark is using the output directory.")
            return 1
        try:
            records = read_records(args.out)
        except (OSError, ValueError, KeyError):
            print("Saved trials changed. Check for unresolved or invalid records.")
            return 1
        pending = [trial for trial in planned if trial_name(*trial) not in records]
        if not pending:
            report(list(records.values()))
            return 0
        return run_pending(args.out, args.budget, pending, records, api_key,
                           Client, load_inventory, run_task, CloudError)


class TrialLog:
    """Stream local tool calls and results without modifying model messages."""

    def __init__(self, output, chat):
        """output is a writable text stream. chat takes message and tool dict lists."""
        self.output = output
        self.chat = chat
        self.history_length = 0

    def write(self, **entry):
        """Append entry (JSON-safe named fields) as one durable JSONL record."""
        self.output.write(json.dumps(entry, ensure_ascii=True, allow_nan=False) + "\n")
        self.output.flush()
        os.fsync(self.output.fileno())

    def __call__(self, messages, tools):
        """Log the increment of message dicts and return the unchanged chat response.

        messages contains ordered system, user, assistant and tool messages.
        tools contains native tool schema dicts and is passed through unchanged.
        """
        increment = []
        for message in messages[self.history_length:]:
            role = message["role"]
            if role in {"system", "user", "tool"}:
                entry = {key: message[key] for key in ("role", "content", "tool_call_id")
                         if key in message}
                increment.append(entry)
        self.history_length = len(messages)
        self.write(kind="chat_request", messages=increment)
        response = self.chat(messages, tools)
        calls = response.get("tool_calls") or []
        native_calls = []
        if isinstance(calls, list):
            for call in calls:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                native_calls.append(dict(id=call.get("id"), type=call.get("type"), function={
                    key: function[key] for key in ("name", "arguments") if key in function
                } if isinstance(function, dict) else None))
        self.write(kind="chat_response", tool_calls=native_calls)
        return response


def log_attempt(directory, path, record, client, run_task, cards, target, cloud_error):
    """Run and log one trial, returning the unchanged (selected, events) tuple.

    directory and path (Path) are the output directory and trial record.
    record holds running trial metadata. client exposes chat and calls.
    run_task takes the inventory cards list, target (bool), and chat callable.
    cloud_error is the recoverable transport exception class.
    """
    logs = directory / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    (logs / ".gitignore").write_text("*\n", encoding="utf-8")
    log_path = logs / path.with_suffix(".jsonl").name
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as output:
        logger = TrialLog(output, client.chat)
        logger.write(kind="trial_start", trial=record)
        try:
            selected, events = run_task(cards, target, logger)
        except cloud_error as error:
            category = ("budget" if str(error) == "Insufficient USD budget for OpenRouter request"
                        else "cloud_error")
            logger.write(kind="trial_error", category=category, calls=client.calls)
            raise
        except (Exception, KeyboardInterrupt):
            logger.write(kind="trial_error", category="interrupted", calls=client.calls)
            raise
        # Include final calls, such as submit, that never reach a later chat request.
        audit = [{key: event[key] for key in ("kind", "turn", "action", "result") if key in event}
                 for event in events]
        logger.write(kind="trial_result", events=audit,
                     selected=sorted(selected) if selected is not None else None)
        return selected, events


def run_pending(directory, budget, pending, records, api_key, client_type, load, run_task, cloud_error):
    """Execute trial tuples (round int, route str, target str) and return an exit code.

    directory (Path) holds JSON records. budget (float) caps total USD. pending
    (list of tuples) supplies order. records (dict[str, dict]) holds earlier trials
    by filename. api_key (str) authenticates client_type, a constructor accepting
    route, api_key and remaining USD. load is a zero-argument inventory loader.
    run_task accepts cards, a bool target and a chat callable, returning selected
    IDs and events. cloud_error identifies recoverable cloud failures.
    """
    cards, gold = load()
    consecutive_errors = 0
    for number, route, target in pending:
        remaining = budget - math.fsum(r["usd"] for r in records.values())
        if remaining <= 0:
            print("Total budget reached.")
            return 1
        name = trial_name(number, route, target)
        path = directory / name
        record = dict(status="running", round=number, route=route, target=target)
        client = client_type(route, api_key, remaining)
        try:
            save(path, record, exclusive=True)
        except FileExistsError:
            print(f"Trial already active or saved at {name}. Stopped.")
            return 1
        try:
            selected, events = log_attempt(directory, path, record, client, run_task,
                                            cards, target == "with", cloud_error)
            record.update(score(selected, gold[target], gold["neutral"]),
                          calls=client.calls,
                          usd=client.spent, status="complete")
            if events and events[-1]["kind"] == "timeout":
                record["timed_out"] = True
            try:
                updated = rescore(record, events, cards, gold, selected)
                json.dumps(updated, allow_nan=False)
                record = updated
            except Exception:
                record.update(distinct_seen=saw_distinct_software(events),
                              distinct_called=called_distinct_software(events), diagnostics_error=True)
            consecutive_errors = 0
        except cloud_error as error:
            if client.calls == 0 and str(error) == "Insufficient USD budget for OpenRouter request":
                path.unlink()
                print(f"Remaining budget cannot start trial {name}.", flush=True)
                return 1
            record.update(score(None, (), ()), distinct_seen=None, calls=client.calls,
                          usd=client.spent, status="error")
            consecutive_errors += 1
        except (Exception, KeyboardInterrupt):
            print(f"Trial interrupted at {name}. The running record was kept for charge reconciliation.")
            return 1
        save(path, record)
        records[name] = record
        print(f"{name} {record['status']} (USD {record['usd']:.8f})", flush=True)
        if consecutive_errors >= 3:
            print("Stopped after three consecutive cloud errors.", flush=True)
            return 1
    report(list(records.values()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
