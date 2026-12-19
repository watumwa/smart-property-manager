"""Flutterwave v3 Uganda collections. Charge responses never authorize credit."""

import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.utils.dateparse import parse_datetime

from core.providers import send, uganda


class Flutterwave:
    def validate(self, lease, data):
        try:
            validate_email(lease.tenant.email)
        except ValidationError:
            raise ValueError("A valid tenant email is required.") from None
        if (
            not uganda(data["phone"])
            or uganda(data["phone"]) != uganda(lease.tenant.phone)
            or data["network"] not in ("MTN", "AIRTEL")
            or data["amount"] > 2147483647
            or data["amount"] % 1
        ):
            raise ValueError("Invalid charge details")

    def api(self, path, payload=None):
        return send(
            "api.flutterwave.com",
            "/v3/" + path,
            {
                "Authorization": "Bearer " + settings.FLW_SECRET_KEY,
                "Content-Type": "application/json",
            },
            json.dumps(payload) if payload else None,
        )

    def collect(self, attempt):
        tenant = attempt.tenancy.tenant
        result = self.api(
            "charges?type=mobile_money_uganda",
            dict(
                amount=int(attempt.amount),
                currency="UGX",
                email=tenant.email,
                fullname=tenant.full_name,
                tx_ref=str(attempt.reference),
                phone_number=uganda(attempt.phone),
                network=attempt.network,
            ),
        )
        if result.get("status") != "success":
            raise ConnectionError("Unconfirmed initiation")
        meta = result.get("meta")
        auth = meta.get("authorization") if isinstance(meta, dict) else None
        link = auth.get("redirect") if isinstance(auth, dict) else None
        if isinstance(link, str):
            try:
                parts = urlsplit(link)
            except ValueError:
                raise ConnectionError from None
            if (
                parts.scheme == "https"
                and parts.netloc
                in {
                    "checkout.flutterwave.com",
                    "api.flutterwave.com",
                    "checkout-v2.flutterwave.com",
                }
                and link.isascii()
                and link.isprintable()
            ):
                return link
            raise ConnectionError

    def lookup(self, attempt):
        response = self.api(
            f"transactions/verify_by_reference?tx_ref={attempt.reference}"
        )
        data = response.get("data")
        if response.get("status") != "success" or not isinstance(data, dict):
            return {}
        state = {"successful": "SUCCESS", "failed": "FAILED", "expired": "EXPIRED"}.get(
            data.get("status")
        )
        if not state:
            return {}
        try:
            amount = Decimal(str(data.get("amount")))
            received = parse_datetime(data.get("created_at", ""))
        except (ValueError, TypeError, InvalidOperation, OverflowError):
            amount = received = None
        tx = data.get("id")
        return dict(
            status=state,
            merchant=str(data.get("account_id") or ""),
            reference=data.get("tx_ref"),
            currency=data.get("currency"),
            amount=amount,
            transaction_id=str(tx) if type(tx) is int and tx > 0 else "",
            received_at=received,
        )
