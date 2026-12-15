"""Optional pre-registration IRCv3 SASL PLAIN over TLS."""

import base64
import binascii
import ssl

from . import config
from .util import validate_nick

CHUNK_SIZE = 400


def available(sess):
    return isinstance(sess.socket, ssl.SSLSocket)


def _reply(sess, code, message):
    target = sess.user.nick or "*"
    sess.send_raw(f":{sess.server_name} {code} {target} {message}\r\n")


def abort_pending(sess):
    if getattr(sess, "sasl_buffer", None) is not None:
        sess.sasl_buffer = None
        _reply(sess, "906", ":SASL authentication aborted")


def _login(sess, response):
    try:
        decoded = base64.b64decode(response, validate=True).decode("utf-8")
        authzid, account, password = decoded.split("\0")
    except (ValueError, binascii.Error):
        return False

    if not validate_nick(account) or not password:
        return False
    if authzid and authzid.lower() != account.lower():
        return False

    # SASL can precede NICK and USER. Preserve which commands have arrived.
    user = sess.user
    original = user.nick, user.username, user.password
    user.nick = user.username = account
    user.password = password
    try:
        if not sess.authenticate(silent=True):
            return False
        sess.sasl_account = user.username
    finally:
        user.nick, user.username, user.password = original

    user.password = password
    return True


def authenticate(sess, parts, line):
    if sess.user.login or getattr(sess, "sasl_account", None):
        _reply(sess, "907", ":You have already authenticated using SASL")
        return
    if not available(sess) or "sasl" not in getattr(sess, "enabled_caps", set()):
        _reply(sess, "904", ":SASL authentication unavailable")
        return

    payload = parts[1] if len(parts) == 2 else ""
    if payload.startswith(":"):
        payload = payload[1:]
    buffer = getattr(sess, "sasl_buffer", None)
    if payload == "*":
        sess.sasl_buffer = None
        _reply(sess, "906", ":SASL authentication aborted")
        return

    if buffer is None:
        if payload.upper() != "PLAIN":
            _reply(sess, "904", ":Unsupported SASL mechanism")
            return
        sess.sasl_buffer = ""
        sess.send_raw("AUTHENTICATE +\r\n")
        return

    sess.sasl_buffer = None
    if len(payload) > CHUNK_SIZE or len(buffer) + len(payload) > config.MAX_BUFFER_SIZE:
        _reply(sess, "905", ":SASL message too long")
        return
    if len(payload) == CHUNK_SIZE:
        sess.sasl_buffer = buffer + payload
        return

    # A client terminates an exact multiple of 400 bytes with a separate "+".
    if not payload or not _login(sess, buffer if payload == "+" else buffer + payload):
        _reply(sess, "904", ":SASL authentication failed")
        return

    account = sess.sasl_account
    mask = f"{sess.user.nick or account}!{account}@{sess.server_name}"
    _reply(sess, "900", f"{mask} {account} :You are now logged in as {account}")
    _reply(sess, "903", ":SASL authentication successful")
