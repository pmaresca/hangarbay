"""Tests for FAA Aircraft Characteristics Database (ACD) parsing."""

import pandas as pd
import pytest

from hangarbay.aircraft_types import (
    OUTPUT_COLUMNS,
    icao_code_letter,
    parse_acd,
    read_acd_excel,
)


def make_raw_acd(rows: list[dict]) -> pd.DataFrame:
    """Build a minimal raw ACD_Data sheet the way pandas reads it from the workbook."""
    base = {
        "ICAO_Code": None,
        "Model_FAA": None,
        "ADG": None,
        "TDG": None,
        "ICAO_WTC": None,
        "FAA_Registry": None,
        "Wingspan_ft_without_winglets_sharklets": None,
        "Wingspan_ft_with_winglets_sharklets": None,
        "TMFS_Operations_FY24": None,
        "LastUpdate": None,
        "Unnamed: 41": None,
    }
    return pd.DataFrame([{**base, **row} for row in rows])


@pytest.mark.parametrize(
    "wingspan_m, expected",
    [
        (11.0, "A"),
        (14.99, "A"),
        (15.0, "B"),  # upper bounds are exclusive
        (23.99, "B"),
        (24.0, "C"),
        (35.91, "C"),  # 737 MAX
        (36.0, "D"),
        (51.97, "D"),  # MD-11
        (52.0, "E"),
        (64.80, "E"),  # 777-300ER
        (65.0, "F"),
        (79.77, "F"),  # A380
        (80.0, None),  # beyond code F
        (0.0, None),
        (None, None),
        (float("nan"), None),
    ],
)
def test_icao_code_letter_bands(wingspan_m, expected):
    assert icao_code_letter(wingspan_m) == expected


def test_parse_acd_output_columns_and_derived_fields():
    raw = make_raw_acd([
        {
            "ICAO_Code": "A20N",
            "ADG": "III",
            "TDG": 3,  # numeric in the workbook, must stay a code
            "Wingspan_ft_with_winglets_sharklets": 117.5,
            "TMFS_Operations_FY24": 540276,
        },
        {
            "ICAO_Code": "A310",
            "ADG": "IV",
            "TDG": "5",
            "Wingspan_ft_without_winglets_sharklets": 144.0,
            "LastUpdate": pd.Timestamp("2024-10-06"),
        },
    ])

    df = parse_acd(raw)

    assert list(df.columns) == OUTPUT_COLUMNS
    a20n = df.set_index("icao_code").loc["A20N"]
    assert a20n["tdg"] == "3"
    assert a20n["wingspan_ft"] == 117.5
    assert a20n["wingspan_m"] == pytest.approx(35.814)
    assert a20n["icao_code_letter"] == "C"
    assert a20n["tmfs_operations"] == 540276
    assert a20n["tmfs_fiscal_year"] == 2024

    a310 = df.set_index("icao_code").loc["A310"]
    assert a310["wingspan_ft"] == 144.0  # falls back to the without-winglets value
    assert a310["icao_code_letter"] == "D"
    assert a310["last_update"] == pd.Timestamp("2024-10-06")


def test_parse_acd_prefers_with_winglets_span():
    raw = make_raw_acd([{
        "ICAO_Code": "TEST",
        "Wingspan_ft_without_winglets_sharklets": 116.0,
        "Wingspan_ft_with_winglets_sharklets": 119.0,
    }])
    assert parse_acd(raw).loc[0, "wingspan_ft"] == 119.0


def test_parse_acd_cleans_codes():
    raw = make_raw_acd([{
        "ICAO_Code": " b738 ",
        "ICAO_WTC": "Light ",
        "FAA_Registry": "Yes ",
        "Wingspan_ft_with_winglets_sharklets": 117.4,
    }])
    row = parse_acd(raw).loc[0]
    assert row["icao_code"] == "B738"
    assert row["icao_wtc"] == "Light"
    assert bool(row["in_faa_registry"]) is True


def test_parse_acd_drops_rows_without_icao_code():
    raw = make_raw_acd([
        {"ICAO_Code": "A320", "Wingspan_ft_with_winglets_sharklets": 117.5},
        {"ICAO_Code": None, "Wingspan_ft_with_winglets_sharklets": 100.0},
    ])
    assert parse_acd(raw)["icao_code"].tolist() == ["A320"]


def test_parse_acd_rejects_duplicate_icao_codes():
    raw = make_raw_acd([
        {"ICAO_Code": "A320", "Wingspan_ft_with_winglets_sharklets": 117.5},
        {"ICAO_Code": "a320", "Wingspan_ft_with_winglets_sharklets": 117.5},
    ])
    with pytest.raises(ValueError, match="duplicate"):
        parse_acd(raw)


def test_parse_acd_requires_key_columns():
    with pytest.raises(ValueError, match="missing required columns"):
        parse_acd(pd.DataFrame({"Model_FAA": ["x"]}))


def test_parse_acd_handles_missing_tmfs_column():
    raw = make_raw_acd([
        {"ICAO_Code": "A320", "Wingspan_ft_with_winglets_sharklets": 117.5}
    ]).drop(columns=["TMFS_Operations_FY24"])
    row = parse_acd(raw).loc[0]
    assert pd.isna(row["tmfs_operations"])
    assert pd.isna(row["tmfs_fiscal_year"])


def test_read_acd_excel(tmp_path):
    pytest.importorskip("openpyxl")
    path = tmp_path / "acd.xlsx"
    raw = make_raw_acd([
        {"ICAO_Code": "B77W", "ADG": "V", "Wingspan_ft_with_winglets_sharklets": 212.6}
    ])
    with pd.ExcelWriter(path) as writer:
        raw.to_excel(writer, sheet_name="ACD_Data", index=False)
        pd.DataFrame({"Characteristic": ["ICAO_Code"]}).to_excel(
            writer, sheet_name="Data_Dictionary", index=False
        )

    df = read_acd_excel(path)
    assert df.loc[0, "icao_code"] == "B77W"
    assert df.loc[0, "icao_code_letter"] == "E"


def test_aircraft_types_schema_matches_parser_output():
    pytest.importorskip("pyarrow")
    from hangarbay.schemas import aircraft_types_schema

    assert aircraft_types_schema.names == OUTPUT_COLUMNS


def test_parser_output_casts_to_arrow_schema():
    pa = pytest.importorskip("pyarrow")
    from hangarbay.schemas import aircraft_types_schema

    raw = make_raw_acd([
        {
            "ICAO_Code": "A388",
            "TDG": 6,
            "FAA_Registry": "No",
            "Wingspan_ft_without_winglets_sharklets": 261.7,
            "TMFS_Operations_FY24": 27682,
            "LastUpdate": pd.Timestamp("2024-10-06"),
        },
        {"ICAO_Code": "C172", "Wingspan_ft_without_winglets_sharklets": 36.1},
    ])
    table = pa.Table.from_pandas(parse_acd(raw), preserve_index=False)
    table = table.cast(aircraft_types_schema, safe=False)

    assert table.num_rows == 2
    assert table.column("icao_code_letter").to_pylist() == ["F", "A"]
    assert str(table.column("last_update")[0]) == "2024-10-06"


def _write_acd_workbook(path, icao_code="B77W"):
    raw = make_raw_acd([
        {"ICAO_Code": icao_code, "ADG": "V", "Wingspan_ft_with_winglets_sharklets": 212.6}
    ])
    with pd.ExcelWriter(path) as writer:
        raw.to_excel(writer, sheet_name="ACD_Data", index=False)
        pd.DataFrame({"Characteristic": ["ICAO_Code"]}).to_excel(
            writer, sheet_name="Data_Dictionary", index=False
        )


def test_restore_aircraft_types_after_clean(tmp_path):
    pytest.importorskip("openpyxl")
    import json
    import shutil

    from pipelines.aircraft_types import import_acd, restore_aircraft_types

    data_root = tmp_path / "data"
    workbook = tmp_path / "aircraft_data.xlsx"
    _write_acd_workbook(workbook)
    import_acd(workbook, data_root=data_root, quiet=True)

    # Nothing to do while the Parquet file is still there
    assert restore_aircraft_types(data_root, quiet=True) is None

    # `make clean` wipes publish/ but keeps sources/
    shutil.rmtree(data_root / "publish")
    restored = restore_aircraft_types(data_root, quiet=True)

    assert restored == data_root / "publish" / "aircraft_types.parquet"
    assert pd.read_parquet(restored)["icao_code"].tolist() == ["B77W"]
    assert len(list((data_root / "sources" / "acd").glob("*.xlsx"))) == 1
    meta = json.loads((data_root / "publish" / "_meta" / "aircraft_types.json").read_text())
    assert meta["source_filename"] == "aircraft_data.xlsx"


def test_restore_aircraft_types_uses_last_imported_workbook(tmp_path):
    pytest.importorskip("openpyxl")
    import shutil

    from pipelines.aircraft_types import import_acd, restore_aircraft_types

    data_root = tmp_path / "data"
    older, newer = tmp_path / "older.xlsx", tmp_path / "newer.xlsx"
    _write_acd_workbook(older, "A321")
    _write_acd_workbook(newer, "B738")
    import_acd(newer, data_root=data_root, quiet=True)
    import_acd(older, data_root=data_root, quiet=True)  # re-imported last, so it wins

    shutil.rmtree(data_root / "publish")
    restored = restore_aircraft_types(data_root, quiet=True)
    assert pd.read_parquet(restored)["icao_code"].tolist() == ["A321"]


def test_restore_aircraft_types_without_workbook(tmp_path):
    from pipelines.aircraft_types import restore_aircraft_types

    assert restore_aircraft_types(tmp_path / "data", quiet=True) is None
