import json
import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ApiConnectWebhookRetry(models.Model):
    _name = "api.connect.webhook.retry"
    _description = "API Connect - Webhook fallido (cola de reintentos)"
    _order = "event_time desc, id desc"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 index=True, ondelete="restrict")
    event_uuid = fields.Char(readonly=True)
    delivery_status = fields.Char(readonly=True)
    uuid = fields.Char(string="ID del reintento", readonly=True, index=True)
    estado = fields.Selection(
        [
            ("vivo", "Pendiente de entrega"),
            ("muerto", "Descartado (dead-letter)"),
            ("reprocesado", "Reprocesado en Odoo"),
        ],
        string="Estado",
        default="vivo",
        index=True,
    )
    sn = fields.Char(string="Serial", readonly=True)
    terminal_name = fields.Char(string="Terminal", readonly=True)
    pin = fields.Char(string="PIN", readonly=True)
    table = fields.Char(string="Tabla origen", readonly=True)
    event_time = fields.Char(string="Hora del evento", readonly=True)
    attempt = fields.Integer(string="Intentos", readonly=True)
    last_status_code = fields.Integer(string="Último código HTTP", readonly=True)
    last_error = fields.Text(string="Último error", readonly=True)
    created_at = fields.Char(string="Creado", readonly=True)
    next_retry_at = fields.Char(string="Próximo reintento", readonly=True)
    expires_at = fields.Char(string="Expira", readonly=True)
    payload = fields.Text(string="Payload", readonly=True)

    _sql_constraints = [
        (
            "uuid_uniq",
            "unique(uuid)",
            "El reintento ya está registrado",
        ),
    ]

    @api.model
    def action_sync_retries(self):
        cfg = self.env["api.connect.config"].get_singleton()
        if not cfg.webhook_id:
            raise UserError(_("Registre el webhook V2 primero."))
        rows = cfg._client().deliveries(cfg.webhook_id)
        for row in rows:
            status = row.get("status")
            existing = self.search([("company_id", "=", cfg.company_id.id),
                                    ("uuid", "=", row["id"])], limit=1)
            if not existing and status == "DELIVERED":
                continue
            vals = {"company_id": cfg.company_id.id, "uuid": row["id"], "event_uuid": row["event_id"],
                    "delivery_status": status, "estado": "muerto" if status == "FAILED" else
                    "reprocesado" if status == "DELIVERED" else "vivo", "attempt": row["attempts"],
                    "last_status_code": row.get("last_status_code") or 0,
                    "next_retry_at": row.get("next_retry_at") or False}
            if existing:
                existing.write(vals)
            else:
                self.create(vals)
        return cfg._notify(_("Entregas V2 consultadas: %s") % len(rows))

    def action_reprocess(self):
        raise UserError(_("Use Recuperar eventos desde Configuración. V2 no publica un reintento manual."))
