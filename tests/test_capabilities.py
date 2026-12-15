import unittest
from unittest import mock

from chatujmegw import config
from chatujmegw.capabilities import send_isupport

from .helpers import make_inst, make_logged_inst, sent


class TestCapabilities(unittest.TestCase):
    def test_registration_waits_for_end_and_advertises_prefixes_once(self):
        for start in ("CAP LS 302", "CAP REQ :multi-prefix"):
            inst = make_inst()
            with mock.patch.object(inst.api, 'authenticate', return_value='{"code":200}') as login:
                inst.feed(start + "\r\nPASS :sample\r\nNICK DemoUser\r\nUSER DemoUser 0 * :Demo\r\n")
                login.assert_not_called()
                self.assertNotIn(" 001 ", sent(inst))
                inst.feed("CAP END\r\nCAP END\r\n")
                login.assert_called_once()
            self.assertEqual(sent(inst).count(" 001 "), 1)
            self.assertIn(" 005 DemoUser PREFIX=(ohv)@%+", sent(inst))
            self.assertLess(sent(inst).index(" 005 "), sent(inst).index(" 375 "))

    def test_list_reports_only_enabled_capabilities_per_client(self):
        first, second = make_inst(), make_inst()
        first.feed("CAP REQ :away-notify echo-message\r\n")
        self.assertTrue(first.cap_negotiating)
        first.feed("CAP REQ :-away-notify\r\nCAP LIST\r\n")
        self.assertTrue(sent(first).endswith(" CAP * LIST :echo-message\r\n"))
        second.feed("CAP LIST\r\n")
        self.assertTrue(sent(second).endswith(" CAP * LIST :\r\n"))
        self.assertFalse(second.cap_negotiating)

    def test_rejected_request_is_atomic_and_case_sensitive(self):
        inst = make_inst()
        inst.feed("CAP REQ :away-notify\r\n")
        inst.feed("CAP REQ :-away-notify multi-prefix ECHO-MESSAGE\r\nCAP LIST\r\n")
        self.assertIn(" CAP * NAK :-away-notify multi-prefix ECHO-MESSAGE\r\n", sent(inst))
        self.assertTrue(sent(inst).endswith(" CAP * LIST :away-notify\r\n"))

    def test_newer_ls_implies_cap_notify_even_after_unversioned_ls(self):
        inst = make_inst()
        inst.feed("CAP LS 303\r\nNICK DemoUser\r\nCAP LS\r\n")
        self.assertEqual(inst.cap_version, 303)
        inst.feed("CAP REQ :-cap-notify\r\nCAP LIST\r\n")
        self.assertIn(" CAP DemoUser NAK :-cap-notify\r\n", sent(inst))
        self.assertTrue(sent(inst).endswith(" CAP DemoUser LIST :cap-notify\r\n"))

    def test_legacy_client_can_toggle_cap_notify(self):
        inst = make_inst()
        inst.feed("CAP LS\r\nCAP REQ cap-notify\r\nCAP REQ :-cap-notify\r\nCAP LIST\r\n")
        self.assertIn(" CAP * ACK :cap-notify\r\n", sent(inst))
        self.assertIn(" CAP * ACK :-cap-notify\r\n", sent(inst))
        self.assertTrue(sent(inst).endswith(" CAP * LIST :\r\n"))

    def test_registered_client_can_change_caps_without_registering_again(self):
        inst = make_logged_inst("DemoUser")
        with mock.patch.object(inst, "try_login") as login:
            inst.feed("CAP LS 302\r\nCAP REQ :multi-prefix\r\nCAP END\r\n")
            login.assert_not_called()
        self.assertFalse(inst.cap_negotiating)
        self.assertIn(" CAP DemoUser ACK :multi-prefix\r\n", sent(inst))
        self.assertEqual(inst.enabled_caps, {"cap-notify", "multi-prefix"})

    def test_unknown_and_incomplete_commands_use_invalidcapcmd(self):
        inst = make_inst()
        inst.feed("CAP BAD\r\nCAP REQ :\r\n")
        self.assertIn(" 410 * BAD :", sent(inst))
        self.assertIn(" 410 * REQ :", sent(inst))
        self.assertNotIn(" ACK ", sent(inst))

    def test_isupport_declares_gateway_prefixes_and_limits(self):
        inst = make_logged_inst("DemoUser")
        send_isupport(inst)
        line = sent(inst)
        self.assertIn(" 005 DemoUser ", line)
        self.assertIn(" PREFIX=(ohv)@%+ ", line)
        self.assertIn(f" NICKLEN={config.MAX_NICK_LENGTH} ", line)
        self.assertIn(" CHANTYPES=# ", line)
        self.assertIn(" WHOX ", line)
        self.assertIn(" MONITOR=100 ", line)
        self.assertLessEqual(len(line.encode("utf-8")), config.MAX_LINE_LENGTH)
