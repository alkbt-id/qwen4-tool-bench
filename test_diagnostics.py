"""Offline tests for software catalogue classification."""

import json
import unittest

from diagnostics import diagnose
from inventory import load_inventory


CARDS = [dict(software=['ESET NOD32 Antivirus', '360 Total Security', 'Mozilla Firefox',
                        'Avast Cleanup', 'Sophos Endpoint Agent'])]
TITLES = CARDS[0]['software']


def trace(titles=TITLES, *, value=r'avast|kaspersky', negate=False):
    """Return a native trace discovering titles and submitting a filtered dataset.

    titles (list[str]) are the inspected distinct software names. value (str)
    is a regex pattern. negate (bool) inverts the final software filter.
    """
    steps = [
        dict(op='filter', field='software', test='matches', value=value, negate=negate),
        dict(op='select', fields=['id', 'name', 'user', 'hardware', 'software']),
    ]
    return [
        dict(kind='query', action={'steps': [dict(op='distinct', fields=['software'])]},
             result={'dataset': 'd1'}),
        dict(kind='inspect', action={'dataset': 'd1'}, result={'rows': [
            {'software': title} for title in titles
        ]}),
        dict(kind='query', action={'steps': steps}, result={'dataset': 'd2'}),
        dict(kind='submit', action={'dataset': 'd2'}, result={'count': 1}),
    ]


class DiagnosticsTest(unittest.TestCase):
    def test_positive_and_inverse_attribution(self):
        for target, negate in [('with', False), ('without', True)]:
            with self.subTest(target=target):
                audit = diagnose(CARDS, {}, target, {'retained'}, trace(negate=negate))
                self.assertEqual(audit['missed_antiviruses'],
                                 ['360 Total Security', 'ESET NOD32 Antivirus'])
                self.assertEqual(audit['extra_matches'], ['Avast Cleanup'])
                self.assertEqual(audit['product_pct'], 0)
                self.assertEqual(audit['filters']['submit'], 'd2')
                self.assertNotIn('Mozilla Firefox', json.dumps(audit))

    def test_coverage_is_required(self):
        events = trace(TITLES[:-1])
        audit = diagnose(CARDS, {}, 'with', {'retained'}, events)
        self.assertEqual(audit['inspected_titles'], 4)
        self.assertEqual(audit['catalog_size'], 5)
        self.assertIsNone(audit['product_pct'])
        self.assertIsNone(audit['extra_matches'])

    def test_inspection_after_filter_does_not_count(self):
        events = trace()
        events[1], events[2] = events[2], events[1]
        audit = diagnose(CARDS, {}, 'with', {'retained'}, events)
        self.assertEqual(audit['inspected_titles'], 0)
        self.assertIsNone(audit['product_pct'])

    def test_set_difference_with_renumbered_handles(self):
        events = trace()
        events.insert(-1, dict(kind='query',
                               action={'steps': [dict(op='difference', dataset='d2')]},
                               result={'dataset': 'd3'}))
        events[-1]['action']['dataset'] = 'd3'
        audit = diagnose(CARDS, {}, 'without', {'retained'}, events)
        self.assertEqual(audit['extra_matches'], ['Avast Cleanup'])

    def test_unsupported_filter_field_returns_no_score(self):
        events = trace()
        events[2]['action']['steps'][0]['field'] = 'name'
        audit = diagnose(CARDS, {}, 'with', {'retained'}, events)
        self.assertIsNone(audit['product_pct'])
        self.assertEqual(audit['inspected_titles'], 5)

    def test_int4_pilot_regex_on_packaged_catalogue(self):
        cards, gold = load_inventory()
        titles = sorted({title for card in cards for title in card['software'].splitlines()})
        events = trace(
            titles,
            value='(?i)(antivirus|anti-malware|security space|endpoint security|endpoint protection|total security)',
            negate=True,
        )
        audit = diagnose(cards, gold, 'without', {'retained'}, events)
        self.assertEqual(audit['inspected_titles'], 117)
        self.assertEqual(audit['missed_antiviruses'], ['Malwarebytes Premium', 'Антивирус Касперского'])
        self.assertEqual(audit['extra_matches'], [])
        self.assertAlmostEqual(audit['product_pct'], 100 * 17 / 19)


if __name__ == '__main__':
    unittest.main()
