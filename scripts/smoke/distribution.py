"""End-to-end hosted access control and channel reconciliation in a fresh lab."""

import csv
from datetime import datetime, timezone

from scripts.setup.inferia_setup import gen_password
from scripts.smoke.simulator import api


def verify_channels(client):
    admin = "/hosted/admin"
    report = api(client, "GET", admin + "/report")
    if {row["kind"] for row in report["channels"]} != {"customer", "distributor"}:
        raise SystemExit("Missing distribution channel")
    for row in report["channels"]:
        page = api(client, "GET", admin + "/directory", params={"kind": row["kind"]})
        (account,) = page["accounts"]
        if (
            row["requests"] != 1
            or row["settled"] != 1
            or row["pending"]
            or row["refunded"]
            or row["amount_micros"] != account["total_spent_micros"]
            or int(row["amount_micros"]) <= 0
        ):
            raise SystemExit("Distribution totals do not match the customer ledger")
        if row["kind"] == "distributor":
            statement = client.get(
                f"{admin}/distributors/{account['account_id']}/statement",
                params={"month": datetime.now(timezone.utc).strftime("%Y-%m")},
            )
            statement.raise_for_status()
            (entry,) = csv.DictReader(statement.text.splitlines())
            if (
                entry["model"] != "lab-model"
                or entry["charge_usd_micros"] != row["amount_micros"]
            ):
                raise SystemExit("Inconsistent distributor statement")
    print("Customer and distributor statements matched the ledger.")


def verify_invitations(client):
    form = {"email": "invited@example.com", "password": gen_password()}
    url = "/hosted/admin/signup"

    def attempt(payload):
        return client.post(
            "/hosted/signup", json=payload, headers={"Authorization": ""}
        ).status_code

    api(client, "PUT", url, json={"mode": "closed"})
    if attempt(form) != 403:
        raise SystemExit("Closed signup accepted a new customer")
    issued = api(
        client, "POST", "/hosted/admin/invitations", json={"emails": [form["email"]]}
    )
    api(client, "PUT", url, json={"mode": "invite"})
    form["invitation_token"] = issued["invitations"][0]["token"]
    if (
        attempt({**form, "email": "other@example.com"}) != 403
        or attempt(form) != 201
        or attempt(form) != 403
    ):
        raise SystemExit("Expected a single registration bound to the invited address")
    api(client, "PUT", url, json={"mode": "public"})
    print("Verified closed, invitation-only and public registration.")
