"""Stand-in for the existing invoicing process: invoices every received expense once.

Merchants containing "falla" end in error, so corrections can be tried too.
"""

import argparse
from uuid import uuid4

import httpx

from expense_intake.config import InternalApiSettings

FAILURE_MARK = "falla"
CONFLICT = 409
DEFAULT_BASE_URL = "http://localhost:8001"


def change_status(client: httpx.Client, expense: dict, **change: str) -> dict | None:
    """Return the updated expense, or None if another process got it first."""
    response = client.post(
        f"/internal/expenses/{expense['id']}/status",
        json={"expected_version": expense["version"], **change},
    )
    if response.status_code == CONFLICT:
        return None
    response.raise_for_status()
    return response.json()


def invoice(client: httpx.Client, expense: dict) -> None:
    taken = change_status(client, expense, status="processing")
    if taken is None:
        return
    if FAILURE_MARK in taken["merchant"].lower():
        result = {
            "status": "error",
            "error_code": "merchant_not_found",
            "error_message": "No encontramos el comercio.",
        }
    else:
        result = {"status": "invoiced", "invoice_id": f"SIM-{uuid4()}"}
    finished = change_status(client, taken, **result)
    if finished is not None:
        print(f"{finished['external_id']}: {finished['status']}")


def invoice_pending(base_url: str = DEFAULT_BASE_URL) -> None:
    token = InternalApiSettings().internal_api_token.get_secret_value()
    with httpx.Client(base_url=base_url, headers={"Authorization": f"Bearer {token}"}) as client:
        while expenses := client.get("/internal/expenses").raise_for_status().json()["data"]:
            for expense in expenses:
                invoice(client, expense)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    invoice_pending(parser.parse_args().base_url)


if __name__ == "__main__":
    main()
