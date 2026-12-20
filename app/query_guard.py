"""Fail closed on unexpected SQL shapes in the scheduler's read pool.

Only SQLAlchemy Core Select objects reach this guard. Parse the *actual* compiled
Postgres template, including expanded IN lists. Never interpolate data into SQL.
"""

import json
import re
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from pglast.parser import ParseError, parse_sql_json
from sqlalchemy.sql import Select

from app.capabilities import READER_PROBE, SCHEMA_VERSION
from app.tables import metadata

_BIND = re.compile(r"%\(([a-zA-Z_][a-zA-Z_0-9]*)\)s")
SET_ACTOR = "SELECT pg_catalog.set_config('domesly.actor_id', %(actor_id)s, true)"
_COLUMNS = {name: set(table.c.keys()) for name, table in metadata.tables.items()}
_NODES = {
    "RangeVar",
    "JoinExpr",
    "ColumnRef",
    "String",
    "ResTarget",
    "SortBy",
    "BoolExpr",
    "A_Expr",
    "A_Const",
    "TypeCast",
    "ParamRef",
    "FuncCall",
    "List",
    "RowExpr",
}


class UnsafeRead(ValueError):
    """The compiled template is outside the application's read vocabulary."""


def _require(condition: bool) -> None:
    if not condition:
        raise UnsafeRead("Read outside policy")


def _names(fields: list[dict[str, Any]]) -> tuple[str, ...]:
    return tuple(field["String"]["sval"] for field in fields)


def _visit(tree: Any) -> None:
    if isinstance(tree, list):
        for item in tree:
            _visit(item)
    if not isinstance(tree, dict):
        return
    for kind, node in tree.items():
        if kind[0].isupper():
            _require(kind in _NODES)
        if kind == "RangeVar":
            _require(
                node["relname"] in _COLUMNS
                and not {"schemaname", "catalogname", "alias"} & node.keys()
            )
        elif kind == "ColumnRef":
            table, column = _names(node["fields"])
            _require(column in _COLUMNS[table])
        elif kind == "RowExpr":
            # Allow only the calendar's two-column seek key or a pair of binds.
            first, second = node["args"]
            if "ColumnRef" in first:
                _require(
                    _names(first["ColumnRef"]["fields"]) == ("appointments", "start_at")
                    and _names(second["ColumnRef"]["fields"]) == ("appointments", "id")
                )
            else:
                _require(all("ParamRef" in arg["TypeCast"]["arg"] for arg in (first, second)))
        elif kind == "FuncCall":
            _require(
                _names(node["funcname"])
                in {("pg_catalog", "like_escape"), ("public", "domesly_available")}
            )
        elif kind == "TypeCast":
            datatype = _names(node["typeName"]["names"])
            bounds = node["typeName"].get("arrayBounds")
            if bounds is not None:
                _require(datatype == ("uuid",) and bounds == [{"Integer": {"ival": -1}}])
                _visit(node["arg"])
                continue
            _require(
                datatype
                in {
                    ("uuid",),
                    ("tstzrange",),
                    ("pg_catalog", "timestamptz"),
                    ("pg_catalog", "int4"),
                    ("pg_catalog", "varchar"),
                }
            )
        elif kind == "A_Expr":
            _require(_names(node["name"]) in {("=",), (">",), ("<",), ("&&",), ("~~*",)})
        _visit(node)


@lru_cache(maxsize=256)
def _plan(sql: str) -> str | int:
    bindings: list[str] = []

    def marker(match: re.Match[str]) -> str:
        bindings.append(match[1])
        return f"${len(bindings)}"

    try:
        statements = json.loads(parse_sql_json(_BIND.sub(marker, sql)))["stmts"]
        _require(len(statements) == 1)
        query = statements[0]["stmt"]["SelectStmt"]
        _require(query["op"] == "SETOP_NONE" and query["limitOption"] == "LIMIT_OPTION_COUNT")
        _require(
            set(query)
            <= {
                "targetList",
                "fromClause",
                "whereClause",
                "sortClause",
                "limitCount",
                "limitOption",
                "limitOffset",
                "op",
            }
        )
        _require(len(query["fromClause"]) == 1)
        _visit(query)
        limit = query["limitCount"]
        if "TypeCast" in limit:
            limit = limit["TypeCast"]["arg"]
        if "ParamRef" in limit:
            position = limit["ParamRef"]["number"]
            _require(type(position) is int and 1 <= position <= len(bindings))
            return bindings[int(position) - 1]
        return int(limit["A_Const"]["ival"]["ival"])
    except UnsafeRead:
        raise
    except (ParseError, KeyError, IndexError, TypeError, ValueError) as exc:
        raise UnsafeRead("Unsupported read template") from exc


def validate_read(sql: str, parameters: Mapping[str, Any]) -> None:
    binding = _plan(sql)
    limit = parameters.get(binding) if isinstance(binding, str) else binding
    # A page can contain 100 meetings with up to 21 participant rows each.
    _require(type(limit) is int and 1 <= limit <= 2100)


def guard_read(
    conn: Any, cursor: Any, statement: str, parameters: Any, context: Any, executemany: bool
) -> None:
    # The sole health-check template has fixed SQL, role and schema version.
    if statement == READER_PROBE:
        _require(not executemany and parameters == {"role": "reader", "revision": SCHEMA_VERSION})
        return
    # The transaction wrapper issues this one statement before application reads.
    if statement == SET_ACTOR:
        _require(
            not executemany
            and isinstance(parameters, Mapping)
            and isinstance(parameters.get("actor_id"), str)
            and re.fullmatch(r"[0-9a-f-]{36}", parameters["actor_id"]) is not None
        )
        return
    _require(
        not executemany
        and context.compiled is not None
        and isinstance(context.compiled.statement, Select)
        and isinstance(parameters, Mapping)
    )
    validate_read(statement, parameters)
