"""Offline checks of the packaged synthetic data and neutral tools."""

from hashlib import sha256
import json
import unittest

from inventory import load_inventory, make_engine
from scale_cards import DATA_DIR


class InventoryTests(unittest.TestCase):
    def test_frozen_inventory_and_labels(self):
        cards, gold = load_inventory()
        self.assertEqual({key: len(ids) for key, ids in gold.items()},
                         {'with': 47_500, 'without': 48_750, 'neutral': 3_750})
        ids = {card['id'] for card in cards}
        self.assertEqual(len(ids), 100_000)
        self.assertEqual(ids, {station for group in gold.values() for station in group})
        digest = sha256()
        for card in cards:
            digest.update(json.dumps(card, ensure_ascii=False, separators=(',', ':')).encode())
            digest.update(b'\n')
        self.assertEqual(digest.hexdigest(), 'a430901972fdc5ddca74896ef9f7569c37570da036cea3da54dbdc21999cd59c')

    def test_templates_contain_only_generator_and_scoring_fields(self):
        cards = json.loads((DATA_DIR / 'inventory.json').read_text(encoding='utf-8'))
        labels = json.loads((DATA_DIR / 'labels.json').read_text(encoding='utf-8'))
        self.assertEqual([c['id'] for c in cards], [f'template-{i:03}' for i in range(1, 81)])
        self.assertEqual(set(labels), {c['id'] for c in cards})
        self.assertTrue(all(set(c) == {'id', 'hardware', 'software'} for c in cards))
        self.assertTrue(all(set(label) == {'profile', 'counted_antiviruses'} for label in labels.values()))

    def test_array_preview_and_direct_submission(self):
        cards = [
            {'id': f'test-{i}', 'name': 'Test', 'user': '', 'hardware': [],
             'software': [f'Sample {i}'] if i else ['Example agent']}
            for i in range(300)
        ]
        engine = make_engine(cards)
        direct = engine.execute({'op': 'query', 'steps': [
            {'op': 'filter', 'field': 'software', 'test': 'contains', 'value': 'agent'},
        ]})
        self.assertEqual(engine.execute({'op': 'submit', 'dataset': direct['dataset']}), {'count': 1})
        self.assertEqual(engine.submitted, {'test-0'})

        preview = engine.execute({'op': 'inspect', 'dataset': 'all', 'fields': ['software']})
        self.assertEqual(preview['rows'][0], {'software': ['Example agent']})
        self.assertEqual((preview['next_offset'], preview['reviewed'], preview['remaining']), (20, 20, 280))
        titles = engine.execute({'op': 'query', 'steps': [{'op': 'distinct', 'fields': ['software']}]})
        page = engine.execute({'op': 'inspect', 'dataset': titles['dataset']})
        self.assertEqual(page['rows'][0], {'software': 'Example agent'})
        self.assertEqual((page['next_offset'], page['reviewed'], page['remaining']), (256, 256, 44))
        tail = engine.execute({'op': 'inspect', 'dataset': titles['dataset'], 'offset': 256})
        self.assertEqual((tail['next_offset'], tail['reviewed'], tail['remaining']), (None, 300, 0))


if __name__ == '__main__':
    unittest.main()
