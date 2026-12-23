"""Run the frozen direct native-tool protocol, independent of the chat transport."""

from copy import deepcopy
import json
from pathlib import Path
import os
import signal
from threading import Timer
from time import monotonic


MAX_TURNS = 24
MAX_CALLS = 64
PROTOCOL = Path(__file__).with_name('protocol.json')
TOOLS = ('query', 'inspect', 'submit')
TRIAL_DEADLINE_SECONDS = None


class _TrialDeadline(BaseException):
    """Interrupt the trial through engine and transport exception handlers."""


def run_task(cards, target, chat):
    """Run one inventory question and return (selected, events).

    cards (list[dict]) is the ordered inventory of station records accepted by
    inventory.make_engine. Each record describes one station.
    target (bool) selects the with-antivirus question when true and the
    without-antivirus question otherwise.
    chat (callable) takes (messages, tools), two lists of OpenAI-compatible
    dictionaries, and returns one assistant message dict with native tool calls.

    selected is a set of station ID strings, possibly empty for a submitted
    empty selection, or None if nothing was submitted. events is a list of
    dictionaries in call order. Each event carries kind, turn (one-based), an
    action dictionary, and a result dictionary. Reasoning is not recorded.
    """
    from inventory import make_engine

    seconds = TRIAL_DEADLINE_SECONDS
    events = []
    if seconds is None:
        return _run_task(make_engine(cards), target, chat, events)

    deadline = monotonic() + seconds
    active = True
    engine = None

    def handle_deadline(_signum, _frame):
        nonlocal active
        if active and monotonic() >= deadline:
            active = False
            raise _TrialDeadline

    previous = signal.signal(signal.SIGUSR1, handle_deadline)
    timer = Timer(seconds, os.kill, args=(os.getpid(), signal.SIGUSR1))
    try:
        try:
            timer.start()
            engine = make_engine(cards)
            return _run_task(engine, target, chat, events, deadline)
        finally:
            active = False
    except _TrialDeadline:
        if (engine is not None and engine.submitted is not None and events
                and events[-1]['kind'] == 'submit' and not events[-1]['result'].get('error')):
            return set(engine.submitted), events
        turn = events[-1]['turn'] if events else 1
        events.append(dict(kind='timeout', turn=turn, action={},
                           result={'seconds': seconds}))
        return None, events
    finally:
        timer.cancel()
        if timer.ident is not None:
            timer.join()
        signal.signal(signal.SIGUSR1, previous)


def _run_task(engine, target, chat, events, deadline=None):
    """Run a boolean question target with the query engine and chat callback.

    engine is the inventory query engine, chat accepts message and tool lists,
    and events is the mutable list of call event dictionaries. deadline is an
    optional monotonic timestamp in seconds. Return selected IDs or None
    together with that event list.
    """
    protocol = json.loads(PROTOCOL.read_text(encoding='utf-8'))
    messages = [
        dict(role='system', content=protocol['system']),
        dict(role='user', content=protocol['questions'][int(target)]),
    ]
    calls_used = 0
    previous = None
    repeated = 0
    for turn in range(1, MAX_TURNS + 1):
        assistant = chat(deepcopy(messages), deepcopy(protocol['tools']))
        if deadline is not None and monotonic() >= deadline:
            raise _TrialDeadline
        calls = assistant.get('tool_calls') or []
        if not calls:
            events.append(dict(kind='failure', turn=turn, action={},
                               result={'error': 'Use a native tool call.'}))
            messages.append(dict(role='user', content='Use a native tool call.'))
            continue
        if not isinstance(calls, list) or any(not isinstance(call, dict) for call in calls):
            events.append(dict(kind='failure', turn=turn, action={},
                               result={'error': 'Malformed native tool call list.'}))
            return None, events
        ids = [call.get('id') for call in calls]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            events.append(dict(kind='failure', turn=turn, action={},
                               result={'error': 'Missing or duplicate tool call ID.'}))
            return None, events

        native_calls = []
        for call in calls:
            function = call.get('function')
            if not isinstance(function, dict):
                function = {}
            native_calls.append(dict(id=call['id'], type='function', function=dict(
                name=function.get('name'), arguments=function.get('arguments', ''),
            )))
        messages.append(dict(role='assistant', content=assistant.get('content'), tool_calls=native_calls))

        for call in native_calls:
            if calls_used == MAX_CALLS:
                return None, events
            calls_used += 1
            name = call['function']['name']
            action = {}
            engine_action = None
            try:
                args = json.loads(call['function']['arguments'])
                if not isinstance(args, dict) or 'op' in args:
                    raise ValueError('Expected a JSON argument object without an op key.')
                action = args
                if name not in TOOLS:
                    raise ValueError('Unknown tool. Available tools are query, inspect, and submit.')
                engine_action = dict(action, op=name)
                result = engine.execute(engine_action)
            except (ValueError, KeyError, TypeError, TimeoutError) as exc:
                result = (engine.error_result(engine_action, exc) if engine_action is not None
                          else {'error': str(exc) or 'Invalid tool call.'})
            if deadline is not None and monotonic() >= deadline:
                raise _TrialDeadline
            kind = name if name in TOOLS else 'failure'
            events.append(dict(kind=kind, turn=turn, action=action, result=result))
            if engine.submitted is not None:
                return set(engine.submitted), events

            current = (kind, action) if kind in ('query', 'inspect') else None
            repeated = repeated + 1 if current is not None and previous == current else 1
            previous = current
            if current is not None and repeated == 3:
                return None, events

            messages.append(dict(role='tool', tool_call_id=call['id'],
                                 content=json.dumps(result, ensure_ascii=False)))
        if calls_used == MAX_CALLS:
            return None, events
    return None, events
