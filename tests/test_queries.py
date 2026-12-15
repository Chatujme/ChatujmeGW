"""Client-visible user lookups, WHOX replies and gateway information."""

import json
import unittest
from unittest import mock

from chatujmegw import state
from chatujmegw.models import ChannelMember

from .helpers import add_channel, make_inst, make_logged_inst, sent


def member(nick, sex="boys", op=False, half=False):
    user = ChannelMember()
    user.nick = nick
    user.sex = sex
    user.is_op = op
    user.is_halfop = half
    return user


class TestUserQueries(unittest.TestCase):
    def setUp(self):
        self.sess = make_logged_inst("Local")
        self.sess.away_for = lambda nick: "Break" if nick == "Alpha" else None
        add_channel(self.sess, 15).members = [member("Alpha", "girls", op=True)]
        add_channel(self.sess, 16).members = [member("Alpha", "girls", half=True), member("Beta")]

    def test_whois_server_target_and_cached_roles(self):
        with mock.patch.object(self.sess.api, "get_users") as query:
            self.sess.feed(f"WHOIS {self.sess.server_name} aLpHa\r\n")
            query.assert_not_called()
        result = sent(self.sess)
        self.assertIn(" 311 Local Alpha Alpha girls * ", result)
        self.assertIn(" 319 Local Alpha :@#15 %#16\r\n", result)
        self.assertNotIn(" 313 ", result)
        self.assertIn(" 301 Local Alpha :Break\r\n", result)
        self.assertIn(" 318 Local aLpHa ", result)

    def test_whois_unknown_still_finishes(self):
        self.sess.feed("WHOIS Missing Missing\r\n")
        self.assertEqual([line.split()[1] for line in sent(self.sess).splitlines()], ["401", "318"])

    def test_whois_self_without_a_room(self):
        self.sess.channels.clear()
        self.sess.feed("WHOIS local\r\n")
        self.assertIn(" 311 Local Local Local ", sent(self.sess))
        self.assertNotIn(" 319 ", sent(self.sess))

    def test_userhost_skips_missing_and_stops_after_five(self):
        self.sess.feed("USERHOST Missing alpha local Other Nobody Beta\r\n")
        self.assertIn(f" 302 Local :Alpha=-Alpha@girls Local=+Local@{self.sess.server_name}\r\n",
                      sent(self.sess))

    def test_ison_visible_and_empty(self):
        self.sess.feed("ISON :missing beta LOCAL\r\nISON missing\r\n")
        self.assertEqual([line.partition(" 303 ")[2] for line in sent(self.sess).splitlines()],
                         ["Local :Beta Local", "Local :"])

    def test_who_refreshes_only_joined_room(self):
        roster = [{"nick": "Gamma", "sex": "boys", "isOP": True}]
        with mock.patch.object(self.sess.api, "get_users", return_value=json.dumps(roster)) as query:
            self.sess.feed("WHO #15\r\nWHO #99\r\n")
            query.assert_called_once_with(15)
        result = sent(self.sess)
        self.assertIn(" 352 Local #15 Gamma boys ", result)
        self.assertIn(" Gamma H@ :0 ", result)
        self.assertNotIn("Beta", result)
        self.assertNotIn("Alpha", result)
        self.assertIn(" 315 Local #15 ", result)
        self.assertIn(" 315 Local #99 ", result)

    def test_whox_selects_fields_in_protocol_order(self):
        self.sess.enabled_caps = {"multi-prefix"}
        self.sess.feed("WHO aL* %zafnct,042\r\nWHOIS Alpha\r\n")
        result = sent(self.sess)
        self.assertIn(" 354 Local 042 #15 Alpha G@+ Alpha\r\n", result)
        self.assertIn(" 315 Local aL* ", result)
        self.assertNotIn(" 352 ", result)
        self.assertIn(" 319 Local Alpha :@+#15 %+#16\r\n", result)

    def test_whox_all_fields_without_shared_rooms(self):
        self.sess.channels.clear()
        self.sess.user.away_message = "Break"
        self.sess.feed("WHO Local %tcuihsnfdlaor,7\r\n")
        host = self.sess.server_name
        self.assertIn(f" 354 Local 7 * Local 255.255.255.255 {host} {host} Local G 0 0 Local n/a :User\r\n",
                      sent(self.sess))


class TestGatewayInfo(unittest.TestCase):
    def test_lusers_counts_logged_in_clients_and_distinct_rooms(self):
        sess = make_logged_inst("Local")
        other = make_logged_inst("Guest")
        add_channel(sess, 15)
        add_channel(other, 15)
        add_channel(other, 16)
        threads = [sess.parent, other.parent, make_inst().parent, object()]
        with mock.patch.object(state, "threads", threads):
            sess.feed("LUSERS\r\n")
        self.assertIn(" 251 Local :There are 2 users ", sent(sess))
        self.assertIn(" 254 Local 2 ", sent(sess))
        self.assertIn(" 255 Local :I have 2 clients ", sent(sess))

    def test_time_and_help(self):
        sess = make_logged_inst("Local")
        sess.feed("TIME\r\nTIME other.example\r\nHELP JOIN\r\nHELP unknown\r\n")
        self.assertIn(f" 391 Local {sess.server_name} ", sent(sess))
        self.assertIn(" 402 Local other.example ", sent(sess))
        self.assertIn(" 704 Local JOIN ", sent(sess))
        self.assertIn(" 705 Local JOIN :JOIN #id", sent(sess))
        self.assertIn(" 706 Local JOIN ", sent(sess))
        self.assertIn(" 524 Local UNKNOWN ", sent(sess))
