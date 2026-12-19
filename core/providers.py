"""Small HTTPS transport. Never forward credentials or retry POST on redirects."""

import json
import re
from decimal import Decimal
from http.client import HTTPException, HTTPSConnection


def uganda(phone):
    phone = re.sub(r"[\s()-]", "", phone)
    match = re.fullmatch(r"(?:\+?256|0)(7[0-9]{8})", phone)
    return "+256" + match[1] if match else ""


def send(host, path, headers, body=None):
    conn = HTTPSConnection(host, timeout=10)
    try:
        conn.request("POST" if body is not None else "GET", path, body, headers)
        res = conn.getresponse()
        if not 200 <= res.status < 300:
            raise ConnectionError("Provider HTTP failure", res.status)
        data = json.loads(res.read(1024 * 1024), parse_float=Decimal)
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, HTTPException, ValueError):
        raise ConnectionError("Unconfirmed response") from None
    finally:
        conn.close()
