"""Checks on SQL written by the LLM. The read-only database role is the second line of defence."""
import sqlglot
from sqlglot import exp

ALLOWED_FUNCS = {"count", "sum", "avg", "min", "max", "round", "coalesce", "nullif", "abs", "stddev", "stddevsamp",
                 "percentilecont", "cast", "case", "if", "greatest", "least", "and", "or", "filter", "extract",
                 "timestamptrunc", "datetrunc", "rownumber", "lag", "rank", "tsordstodate", "date", "not", "trycast"}


class UnsafeSQL(ValueError):
    pass


def check_sql(sql: str, limit: int = 20) -> str:
    try:
        stmts = [s for s in sqlglot.parse(sql, read="postgres") if s]
    except sqlglot.errors.SqlglotError as e:
        raise UnsafeSQL(f"could not parse SQL: {str(e)[:150]}")
    if len(stmts) != 1 or not isinstance(stmts[0], exp.Select):
        raise UnsafeSQL("only a single SELECT is allowed")
    tree = stmts[0]
    if any(tree.find_all(exp.Insert, exp.Update, exp.Delete, exp.Drop, exp.Create, exp.Command, exp.Into, exp.Lock)):
        raise UnsafeSQL("only reading is allowed")
    ctes = {c.alias for c in tree.find_all(exp.CTE)}
    for t in tree.find_all(exp.Table):
        if t.db or t.catalog or t.name not in ctes | {"orders_fact"}:
            raise UnsafeSQL(f"table {t.sql()} is not allowed; use orders_fact")
    for f in tree.find_all(exp.Func):
        name = (f.name if isinstance(f, exp.Anonymous) else f.key).lower().replace("_", "")
        if name not in ALLOWED_FUNCS:
            raise UnsafeSQL(f"function {name} is not allowed")
    return f"SELECT * FROM ({tree.sql(dialect='postgres')}) AS q LIMIT {limit}"
