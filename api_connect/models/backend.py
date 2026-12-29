import secrets
from datetime import datetime, timedelta, timezone
import logging

_logger = logging.getLogger(__name__)
from uuid import UUID

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from ..services.v2 import ApiError, V2Client, origin


class ApiConnectClient:
    """Translate transport failures at the Odoo boundary."""
    def __init__(self, config):
        try:
            self._transport = V2Client(config.base_url, config.api_token or "",
                                       config.username or "", config.password or "",
                                       tenant_id=config.tenant_uuid)
        except ApiError as exc:
            raise UserError(str(exc)) from None
        self._tenant = config.tenant_uuid

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        action = getattr(self._transport, name)

        def invoke(*args, **kwargs):
            try:
                if name != "list_terminals":
                    self._transport.verify_tenant()
                result = action(*args, **kwargs)
                if name == "events":
                    result = list(result)
                if name == "list_terminals":
                    if any(item.get("tenant_id") != self._tenant for item in result):
                        raise ApiError("Las terminales pertenecen a otro tenant.")
                return result
            except ApiError as exc:
                raise UserError(str(exc)) from None
        return invoke


class ApiConnectConfig(models.Model):
    _name = "api.connect.config"
    _description = "API Connect V2 - Configuración"
    _order = "id"

    company_id = fields.Many2one("res.company", required=True, default=lambda self: self.env.company,
                                 index=True, ondelete="restrict")
    tenant_uuid = fields.Char(string="UUID del tenant", copy=False)
    base_url = fields.Char(string="URL de API Connect", default="https://api-connect.cloud", required=True)
    api_token = fields.Char(string="API Token", copy=False, groups="api_connect.group_apiconnect_manager")
    username = fields.Char(string="Usuario (JWT)", copy=False, groups="api_connect.group_apiconnect_manager")
    password = fields.Char(string="Contraseña (JWT)", copy=False, groups="api_connect.group_apiconnect_manager")
    webhook_id = fields.Char(string="ID del webhook V2", readonly=True, copy=False)
    webhook_secret = fields.Char(string="Secret del webhook V2", readonly=True, copy=False,
                                 groups="api_connect.group_apiconnect_manager")
    photo_secret = fields.Char(default=lambda self: secrets.token_urlsafe(32), copy=False,
                               groups="api_connect.group_apiconnect_manager")
    punch_window_minutes = fields.Float(string="Ventana anti-repetición (min)", default=1.0, digits=(14, 2))
    pairing_global = fields.Boolean(string="Emparejamiento global", default=False)
    webhook_url_display = fields.Char(compute="_compute_webhook_url_display")
    recovery_enabled = fields.Boolean(string="Recuperar marcaciones automáticamente", default=False)
    recovery_checkpoint = fields.Datetime(string="Última recuperación", readonly=True, copy=False)

    _sql_constraints = [
        ("company_unique", "unique(company_id)", "Solo una configuración por empresa."),
        ("tenant_unique", "unique(tenant_uuid)", "Cada tenant V2 debe asignarse a una sola empresa."),
    ]

    @api.constrains("tenant_uuid", "base_url", "punch_window_minutes")
    def _validate_config(self):
        for cfg in self:
            try:
                origin(cfg.base_url)
                if cfg.tenant_uuid and str(UUID(cfg.tenant_uuid)) != cfg.tenant_uuid:
                    raise ValueError
            except (ApiError, ValueError):
                raise UserError(_("Configure un origen HTTPS y un UUID de tenant válido en minúsculas.")) from None
            if cfg.punch_window_minutes < 0:
                raise UserError(_("La ventana anti-repetición no puede ser negativa."))

    def write(self, vals):
        if "company_id" in vals and any(cfg.company_id.id != vals["company_id"] for cfg in self):
            raise UserError(_("La empresa de la configuración no puede modificarse."))
        if "tenant_uuid" in vals:
            for cfg in self:
                if cfg.tenant_uuid and cfg.tenant_uuid != vals["tenant_uuid"]:
                    raise UserError(_("No puede cambiar el tenant vinculado; requiere una migración explícita."))
        return super().write(vals)

    @api.model
    def get_singleton(self):
        cfg = self.search([("company_id", "=", self.env.company.id)], limit=1)
        return cfg or self.create({"company_id": self.env.company.id})

    @api.model
    def get_client(self):
        # No sudo for arbitrary callers: outbound operations are manager-only.
        self._require_manager()
        return self.get_singleton()._client()

    @api.model
    def _require_manager(self):
        if not self.env.su and not self.env.user.has_group("api_connect.group_apiconnect_manager"):
            raise UserError(_("Esta operación requiere el administrador de API Connect."))

    @api.model
    def _webhook_base_url(self):
        icp = self.env["ir.config_parameter"].sudo()
        return (icp.get_param("api_connect.web_base_url") or icp.get_param("web.base.url") or "").rstrip("/")

    def _webhook_url(self):
        self.ensure_one()
        return "%s/api_connect/v2/webhook/%s" % (self._webhook_base_url(), self.id)

    def _compute_webhook_url_display(self):
        for cfg in self:
            cfg.webhook_url_display = cfg._webhook_url()

    def _client(self):
        self.ensure_one()
        self._require_manager()
        if not self.tenant_uuid:
            raise UserError(_("Configure el UUID del tenant de API Connect V2."))
        if not self.api_token and not (self.username and self.password):
            raise UserError(_("Configure un API Token o credenciales JWT."))
        return ApiConnectClient(self)

    def action_open_config(self):
        self._require_manager()
        cfg = self.get_singleton()
        return {"type": "ir.actions.act_window", "res_model": self._name, "res_id": cfg.id,
                "view_mode": "form", "target": "current"}

    def _notify(self, message, msg_type="success"):
        return {"type": "ir.actions.client", "tag": "display_notification",
                "params": {"title": _("API Connect V2"), "message": message, "type": msg_type,
                           "sticky": msg_type != "success"}}

    def action_test_connection(self):
        self.ensure_one()
        data = self._client().list_terminals()
        if not data and self.api_token:
            return self._notify(_("Conexión correcta, pero no hay terminales para verificar el tenant."), "warning")
        self._client().verify_tenant()
        return self._notify(_("Conexión correcta. Terminales visibles: %s") % len(data))

    def action_register_webhook(self):
        self.ensure_one()
        client = self._client()
        url = self._webhook_url()
        if not url.startswith("https://"):
            raise UserError(_("Configure una URL pública HTTPS para Odoo."))
        if self.webhook_id:
            if not self.webhook_secret:
                raise UserError(_("Rote el secret del webhook antes de activarlo."))
            client.update_webhook(self.webhook_id, url)
        else:
            # Detect uncertain prior creation rather than silently duplicating subscriptions.
            if any(row.get("url") == url for row in client.list_webhooks()):
                raise UserError(_("Ya existe un webhook para esta URL. Revíselo en API Connect antes de continuar."))
            result = client.create_webhook(url)
            self.write({"webhook_id": str(UUID(result["id"])), "webhook_secret": result["secret"]})
        return self._notify(_("Webhook V2 registrado."))

    def action_rotate_webhook_secret(self):
        self.ensure_one()
        if not self.webhook_id:
            raise UserError(_("Registre el webhook primero."))
        result = self._client().rotate_webhook(self.webhook_id)
        self.write({"webhook_secret": result["secret"]})
        return self._notify(_("Secret del webhook V2 rotado."))

    def sync_groups_api(self):
        self.ensure_one()
        groups = self._client().list_groups()
        Group = self.env["api.connect.terminal.group"].with_company(self.company_id)
        for item in groups:
            api_id = str(UUID(item["id"]))
            existing = Group.search([("company_id", "=", self.company_id.id), ("api_id", "=", api_id)], limit=1)
            if not existing:
                legacy = Group.search([("company_id", "=", self.company_id.id), ("api_id", "=", False),
                                       ("name", "=", item["name"])])
                if len(legacy) > 1:
                    raise UserError(_("Hay grupos locales ambiguos. Revise sus nombres antes de sincronizar."))
                existing = legacy
            vals = {"api_id": api_id, "company_id": self.company_id.id,
                    "name": item["name"], "description": item.get("description") or False,
                    "color_code": item.get("color_code") or False}
            if existing:
                existing.write(vals)
            else:
                Group.create(vals)
        return len(groups)

    def action_sync_terminals(self):
        self.ensure_one()
        self._require_manager()
        return self.env["api.connect.terminal"].with_company(self.company_id).action_sync_from_api()

    def action_recover_events(self):
        self.ensure_one()
        self._require_manager()
        self.env.cr.execute("SELECT id FROM api_connect_config WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset(["recovery_checkpoint"])
        client = self._client()
        end = datetime.now(timezone.utc)
        start = (self.recovery_checkpoint.replace(tzinfo=timezone.utc) - timedelta(minutes=5)
                 if self.recovery_checkpoint else end - timedelta(hours=1))
        # Bounded windows; the next run continues a backlog rather than silently skipping it.
        end = min(end, start + timedelta(hours=24))
        rows = client.events(start.isoformat(), end.isoformat())
        try:
            rows.sort(key=lambda row: datetime.fromisoformat(row["occurred_at"].replace("Z", "+00:00")))
        except (KeyError, TypeError, ValueError, AttributeError):
            raise UserError(_("Respuesta de eventos inválida; no se avanzó el punto de control.")) from None
        Event = self.env["api.connect.event"].with_company(self.company_id).sudo()
        for row in rows:
            result = Event._process_v2({"tenant_id": self.tenant_uuid, **row}, self)
            if result.get("status") != 200:
                raise UserError(_("No se completó la recuperación. No se avanzó el punto de control."))
        self.recovery_checkpoint = end.replace(tzinfo=None)
        return self._notify(_("Eventos consultados: %s") % len(rows))

    @api.model
    def _cron_recover(self):
        for cfg in self.sudo().search([("recovery_enabled", "=", True), ("tenant_uuid", "!=", False)]):
            try:
                with self.env.cr.savepoint():
                    cfg.with_company(cfg.company_id).action_recover_events()
            except UserError:
                _logger.warning("API Connect V2: recuperación pendiente para una empresa.")

    def action_check_redis(self):
        raise UserError(_("La salud interna de Redis no forma parte del contrato público V2."))
