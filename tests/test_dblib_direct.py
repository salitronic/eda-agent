# SPDX-License-Identifier: Apache-2.0
"""dblib_direct: the DbLib read from Python instead of row by row in Altium.

The pure parts (the .DbLib file, the connection string, quoting, which
column is the key) run everywhere. The read itself runs against a small
Access database built for the test, where Windows has the ACE provider.
"""

from __future__ import annotations

import os
import sys

import pytest

from eda_agent import dblib_direct as dd

DBLIB_TEXT = """[OutputDatabaseLinkFile]
Version=1.1
[DatabaseLinks]
ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source=C:\\Users\\someoneelse\\old\\Parts.mdb;Persist Security Info=False
LeftQuote=[
RightQuote=]
QuoteTableNames=1
LibraryDatabasePath=Parts.mdb
DatabasePathRelative=1
[Table1]
SchemaName=
TableName=Resistors
Enabled=True
UserWhere=0
UserWhereText=
[Table2]
SchemaName=
TableName=Old Stuff
Enabled=False
UserWhere=0
UserWhereText=
[FieldMap1]
Options=FieldName=Resistors.Symbol|TableNameOnly=Resistors|FieldNameOnly=Symbol|FieldType=1|ParameterName=[Library Ref]|VisibleOnAdd=False
"""


@pytest.fixture
def dblib(tmp_path):
    p = tmp_path / "Parts.DbLib"
    p.write_text(DBLIB_TEXT, encoding="utf-8")
    return str(p)


def test_the_definition_is_read_from_the_file(dblib):
    d = dd.load_definition(dblib)
    assert d.table_names() == ["Resistors", "Old Stuff"]
    assert d.find_table("resistors") == "Resistors"
    assert d.table_attr("Old Stuff", "Enabled") == "False"
    assert d.mapped_field("Resistors", "[Library Ref]") == "Symbol"
    assert d.g("LeftQuote") == "["


def test_a_stale_data_source_gives_way_to_the_database_beside_the_dblib(dblib):
    conn = dd.connection_for_read(dd.load_definition(dblib))
    want = os.path.join(os.path.dirname(dblib), "Parts.mdb")
    assert f"Data Source={want}" in conn
    assert "someoneelse" not in conn
    assert "Mode=Read" in conn


def test_a_quoted_value_keeps_its_semicolon():
    pairs = dd._split_conn('Provider=X;Data Source="C:\\a;b\\c.mdb";Pwd=\'x;y\'')
    assert pairs == [("Provider", "X"), ("Data Source", "C:\\a;b\\c.mdb"), ("Pwd", "x;y")]


@pytest.mark.parametrize("name,ok", [
    ("Resistors", "[Resistors]"), ("Power Management", "[Power Management]"),
    ("a]b", ""), ("x;DROP", ""), ("it's", ""), (" pad", ""), ("", "")])
def test_identifiers_are_quoted_or_refused(name, ok):
    assert dd.quote_ident(name, "[", "]") == ok


def test_without_a_quote_pair_only_plain_names_pass():
    assert dd.quote_ident("Parts_1", "", "") == "Parts_1"
    assert dd.quote_ident("Two Words", "", "") == ""


def test_the_key_column_falls_back_like_altium(dblib):
    d = dd.load_definition(dblib)
    assert dd.key_field(d, ["ID", "Part Number"], "Resistors") == ("Part Number", "part_number_column")
    assert dd.key_field(d, ["ID", "Value"], "Resistors") == ("ID", "first_column")


def test_values_read_like_asstring():
    assert dd.as_string(None) == ""
    assert dd.as_string(8.0) == "8"
    assert dd.as_string(0.5) == "0.5"
    assert dd.as_string(True) == "True"


def test_switched_off_it_answers_nothing(dblib, monkeypatch):
    monkeypatch.setenv("EDA_AGENT_DBLIB_DIRECT", "0")
    assert dd.search(dblib, "x") is None
    assert dd.get_record(dblib, "Resistors", "R1") is None


def test_a_missing_file_is_left_to_altium(tmp_path):
    assert dd.search(str(tmp_path / "nope.DbLib"), "x") is None


def _make_access_db(path):
    try:
        import win32com.client
        cat = win32com.client.Dispatch("ADOX.Catalog")
        cat.Create(f"Provider=Microsoft.ACE.OLEDB.12.0;Data Source={path}")
        conn = cat.ActiveConnection
    except Exception:  # noqa: BLE001
        pytest.skip("no ACE OLEDB provider on this machine")
    conn.Execute("CREATE TABLE [Resistors] ([ID] INTEGER, [Part Number] TEXT(50), "
                 "[Description] TEXT(100), [Symbol] TEXT(50), [Library Path] TEXT(100), "
                 "[Footprint Ref] TEXT(50), [Footprint Path] TEXT(100))")
    conn.Execute("CREATE TABLE [Old Stuff] ([ID] INTEGER, [Description] TEXT(100))")
    for i in range(1, 301):
        conn.Execute(f"INSERT INTO [Resistors] VALUES ({i}, 'R-{i:04d}', "
                     f"'RES {i}k 0402', 'RES', 'R.SchLib', 'R0402', 'R.PcbLib')")
    conn.Execute("INSERT INTO [Old Stuff] VALUES (1, 'RES 1k old')")
    conn.Close()


@pytest.mark.skipif(sys.platform != "win32", reason="ADO is Windows only")
def test_search_and_record_against_a_real_database(dblib):
    _make_access_db(os.path.join(os.path.dirname(dblib), "Parts.mdb"))

    r = dd.search(dblib, "res 12k")
    assert r is not None and r["reader"] == "python_ado"
    assert [h["key"] for h in r["results"]] == ["R-0012"]
    hit = r["results"][0]
    assert hit["symbol_ref"] == "RES" and hit["symbol_library"] == "R.SchLib"
    assert hit["footprints"] == [{"ref": "R0402", "library": "R.PcbLib"}]
    assert hit["matched_field"] == "Description"
    # The switched-off table is skipped unless named.
    assert r["libraries"][0]["tables_searched"] == ["Resistors"]
    assert dd.search(dblib, "old", table="Old Stuff")["count"] == 1

    capped = dd.search(dblib, "zzz", max_rows=100)
    assert capped["rows_scanned"] == 100 and capped["scan_capped"] is True
    limited = dd.search(dblib, "RES", limit=5)
    assert limited["count"] == 5 and limited["truncated"] is True
    unknown = dd.search(dblib, "RES", fields=("Nope", "Description"), limit=1)
    assert unknown["libraries"][0]["unknown_fields"] == [{"table": "Resistors", "field": "Nope"}]

    rec = dd.get_record(dblib, "resistors", "r-0007")
    assert rec["found"] and rec["lookup"] == "parameter"
    assert rec["table"] == "Resistors" and rec["key_field"] == "Part Number"
    assert rec["fields"]["Description"] == "RES 7k 0402"
    assert dd.get_record(dblib, "Resistors", "R-9999")["found"] is False
    by_id = dd.get_record(dblib, "Resistors", "42", key_field_override="ID")
    assert by_id["found"] and by_id["fields"]["Part Number"] == "R-0042"
    assert dd.get_record(dblib, "Resistors", "x", key_field_override="Nope")["error"] == "KEY_FIELD_UNKNOWN"
