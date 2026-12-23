"""Verify the local minimal antivirus results against their trial journals."""

import argparse
import json
import math
from pathlib import Path

from benchmark import TARGETS, score, trial_name
from inventory import load_inventory


RUNS = Path(__file__).resolve().parent / "runs" / "minimal-av"
PRODUCT_LIMIT = 5


def read_terminal(log_path):
    """Read one trial's journal at log_path (Path).

    Return its terminal event dict, or None for an unfinished attempt. A
    later trial_start resets the current attempt in an append-only journal.
    """
    terminal = None
    with log_path.open(encoding="utf-8") as journal:
        for line in journal:
            entry = json.loads(line)
            kind = entry["kind"]
            if kind == "trial_start":
                terminal = None
            elif kind in {"trial_result", "trial_error"}:
                terminal = entry
    return terminal


def print_products(diagnostics):
    """Print up to five names per category from the saved diagnostics dict."""
    for field, label in (("missed_antiviruses", "Missed products"),
                         ("extra_matches", "Extra products")):
        names = diagnostics.get(field)
        if names is not None:
            shown = ", ".join(json.dumps(name, ensure_ascii=False) for name in names[:PRODUCT_LIMIT])
            remaining = len(names) - PRODUCT_LIMIT
            suffix = f" (+{remaining} more)" if remaining > 0 else ""
            print(f"  {label}: {shown or 'none'}{suffix}")


def audit(root):
    """Print results for attempt JSON files in route folders under root (Path).

    Return 0 if all saved trials were verified, 1 if an artifact is missing
    or inconsistent or there are no trials. Provider errors are listed apart
    from model scores and do not invalidate the audit when documented.
    """
    paths = sorted(path for target in TARGETS for path in root.glob(f"*/*-{target}.json")
                   if path.name.partition("-")[0].isdigit())
    if not paths:
        print(f"No antivirus trial records found under {root}")
        return 1

    _, gold = load_inventory()
    issues = []
    technical = []
    costs = []
    total_calls = 0
    missing_costs = 0
    missing_calls = 0
    for path in paths:
        label = path.relative_to(root)
        calls = usd = None
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            number, route, target = record["round"], record["route"], record["target"]
            if (type(number) is not int or number < 1 or route != path.parent.name
                    or target not in TARGETS or path.name != trial_name(number, route, target)):
                raise ValueError("Trial filename or metadata does not match the route directory")
            status = record["status"]
            calls, usd = record.get("calls"), record.get("usd")
            try:
                terminal = read_terminal(path.parent / "logs" / path.with_suffix(".jsonl").name)
            except (OSError, ValueError, KeyError, TypeError) as error:
                issues.append(f"{label} journal unavailable ({type(error).__name__})")
                terminal = None
            if terminal and calls is None and terminal["kind"] == "trial_error":
                calls = terminal.get("calls")
            if type(calls) is int and calls >= 0:
                total_calls += calls
            else:
                calls = None
            if type(usd) in (int, float) and math.isfinite(usd) and usd >= 0:
                costs.append(usd)
            else:
                usd = None
            cost = "-" if usd is None else f"{usd:.8f}"
            usage = f"calls={calls if calls is not None else '-'} USD={cost}"

            if status != "complete":
                category = (terminal["category"] if terminal and terminal["kind"] == "trial_error"
                            else "no trial_error event")
                technical.append(f"{label} {status} ({category}) {usage}")
                if (status != "error" or category == "no trial_error event"
                        or calls is None or usd is None or calls != terminal.get("calls")):
                    issues.append(f"{label} technical error or interrupted trial requires reconciliation")
                continue
            if not terminal or terminal["kind"] != "trial_result":
                print(f"{label} TP=- FP=- FN=- saved score=unverified {usage}")
                issues.append(f"{label} completed record has no trial_result event")
                continue
            selected = terminal["selected"]
            if selected is not None and (not isinstance(selected, list) or
                                         not all(isinstance(station, str) for station in selected)):
                raise ValueError("trial_result.selected must be a list of strings or null")
            calculated = score(selected, gold[target], gold["neutral"])
            matches = all(key in record and record[key] == value for key, value in calculated.items())
            counts = " ".join(f"{key.upper()}={calculated[key] if calculated[key] is not None else '-'}"
                              for key in ("tp", "fp", "fn"))
            print(f"{label} {counts} saved score={'matches' if matches else 'differs'} {usage}")
            print_products(record.get("diagnostics") or {})
            if not matches:
                issues.append(f"{label} saved score differs from the journal and reference inventory")
            if calls is None or usd is None:
                issues.append(f"{label} incomplete usage in saved record")
            if record.get("diagnostics_error"):
                technical.append(f"{label} saved product diagnostics failed")
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            issues.append(f"{label} {error}")
        finally:
            missing_costs += usd is None
            missing_calls += calls is None
    print(f"Recorded totals: calls={total_calls} USD={math.fsum(costs):.8f} "
          f"({missing_calls} unknown call counts, {missing_costs} unknown costs)")
    if technical:
        print("Technical errors")
        print("\n".join(f"  {message}" for message in technical))
    if issues:
        print("Audit issues")
        print("\n".join(f"  {message}" for message in issues))
    return int(bool(issues))


def main(argv=None):
    """Parse argv (list[str] | None), excluding the script name, and return an int exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    return audit(RUNS)


if __name__ == "__main__":
    raise SystemExit(main())
