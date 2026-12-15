"""IRCv3 history of public messages in currently joined Chatujme rooms."""

import json
import re
import uuid
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import NamedTuple

from . import textfilters
from .delivery import emit_chat

LIMIT = 30


def timestamp(epoch):
    value = datetime.fromtimestamp(float(epoch), timezone.utc)
    return value.isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def msgid(room_id, message_id):
    return f"chatujme-{int(room_id)}-{int(message_id)}"


class _Message(NamedTuple):
    id: int
    time: str
    nick: str
    text: str
    action: bool


def _messages(sess, room):
    payload = json.loads(sess.api.get_messages(room.id, 0))
    if not isinstance(payload, dict) or 'code' in payload or not isinstance(payload.get('mess'), list):
        raise ValueError("Missing chat history")
    result = []
    for row in payload['mess']:
        if not isinstance(row, dict) or row.get('typ') not in (0, 10, '0', '10'):
            continue
        if not isinstance(row.get('nick'), str) or not isinstance(row.get('zprava'), str):
            continue
        try:
            when = timestamp(row['cas'])
            identifier = int(row['id'])
        except (KeyError, ValueError, TypeError, OSError, OverflowError):
            continue
        text = textfilters.clean_message(row['zprava'], sess.user.show_smiles)
        if text and row['nick']:
            result.append(_Message(identifier, when, row['nick'], text, int(row['typ']) == 10))
    result.sort(key=lambda row: row.id)
    return result[-LIMIT:]


def _time_ref(ref):
    kind, _, value = ref.partition('=')
    if kind != 'timestamp' or len(value) != 24:
        raise ValueError("Expected timestamp")
    parsed = datetime.strptime(value, '%Y-%m-%dT%H:%M:%S.%fZ')
    if parsed.isoformat(timespec='milliseconds') + 'Z' != value:
        raise ValueError("Invalid timestamp")
    return value


def _reference(ref, room_id):
    if ref.startswith('timestamp='):
        return 'time', _time_ref(ref)
    match = re.fullmatch(rf'msgid=chatujme-{room_id}-([0-9]+)(?:\.[0-9]+)?', ref)
    if not match:
        raise ValueError("Invalid message reference")
    return 'id', int(match.group(1))


def _bounds(rows, ref):
    # Equal timestamps can cover multiple messages. Exclude all of them at a boundary.
    field, value = ref
    keys = [getattr(row, field) for row in rows]
    return bisect_left(keys, value), bisect_right(keys, value)


def _select(rows, subcmd, refs, limit):
    left, right = _bounds(rows, refs[0]) if refs else (0, 0)
    if subcmd == 'AROUND':
        start = max(0, min(left - limit // 2, len(rows) - limit))
        return rows[start:start + limit], len(rows) <= limit
    if subcmd == 'BETWEEN':
        end, start = _bounds(rows, refs[1])
        if left > end:
            rows = rows[start:left]
        else:
            rows = rows[right:end]
            return rows[:limit], len(rows) <= limit
    elif subcmd == 'BEFORE':
        rows = rows[:left]
    else:
        rows = rows[right:]
        if subcmd == 'AFTER':
            return rows[:limit], len(rows) <= limit
    return rows[-limit:], len(rows) <= limit


@contextmanager
def _batch(sess, kind, exhausted):
    if 'batch' not in sess.enabled_caps:
        yield []
        return
    token = uuid.uuid4().hex
    end = '@draft/chathistory-end ' if exhausted and 'message-tags' in sess.enabled_caps else ''
    sess.send_raw(f"{end}:{sess.server_name} BATCH +{token} {kind}\r\n")
    try:
        yield [f'batch={token}']
    finally:
        sess.send_raw(f":{sess.server_name} BATCH -{token}\r\n")


def _targets(sess, first, last, limit):
    low, high = sorted((first, last))
    targets = []
    for room in sess.channels[:]:
        epoch = getattr(room, 'latest_time', None)
        if epoch is None:
            continue
        when = timestamp(epoch)
        if low < when < high:
            targets.append((when, room.id))
    targets.sort()
    with _batch(sess, 'draft/chathistory-targets', len(targets) <= limit) as tags:
        prefix = f"@{tags[0]} " if tags else ''
        for when, room_id in (targets[:limit] if first < last else targets[-limit:]):
            sess.send_raw(f"{prefix}:{sess.server_name} CHATHISTORY TARGETS #{room_id} {when}\r\n")


def _reply(sess, room, rows, exhausted):
    target = f"#{room.id}"
    with _batch(sess, f"chathistory {target}", exhausted) as batch:
        for row in rows:
            tags = batch.copy()
            if 'server-time' in sess.enabled_caps:
                tags.append(f"time={row.time}")
            if 'message-tags' in sess.enabled_caps:
                tags.append(f"msgid={msgid(room.id, row.id)}")
            prefix = sess.make_hostmask(row.nick, room.id)
            emit_chat(sess, prefix, 'PRIVMSG', target, row.text, action=row.action,
                      tags=('@' + ';'.join(tags) + ' ') if tags else '')


def command(sess, parts, line):
    if not sess.user.login:
        sess.send_numeric("451", ":You have not registered")
        return
    if 'draft/chathistory' not in sess.enabled_caps:
        sess.send_numeric("421", "CHATHISTORY :Enable draft/chathistory first")
        return

    args = [p for p in parts[1:] if p]
    subcmd = args[0].upper() if args else '*'
    target = args[1] if len(args) > 1 else '*'

    def fail(code, reason):
        sess.send_raw(f":{sess.server_name} FAIL CHATHISTORY {code} {subcmd} {target} :{reason}\r\n")

    try:
        if subcmd not in ('TARGETS', 'LATEST', 'BEFORE', 'AFTER', 'AROUND', 'BETWEEN'):
            raise ValueError("Unknown subcommand")
        if len(args) != (5 if subcmd == 'BETWEEN' else 4):
            raise ValueError("Wrong number of parameters")
        count = args[-1]
        if count.startswith(':'):
            count = count[1:]
        if not count.isdecimal() or int(count) <= 0:
            raise ValueError("Expected a positive limit")
        limit = min(int(count), LIMIT)

        if subcmd == 'TARGETS':
            _targets(sess, _time_ref(args[1]), _time_ref(args[2]), limit)
            return
        room = sess.find_channel(target[1:]) if re.fullmatch(r'#[0-9]+', target) else None
        if not room:
            fail("INVALID_TARGET", "Join the channel first")
            return
        refs = [] if subcmd == 'LATEST' and args[2] == '*' else [
            _reference(ref, room.id) for ref in args[2:-1]]
    except ValueError as exc:
        fail("INVALID_PARAMS", str(exc))
        return

    try:
        rows = _messages(sess, room)
    except (ValueError, TypeError, OSError):
        fail("MESSAGE_ERROR", "Could not retrieve messages")
        return
    if not sess.user.login or sess.find_channel(room.id) is not room:
        fail("INVALID_TARGET", "No longer in channel")
        return
    selected, exhausted = _select(rows, subcmd, refs, limit)
    _reply(sess, room, selected, exhausted)
