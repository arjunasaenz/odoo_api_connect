import hashlib
import hmac
import importlib.util
import io
import json
import pathlib
import unittest
from urllib.error import HTTPError
from uuid import UUID

ROOT = pathlib.Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "api_connect" / "services" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


v2, events = load("v2"), load("events")
TENANT = "eaa47e1e-1234-4c12-ae87-4b0ed6b0d449"
DEVICE = "704193ac-4dfc-4d00-9cbe-f036016ef3c9"
EVENT = "aab4b044-2549-49fa-afe5-0d64c5602c3b"


class FakeResponse(io.BytesIO):
    def __init__(self, status, value):
        super().__init__(json.dumps(value).encode())
        self.status = status


class FakeOpener:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def open(self, req, timeout):
        self.calls.append(req)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return FakeResponse(*response)


class ContractTests(unittest.TestCase):
    def client(self, *responses, **kwargs):
        opener = FakeOpener(*responses)
        return v2.V2Client("https://api-connect.cloud", "test-pat", opener=opener, **kwargs), opener

    def test_url_rejects_insecure_and_credentials(self):
        for url in ["http://example.com", "https://user:pass@example.com", "https://example.com/v1",
                    "https://example.com?token=foo", "https://example.com#x", ""]:
            with self.subTest(url=url), self.assertRaises(v2.ApiError):
                v2.origin(url)

    def test_paginated_inventory_and_target_identity(self):
        item = {"id": DEVICE, "sn": "0001", "tenant_id": TENANT}
        client, op = self.client((200, {"items": [item], "total": 1, "offset": 0, "limit": 100}),
                                 tenant_id=TENANT)
        client.verify_tenant()
        self.assertEqual(client.terminal_id("0001"), DEVICE)
        self.assertEqual(op.calls[0].full_url, "https://api-connect.cloud/api/v2/terminals?limit=100&offset=0")
        self.assertEqual(op.calls[0].get_header("Authorization"), "Bearer test-pat")

    def test_wrong_tenant_refused(self):
        client, _ = self.client((200, {"items": [{"id": DEVICE, "sn": "0001", "tenant_id": DEVICE}],
                                       "total": 1, "offset": 0, "limit": 100}), tenant_id=TENANT)
        with self.assertRaises(v2.ApiError):
            client.verify_tenant()

    def test_empty_pat_inventory_cannot_validate_identity(self):
        client, _ = self.client((200, {"items": [], "total": 0, "offset": 0, "limit": 100}), tenant_id=TENANT)
        with self.assertRaises(v2.ApiError):
            client.verify_tenant()

    def test_jwt_identity(self):
        op = FakeOpener((200, {"access_token": "jwt"}), (200, {"tenant_id": TENANT}))
        client = v2.V2Client("https://api-connect.cloud", username="demo", password="test-only",
                             opener=op, tenant_id=TENANT)
        client.verify_tenant()
        self.assertTrue(op.calls[0].full_url.endswith("/api/v2/auth/token"))
        self.assertIsNone(op.calls[0].get_header("Authorization"))
        self.assertEqual(op.calls[1].get_header("Authorization"), "Bearer jwt")

    def test_jwt_identity_after_empty_inventory(self):
        op = FakeOpener((200, {"access_token": "jwt"}),
                        (200, {"items": [], "total": 0, "offset": 0, "limit": 100}),
                        (200, {"tenant_id": TENANT}))
        client = v2.V2Client("https://api-connect.cloud", username="demo", password="test-only",
                             opener=op, tenant_id=TENANT)
        self.assertEqual(client.list_terminals(), [])
        client.verify_tenant()
        self.assertTrue(op.calls[-1].full_url.endswith("/auth/me"))

    def test_invalid_envelope(self):
        client, _ = self.client((200, {"items": [], "total": 2, "offset": 0, "limit": 100}))
        with self.assertRaises(v2.ApiError):
            client.list_terminals()

    def test_card_contract_preserves_pin_and_path(self):
        client, op = self.client((202, {"status": "QUEUED"}))
        result = client.add_card("SN/1", "00001", "00003")
        self.assertEqual(result["status"], "QUEUED")
        self.assertTrue(op.calls[0].full_url.endswith("/terminals/SN%2F1/device-users/00001/cards"))
        self.assertEqual(json.loads(op.calls[0].data), {"card_number": "00003"})

    def test_bulk_contract(self):
        client, op = self.client((202, {"bulk_id": EVENT}))
        client.bulk_create_customers("S1", [{"pin": "1", "full_name": "Test"}], key="stable")
        req = op.calls[0]
        self.assertEqual(req.get_header("Idempotency-key"), "stable")
        self.assertIn("users", json.loads(req.data))

    def test_webhook_create_does_not_supply_secret(self):
        client, op = self.client((201, {"id": EVENT, "secret": "server-generated"}))
        self.assertEqual(client.create_webhook("https://odoo.example/webhook")["secret"], "server-generated")
        self.assertEqual(json.loads(op.calls[0].data),
                         {"url": "https://odoo.example/webhook", "event_types": ["ATTENDANCE"]})

    def test_no_retry_and_no_error_body(self):
        error = HTTPError("https://api-connect.cloud", 403, "secret-value", {}, None)
        client, op = self.client(error)
        with self.assertRaisesRegex(v2.ApiError, "HTTP 403") as ctx:
            client.delete_customer("S1", "0001")
        self.assertNotIn("secret-value", str(ctx.exception))
        self.assertEqual(len(op.calls), 1)

    def test_schedule_and_door_contract(self):
        client, op = self.client((202, {}), (202, {}))
        client.set_schedule("S1", {"schedule_id": 3}, update=True)
        client.open_door("S1", [2], 5)
        self.assertTrue(op.calls[0].full_url.endswith("/access-schedules/3"))
        self.assertEqual(op.calls[0].method, "PUT")
        self.assertEqual(json.loads(op.calls[1].data), {"door_ids": [2], "open_seconds": 5})

    def test_authorization_contract_is_non_destructive(self):
        client, op = self.client((202, {}), (202, {}))
        client.authorize_access("SN", "0001", 3, [2])
        client.bulk_authorize_access("SN", [{"pin": "0001", "schedule_id": 3, "door_ids": [2]}], key="stable")
        self.assertTrue(op.calls[0].full_url.endswith("/device-users/0001/access"))
        self.assertEqual(json.loads(op.calls[0].data), {"schedule_id": 3, "door_ids": [2], "reader_id": 0})
        self.assertTrue(op.calls[1].full_url.endswith("/device-users/access/bulk"))
        self.assertEqual(op.calls[1].get_header("Idempotency-key"), "stable")
        self.assertNotIn("strategy", json.loads(op.calls[1].data)["authorizations"][0])

    def test_bulk_tracking_pagination(self):
        client, op = self.client((200, {"items": [{"item_index": 0}], "total": 1, "limit": 100, "offset": 0}))
        self.assertEqual(client.bulk_items(EVENT), [{"item_index": 0}])
        self.assertIn("/bulk-operations/" + EVENT + "/items?", op.calls[0].full_url)

    def test_closed_legacy_operation(self):
        client, op = self.client()
        with self.assertRaises(v2.ApiError):
            client.restore_factory("TEST")
        self.assertEqual(op.calls, [])

    def test_invalid_uuid(self):
        client, op = self.client()
        with self.assertRaises(v2.ApiError):
            client.terminal("hardware-serial")
        self.assertEqual(op.calls, [])


class WebhookTests(unittest.TestCase):
    def test_hmac_raw_bytes_time_and_tampering(self):
        raw = b'{"pin":"0001"}'
        timestamp = "1800000000"
        signature = "v1=" + hmac.new(b"secret", timestamp.encode() + b"." + raw, hashlib.sha256).hexdigest()
        self.assertTrue(events.verify_signature("secret", timestamp, signature, raw, 1800000000))
        self.assertFalse(events.verify_signature("secret", timestamp, signature, raw + b" ", 1800000000))
        self.assertFalse(events.verify_signature("secret", timestamp, signature, raw, 1800000301))
        self.assertFalse(events.verify_signature("secret", timestamp, "é", raw, 1800000000))

    def test_normalization_utc_zero_padded_pin(self):
        payload = {"event_id": EVENT, "tenant_id": TENANT, "terminal_id": DEVICE, "event_type": "ATTENDANCE",
                   "pin": "0002", "occurred_at": "2026-12-01T09:30:00-06:00"}
        result = events.normalize(payload, TENANT)
        self.assertEqual(result["occurred_at"].isoformat(), "2026-12-01T15:30:00")
        self.assertEqual(result["pin"], "0002")
        with self.assertRaises(events.InvalidEvent):
            events.normalize(payload, DEVICE)
        with self.assertRaises(events.InvalidEvent):
            events.normalize({**payload, "occurred_at": "2026-12-01T09:30:00"}, TENANT)
