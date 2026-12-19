"""Load the local synthetic inventory and build an isolated tool session."""

import json

from pipeline_engine import Engine
from scale_cards import DATA_DIR, build


NEUTRAL_PRODUCTS = frozenset({
    'Sophos Endpoint Agent',
    'Symantec Endpoint Protection Manager',
})


def load_inventory():
    """Load the packaged templates without parameters.

    Return (cards, gold). cards is an ordered list of synthetic workstation
    dicts with string id, name, and user, hardware as a list of strings and
    software as newline-delimited text. gold maps with, without and neutral
    to lists of synthetic IDs in card order. A template with any decisive
    antivirus is positive even if it also has a neutral product.
    """
    cards, sources = build()
    labels = json.loads((DATA_DIR / 'labels.json').read_text(encoding='utf-8'))
    by_template = {}
    for template, label in labels.items():
        products = set(label['counted_antiviruses'])
        by_template[template] = (
            'with' if products - NEUTRAL_PRODUCTS else 'neutral' if products else 'without'
        )
    gold = {'with': [], 'without': [], 'neutral': []}
    for card in cards:
        station = card['id']
        gold[by_template[sources[station]]].append(station)
    return cards, gold


def make_engine(cards):
    """Return a new Engine over cards, an ordered list of workstation dictionaries.

    Each card contains string id, name and user, hardware as a list of strings,
    and software as newline-delimited text or a list of strings. The returned
    engine accepts tool action dictionaries via execute(action), tracks paged
    inspection progress, and exposes submitted as a set of IDs or None.
    """
    return Engine(cards, inspect_progress=True, compact_pages=True)
