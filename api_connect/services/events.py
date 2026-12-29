"""Strict verification/normalization of the public V2 event envelope."""
import hashlib
import hmac
import re
from datetime import datetime, timezone
from uuid import UUID


class InvalidEvent(ValueError):
    pass


def verify_signature(secret, timestamp, signature, raw, now, tolerance=300):
    if not secret or not timestamp or not signature or len(timestamp) > 12:
        return False
    if not timestamp.isascii() or not timestamp.isdecimal():
        return False
    if abs(now - int(timestamp)) > tolerance:
        return False
    expected = "v1=" + hmac.new(secret.encode(), timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
    return signature.isascii() and hmac.compare_digest(expected, signature)


def normalize(payload, tenant_id):
    try:
        if not isinstance(payload, dict):
            raise ValueError
        if UUID(payload["tenant_id"]) != UUID(tenant_id):
            raise ValueError
        event_id = str(UUID(payload["event_id"]))
        terminal_id = str(UUID(payload["terminal_id"]))
        ts = datetime.fromisoformat(payload["occurred_at"].replace("Z", "+00:00"))
        if ts.tzinfo is None:
            raise ValueError
        kind = payload["event_type"]
        if not isinstance(kind, str):
            raise ValueError
        pin = payload.get("pin")
        if kind == "ATTENDANCE" and (not isinstance(pin, str) or not re.fullmatch(r"[0-9]{1,8}", pin)):
            raise ValueError
        return {"event_id": event_id, "terminal_id": terminal_id, "pin": pin,
                "event_type": kind, "occurred_at": ts.astimezone(timezone.utc).replace(tzinfo=None)}
    except (AttributeError, KeyError, ValueError, TypeError, OverflowError):
        raise InvalidEvent("Evento V2 inválido o tenant incorrecto.") from None
