"""IRC server information and user lookups."""

import sys
import time

from .. import capabilities, config, numerics, state
from ..queries import away_message, requested_users, visible_users
from ..numerics import MOTD_LINES


def ping(sess, parts, line):
    parameters = line.partition(' ')[2].lstrip(' ')
    token = parameters[1:] if parameters.startswith(':') else parameters.partition(' ')[0]
    if not parameters:
        token = sess.server_name
    sess.send_raw(f":{sess.server_name} PONG {sess.server_name} :{token}\r\n")
    if not sess.user.login or not sess.command_allowed():
        return
    try:
        sess.api.ping()
    except Exception:
        pass


def pong(sess, parts, line):
    _, separator, trailing = line.partition(' :')
    token = trailing if separator else parts[-1] if len(parts) >= 2 else None
    if token is None or token != sess.user.pending_ping_token:
        return
    sess.user.last_pong_received = time.time()
    sess.user.pending_ping_token = None


def version(sess, parts, line):
    # RPL_VERSION (351): <version>.<debuglevel> <server> :<comments>
    sess.send_numeric(numerics.RPL_VERSION, f"ChatujmeGW-{config.VERSION}.{config.DEBUG} {sess.server_name} :Python {sys.version.split()[0]} on {sys.platform}")
    capabilities.send_isupport(sess)


def motd(sess, parts, line):
    # Send MOTD on request
    sess.send_numeric(numerics.RPL_MOTDSTART, f":- {sess.server_name} Message of the Day -")
    for banner_line in MOTD_LINES:
        formatted = banner_line.format(user=sess.user.username, sex=sess.user.sex, host=sess.server_name, version=config.VERSION)
        sess.send_numeric(numerics.RPL_MOTD, f":- {formatted}")
    sess.send_numeric(numerics.RPL_ENDOFMOTD, ":End of /MOTD command")


def userhost(sess, parts, line):
    users = requested_users(sess, parts, limit=5)
    if users is None:
        return
    replies = []
    for user in users:
        sign = "-" if away_message(sess, user.nick) else "+"
        replies.append(f"{user.nick}={sign}{user.nick}@{user.host}")
    sess.send_numeric(numerics.RPL_USERHOST, ":" + " ".join(replies))


def whois(sess, parts, line):
    # The optional target server and the WHOIS nick can be identical.
    target = parts[-1].lstrip(":") if len(parts) > 1 else ""
    if not target:
        sess.send_numeric("431", ":No nickname given")
        return

    requested = target.split(",", 1)[0]
    user = visible_users(sess).get(requested.lower())
    if not user:
        sess.send_numeric(numerics.ERR_NOSUCHNICK, f"{requested} :No such nick/channel")
    else:
        nick = user.nick
        sess.send_numeric(numerics.RPL_WHOISUSER, f"{nick} {nick} {user.host} * :{user.realname}")
        sess.send_numeric(numerics.RPL_WHOISSERVER, f"{nick} {sess.server_name} :Chatujme.cz IRC Gateway")
        if user.rooms:
            rooms = [prefix + room for room, prefix in user.rooms.items()]
            sess.send_numeric_list(numerics.RPL_WHOISCHANNELS, f"{nick} :", rooms)
        away = away_message(sess, nick)
        if away:
            sess.send_numeric(numerics.RPL_AWAY, f"{nick} :{sess.field(away)}")
    sess.send_numeric(numerics.RPL_ENDOFWHOIS, f"{target} :End of /WHOIS list")


def time_query(sess, parts, line):
    if len(parts) > 1:
        target = parts[1].lstrip(":")
        if target.lower() not in ("*", sess.server_name.lower()):
            sess.send_numeric("402", f"{target} :No such server")
            return
    now = time.time()
    local = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(now))
    sess.send_numeric("391", f"{sess.server_name} {int(now)} :{local}")


def lusers(sess, parts, line):
    """Count registered IRC clients on this gateway, including those without a room."""
    with state.threads_lock:
        clients = {getattr(thread, "instance", None) for thread in state.threads}
    clients.add(sess)
    online = [client for client in clients if client and client.connection and client.user.login]
    room_ids = {channel.id for client in online for channel in client.channels[:]}
    sess.send_numeric("251", f":There are {len(online)} users and 0 invisible on 1 servers")
    if room_ids:
        sess.send_numeric("254", f"{len(room_ids)} :channels formed")
    sess.send_numeric("255", f":I have {len(online)} clients and 0 servers")


_HELP = {
    "JOIN": "JOIN #id[,#id] enters rooms by number. JOIN 0 leaves all rooms.",
    "PART": "PART #id[,#id] leaves one or more rooms.",
    "LIST": "LIST [#id,...] lists rooms and user counts.",
    "PRIVMSG": "PRIVMSG #id :text sends to a room. To message a nick, join a room first.",
    "NOTICE": "NOTICE <#id|nick> :text sends a notice.",
    "NAMES": "NAMES #id lists the members of a joined room.",
    "WHO": "WHO <#id|nick|mask> [%fields,token] lists visible users.",
    "WHOIS": "WHOIS [server] nick lists shared rooms and user details.",
    "USERHOST": "USERHOST nick [nick ...] accepts up to five visible nicknames.",
    "ISON": "ISON nick [nick ...] checks who is online in your joined rooms.",
    "MONITOR": "MONITOR +|- nick[,nick] updates the watch list. L lists, S checks, C clears.",
    "CHATHISTORY": "CHATHISTORY LATEST #id * 20 shows recent public messages with draft/chathistory enabled.",
    "AUTHENTICATE": "SASL PLAIN is available over TLS during connection registration.",
    "MODE": "MODE #id queries room modes. MODE #id +o nick transfers the role.",
    "KICK": "KICK #id nick [:reason] removes a user from a room.",
    "TOPIC": "TOPIC #id [:text] shows or changes the room topic.",
    "AWAY": "AWAY :message posts to all joined rooms every 30 minutes. AWAY clears it.",
    "IDLER": "IDLER ON|OFF|STATUS|TIME <seconds>|TEXT <messages> controls idle messages.",
    "SMILES": "SMILES TEXT|CODE|URL|HIDE|STATUS controls smileys.",
    "TIME": "TIME [server] shows the local gateway time.",
    "LUSERS": "LUSERS counts connected clients and rooms on this gateway.",
    "CAP": "CAP LS 302 lists supported IRCv3 capabilities.",
    "MOTD": "MOTD shows the gateway greeting.",
    "VERSION": "VERSION shows the gateway version.",
    "QUIT": "QUIT [:reason] leaves all rooms and disconnects.",
}


def help_query(sess, parts, line):
    from . import HANDLERS

    subject = parts[1].lstrip(":").upper() if len(parts) > 1 else "*"
    if subject in ("*", "USERCMDS"):
        details = [
            "Use HELP <command> for details. Join rooms by number, e.g. JOIN #15.",
            "Commands: " + " ".join(sorted(HANDLERS)),
        ]
    elif subject in _HELP:
        details = [_HELP[subject]]
    else:
        sess.send_numeric("524", f"{subject} :No help available for this topic")
        return
    sess.send_numeric("704", f"{subject} :ChatujmeGW help")
    for item in [""] + details:
        sess.send_numeric("705", f"{subject} :{item}")
    sess.send_numeric("706", f"{subject} :End of HELP")
