"""Room entry, message cursors, membership and confirmed moderator events."""

import json
import unittest
from unittest import mock

from chatujmegw import config, state
from chatujmegw.api import ChatujmeAPI
from chatujmegw.poller import MessagePoller
from .helpers import add_channel, make_logged_inst, sent


def public(identifier):
    return {'id': identifier, 'typ': 0, 'nick': 'Member', 'zprava': f'text-{identifier}', 'cas': 1800000000 + identifier}


class TestRoomFlow(unittest.TestCase):
    def setUp(self):
        self.s = make_logged_inst('DemoUser')
        self.api = self.s.api = mock.Mock(spec=ChatujmeAPI)
        self.api.join.return_value = {'code': 200, 'id': 15, 'nazev': 'Demo', 'topic': 'Welcome'}
        self.api.get_users.return_value = '[{"nick": "Member", "sex": "boys"}]'
        self.api.get_messages.return_value = '{"mess":[]}'
        registry = mock.patch.dict(state.active_connections, clear=True)
        registry.start()
        self.addCleanup(registry.stop)

    def poll(self):
        poller = MessagePoller(self.s)
        with mock.patch('time.sleep', side_effect=lambda _: setattr(poller, 'running', False)):
            poller.run()

    def test_join_starts_cursor_before_confirmation_and_does_not_skip_first_live_post(self):
        def initial(*args):
            self.assertNotIn(" JOIN ", sent(self.s))
            return json.dumps({'mess': [public(3), public(1)]})
        self.api.get_messages.side_effect = initial
        self.s.feed("JOIN #15\r\nWHOIS Member\r\n")
        self.assertIn(" 311 DemoUser Member ", sent(self.s))
        self.assertIn(" JOIN #15", sent(self.s))
        self.api.get_messages.side_effect = None
        self.api.get_messages.return_value = json.dumps({'mess': [public(5), public(3), public(4)]})
        self.poll()
        self.poll()
        self.assertEqual(self.api.get_messages.call_args_list, [mock.call(15, 0), mock.call(15, 3), mock.call(15, 5)])
        self.assertEqual(sent(self.s).count(' 366 '), 1)
        self.assertEqual([x.split(' :')[-1] for x in sent(self.s).splitlines() if ' PRIVMSG ' in x],
                         ['text-4', 'text-5'])

    def test_snapshot_failure_does_not_replay_history_as_live_messages(self):
        self.api.get_messages.side_effect = ['{"code":500}', json.dumps({'mess': [public(1)]})]
        self.s.feed("JOIN #15\r\n")
        self.assertFalse(self.s.channels)
        self.assertEqual([line.split()[1] for line in sent(self.s).splitlines()], ["400"])
        self.api.part.assert_called_once_with(15)
        self.s.feed("JOIN #15\r\n")
        self.assertEqual(self.s.channels[0].last_id, 1)
        self.assertNotIn('text-1', sent(self.s))

    def test_all_members_arrive_in_join_and_names(self):
        names = ['DemoUser'] + [f'Member{i:04}' for i in range(1, 100)]
        self.api.get_users.return_value = json.dumps([
            dict(nick=nick, sex="girls", isHalfOP=(i == 1)) for i, nick in enumerate(names)])
        self.s.enabled_caps.add('multi-prefix')
        for cmd in ('JOIN', 'NAMES'):
            self.s.socket.sent = b''
            self.s.feed(f"{cmd} #15\r\n")
            lines = sent(self.s).splitlines()
            replies = [line.partition(' :')[2] for line in lines if ' 353 ' in line]
            self.assertTrue(all(len(line.encode()) + 2 <= config.MAX_LINE_LENGTH for line in lines))
            self.assertGreater(len(replies), 1)
            self.assertEqual(sent(self.s).count(' 366 '), 1)
            self.assertIn('%+Member0001', replies[0])
            self.assertEqual([item.lstrip('%+') for item in ' '.join(replies).split()], names)

    def test_rejected_moderation_does_not_change_client_state(self):
        add_channel(self.s)
        self.api.post_text.return_value = '{"code":"429","message":"Busy"}'
        self.s.feed("MODE #15 +o Member\r\nKICK #15 Member :reason\r\n")
        self.assertEqual(sent(self.s).count(' :Busy\r\n'), 2)
        self.assertNotIn(' MODE ', sent(self.s))
        self.assertNotIn(' KICK ', sent(self.s))

    def test_moderation_confirmed_by_room_event(self):
        self.s.feed("JOIN #15\r\n")
        self.api.post_text.return_value = '{"id":"15"}'
        self.s.feed("MODE #15 +o Member\r\n")
        self.api.post_text.assert_called_once_with("15", "/ds Member", "15")
        self.assertNotIn(" MODE ", sent(self.s))
        self.api.get_users.return_value = '[{"nick":"Member","sex":"boys","isHalfOP":true}]'
        poller = MessagePoller(self.s)
        poller.handle_system_message("Uživatel DemoUser předal správce Member.", self.s.channels[0])
        self.assertIn(" MODE #15 +h Member\r\n", sent(self.s))
        self.assertIn(" :%Member DemoUser", sent(self.s))

    def test_join_zero_and_part_lists(self):
        for cid in (15, 16, 17):
            add_channel(self.s, cid)
        self.s.feed("PART #15,#16\r\n")
        self.assertEqual([c.id for c in self.s.channels], [17])
        self.s.feed("JOIN 0\r\n")
        self.assertFalse(self.s.channels)
        self.assertEqual(self.api.part.call_count, 3)

    def test_topic_clear_mode_and_filtered_list(self):
        self.api.set_topic.return_value = '{"code":200}'
        self.api.get_rooms.return_value = json.dumps([
            dict(id=i, online=0, nazev='room') for i in (15, 16)])
        self.s.feed("MODE DemoUser\r\nTOPIC #15 :\r\nLIST #15\r\n")
        self.api.set_topic.assert_called_once_with("15", "")
        self.assertIn(" TOPIC #15 :\r\n", sent(self.s))
        self.assertIn(" 221 DemoUser +", sent(self.s))
        self.assertIn(" 322 DemoUser #15 ", sent(self.s))
        self.assertNotIn("#16", sent(self.s))
