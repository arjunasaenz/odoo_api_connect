import base64
import hashlib
import hmac
import json
import time

from odoo import http
from odoo.http import request

from ..services.events import verify_signature


class ApiConnectWebhookController(http.Controller):
    @staticmethod
    def _response(result):
        return request.make_response(json.dumps(result), status=result.get("status", 200),
                                     headers={"Content-Type": "application/json"})

    @http.route("/api_connect/v2/webhook/<int:config_id>", type="http", auth="public",
                methods=["POST"], csrf=False, save_session=False, readonly=False)
    def webhook(self, config_id):
        cfg = request.env["api.connect.config"].sudo().browse(config_id).exists()
        req = request.httprequest
        # Read at most 64 KiB, even for requests without a Content-Length.
        raw = req.stream.read(65537)
        if len(raw) > 65536:
            return self._response({"status": 413, "error": "payload demasiado grande"})
        if not cfg or not verify_signature(cfg.webhook_secret, req.headers.get("X-ApiConnect-Timestamp"),
                                           req.headers.get("X-ApiConnect-Signature"), raw, time.time()):
            return self._response({"status": 401, "error": "unauthorized"})
        try:
            payload = json.loads(raw)
        except (ValueError, UnicodeError):
            return self._response({"status": 400, "error": "json inválido"})
        if not isinstance(payload, dict) or payload.get("event_id") != req.headers.get("X-ApiConnect-Event-Id"):
            return self._response({"status": 400, "error": "event_id inválido"})
        result = request.env["api.connect.event"].sudo().with_company(cfg.company_id)._process_v2(payload, cfg)
        return self._response(result)

    @http.route("/api_connect/v2/photo/<int:config_id>/<int:employee_id>/<int:expires>/<string:signature>",
                type="http", auth="public", methods=["GET"], csrf=False, save_session=False, readonly=True)
    def employee_photo(self, config_id, employee_id, expires, signature):
        cfg = request.env["api.connect.config"].sudo().browse(config_id).exists()
        now = int(time.time())
        if not cfg or not cfg.photo_secret or not now <= expires <= now + 600:
            return request.make_response("forbidden", status=403)
        material = ("%s:%s:%s" % (config_id, employee_id, expires)).encode()
        expected = hmac.new(cfg.photo_secret.encode(), material, hashlib.sha256).hexdigest()
        if not signature.isascii() or not hmac.compare_digest(signature, expected):
            return request.make_response("forbidden", status=403)
        employee = request.env["hr.employee"].sudo().browse(employee_id).exists()
        if not employee or employee.company_id != cfg.company_id or not employee.image_1920:
            return request.make_response("not found", status=404)
        data = base64.b64decode(employee.image_1920)
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            content_type = "image/png"
        elif data.startswith(b"\xff\xd8"):
            content_type = "image/jpeg"
        else:
            return request.make_response("unsupported image", status=415)
        return request.make_response(data, headers={"Content-Type": content_type,
                                                    "Cache-Control": "no-store"})
