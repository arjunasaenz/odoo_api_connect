import json
import logging
from datetime import datetime, timedelta
from zlib import crc32

import pytz
from odoo import api, fields, models, _
from odoo.exceptions import UserError
from ..services.events import normalize, InvalidEvent
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)

class ApiConnectEvent(models.Model):
    _name = "api.connect.event"
    _description = "API Connect - Marcación recibida"
    _order = "received_at desc, id desc"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 index=True, ondelete="restrict")
    remote_terminal_id = fields.Char(string="UUID terminal V2", readonly=True, index=True)
    event_id = fields.Char(string="ID del evento", index=True, copy=False)
    terminal_id = fields.Many2one(
        "api.connect.terminal", string="Terminal", readonly=True, ondelete="set null"
    )
    sn = fields.Char(string="Serial", readonly=True)
    pin = fields.Char(string="PIN", readonly=True)
    event_type = fields.Char(string="Tipo de evento", readonly=True)
    direction = fields.Selection(
        [("in", "Entrada"), ("out", "Salida"), ("auto", "Automática")],
        string="Dirección",
        default="auto",
    )
    timestamp_local = fields.Datetime(string="Hora local", readonly=True)
    employee_id = fields.Many2one("hr.employee", string="Empleado", readonly=True, ondelete="set null")
    attendance_id = fields.Many2one(
        "hr.attendance", string="Marcación", readonly=True, ondelete="set null"
    )
    state = fields.Selection(
        [
            ("processed", "Procesada"),
            ("repeated", "Repetida"),
            ("no_employee", "Sin empleado con ese PIN"),
            ("no_terminal", "Terminal desconocida"),
            ("out_group", "Terminal de otro grupo"),
            ("unmatched", "Sin vincular (histórico)"),
            ("stale", "Fuera de secuencia"),
            ("loose_out", "Salida suelta"),
            ("invalid", "Inválida"),
            ("error", "Error"),
            ("ignored", "No genera asistencia"),
            ("review", "Revisión manual"),
        ],
        string="Estado",
        default="unmatched",
        index=True,
    )
    note = fields.Char(string="Nota", readonly=True)
    payload = fields.Text(string="Payload crudo", readonly=True)
    received_at = fields.Datetime(string="Recibida", default=fields.Datetime.now, readonly=True)

    _sql_constraints = [
        (
            "event_id_uniq",
            "unique(event_id)",
            "Marcación duplicada (mismo ID de evento)",
        ),
    ]

    @api.model
    def _process_v2(self, payload, cfg):
        try:
            data = normalize(payload, cfg.tenant_uuid)
        except InvalidEvent:
            return {"status": 400, "error": "evento inválido"}
        if data["event_type"] != "ATTENDANCE":
            return {"status": 200, "result": "ignored"}
        company = cfg.company_id
        # Serialize both duplicate deliveries and transitions for each company/PIN.
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s)",
                            [crc32(("%s:%s" % (company.id, data["pin"])).encode())])
        existing = self.search([("event_id", "=", data["event_id"])], limit=1)
        if existing:
            if existing.company_id != company:
                return {"status": 400, "error": "evento inválido"}
            return {"status": 200, "result": "duplicate"}
        try:
            with self.env.cr.savepoint():
                event = self.create({
                    "company_id": company.id, "event_id": data["event_id"],
                    "remote_terminal_id": data["terminal_id"], "pin": data["pin"],
                    "event_type": data["event_type"], "timestamp_local": data["occurred_at"],
                    "received_at": fields.Datetime.now(),
                })
                event._apply_v2(cfg)
            return {"status": 200, "result": event.state}
        except Exception:
            _logger.exception("API Connect V2: error procesando evento")
            return {"status": 500, "error": "error interno"}

    def _apply_v2(self, cfg):
        self.ensure_one()
        terminal = self.env["api.connect.terminal"].search([
            ("company_id", "=", self.company_id.id), ("api_id", "=", self.remote_terminal_id),
        ], limit=1)
        if not terminal:
            self.write({"state": "no_terminal", "note": "Sincronice la terminal V2."})
            return
        self.write({"terminal_id": terminal.id, "sn": terminal.sn})
        if terminal.attendance_mode == "disabled":
            self.write({"state": "ignored", "note": "Terminal sin asistencia configurada."})
            return
        employee = self.env["hr.employee"].search([
            ("company_id", "=", self.company_id.id), ("apiconnect_pin", "=", self.pin),
            ("apiconnect_terminal_ids", "in", [terminal.id]),
        ], limit=1)
        if not employee:
            self.write({"state": "no_employee", "note": "Sin empleado asignado a esta terminal."})
            return
        direction = terminal.attendance_mode
        ts = self.timestamp_local
        self.write({"employee_id": employee.id, "direction": direction})
        previous = self.search([
            ("employee_id", "=", employee.id), ("state", "=", "processed"),
            ("timestamp_local", ">=", ts - timedelta(minutes=cfg.punch_window_minutes)),
            ("timestamp_local", "<=", ts), ("id", "!=", self.id),
        ], limit=1) if cfg.punch_window_minutes > 0 else False
        if previous:
            self.write({"state": "repeated", "note": "Ventana anti-repetición."})
            return
        Attendance = self.env["hr.attendance"]
        # Do not rewrite historical sessions when delayed events arrive.
        latest = Attendance.search([("employee_id", "=", employee.id)],
                                   order="check_in desc, id desc", limit=1)
        if latest and (ts <= latest.check_in or (latest.check_out and ts <= latest.check_out)):
            self.write({"state": "stale", "note": "Marcación anterior a la última asistencia."})
            return
        if latest and not latest.check_out:
            if direction == "in":
                self.write({"state": "repeated", "note": "Entrada con turno ya abierto."})
                return
            source = latest.apiconnect_terminal_in_id
            if not cfg.pairing_global and (not source or source.group_id != terminal.group_id):
                self.write({"state": "out_group", "note": "El turno pertenece a otro grupo o es manual."})
                return
            latest.write({"check_out": ts})
            attendance = latest
        elif direction == "out":
            self.write({"state": "loose_out", "note": "Salida sin entrada previa."})
            return
        else:
            attendance = Attendance.create({"employee_id": employee.id, "check_in": ts,
                                            "apiconnect_terminal_in_id": terminal.id})
        self.write({"attendance_id": attendance.id, "state": "processed", "note": False})

    def action_reprocess(self):
        self.env["api.connect.config"]._require_manager()
        self.check_access("read")
        processed = 0
        for event in self.sorted(key=lambda e: e.timestamp_local or e.received_at):
            if (not event.remote_terminal_id or event.state not in
                    ("no_terminal", "no_employee", "error", "unmatched", "ignored")):
                continue
            cfg = self.env["api.connect.config"].with_company(event.company_id).get_singleton()
            self.env.cr.execute("SELECT pg_advisory_xact_lock(%s)",
                                [crc32(("%s:%s" % (event.company_id.id, event.pin)).encode())])
            event.invalidate_recordset(["state"])
            if event.state not in ("no_terminal", "no_employee", "error", "unmatched", "ignored"):
                continue
            with self.env.cr.savepoint():
                event.sudo()._apply_v2(cfg)
            processed += event.state == "processed"
        return self.env["api.connect.config"]._notify(_("Reprocesadas: %s") % processed)
