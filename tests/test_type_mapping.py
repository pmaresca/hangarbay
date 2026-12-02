"""Tests for registry make/model -> ICAO type designator mapping."""

import duckdb
import pandas as pd
import pytest

from hangarbay.type_mapping import (
    ICAO_DESIGNATOR_RE,
    MAKER_GROUPS,
    RULES,
    TypeMapper,
    maker_groups,
    map_make_model,
    read_exceptions,
)
from pipelines.type_mapping import build_mapping_frame, build_type_mapping


@pytest.mark.parametrize(
    "maker, model, expected",
    [
        # Airbus A320 family: trailing N on the engine code means NEO
        ("AIRBUS", "A321-211", "A321"),
        ("AIRBUS S A S", "A321-271NX", "A21N"),
        ("AIRBUS", "A321-271N", "A21N"),
        ("AIRBUS SAS", "A320-251N", "A20N"),
        ("AIRBUS INDUSTRIE", "A319-112", "A319"),
        ("AIRBUS", "A321-P2F", "A321"),
        ("AIRBUS", "A330-243F", "A332"),
        ("AIRBUS", "A350-941", "A359"),
        ("AIRBUS", "A300 F4-605R", "A306"),
        ("AIRBUS CANADA LP", "BD-500-1A11", "BCS3"),
        ("C SERIES AIRCRAFT LTD PTNRSP", "BD-500-1A10", "BCS1"),
        # Boeing customer codes
        ("BOEING", "737-8H4", "B738"),
        ("BOEING", "737-823", "B738"),
        ("BOEING", "737-924ER", "B739"),
        ("BOEING", "737-7H4", "B737"),
        ("BOEING", "737-800", "B738"),
        ("BOEING", "737-8", "B38M"),
        ("BOEING", "737-9", "B39M"),
        ("BOEING", "737-8200", "B38M"),
        ("BOEING", "757-24APF", "B752"),
        ("BOEING", "757-200 SERIES", "B752"),
        ("BOEING", "767-34AF", "B763"),
        ("BOEING", "767-2C", "B762"),
        ("BOEING", "777-222", "B772"),
        ("BOEING", "777-3U3ER", "B77W"),
        ("BOEING", "777F", "B77L"),
        ("BOEING", "777-200LR", "B77L"),
        ("BOEING", "747-8HTF", "B748"),
        ("BOEING", "787-10", "B78X"),
        ("BOEING", "717-200", "B712"),
        # McDonnell Douglas
        ("MCDONNELL DOUGLAS", "DC-9-83(MD-83)", "MD83"),
        ("MCDONNELL DOUGLAS AIRCRAFT CO", "MD 83", "MD83"),
        ("MCDONNELL DOUGLAS", "MD-11F", "MD11"),
        ("MCDONNELL DOUGLAS", "MD-10-30F", "DC10"),
        # Regionals
        ("EMBRAER S A", "ERJ 170-200 LR", "E75L"),
        ("EMBRAER", "ERJ 190-100 IGW", "E190"),
        ("EMBRAER", "EMB-145XR", "E45X"),
        ("EMBRAER", "EMB-145LR", "E145"),
        ("BOMBARDIER INC", "CL-600-2B19", "CRJ2"),
        ("BOMBARDIER INC", "CL-600-2C10", "CRJ7"),
        ("BOMBARDIER INC", "CL-600-2C11", "CRJ7"),     # CRJ550
        ("BOMBARDIER INC", "CL-600-2D24", "CRJ9"),
        ("BOMBARDIER INC", "DHC-8-402", "DH8D"),
        ("ATR", "ATR72-212A", "AT76"),
        ("SAAB-SCANIA", "SAAB 340B", "SF34"),
        # Business jets
        ("BOMBARDIER INC", "BD-100-1A10", "CL30"),
        ("BOMBARDIER INC", "CL-600-2B16 (CL-605)", "CL60"),
        ("BOMBARDIER INC", "BD-700-2A12", "GL7T"),
        ("LEARJET INC", "45", "LJ45"),
        ("GATES LEARJET CORP.", "35A", "LJ35"),
        ("GATES LEAR JET", "36A", "LJ35"),
        ("GULFSTREAM AEROSPACE", "GV-SP (G550)", "GLF5"),
        ("GULFSTREAM AEROSPACE CORP", "GVI (G650ER)", "GLF6"),
        ("GULFSTREAM AEROSPACE", "GIV-X (G450)", "GLF4"),
        ("GULFSTREAM AEROSPACE", "G1159B", "GLF2"),
        ("IAI LTD", "GULFSTREAM G280", "G280"),
        ("DASSAULT AVIATION", "FALCON 2000EX", "F2TH"),
        ("DASSAULT-BREGUET", "MYSTERE FALCON 900", "F900"),
        ("RAYTHEON AIRCRAFT COMPANY", "HAWKER 800XP", "H25B"),
        ("HAWKER SIDDELEY", "HS.125 SERIES 700A", "H25B"),
        ("TEXTRON AVIATION INC", "680A", "C68A"),
        ("CESSNA", "560XL", "C56X"),
        ("CESSNA", "S550", "C550"),
        ("HONDA AIRCRAFT CO LLC", "HA-420", "HDJT"),
        # Turboprops via exceptions; Textron belongs to both CESSNA and BEECH
        ("TEXTRON AVIATION INC", "B300", "B350"),
        ("TEXTRON AVIATION INC", "208B", "C208"),
        ("BEECH", "C90A", "BE9L"),
        ("PILATUS AIRCRAFT LTD", "PC-12/47E", "PC12"),
        # Whitespace and case are normalized
        ("  boeing ", " 737-8h4 ", "B738"),
    ],
)
def test_map_make_model(maker, model, expected):
    assert map_make_model(maker, model) == expected


@pytest.mark.parametrize(
    "maker, model, expected",
    [
        # Cessna
        ("CESSNA", "172S", "C172"),
        ("TEXTRON AVIATION INC", "172S", "C172"),
        ("CESSNA", "R172K", "C172"),                 # Hawk XP
        ("CESSNA", "172RG", "C72R"),
        ("CESSNA", "150M", "C150"),
        ("CESSNA", "A150L", "A150"),                 # Aerobat
        ("CESSNA", "152", "C152"),
        ("CESSNA", "182T", "C182"),
        ("TEXTRON AVIATION INC", "T182T", "C182"),
        ("CESSNA", "TR182", "C82R"),
        ("CESSNA", "A185F", "C185"),
        ("CESSNA", "210-5(205)", "C205"),
        ("CESSNA", "TU206G", "C206"),
        ("CESSNA", "T210N", "T210"),
        ("CESSNA", "P210N", "P210"),
        ("CESSNA", "T310R", "C310"),
        ("CESSNA", "T337G", "C337"),
        ("CESSNA", "421C", "C421"),
        ("CESSNA", "208B", "C208"),                  # exceptions still win
        ("COLUMBIA AIRCRAFT MFG", "LC41-550FG", "COL4"),
        ("LANCAIR COMPANY", "LC42-550FG", "COL3"),
        # Piper
        ("PIPER", "J3C-65", "J3"),
        ("PIPER", "PA-18-150", "PA18"),
        ("PIPER", "PA-18A 150", "PA18"),
        ("PIPER", "PA-28-181", "P28A"),
        ("PIPER", "PA-28-236", "P28B"),
        ("PIPER", "PA-28R-201T", "P28R"),
        ("PIPER", "PA-28RT-201", "P28T"),
        ("PIPER", "PA-23-160", "PA23"),
        ("PIPER", "PA-23-250", "PA27"),              # Aztec
        ("PIPER", "PA-31-350", "PA31"),
        ("PIPER", "PA-31T1", "PAY1"),
        ("PIPER", "PA-32-301FT", "PA32"),
        ("PIPER", "PA-32R-301", "P32R"),
        ("PIPER", "PA-32RT-300T", "P32T"),
        ("PIPER", "PA-34-200T", "PA34"),
        ("PIPER", "PA-42-1000", "PAY4"),
        ("PIPER", "PA 46-350P", "PA46"),
        ("PIPER AIRCRAFT INC", "PA-46-701TP", "P46T"),
        ("SMITH", "AEROSTAR 601P", "AEST"),
        # Beech
        ("BEECH", "V35B", "BE35"),
        ("BEECH", "F33A", "BE33"),
        ("BEECH", "35-C33A", "BE33"),
        ("BEECH", "A36", "BE36"),
        ("TEXTRON AVIATION INC", "G36", "BE36"),
        ("BEECH", "B36TC", "BT36"),
        ("BEECH", "95-B55 (T42A)", "BE55"),
        ("BEECH", "58P", "BE58"),
        ("BEECH", "B-60", "BE60"),
        ("BEECH", "C23", "BE23"),
        ("BEECH", "C24R", "BE24"),
        ("BEECH", "D18S", "BE18"),
        ("BEECH", "65-A90-1", "BE9L"),
        ("BEECH", "C90A", "BE9L"),                   # exceptions still win
        # Others
        ("MOONEY", "M20J", "M20P"),
        ("MOONEY AIRCRAFT CORP.", "M20K", "M20T"),
        ("CIRRUS DESIGN CORP", "SR22T", "S22T"),
        ("CIRRUS DESIGN CORP", "SR22", "SR22"),
        ("DIAMOND AIRCRAFT IND INC", "DA 40 NG", "DA40"),
        ("DIAMOND AIRCRAFT IND INC", "DA20-C1", "DV20"),
        ("MAULE", "MXT-7-180A", "MT7"),
        ("MAULE", "M-5-235C", "M5"),
        ("AERONCA", "7AC", "CH7A"),
        ("AMERICAN CHAMPION AIRCRAFT", "7GCBC", "CH7B"),
        ("AMERICAN CHAMPION AIRCRAFT", "8KCAB", "BL8"),
        ("BELLANCA", "17-30A", "BL17"),
        ("AERONCA", "11AC", "AR11"),
        ("SILVAIRE", "LUSCOMBE 8A", "L8"),
        ("TAYLORCRAFT", "BC12-D", "TAYB"),
        ("STINSON", "108-3", "S108"),
        ("ENGINEERING & RESEARCH", "ERCOUPE 415-C", "ERCO"),
        ("TEMCO", "GC-1B", "GC1"),
        ("RYAN", "NAVION A", "NAVI"),
        ("NORTH AMERICAN", "SNJ-5", "T6"),
        ("CANADIAN CAR & FOUNDRY", "HARVARD MK IV", "T6"),
        ("NORTH AMERICAN", "T-28B", "T28"),
        ("NORTH AMERICAN/AERO CLASSICS", "P-51D", "P51"),
        ("GRUMMAN AMERICAN AVN. CORP.", "AA-5B", "AA5"),
        ("GULFSTREAM AMERICAN CORP", "AA-5A", "AA5"),
        ("AMERICAN GENERAL ACFT CORP", "AG5B", "AA5"),
        ("GRUMMAN ACFT ENG COR-SCHWEIZER", "G-164B", "G164"),
        ("AVIAT AIRCRAFT INC", "A-1C-180", "HUSK"),
        ("COMPAGNIE DAHER", "TBM 700", "TBM7"),
        ("SOCATA", "TB-20 TRINIDAD", "TB20"),
        ("AIR TRACTOR INC", "AT-802A", "AT8T"),
        ("AIR TRACTOR INC", "AT-502B", "AT5T"),
        ("AIR TRACTOR INC", "AT-401", "AT3P"),
        ("QUEST AIRCRAFT COMPANY LLC", "KODIAK 100", "KODI"),
        ("ROCKWELL INTERNATIONAL", "112TC", "AC11"),
        ("AERO COMMANDER", "500-B", "AC50"),
        ("CONSOLIDATED AERONAUTICS INC.", "LAKE LA-4-200", "LA4"),
        ("ICON AIRCRAFT INC", "A5", "A5"),
        ("FLIGHT DESIGN GMBH", "CTSW", "FDCT"),
        ("CZECH SPORT AIRCRAFT AS", "PIPER SPORT", "CRUZ"),
        ("VANS AIRCRAFT INC", "RV-12IS", "RV12"),
        ("PIAGGIO AERO INDUSTRIES SPA", "P180 AVANTI II", "P180"),
        ("MITSUBISHI", "MU-2B-60", "MU2"),
        ("DEHAVILLAND", "DHC-2 MK. I(L20A)", "DHC2"),
        ("DEHAVILLAND", "DHC-3", "DHC3"),
        # Spellings seen in the Canadian register and older FAA records
        ("Dehavilland", "DHC-6 SERIES 300", "DHC6"),
        ("BOEING", "DHC-8-102", "DH8A"),
        ("AEROSPATIALE/ATR", "ATR 72 202", "AT72"),
        ("Beech", "C 23", "BE23"),
        ("Bombardier", "BD-100-1A10 (CL35)", "CL35"),
        ("Bombardier", "BD-100-1A10 (CL30)", "CL30"),
        ("Bombardier", "CL-600 2B19 (Series 200)", "CRJ2"),
        ("Cessna", "560 CITATION ULTRA", "C560"),
        ("British Aerospace", "JETSTREAM MODEL 3212", "JS32"),
        ("British Aerospace", "Avro 146 Series RJ100", "RJ1H"),
        ("BAE SYSTEMS (OPERATIONS) LIMIT", "BAE SYSTEMS RJ85", "RJ85"),
    ],
)
def test_map_general_aviation(maker, model, expected):
    assert map_make_model(maker, model) == expected


@pytest.mark.parametrize(
    "maker, model",
    [
        ("ROBINSON HELICOPTER COMPANY", "R44 II"),   # helicopters aren't in the ACD
        ("BOEING", "E75"),                # Stearman (Boeing-built), not an Embraer 175
        ("NORTH AMERICAN ROCKWELL GROUP", "T-2C"),   # Buckeye jet, not a T-6
        ("SMITH", "600"),                 # Aerostar rule needs the AEROSTAR prefix
        ("TAYLORCRAFT", "DCO-65"),        # military L-2, not a BC-series
        ("CESSNA", "305A"),               # L-19 Bird Dog
        ("BOEING", "727-25"),             # old 2-digit customer code; must not read as 727-200
        ("SHORT BROS", "SD3-60 SHERPA"),
        ("AIRBUS HELICOPTERS INC", "EC130 T2"),
        ("UNKNOWN MAKER", "737-8H4"),     # rules only apply within maker groups
        ("BOEING", ""),
        (None, None),
    ],
)
def test_unmapped(maker, model):
    assert map_make_model(maker, model) is None


def test_maker_groups():
    assert maker_groups("TEXTRON AVIATION INC") == {"CESSNA", "BEECH"}
    assert maker_groups("AIRBUS S A S") == {"AIRBUS"}
    assert maker_groups("YABORA INDUSTRIA AERONAUTICA S") == {"EMBRAER"}
    assert maker_groups("PIPER") == {"PIPER", "AEROSTAR"}
    assert maker_groups("ROBINSON HELICOPTER COMPANY") == frozenset()
    assert maker_groups(None) == frozenset()


def test_rules_reference_known_groups():
    for rule in RULES:
        assert rule.groups <= MAKER_GROUPS.keys(), rule.name
    assert len({r.name for r in RULES}) == len(RULES)


def test_seed_exceptions_are_valid():
    rows = read_exceptions()
    assert len(rows) > 50
    for row in rows:
        assert ICAO_DESIGNATOR_RE.match(row["icao_code"]), row


def test_exceptions_beat_rules():
    mapper = TypeMapper(exceptions=[
        {"maker_group": "BOEING", "model": "737-8H4", "icao_code": "TEST", "ref": "t:1"},
    ])
    match = mapper.match("BOEING", "737-8H4")
    assert (match.icao_code, match.source) == ("TEST", "exception")
    assert mapper.match("BOEING", "737-823").source == "rule"


def test_overrides_beat_exceptions(tmp_path):
    overrides = tmp_path / "icao_type_overrides.csv"
    overrides.write_text(
        "maker_group,model,icao_code,note\n"
        "BOMBARDIER,CL-600-2C11,CRJ5,local decision\n"  # overrides the CRJ7 rule
        "CESSNA,525,C25M,M2 fleet\n"
    )
    mapper = TypeMapper(overrides_path=overrides)
    match = mapper.match("BOMBARDIER INC", "CL-600-2C11")
    assert (match.icao_code, match.source, match.rule) == ("CRJ5", "override", "icao_type_overrides.csv:2")
    assert mapper.match("CESSNA", "525").icao_code == "C25M"
    assert mapper.match("CESSNA", "525A").source == "exception"


def test_missing_overrides_file_is_ignored(tmp_path):
    mapper = TypeMapper(overrides_path=tmp_path / "nope.csv")
    assert mapper.match("BOEING", "737-8H4").icao_code == "B738"


@pytest.mark.parametrize(
    "body, message",
    [
        ("maker_group,model,icao_code\nNOPE,X,B738\n", "unknown maker_group"),
        ("maker_group,model,icao_code\nBOEING,X,b-738\n", "invalid ICAO designator"),
        ("maker_group,model,icao_code\nBOEING,X,B738\nBOEING, x ,B739\n", "duplicate"),
        ("maker,model,icao\nBOEING,X,B738\n", "missing columns"),
    ],
)
def test_read_exceptions_validation(tmp_path, body, message):
    path = tmp_path / "bad.csv"
    path.write_text(body)
    with pytest.raises(ValueError, match=message):
        read_exceptions(path)


def test_wildcard_maker_group(tmp_path):
    path = tmp_path / "o.csv"
    path.write_text("maker_group,model,icao_code\n*,MYSTERY JET,ZZZ1\n")
    assert TypeMapper(overrides_path=path).match("ANYONE AT ALL", "mystery jet").icao_code == "ZZZ1"


def test_build_mapping_frame_keeps_only_matches():
    make_model = pd.DataFrame({
        "mfr_mdl_code": ["1", "2", "3"],
        "maker": ["BOEING", "ROBINSON HELICOPTER COMPANY", "AIRBUS"],
        "model": ["737-8H4", "R44 II", "A321-271NX"],
    })
    out = build_mapping_frame(make_model, TypeMapper())
    assert out.to_dict("records") == [
        {"mfr_mdl_code": "1", "icao_code": "B738", "match_source": "rule", "match_rule": "boeing_737_classic_ng"},
        {"mfr_mdl_code": "3", "icao_code": "A21N", "match_source": "rule", "match_rule": "airbus_a320_neo"},
    ]


def test_build_type_mapping_creates_aircraft_sized(tmp_path):
    conn = duckdb.connect()
    conn.execute("""
        CREATE TABLE aircraft_make_model AS SELECT * FROM (VALUES
            ('A1', 'AIRBUS', 'A321-271NX', '5'),
            ('C1', 'ROBINSON HELICOPTER COMPANY', 'R44 II', '1')
        ) t(mfr_mdl_code, maker, model, engine_type)
    """)
    conn.execute("""
        CREATE TABLE aircraft AS SELECT * FROM (VALUES
            ('102DN', 'A1', 'A0B1C2', 2019, false),
            ('12345', 'C1', 'A00001', 2005, false)
        ) t(n_number, mfr_mdl_code, mode_s_code_hex, year_mfr, is_deregistered)
    """)

    # Without aircraft_types: mapping table only
    assert build_type_mapping(conn, tmp_path, quiet=True) == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM duckdb_views() WHERE view_name = 'aircraft_sized'"
    ).fetchone()[0] == 0

    conn.execute("""
        CREATE TABLE aircraft_types AS SELECT * FROM (VALUES
            ('A21N', 'C', 'III', '3', 'C', 'M', 117.4, 35.8, 146.0, 38.6, 209439.0)
        ) t(icao_code, icao_code_letter, adg, tdg, aac, icao_wtc, wingspan_ft, wingspan_m,
            length_ft, tail_height_ft, mtow_lb)
    """)
    build_type_mapping(conn, tmp_path, quiet=True)
    rows = conn.execute(
        "SELECT n_number, icao_code, icao_code_letter, adg FROM aircraft_sized ORDER BY n_number"
    ).fetchall()
    assert rows == [("102DN", "A21N", "C", "III"), ("12345", None, None, None)]
