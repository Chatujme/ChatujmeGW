"""IRC user queries scoped to this client's joined rooms."""

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Dict

from . import numerics


@dataclass
class VisibleUser:
    nick: str
    host: str
    rooms: Dict[str, str] = field(default_factory=dict)

    @property
    def realname(self):
        return {"boys": "Male user", "girls": "Female user"}.get(self.host, "User")


def visible_users(sess):
    """Snapshot the shared roster once, with per-room membership prefixes."""
    users = {}
    channels = sess.channels[:]
    if not sess.user.login:
        return users

    for channel in channels:
        room = f"#{channel.id}"
        for member in channel.members[:]:
            nick = sess.field(member.nick)
            if not nick:
                continue
            key = nick.lower()
            if key not in users:
                users[key] = VisibleUser(nick, sess.field(member.sex) or "users")
            users[key].rooms[room] = sess.membership_prefix({
                "sex": member.sex,
                "isOwner": getattr(member, "is_owner", False),
                "isOP": getattr(member, "is_op", False),
                "isHalfOP": getattr(member, "is_halfop", False),
            })

    # The client is online even before the first JOIN or during a roster refresh.
    own = users.setdefault(sess.user.nick.lower(), VisibleUser(sess.user.nick, sess.server_name))
    for channel in channels:
        own.rooms.setdefault(f"#{channel.id}", "")
    return users


def away_message(sess, nick):
    if nick.lower() == sess.user.nick.lower():
        return sess.user.away_message
    lookup = getattr(sess, "away_for", None)
    return lookup(nick) if lookup else None


def requested_users(sess, parts, limit=None):
    """Look up names in request order, including a trailing list of names."""
    names = " ".join(part.lstrip(":") for part in parts[1:]).split()
    if not names:
        sess.send_numeric(numerics.ERR_NEEDMOREPARAMS, f"{parts[0].upper()} :Not enough parameters")
        return None
    users = visible_users(sess)
    return [users[name.lower()] for name in names[:limit] if name.lower() in users]


def ison(sess, parts, line):
    users = requested_users(sess, parts)
    if users is not None:
        sess.send_numeric_list("303", ":", [user.nick for user in users])


def _whox(sess, user, room, flags, request):
    fields, _, token = request.partition(",")
    if not (token.isascii() and token.isdigit() and len(token) <= 3):
        token = "0"
    # WHOX has a fixed reply order, regardless of the order in the request.
    values = {
        "t": token, "c": room, "u": user.nick, "i": "255.255.255.255",
        "h": user.host, "s": sess.server_name, "n": user.nick, "f": flags,
        "d": "0", "l": "0", "a": user.nick, "o": "n/a", "r": ":" + user.realname,
    }
    result = " ".join(value for key, value in values.items() if key in fields)
    if result:
        sess.send_numeric("354", result)


def who(sess, parts, line):
    mask = parts[1].lstrip(":") if len(parts) > 1 else "*"
    options = parts[2].lstrip(":") if len(parts) > 2 else ""
    filters, extended, fields = options.partition("%")
    room = None
    if mask.startswith("#") or (mask.isdigit() and mask != "0"):
        channel = sess.find_channel(mask.lstrip("#"))
        if channel is None:
            sess.send_numeric(numerics.RPL_ENDOFWHO, f"{mask} :End of /WHO list")
            return
        room = f"#{channel.id}"
        sess.fetch_channel_members(channel.id)

    pattern = "*" if mask == "0" else mask.lower()
    # Room moderators are not IRC operators, so the operator-only query is empty.
    if "o" not in filters:
        for key, user in visible_users(sess).items():
            if room:
                if room not in user.rooms:
                    continue
                target = room
            else:
                if not fnmatchcase(key, pattern):
                    continue
                target = next(iter(user.rooms), "*")
            flags = ("G" if away_message(sess, user.nick) else "H") + user.rooms.get(target, "")
            if extended:
                _whox(sess, user, target, flags, fields)
            else:
                sess.send_numeric(
                    numerics.RPL_WHOREPLY,
                    f"{target} {user.nick} {user.host} {sess.server_name} {user.nick} {flags} :0 {user.realname}",
                )
    sess.send_numeric(numerics.RPL_ENDOFWHO, f"{mask} :End of /WHO list")
