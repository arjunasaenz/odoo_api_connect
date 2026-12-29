from odoo.tests import TransactionCase, tagged
from uuid import uuid4


@tagged("post_install", "-at_install")
class TestV2Attendance(TransactionCase):
    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.cfg = self.env["api.connect.config"].create({
            "company_id": self.company.id, "tenant_uuid": str(uuid4()),
            "punch_window_minutes": 0,
        })
        self.terminal = self.env["api.connect.terminal"].create({
            "name": "Test", "sn": "TEST-001", "api_id": str(uuid4()), "attendance_mode": "auto",
        })
        self.employee = self.env["hr.employee"].create({
            "name": "Test Employee", "company_id": self.company.id, "apiconnect_pin": "0001",
            "apiconnect_terminal_ids": [(6, 0, self.terminal.ids)],
        })
        self.Event = self.env["api.connect.event"]

    def punch(self, timestamp, **extra):
        return {"event_id": str(uuid4()), "tenant_id": self.cfg.tenant_uuid,
                "terminal_id": self.terminal.api_id, "event_type": "ATTENDANCE",
                "pin": "0001", "occurred_at": timestamp, **extra}

    def test_auto_pairs_without_reopening_and_deduplicates(self):
        start = self.punch("2026-12-01T08:00:00Z")
        end = self.punch("2026-12-01T17:00:00Z")
        self.assertEqual(self.Event._process_v2(start, self.cfg)["result"], "processed")
        self.assertEqual(self.Event._process_v2(start, self.cfg)["result"], "duplicate")
        self.assertEqual(self.Event._process_v2(end, self.cfg)["result"], "processed")
        records = self.env["hr.attendance"].search([("employee_id", "=", self.employee.id)])
        self.assertEqual(len(records), 1)
        self.assertTrue(records.check_out)

    def test_foreign_tenant_and_access_denied(self):
        foreign = self.punch("2026-12-01T08:00:00Z", tenant_id=str(uuid4()))
        self.assertEqual(self.Event._process_v2(foreign, self.cfg)["status"], 400)
        denied = self.punch("2026-12-01T08:00:00Z", event_type="ACCESS_DENIED")
        self.assertEqual(self.Event._process_v2(denied, self.cfg)["result"], "ignored")
        self.assertFalse(self.env["hr.attendance"].search([("employee_id", "=", self.employee.id)]))

    def test_entry_only_does_not_close(self):
        self.terminal.attendance_mode = "in"
        self.Event._process_v2(self.punch("2026-12-01T08:00:00Z"), self.cfg)
        self.Event._process_v2(self.punch("2026-12-01T09:00:00Z"), self.cfg)
        attendance = self.env["hr.attendance"].search([("employee_id", "=", self.employee.id)])
        self.assertEqual(len(attendance), 1)
        self.assertFalse(attendance.check_out)
