"""Exercise the public benchmark session with offline fake chat responses."""

import json
from unittest import TestCase, main
from unittest.mock import Mock, patch

import session


CARDS = [dict(id='station', name='Test PC', user='Test User', hardware=[], software=['Test App'])]


def native(call_id, name, **arguments):
    """Return a native call dict for ID and name (strings) and JSON argument fields."""
    return dict(id=call_id, type='function', function=dict(name=name,
                arguments=json.dumps(arguments)))


def assistant(*calls):
    """Return a fake assistant message dict from an ordered sequence of call dicts."""
    return dict(role='assistant', content=None, tool_calls=list(calls), reasoning='hidden')


class SessionTests(TestCase):
    def test_direct_submit_and_exact_first_request(self):
        chat = Mock(return_value=assistant(native('one', 'submit', dataset='all')))
        selected, events = session.run_task(CARDS, False, chat)
        self.assertEqual(selected, {'station'})
        self.assertEqual(events, [dict(kind='submit', turn=1, action={'dataset': 'all'},
                                       result={'count': 1})])
        protocol = json.loads(session.PROTOCOL.read_text())
        chat.assert_called_once_with(
            [dict(role='system', content=protocol['system']),
             dict(role='user', content=protocol['questions'][0])], protocol['tools'],
        )

    def test_native_batch_and_technical_failure_then_submit(self):
        chat = Mock(side_effect=[
            assistant(native('bad', 'query', dataset='all',
                             steps=[dict(op='distinct', field='software')]),
                      native('good', 'inspect', dataset='all')),
            assistant(native('submit', 'submit', dataset='all')),
        ])
        selected, events = session.run_task(CARDS, True, chat)
        self.assertEqual(selected, {'station'})
        self.assertEqual([(e['kind'], e['turn']) for e in events],
                         [('query', 1), ('inspect', 1), ('submit', 2)])
        self.assertIn('Missing: fields', events[0]['result']['error'])
        history = chat.call_args.args[0]
        self.assertNotIn('reasoning', history[2])
        self.assertEqual([m['tool_call_id'] for m in history[-2:]], ['bad', 'good'])
        self.assertEqual(json.loads(history[-2]['content']), events[0]['result'])

    def test_three_identical_calls_stop_and_changed_action_resets(self):
        all_rows = assistant(native('inspect', 'inspect', dataset='all'))
        projected = assistant(native('project', 'inspect', dataset='all', fields=['software']))
        chat = Mock(side_effect=[all_rows, all_rows, projected, all_rows, all_rows, all_rows])
        selected, events = session.run_task(CARDS, True, chat)
        self.assertIsNone(selected)
        self.assertEqual(len(events), 6)
        self.assertEqual(chat.call_count, 6)

    def test_calls_and_turns_are_limited(self):
        consult = assistant(native('one', 'inspect', dataset='all'),
                            native('two', 'submit', dataset='all'))
        with patch.object(session, 'MAX_CALLS', 1):
            selected, events = session.run_task(CARDS, False, Mock(return_value=consult))
        self.assertIsNone(selected)
        self.assertEqual(len(events), 1)
        no_call = Mock(return_value=assistant())
        with patch.object(session, 'MAX_TURNS', 2):
            selected, events = session.run_task(CARDS, False, no_call)
        self.assertIsNone(selected)
        self.assertEqual([e['turn'] for e in events], [1, 2])
        self.assertEqual(no_call.call_count, 2)


if __name__ == '__main__':
    main()
