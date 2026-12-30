import re
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient
from prometheus_client import CollectorRegistry, generate_latest

from expense_intake.metrics import DatabaseCollector
from expense_intake.webhooks.metrics import measure_webhooks

ROOT = Path(__file__).parent.parent
MONITORING = ROOT / "monitoring"


def prometheus_image() -> str:
    """Same version that runs in Compose."""
    [image] = re.findall(r"image: (prom/prometheus:\S+)", (ROOT / "compose.yaml").read_text())
    return image


def promtool(*arguments: str) -> None:
    command = ["docker", "run", "--rm", "--entrypoint", "promtool", "--workdir", "/monitoring"]
    command += ["--volume", f"{MONITORING}:/monitoring:ro", prometheus_image(), *arguments]
    result = subprocess.run(command, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr


def test_configuration_is_valid():
    promtool("check", "config", "prometheus.yml")


def test_alerts_fire_when_they_should():
    promtool("test", "rules", "alerts.test.yml")


def test_alerts_only_use_metrics_that_exist(public_app, invoicing, worker_db):
    """A renamed metric would silence its alert without any error."""
    for client in (TestClient(public_app), invoicing):
        client.get("/health")  # HTTP metrics appear with the first request.
    worker_registry = CollectorRegistry()
    worker_registry.register(DatabaseCollector(worker_db, measure_webhooks))
    registries = [public_app.state.registry, invoicing.app.state.registry, worker_registry]
    exposed = "".join(generate_latest(registry).decode() for registry in registries)
    existing = set(re.findall(r"^# TYPE (\S+)", exposed, re.MULTILINE))
    used = set(re.findall(r"\bintake_\w+", (MONITORING / "alerts.yml").read_text()))
    assert used
    assert {name.removesuffix("_bucket") for name in used} <= existing
