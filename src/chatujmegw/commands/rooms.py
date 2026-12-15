"""Room commands translated to Chatujme API calls."""

import json

from .. import numerics
from ..delivery import accepted
from ..util import validate_nick, validate_room_id


def _rooms(sess, argument):
    seen = set()
    for target in argument.lstrip(':').split(','):
        room_id = target[1:] if target.startswith('#') else target
        if not room_id.isascii() or not room_id.isdecimal() or not validate_room_id(room_id):
            sess.send_numeric(numerics.ERR_NOSUCHCHANNEL, f"{target} :Invalid room ID")
            continue
        room_id = str(int(room_id))
        if room_id not in seen:
            seen.add(room_id)
            yield room_id


def _ready(sess, command, parts, required=2):
    if not sess.user.login:
        sess.send_numeric(numerics.ERR_NOLOGIN, ":You have not registered")
        return False
    if len(parts) < required:
        sess.send_numeric(numerics.ERR_NEEDMOREPARAMS, f"{command} :Not enough parameters")
        return False
    return True


def _allowed(sess):
    if sess.command_allowed():
        return True
    sess.send_raw(f":{sess.server_name} NOTICE {sess.user.nick} :Rate limit exceeded. Slow down.\r\n")
    return False


def join(sess, parts, line):
    if not _ready(sess, "JOIN", parts):
        return
    if parts[1].lstrip(':') == "0":
        for channel in sess.channels[:]:
            if not _allowed(sess):
                break
            sess.part_channel(channel.id)
        return
    for room_id in _rooms(sess, parts[1]):
        if not _allowed(sess):
            break
        if not sess.in_channel(room_id):
            sess.join_channel(room_id)


def part(sess, parts, line):
    if not _ready(sess, "PART", parts):
        return
    for room_id in _rooms(sess, parts[1]):
        if not sess.in_channel(room_id):
            sess.send_numeric("442", f"#{room_id} :You're not on that channel")
        elif _allowed(sess):
            sess.part_channel(room_id)
        else:
            break


def list_rooms(sess, parts, line):
    rooms = json.loads(sess.api.get_rooms())
    requested = set(_rooms(sess, parts[1])) if len(parts) >= 2 else None
    sess.send_numeric(numerics.RPL_LISTSTART, "Channel :Users Name")
    if isinstance(rooms, list):
        for room in rooms:
            if requested is None or str(room['id']) in requested:
                sess.send_numeric(numerics.RPL_LIST, f"#{room['id']} {room['online']} :{sess.field(room['nazev'])}")
    sess.send_numeric(numerics.RPL_LISTEND, ":End of /LIST")


def names(sess, parts, line):
    if not _ready(sess, "NAMES", parts, 1):
        return
    if len(parts) == 1:
        if not sess.channels:
            sess.send_numeric(numerics.RPL_ENDOFNAMES, "* :End of /NAMES list")
        for channel in sess.channels[:]:
            sess.send_names(channel.id, refresh=False)
        return
    for room_id in _rooms(sess, parts[1]):
        if not sess.in_channel(room_id):
            sess.send_numeric(numerics.RPL_ENDOFNAMES, f"#{room_id} :End of /NAMES list")
        elif _allowed(sess):
            sess.send_names(room_id)
        else:
            break


def _moderate(sess, target, nick, command):
    room_id = target.lstrip('#')
    if not validate_room_id(room_id) or not sess.in_channel(room_id):
        sess.send_numeric("442", f"{target} :You're not on that channel")
        return
    if not validate_nick(nick):
        sess.send_numeric(numerics.ERR_NOSUCHNICK, f"{nick} :Invalid nickname")
        return
    result = sess.send_text(command, room_id, room_id)
    # post-text acknowledges receipt only. The room event confirms the change.
    if not accepted(result, room_id):
        reason = result.get('message') if isinstance(result, dict) else None
        sess.send_numeric("400", f"{target} :{sess.field(reason or 'Command was not confirmed')}")


def mode(sess, parts, line):
    if not _ready(sess, "MODE", parts):
        return
    target = parts[1]
    if not target.startswith('#'):
        if target.lower() != sess.user.nick.lower():
            sess.send_numeric("502", ":Cannot change mode for other users")
        elif len(parts) == 2:
            sess.send_numeric("221", "+")
        else:
            sess.send_numeric("501", ":Unknown MODE flag")
        return
    if len(parts) == 2:
        sess.send_numeric(numerics.RPL_CHANNELMODEIS, f"{target} +tn")
    elif parts[2] in ('+o', '+O', '+h'):
        if len(parts) < 4:
            sess.send_numeric(numerics.ERR_NEEDMOREPARAMS, "MODE :Not enough parameters")
        else:
            _moderate(sess, target, parts[3], f"/ds {parts[3]}")
    elif parts[2] in ('b', '+b') and len(parts) == 3:
        sess.send_numeric("368", f"{target} :End of channel ban list")
    else:
        sess.send_numeric("472", f"{parts[2]} :Unknown channel mode")


def topic(sess, parts, line):
    if not _ready(sess, "TOPIC", parts):
        return
    room_id = parts[1].lstrip('#')
    if not validate_room_id(room_id):
        sess.send_numeric(numerics.ERR_NOSUCHCHANNEL, f"#{room_id} :No such channel")
        return
    if len(parts) == 2:
        data = json.loads(sess.api.get_room(room_id))
        if not data.get('id'):
            sess.send_numeric(numerics.ERR_NOSUCHCHANNEL, f"#{room_id} :No such channel")
        else:
            sess.send_numeric(numerics.RPL_TOPIC, f"#{data['id']} :[{sess.field(data['nazev'])}] {sess.field(data['topic'] or '')}")
        return
    new_topic = ' '.join(parts[2:])
    if new_topic.startswith(':'):
        new_topic = new_topic[1:]
    data = json.loads(sess.api.set_topic(room_id, new_topic))
    code = str(data.get('code'))
    if code == '200':
        topic_text = sess.field(data.get('topic', new_topic))
        sess.send_raw(f":{sess.make_hostmask(sess.user.username, room_id)} TOPIC #{room_id} :{topic_text}\r\n")
    else:
        error = "482" if code == '403' else "400"
        sess.send_numeric(error, f"#{room_id} :{sess.field(data.get('message', 'Topic change failed'))}")


def kick(sess, parts, line):
    if _ready(sess, "KICK", parts, 3):
        reason = ' '.join(parts[3:]).lstrip(':')
        _moderate(sess, parts[1], parts[2], f"/kick {parts[2]} {reason}".strip())
