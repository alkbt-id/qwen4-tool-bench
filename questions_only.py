"""Run the antivirus benchmark without an initial system message."""

import argparse
from pathlib import Path
import sys

import minimal_av
import session


def main(argv=None):
    """Run CLI argument tokens, returning an integer benchmark exit code.

    argv (list[str] | None) contains tokens in command-line order, excluding
    the script name. None reads the tokens from the current process.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__, add_help=False, allow_abbrev=False)
    parser.add_argument("--out", type=Path, action="append", required=True)
    parser.add_argument("--routes", nargs="+", action="append", required=True)
    if "-h" in args or "--help" in args:
        return minimal_av.main(["--help"])
    for arg in args:
        option = arg.partition("=")[0]
        if option.startswith("--") and any(
            name.startswith(option) and name != option for name in ("--out", "--routes")
        ):
            parser.error("--out and --routes must be spelled in full")
    required, _ = parser.parse_known_args(args)
    if len(required.routes) != 1 or len(required.routes[0]) != 1:
        parser.error("--routes must explicitly name exactly one route")
    route, = required.routes[0]
    root = minimal_av.HERE / "runs" / "questions-only"
    if (len(required.out) != 1 or Path(route).name != route or route in {".", ".."}
            or required.out[0].resolve() != root / route):
        parser.error("--out must explicitly identify runs/questions-only/<route>")

    run_task = session.run_task

    def run_without_system(cards, target, chat):
        """Run inventory cards and a boolean question target via the given chat callback.

        cards (list[dict]) holds one ordered station record per element.
        target (bool) is true for stations with antivirus, false for those without.
        chat (callable) receives ordered message dicts and tool schema dicts,
        returning one assistant message dict.
        Return (selected, events): a set of station ID strings or None, and
        a list of event dictionaries in tool-call order.
        """
        def chat_without_system(messages, tools):
            """Return chat's assistant dict after omitting the initial system message.

            messages (list[dict]) is the ordered conversation.
            tools (list[dict]) contains the native tool schemas in declaration order.
            """
            if messages and messages[0]["role"] == "system":
                messages = messages[1:]
            return chat(messages, tools)

        return run_task(cards, target, chat_without_system)

    session.run_task = run_without_system
    try:
        return minimal_av.main(args)
    finally:
        session.run_task = run_task


if __name__ == "__main__":
    raise SystemExit(main())
