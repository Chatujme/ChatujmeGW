"""IRCv3 capability negotiation and IRC server feature advertisement."""

from . import config, history, monitor, sasl
from .delivery import MAX_TARGETS

SUPPORTED_CAPS = (
    "away-notify", "multi-prefix", "echo-message", "server-time",
    "message-tags", "cap-notify", "batch", "draft/chathistory",
)


def send_isupport(sess):
    sess.send_numeric(
        "005",
        f"PREFIX=(ohv)@%+ CHANTYPES=# CASEMAPPING=ascii NICKLEN={config.MAX_NICK_LENGTH} "
        f"WHOX MONITOR={monitor.LIMIT} CHATHISTORY={history.LIMIT} MSGREFTYPES=msgid,timestamp "
        f"TARGMAX=PRIVMSG:{MAX_TARGETS},NOTICE:{MAX_TARGETS},WHOIS:1,USERHOST:5 "
        "CLIENTTAGDENY=* :are supported by this server",
    )


def cap(sess, parts, line):
    args = [p for p in parts[1:] if p]
    command = args.pop(0).upper() if args else "*"
    nick = sess.user.nick or "*"
    prefix = f":{sess.server_name} CAP {nick}"
    enabled = sess.enabled_caps
    version = sess.cap_version
    available = SUPPORTED_CAPS + ("sasl",) if sasl.available(sess) else SUPPORTED_CAPS

    if command in ("LS", "REQ") and not sess.user.login:
        sess.cap_negotiating = True

    if command == "LS" and len(args) <= 1:
        requested = args[0].lstrip(":") if args else "0"
        if requested.isascii() and requested.isdecimal():
            ls_version = int(requested)
            sess.cap_version = max(version, ls_version)
            if sess.cap_version >= 302:
                sess.enabled_caps = enabled | {"cap-notify"}
            advertised = " ".join(
                "sasl=PLAIN" if name == "sasl" and ls_version >= 302 else name
                for name in available
            )
            sess.send_raw(f"{prefix} LS :{advertised}\r\n")
            return

    elif command == "LIST" and not args:
        caps = " ".join(name for name in available if name in enabled)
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
                if name not in available or (disable and name == "cap-notify" and version >= 302):
                    sess.send_raw(f"{prefix} NAK :{names}\r\n")
                    return
                if disable:
                    updated.discard(name)
                else:
                    updated.add(name)
            sess.send_raw(f"{prefix} ACK :{names}\r\n")
            sess.enabled_caps = updated
            if "sasl" in enabled and "sasl" not in updated:
                sasl.abort_pending(sess)
            return

    elif command == "END" and not args:
        if not sess.user.login:
            sasl.abort_pending(sess)
            sess.cap_negotiating = False
            sess.try_login()
        return

    sess.send_raw(f":{sess.server_name} 410 {nick} {command} :Invalid CAP command\r\n")
