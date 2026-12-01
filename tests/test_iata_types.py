"""Tests for the IATA -> ICAO aircraft type table and iata_type_sizes view."""

import duckdb
import pytest

from hangarbay.iata_types import iata_to_icao, load_iata_types, read_iata_types
from pipelines.type_mapping import build_iata_table, create_iata_sizes_view


@pytest.mark.parametrize(
    "iata, expected",
    [
        ("32B", ["A321"]),                            # A321 with sharklets
        ("32S", ["A318", "A319", "A320", "A321"]),    # group code
        ("32Q", ["A21N"]),
        ("7M8", ["B38M"]),
        ("73H", ["B738"]),
        ("E7W", ["E75L"]),
        ("E75", ["E75S"]),
        ("CR9", ["CRJ9"]),
        ("CRJ", ["CRJ1", "CRJ2", "CRJ7", "CRJ9"]),
        ("DH4", ["DH8D"]),
        ("223", ["BCS3"]),
        ("e7w", ["E75L"]),                            # case-insensitive
        ("ZZZ", []),
    ],
)
def test_iata_to_icao(iata, expected):
    assert iata_to_icao(iata) == expected


def test_seed_is_valid_and_sourced():
    rows = read_iata_types()
    assert len(rows) > 300
    assert {r["source"] for r in rows} <= {"wikipedia", "a-ssim", "hangarbay"}
    # Rows dropped from the source as unreliable must stay out
    assert not [r for r in rows if r["iata_code"] in {"CJ1", "73L"}]


def test_group_codes_have_one_name():
    names = {}
    for r in read_iata_types():
        names.setdefault(r["iata_code"], set()).add(r["iata_name"])
    assert names["ATR"] == {"ATR 42/72"}


def test_overrides_replace_whole_code(tmp_path):
    path = tmp_path / "iata_icao_overrides.csv"
    path.write_text(
        "iata_code,icao_code,iata_name\n"
        "CRJ,CRJ9,Our CRJ fleet is all -900s\n"
        "XYZ,B38M,Local code\n"
    )
    rows = load_iata_types(path)
    assert iata_to_icao("CRJ", rows) == ["CRJ9"]
    assert iata_to_icao("XYZ", rows) == ["B38M"]
    assert iata_to_icao("32S", rows) == ["A318", "A319", "A320", "A321"]
    assert {r["source"] for r in rows if r["iata_code"] in {"CRJ", "XYZ"}} == {"override"}


def test_missing_overrides_file_is_ignored(tmp_path):
    assert load_iata_types(tmp_path / "nope.csv") == read_iata_types()


@pytest.mark.parametrize(
    "body, message",
    [
        ("iata_code,icao_code\n32,A320\n", "invalid IATA code"),
        ("iata_code,icao_code\n320,a-320\n", "invalid ICAO designator"),
        ("iata_code,icao_code\n320,A320\n320,A320\n", "duplicate"),
        ("iata,icao\n320,A320\n", "missing columns"),
    ],
)
def test_validation(tmp_path, body, message):
    path = tmp_path / "bad.csv"
    path.write_text(body)
    with pytest.raises(ValueError, match=message):
        read_iata_types(path)


def _aircraft_types(conn):
    conn.execute("""
        CREATE TABLE aircraft_types AS SELECT * FROM (VALUES
            ('A318', 'C', 'III', 34.1),
            ('A319', 'C', 'III', 35.8),
            ('A320', 'C', 'III', 35.8),
            ('A321', 'C', 'III', 35.8),
            ('CRJ2', 'B', 'II', 21.2),
            ('CRJ9', 'C', 'III', 24.8)
        ) t(icao_code, icao_code_letter, adg, wingspan_m)
    """)


def test_iata_type_sizes_view(tmp_path):
    conn = duckdb.connect()
    assert build_iata_table(conn, tmp_path, quiet=True) > 300
    assert not create_iata_sizes_view(conn)   # needs aircraft_types

    _aircraft_types(conn)
    assert create_iata_sizes_view(conn)
    rows = {
        r[0]: r[1:]
        for r in conn.execute("""
            SELECT iata_code, n_icao_types, n_icao_types_in_acd, icao_code_letter,
                   icao_code_letter_min, icao_code_letter_max, adg, adg_min, adg_max
            FROM iata_type_sizes WHERE iata_code IN ('32S', '32B', 'CRJ', 'CR9')
        """).fetchall()
    }
    # Group whose members all agree -> one letter
    assert rows["32S"] == (4, 4, "C", "C", "C", "III", "III", "III")
    assert rows["32B"] == (1, 1, "C", "C", "C", "III", "III", "III")
    # Group spanning sizes, with members missing from aircraft_types -> range only
    assert rows["CRJ"] == (4, 2, None, "B", "C", None, "II", "III")
    assert rows["CR9"] == (1, 1, "C", "C", "C", "III", "III", "III")


def test_iata_overrides_used_by_pipeline(tmp_path):
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "iata_icao_overrides.csv").write_text(
        "iata_code,icao_code\nCRJ,CRJ9\n"
    )
    conn = duckdb.connect()
    build_iata_table(conn, tmp_path, quiet=True)
    _aircraft_types(conn)
    create_iata_sizes_view(conn)
    assert conn.execute(
        "SELECT icao_code_letter FROM iata_type_sizes WHERE iata_code = 'CRJ'"
    ).fetchone() == ("C",)
