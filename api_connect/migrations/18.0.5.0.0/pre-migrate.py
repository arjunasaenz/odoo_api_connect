"""Preserve historic attendance; require explicit mapping for ambiguous databases."""


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT count(*) FROM res_company")
    company_count = cr.fetchone()[0]
    cr.execute("SELECT count(*) FROM api_connect_config")
    config_count = cr.fetchone()[0]
    cr.execute("SELECT count(*) FROM api_connect_terminal")
    terminal_count = cr.fetchone()[0]
    if config_count > 1 or (company_count > 1 and (config_count or terminal_count)):
        raise RuntimeError("API Connect V2: respaldo y asignación explícita de empresa requeridos antes de migrar.")
