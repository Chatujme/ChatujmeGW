"""PRIVMSG/NOTICE handling including CTCP requests and replies."""

import sys
import time

from .. import config, numerics
from ..delivery import MAX_TARGETS, accepted, emit_chat
from ..util import log, sanitize_irc
from . import presence


def _ctcp(sess, command, text):
    """Handle a CTCP exchange locally or return the ACTION text to deliver."""
    name, _, data = text[1:-1].partition(' ')
    name = name.upper()
    if command == "NOTICE":
        if name == "VERSION" and data:
            sess.user.client_version = data
            log(f"Client version for {sess.user.nick}: {data}")
        return None

    if name == "ACTION":
        return data
    if name == "VERSION":
        data = f"ChatujmeGW {config.VERSION} - Python {sys.version.split()[0]} on {sys.platform}"
    elif name == "TIME":
        data = time.strftime("%a %b %d %H:%M:%S %Y")
    elif name != "PING":
        return None
    sess.send_raw(f":{sess.server_name} NOTICE {sess.user.nick} :\x01{name} {data}\x01\r\n")
    return None


def _deliver(sess, command, target, text, action):
    notice = command == "NOTICE"
    if target.lower() == "nickserv" and text.lower().startswith("register"):
        if not notice:
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :Registration is only available via web.\r\n")
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :Please visit: https://chatujme.cz/registrace\r\n")
        return

    if target.startswith('#'):
        room_id = target[1:]
        channel = sess.find_channel(room_id)
        if not channel:
            if not notice:
                sess.send_numeric("404", f"{target} :Cannot send to channel - join the room first")
            return
        payload = f"/me {text}" if action else text
    else:
        if action:
            sess.send_numeric("400", "PRIVMSG :Private actions are not supported")
            return
        if not sess.channels:
            if not notice:
                sess.send_numeric(numerics.ERR_NOSUCHNICK, f"{target} :Cannot send PM - join a room first")
            return
        channel = sess.channels[0]
        room_id = channel.id
        payload = f"/m {target} {text}"

    if notice:
        result = sess.send_text(payload, room_id, target, quiet=True)
    else:
        result = sess.send_text(payload, room_id, target)
    if not accepted(result, room_id):
        if not notice:
            reason = result.get('message') if isinstance(result, dict) else None
            reason = sess.field(reason or "Delivery was not confirmed")
            if target.startswith('#'):
                sess.send_numeric("404", f"{target} :{reason}")
            else:
                sess.send_numeric("400", f"PRIVMSG :{target}: {reason}")
        return

    channel.idler_last_sent = time.time()
    if not notice and not target.startswith('#'):
        away = sess.away_for(target)
        if away:
            sess.send_numeric(numerics.RPL_AWAY, f"{target} :{sess.field(away)}")
    if not notice and sess.user.away_message:
        presence.away(sess, ['AWAY'], 'AWAY')
    if 'echo-message' in sess.enabled_caps:
        tags = sess.echo_tags()
        emit_chat(sess, sess.make_hostmask(sess.user.nick, room_id), command, target, text,
                  action=action, tags=tags)


def privmsg(sess, parts, line):
    command = parts[0].upper()
    notice = command == "NOTICE"
    if not sess.user.login:
        if not notice:
            sess.send_numeric(numerics.ERR_NOLOGIN, ":You have not registered")
        return

    params = line.partition(' ')[2].lstrip(' ')
    targets, _, text = params.partition(' ')
    targets = sanitize_irc(targets)
    if not targets or targets.startswith(':'):
        if not notice:
            sess.send_numeric("411", ":No recipient given (PRIVMSG)")
        return

    # Only the very first colon of the trailing parameter is a marker.
    text = text.lstrip(' ')
    text = sanitize_irc(text[1:] if text.startswith(':') else text)
    action = False
    if text.startswith('\x01') and text.endswith('\x01'):
        text = _ctcp(sess, command, text)
        if text is None:
            return
        action = True

    if not text:
        if not notice:
            sess.send_numeric("412", ":No text to send")
        return
    if len(text) > config.MAX_MESSAGE_LENGTH:
        text = text[:config.MAX_MESSAGE_LENGTH]
        if not notice:
            sess.send_raw(f":{sess.server_name} NOTICE {sess.user.nick} :Message truncated to {config.MAX_MESSAGE_LENGTH} characters\r\n")

    seen = set()
    for target in targets.split(','):
        key = target.lower()
        if not key or key in seen:
            continue
        if len(seen) == MAX_TARGETS:
            if not notice:
                sess.send_numeric("407", f"{target} :Too many targets")
            break
        seen.add(key)
        _deliver(sess, command, target, text, action)
