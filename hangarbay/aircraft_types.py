"""FAA Aircraft Characteristics Database (ACD) parsing and ICAO size derivation.

The ACD is published by FAA Airports as an Excel workbook, keyed by ICAO aircraft
type designator (e.g. ``A321``, ``B738``). It carries physical dimensions and
design classifications (AAC, ADG, TDG, wake categories) but not the ICAO
aerodrome reference code letter, so we derive that from wingspan.

This module only depends on pandas (plus openpyxl for reading .xlsx) so the
parsing logic can be tested without the Arrow/DuckDB stack.
"""

from __future__ import annotations

import re
from pathlib import Path

import pandas as pd

ACD_SHEET_NAME = "ACD_Data"

FT_TO_M = 0.3048

# ICAO Annex 14 aerodrome reference code, element 2 (code letter), by wingspan.
# Upper bounds are exclusive: a 36.0 m wingspan is code D, not C.
ICAO_CODE_LETTER_BANDS: list[tuple[float, str]] = [
    (15.0, "A"),
    (24.0, "B"),
    (36.0, "C"),
    (52.0, "D"),
    (65.0, "E"),
    (80.0, "F"),
]

# ACD column -> hangarbay column. Order here defines output column order.
ACD_COLUMN_MAP: dict[str, str] = {
    "ICAO_Code": "icao_code",
    "FAA_Designator": "faa_designator",
    "Manufacturer": "manufacturer",
    "Model_FAA": "model_faa",
    "Model_BADA": "model_bada",
    "Physical_Class_Engine": "engine_class",
    "Num_Engines": "num_engines",
    "AAC": "aac",
    "AAC_minimum": "aac_min",
    "AAC_maximum": "aac_max",
    "ADG": "adg",
    "TDG": "tdg",
    "Approach_Speed_knot": "approach_speed_kt",
    "Approach_Speed_minimum_knot": "approach_speed_min_kt",
    "Approach_Speed_maximum_knot": "approach_speed_max_kt",
    "Wingspan_ft_without_winglets_sharklets": "wingspan_ft_without_winglets",
    "Wingspan_ft_with_winglets_sharklets": "wingspan_ft_with_winglets",
    "Length_ft": "length_ft",
    "Tail_Height_at_OEW_ft": "tail_height_ft",
    "Wheelbase_ft": "wheelbase_ft",
    "Cockpit_to_Main_Gear_ft": "cockpit_to_main_gear_ft",
    "Main_Gear_Width_ft": "main_gear_width_ft",
    "MTOW_lb": "mtow_lb",
    "MALW_lb": "malw_lb",
    "Main_Gear_Config": "main_gear_config",
    "ICAO_WTC": "icao_wtc",
    "Parking_Area_ft2": "parking_area_ft2",
    "Class": "aircraft_class",
    "FAA_Weight": "faa_weight_class",
    "CWT": "cwt",
    "One_Half_Wake_Category": "wake_category_1_5",
    "Two_Wake_Category_Appx_A": "wake_category_2_appx_a",
    "Two_Wake_Category_Appx_B": "wake_category_2_appx_b",
    "Rotor_Diameter_ft": "rotor_diameter_ft",
    "SRS": "srs",
    "LAHSO": "lahso_group",
    "FAA_Registry": "in_faa_registry",
    "Registration_Count": "registration_count",
    "Remarks": "remarks",
    "LastUpdate": "last_update",
}

# The FAA names this column after the fiscal year (e.g. TMFS_Operations_FY24),
# so it is matched by pattern and split into a count and a year.
TMFS_COLUMN_RE = re.compile(r"^TMFS_Operations_FY(\d{2,4})$", re.IGNORECASE)

REQUIRED_ACD_COLUMNS = [
    "ICAO_Code",
    "Wingspan_ft_without_winglets_sharklets",
    "Wingspan_ft_with_winglets_sharklets",
]

STRING_COLUMNS = [
    "icao_code", "faa_designator", "manufacturer", "model_faa", "model_bada",
    "engine_class", "aac", "aac_min", "aac_max", "adg", "tdg", "main_gear_config",
    "icao_wtc", "aircraft_class", "faa_weight_class", "cwt", "wake_category_1_5",
    "wake_category_2_appx_a", "wake_category_2_appx_b", "srs", "remarks",
]

FLOAT_COLUMNS = [
    "approach_speed_kt", "approach_speed_min_kt", "approach_speed_max_kt",
    "wingspan_ft_without_winglets", "wingspan_ft_with_winglets", "length_ft",
    "tail_height_ft", "wheelbase_ft", "cockpit_to_main_gear_ft", "main_gear_width_ft",
    "mtow_lb", "malw_lb", "parking_area_ft2", "rotor_diameter_ft",
]

INT_COLUMNS = ["num_engines", "lahso_group", "registration_count", "tmfs_operations"]

DERIVED_COLUMNS = ["wingspan_ft", "wingspan_m", "icao_code_letter"]

OUTPUT_COLUMNS = (
    list(ACD_COLUMN_MAP.values())
    + ["tmfs_operations", "tmfs_fiscal_year"]
    + DERIVED_COLUMNS
)


def icao_code_letter(wingspan_m: float | None) -> str | None:
    """Return the ICAO aerodrome reference code letter (A-F) for a wingspan in metres.

    Returns None for a missing or non-positive wingspan, or one of 80 m or more
    (beyond code F).
    """
    if wingspan_m is None or pd.isna(wingspan_m) or wingspan_m <= 0:
        return None
    for upper_bound, letter in ICAO_CODE_LETTER_BANDS:
        if wingspan_m < upper_bound:
            return letter
    return None


def _clean_string(series: pd.Series) -> pd.Series:
    """Strip whitespace, keep codes like TDG '5' as text, and turn blanks into nulls."""
    def clean(value):
        if value is None or (not isinstance(value, str) and pd.isna(value)):
            return None
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        text = str(value).strip()
        return text or None

    return series.map(clean).astype("string")


def _yes_no_to_bool(series: pd.Series) -> pd.Series:
    mapping = {"yes": True, "y": True, "no": False, "n": False}
    return (
        series.map(lambda v: mapping.get(str(v).strip().lower()) if pd.notna(v) else None)
        .astype("boolean")
    )


def parse_acd(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize a raw ACD_Data sheet (as read by pandas) into hangarbay's shape.

    - Drops the workbook's empty ``Unnamed: N`` columns
    - Renames columns to snake_case (see ``ACD_COLUMN_MAP``)
    - Strips stray whitespace in codes (``'Light '``, ``'Yes '``)
    - Keeps mixed-type code columns such as TDG (``5`` vs ``'2A'``) as text
    - Adds ``wingspan_ft`` (with-winglets value when present, otherwise without),
      ``wingspan_m`` and ``icao_code_letter``

    Raises:
        ValueError: if required columns are missing or ICAO codes are duplicated.
    """
    df = df.loc[:, ~df.columns.astype(str).str.startswith("Unnamed")].copy()
    df.columns = [str(c).strip() for c in df.columns]

    missing = [c for c in REQUIRED_ACD_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"ACD sheet is missing required columns: {missing}")

    tmfs_year = None
    tmfs_col = next((c for c in df.columns if TMFS_COLUMN_RE.match(c)), None)
    if tmfs_col:
        year = int(TMFS_COLUMN_RE.match(tmfs_col).group(1))
        tmfs_year = year + 2000 if year < 100 else year

    out = pd.DataFrame(index=df.index)
    for src, dst in ACD_COLUMN_MAP.items():
        out[dst] = df[src] if src in df.columns else None
    out["tmfs_operations"] = df[tmfs_col] if tmfs_col else None
    out["tmfs_fiscal_year"] = tmfs_year

    for col in STRING_COLUMNS:
        out[col] = _clean_string(out[col])
    for col in FLOAT_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce").astype("Float64")
    for col in INT_COLUMNS:
        out[col] = pd.to_numeric(out[col], errors="coerce").round().astype("Int64")
    out["tmfs_fiscal_year"] = pd.array(
        [tmfs_year] * len(out) if tmfs_year else [None] * len(out), dtype="Int32"
    )
    out["in_faa_registry"] = _yes_no_to_bool(out["in_faa_registry"])
    # Kept as datetime64 (like the rest of the pipeline); the Arrow schema casts it to date32
    out["last_update"] = pd.to_datetime(out["last_update"], errors="coerce").dt.normalize()

    out = out[out["icao_code"].notna()].copy()
    out["icao_code"] = out["icao_code"].str.upper()

    dupes = out.loc[out["icao_code"].duplicated(), "icao_code"].unique().tolist()
    if dupes:
        raise ValueError(f"ACD has duplicate ICAO codes: {dupes}")

    out["wingspan_ft"] = out["wingspan_ft_with_winglets"].fillna(
        out["wingspan_ft_without_winglets"]
    )
    out["wingspan_m"] = (out["wingspan_ft"] * FT_TO_M).round(3)
    # Classify on the unrounded value so a type just under a boundary isn't rounded over it
    out["icao_code_letter"] = (
        (out["wingspan_ft"] * FT_TO_M).map(icao_code_letter).astype("string")
    )

    return out[OUTPUT_COLUMNS].reset_index(drop=True)


def read_acd_excel(path: str | Path, sheet_name: str = ACD_SHEET_NAME) -> pd.DataFrame:
    """Read and normalize the FAA ACD workbook."""
    raw = pd.read_excel(path, sheet_name=sheet_name)
    return parse_acd(raw)
