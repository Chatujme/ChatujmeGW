"""Chatujme post acknowledgements and outgoing IRC chat frames."""

import re

from . import config
from .util import sanitize_irc, validate_room_id

MAX_TARGETS = 4


def accepted(result, room_id=None):
    """The post-text endpoint acknowledges a successful post with the room ID."""
    if not isinstance(result, dict) or 'code' in result:
        return False
    value = str(result.get('id', ''))
    if not value.isdecimal() or not validate_room_id(value):
        return False
    return room_id is None or (validate_room_id(room_id) and int(value) == int(room_id))


def emit_chat(sess, prefix, command, target, text, *, action=False, tags=''):
    """Keep UTF-8 characters and CTCP wrappers intact in each IRC line."""
    head = f":{sanitize_irc(prefix)} {command} {sanitize_irc(target)} :"
    tail = "\r\n"
    if action:
        head += "\x01ACTION "
        tail = "\x01" + tail

    # IRCv3 tags have their own allowance outside the traditional line limit.
    budget = config.MAX_LINE_LENGTH - len((head + tail).encode('utf-8'))
    data = sanitize_irc(text).encode('utf-8')
    offset = 0
    part = 1
    while offset < len(data) and budget > 0:
        chunk = data[offset:offset + budget].decode('utf-8', errors='ignore')
        if not chunk:
            break
        frame_tags = tags
        if part > 1 and 'msgid=' in tags:
            frame_tags = re.sub(r'([@;]msgid=[^; ]+)', rf'\g<1>.{part}', tags)
        sess.send_raw(f"{frame_tags}{head}{chunk}{tail}")
        offset += len(chunk.encode('utf-8'))
        part += 1
