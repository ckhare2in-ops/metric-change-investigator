"""Database access. The agent only ever uses `read`, which connects as a SELECT-only role."""
import re
import pandas as pd
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from .config import ADMIN_URL, RO_PASSWORD, RO_USER

RO_URL = make_conninfo(ADMIN_URL, user=RO_USER, password=RO_PASSWORD)


def admin(**kw):
    return psycopg.connect(ADMIN_URL, **kw)


def check_schema(name: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,40}", name):
        raise ValueError(f"bad schema name {name!r}")
    return name


def read(query: str, params=None, schema: str = "mart") -> pd.DataFrame:
    """Run one query as the read-only role. `schema` decides which orders_fact is visible."""
    opts = f"-c search_path={check_schema(schema)} -c statement_timeout=8000 -c default_transaction_read_only=on"
    with psycopg.connect(RO_URL, options=opts) as con, con.cursor() as cur:
        cur.execute(query, params)
        return pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])


def ensure_readonly_role():
    with admin(autocommit=True) as con:
        if not con.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (RO_USER,)).fetchone():
            con.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(RO_USER)))
        con.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(sql.Identifier(RO_USER), sql.Literal(RO_PASSWORD)))


def grant_read(schema: str, con):
    s, r = sql.Identifier(check_schema(schema)), sql.Identifier(RO_USER)
    con.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(s, r))
    con.execute(sql.SQL("GRANT SELECT ON {}.orders_fact, {}.events TO {}").format(s, s, r))
