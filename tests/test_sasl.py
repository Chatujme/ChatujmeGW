import base64
import ssl
import unittest
from unittest import mock

from .helpers import make_inst, sent


def tls_session():
    sess = make_inst()
    sock = mock.Mock(spec=ssl.SSLSocket)
    sock.sent = b""
    sock.sendall.side_effect = lambda data: setattr(sock, "sent", sock.sent + data)
    sess.socket = sock
    return sess


def plain(account="demouser", authzid="", password="example"):
    data = f"{authzid}\0{account}\0{password}".encode("utf-8")
    return base64.b64encode(data).decode("ascii")


class TestSasl(unittest.TestCase):
    def test_registration_uses_confirmed_account_once_after_cap_end(self):
        sess = tls_session()
        with mock.patch.object(sess.api, 'authenticate', return_value='{"code":200,"username":"DemoUser"}') as login:
            sess.feed("CAP LS 302\r\nCAP REQ :sasl\r\nNICK Alias\r\nUSER reader 0 * :Demo\r\n")
            sess.feed(f"AUTHENTICATE PLAIN\r\nAUTHENTICATE {plain()}\r\n")
            self.assertIn(" 903 ", sent(sess))
            self.assertNotIn(" 001 ", sent(sess))
            sess.feed("PASS :ignored\r\nCAP END\r\nCAP END\r\n")
            login.assert_called_once_with("demouser", "example")
            self.assertEqual(sess.user.password, "example")
            self.assertTrue(sess.user.login)
            self.assertEqual(sent(sess).count(" 001 DemoUser "), 1)

    def test_plain_connection_does_not_offer_sasl_and_accepts_pass(self):
        sess = make_inst()
        with mock.patch.object(sess, "authenticate", return_value=True) as login:
            sess.feed("CAP LS 302\r\nCAP REQ :sasl\r\nAUTHENTICATE PLAIN\r\n")
            self.assertNotIn("sasl", sent(sess).splitlines()[0])
            self.assertIn(" CAP * NAK :sasl\r\n", sent(sess))
            self.assertIn(" 904 * ", sent(sess))
            login.assert_not_called()
            sess.feed("CAP END\r\nPASS example\r\nNICK DemoUser\r\nUSER demo 0 * :Demo\r\n")
            login.assert_called_once_with()

    def test_tls_lists_mechanism_only_for_ls_302(self):
        sess = tls_session()
        sess.feed("CAP LS 302\r\nCAP LS\r\nCAP REQ :sasl\r\nCAP LIST\r\n")
        modern, legacy, ack, enabled = sent(sess).splitlines()
        self.assertIn("sasl=PLAIN", modern.split())
        self.assertIn("sasl", legacy.split())
        self.assertIn(" CAP * ACK :sasl", ack)
        self.assertIn("sasl", enabled.split())
        self.assertNotIn("sasl=PLAIN", enabled)

    def test_success_before_nick_and_user_retains_canonical_account(self):
        sess = tls_session()
        payload = plain(authzid="demouser")

        def confirm(silent=False):
            self.assertTrue(silent)
            self.assertEqual(sess.user.username, "demouser")
            self.assertEqual(sess.user.nick, "demouser")
            self.assertEqual(sess.user.password, "example")
            sess.user.username = sess.user.nick = "DemoUser"
            return True

        with mock.patch.object(sess, "authenticate", side_effect=confirm) as login:
            sess.feed("CAP REQ :sasl\r\nAUTHENTICATE PLAIN\r\n")
            self.assertTrue(sent(sess).endswith("AUTHENTICATE +\r\n"))
            sess.feed(f"AUTHENTICATE {payload}\r\nAUTHENTICATE PLAIN\r\n")
            login.assert_called_once_with(silent=True)
        self.assertEqual(sess.sasl_account, "DemoUser")
        self.assertEqual((sess.user.username, sess.user.nick), ("", ""))
        self.assertEqual(sess.user.password, "example")
        self.assertFalse(sess.user.login)
        self.assertIn(" 900 * DemoUser!DemoUser@", sent(sess))
        self.assertIn(" 903 * ", sent(sess))
        self.assertIn(" 907 * ", sent(sess))
        self.assertNotIn(" 001 ", sent(sess))
        self.assertNotIn(payload, sent(sess))
        self.assertNotIn("example", sent(sess))

    def test_rejected_login_preserves_irc_registration(self):
        sess = tls_session()
        with mock.patch.object(sess, "authenticate", return_value=False) as login:
            sess.feed("CAP REQ :sasl\r\nNICK Reader\r\nUSER client 0 * :Demo\r\n")
            sess.feed(f"AUTHENTICATE PLAIN\r\nAUTHENTICATE {plain()}\r\nCAP END\r\n")
            login.assert_called_once_with(silent=True)
        self.assertIn(" 904 Reader ", sent(sess))
        self.assertEqual((sess.user.nick, sess.user.username), ("Reader", "client"))
        self.assertFalse(sess.user.password)
        self.assertIsNone(sess.sasl_buffer)
        self.assertFalse(sess.user.login)

    def test_exact_and_partial_final_chunks(self):
        for size in (288, 312):
            with self.subTest(size=size):
                sess = tls_session()
                payload = plain(password="x" * size)
                self.assertGreaterEqual(len(payload), 400)
                with mock.patch.object(sess, "authenticate", return_value=True) as login:
                    sess.feed("CAP REQ :sasl\r\nAUTHENTICATE PLAIN\r\n")
                    sess.feed(f"AUTHENTICATE {payload[:400]}\r\n")
                    login.assert_not_called()
                    sess.feed(f"AUTHENTICATE {payload[400:] or '+'}\r\n")
                    login.assert_called_once_with(silent=True)
                self.assertIn(" 903 * ", sent(sess))
                self.assertIsNone(sess.sasl_buffer)

    def test_cancel_discards_partial_data(self):
        for cancel in ("AUTHENTICATE *", "CAP END", "CAP REQ :-sasl"):
            with self.subTest(cancel=cancel):
                sess = tls_session()
                with mock.patch.object(sess, "authenticate") as login:
                    sess.feed("CAP REQ :sasl\r\nAUTHENTICATE PLAIN\r\n")
                    sess.feed(f"AUTHENTICATE {'A' * 400}\r\n{cancel}\r\n")
                    login.assert_not_called()
                self.assertIsNone(sess.sasl_buffer)
                self.assertIn(" 906 * ", sent(sess))

    def test_invalid_exchange_never_submits_credentials(self):
        sess = tls_session()
        with mock.patch.object(sess, "authenticate") as login:
            sess.feed("AUTHENTICATE PLAIN\r\nCAP REQ :sasl\r\nAUTHENTICATE OTHER\r\n")
            for data in ("bad", plain(authzid="Another"), plain(password="")):
                sess.feed(f"AUTHENTICATE PLAIN\r\nAUTHENTICATE {data}\r\n")
            sess.feed(f"AUTHENTICATE PLAIN\r\nAUTHENTICATE {'A' * 401}\r\n")
            login.assert_not_called()
        self.assertEqual(sent(sess).count(" 904 * "), 5)
        self.assertIn(" 905 * ", sent(sess))
        self.assertIsNone(sess.sasl_buffer)
