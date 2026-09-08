"""Socket regressions for TLS admission and registration deadlines."""

import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from chatujmegw import config, server


class TestLoginDeadline(unittest.TestCase):
    def test_trickle_bytes_do_not_extend_registration_deadline(self):
        client, accepted = socket.socketpair()
        self.addCleanup(client.close)
        self.addCleanup(accepted.close)
        with mock.patch.object(config, 'LOGIN_TIMEOUT', 0.25):
            accepted.settimeout(config.LOGIN_TIMEOUT)
            handler = server.ClientConnection(accepted, ('127.0.0.1', 0))
            handler.start()
            self.addCleanup(handler.join, 1)
            client.settimeout(1)
            self.assertIn(b'NOTICE', client.recv(1024))
            end = time.monotonic() + 0.6
            while handler.is_alive() and time.monotonic() < end:
                try:
                    client.sendall(b'x')
                except OSError:
                    break
                time.sleep(0.025)
            still_running = handler.is_alive()
            client.close()
            handler.join(1)
            self.assertFalse(still_running, 'Trickle traffic kept pre-auth slot alive')


CHILD_SERVER = '''
import json
from pathlib import Path
import sys
import tests
from chatujmegw import config, server

directory = Path(sys.argv[1])
config.BIND = '127.0.0.1'
config.PORT = config.SSL_PORT = 0
config.DUAL_PORT_MODE = True
config.SSL_CERT = str(directory / 'cert.pem')
config.SSL_KEY = str(directory / 'key.pem')
config.LOGIN_TIMEOUT = 2
config.MAX_CLIENTS = int(sys.argv[2])
config.MAX_CONNECTIONS_PER_IP = int(sys.argv[3])
original = server.create_server_socket
ports = []
def create_socket(*args):
    listener = original(*args)
    ports.append(listener.getsockname()[1])
    if len(ports) == 2:
        pending = directory / 'ports.tmp'
        pending.write_text(json.dumps(ports))
        pending.replace(directory / 'ports.json')
    return listener
server.create_server_socket = create_socket
server.main()
'''


@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL needed for temporary TLS certificate')
class TestTlsListener(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cert_directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.cert_directory.cleanup)
        directory = Path(cls.cert_directory.name)
        subprocess.run([
            shutil.which('openssl'), 'req', '-x509', '-newkey', 'rsa:2048',
            '-nodes', '-keyout', str(directory / 'key.pem'),
            '-out', str(directory / 'cert.pem'), '-days', '1',
            '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
        ], check=True, capture_output=True)

    def start_server(self, max_clients=10, per_ip=20):
        directory = Path(self.cert_directory.name)
        ready = directory / 'ports.json'
        ready.unlink(missing_ok=True)
        self.process = subprocess.Popen([
            sys.executable, '-u', '-c', CHILD_SERVER, str(directory),
            str(max_clients), str(per_ip),
        ], cwd=Path(__file__).resolve().parents[1], stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, env={**os.environ, 'PYTHONIOENCODING': 'utf-8'})
        self.addCleanup(self.stop_server)
        deadline = time.monotonic() + 5
        while not ready.exists():
            if self.process.poll() is not None:
                self.fail(self.process.stderr.read().decode())
            if time.monotonic() >= deadline:
                self.fail('Server did not create listeners')
            time.sleep(0.01)
        self.plain_port, self.tls_port = json.loads(ready.read_text())
        self.context = ssl.create_default_context(cafile=str(directory / 'cert.pem'))

    def stop_server(self):
        self.process.terminate()
        self.process.communicate(timeout=5)

    def connect(self, port):
        connection = socket.create_connection(('127.0.0.1', port), timeout=0.6)
        self.addCleanup(connection.close)
        return connection

    def test_stalled_tls_does_not_block_plain_or_tls_clients(self):
        self.start_server()
        stalled = self.connect(self.tls_port)
        stalled.sendall(b'\x16')
        time.sleep(0.05)
        plain = self.connect(self.plain_port)
        self.assertIn(b'NOTICE', plain.recv(1024))
        secure = self.context.wrap_socket(self.connect(self.tls_port), server_hostname='localhost')
        self.addCleanup(secure.close)
        self.assertIn(b'NOTICE', secure.recv(1024))
        secure.sendall(b'PING :tls-test\r\n')
        self.assertIn(b'PONG', secure.recv(1024))

    def test_rate_limit_on_tls_port_never_sends_plaintext(self):
        self.start_server(per_ip=1)
        first = self.connect(self.plain_port)
        self.assertIn(b'NOTICE', first.recv(1024))
        rejected = self.connect(self.tls_port)
        self.assertEqual(b'', rejected.recv(1024))

    def test_stalled_tls_counts_towards_client_limit(self):
        self.start_server(max_clients=1)
        stalled = self.connect(self.tls_port)
        stalled.sendall(b'\x16')
        time.sleep(0.05)
        plain = self.connect(self.plain_port)
        self.assertIn(b'Server is full', plain.recv(1024))
        rejected = self.connect(self.tls_port)
        self.assertEqual(b'', rejected.recv(1024))

    def test_stalled_handshake_socket_is_closed_at_deadline(self):
        self.start_server()
        stalled = self.connect(self.tls_port)
        stalled.settimeout(3)
        self.assertEqual(b'', stalled.recv(1024))
        plain = self.connect(self.plain_port)
        self.assertIn(b'NOTICE', plain.recv(1024))

    def test_tls_handshake_and_registration_share_one_deadline(self):
        self.start_server()
        connection = self.connect(self.tls_port)
        time.sleep(1.2)
        secure = self.context.wrap_socket(connection, server_hostname='localhost')
        self.addCleanup(secure.close)
        self.assertIn(b'NOTICE', secure.recv(1024))
        secure.settimeout(1.3)
        self.assertEqual(b'', secure.recv(1024))
