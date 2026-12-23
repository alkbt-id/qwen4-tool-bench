"""Run the antivirus benchmark with a minimal system message."""

import json
import os
from pathlib import Path
import sys

import benchmark
import cloud
import session


HERE = Path(__file__).resolve().parent


def fallback_api_key():
    """Return the OPEN_ROUTER_API_KEY string from the parent .env, or None."""
    try:
        lines = (HERE.parent / ".env").read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    for line in lines:
        name, separator, value = line.strip().removeprefix("export ").partition("=")
        if separator and name.strip() == "OPEN_ROUTER_API_KEY":
            value = value.strip()
            if len(value) >= 2 and value[0] in {"'", '"'} and value[-1] == value[0]:
                return value[1:-1]
            return value
    return None


def main(argv=None):
    """Run benchmark CLI arguments and return its integer exit code.

    argv (list[str] | None) contains argument tokens in command-line order,
    excluding the script name. None reads the tokens from the current process.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    if not any(arg == "--out" or arg.startswith("--out=") for arg in args):
        args = ["--out", str(HERE / "runs" / "minimal-av"), *args]

    routes = json.loads((HERE / "routes.json").read_text(encoding="utf-8"))
    previous_cloud_routes = cloud.EXTRA_ROUTES
    previous_routes = benchmark.ROUTES
    previous_protocol = session.PROTOCOL
    previous_deadline = session.TRIAL_DEADLINE_SECONDS
    previous_key = os.environ.get("OPENROUTER_API_KEY")
    key = fallback_api_key() if "--live" in args and not previous_key else None

    try:
        cloud.EXTRA_ROUTES = {**previous_cloud_routes, **routes}
        benchmark.ROUTES = (*benchmark.DEFAULT_ROUTES, *cloud.EXTRA_ROUTES)
        session.PROTOCOL = HERE / "minimal_protocol.json"
        session.TRIAL_DEADLINE_SECONDS = 300
        if key:
            os.environ["OPENROUTER_API_KEY"] = key
        return benchmark.main(args)
    finally:
        session.PROTOCOL = previous_protocol
        session.TRIAL_DEADLINE_SECONDS = previous_deadline
        benchmark.ROUTES = previous_routes
        cloud.EXTRA_ROUTES = previous_cloud_routes
        if key:
            if previous_key is None:
                os.environ.pop("OPENROUTER_API_KEY", None)
            else:
                os.environ["OPENROUTER_API_KEY"] = previous_key


if __name__ == "__main__":
    raise SystemExit(main())
