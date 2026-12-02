"""Tests for the Canadian Civil Aircraft Register (CCARCS) import."""

import csv

import duckdb
import pandas as pd
import pytest

from hangarbay.ccarcs import CURR_COLUMNS, OWNR_COLUMNS, mode_s_hex, read_ccarcs


def _curr_row(mark, make, model, plate="", status="Registered", category="Aeroplane",
              weight="", mode_s="110000000000001111000001", modified="2024/01/31"):
    row = dict.fromkeys(CURR_COLUMNS, "")
    row.update({
        "MARK": f" {mark}" if len(mark) == 3 else mark, "TRIMMED_MARK": mark,
        "COMMON_NAME": make, "MODEL_NAME": model, "ID_PLATE_MANUFACTURERS_NAME": plate,
        "REGISTRATION_AUTH_STATUS_E": status, "AIRCRAFT_CATEGORY_E": category,
        "AIR_WEIGHT_KILOS": weight, "MODE_S_TRANSPONDER_BINARY": mode_s,
        "MODIFIED_DATE": modified, "DATE_MANUFACTURE_ASSEMBLY": "1990/05/01",
        "NUMBER_OF_ENGINES": "2", "BASE_PROVINCE_OR_STATE_E": "Québec",
    })
    return [row[c] for c in CURR_COLUMNS]


def _owner_row(mark, name, active="A", mail="Y"):
    row = dict.fromkeys(OWNR_COLUMNS, "")
    row.update({"MARK_LINK": mark, "TRIMMED_MARK": mark, "FULL_NAME": name,
                "ACTIVE_FLAG": active, "MAIL_RECIPIENT": mail, "COUNTRY_E": "CANADA"})
    return [row[c] for c in OWNR_COLUMNS]


@pytest.fixture
def dump(tmp_path):
    folder = tmp_path / "ccarcsdb"
    folder.mkdir()
    curr = [
        _curr_row("FXCA", "Boeing", "767-375", "The Boeing Company", weight="184614"),
        _curr_row("GTAT", "Dehavilland", "DHC-8-301", "BOEING OF CANADA LTD. de HAVILLAND DIVISION"),
        _curr_row("GABC", "Quad City", "CHALLENGER II", category="Ultralight", mode_s=""),
        _curr_row("GHBZ", "Piper", "PA-28-180", status="Registration Cancelled"),
    ]
    owners = [
        _owner_row("FXCA", "Old Lessor", active="I", mail="N"),
        _owner_row("FXCA", "Air Canada"),
        _owner_row("GTAT", "Second Owner", mail="N"),
        _owner_row("GTAT", "Voyageur Aviation Corp."),
    ]
    for name, rows in (("carscurr.txt", curr), ("carsownr.txt", owners)):
        with open(folder / name, "w", encoding="cp1252", newline="") as f:
            csv.writer(f, quoting=csv.QUOTE_ALL).writerows(rows)
    return folder


def test_mode_s_hex():
    assert mode_s_hex("110000000000001111000001") == "C003C1"
    assert mode_s_hex("") is None
    assert mode_s_hex("12") is None


def test_read_ccarcs(dump):
    df = read_ccarcs(dump).set_index("mark")
    assert list(df.index) == ["FXCA", "GTAT", "GABC", "GHBZ"]
    assert df.at["FXCA", "registration"] == "C-FXCA"
    assert df.at["FXCA", "weight_kg"] == 184614.0
    assert df.at["FXCA", "year_mfr"] == 1990
    assert df.at["FXCA", "mode_s_code_hex"] == "C003C1"
    assert df.at["FXCA", "base_province"] == "Québec"          # cp1252 decoded
    assert pd.isna(df.at["GABC", "mode_s_code_hex"])
    assert not df.at["GHBZ", "is_registered"]


def test_primary_owner_prefers_active_mail_recipient(dump):
    df = read_ccarcs(dump).set_index("mark")
    assert df.at["FXCA", "owner_name"] == "Air Canada"         # skips the inactive lessor
    assert df.at["GTAT", "owner_name"] == "Voyageur Aviation Corp."
    assert pd.isna(df.at["GABC", "owner_name"])


def test_missing_files(tmp_path):
    with pytest.raises(FileNotFoundError, match="carscurr.txt"):
        read_ccarcs(tmp_path)


def test_import_builds_mapping_and_sized_view(dump, tmp_path):
    from pipelines.ccarcs import import_ccarcs, restore_ca_aircraft

    data_root = tmp_path / "data"
    publish = data_root / "publish"
    publish.mkdir(parents=True)
    db = publish / "registry.duckdb"
    conn = duckdb.connect(str(db))
    conn.execute("""
        CREATE TABLE aircraft_types AS SELECT * FROM (VALUES
            ('B763', 'D', 'IV', '5', 'C', 'H', 156.1, 47.6, 180.3, 52.0, 412000.0),
            ('DH8C', 'C', 'III', '3', 'B', 'M', 90.0, 27.4, 84.3, 24.6, 43000.0)
        ) t(icao_code, icao_code_letter, adg, tdg, aac, icao_wtc, wingspan_ft, wingspan_m,
            length_ft, tail_height_ft, mtow_lb)
    """)
    conn.close()

    import_ccarcs(dump, data_root=data_root, quiet=True)

    conn = duckdb.connect(str(db), read_only=True)
    rows = conn.execute("""
        SELECT registration, icao_code, icao_code_letter, owner_name
        FROM ca_aircraft_sized ORDER BY registration
    """).fetchall()
    conn.close()
    assert rows == [
        ("C-FXCA", "B763", "D", "Air Canada"),
        ("C-GABC", None, None, None),                       # ultralight: unmapped
        ("C-GHBZ", "P28A", None, None),                     # mapped; P28A not in this ACD
        ("C-GTAT", "DH8C", "C", "Voyageur Aviation Corp."),  # mapped via "Dehavilland"
    ]
    assert (data_root / "sources" / "ccarcs" / "carscurr.txt").exists()
    assert (publish / "_meta" / "ca_aircraft.json").exists()

    # `make clean` wipes publish/; the saved copy rebuilds the Parquet file
    (publish / "ca_aircraft.parquet").unlink()
    assert restore_ca_aircraft(data_root, quiet=True) == publish / "ca_aircraft.parquet"
    assert restore_ca_aircraft(data_root, quiet=True) is None
