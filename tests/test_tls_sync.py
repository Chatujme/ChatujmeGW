"""Certificate validation and replacement with a real temporary certificate."""

import os
from pathlib import Path
import shutil
import ssl
import subprocess
import tempfile
import unittest
from unittest import mock

from scripts import sync_tls


@unittest.skipUnless(shutil.which('openssl'), 'OpenSSL required')
class TestCertificateSync(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.directory.cleanup)
        root = Path(cls.directory.name)
        cls.ca = root / 'cert.pem'
        key = root / 'key.pem'
        subprocess.run([
            'openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
            '-keyout', str(key), '-out', str(cls.ca), '-days', '2',
            '-subj', '/CN=localhost', '-addext', 'subjectAltName=DNS:localhost',
        ], check=True, capture_output=True)
        cls.bundle = cls.ca.read_bytes() + key.read_bytes()

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.target = self.root / 'certs' / 'server.pem'
        self.restarts = 0
        self.fail_restart = False
        self.response = self.bundle
        run = subprocess.run

        def execute(args, **kwargs):
            if args[0] == 'ssh':
                return subprocess.CompletedProcess(args, 0, stdout=self.response)
            if args[0] == 'docker':
                self.restarts += 1
                if self.fail_restart and self.restarts == 1:
                    raise subprocess.CalledProcessError(1, args)
                return subprocess.CompletedProcess(args, 0)
            return run(args, **kwargs)

        patches = [
            mock.patch.object(sync_tls, '__file__', str(self.root / 'scripts' / 'sync_tls.py')),
            mock.patch.object(subprocess, 'run', side_effect=execute),
            mock.patch.object(subprocess, 'check_output', return_value='999'),
            mock.patch.object(sync_tls, 'wait_healthy'),
            mock.patch.object(os, 'chown', create=True),
            mock.patch.dict(os.environ, {
                'CHATUJMEGW_TLS_SOURCE': 'certificates.example',
                'CHATUJMEGW_TLS_IDENTITY': str(self.root / 'source_key'),
                'CHATUJMEGW_TLS_HOSTNAME': 'localhost',
                'SSL_CERT_FILE': str(self.ca),
            }),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_first_install_and_unchanged_certificate_do_not_restart(self):
        sync_tls.main()
        self.assertEqual(self.bundle, self.target.read_bytes())
        sync_tls.main()
        self.assertEqual(0, self.restarts)

    def test_changed_certificate_restarts_once(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'previous certificate')
        sync_tls.main()
        self.assertEqual(self.bundle, self.target.read_bytes())
        self.assertEqual(1, self.restarts)

    def test_hostname_mismatch_preserves_certificate(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'previous certificate')
        with mock.patch.dict(os.environ, {'CHATUJMEGW_TLS_HOSTNAME': 'wrong.example'}):
            with self.assertRaises(subprocess.CalledProcessError):
                sync_tls.main()
        self.assertEqual(b'previous certificate', self.target.read_bytes())
        self.assertEqual(0, self.restarts)

    def test_missing_private_key_is_rejected(self):
        self.response = self.ca.read_bytes()
        with self.assertRaises(ssl.SSLError):
            sync_tls.main()
        self.assertFalse(self.target.exists())
        self.assertEqual([], list(self.target.parent.iterdir()))

    def test_unchanged_certificate_is_still_validated(self):
        self.target.parent.mkdir()
        self.target.write_bytes(self.bundle)
        with mock.patch.dict(os.environ, {'CHATUJMEGW_TLS_HOSTNAME': 'wrong.example'}):
            with self.assertRaises(subprocess.CalledProcessError):
                sync_tls.main()
        self.assertEqual(self.bundle, self.target.read_bytes())
        self.assertEqual(0, self.restarts)

    def test_restart_failure_restores_previous_certificate(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'previous certificate')
        self.fail_restart = True
        with self.assertRaises(subprocess.CalledProcessError):
            sync_tls.main()
        self.assertEqual(b'previous certificate', self.target.read_bytes())
        self.assertEqual(2, self.restarts)

    def test_failed_healthcheck_rolls_back_even_when_restart_succeeds(self):
        self.target.parent.mkdir()
        self.target.write_bytes(b'previous certificate')
        with mock.patch.object(sync_tls, 'wait_healthy', side_effect=[RuntimeError('unhealthy'), None]):
            with self.assertRaises(RuntimeError):
                sync_tls.main()
        self.assertEqual(b'previous certificate', self.target.read_bytes())
        self.assertEqual(2, self.restarts)
