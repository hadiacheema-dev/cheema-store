"""Exercise the release proxy and a disposable central service on loopback only."""
from datetime import datetime, timedelta, timezone
from ipaddress import ip_address
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from urllib.error import HTTPError
from urllib.request import HTTPSHandler, ProxyHandler, build_opener

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))
from sync_worker import SyncError, Transport
from test_central_owner import CentralOwnerTests, listener


def certificate(root):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    (root / "tls.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (root / "tls.key").write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def probe(root, upstream, caddy, dist):
    certificate(root)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = "https://127.0.0.1:" + str(sock.getsockname()[1])
    config = (HERE / "Caddyfile").read_text()
    if "owner.example.invalid {" not in config or not (dist / "index.html").is_file():
        raise RuntimeError("Use the template Caddyfile and a central-mode frontend build")
    config = (config.replace("{", "{\n admin off\n auto_https off\n persist_config off", 1)
              .replace("owner.example.invalid {", base + " {\n bind 127.0.0.1\n tls tls.pem tls.key")
              .replace("127.0.0.1:8242", "127.0.0.1:" + str(upstream))
              .replace("/opt/cheema/current/frontend/dist", '"' + dist.as_posix() + '"'))
    (root / "Caddyfile").write_text(config)
    env = dict(os.environ, APPDATA=str(root), LOCALAPPDATA=str(root), XDG_DATA_HOME=str(root),
               XDG_CONFIG_HOME=str(root), HOME=str(root))
    process = subprocess.Popen([str(caddy), "run", "--config", "Caddyfile"], cwd=root, env=env)
    try:
        client = build_opener(ProxyHandler({}), HTTPSHandler(
            context=ssl.create_default_context(cafile=str(root / "tls.pem"))))
        for _ in range(80):
            if process.poll() is not None:
                raise RuntimeError("Proxy stopped")
            try:
                with client.open(base + "/health", timeout=2) as reply:
                    assert b"cheema-central" in reply.read()
                    assert reply.headers["Strict-Transport-Security"]
                break
            except OSError:
                time.sleep(.1)
        else:
            raise RuntimeError("Health check timed out")
        try:
            Transport(base, "fixture", "fixture").request("/health")
        except SyncError as exc:
            assert exc.code == "CONNECTION_UNAVAILABLE"
        else:
            raise AssertionError("Untrusted certificate accepted")
        from unittest.mock import patch
        with patch.dict(os.environ, SSL_CERT_FILE=str(root / "tls.pem")):
            assert Transport(base, "fixture", "fixture").request("/health")["environment"] == "demo"
        with client.open(base + "/central-owner", timeout=3) as reply:
            assert b'Cheema' in reply.read() and reply.headers["Content-Security-Policy"]
        for path, code in [("/admin/devices", 404), ("/owner/dashboard", 401)]:
            try:
                client.open(base + path, timeout=3)
            except HTTPError as exc:
                assert exc.code == code, exc.code
                exc.close()
            else:
                raise AssertionError(path)
        print("PASS: TLS trust, sync health, headers, owner entry, admin isolation, authentication")
    finally:
        process.terminate()
        process.wait(timeout=10)


if __name__ == "__main__":
    if len(sys.argv) != 3 or not __debug__:
        raise SystemExit("Run without -O, with paths to Caddy and the central dist directory")
    with tempfile.TemporaryDirectory() as work:
        os.environ["UTILITY_BACKUP_CONTROL_DIR"] = str(Path(work) / "control")
        case = CentralOwnerTests()
        try:
            case.setUp()
            with listener(case.app) as (_, port):
                probe(Path(work), port, Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
        finally:
            case.doCleanups()
