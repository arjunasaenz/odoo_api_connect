"""Public API Connect V2 transport, independent of the Odoo ORM."""
import json
import base64
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID, uuid4


class ApiError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def origin(value):
    parsed = urlsplit(value or "")
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise ApiError("API Connect requiere una URL HTTPS de origen, sin ruta ni credenciales.")
    return value.rstrip("/")


def segment(value):
    if not isinstance(value, str) or not value or value in (".", ".."):
        raise ApiError("Identificador inválido.")
    return quote(value, safe="")


def uuid_segment(value):
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise ApiError("UUID inválido. Sincronice el registro primero.") from None


class V2Client:
    def __init__(self, base_url, api_token="", username="", password="", opener=None, tenant_id=None):
        self.base_url = origin(base_url)
        self._token = api_token
        self._uses_pat = bool(api_token)
        self._username = username
        self._password = password
        self._opener = opener or build_opener(NoRedirect())
        self._terminal_ids = {}
        self.tenant_id = tenant_id
        self._tenant_verified = False

    def _request(self, method, path, body=None, params=None, expected=(200,),
                 authenticated=True, headers=None, raw_body=None):
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise ApiError("Ruta inválida.")
        if authenticated and not self._token:
            if not self._username or not self._password:
                raise ApiError("Configure un API Token o credenciales JWT.")
            data = self._request("POST", "/auth/token",
                                 {"username": self._username, "password": self._password},
                                 authenticated=False)
            self._token = data.get("access_token") if isinstance(data, dict) else None
            if not self._token:
                raise ApiError("API Connect no devolvió un token.")
        url = self.base_url + "/api/v2" + path
        if params:
            url += "?" + urlencode(params)
        hdr = {"Accept": "application/json"}
        if body is not None:
            hdr["Content-Type"] = "application/json"
        if authenticated:
            hdr["Authorization"] = "Bearer " + self._token
        hdr.update(headers or {})
        try:
            request = Request(url, data=raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None),
                              headers=hdr, method=method)
            with self._opener.open(request, timeout=15) as response:
                if response.status not in expected:
                    raise ApiError("Respuesta inesperada de API Connect (%s)." % response.status)
                if response.status == 204:
                    return None
                raw = response.read(8 * 1024 * 1024 + 1)
                if len(raw) > 8 * 1024 * 1024:
                    raise ApiError("Respuesta demasiado grande.")
                return json.loads(raw)
        except HTTPError as exc:
            raise ApiError("API Connect rechazó la operación (HTTP %s)." % exc.code) from None
        except (URLError, TimeoutError, OSError, ValueError):
            raise ApiError("Error de comunicación o respuesta inválida de API Connect. "
                           "No reintente una escritura sin comprobar el resultado.") from None

    def pages(self, path, limit=100, params=None):
        offset = 0
        for _ in range(1000):
            data = self._request("GET", path, params={**(params or {}), "limit": limit, "offset": offset})
            if not isinstance(data, dict):
                raise ApiError("Respuesta paginada inválida.")
            items, total = data.get("items"), data.get("total")
            if (not isinstance(items, list) or type(total) is not int or total < 0
                    or len(items) > limit or data.get("offset") != offset
                    or data.get("limit") != limit):
                raise ApiError("Respuesta paginada inconsistente.")
            yield from items
            offset += len(items)
            if offset >= total:
                return
            if not items:
                raise ApiError("Página incompleta de API Connect.")
        raise ApiError("Límite de paginación excedido.")

    def verify_tenant(self):
        if self._tenant_verified:
            return
        if not self.tenant_id:
            raise ApiError("Tenant no configurado.")
        if not self._uses_pat and self._username and self._password:
            actor = self._request("GET", "/auth/me")
            if actor.get("tenant_id") != self.tenant_id:
                raise ApiError("Las credenciales pertenecen a otro tenant.")
            self._tenant_verified = True
        else:
            rows = self.list_terminals()
            if not rows:
                raise ApiError("No se pudo verificar el tenant del PAT: registre una terminal en el portal.")
        self._tenant_verified = True

    def list_terminals(self):
        values = list(self.pages("/terminals"))
        if self.tenant_id and any(item.get("tenant_id") != self.tenant_id for item in values):
            raise ApiError("Las credenciales pertenecen a otro tenant.")
        if self.tenant_id and values and self._uses_pat:
            self._tenant_verified = True
        for item in values:
            self._terminal_ids[item["sn"]] = uuid_segment(item["id"])
        return values

    def list_groups(self):
        return list(self.pages("/terminal-groups"))

    def terminal_id(self, serial):
        if serial not in self._terminal_ids:
            self.list_terminals()
        if serial not in self._terminal_ids:
            raise ApiError("Terminal no encontrada en el tenant autorizado.")
        return self._terminal_ids[serial]

    def terminal(self, terminal_id, suffix="", method="GET", body=None, expected=(200,)):
        return self._request(method, "/terminals/" + uuid_segment(terminal_id) + suffix,
                             body, expected=expected)

    def device(self, serial, suffix, method="POST", body=None, expected=(202,), headers=None):
        return self._request(method, "/terminals/" + segment(serial) + suffix, body,
                             expected=expected, headers=headers)

    def create_terminal(self, vals):
        return self._request("POST", "/terminals", {k:v for k,v in vals.items() if v is not None}, expected=(201,))

    def update_terminal(self, api_id, vals):
        return self.terminal(api_id, method="PUT", body=vals)

    def terminal_status(self, api_id):
        return self.terminal(api_id, "/status")

    def terminal_parameters(self, api_id):
        data = self.terminal(api_id, "/information")
        caps = self.terminal(api_id, "/capabilities")
        return {"DeviceType": data.get("device_type"), "~DeviceName": data.get("reported_model"),
                "LockCount": caps.get("lock_count"), "capabilities": caps.get("normalized_capabilities") or caps.get("capabilities", [])}

    def last_sync(self, sn):
        return self.terminal_status(self.terminal_id(sn)).get("last_communication_at")

    def create_group(self, vals):
        ids = [self.terminal_id(sn) for sn in vals.get("terminal_serials", [])]
        body = self._group_body(vals)
        group = self._request("POST", "/terminal-groups", body, expected=(201,))
        if ids:
            self._request("POST", "/terminal-groups/" + uuid_segment(group["id"]) + "/terminals",
                          {"terminal_ids": ids})
        return group

    @staticmethod
    def _group_body(vals):
        body = {k: vals[k] for k in ("name", "description") if k in vals}
        color = vals.get("color_code")
        if color and re.fullmatch(r"#?(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", color):
            body["color_code"] = color
        return body

    def update_group(self, api_id, vals):
        return self._request("PUT", "/terminal-groups/" + uuid_segment(api_id), self._group_body(vals))

    def delete_group(self, api_id):
        return self._request("DELETE", "/terminal-groups/" + uuid_segment(api_id), expected=(204,))

    def assign_terminal_group(self, sn, group_id):
        return self.terminal(self.terminal_id(sn), "/group", "PATCH",
                             {"group_id": uuid_segment(group_id) if group_id else None})

    def create_customer(self, sn, vals):
        return self.device(sn, "/device-users", body=vals)

    def update_customer(self, sn, vals):
        body = dict(vals)
        pin = body.pop("pin")
        body.pop("privilege", None)
        if body.pop("expiration_date", None):
            raise ApiError("La actualización V2 no admite expiración en este contrato.")
        return self.device(sn, "/device-users/" + segment(pin), "PUT", body)

    def delete_customer(self, sn, pin):
        return self.device(sn, "/device-users/" + segment(pin), "DELETE")

    def add_card(self, sn, pin, card_number):
        return self.device(sn, "/device-users/" + segment(pin) + "/cards", body={"card_number": card_number})

    def delete_card(self, sn, pin, card_number):
        return self.device(sn, "/device-users/" + segment(pin) + "/cards", "DELETE", {"card_number": card_number})

    def add_fingerprint(self, sn, pin, fp_id, template):
        return self.device(sn, "/device-users/" + segment(pin) + "/fingerprints",
                           body={"finger_index": fp_id, "template_base64": template})

    def add_biophoto(self, sn, pin, photo_url):
        return self.device(sn, "/device-users/" + segment(pin) + "/faces", body={"url": photo_url})

    def delete_biophoto(self, sn, pin):
        return self.device(sn, "/device-users/" + segment(pin) + "/faces", "DELETE")

    def bulk_create_customers(self, sn, customers, key=None):
        return self.device(sn, "/device-users/bulk", body={"users": customers},
                           headers={"Idempotency-Key": key or str(uuid4())})

    def open_door(self, sn, doors, seconds=5):
        return self.device(sn, "/doors/open", body={"door_ids": doors, "open_seconds": seconds})

    hk_open_door = open_door

    def unlock(self, sn, seconds=5):
        return self.terminal(self.terminal_id(sn), "/actions/open-door", "POST",
                             {"door_number": 1, "seconds": seconds}, (202,))

    def send_command(self, sn, cmd):
        action = {1:"reboot", 2:"clear-attendance", 3:"clear-data", 4:"sync-time", 5:"open-door"}.get(cmd)
        if not action:
            return self.unsupported()
        body = {"confirm": True} if cmd in (2, 3) else None
        return self.terminal(self.terminal_id(sn), "/actions/" + action, "POST", body, (202,))

    def response_logs(self, sn, date_str=None):
        return list(self.pages("/terminals/" + self.terminal_id(sn) + "/commands"))

    def command(self, command_id):
        return self._request("GET", "/commands/" + uuid_segment(command_id))

    def authorize_access(self, sn, pin, schedule_id, door_ids):
        return self.device(sn, "/device-users/" + segment(pin) + "/access",
                           body={"schedule_id": schedule_id, "door_ids": door_ids, "reader_id": 0})

    def bulk_authorize_access(self, sn, authorizations, key=None):
        return self.device(sn, "/device-users/access/bulk", body={"authorizations": authorizations},
                           headers={"Idempotency-Key": key or str(uuid4())})

    def bulk_items(self, bulk_id):
        return list(self.pages("/bulk-operations/" + uuid_segment(bulk_id) + "/items"))

    def bulk_operation(self, bulk_id):
        return self._request("GET", "/bulk-operations/" + uuid_segment(bulk_id))

    def list_webhooks(self):
        return self._request("GET", "/webhooks")

    def create_webhook(self, url):
        return self._request("POST", "/webhooks", {"url": url, "event_types": ["ATTENDANCE"]}, expected=(201,))

    def update_webhook(self, webhook_id, url):
        return self._request("PUT", "/webhooks/" + uuid_segment(webhook_id),
                             {"url": url, "event_types": ["ATTENDANCE"], "is_active": True})

    def rotate_webhook(self, webhook_id):
        return self._request("POST", "/webhooks/" + uuid_segment(webhook_id) + "/rotate-secret")

    def deliveries(self, webhook_id):
        return list(self.pages("/webhooks/" + uuid_segment(webhook_id) + "/deliveries"))

    def events(self, date_from, date_to):
        return self.pages("/events", params={"date_from": date_from, "date_to": date_to,
                                              "event_type": "ATTENDANCE", "order": "asc"})

    def add_photo(self, sn, pin, img_base64):
        try:
            image = base64.b64decode(img_base64, validate=True)
        except (ValueError, TypeError):
            raise ApiError("Imagen inválida.") from None
        if not image or len(image) > 1048576:
            raise ApiError("La imagen debe tener entre 1 byte y 1 MB.")
        if image.startswith(b"\x89PNG\r\n\x1a\n"):
            mime, filename = "image/png", "photo.png"
        elif image.startswith(b"\xff\xd8"):
            mime, filename = "image/jpeg", "photo.jpg"
        else:
            raise ApiError("Formato de imagen no admitido.")
        boundary = uuid4().hex
        raw = ("--" + boundary + "\r\nContent-Disposition: form-data; name=\"file\"; filename=\"" + filename +
               "\"\r\nContent-Type: " + mime + "\r\n\r\n").encode() + image + ("\r\n--" + boundary + "--\r\n").encode()
        return self._request("POST", "/terminals/" + segment(sn) + "/device-users/" + segment(pin) + "/photos",
                             expected=(202,), raw_body=raw,
                             headers={"Content-Type": "multipart/form-data; boundary=" + boundary})

    def set_schedule(self, sn, payload, update=False):
        path = "/access-schedules"
        if update:
            path += "/" + str(int(payload["schedule_id"]))
        return self.device(sn, path, "PUT" if update else "POST", payload)

    def zk_delete_access_time(self, sn, schedule_id):
        return self.device(sn, "/access-schedules/" + str(int(schedule_id)), "DELETE")

    def set_holiday(self, sn, payload, update=False):
        return self.device(sn, "/holidays", "PUT" if update else "POST", payload)

    def create_visitor(self, sn, payload):
        body = dict(payload)
        body.pop("access_group_number", None)
        return self.device(sn, "/visitors", body=body)

    def set_door_settings(self, sn, payload, brand=None):
        mapping = {"OpenDelayTime":"open_delay_seconds", "KeepOpenPeriodDoor":"keep_open_zone",
                   "ActivePeriodDoor":"active_timezone_id", "VerificationType":"verification_type",
                   "SensorType":"sensor_type", "SensorDelayTime":"sensor_delay_seconds",
                   "Reader1IOStatus":"reader_in_state", "Reader2IOStatus":"reader_out_state",
                   "WiegandInID":"wiegand_in_id", "WiegandOutID":"wiegand_out_id",
                   "SuperPassword":"super_password", "DuressPassword":"duress_password"}
        doors = payload.get("access_door_number", [])
        if len(doors) != 1:
            raise ApiError("Seleccione una sola puerta.")
        body = {mapping[k]: v for k, v in payload.items() if k in mapping}
        return self.device(sn, "/doors/" + str(int(doors[0])) + "/settings", body=body)

    def hk_factory_settings(self, sn):
        return self.device(sn, "/access/factory-reset")

    @staticmethod
    def unsupported(*args, **kwargs):
        raise ApiError("Función no disponible en el contrato público V2 revisado.")

    add_biodata = renew_expiration = invite_selfie = unsupported
    bulk_delete_customers = set_customer_access_group = unsupported
    restore_factory = hk_reset_access = unsupported
    set_wiegand = delete_wiegand = send_message = send_message_user = load_publicity = unsupported
    zk_set_access_group = unsupported
    webhook_retries = redis_health = unsupported
