"""Tests for the shared fleet query (size / IATA filters)."""

import duckdb
import pandas as pd
import pytest

from hangarbay.fleet_query import build_fleet_query, parse_sizes


@pytest.mark.parametrize(
    "size, expected",
    [
        (None, []),
        ("c", ["C"]),
        ("C,D", ["C", "D"]),
        ("C|D", ["C", "D"]),
        ("C-E", ["C", "D", "E"]),
        ("E-C", ["C", "D", "E"]),
        (["B", "c-d", "C"], ["B", "C", "D"]),
    ],
)
def test_parse_sizes(size, expected):
    assert parse_sizes(size) == expected


@pytest.mark.parametrize("size", ["G", "CD", "3", "A-G"])
def test_parse_sizes_rejects_bad_letters(size):
    with pytest.raises(ValueError, match="Invalid ICAO size"):
        parse_sizes(size)


def make_db(with_mapping=True, with_types=True):
    conn = duckdb.connect()
    conn.execute("""
        CREATE TABLE aircraft_decoded AS SELECT * FROM (VALUES
            ('102DN', 'AIRBUS', 'A321-211', 2020, 'Valid', 'M321'),
            ('401DZ', 'AIRBUS', 'A330-941', 2019, 'Valid', 'M339'),
            ('900PG', 'PIPER',  'PA-28',    1978, 'Valid', 'MPA28'),
            ('555UA', 'BOEING', '737-8',    2023, 'Valid', 'M38M')
        ) t(n_number, maker, model, year_mfr, reg_status, mfr_mdl_code)
    """)
    conn.execute("""
        CREATE TABLE owners_clean AS SELECT * FROM (VALUES
            ('102DN', 'DELTA AIR LINES INC',  'ATLANTA', 'GA'),
            ('401DZ', 'DELTA AIR LINES INC',  'ATLANTA', 'GA'),
            ('900PG', 'DELTA FLYING CLUB',    'DENVER',  'CO'),
            ('555UA', 'UNITED AIRLINES INC',  'CHICAGO', 'IL')
        ) t(n_number, owner_name, city, state)
    """)
    if with_mapping:
        conn.execute("""
            CREATE TABLE make_model_icao AS SELECT * FROM (VALUES
                ('M321', 'A321'), ('M339', 'A339'), ('M38M', 'B38M')
            ) t(mfr_mdl_code, icao_code)
        """)
        conn.execute("""
            CREATE TABLE iata_aircraft_types AS SELECT * FROM (VALUES
                ('32B', 'A321'), ('32S', 'A319'), ('32S', 'A320'), ('32S', 'A321'),
                ('339', 'A339'), ('7M8', 'B38M')
            ) t(iata_code, icao_code)
        """)
    if with_types:
        conn.execute("""
            CREATE TABLE aircraft_types AS SELECT * FROM (VALUES
                ('A321', 'C', 'III'), ('A339', 'E', 'V'), ('B38M', 'C', 'III')
            ) t(icao_code, icao_code_letter, adg)
        """)
    return conn


def run(conn, owner, **kwargs):
    sql, params = build_fleet_query(conn, owner, **kwargs)
    return conn.execute(sql, params).fetchdf()


def test_no_filters_keeps_unmapped_aircraft_and_adds_type_columns():
    df = run(make_db(), "Delta")
    assert df["n_number"].tolist() == ["102DN", "401DZ", "900PG"]
    assert {"icao_code", "icao_code_letter", "adg"} <= set(df.columns)


def test_size_filter():
    conn = make_db()
    assert run(conn, "Delta", size="E")["n_number"].tolist() == ["401DZ"]
    assert run(conn, "Delta", size="C-E")["n_number"].tolist() == ["102DN", "401DZ"]
    assert run(conn, "Delta|United", size="C")["n_number"].tolist() == ["102DN", "555UA"]


def test_iata_filter_including_group_codes():
    conn = make_db()
    assert run(conn, "Delta", iata="32B")["n_number"].tolist() == ["102DN"]
    assert run(conn, "Delta", iata="32s")["n_number"].tolist() == ["102DN"]
    assert run(conn, "Delta|United", iata=["339", "7M8"])["n_number"].tolist() == ["401DZ", "555UA"]


def test_size_and_iata_combine_with_and():
    conn = make_db()
    assert run(conn, "Delta", iata="32B,339", size="E")["n_number"].tolist() == ["401DZ"]


def test_iata_filter_works_without_aircraft_types():
    df = run(make_db(with_types=False), "Delta", iata="32B")
    assert df["n_number"].tolist() == ["102DN"]
    assert "icao_code_letter" not in df.columns


def test_size_filter_needs_aircraft_types():
    with pytest.raises(ValueError, match="import-acd"):
        build_fleet_query(make_db(with_types=False), "Delta", size="C")


def test_old_database_without_mapping_still_works_unfiltered():
    conn = make_db(with_mapping=False, with_types=False)
    df = run(conn, "Delta")
    assert df["n_number"].tolist() == ["102DN", "401DZ", "900PG"]
    assert "icao_code" not in df.columns
    with pytest.raises(ValueError, match="hangar publish"):
        build_fleet_query(conn, "Delta", iata="32B")


def test_unknown_iata_code():
    with pytest.raises(ValueError, match="ZZZ"):
        build_fleet_query(make_db(), "Delta", iata="32B,ZZZ")


def test_state_and_limit_still_apply():
    conn = make_db()
    assert run(conn, "Delta", state="co")["n_number"].tolist() == ["900PG"]
    assert len(run(conn, "Delta", limit=1)) == 1


def add_canada(conn):
    conn.execute("""
        CREATE TABLE ca_aircraft AS SELECT * FROM (VALUES
            ('FXCA', 'C-FXCA', 'Boeing', 'The Boeing Company', '767-375', 1990, 'Registered', true,
             'Entity', 'Air Canada', NULL, 'Saint-Laurent', 'Quebec'),
            ('FDUW', 'C-FDUW', 'Airbus', 'Airbus Canada', 'BD-500-1A11', 2024, 'Registered', true,
             'Entity', 'Air Canada', NULL, 'Saint-Laurent', 'Quebec'),
            ('FOLD', 'C-FOLD', 'Boeing', 'The Boeing Company', '767-375', 1988, 'Registration Cancelled',
             false, 'Entity', 'Air Canada', NULL, 'Saint-Laurent', 'Quebec'),
            ('GWJA', 'C-GWJA', 'Boeing', 'The Boeing Company', '737-8', 2019, 'Registered', true,
             'Entity', 'Westjet', 'WestJet Airlines', 'Calgary', 'Alberta'),
            ('GPRV', 'C-GPRV', 'Cessna', 'Cessna', '172S', 2005, 'Registered', true,
             'Individual', NULL, NULL, NULL, 'Ontario')
        ) t(mark, registration, make, manufacturer, model, year_mfr, status, is_registered,
            owner_type, owner_name, owner_trade_name, owner_city, owner_province)
    """)
    conn.execute("""
        CREATE TABLE ca_make_model_icao AS SELECT * FROM (VALUES
            ('Boeing', 'The Boeing Company', '767-375', 'B763', 'rule', 'boeing_767'),
            ('Airbus', 'Airbus Canada', 'BD-500-1A11', 'BCS3', 'rule', 'airbus_a220'),
            ('Boeing', 'The Boeing Company', '737-8', 'B38M', 'rule', 'boeing_737_max')
        ) t(make, manufacturer, model, icao_code, match_source, match_rule)
    """)
    conn.execute("""
        INSERT INTO aircraft_types VALUES ('B763', 'D', 'IV'), ('BCS3', 'C', 'III')
    """)
    conn.execute("INSERT INTO iata_aircraft_types VALUES ('223', 'BCS3'), ('763', 'B763')")
    return conn


def test_fleet_includes_canada_by_default():
    conn = add_canada(make_db())
    df = run(conn, "Air Canada|Delta")
    # FAA first, then TC; cancelled C-FOLD and the private owner are left out
    assert list(df["registration"]) == ["N102DN", "N401DZ", "N900PG", "C-FDUW", "C-FXCA"]
    assert list(df["registry"]) == ["FAA", "FAA", "FAA", "TC", "TC"]
    assert df.set_index("registration").at["C-FXCA", "state"] == "QC"            # province code
    assert pd.isna(df.set_index("registration").at["C-FXCA", "n_number"])


def test_fleet_registry_filter():
    conn = add_canada(make_db())
    assert list(run(conn, "Air Canada|Delta", registry="us")["registry"].unique()) == ["FAA"]
    assert list(run(conn, "Air Canada|Delta", registry="ca")["registration"]) == ["C-FDUW", "C-FXCA"]
    with pytest.raises(ValueError, match="registry"):
        build_fleet_query(conn, "x", registry="uk")
    with pytest.raises(ValueError, match="import-ccarcs"):
        build_fleet_query(make_db(), "x", registry="ca")


def test_fleet_canada_filters():
    conn = add_canada(make_db())
    assert list(run(conn, "Air Canada", size="D")["registration"]) == ["C-FXCA"]
    assert list(run(conn, "Air Canada", iata="223")["registration"]) == ["C-FDUW"]
    assert list(run(conn, "WestJet Airlines")["registration"]) == ["C-GWJA"]       # trade name
    assert list(run(conn, "Westjet", state="AB")["registration"]) == ["C-GWJA"]
    assert list(run(conn, "Westjet", state="alberta")["registration"]) == ["C-GWJA"]
    assert run(conn, "Westjet", state="ON").empty


def test_fleet_canada_without_size_table_keeps_columns_consistent():
    conn = make_db(with_types=False)
    conn.execute("CREATE TABLE aircraft_types (icao_code VARCHAR, icao_code_letter VARCHAR, adg VARCHAR)")
    add_canada(conn)
    conn.execute("DROP TABLE aircraft_types")
    df = run(conn, "Air Canada|Delta")
    assert "icao_code" in df.columns and "icao_code_letter" not in df.columns
