"""Deactivate legacy credentials and require explicit V2 linking on upgrade."""
import secrets


def migrate(cr, version):
    if not version:
        return
    cr.execute("""
        UPDATE api_connect_config SET base_url = 'https://api-connect.cloud',
          username = NULL, password = NULL, api_token = NULL, webhook_secret = NULL,
          webhook_id = NULL, tenant_uuid = NULL, recovery_enabled = FALSE, photo_secret = %s
    """, (secrets.token_urlsafe(32),))
    # Keep local primary keys and relational links; old remote identities are not authoritative in V2.
    cr.execute("UPDATE api_connect_terminal SET api_id = NULL, api_group_id = NULL, device_key = NULL, attendance_mode = 'disabled'")
    cr.execute("UPDATE api_connect_terminal_group SET api_id = NULL")
