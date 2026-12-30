"""Example of the server a client would build to receive notices. Standard library only.

It rejects the first attempts of every event, to show that retries work.
"""

import hashlib
import hmac
import json
import time
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = 9000
REJECTED_ATTEMPTS = 2
MAX_SIGNATURE_AGE_SECONDS = 300

state = {"secret": ""}
attempts: Counter[str] = Counter()
latest_version: dict[str, int] = {}


def is_authentic(secret: str, header: str, body: bytes) -> bool:
    try:
        parts = dict(part.split("=", 1) for part in header.split(","))
        timestamp, signature = int(parts["t"]), parts["v1"]
    except (KeyError, ValueError):
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256)
    is_recent = abs(time.time() - timestamp) <= MAX_SIGNATURE_AGE_SECONDS
    return is_recent and hmac.compare_digest(expected.hexdigest(), signature)


def process(event: dict) -> str:
    """Ignore notices that are repeated or older than what we already know."""
    if event["version"] <= latest_version.get(event["expense_id"], 0):
        return "repetido o atrasado, se ignora"
    latest_version[event["expense_id"]] = event["version"]
    return f"{event['external_id']} -> {event['status']}"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path == "/secret":  # Only for the demo; a real server would use its settings.
            state["secret"] = json.loads(body)["secret"]
            self._reply(204)
            return
        if not is_authentic(state["secret"], self.headers.get("Zumma-Signature", ""), body):
            print("firma inválida")
            self._reply(401)
            return
        event = json.loads(body)
        attempts[event["event_id"]] += 1
        attempt = attempts[event["event_id"]]
        if attempt <= REJECTED_ATTEMPTS:
            print(f"{event['external_id']}: intento {attempt} rechazado a propósito")
            self._reply(503)
            return
        print(f"firma válida, intento {attempt}: {process(event)}")
        self._reply(204)

    def _reply(self, status: int) -> None:
        self.send_response(status)
        self.end_headers()

    def log_message(self, *_: object) -> None:
        """Silence the default access log."""


if __name__ == "__main__":
    print(f"esperando avisos en el puerto {PORT}")
    ThreadingHTTPServer(("", PORT), Handler).serve_forever()
