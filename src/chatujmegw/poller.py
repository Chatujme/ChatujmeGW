"""Background threads: per-connection message poller and thread janitor."""

import json
import random
import re
import socket
import threading
import time
import traceback as tb

from . import config, state
from . import textfilters
from .delivery import emit_chat
from .models import ChannelMember
from .util import log, sanitize_irc


class ThreadJanitor(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self)
        self.running = True
        self.daemon = True
        if config.DEBUG and config.VERBOSE_THREADS:
            log("ThreadJanitor initialized")

    def run(self):
        if config.DEBUG and config.VERBOSE_THREADS:
            log("ThreadJanitor started")
        while self.running:
            with state.threads_lock:
                thread_count = len(state.threads)
                for thread in state.threads[:]:
                    if not thread.is_alive() and thread._started.is_set():
                        state.threads.remove(thread)
                        if config.DEBUG and config.VERBOSE_THREADS:
                            log(f"ThreadJanitor purging {thread}")
                        thread_count -= 1
            if config.DEBUG and config.VERBOSE_THREADS:
                log(f"ThreadJanitor: all clear ({thread_count} threads)")
            time.sleep(5)

        # shutdown
        with state.threads_lock:
            for thread in state.threads:
                thread.running = False
        if config.DEBUG:
            log("ThreadJanitor shutdown")

    def start_threads(self):
        with state.threads_lock:
            try:
                for thread in state.threads:
                    if not thread._started.is_set():
                        thread.start()
            except Exception as e:
                log(f"Thread failed to start: {e}")


class MessagePoller(threading.Thread):
    def __init__(self, session):
        threading.Thread.__init__(self)
        self.session = session
        self.running = True
        self.daemon = True

    def run(self):
        while self.running and self.session.connection:
            if not self.session.ping_keepalive(time.time()):
                log(f"[TIMEOUT] {self.session.user.nick}: no PONG received within {self.session.user.pong_timeout}s, disconnecting")
                self.session.send_raw(f"ERROR :Closing link: PONG timeout ({self.session.user.pong_timeout}s)\r\n")
                self.session.parent.running = False
                self.session.connection = False
                try:
                    self.session.socket.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                return
            if len(self.session.channels) == 0:
                time.sleep(5)
                continue
            if not self.session.connection:
                return

            for channel in self.session.channels[:]:  # Copy list to allow modification during iteration
                try:
                    response = self.session.api.get_messages(channel.id, channel.last_id)
                    data = json.loads(response)
                    if channel not in self.session.channels or not isinstance(data, dict):
                        continue

                    # Debug: log every API response structure
                    if config.DEBUG >= 2:
                        log(f"[GET-MSGS] #{channel.id}: code={data.get('code', 'N/A')} mess_count={len(data.get('mess', []))}")

                    # Check if API returned an error code (kicked from room)
                    if 'code' in data:
                        error_code = int(data.get('code', 0))
                        # 403 = kicked/banned from room, 404 = room doesn't exist
                        if error_code in (403, 404):
                            error_msg = data.get('message', 'Unknown error')
                            if config.DEBUG:
                                log(f"[KICKED] Removed from #{channel.id}: {error_msg}")
                            self.session.send_raw(
                                f":{self.session.server_name} KICK #{channel.id} {self.session.user.nick} :{error_msg}\r\n"
                            )
                            # Remove from rooms list directly (part will fail since we're banned)
                            self.session.channels.remove(channel)
                        elif error_code == 401:
                            # Session expired - re-login and retry next poll
                            self.session.reauthenticate()
                        continue
                except Exception:
                    if config.DEBUG:
                        tb.print_exc()
                    continue

                try:
                    for message in sorted(data.get('mess', []), key=lambda row: int(row['id'])):
                        if channel not in self.session.channels:
                            break
                        if config.DEBUG >= 2:
                            log(f"[API MSG] id={message['id']} typ={message['typ']} nick={message['nick']} msg={message['zprava'][:50]}...")
                        if int(channel.last_id) >= int(message['id']):
                            continue
                        channel.advance(message)

                        # Skip messages from ourselves, but NOT system messages (typ 2)
                        # System messages should always be processed (kicks, joins, etc.)
                        if message["typ"] != 2:
                            if message['nick'].lower() == self.session.user.username.lower():
                                continue
                            if message['nick'].lower() == self.session.user.nick.lower():
                                continue

                        # Security: strip CR/LF from API-sourced fields before framing
                        # them into IRC lines, otherwise a newline in a message could
                        # inject a forged PRIVMSG/KICK/etc. into the client's stream
                        msg = textfilters.clean_message(message['zprava'], self.session.user.show_smiles)
                        msg = sanitize_irc(msg)
                        nick = sanitize_irc(message['nick'])
                        komu = sanitize_irc(str(message.get('komu', '')))

                        kind = message['typ']
                        if kind == 2:
                            self.handle_system_message(msg, channel)
                        elif kind in (0, 1, 3, 10):
                            target = f"#{channel.id}" if kind in (0, 10) else komu
                            if kind == 3 and self.session.user.settings_show_pm_from:
                                msg = f"[From room {message.get('rname', '')} #{message.get('rid', '')}] {msg}"
                            emit_chat(self.session, self.session.make_hostmask(nick, channel.id),
                                      "PRIVMSG", target, msg, action=kind == 10)

                except Exception as e:
                    if config.DEBUG:
                        tb.print_exc()

                if channel not in self.session.channels:
                    continue
                # Idler - use sayAgo from API (server-side idle time)
                say_ago = data.get('sayAgo', {})
                if not isinstance(say_ago, dict):
                    say_ago = {}
                try:
                    say_ago_seconds = int(say_ago.get('min', 0)) * 60 + int(say_ago.get('sec', 0))
                except (ValueError, TypeError):
                    say_ago_seconds = 0
                channel.say_ago_seconds = say_ago_seconds  # Store for STATUS command

                if self.session.user.idler_timer != 0 and self.session.user.idler_enable:
                    if config.DEBUG >= 2:
                        log(f"[IDLER] #{channel.id}: sayAgo={say_ago_seconds}s, timer={self.session.user.idler_timer}s")
                    # Send idler message when idle time reached
                    if say_ago_seconds >= self.session.user.idler_timer:
                        self.session.send_raw(
                            f":{self.session.server_name} NOTICE #{channel.id} :Idler message sent (idle {say_ago_seconds}s)\r\n"
                        )
                        channel.idler_last_sent = time.time()
                        self.session.send_text(random.choice(self.session.user.idler_text), channel.id, channel.id)

            # Away message repeater (every 30 min)
            if self.session.user.away_message:
                my_time = time.time()
                if (my_time - self.session.user.away_last_sent) >= self.session.user.away_interval:
                    for channel in self.session.channels:
                        self.session.send_text(self.session.user.away_message, channel.id, channel.id)
                    self.session.user.away_last_sent = my_time
                    self.session.send_raw(
                        f":{self.session.server_name} NOTICE {self.session.user.nick} :Away message repeated to all rooms\r\n"
                    )

            time.sleep(self.session.user.poll_interval)

    @staticmethod
    def _remove_member(channel, nick):
        """Drop a member from the cached roster (keeps NAMES/WHOIS/hostmask fresh)."""
        low = nick.lower()
        channel.members = [m for m in channel.members if m.nick.lower() != low]

    def handle_system_message(self, msg, channel, tags=""):
        """Convert confirmed Chatujme room events into IRC state changes."""
        text = re.sub(r'^\d{1,2}:\d{2}:\d{2}:\s*', '', msg)
        event = text[:config.MAX_MESSAGE_LENGTH]
        actor = r'Uživatel(?:ka)? ([\w-]+) '
        joined = re.fullmatch(actor + r'vstoupi(l|la) do místnosti\.?', event)
        left = re.match(actor + r'(odešel|odešla|byla? odstraněna?) z místnosti', event)
        kicked = re.match(actor + r'byla? vykopnuta? z místnosti\. Vykop(?:l|nul) (?:jej|ji) ([\w-]+) z důvodu: (.*)', event)
        transfer = re.fullmatch(actor + r'předala? správce ([\w-]+)\.?', event)
        auto = re.fullmatch(r'Byl automaticky vybrán nový dočasný správce: ([\w-]+)\.?', event)
        sess = self.session

        def send(nick, command):
            prefix = sess.make_hostmask(nick, channel.id) if nick else sess.server_name
            sess.send_raw(f"{tags}:{prefix} {command}\r\n")

        if joined:
            nick, ending = joined.groups()
            if any(m.nick.lower() == nick.lower() for m in channel.members):
                return
            member = ChannelMember()
            member.nick = nick
            member.sex = "girls" if ending == "la" else "boys"
            channel.members.append(member)
            send(nick, f"JOIN #{channel.id}")
        elif left or kicked:
            target = (left or kicked).group(1)
            if kicked:
                _, kicker, reason = kicked.groups()
                reason = reason[:-1] if reason.endswith('.') else reason
                send(kicker, f"KICK #{channel.id} {target} :{reason or 'No reason given'}")
            else:
                reason = 'Inactive' if left.group(2).startswith('byl') else 'Left'
                send(target, f"PART #{channel.id} :{reason}")
            self._remove_member(channel, target)
            if target.lower() == sess.user.nick.lower() and channel in sess.channels:
                sess.channels.remove(channel)
        elif transfer or auto:
            sender, target = transfer.groups() if transfer else (None, auto.group(1))
            for member in channel.members:
                if member.is_halfop and member.nick.lower() != target.lower():
                    send(sender, f"MODE #{channel.id} -h {member.nick}")
                member.is_halfop = member.nick.lower() == target.lower()
            send(sender, f"MODE #{channel.id} +h {target}")
            sess.send_names(channel.id)
        else:
            emit_chat(sess, sess.server_name, "NOTICE", f"#{channel.id}", text, tags=tags)
