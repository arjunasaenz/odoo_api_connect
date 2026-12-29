import json
import logging
from datetime import timedelta

import pytz
from dateutil import parser as dateutil_parser
from odoo import _, api, fields, models
from odoo.exceptions import UserError
_logger = logging.getLogger(__name__)

ONLINE_WINDOW_MINUTES = 15


def _parse_date(value):
    if not value:
        return False
    if isinstance(value, str):
        try:
            return dateutil_parser.isoparse(value).date()
        except (ValueError, TypeError):
            return False
    return value


class ApiConnectTerminalGroup(models.Model):
    _name = "api.connect.terminal.group"
    _description = "API Connect - Grupo de terminales"
    _order = "name"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 index=True, ondelete="restrict")
    name = fields.Char(string="Nombre", required=True)
    api_id = fields.Char(string="ID en API Connect", readonly=True, copy=False, index=True)
    description = fields.Char(string="Descripción")
    color_code = fields.Char(
        string="Color",
        default="blue",
        help="Código de color tal como lo usa API Connect (blue, red, green...)",
    )
    terminal_ids = fields.One2many("api.connect.terminal", "group_id", string="Terminales")

    _sql_constraints = [
        ("api_id_uniq", "unique(api_id)", "El grupo ya está sincronizado"),
    ]

    def write(self, vals):
        if "company_id" in vals and any(r.company_id.id != vals["company_id"] for r in self):
            raise UserError(_("No se puede cambiar la empresa de un registro de API Connect."))
        return super().write(vals)

    def action_create_in_api(self):
        for group in self:
            client = self.env["api.connect.config"].with_company(group.company_id).get_client()
            if group.api_id:
                raise UserError(_("El grupo %s ya existe en API Connect") % group.name)
            data = client.create_group({
                "name": group.name,
                "description": group.description or None,
                "color_code": group.color_code or "blue",
                "terminal_serials": group.terminal_ids.mapped("sn"),
            })
            group.write({"api_id": str(data.get("id") or "")})
        return self.env["api.connect.config"]._notify(_("Grupos creados en API Connect"))

    def action_update_in_api(self):
        for group in self:
            client = self.env["api.connect.config"].with_company(group.company_id).get_client()
            if not group.api_id:
                raise UserError(
                    _("Cree primero el grupo %s en API Connect") % group.name
                )
            client.update_group(group.api_id, {
                "name": group.name,
                "description": group.description or None,
                "color_code": group.color_code or "blue",
            })
        return self.env["api.connect.config"]._notify(_("Grupos actualizados en API Connect"))

    def action_delete_from_api(self):
        for group in self:
            client = self.env["api.connect.config"].with_company(group.company_id).get_client()
            if group.api_id:
                client.delete_group(group.api_id)
            group.terminal_ids.write({"group_id": False, "api_group_id": False})
            group.unlink()
        return self.env["api.connect.config"]._notify(
            _("Grupos eliminados (también en API Connect)"), "warning"
        )


class ApiConnectTerminalDoor(models.Model):
    _name = "api.connect.terminal.door"
    _description = "API Connect - Puerta de terminal"
    _order = "terminal_id, door_number"

    terminal_id = fields.Many2one(
        "api.connect.terminal", string="Terminal", required=True, ondelete="cascade"
    )
    company_id = fields.Many2one(related="terminal_id.company_id", store=True, index=True)
    door_number = fields.Integer(string="Número de puerta", required=True)
    name = fields.Char(string="Nombre de la puerta", required=True)
    open_time = fields.Integer(string="Segundos abierta", default=5)

    _sql_constraints = [
        (
            "door_uniq",
            "unique(terminal_id, door_number)",
            "Puerta duplicada en la terminal",
        ),
    ]

    def action_open_door(self):
        for door in self:
            if door.terminal_id.brand == "HK":
                call = lambda c, d=door: c.hk_open_door(
                    d.terminal_id.sn, [d.door_number], d.open_time
                )
            else:
                call = lambda c, d=door: c.open_door(
                    d.terminal_id.sn, [d.door_number], d.open_time
                )
            door.terminal_id._call_api_logged(
                _("Abrir puerta %s") % door.door_number, call
            )
        return self.env["api.connect.config"]._notify(_("Apertura enviada"))

    def action_open_door_settings(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "res_model": "api.connect.door.settings.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {
                "default_terminal_id": self.terminal_id.id,
                "default_door_number": self.door_number,
            },
        }


class ApiConnectTerminal(models.Model):
    _name = "api.connect.terminal"
    _description = "API Connect - Terminal"
    _order = "name"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 index=True, ondelete="restrict")
    name = fields.Char(string="Nombre", required=True)
    sn = fields.Char(string="Número de serie", required=True, index=True)
    attendance_mode = fields.Selection([("disabled", "No genera asistencia"), ("in", "Entrada"),
                                        ("out", "Salida"), ("auto", "Automática")],
                                       default="disabled", required=True, string="Modo asistencia")
    connectivity_status = fields.Char(readonly=True)
    capabilities_json = fields.Text(readonly=True)
    model = fields.Char(string="Modelo")
    brand = fields.Selection(
        [("ZK", "ZKTeco"), ("HK", "Hikvision")],
        string="Marca",
        default="ZK",
        required=True,
    )
    tz = fields.Char(string="Zona horaria")
    group_id = fields.Many2one(
        "api.connect.terminal.group",
        string="Grupo de terminales",
        check_company=True,
        help="Terminales del mismo grupo comparten el ciclo de entrada/salida. "
             "Sin grupo quedan en el grupo general.",
    )
    api_group_id = fields.Char(
        string="Grupo en API Connect",
        readonly=True,
        copy=False,
        index=True,
        help="UUID del grupo tal como viene de la API",
    )
    api_id = fields.Char(string="ID en API Connect", readonly=True, copy=False, index=True)
    device_id = fields.Char(string="Device ID (Hikvision)", copy=False)
    device_key = fields.Char(
        string="Device Key (Hikvision)",
        copy=False,
        groups="api_connect.group_apiconnect_manager",
    )
    auto_renew = fields.Boolean(string="Auto-renovación", readonly=True)
    expire_day = fields.Date(string="Vence", readonly=True)
    last_sync = fields.Datetime(string="Última conexión", readonly=True)
    device_type = fields.Char(string="Tipo de equipo", readonly=True)
    device_name = fields.Char(string="Nombre interno del equipo", readonly=True)
    door_count = fields.Integer(string="Puertas (lock count)", readonly=True)
    reader_count = fields.Integer(string="Lectores", readonly=True)
    parameters_json = fields.Text(string="Parámetros del dispositivo", readonly=True)
    params_synced_at = fields.Datetime(string="Parámetros al", readonly=True)
    door_ids = fields.One2many(
        "api.connect.terminal.door", "terminal_id", string="Puertas"
    )
    command_ids = fields.One2many(
        "api.connect.command.log", "terminal_id", string="Comandos"
    )
    access_schedule_ids = fields.One2many(
        "api.connect.access.schedule", "terminal_id", string="Horarios de acceso"
    )
    access_holiday_ids = fields.One2many(
        "api.connect.access.holiday", "terminal_id", string="Feriados de acceso"
    )
    schedule_count = fields.Integer(compute="_compute_schedule_count")

    @api.depends("access_schedule_ids")
    def _compute_schedule_count(self):
        for terminal in self:
            terminal.schedule_count = len(terminal.access_schedule_ids)
    online = fields.Boolean(
        string="En línea",
        compute="_compute_online",
        search="_search_online",
    )

    _sql_constraints = [
        ("sn_uniq", "unique(company_id, sn)", "El número de serie ya está registrado en Odoo"),
    ]

    @api.model
    def _search_online(self, operator, value):
        if operator not in ("=", "!="):
            operator = "="
        want_online = (operator == "=") == bool(value)
        return [("connectivity_status", "=" if want_online else "!=", "ONLINE")]

    @api.depends("connectivity_status")
    def _compute_online(self):
        for terminal in self:
            terminal.online = terminal.connectivity_status == "ONLINE"

    def _sync_vals(self, item):
        api_group = item.get("terminal_group_id")
        group_record = False
        if api_group:
            group_record = self.env["api.connect.terminal.group"].search(
                [("company_id", "=", self.env.company.id), ("api_id", "=", str(api_group))], limit=1
            )
        return {
            "company_id": self.env.company.id,
            "name": item.get("name") or item.get("sn"),
            "sn": item.get("sn"),
            "model": item.get("model"),
            "brand": (item.get("brand") or "ZK").upper(),
            "tz": item.get("tz"),
            "api_group_id": str(api_group) if api_group else False,
            "group_id": group_record.id if group_record else False,
            "api_id": str(item.get("id") or ""),

        }

    @api.model
    def action_sync_from_api(self):
        self.env["api.connect.config"]._require_manager()
        client = self.env["api.connect.config"].get_client()
        self.env["api.connect.config"].get_singleton().sync_groups_api()
        terminals = client.list_terminals()
        for item in terminals:
            if not item.get("sn"):
                continue
            existing = self.search([("company_id", "=", self.env.company.id), ("sn", "=", item["sn"])], limit=1)
            if existing:
                if existing.api_id and existing.api_id != str(item["id"]):
                    raise UserError(_("Conflicto de UUID: revise la terminal antes de sincronizar."))
                existing.write(self._sync_vals(item))
            else:
                self.create(self._sync_vals(item))
        return self.env["api.connect.config"]._notify(
            _("Sincronización completada: %s terminales") % len(terminals)
        )

    def write(self, vals):
        if "company_id" in vals and any(r.company_id.id != vals["company_id"] for r in self):
            raise UserError(_("No se puede cambiar la empresa de un registro de API Connect."))
        return super().write(vals)

    def action_create_in_api(self):
        for terminal in self:
            client = self.env["api.connect.config"].with_company(terminal.company_id).get_client()
            if terminal.api_id:
                raise UserError(
                    _("La terminal %s ya existe en API Connect") % terminal.sn
                )
            if not terminal.model:
                raise UserError(
                    _("Indica el modelo de la terminal %s") % terminal.sn
                )
            vals = {
                "sn": terminal.sn,
                "name": terminal.name,
                "model": terminal.model,
                "brand": terminal.brand or "ZK",
                "tz": terminal.tz or "UTC",
                "terminal_group_id": terminal.group_id.api_id or None,
            }
            if (terminal.brand or "ZK") == "HK":
                if not terminal.device_id or not terminal.device_key:
                    raise UserError(
                        _(
                            "Las terminales Hikvision requieren Device ID y Device Key "
                            "(%s)"
                        )
                        % terminal.sn
                    )
                vals["device_id"] = terminal.device_id
                vals["device_key"] = terminal.device_key
            try:
                data = client.create_terminal(vals)
            except UserError as exc:
                if "already registered" in str(exc):
                    self.action_sync_from_api()
                    return self.env["api.connect.config"]._notify(
                        _("La terminal ya estaba registrada; lista sincronizada."),
                        "warning",
                    )
                raise
            terminal.write({
                "api_id": str(data.get("id") or ""),
                "name": data.get("name") or terminal.name,
                "model": data.get("model") or terminal.model,
                "brand": (data.get("brand") or terminal.brand or "ZK").upper(),
                "tz": data.get("tz") or terminal.tz,
                "device_key": False,

            })
        return self.env["api.connect.config"]._notify(_("Terminales creadas en API Connect"))

    @api.model
    def _cron_heartbeat(self):
        configs = self.env["api.connect.config"].sudo().search([("tenant_uuid", "!=", False)])
        for cfg in configs:
            try:
                client = cfg.with_company(cfg.company_id)._client()
                for terminal in self.sudo().search([("company_id", "=", cfg.company_id.id), ("api_id", "!=", False)]):
                    data = client.terminal_status(terminal.api_id)
                    stamp = data.get("last_communication_at")
                    last = dateutil_parser.isoparse(stamp).astimezone(pytz.utc).replace(tzinfo=None) if stamp else False
                    terminal.write({"last_sync": last, "connectivity_status": data.get("connectivity_status")})
            except (UserError, ValueError, TypeError):
                _logger.warning("API Connect V2: no se pudo consultar estado de terminales.")

    def _log_command(self, action_label, client, status, response):
        self.ensure_one()
        data = response if isinstance(response, dict) else {}
        command_ids = data.get("command_ids") or [(item.get("command_id") or item.get("id")) for item in data.get("commands", [])
                                                     if isinstance(item, dict) and (item.get("command_id") or item.get("id"))]
        # Store only neutral receipt data; never raw device response or biometric content.
        if isinstance(response, list):
            data = {"commands": response, "status": "HISTORY"}
            command_ids = [row["id"] for row in response if isinstance(row, dict) and row.get("id")]
        summary = {"status": data.get("status"), "command_ids": command_ids,
                   "bulk_id": data.get("bulk_id"), "operation": data.get("operation")}
        if data.get("error") or str(data.get("status", "")).upper() in ("FAILED", "REJECTED", "PARTIAL", "UNCERTAIN"):
            status = "failed"
        self.env["api.connect.command.log"].sudo().create({
            "terminal_id": self.id, "sn": self.sn, "action": action_label,
            "status": status, "api_response": json.dumps(summary),
            "command_ids_json": json.dumps(command_ids), "bulk_uuid": data.get("bulk_id") or False,
            "remote_status": data.get("status") or False,
        })

    def _call_api_logged(self, action_label, api_call):
        self.ensure_one()
        self.check_access("read")
        client = self.env["api.connect.config"].with_company(self.company_id).get_client()
        try:
            data = api_call(client)
            self._log_command(action_label, client, "ok", data)
            return data
        except UserError as exc:
            self._log_command(action_label, client, "failed", {})
            raise

    def action_refresh_parameters(self):
        for terminal in self:
            client = self.env["api.connect.config"].with_company(terminal.company_id).get_client()
            if not terminal.api_id:
                raise UserError(
                    _("Registre o sincronice la terminal %s primero") % terminal.sn
                )
            params = client.terminal_parameters(terminal.api_id)
            terminal._apply_parameters(params)
            terminal._log_command(_("Consultar parámetros"), client, "ok", json.dumps(
                params, ensure_ascii=False, default=str
            )[:4000])
        return self.env["api.connect.config"]._notify(_("Parámetros actualizados"))

    def _apply_parameters(self, params):
        self.ensure_one()
        def _int(key):
            try:
                return int(params.get(key) or 0)
            except (TypeError, ValueError):
                return 0
        lock_count = _int("LockCount")
        self.write({
            "device_type": params.get("DeviceType") or "",
            "device_name": params.get("~DeviceName") or "",
            "door_count": lock_count,
            "reader_count": _int("ReaderCount"),
            "parameters_json": json.dumps(params, indent=1, ensure_ascii=False)[:16000],
            "capabilities_json": json.dumps(params.get("capabilities", []), ensure_ascii=False),
            "params_synced_at": fields.Datetime.now(),
        })
        Door = self.env["api.connect.terminal.door"].sudo()
        for number in range(1, lock_count + 1):
            if not Door.search_count([
                ("terminal_id", "=", self.id),
                ("door_number", "=", number),
            ]):
                Door.create({
                    "terminal_id": self.id,
                    "door_number": number,
                    "name": _("Puerta %s") % number,
                })

    def action_update_in_api(self):
        for terminal in self:
            if not terminal.api_id:
                raise UserError(
                    _("Registre o sincronice la terminal %s primero") % terminal.sn
                )
            terminal._call_api_logged(_("Actualizar terminal"), lambda c, t=terminal: c.update_terminal(
                t.api_id,
                {
                    "name": t.name,
                    "model": t.model,
                    "tz": t.tz or "UTC",
                    "terminal_group_id": t.group_id.api_id or None,
                },
            ))
        return self.env["api.connect.config"]._notify(_("Terminal actualizada en API Connect"))

    def _run_command(self, cmd, label):
        for terminal in self:
            terminal._call_api_logged(label, lambda c, t=terminal: c.send_command(t.sn, cmd))
        return self.env["api.connect.config"]._notify(_("%s enviado a %s terminal(es)") % (label, len(self)))

    def action_cmd_reboot(self):
        return self._run_command(1, _("Reiniciar terminal"))

    def action_cmd_clear_log(self):
        return self._run_command(2, _("Borrar logs"))

    def action_cmd_clear_data(self):
        return self._run_command(3, _("Borrar datos"))

    def action_cmd_sync_time(self):
        return self._run_command(4, _("Sincronizar hora"))

    def action_cmd_unlock(self):
        return self._run_command(5, _("Abrir puertas (AC_UNLOCK)"))

    def action_cmd_reload_options(self):
        return self._run_command(6, _("Reload options"))

    def action_cmd_check(self):
        return self._run_command(7, _("Check"))

    def action_unlock_quick(self):
        for terminal in self:
            terminal._call_api_logged(_("Desbloqueo rápido"), lambda c, t=terminal: c.unlock(t.sn, 5))
        return self.env["api.connect.config"]._notify(_("Desbloqueo enviado (5 s)"))

    def action_restore_factory(self):
        for terminal in self:
            terminal._call_api_logged(_("Restaurar fábrica"), lambda c, t=terminal: c.restore_factory(t.sn))
        return self.env["api.connect.config"]._notify(_("Restauración enviada"), "warning")

    def action_hk_reset_access(self):
        for terminal in self:
            terminal._call_api_logged(_("Reset de acceso (HK)"), lambda c, t=terminal: c.hk_reset_access(t.sn))
        return self.env["api.connect.config"]._notify(_("Reset de acceso enviado"), "warning")

    def action_hk_factory_settings(self):
        for terminal in self:
            terminal._call_api_logged(_("Fábrica de puertas (HK)"), lambda c, t=terminal: c.hk_factory_settings(t.sn))
        return self.env["api.connect.config"]._notify(_("Comando enviado"), "warning")

    def action_fetch_responses(self):
        from datetime import datetime as dt
        today = dt.utcnow().strftime("%Y-%m-%d")
        for terminal in self:
            terminal._call_api_logged(
                _("Consultar respuestas (%s)") % today,
                lambda c, t=terminal: c.response_logs(t.sn, today),
            )
        return self.env["api.connect.config"]._notify(_("Respuestas consultadas (revisa el log de comandos)"))
