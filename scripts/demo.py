"""Walk through the whole product against the local containers.

Requires: docker compose --profile demo up --build --detach
"""

import time

import httpx
from simulate_invoicing import invoice_pending

from expense_intake import companies
from expense_intake.config import AdminSettings
from expense_intake.db import Database

API_URL = "http://localhost:8000/v1"
RECEIVER_URL = "http://localhost:9000"
# Same receiver, as the worker sees it inside the Docker network.
WEBHOOK_URL = "http://webhook-receiver:9000/webhook"
DELIVERY_TIMEOUT_SECONDS = 60
EXPENSE = {"merchant": "Restaurante El Centro", "amount": "458.50", "date": "2026-12-01"}


def create_client(name: str) -> httpx.Client:
    database = Database(AdminSettings().url)
    try:
        with database.transaction() as session:
            company = companies.create_company(session, name)
            api_key = companies.issue_api_key(session, company.id)
    finally:
        database.dispose()
    return httpx.Client(base_url=API_URL, headers={"Authorization": f"Bearer {api_key}"})


def send(client: httpx.Client, external_id: str, **changes: str) -> dict:
    response = client.post("/expenses", json=EXPENSE | {"external_id": external_id} | changes)
    print(f"  {external_id}: HTTP {response.status_code}")
    return response.json()


def wait_for_deliveries(client: httpx.Client) -> None:
    deadline = time.monotonic() + DELIVERY_TIMEOUT_SECONDS
    while client.get("/webhook-events", params={"status": "pending"}).json()["data"]:
        if time.monotonic() > deadline:
            raise SystemExit("Los avisos no se entregaron a tiempo.")
        time.sleep(0.5)
    for event in client.get("/webhook-events").json()["data"]:
        print(
            f"  {event['payload']['external_id']} {event['type']}: "
            f"{event['status']} en {event['attempts']} intentos"
        )


def main() -> None:
    client, other_client = create_client("Demo"), create_client("Otra empresa")

    print("1. Registrar el webhook")
    webhook = client.put("/webhook", json={"url": WEBHOOK_URL}).raise_for_status().json()
    httpx.post(f"{RECEIVER_URL}/secret", json={"secret": webhook["secret"]}).raise_for_status()

    print("2. Enviar gastos: uno repetido y uno que va a fallar")
    expense = send(client, "GTO-1")
    send(client, "GTO-1")
    failing = send(client, "GTO-2", merchant="Comercio que falla")

    print("3. Otra empresa intenta ver el gasto")
    print(f"  HTTP {other_client.get(f'/expenses/{expense["id"]}').status_code}")

    print("4. Facturar y esperar los avisos (el receptor rechaza los 2 primeros intentos)")
    invoice_pending()
    wait_for_deliveries(client)

    print("5. Corregir el gasto que falló y facturarlo de nuevo")
    client.patch(f"/expenses/{failing['id']}", json={"merchant": "Comercio"}).raise_for_status()
    invoice_pending()
    wait_for_deliveries(client)


if __name__ == "__main__":
    main()
