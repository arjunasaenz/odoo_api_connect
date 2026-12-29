import json
from odoo import fields, models, _


class ApiConnectCommandLog(models.Model):
    _name = "api.connect.command.log"
    _description = "API Connect - Comando enviado a terminal"
    _order = "sent_at desc, id desc"

    terminal_id = fields.Many2one(
        "api.connect.terminal", string="Terminal", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="terminal_id.company_id", store=True, index=True)
    command_ids_json = fields.Text(readonly=True)
    bulk_uuid = fields.Char(readonly=True)
    remote_status = fields.Char(readonly=True)
    sn = fields.Char(string="Serial", readonly=True)
    action = fields.Char(string="Acción", readonly=True)
    status = fields.Selection(
        [("ok", "Solicitud aceptada"), ("failed", "Fallido")],
        string="Resultado",
        readonly=True,
        index=True,
    )
    api_response = fields.Text(string="Recibo de API Connect", readonly=True)
    sent_at = fields.Datetime(string="Enviado", default=fields.Datetime.now, readonly=True)


    def action_refresh_tracking(self):
        for log in self:
            client = self.env["api.connect.config"].with_company(log.company_id).get_client()
            if log.bulk_uuid:
                data = client.bulk_operation(log.bulk_uuid)
                counters = ("total_items", "dispatched_items", "rejected_items", "failed_items",
                            "partial_items", "uncertain_items")
                summary = {key: data.get(key) for key in counters}
                summary.update(bulk_id=log.bulk_uuid, status=data.get("status"))
                summary["items"] = [
                    {key: item.get(key) for key in ("item_index", "status", "error_code", "command_ids")}
                    for item in client.bulk_items(log.bulk_uuid)
                ]
                log.write({"remote_status": data.get("status"), "api_response": json.dumps(summary)})
            else:
                states = [{"id": identifier, "status": client.command(identifier).get("status")}
                          for identifier in json.loads(log.command_ids_json or "[]")]
                if states:
                    log.write({"remote_status": ", ".join(x["status"] or "UNKNOWN" for x in states),
                               "api_response": json.dumps(states)})
        return self.env["api.connect.config"]._notify(_("Seguimiento actualizado."))
