"""IRCv3 MONITOR for users visible in the client's shared rooms."""

from . import config, numerics
from .queries import visible_users
from .util import validate_nick

LIMIT = 100


def _report(sess, keys, force=False):
    if not keys:
        return
    users = visible_users(sess)
    online, offline = [], []
    for key in keys:
        nick, was_online = sess.monitored[key]
        user = users.get(key)
        is_online = user is not None
        if not force and was_online == is_online:
            continue
        if is_online:
            nick = user.nick
            online.append(f"{nick}!{nick}@{user.host}")
        else:
            offline.append(nick)
        sess.monitored[key] = (nick, is_online)
    if online:
        sess.send_numeric_list("730", ":", online, sep=",")
    if offline:
        sess.send_numeric_list("731", ":", offline, sep=",")


def refresh(sess):
    """Emit transitions only, serialized with subscription changes and replies."""
    with sess.monitor_lock:
        _report(sess, sess.monitored)


def _reject_full(sess, rejected):
    # 734 ends in a description, so pack whole ASCII nicks in its middle parameter.
    suffix = " :Monitor list is full"
    frame = f":{sess.server_name} 734 {sess.user.nick} {LIMIT} {suffix}\r\n"
    budget = config.MAX_LINE_LENGTH - len(frame.encode("utf-8"))
    chunk = ""
    for nick in rejected:
        if chunk and len(chunk) + 1 + len(nick) > budget:
            sess.send_numeric("734", f"{LIMIT} {chunk}{suffix}")
            chunk = ""
        chunk = f"{chunk},{nick}" if chunk else nick
    if chunk:
        sess.send_numeric("734", f"{LIMIT} {chunk}{suffix}")


def _add(sess, targets):
    added, rejected = [], []
    for nick in targets:
        key = nick.lower()
        if key in sess.monitored or not validate_nick(nick):
            continue
        if len(sess.monitored) >= LIMIT:
            rejected.append(nick)
            continue
        sess.monitored[key] = (nick, None)
        added.append(key)
    _report(sess, added)
    if rejected:
        _reject_full(sess, rejected)


def command(sess, parts, line):
    if not sess.user.login:
        sess.send_numeric("451", ":You have not registered")
        return
    op = parts[1].upper() if len(parts) > 1 else ""
    if op in ("+", "-") and len(parts) == 3:
        targets = parts[2].lstrip(":").split(",")
    elif op not in ("L", "C", "S") or len(parts) != 2:
        sess.send_numeric(numerics.ERR_NEEDMOREPARAMS, "MONITOR :Use +|- <nicks> or L|C|S")
        return

    with sess.monitor_lock:
        if op == "+":
            _add(sess, targets)
        elif op == "-":
            for nick in targets:
                sess.monitored.pop(nick.lower(), None)
        elif op == "C":
            sess.monitored.clear()
        elif op == "L":
            if sess.monitored:
                names = [nick for nick, _ in sess.monitored.values()]
                sess.send_numeric_list("732", ":", names, sep=",")
            sess.send_numeric("733", ":End of MONITOR list")
        elif op == "S":
            _report(sess, sess.monitored, force=True)
