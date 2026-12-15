"""IRC session: connection state, login lifecycle, room membership, command dispatch."""

import http.cookiejar
import json
import socket
import threading
import time
import traceback as tb
import urllib.request

from . import capabilities, commands, config, history, monitor, numerics, state
from .api import ChatujmeAPI
from .models import Channel, ChannelMember, User
from .numerics import MOTD_LINES
from .util import log, sanitize_irc, sanitize_log


class ClientSession:
    def __init__(self, sock, address, handler):
        self.socket = sock
        self.address = address
        self.user = User()
        self.server_name = config.SERVER_NAME
        self.api = ChatujmeAPI(self)
        self.connection = True
        self.channels = []
        self.parent = handler
        self.cap_negotiating = False
        self.enabled_caps = set()
        self.cap_version = 0
        self.sasl_account = None
        self.sasl_buffer = None
        self.monitor_lock = threading.Lock()
        self.monitored = {}
        self.send_lock = threading.Lock()
        self.auth_attempted = False  # guards against double login (NICK/USER/PASS + CAP END)

    # --- outgoing IRC lines ---

    def send_numeric(self, code, msg):
        """Send IRC numeric reply"""
        line = f":{self.server_name} {code} {self.user.nick or '*'} {msg}\r\n"
        self.send_raw(line)

    def send_numeric_list(self, code, prefix, items, sep=' '):
        """Split replies at item boundaries, reserving room for prefix and CRLF."""
        header = f":{self.server_name} {code} {self.user.nick or '*'} {prefix}\r\n"
        budget = config.MAX_LINE_LENGTH - len(header.encode('utf-8'))
        chunk = []
        size = 0
        for item in items:
            length = len(item.encode('utf-8'))
            if chunk and size + 1 + length > budget:
                self.send_numeric(code, prefix + sep.join(chunk))
                chunk, size = [], 0
            size += length + bool(chunk)
            chunk.append(item)
        self.send_numeric(code, prefix + sep.join(chunk))

    def send_raw(self, msg):
        """Send a raw IRC line, byte-capped to the RFC 1459 512-byte limit."""
        if config.DEBUG:
            log(f">> {msg.strip()}")
        data = msg.encode('utf-8')
        # RFC 1459: a line is at most 512 bytes including CRLF. Cap on bytes, not
        # characters (a line of 'é' is twice as long in bytes), without splitting a
        # multibyte char at the boundary.
        # IRCv3 tags have a separate allowance.
        limit = config.MAX_LINE_LENGTH
        if data.startswith(b'@'):
            limit += data.find(b' ') + 1
        if len(data) > limit:
            body = data[:-2] if data.endswith(b"\r\n") else data
            body = body[:limit - 2]
            # trailing bytes may be a truncated multibyte sequence - drop them
            body = body.decode('utf-8', errors='ignore').encode('utf-8')
            data = body + b"\r\n"
        try:
            # Lock + sendall: two threads (parse + MessagePoller) share this socket;
            # a bare send() may write partially and interleave lines
            with self.send_lock:
                self.socket.sendall(data)
        except Exception as e:
            if config.DEBUG:
                log(f"Send error: {e}")

    # --- login lifecycle ---

    def ping_keepalive(self, now):
        """Send periodic PING; returns False when the client missed the PONG deadline."""
        user = self.user
        if user.pending_ping_token is not None:
            # PING in flight - no new one until PONG arrives or deadline passes
            return (now - user.last_ping_sent) < user.pong_timeout
        if (now - user.last_ping_sent) >= user.ping_interval:
            ping_token = str(int(now))
            self.send_raw(f"PING :{ping_token}\r\n")
            user.last_ping_sent = now
            user.pending_ping_token = ping_token
        return True

    def reauthenticate(self):
        """Re-authenticate after session expiry (silent - no duplicate welcome)."""
        self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Session expired, attempting re-login...\r\n")
        self.user.login = self.authenticate(silent=True)
        if self.user.login:
            self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Re-login successful\r\n")
        else:
            self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Re-login failed, retrying later\r\n")
            time.sleep(10)
        return self.user.login

    def try_login(self):
        """Single guarded login entry point for NICK/USER/PASS/CAP END.

        Only attempts once per credential set, so the classic client sequence
        (NICK+USER+PASS then CAP END) doesn't fire authenticate() twice - which
        would relay the 2FA notice twice and burn two account login attempts.
        A newly supplied credential resets the guard (see reset_auth).
        """
        if self.user.login or self.cap_negotiating or self.auth_attempted:
            return
        if not (self.user.password and self.user.nick and self.user.username):
            return
        self.auth_attempted = True
        if self.sasl_account:
            self.user.nick = self.user.username = self.sasl_account
            self.sasl_account = None
            self.user.login = True
            self.send_welcome()
        else:
            self.user.login = self.authenticate()

    def reset_auth(self):
        """A credential (re)arrived - allow one more login attempt."""
        self.auth_attempted = False

    def authenticate(self, silent=False):
        if not self.user.username or not self.user.nick or not self.user.password:
            if config.DEBUG:
                log(f"[LOGIN] Missing credentials: user={self.user.username}, nick={self.user.nick}")
            return False

        # Rate-limit login attempts: each hits the upstream check-login endpoint,
        # so an unthrottled client could brute-force passwords / amplify to the API
        if not self.command_allowed():
            self.send_raw(f":{self.server_name} NOTICE * :Too many login attempts. Slow down.\r\n")
            return False

        if config.DEBUG:
            log(f"[LOGIN] Attempting login for {self.user.username}")

        # Security: Use fresh in-memory cookies for each login (no file storage)
        self.user.cookie_jar = http.cookiejar.CookieJar()
        self.user.url_fetcher = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.user.cookie_jar)
        )

        try:
            response = self.api.authenticate(self.user.username, self.user.password)
            if config.DEBUG:
                log(f"[LOGIN] API response: {response[:200]}")  # sanitize_log handles password masking
            data = json.loads(response)

            # Security: Safe access to API response fields
            code = data.get('code', 0)
            message = data.get('message', 'Unknown error')

            if code in (200, 201):
                # Bind the session to the API-confirmed identity, not the client's
                # chosen NICK. Otherwise a client could log in as one account but set
                # someone else's nick and, via the JOIN ghost mechanism, force-close
                # that victim's connection (active_connections is keyed by nick).
                canonical = data.get('username')
                if canonical:
                    self.user.nick = canonical
                    self.user.username = canonical
                # Ghost mechanism deferred to JOIN (probes would kill real connections)
                if not silent:
                    self.send_welcome()
                log(f"User logged in: {self.user.username}")
                return True
            # 401 = bad credentials, 403 = 2FA required, anything else - relay server message
            if not silent:
                self.send_numeric(numerics.ERR_NOLOGIN, f"{self.user.username} :{self.field(message)}")
            return False
        except Exception as e:
            log(f"[LOGIN] Error: {e}")
            if config.DEBUG:
                tb.print_exc()
            return False

    def send_welcome(self):
        """Send proper RFC-compliant welcome sequence"""
        nick = self.user.nick

        # 001 RPL_WELCOME
        self.send_numeric(numerics.RPL_WELCOME, f":Welcome to Chatujme.cz IRC Gateway {nick}!{nick}@{self.server_name}")
        # 002 RPL_YOURHOST
        self.send_numeric(numerics.RPL_YOURHOST, f":Your host is {self.server_name}, running ChatujmeGW v{config.VERSION}")
        # 003 RPL_CREATED
        self.send_numeric(numerics.RPL_CREATED, ":This server was created for Chatujme.cz")
        # 004 RPL_MYINFO
        self.send_numeric(numerics.RPL_MYINFO, f"{self.server_name} ChatujmeGW-{config.VERSION} o o")
        capabilities.send_isupport(self)

        # MOTD
        self.send_numeric(numerics.RPL_MOTDSTART, f":- {self.server_name} Message of the Day -")
        for line in MOTD_LINES:
            formatted = line.format(user=self.user.username, sex=self.user.sex, host=self.server_name, version=config.VERSION)
            self.send_numeric(numerics.RPL_MOTD, f":- {formatted}")
        self.send_numeric(numerics.RPL_ENDOFMOTD, ":End of /MOTD command")

        # Request client version via CTCP VERSION
        self.send_raw(f":{self.server_name} PRIVMSG {self.user.nick} :\x01VERSION\x01\r\n")

    # --- room membership ---

    def find_channel(self, channel_id):
        """Return the joined Channel with this id, or None."""
        try:
            cid = int(channel_id)
        except (ValueError, TypeError):
            return None
        for channel in self.channels:
            if cid == int(channel.id):
                return channel
        return None

    def in_channel(self, channel_id):
        return self.find_channel(channel_id) is not None

    def fetch_channel_members(self, channel_id, *, joining=None):
        """Fetch member list from the API; refresh the joined channel's members.

        On API failure get-users returns an error object ({code: 500}), not a
        list - treat anything that isn't a list as "no data" so the poller and
        NAMES/WHOIS don't crash on it.
        """
        try:
            data = json.loads(self.api.get_users(channel_id))
            if not isinstance(data, list):
                return []
            members = [self._make_member(entry) for entry in data]
        except (ValueError, KeyError, TypeError, OSError):
            return []

        channel = joining or self.find_channel(channel_id)
        if channel:
            channel.members = members
            if joining is None:
                monitor.refresh(self)

        return data

    @staticmethod
    def _make_member(entry):
        member = ChannelMember()
        member.nick = sanitize_irc(entry["nick"])
        member.sex = sanitize_irc(entry["sex"])
        member.is_owner = bool(entry.get("isOwner"))
        member.is_op = bool(entry.get("isOP"))
        member.is_halfop = bool(entry.get("isHalfOP"))
        return member

    @staticmethod
    def field(value):
        """Sanitize an API-sourced string before framing it into an IRC line.

        CR/LF in a room name, topic, nick etc. would otherwise let a peer inject
        forged IRC lines into another user's client stream (the poller does the
        same for async messages).
        """
        return sanitize_irc(str(value))

    def send_names(self, channel_id, refresh=True):
        """Send RPL_NAMREPLY / RPL_ENDOFNAMES with fresh member data."""
        channel = self.find_channel(channel_id)
        if not channel:
            return
        if refresh:
            self.fetch_channel_members(channel_id)
        members = channel.members[:]
        names = [self.membership_prefix(m.roles()) + m.nick for m in members]
        if not any(m.nick.lower() == self.user.nick.lower() for m in members):
            names.append(self.user.nick)
        self.send_numeric_list(numerics.RPL_NAMREPLY, f"= #{channel_id} :", names)
        self.send_numeric(numerics.RPL_ENDOFNAMES, f"#{channel_id} :End of /NAMES list")

    def part_channel(self, channel_id, notify_client=True):
        channel = self.find_channel(channel_id)
        if channel:
            self.channels.remove(channel)
        if notify_client:
            self.send_raw(f":{self.user.nick} PART #{channel_id}\r\n")
            monitor.refresh(self)
        # Always try to notify server about leaving
        try:
            self.api.part(channel_id)
        except Exception as e:
            if config.DEBUG:
                log(f"[PART] Error notifying server: {e}")

    def join_channel(self, channel_id):
        if self.in_channel(channel_id):
            return
        data = self.api.join(channel_id)

        if config.DEBUG:
            log(f"JOIN to {channel_id}: {data}")

        # Security: Safe access to API response
        code = data.get('code', 0)

        if code == 403:
            # Banned from channel - send both RFC error and NOTICE with detailed message
            ban_msg = data.get('message', 'Cannot join channel')
            self.send_numeric(numerics.ERR_BANNEDFROMCHAN, f"#{data.get('id', channel_id)} :Cannot join channel (+b)")
            self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :{ban_msg}\r\n")
        elif code == 404:
            self.send_numeric(numerics.ERR_NOSUCHCHANNEL, f"#{channel_id} :No such channel")
            self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :{data.get('message', 'Room does not exist')}\r\n")
        elif code != 200:
            # Unknown error code - show as notice
            err_msg = data.get('message', f'Unknown error (code {code})')
            self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Error joining #{channel_id}: {err_msg}\r\n")
        else:
            # Snapshot before acknowledging JOIN. Later polls only skip IDs already seen.
            channel = Channel()
            channel.id = int(data['id'])
            channel.idler_last_sent = time.time()
            try:
                snapshot = json.loads(self.api.get_messages(channel.id, 0))
                if not isinstance(snapshot, dict) or not isinstance(snapshot.get('mess'), list) or 'code' in snapshot:
                    raise ValueError('Missing initial message list')
                for message in sorted(snapshot['mess'], key=lambda row: int(row['id'])):
                    channel.advance(message)
            except (OSError, ValueError, KeyError, TypeError):
                self.send_numeric("400", f"JOIN #{channel_id} :Could not load messages, retry JOIN")
                with state.active_connections_lock:
                    prior = state.active_connections.get(self.user.nick.lower())
                    shared = prior and prior.instance and prior.instance.in_channel(channel.id)
                if not shared:
                    self.part_channel(channel.id, notify_client=False)
                return

            # Ghost: activate connection and kill duplicates on first real JOIN
            nick_lower = self.user.nick.lower()
            with state.active_connections_lock:
                old_handler = state.active_connections.get(nick_lower)
                if old_handler is not None and old_handler is not self.parent:
                    old_handler.running = False
                    if old_handler.instance:
                        old_handler.instance.connection = False
                        # Old cleanup must not part channels the new session is (re)joining
                        old_handler.instance.channels = []
                state.active_connections[nick_lower] = self.parent

            if old_handler is not None and old_handler is not self.parent:
                log(f"[GHOST] Closing old connection for {self.user.nick} (new JOIN from {self.address})")
                # A slow peer may hold send_lock for 300s; never wait for it while
                # replacing a session. shutdown also wakes its blocking recv.
                try:
                    old_handler.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    old_handler.socket.close()
                except OSError:
                    pass

            self.fetch_channel_members(channel.id, joining=channel)
            self.send_raw(f":{self.user.nick}!{self.user.nick}@{self.server_name} JOIN #{channel.id}\r\n")
            self.send_numeric(numerics.RPL_TOPIC, f"#{channel.id} :[{self.field(data['nazev'])}] {self.field(data['topic'] or '')}")
            self.channels.append(channel)
            self.send_names(channel.id, refresh=False)
            monitor.refresh(self)
            if 'away-notify' in self.enabled_caps:
                for member in channel.members:
                    self.notify_joined_away(member.nick, channel.id)

    # --- helpers ---

    def away_for(self, nick):
        with state.active_connections_lock:
            handler = state.active_connections.get(nick.lower())
        peer = handler.instance if handler else None
        if peer and peer.connection and peer.user.login and any(
                peer.in_channel(channel.id) for channel in self.channels[:]):
            return peer.user.away_message
        return None

    def notify_joined_away(self, nick, channel_id):
        if 'away-notify' not in self.enabled_caps or nick.lower() == self.user.nick.lower():
            return
        message = self.away_for(nick)
        if message:
            self.send_raw(f":{self.make_hostmask(nick, channel_id)} AWAY :{self.field(message)}\r\n")

    def echo_tags(self):
        if "server-time" in self.enabled_caps:
            return f"@time={history.timestamp(time.time())} "
        return ""

    def message_tags(self, channel_id, message):
        tags = []
        if "server-time" in self.enabled_caps and message.get("cas") is not None:
            try:
                tags.append("time=" + history.timestamp(message["cas"]))
            except (TypeError, ValueError, OverflowError, OSError):
                pass
        if "message-tags" in self.enabled_caps:
            tags.append("msgid=" + history.msgid(channel_id, message["id"]))
        return "@" + ";".join(tags) + " " if tags else ""

    def make_hostmask(self, nick, channel_id):
        """Create nick!user@host format with sex info"""
        try:
            channel = self.find_channel(channel_id)
            if channel:
                for member in channel.members:
                    if member.nick == nick:
                        return f"{nick}!{nick}@{member.sex}"
            return f"{nick}!{nick}@users"
        except Exception:
            return f"{nick}!{nick}@users"

    def membership_prefix(self, member):
        """Channel membership prefix (modern IRC spec): @ op, % halfop, + voice."""
        prefix = ''
        if member.get('isOwner') or member.get('isOP'):
            prefix += '@'
        if member.get('isHalfOP'):
            prefix += '%'
        if member.get('sex') == "girls":
            prefix += '+'
        return prefix if 'multi-prefix' in self.enabled_caps else prefix[:1]

    def send_text(self, text, room_id, target, *, quiet=False):
        # Rate limit only for messages to rooms (not internal calls)
        if not self.command_allowed():
            if not quiet:
                self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Rate limit exceeded. Slow down.\r\n")
            return {"code": 429, "message": "Rate limited"}
        try:
            response = self.api.post_text(room_id, text, target)
            return json.loads(response)
        except Exception:
            return {"code": 500, "message": "Delivery was not confirmed"}

    def command_allowed(self):
        """Check if command rate limit exceeded. Returns True if allowed."""
        now = time.time()
        # Clean old entries (older than 1 second)
        self.user.command_timestamps = [t for t in self.user.command_timestamps if now - t < 1.0]
        if len(self.user.command_timestamps) >= config.MAX_COMMANDS_PER_SECOND:
            return False
        self.user.command_timestamps.append(now)
        return True

    # --- incoming IRC lines ---

    def feed(self, data):
        if not data:
            self.connection = False
            return 2

        lines = data.replace("\r\n", "\n").split("\n")
        for line in lines:
            line = line.lstrip()
            if not line:
                continue

            # The web API has no path for client-only tags (CLIENTTAGDENY=*).
            if line.startswith('@'):
                tags, _, line = line.partition(' ')
                if len(tags[1:].encode('utf-8')) > config.MAX_TAG_LENGTH:
                    self.send_numeric("417", ":Input line was too long")
                    continue
                line = line.lstrip(' ')
                if not line:
                    continue

            # Security: Limit line length
            if len(line) > config.MAX_LINE_LENGTH:
                log(f"[SECURITY] Line too long from {self.address} ({len(line)} chars), truncating")
                line = line[:config.MAX_LINE_LENGTH]

            head, marker, trailing = line.partition(' :')
            parts = [part for part in head.split(' ') if part]
            if marker:
                parts.append(':' + trailing)
            command = parts[0].upper()
            if command == 'TAGMSG' and 'message-tags' in self.enabled_caps:
                # With no remaining client tags there is no message to forward.
                continue

            if config.DEBUG:
                log("<< AUTHENTICATE ***" if command == "AUTHENTICATE" else f"<< {sanitize_log(line)}")

            # Rate limit commands that hit the Chatujme API (messages are limited in send_text)
            if command in commands.RATE_LIMITED and not self.command_allowed():
                self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Rate limit exceeded. Slow down.\r\n")
                continue

            handler = commands.HANDLERS.get(command)
            if handler:
                # A malformed upstream API response inside a handler must not tear
                # down the whole client connection - contain it to this command
                try:
                    handler(self, parts, line)
                except Exception:
                    if config.DEBUG:
                        tb.print_exc()
                    if command != 'NOTICE':
                        self.send_raw(f":{self.server_name} NOTICE {self.user.nick} :Error processing {command}\r\n")
            else:
                self.send_numeric(numerics.ERR_UNKNOWNCOMMAND, f"{command} :Unknown command")
