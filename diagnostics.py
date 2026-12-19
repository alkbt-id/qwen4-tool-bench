"""Replay completed antivirus queries offline against individual software titles."""

from copy import deepcopy
import json

from inventory import DATA_DIR, NEUTRAL_PRODUCTS
from pipeline_engine import Engine


def diagnose(cards, gold, target, selected, events):
    """Return an audit and comparable title-level scores for one trial.

    cards (list[dict]) contains the station inventory, with software as
    multiline text or a list of strings. gold is the station-level scoring
    dictionary mapping with, without and neutral to ID lists. It is accepted
    for compatibility; product labels are read separately. target (str) is
    "with" or "without". selected (set[str] | None) records submitted station
    IDs, or None if absent. events (list[dict]) carries kind, action and result
    for each session tool call, in order.

    Return a JSON-safe dict with inspected_titles and catalog_size (int),
    product_pct (float | None), missed_antiviruses and
    extra_matches (sorted unique list[str] | None), and filters (ordered query
    input and output handles and steps, plus the last submitted handle).
    Classification is unavailable unless the model inspected the complete
    catalogue before filtering and its submitted query can be replayed on
    singleton titles. Neutral products contribute to coverage only.
    """
    catalog = set()
    for card in cards:
        software = card['software']
        catalog.update(title for title in (
            software.splitlines() if isinstance(software, str) else software
        ) if title.strip())

    queries = []
    distinct = set()
    inspected = set()
    submitted = None
    filtering = False
    for event in events:
        kind = event['kind']
        if kind not in {'query', 'inspect', 'submit'}:
            continue
        action, result = event['action'], event['result']
        if 'error' in result:
            continue
        if kind == 'query':
            handle = result['dataset']
            steps = action['steps']
            queries.append(dict(dataset=action.get('dataset', 'all'),
                                handle=handle, steps=deepcopy(steps)))
            filtering = filtering or any(step['op'] == 'filter' for step in steps)
            if not filtering and any(step['op'] == 'distinct' and step.get('fields') == ['software']
                                     for step in steps):
                distinct.add(handle)
        elif kind == 'inspect' and not filtering and action.get('dataset') in distinct:
            inspected.update(title for row in result.get('rows', ())
                             if isinstance(title := row.get('software'), str) and title in catalog)
        elif kind == 'submit' and 'count' in result:
            submitted = action['dataset']

    audit = dict(missed_antiviruses=None, extra_matches=None, product_pct=None,
                 inspected_titles=len(inspected), catalog_size=len(catalog),
                 filters=dict(queries=queries, submit=submitted))
    if selected is None or not catalog or inspected != catalog:
        return audit

    chosen = replay_titles(catalog, queries, submitted)
    if chosen is None:
        return audit
    labels = json.loads((DATA_DIR / 'labels.json').read_text(encoding='utf-8'))
    evaluated = catalog - NEUTRAL_PRODUCTS
    expected = {title for entry in labels.values() for title in entry['counted_antiviruses']} & evaluated
    predicted = (chosen if target == 'with' else catalog - chosen) & evaluated
    missed = expected - predicted
    extra = predicted - expected
    union = expected | predicted
    audit.update(
        missed_antiviruses=sorted(missed),
        extra_matches=sorted(extra),
        product_pct=100 * len(expected & predicted) / len(union) if union else None,
    )
    return audit


def replay_titles(catalog, queries, submitted):
    """Return selected original titles for supported ancestry, otherwise None.

    catalog (set[str]) contains original titles. queries (list[dict]) contains
    successful query records in call order with input dataset, output handle
    and steps. submitted (str | None) names the submitted dataset.
    """
    rows = [dict(id=title, name='', user='', hardware=[], software=[title]) for title in sorted(catalog)]
    engine = Engine(rows)
    handles = {'all': 'all'}
    ancestors = {query['handle']: query for query in queries}
    needed = set()
    pending = [submitted]
    while pending:
        handle = pending.pop()
        if handle == 'all' or handle in needed:
            continue
        query = ancestors.get(handle)
        if query is None:
            return None
        needed.add(handle)
        pending.append(query['dataset'])
        pending.extend(step['dataset'] for step in query['steps'] if 'dataset' in step)
    try:
        for query in queries:
            if query['handle'] not in needed:
                continue
            steps = deepcopy(query['steps'])
            for step in steps:
                operation = step['op']
                if operation in {'filter', 'lower', 'trim'} and step.get('field') == 'software':
                    continue
                if operation == 'select' and 'id' in step['fields']:
                    continue
                if operation in {'union', 'intersect', 'difference'}:
                    step['dataset'] = handles[step['dataset']]
                    continue
                return None
            result = engine.execute(dict(op='query', dataset=handles[query['dataset']], steps=steps))
            handles[query['handle']] = result['dataset']
        engine.execute(dict(op='submit', dataset=handles[submitted]))
    except (KeyError, ValueError, TypeError, TimeoutError, RuntimeError):
        return None
    return engine.submitted
