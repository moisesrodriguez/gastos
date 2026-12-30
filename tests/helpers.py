"""Shortcuts to drive an expense through the real APIs."""

EXPENSE = {
    "external_id": "GTO-1",
    "merchant": "Restaurante El Centro",
    "amount": "458.50",
    "date": "2026-12-01",
}
INVOICED = {"status": "invoiced", "invoice_id": "F-1"}
FAILED = {"status": "error", "error_code": "merchant_not_found", "error_message": "No existe"}


def submit(company, **changes) -> dict:
    response = company.client.post("/v1/expenses", json=EXPENSE | changes)
    assert response.status_code == 201, response.text
    return response.json()


def change_status(invoicing, expense, **change):
    return invoicing.post(
        f"/internal/expenses/{expense['id']}/status",
        json={"expected_version": expense["version"], **change},
    )


def finish(invoicing, expense, result) -> dict:
    """Take the expense through processing to its final status."""
    taken = change_status(invoicing, expense, status="processing")
    assert taken.status_code == 200, taken.text
    finished = change_status(invoicing, taken.json(), **result)
    assert finished.status_code == 200, finished.text
    return finished.json()
