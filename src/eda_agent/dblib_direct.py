# SPDX-License-Identifier: Apache-2.0
"""Read a database library (.DbLib) straight from Python over ADO.

``library.query_dblib`` and ``library.get_dblib_record`` in the Altium
bridge read every row through TADOQuery and match it in interpreted
DelphiScript: a few hundred rows took one to two minutes. The same rows
read here through ADODB (pywin32) take well under a second.

This module mirrors the Pascal handlers (Library.pas, DbLibSearchOne and
Lib_GetDbLibRecord): the same table list, quoting, key / symbol /
footprint column resolution and reply shape. It reads the .DbLib file
itself instead of asking Altium for the definition.

Every entry point returns ``None`` when it cannot answer (not Windows, no
pywin32, a file it cannot read, a connection that fails); the tool then
asks Altium as before. Set ``EDA_AGENT_DBLIB_DIRECT=0`` to always ask
Altium. Nothing here ever returns the connection string.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any, Optional

_JET_ACE = ("microsoft.jet.oledb", "microsoft.ace.oledb")
_SQL_QUOTE_PAIRS = ("[]", '""', "``")
_AD_VAR_WCHAR = 202
_AD_PARAM_INPUT = 1


def enabled() -> bool:
    """True when the direct read may be tried on this machine."""
    if sys.platform != "win32":
        return False
    return os.environ.get("EDA_AGENT_DBLIB_DIRECT", "1").strip().lower() not in (
        "0", "false", "no", "off")


# ---------------------------------------------------------------------------
# The .DbLib definition
# ---------------------------------------------------------------------------

def _is_table_section(name: str) -> bool:
    return name.lower().startswith("table") and name[5:].isdigit()


@dataclass
class DbLibDef:
    path: str
    globals: dict[str, str] = field(default_factory=dict)  # lower key -> value
    tables: list[dict[str, str]] = field(default_factory=list)  # lower keys
    options: list[dict[str, str]] = field(default_factory=list)  # lower keys

    def g(self, key: str) -> str:
        return self.globals.get(key.lower(), "")

    def table_names(self) -> list[str]:
        return [t["tablename"].strip() for t in self.tables
                if t.get("tablename", "").strip()]

    def find_table(self, name: str) -> str:
        want = name.strip().lower()
        for n in self.table_names():
            if n.lower() == want:
                return n
        return ""

    def table_attr(self, table: str, key: str) -> str:
        want = table.strip().lower()
        for t in self.tables:
            if t.get("tablename", "").strip().lower() == want:
                return t.get(key.lower(), "")
        return ""

    def mapped_field(self, table: str, param: str) -> str:
        for o in self.options:
            if o.get("tablenameonly", "").strip().lower() != table.strip().lower():
                continue
            if o.get("parametername", "").strip().lower() != param.lower():
                continue
            f = o.get("fieldnameonly", "").strip()
            if not f:
                f = o.get("fieldname", "").strip().rsplit(".", 1)[-1]
            if f:
                return f
        return ""


def _parse_options(body: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for item in body.split("|"):
        if "=" in item:
            k, v = item.split("=", 1)
            out.setdefault(k.strip().lower(), v)
    return out


def load_definition(path: str) -> Optional[DbLibDef]:
    """The .DbLib parsed the way the Pascal helpers read Altium's copy."""
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    d = DbLibDef(path=path)
    current: Optional[dict[str, str]] = None
    in_table = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]") and len(s) > 2 and "=" not in s:
            name = s[1:-1].strip()
            in_table = _is_table_section(name)
            current = {} if in_table else None
            if in_table:
                d.tables.append(current)
            continue
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip().lower()
        if in_table and current is not None:
            current.setdefault(key, v)
        else:
            if key == "options":
                d.options.append(_parse_options(v))
            d.globals.setdefault(key, v)
    return d


# ---------------------------------------------------------------------------
# Connection string
# ---------------------------------------------------------------------------

def _split_conn(s: str) -> list[tuple[str, str]]:
    """Key/value pairs of a connection string; quoted values keep ';'."""
    pairs: list[tuple[str, str]] = []
    i, n = 0, len(s)
    while i < n:
        while i < n and s[i] in "; \t":
            i += 1
        j = s.find("=", i)
        if j < 0:
            break
        key = s[i:j].strip()
        i = j + 1
        while i < n and s[i] == " ":
            i += 1
        if i < n and s[i] in "\"'":
            q = s[i]
            i += 1
            buf = []
            while i < n:
                if s[i] == q and i + 1 < n and s[i + 1] == q:
                    buf.append(q)
                    i += 2
                    continue
                if s[i] == q:
                    i += 1
                    break
                buf.append(s[i])
                i += 1
            val = "".join(buf)
            k2 = s.find(";", i)
            i = n if k2 < 0 else k2 + 1
        else:
            k2 = s.find(";", i)
            val = s[i:] if k2 < 0 else s[i:k2]
            i = n if k2 < 0 else k2 + 1
            val = val.strip()
        if key:
            pairs.append((key, val))
    return pairs


def _join_conn(pairs: list[tuple[str, str]]) -> str:
    out = []
    for k, v in pairs:
        if any(c in v for c in ";\"'") or v != v.strip():
            v = '"' + v.replace('"', '""') + '"'
        out.append(f"{k}={v}")
    return ";".join(out)


def _set(pairs: list[tuple[str, str]], key: str, val: str) -> None:
    for i, (k, _) in enumerate(pairs):
        if k.lower() == key.lower():
            pairs[i] = (k, val)
            return
    pairs.append((key, val))


def _get(pairs: list[tuple[str, str]], key: str) -> str:
    for k, v in pairs:
        if k.lower() == key.lower():
            return v
    return ""


def _is_abs(p: str) -> bool:
    return p[1:2] == ":" or p[:1] in ("\\", "/")


def connection_for_read(d: DbLibDef) -> str:
    """The connection string to open, read-only where the provider allows.

    For an Access file (Jet / ACE) the database is the one Altium would
    open: with ``DatabasePathRelative=1`` the ``LibraryDatabasePath`` next
    to the .DbLib (the Data Source in the string can be a stale path from
    another machine), else a relative Data Source made absolute against
    the .DbLib's folder. ``Mode=Read`` is set.
    """
    conn = d.g("ConnectionString")
    pairs = _split_conn(conn)
    provider = _get(pairs, "Provider").lower()
    if any(provider.startswith(p) for p in _JET_ACE):
        base = os.path.dirname(os.path.abspath(d.path))
        src = _get(pairs, "Data Source").strip()
        rel = d.g("DatabasePathRelative").strip().lower() in ("1", "true")
        lib_db = d.g("LibraryDatabasePath").strip()
        if rel and lib_db:
            src = lib_db if _is_abs(lib_db) else os.path.join(base, lib_db)
        elif src and not _is_abs(src):
            src = os.path.join(base, src)
        if src:
            _set(pairs, "Data Source", src)
        _set(pairs, "Mode", "Read")
    return _join_conn(pairs)


# ---------------------------------------------------------------------------
# Identifiers and columns
# ---------------------------------------------------------------------------

def _plain_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$#@"


def quote_ident(name: str, lq: str, rq: str) -> str:
    """As DbLibQuoteIdent: '' when the name cannot be quoted safely."""
    if not name or len(name) > 128 or name.strip() != name:
        return ""
    plain = len(lq) != 1 or len(rq) != 1
    for ch in name:
        if ch < " " or ch in ":;'\"`":
            return ""
        if not plain and ch in (lq, rq):
            return ""
        if plain and not _plain_ident_char(ch):
            return ""
    return name if plain else f"{lq}{name}{rq}"


def _table_quote(d: DbLibDef, q: str) -> str:
    return "" if d.g("QuoteTableNames").strip() == "0" else q


def qualified_table(d: DbLibDef, table: str) -> str:
    lq, rq = _table_quote(d, d.g("LeftQuote")), _table_quote(d, d.g("RightQuote"))
    qt = quote_ident(table, lq, rq)
    schema = d.table_attr(table, "SchemaName").strip()
    if not qt or not schema:
        return qt
    qs = quote_ident(schema, lq, rq)
    return f"{qs}.{qt}" if qs else ""


def _column_quote(d: DbLibDef) -> tuple[str, str]:
    lq, rq = d.g("LeftQuote"), d.g("RightQuote")
    return (lq, rq) if (lq + rq) in _SQL_QUOTE_PAIRS else ("", "")


def _index(cols: list[str], name: str) -> int:
    low = name.lower()
    for i, c in enumerate(cols):
        if c.lower() == low:
            return i
    return -1


def resolve_field(d: DbLibDef, cols: list[str], table: str, param: str, col: str) -> str:
    f = d.mapped_field(table, param)
    if not f:
        i = _index(cols, col)
        if i >= 0:
            f = cols[i]
    return f


def _key_from_where(where: str, lq: str, rq: str) -> str:
    w = where.strip()
    key = ""
    if lq and rq:
        p = w.find(lq)
        if p >= 0:
            rest = w[p + len(lq):]
            e = rest.find(rq)
            if e > 0:
                key = rest[:e]
    if not key:
        e = w.find("=")
        if e > 0:
            key = w[:e].strip()
            while key.startswith("("):
                key = key[1:].strip()
    return key


def key_field(d: DbLibDef, cols: list[str], table: str) -> tuple[str, str]:
    lq, rq = d.g("LeftQuote"), d.g("RightQuote")
    user_where = d.table_attr(table, "UserWhere").strip().lower()
    from_where = _key_from_where(d.table_attr(table, "UserWhereText"), lq, rq)
    name, src = "", ""
    if user_where in ("1", "true") and from_where:
        name, src = from_where, "where_clause"
    if not name:
        name = d.table_attr(table, "Key").strip()
        if name:
            src = "key_setting"
    if not name and from_where:
        name, src = from_where, "where_clause"
    if not name and _index(cols, "Part Number") >= 0:
        name, src = "Part Number", "part_number_column"
    if not name and cols:
        name, src = cols[0], "first_column"
    i = _index(cols, name)
    return (cols[i] if i >= 0 else name), src


def footprint_fields(d: DbLibDef, cols: list[str], table: str) -> list[tuple[str, str]]:
    out = []
    for n in range(1, 9):
        sfx = "" if n == 1 else f" {n}"
        ref = resolve_field(d, cols, table, f"[Footprint Ref{sfx}]", f"Footprint Ref{sfx}")
        lib = resolve_field(d, cols, table, f"[Footprint Path{sfx}]", f"Footprint Path{sfx}")
        if ref:
            out.append((ref, lib))
    return out


def as_string(v: Any) -> str:
    """A field value the way TField.AsString gives it."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "True" if v else "False"
    if isinstance(v, float):
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return "%.15g" % v
    return str(v)


@dataclass
class _Shape:
    """Where the named columns of one table sit."""
    key_field: str
    key_source: str
    key: int
    sym: int
    symlib: int
    desc: int
    fps: list[tuple[int, int]]


def _shape(d: DbLibDef, cols: list[str], table: str) -> _Shape:
    kf, src = key_field(d, cols, table)
    fps = [(_index(cols, r), _index(cols, l)) for r, l in footprint_fields(d, cols, table)]
    return _Shape(
        key_field=kf, key_source=src, key=_index(cols, kf),
        sym=_index(cols, resolve_field(d, cols, table, "[Library Ref]", "Library Ref")),
        symlib=_index(cols, resolve_field(d, cols, table, "[Library Path]", "Library Path")),
        desc=_index(cols, resolve_field(d, cols, table, "[Description]", "Description")),
        fps=fps)


def _pick(row: list[str], i: int) -> str:
    return row[i] if 0 <= i < len(row) else ""


def _identity(sh: _Shape, row: list[str]) -> dict[str, Any]:
    fps = []
    for r, l in sh.fps:
        rv = _pick(row, r)
        if rv:
            fps.append({"ref": rv, "library": _pick(row, l)})
    return {"symbol_ref": _pick(row, sh.sym), "symbol_library": _pick(row, sh.symlib),
            "footprints": fps, "description": _pick(row, sh.desc)}


# ---------------------------------------------------------------------------
# ADO
# ---------------------------------------------------------------------------

class _Ado:
    def __init__(self, conn_str: str):
        import pythoncom  # noqa: F401  (pywin32)
        import win32com.client
        self._client = win32com.client
        self.conn = win32com.client.Dispatch("ADODB.Connection")
        self.conn.Open(conn_str)

    def close(self) -> None:
        try:
            self.conn.Close()
        except Exception:
            pass

    def columns(self, qtable: str) -> list[str]:
        rs = self.conn.Execute(f"SELECT * FROM {qtable} WHERE 1=0")[0]
        try:
            return [rs.Fields.Item(i).Name for i in range(rs.Fields.Count)]
        finally:
            rs.Close()

    @staticmethod
    def _rows(rs, cap: int) -> tuple[list[str], list[list[str]], bool]:
        cols = [rs.Fields.Item(i).Name for i in range(rs.Fields.Count)]
        rows: list[list[str]] = []
        if not rs.EOF:
            data = rs.GetRows(cap)  # column-major
            if data:
                rows = [[as_string(c[r]) for c in data] for r in range(len(data[0]))]
        more = not rs.EOF
        return cols, rows, more

    def read(self, qtable: str, cap: int) -> tuple[list[str], list[list[str]], bool]:
        rs = self.conn.Execute(f"SELECT * FROM {qtable}")[0]
        try:
            return self._rows(rs, cap)
        finally:
            rs.Close()

    def read_where(self, qtable: str, qkey: str, value: str):
        cmd = self._client.Dispatch("ADODB.Command")
        cmd.ActiveConnection = self.conn
        cmd.CommandText = f"SELECT * FROM {qtable} WHERE {qkey} = ?"
        cmd.Parameters.Append(cmd.CreateParameter(
            "dblibkey", _AD_VAR_WCHAR, _AD_PARAM_INPUT, max(1, len(value)), value))
        rs = cmd.Execute()[0]
        try:
            return self._rows(rs, 1_000_000)
        finally:
            rs.Close()


def _open(d: DbLibDef) -> Optional[_Ado]:
    if not d.g("ConnectionString").strip():
        return None
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except Exception:
        return None
    try:
        return _Ado(connection_for_read(d))
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Entry points (synchronous; run them in a worker thread)
# ---------------------------------------------------------------------------

def search(library_path: str, query: str, table: str = "", fields: tuple[str, ...] = (),
           limit: int = 50, max_rows: int = 20000) -> Optional[dict[str, Any]]:
    """A ``library.query_dblib`` reply for one .DbLib, or None to ask Altium."""
    if not enabled() or not os.path.isfile(library_path):
        return None
    d = load_definition(library_path)
    if d is None:
        return None
    limit = min(max(int(limit), 1), 1000)
    max_rows = min(max(int(max_rows), 1), 1_000_000)
    lq = query.lower()
    tables = d.table_names()
    if table:
        t = d.find_table(table)
        if not t:
            return _search_reply(query, limit, library_path, [], 0, False,
                                 "TABLE_UNKNOWN", [], [], [])
        tables = [t]
    if not tables:
        return None
    ado = _open(d)
    if ado is None:
        return None
    hits: list[dict[str, Any]] = []
    searched: list[str] = []
    failed: list[dict[str, str]] = []
    unknown: list[dict[str, str]] = []
    scanned = 0
    capped = False
    try:
        for t in tables:
            if len(hits) >= limit or scanned >= max_rows:
                break
            en = d.table_attr(t, "Enabled").strip().lower()
            if not table and en and en not in ("true", "1"):
                continue
            qt = qualified_table(d, t)
            if not qt:
                failed.append({"table": t, "reason": "TABLE_NAME_REFUSED"})
                continue
            try:
                cols, rows, more = ado.read(qt, max_rows - scanned)
            except Exception:
                failed.append({"table": t, "reason": "QUERY_FAILED"})
                continue
            if fields:
                idx = []
                for f in fields:
                    i = _index(cols, f)
                    if i >= 0:
                        idx.append(i)
                    else:
                        unknown.append({"table": t, "field": f})
            else:
                idx = list(range(len(cols)))
            sh = _shape(d, cols, t)
            searched.append(t)
            for row in rows:
                if len(hits) >= limit:
                    break
                scanned += 1
                for i in idx:
                    v = row[i]
                    if lq in v.lower():
                        hits.append({
                            "library_path": library_path, "table": t,
                            "key": _pick(row, sh.key), "key_field": sh.key_field,
                            **_identity(sh, row),
                            "matched_field": cols[i], "matched_value": v[:200]})
                        break
            if scanned >= max_rows and more:
                capped = True
    finally:
        ado.close()
    return _search_reply(query, limit, library_path, hits, scanned, capped,
                         None, searched, failed, unknown)


def _search_reply(query, limit, path, hits, scanned, capped, error,
                  searched, failed, unknown) -> dict[str, Any]:
    return {
        "query": query, "count": len(hits), "limit": limit,
        "truncated": len(hits) >= limit, "rows_scanned": scanned,
        "scan_capped": capped,
        "libraries": [{"library_path": path, "searched": error is None,
                       "error": error, "tables_searched": searched,
                       "tables_failed": failed, "unknown_fields": unknown}],
        "results": hits,
        "reader": "python_ado",
    }


def get_record(library_path: str, table: str, key: str, key_field_override: str = "",
               max_rows: int = 100000) -> Optional[dict[str, Any]]:
    """A ``library.get_dblib_record`` reply, or None to ask Altium.

    An answer that is an error code (unknown table, unknown key column)
    comes back as ``{"success": False, "error": code, "reason": ...}``.
    """
    if not enabled() or not os.path.isfile(library_path):
        return None
    d = load_definition(library_path)
    if d is None:
        return None
    declared = d.find_table(table)
    if not declared:
        return {"success": False, "error": "TABLE_UNKNOWN",
                "reason": (f'The DbLib declares no table named "{table}". It '
                           f'declares: {", ".join(d.table_names())}')}
    qt = qualified_table(d, declared)
    if not qt:
        return None
    ado = _open(d)
    if ado is None:
        return None
    try:
        try:
            cols = ado.columns(qt)
        except Exception:
            return None
        if key_field_override.strip():
            kf, src = key_field_override.strip(), "caller"
        else:
            kf, src = key_field(d, cols, declared)
        ki = _index(cols, kf)
        if ki < 0:
            return {"success": False, "error": "KEY_FIELD_UNKNOWN",
                    "reason": (f'The table has no column "{kf}" (key from {src}). '
                               "Pass key_field with one of its columns; "
                               "lib_dblib_info lists them.")}
        kf = cols[ki]
        want = key.strip().lower()
        lq, rq = _column_quote(d)
        qkey = quote_ident(kf, lq, rq)
        lookup, rows, more, scanned = "", [], False, 0
        if qkey:
            try:
                _, rows, _ = ado.read_where(qt, qkey, key)
                lookup = "parameter"
            except Exception:
                lookup = ""
        if not lookup:
            lookup = "scan"
            _, rows, more = ado.read(qt, max(1, int(max_rows)))
            scanned = len(rows)
        matches = [r for r in rows if _pick(r, ki).strip().lower() == want]
    finally:
        ado.close()
    reply: dict[str, Any] = {
        "library_path": library_path, "table": declared, "key": key,
        "key_field": kf, "key_field_source": src, "lookup": lookup,
        "found": bool(matches), "match_count": len(matches),
        "rows_scanned": scanned, "scan_capped": lookup == "scan" and more,
        "symbol_ref": "", "symbol_library": "", "footprints": [],
        "description": "", "fields": {}, "reader": "python_ado",
    }
    if matches:
        row = matches[0]
        sh = _shape(d, cols, declared)
        reply.update(_identity(sh, row))
        reply["fields"] = {c: _pick(row, i) for i, c in enumerate(cols)}
    return reply
