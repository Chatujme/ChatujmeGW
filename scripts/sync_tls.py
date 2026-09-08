"""Fetch a certificate through a restricted SSH key and reload Docker on change."""

import os
from pathlib import Path
import ssl
import subprocess
import tempfile
import time


def wait_healthy():
    """Wait up to 90 seconds for the gateway's protocol healthcheck."""
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        status = subprocess.check_output(
            ["docker", "inspect", "--format",
             "{{.State.Status}} {{.State.Health.Status}}", "chatujmegw"], text=True,
        ).strip()
        if status == "running healthy":
            return
        if not status.startswith("running ") or status.endswith("unhealthy"):
            raise RuntimeError("Gateway failed its healthcheck: " + status)
        time.sleep(1)
    raise RuntimeError("Gateway healthcheck timed out")


def main():
    project = Path(__file__).resolve().parent.parent
    certs = project / "certs"
    certs.mkdir(mode=0o750, exist_ok=True)
    target = certs / "server.pem"
    hostname = os.environ["CHATUJMEGW_TLS_HOSTNAME"]
    result = subprocess.run(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
         "-o", "ConnectTimeout=10", "-i", os.environ["CHATUJMEGW_TLS_IDENTITY"],
         os.environ["CHATUJMEGW_TLS_SOURCE"]],
        check=True, stdout=subprocess.PIPE, timeout=30,
    )
    previous = target.read_bytes() if target.exists() else None
    with tempfile.NamedTemporaryFile(dir=certs, delete=False) as output:
        temporary = Path(output.name)
        output.write(result.stdout)
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(temporary)
        subprocess.run(
            ["openssl", "x509", "-in", str(temporary), "-noout",
             "-checkend", "86400"], check=True,
            stdout=subprocess.DEVNULL,
        )
        subprocess.run(
            ["openssl", "verify", "-purpose", "sslserver", "-verify_hostname", hostname,
             "-untrusted", str(temporary), str(temporary)], check=True,
            stdout=subprocess.DEVNULL,
        )
        if previous == result.stdout:
            print("TLS certificate unchanged and valid")
            return
        gid = int(subprocess.check_output(
            ["docker", "exec", "chatujmegw", "id", "-g"], text=True,
        ))
        os.chown(certs, 0, gid)
        os.chown(temporary, 0, gid)
        temporary.chmod(0o640)
        temporary.replace(target)
        if previous is not None:
            try:
                subprocess.run(["docker", "restart", "chatujmegw"], check=True)
                wait_healthy()
            except (subprocess.CalledProcessError, RuntimeError):
                temporary.write_bytes(previous)
                os.chown(temporary, 0, gid)
                temporary.chmod(0o640)
                temporary.replace(target)
                subprocess.run(["docker", "restart", "chatujmegw"], check=True)
                wait_healthy()
                raise
        print("TLS certificate installed")
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
