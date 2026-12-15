"""IRC delivery, post-text acknowledgements and client echoes."""

import json
import unittest
from unittest import mock

from chatujmegw import config
from chatujmegw.delivery import MAX_TARGETS, accepted, emit_chat

from .helpers import add_channel, make_inst, make_logged_inst, sent


class TestDelivery(unittest.TestCase):
    def setUp(self):
        self.sess = make_logged_inst("Tester")
        self.room = add_channel(self.sess)
        self.sess.api.post_text = mock.Mock(return_value='{"id": 15}')

    def test_confirmed_room_id_required(self):
        self.assertTrue(accepted({'id': '15'}, 15))
        self.assertTrue(accepted({'id': 15}, '15'))
        for invalid in ([], None, {}, {'id': 0}, {'id': 16}, {'id': 15, 'code': 500}):
            with self.subTest(result=invalid):
                self.assertFalse(accepted(invalid, 15))

    def test_only_strip_initial_parameter_marker(self):
        for raw, expected in (('https://example.com/a', 'https://example.com/a'),
                              ('11:35', '11:35'), ('::ok', ':ok'), (':  hello  ', '  hello  ')):
            with self.subTest(raw=raw):
                self.sess.feed(f"PRIVMSG   #15   {raw}\r\n")
                self.sess.api.post_text.assert_called_with('15', expected, '#15')

    def test_errors_for_missing_recipient_or_message(self):
        self.sess.feed("PRIVMSG :text\r\nPRIVMSG #15 :\r\n")
        self.assertIn(" 411 ", sent(self.sess))
        self.assertIn(" 412 ", sent(self.sess))
        self.sess.api.post_text.assert_not_called()

    def test_multiple_targets_are_acknowledged_separately(self):
        add_channel(self.sess, 20)
        self.sess.enabled_caps = {'echo-message'}
        self.sess.api.post_text.side_effect = [
            '{"id":"15"}', '{"code":"429","message":"Busy"}', '{"id":15}']
        self.sess.feed("PRIVMSG #15,#20,Guest,guest :hello\r\n")
        self.assertEqual(self.sess.api.post_text.call_args_list, [
            mock.call("15", "hello", "#15"), mock.call("20", "hello", "#20"),
            mock.call(15, "/m Guest hello", "Guest")])
        out = sent(self.sess)
        self.assertIn(" PRIVMSG #15 :hello\r\n", out)
        self.assertIn(" 404 Tester #20 :Busy\r\n", out)
        self.assertNotIn(" PRIVMSG #20 ", out)
        self.assertIn(" PRIVMSG Guest :hello\r\n", out)
        self.assertEqual(out.count(" PRIVMSG "), 2)

    def test_target_limit(self):
        targets = ",".join(f"Guest{i}" for i in range(MAX_TARGETS + 1))
        self.sess.feed(f"PRIVMSG {targets} :hello\r\n")
        self.assertEqual(self.sess.api.post_text.call_count, MAX_TARGETS)
        self.assertIn(" 407 ", sent(self.sess))

    def test_failed_posts_do_not_echo_or_reset_away(self):
        self.sess.enabled_caps = {'echo-message'}
        self.sess.user.away_message = "busy"
        for result in ('{"code":"403"}', '{"code":500}', 'invalid', '{"id":16}'):
            with self.subTest(result=result):
                self.sess.socket.sent = b''
                self.sess.api.post_text.return_value = result
                self.sess.feed("PRIVMSG #15 :hello\r\nPRIVMSG #15 :\x01ACTION waves\x01\r\n")
                self.assertEqual(sent(self.sess).count(" 404 "), 2)
                self.assertNotIn(" PRIVMSG ", sent(self.sess))
                self.assertEqual(self.sess.user.away_message, "busy")
                self.assertEqual(self.room.idler_last_sent, 0)

    def test_private_post_error_names_target(self):
        self.sess.api.post_text.return_value = json.dumps({'code': '404', 'message': 'Offline'})
        self.sess.feed("PRIVMSG Guest :hello\r\n")
        self.assertIn(" 400 Tester PRIVMSG :Guest: Offline", sent(self.sess))

    def test_action_echo_is_ctcp_not_upstream_command(self):
        self.sess.enabled_caps = {'echo-message'}
        self.sess.echo_tags = mock.Mock(return_value='@time=2026-01-01T00:00:00.000Z ')
        self.sess.user.away_message = 'busy'
        self.sess.feed("PRIVMSG #15 :\x01ACTION waves\x01\r\n")
        self.sess.api.post_text.assert_called_once_with("15", "/me waves", "#15")
        self.assertIn("@time=2026-01-01T00:00:00.000Z :Tester!", sent(self.sess))
        self.assertIn(" PRIVMSG #15 :\x01ACTION waves\x01\r\n", sent(self.sess))
        self.assertIsNone(self.sess.user.away_message)
        self.assertIn(" 305 ", sent(self.sess))

    def test_private_action_and_unjoined_channel_report_failure(self):
        self.sess.feed("PRIVMSG Guest :\x01ACTION waves\x01\r\nPRIVMSG #20 :hello\r\n")
        self.assertIn(' 400 ', sent(self.sess))
        self.assertIn(' 404 Tester #20 ', sent(self.sess))
        self.sess.api.post_text.assert_not_called()

    def test_no_echo_without_capability(self):
        self.sess.feed("PRIVMSG #15 :hello\r\n")
        self.assertEqual(sent(self.sess), "")

    def test_unknown_post_outcome_is_not_replayed(self):
        sess = make_logged_inst()
        add_channel(sess, 15)
        with mock.patch.object(sess.user.url_fetcher, "open", side_effect=TimeoutError) as post:
            sess.feed("PRIVMSG #15 :once\r\n")
            self.assertEqual(post.call_count, 1)
            self.assertTrue(post.call_args.args[0].startswith("https://"))
            self.assertIn(" 404 ", sent(sess))
            sess.socket.sent = b''
            sess.feed("NOTICE #15 :quiet\r\n")
            self.assertEqual(post.call_count, 2)
            self.assertEqual(sent(sess), "")

    def test_notice_suppresses_automatic_replies(self):
        for sess in (make_inst(), make_logged_inst()):
            sess.feed("NOTICE Guest :hello\r\nNOTICE NickServ :register\r\nNOTICE #20 :\r\n")
            self.assertEqual(sent(sess), "")
        with mock.patch.object(self.sess, 'send_text', return_value={'code': 500}) as post:
            self.sess.feed("NOTICE #15 :hello\r\n")
            post.assert_called_once_with("hello", "15", "#15", quiet=True)
            self.assertEqual(sent(self.sess), "")

    def test_echo_notice_only_if_negotiated(self):
        self.sess.user.away_message = 'busy'
        with mock.patch.object(self.sess, 'send_text', return_value={'id': '15'}):
            self.sess.feed("NOTICE #15 :first\r\n")
            self.assertEqual(sent(self.sess), "")
            self.sess.enabled_caps = {'echo-message'}
            self.sess.feed("NOTICE #15 :second\r\n")
            self.assertIn(" NOTICE #15 :second\r\n", sent(self.sess))
            self.assertEqual(self.sess.user.away_message, 'busy')


class TestChatFrames(unittest.TestCase):
    def test_split_without_losing_utf8_or_ctcp_markers(self):
        for action in (False, True):
            with self.subTest(action=action):
                sess = make_logged_inst()
                text = 'žluťoučký 🐎 ' * 100
                emit_chat(sess, "Guest!Guest@users", "PRIVMSG", "#15", text, action=action)
                lines = sent(sess).split('\r\n')[:-1]
                self.assertGreater(len(lines), 1)
                pieces = []
                for line in lines:
                    self.assertLessEqual(len(line.encode('utf-8')) + 2, config.MAX_LINE_LENGTH)
                    piece = line.split(' :', 1)[1]
                    if action:
                        self.assertTrue(piece.startswith('\x01ACTION ') and piece.endswith('\x01'))
                        piece = piece[8:-1]
                    pieces.append(piece)
                self.assertEqual(''.join(pieces), text)

    def test_tags_do_not_reduce_payload_budget(self):
        sess = make_logged_inst()
        tags = '@time=2026-01-01T00:00:00.000Z;msgid=one '
        prefix = ':Guest!Guest@users NOTICE Tester :'
        full = 'a' * (config.MAX_LINE_LENGTH - 2 - len(prefix))
        emit_chat(sess, "Guest!Guest@users", "NOTICE", "Tester", full + 'x', tags=tags)
        more = tags.replace("msgid=one ", "msgid=one.2 ")
        self.assertEqual(sent(sess), f'{tags}{prefix}{full}\r\n{more}{prefix}x\r\n')
