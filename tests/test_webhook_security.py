import asyncio
import datetime as dt
import hashlib
import hmac
import socket
import ssl
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from expense_intake.errors import InvalidInputError
from expense_intake.webhooks.security import sign
from expense_intake.webhooks.sender import WebhookSender
from expense_intake.webhooks.targets import resolve_target

PUBLIC_ADDRESS = "93.184.215.14"


def fake_dns(monkeypatch, *addresses):
    results = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (item, 443)) for item in addresses]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_, **__: results)


def test_signature_covers_timestamp_and_body():
    expected = hmac.new(b"secret", b'1700000000.{"a":1}', hashlib.sha256).hexdigest()
    assert sign("secret", 1700000000, b'{"a":1}') == f"t=1700000000,v1={expected}"


@pytest.mark.parametrize(
    "url",
    [
        "http://93.184.215.14/hook",
        "https://127.0.0.1/hook",
        "https://localhost/hook",
        "https://10.0.0.1/hook",
        "https://192.168.1.1/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://100.64.0.1/hook",
        "https://0.0.0.0/hook",
        "https://224.0.0.1/hook",
        "https://[::1]/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://2130706433/hook",
        "https://user:password@93.184.215.14/hook",
        "ftp://93.184.215.14/hook",
        "https:///hook",
        "https://93.184.215.14/" + "a" * 2048,
        "nope",
        "",
    ],
)
def test_unsafe_urls_are_rejected(url):
    with pytest.raises(InvalidInputError):
        resolve_target(url, allow_insecure=False)


def test_public_url_is_accepted(monkeypatch):
    fake_dns(monkeypatch, PUBLIC_ADDRESS)
    target = resolve_target("https://client.example/hook", allow_insecure=False)
    assert (target.hostname, target.address) == ("client.example", PUBLIC_ADDRESS)


def test_name_that_also_points_to_a_private_address_is_rejected(monkeypatch):
    fake_dns(monkeypatch, PUBLIC_ADDRESS, "10.0.0.1")
    with pytest.raises(InvalidInputError):
        resolve_target("https://client.example/hook", allow_insecure=False)


def test_address_is_checked_again_when_sending(monkeypatch):
    fake_dns(monkeypatch, "127.0.0.1")
    sender = WebhookSender(allow_insecure=False)
    result = asyncio.run(sender.send("https://client.example/hook", "secret", {}))
    assert result.error == "invalid_webhook_url"


@pytest.fixture(scope="module")
def tls_server(tmp_path_factory):
    """HTTPS server whose certificate is only valid for client.example."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "client.example")])
    now = dt.datetime.now(dt.UTC)
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("client.example")]), False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
        .sign(key, hashes.SHA256())
    )
    pem_path = tmp_path_factory.mktemp("tls") / "server.pem"
    pem_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + certificate.public_bytes(serialization.Encoding.PEM)
    )
    hosts = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            hosts.append(self.headers["Host"])
            self.send_response(204)
            self.end_headers()

        def log_message(self, *_):
            pass

    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(pem_path)
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.handle_error = lambda *_: None
    server.socket = server_context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    client_context = ssl.create_default_context(cafile=str(pem_path))
    yield server.server_port, client_context, hosts
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize(
    ("hostname", "error"), [("client.example", None), ("other.example", "connection_failed")]
)
def test_certificate_is_verified_against_the_name(monkeypatch, tls_server, hostname, error):
    port, context, hosts = tls_server
    hosts.clear()
    real_getaddrinfo = socket.getaddrinfo
    monkeypatch.setattr(
        socket, "getaddrinfo", lambda _, *args, **kw: real_getaddrinfo("127.0.0.1", *args, **kw)
    )
    sender = WebhookSender(allow_insecure=True, ssl_context=context)
    result = asyncio.run(sender.send(f"https://{hostname}:{port}/hook", "secret", {}))
    assert result.error == error
    assert hosts == ([f"{hostname}:{port}"] if error is None else [])
