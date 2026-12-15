"""Login and identity commands: CAP, NICK, USER, PASS, NickServ, REGISTER."""

from .. import config
from ..capabilities import cap as cap
from ..util import validate_nick


def nick(sess, parts, line):
    if len(parts) < 2:
        return
    if sess.user.login:
        sess.send_raw(f":{sess.server_name} NOTICE {sess.user.username} :Already logged in\r\n")
        return
    new_nick = parts[1].lstrip(':')
    # Security: Validate nickname (Chatujme.cz rules)
    if not validate_nick(new_nick):
        sess.send_raw(f":{sess.server_name} NOTICE * :Invalid nickname ({config.MIN_NICK_LENGTH}-{config.MAX_NICK_LENGTH} chars, a-z 0-9 - _ only, must start with letter)\r\n")
        return
    sess.user.nick = new_nick
    sess.reset_auth()
    sess.try_login()


def user(sess, parts, line):
    if len(parts) < 2:
        return
    if sess.user.login:
        return
    sess.user.username = parts[1]
    sess.reset_auth()
    sess.try_login()


def password(sess, parts, line):
    if len(parts) < 2:
        return
    if sess.user.login or sess.sasl_account:
        return
    # Take the whole rest of the line (passwords may contain spaces),
    # strip the optional RFC trailing-parameter colon
    value = line.split(" ", 1)[1]
    if value.startswith(':'):
        value = value[1:]
    sess.user.password = value
    sess.reset_auth()
    sess.try_login()


def nickserv(sess, parts, line):
    # Handle NICKSERV/NS shortcut commands (some clients send these)
    if len(parts) > 1:
        subcmd = parts[1].lower()
        if subcmd == "identify" or subcmd == "id":
            # Already logged in via PASS, ignore
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :You are already identified.\r\n")
        elif subcmd == "register":
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :Registration is only available via web.\r\n")
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :Please visit: https://chatujme.cz/registrace\r\n")
        else:
            sess.send_raw(f":NickServ!services@{sess.server_name} NOTICE {sess.user.nick} :Unknown NickServ command: {subcmd}\r\n")


def register(sess, parts, line):
    # Direct REGISTER command - redirect to web
    sess.send_raw(f":{sess.server_name} NOTICE * :Registration is only available via web.\r\n")
    sess.send_raw(f":{sess.server_name} NOTICE * :Please visit: https://chatujme.cz/registrace\r\n")
