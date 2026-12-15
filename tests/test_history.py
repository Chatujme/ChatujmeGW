"""IRCv3 CHATHISTORY requests using an isolated room message feed."""

import json
import re
import unittest
from unittest import mock

from chatujmegw import history

from .helpers import add_channel, make_logged_inst, sent


def message(identifier, kind=0, text=None):
    return {'id': str(identifier), 'typ': kind, 'cas': 1704067200 + identifier,
            'nick': 'Guest', 'zprava': text or f'message-{identifier}'}


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.sess = make_logged_inst("Tester")
        self.sess.enabled_caps = {'draft/chathistory', 'batch', 'server-time', 'message-tags'}
        self.room = add_channel(self.sess, 15)
        self.room.last_id = 105
        self.sess.api.get_messages = mock.Mock()
        self.use([message(i) for i in range(1, 7)])

    def use(self, rows):
        self.sess.api.get_messages.return_value = json.dumps({'mess': rows})

    def request(self, args):
        self.sess.socket.sent = b''
        line = f'CHATHISTORY {args}'
        history.command(self.sess, line.split(' '), line)
        return sent(self.sess).splitlines()

    def test_latest_uses_fresh_public_history_without_touching_live_cursor(self):
        self.use([message(1), message(2, 1, 'direct'), message(3, 2, 'system'),
                  message(4, 3, 'wall'), message(5, 0, "<span style='background:#eded1a'>hello</span>"),
                  message(6, 10, 'waves')])
        initial_room = vars(self.room).copy()
        lines = self.request('LATEST #15 * 20')
        self.sess.api.get_messages.assert_called_once_with(15, 0)
        self.assertEqual(vars(self.room), initial_room)
        self.assertEqual(len(lines), 5)
        token = re.search(r'BATCH \+([a-z0-9-]+) chathistory #15$', lines[0])[1]
        self.assertTrue(lines[0].startswith('@draft/chathistory-end '))
        for item in lines[1:-1]:
            self.assertTrue(item.startswith(f'@batch={token};'))
        self.assertIn('time=2024-01-01T00:00:01.000Z', lines[1])
        self.assertIn('msgid=chatujme-15-1 ', lines[1])
        self.assertTrue(lines[2].endswith('PRIVMSG #15 :hello'))
        self.assertTrue(lines[3].endswith('PRIVMSG #15 :\x01ACTION waves\x01'))
        self.assertEqual(lines[-1], f':{self.sess.server_name} BATCH -{token}')

    def test_order_and_exclusive_bounds_for_both_paging_directions(self):
        start = 'msgid=chatujme-15-2'
        stop = 'timestamp=2024-01-01T00:00:06.000Z'
        for request, wanted in [
                ('LATEST #15 * 2', [5, 6]), (f'LATEST #15 {start} 2', [5, 6]),
                (f'AFTER #15 {start} 2', [3, 4]), (f'BEFORE #15 {stop} 2', [4, 5]),
                (f'BETWEEN #15 {start} {stop} 2', [3, 4]),
                (f'BETWEEN #15 {stop} {start} 2', [4, 5]),
                (f'AROUND #15 {start} 3', [1, 2, 3]),
                ('AFTER #15 msgid=chatujme-15-2.2 1', [3])]:
            with self.subTest(request=request):
                lines = self.request(request)
                self.assertEqual([int(line.rsplit('-', 1)[1]) for line in lines[1:-1]], wanted)
                self.assertNotIn('chathistory-end', lines[0])

    def test_timestamp_boundary_at_shared_second(self):
        self.use([message(1), dict(message(2), cas=1704067201), message(3)])
        lines = self.request("AFTER #15 timestamp=2024-01-01T00:00:01.000Z 10")
        self.assertEqual(len(lines), 3)
        self.assertIn("message-3", lines[1])
        lines = self.request("BEFORE #15 timestamp=2024-01-01T00:00:01.500Z 10")
        self.assertEqual(len(lines), 4)

    def test_upper_limit(self):
        self.use([message(i) for i in range(1, 41)])
        lines = self.request('LATEST #15 * 100')
        self.assertEqual(len(lines), 32)
        self.assertIn('message-11', lines[1])
        self.assertIn('message-40', lines[-2])

    def test_only_negotiated_tags_and_empty_batches(self):
        self.sess.enabled_caps = {'draft/chathistory', 'batch'}
        lines = self.request("LATEST #15 * 1")
        self.assertRegex(lines[1], r'^@batch=\w+ :Guest!')
        self.sess.enabled_caps.remove('batch')
        lines = self.request("LATEST #15 * 1")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith(":Guest!"))
        self.sess.enabled_caps.add('batch')
        self.use([message(1, 1), message(2, 2), {'typ': 0}])
        lines = self.request("LATEST #15 * 1")
        self.assertEqual(len(lines), 2)
        self.assertIn(' BATCH +', lines[0])
        self.assertIn(' BATCH -', lines[1])

    def test_targets_use_cached_times_only(self):
        self.room.latest_time = 1704067201
        add_channel(self.sess, 16).latest_time = 1704067203
        add_channel(self.sess, 17).latest_time = 1704067205
        add_channel(self.sess, 18).latest_time = None
        lines = self.request('TARGETS timestamp=2024-01-01T00:00:05.000Z timestamp=2024-01-01T00:00:00.000Z 1')
        self.assertIn(' draft/chathistory-targets', lines[0])
        self.assertEqual(len(lines), 3)
        self.assertIn(' CHATHISTORY TARGETS #16 2024-01-01T00:00:03.000Z', lines[1])
        self.sess.api.get_messages.assert_not_called()

    def test_unavailable_or_invalid_requests_do_not_poll(self):
        for req in ('LATEST #16 * 2', 'LATEST Guest * 2'):
            self.assertIn("INVALID_TARGET", self.request(req)[0])
        for req in ('', 'UNKNOWN', 'LATEST #15 * -2', 'LATEST #15 * 0', 'AFTER #15 * 10',
                    'AFTER #15 msgid=chatujme-42-5 10', 'BEFORE #15 timestamp=bad 10',
                    'BETWEEN #15 * 10', 'TARGETS x y 1'):
            self.assertIn("INVALID_PARAMS", self.request(req)[0])
        self.sess.enabled_caps.clear()
        self.assertIn(' 421 ', self.request('LATEST #15 * 2')[0])
        self.sess.user.login = False
        self.assertIn(' 451 ', self.request('LATEST #15 * 2')[0])
        self.sess.api.get_messages.assert_not_called()

    def test_backend_error_is_not_an_empty_success(self):
        for payload in ('{}', '{"code":403}', 'invalid', '{"mess":null}'):
            with self.subTest(payload=payload):
                self.sess.api.get_messages.return_value = payload
                lines = self.request("LATEST #15 * 1")
                self.assertEqual(len(lines), 1)
                self.assertIn("FAIL CHATHISTORY MESSAGE_ERROR LATEST #15", lines[0])

    def test_room_left_while_retrieving(self):
        def leave(*args):
            self.sess.channels.remove(self.room)
            return json.dumps({'mess': [message(1)]})

        self.sess.api.get_messages.side_effect = leave
        self.assertIn("INVALID_TARGET", self.request("LATEST #15 * 10")[0])
