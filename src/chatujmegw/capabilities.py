"""IRCv3 capability negotiation and IRC server feature advertisement."""

from . import config

SUPPORTED_CAPS = (
    "away-notify", "multi-prefix", "echo-message", "server-time",
    "message-tags", "cap-notify",
)


def send_isupport(sess):
    sess.send_numeric(
        "005",
        f"PREFIX=(ohv)@%+ CHANTYPES=# CASEMAPPING=ascii NICKLEN={config.MAX_NICK_LENGTH} "
        "WHOX MONITOR=100 :are supported by this server",
    )


def cap(sess, parts, line):
    args = [p for p in parts[1:] if p]
    command = args.pop(0).upper() if args else "*"
    nick = sess.user.nick or "*"
    prefix = f":{sess.server_name} CAP {nick}"
    enabled = getattr(sess, "enabled_caps", set())
    version = getattr(sess, "cap_version", 0)

    if command in ("LS", "REQ") and not sess.user.login:
        sess.cap_negotiating = True

    if command == "LS" and len(args) <= 1:
        requested = args[0].lstrip(":") if args else "0"
        if requested.isascii() and requested.isdecimal():
            sess.cap_version = max(version, int(requested))
            if sess.cap_version >= 302:
                sess.enabled_caps = enabled | {"cap-notify"}
            sess.send_raw(f"{prefix} LS :{' '.join(SUPPORTED_CAPS)}\r\n")
            return

    elif command == "LIST" and not args:
        caps = " ".join(name for name in SUPPORTED_CAPS if name in enabled)
        sess.send_raw(f"{prefix} LIST :{caps}\r\n")
        return

    elif command == "REQ":
        names = " ".join(args)
        if names.startswith(":"):
            names = names[1:]
        requested = names.split()
        if requested:
            # One rejected capability must leave the entire previous set intact.
            updated = enabled.copy()
            for item in requested:
                disable = item.startswith("-")
                name = item[1:] if disable else item
                if name not in SUPPORTED_CAPS or (disable and name == "cap-notify" and version >= 302):
                    sess.send_raw(f"{prefix} NAK :{names}\r\n")
                    return
                if disable:
                    updated.discard(name)
                else:
                    updated.add(name)
            sess.send_raw(f"{prefix} ACK :{names}\r\n")
            sess.enabled_caps = updated
            return

    elif command == "END" and not args:
        if not sess.user.login:
            sess.cap_negotiating = False
            sess.try_login()
        return

    sess.send_raw(f":{sess.server_name} 410 {nick} {command} :Invalid CAP command\r\n")
