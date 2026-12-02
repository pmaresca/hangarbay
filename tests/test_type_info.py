"""Tests for the ICAO type / IATA code / size info attached to search results."""

import duckdb
import pandas as pd
import pytest

from hangarbay.cli import _type_detail_rows
from hangarbay.type_info import ca_search_sql, canadian_mark, search_type_columns, type_info_sql


def make_db(with_types=True, with_mapping=True):
    conn = duckdb.connect()
    conn.execute("""
        CREATE TABLE aircraft AS SELECT * FROM (VALUES
            ('102DN', 'M321'), ('900PG', 'MPA28'), ('777XX', 'MZZZZ')
        ) t(n_number, mfr_mdl_code)
    """)
    if with_mapping:
        conn.execute("""
            CREATE TABLE make_model_icao AS SELECT * FROM (VALUES
                ('M321', 'A321', 'rule'), ('MZZZZ', 'ZZZZ', 'seed')
            ) t(mfr_mdl_code, icao_code, match_source)
        """)
        conn.execute("""
            CREATE TABLE iata_aircraft_types AS SELECT * FROM (VALUES
                ('321', 'A321'), ('32B', 'A321'),
                ('32S', 'A319'), ('32S', 'A320'), ('32S', 'A321')
            ) t(iata_code, icao_code)
        """)
    if with_types:
        conn.execute("""
            CREATE TABLE aircraft_types AS SELECT * FROM (VALUES
                ('A321', 'C', 'III', '3', 'M', 117.5, 35.814, 146.0, 39.7, 200621.0)
            ) t(icao_code, icao_code_letter, adg, tdg, icao_wtc,
                wingspan_ft, wingspan_m, length_ft, tail_height_ft, mtow_lb)
        """)
    return conn


def lookup(conn, n_number):
    info = type_info_sql(conn)
    cols = ["a.n_number"] + search_type_columns(info)
    sql = (f"SELECT {', '.join(cols)} FROM aircraft a " + " ".join(info.joins)
           + " WHERE a.n_number = ?")
    return info, conn.execute(sql, [n_number]).fetchdf().iloc[0]


def test_iata_codes_split_into_specific_and_group():
    _, row = lookup(make_db(), "102DN")
    assert row["icao_code"] == "A321"
    assert row["iata_codes"] == "321,32B"
    assert row["iata_group_codes"] == "32S"
    assert row["icao_code_letter"] == "C"
    assert row["wingspan_m"] == 35.814


def test_unmapped_aircraft_keeps_its_row():
    _, row = lookup(make_db(), "900PG")
    assert pd.isna(row["icao_code"])
    assert pd.isna(row["iata_codes"])


def test_columns_follow_available_tables():
    info, row = lookup(make_db(with_types=False), "102DN")
    assert row["iata_codes"] == "321,32B"
    assert "icao_code_letter" not in row.index

    info, row = lookup(make_db(with_types=False, with_mapping=False), "102DN")
    assert info.joins == []
    assert list(row.index) == ["n_number"]


def labels(rows):
    return dict(rows)


def test_cli_rows_full():
    info, row = lookup(make_db(), "102DN")
    rows = labels(_type_detail_rows(row, info))
    assert rows["ICAO Type:"] == "A321"
    assert rows["IATA Codes:"].startswith("321, 32B")
    assert "32S" in rows["IATA Codes:"]
    assert rows["Size:"] == "ICAO code C, ADG III, TDG 3, wake M"
    assert rows["Wingspan:"] == "117.5 ft (35.8 m)"
    assert rows["Length:"] == "146 ft"
    assert rows["MTOW:"] == "200,621 lb"


def test_cli_rows_unmapped_and_missing_tables():
    info, row = lookup(make_db(), "900PG")
    assert "not mapped" in labels(_type_detail_rows(row, info))["ICAO Type:"]

    info, row = lookup(make_db(), "777XX")  # mapped, but not in the ACD or IATA table
    rows = labels(_type_detail_rows(row, info))
    assert "none known" in rows["IATA Codes:"]
    assert "isn't in the FAA ACD" in rows["Size:"]

    info, row = lookup(make_db(with_types=False), "102DN")
    assert "import-acd" in labels(_type_detail_rows(row, info))["Size:"]

    info, row = lookup(make_db(with_types=False, with_mapping=False), "102DN")
    assert _type_detail_rows(row, info) == []



@pytest.mark.parametrize("text, mark", [
    ("C-GTAT", "GTAT"), ("cgtat", "GTAT"), ("CF-ABC", "FABC"), ("C GTAT", "GTAT"),
    ("C-IABC", "IABC"), ("N102DN", None), ("C-1234", None), ("CGTATX", None), ("", None), (None, None),
])
def test_canadian_mark(text, mark):
    assert canadian_mark(text) == mark


def test_ca_search_sql():
    conn = duckdb.connect()
    conn.execute("""
        CREATE TABLE ca_aircraft AS SELECT * FROM (VALUES
            ('FXCA', 'C-FXCA', 'Boeing', 'The Boeing Company', '767-375', 'Entity', 'Air Canada')
        ) t(mark, registration, make, manufacturer, model, owner_type, owner_name)
    """)
    conn.execute("""
        CREATE TABLE ca_make_model_icao AS SELECT * FROM (VALUES
            ('Boeing', 'The Boeing Company', '767-375', 'B763', 'rule', 'boeing_767')
        ) t(make, manufacturer, model, icao_code, match_source, match_rule)
    """)
    conn.execute("CREATE TABLE iata_aircraft_types AS SELECT * FROM (VALUES ('763', 'B763'), ('767', 'B762'), ('767', 'B763')) t(iata_code, icao_code)")
    sql, info = ca_search_sql(conn)
    row = conn.execute(sql, ["FXCA"]).fetchdf().iloc[0]
    assert (row["icao_code"], row["iata_codes"], row["iata_group_codes"]) == ("B763", "763", "767")
    assert row["owner_name"] == "Air Canada"
    rows = dict(_type_detail_rows(row, info))
    assert rows["ICAO Type:"] == "B763"
    assert "import-acd" in rows["Size:"]                       # no aircraft_types in this db
