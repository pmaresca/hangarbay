"""Parse Transport Canada's Canadian Civil Aircraft Register (CCARCS) dump.

The dump (``ccarcsdb``) has two headerless CSV files in Windows-1252:

- ``carscurr.txt``: one row per aircraft, keyed by mark (``FGKA`` = C-FGKA)
- ``carsownr.txt``: owners, linked by mark; an aircraft can have several

Column order follows ``carslayout.txt`` in the same dump.

By default, owner names and cities are kept only for organizations (Air
Canada, flying clubs, ...), which is enough to link an aircraft to a fleet,
and private individuals' details are dropped. Pass include_private_owners=True
to keep the owner data as published. How you use it is up to you; note that the
Government of Canada open data licence forbids linking the data with other
databases to identify individuals.
"""

from __future__ import annotations

import csv
import warnings
from pathlib import Path

import pandas as pd

CURR_FILE = "carscurr.txt"
OWNR_FILE = "carsownr.txt"
ENCODING = "cp1252"

CURR_COLUMNS = [
    "MARK", "REGISTRATION_SUB_TYPE_E", "REGISTRATION_SUB_TYPE_F", "COMMON_NAME", "MODEL_NAME",
    "MANUFACTURERS_SERIAL_NUMBER", "MANUFACTURER_SERIAL_COMPRESSED", "ID_PLATE_MANUFACTURERS_NAME",
    "BASIS_FOR_REGISTRATION", "BASIS_FOR_REGISTRATION_F", "AIRCRAFT_CATEGORY_E", "AIRCRAFT_CATEGORY_F",
    "DATE_OF_IMPORT", "ENGINE_MANUF_E", "POWERGLIDER_FLAG", "ENGINE_CATEGORY_E", "ENGINE_CATEGORY_F",
    "NUMBER_OF_ENGINES", "NUMBER_OF_SEATS", "AIR_WEIGHT_KILOS", "SALE_REPORTED", "ISSUE_DATE",
    "EFFECTIVE_DATE", "INEFFECTIVE_DATE", "REGISTERED_PURPOSE_E", "REGISTERED_PURPOSE_F",
    "FLIGHT_AUTHORITY_E", "FLIGHT_AUTHORITY_F", "MANUFACTURE_OR_ASSEMBLY", "COUNTRY_MANUFACTURE_ASS_E",
    "COUNTRY_MANUFACTURE_ASS_F", "DATE_MANUFACTURE_ASSEMBLY", "BASE_OF_OPERATIONS_CTRY_E",
    "BASE_OF_OPERATIONS_CTRY_F", "BASE_PROVINCE_OR_STATE_E", "BASE_PROVINCE_OR_STATE_F", "CITY_AIRPORT",
    "TYPE_CERTIFICATE_NUMBER", "REGISTRATION_AUTH_STATUS_E", "REGISTRATION_AUTH_STATUS_F",
    "MULTIPLE_OWNER_FLAG", "MODIFIED_DATE", "MODE_S_TRANSPONDER_BINARY", "PHYSICAL_FILE_REGION_E",
    "PHYSICAL_FILE_REGION_F", "EX_MILITARY_MARK", "TRIMMED_MARK",
]

OWNR_COLUMNS = [
    "MARK_LINK", "FULL_NAME", "TRADE_NAME", "STREET_NAME", "STREET_NAME2", "CITY",
    "PROVINCE_OR_STATE_E", "PROVINCE_OR_STATE_F", "POSTAL_CODE", "COUNTRY_E", "COUNTRY_F",
    "TYPE_OF_OWNER_E", "TYPE_OF_OWNER_F", "ACTIVE_FLAG", "CARE_OF", "REGION_E", "REGION_F",
    "OWNER_NAME_OLD_FORMAT", "MAIL_RECIPIENT", "TRIMMED_MARK",
]

# Owner types (TYPE_OF_OWNER_E): only organizations keep names and addresses.
# Anything else, including blank or unexpected values, is treated as private.
ORG_OWNER_TYPES = {"ENTITY"}
KNOWN_OWNER_TYPES = {"ENTITY", "INDIVIDUAL"}
# Fields that identify a private owner; blanked for non-organizations
PRIVATE_OWNER_FIELDS = [
    "FULL_NAME", "TRADE_NAME", "STREET_NAME", "STREET_NAME2", "CITY", "POSTAL_CODE",
    "CARE_OF", "OWNER_NAME_OLD_FORMAT",
]

OUTPUT_COLUMNS = [
    "mark", "registration", "make", "manufacturer", "model", "serial_no", "category",
    "engine_category", "num_engines", "num_seats", "weight_kg", "year_mfr", "status",
    "is_registered", "purpose", "flight_authority", "base_province", "base_location",
    "type_certificate", "mode_s_code_hex", "owner_type", "owner_name", "owner_trade_name",
    "owner_city", "owner_province", "owner_country", "modified_date",
]


def _read(path: Path, columns: list[str]) -> pd.DataFrame:
    df = pd.read_csv(path, header=None, dtype=str, encoding=ENCODING, keep_default_na=False)
    if df.shape[1] < len(columns):
        raise ValueError(f"{path.name}: expected {len(columns)} columns, found {df.shape[1]}")
    df = df.iloc[:, : len(columns)]
    df.columns = columns
    return df.apply(lambda s: s.str.strip())


def mode_s_hex(binary: str | None) -> str | None:
    """24-bit binary Mode S address -> 6-digit upper-case hex (None if malformed)."""
    if not binary or len(binary) != 24 or set(binary) - {"0", "1"}:
        return None
    return f"{int(binary, 2):06X}"


def _year(date: str) -> int | None:
    return int(date[:4]) if len(date) >= 4 and date[:4].isdigit() else None


def _number(value: str, kind=float):
    try:
        return kind(value) if value != "" else None
    except ValueError:
        return None


def is_organization(owner_type: pd.Series) -> pd.Series:
    return owner_type.fillna("").str.strip().str.upper().isin(ORG_OWNER_TYPES)


def redact_owners(owners: pd.DataFrame) -> pd.DataFrame:
    """Blank private owners' identifying fields; organizations are left as they are.

    Warns about owner types other than Entity/Individual, which are treated as private.
    """
    types = owners["TYPE_OF_OWNER_E"].fillna("").str.strip()
    unknown = sorted(set(types[(types != "") & ~types.str.upper().isin(KNOWN_OWNER_TYPES)]))
    if unknown:
        warnings.warn(
            f"Unknown CCARCS owner types {unknown}; treating them as private (names dropped)",
            stacklevel=2,
        )
    out = owners.copy()
    private = ~is_organization(types)
    out.loc[private, PRIVATE_OWNER_FIELDS] = ""
    return out


def write_owners(owners: pd.DataFrame, path: Path) -> None:
    """Write an owners frame in the dump's own format (headerless, quoted, cp1252)."""
    with open(path, "w", encoding=ENCODING, errors="replace", newline="") as f:
        csv.writer(f, quoting=csv.QUOTE_ALL).writerows(owners[OWNR_COLUMNS].itertuples(index=False))


def primary_owners(owners: pd.DataFrame) -> pd.DataFrame:
    """One owner per mark: active rows first, then the mail recipient, then file order."""
    o = owners.assign(
        _active=(owners["ACTIVE_FLAG"] == "A"),
        _mail=(owners["MAIL_RECIPIENT"] == "Y"),
        _order=range(len(owners)),
    ).sort_values(["_active", "_mail", "_order"], ascending=[False, False, True])
    return o.drop_duplicates("TRIMMED_MARK").set_index("TRIMMED_MARK")


def parse_ccarcs(curr: pd.DataFrame, owners: pd.DataFrame,
                 include_private_owners: bool = False) -> pd.DataFrame:
    """Turn raw carscurr/carsownr frames into the ca_aircraft table.

    Private owners' names and cities are dropped unless include_private_owners.
    """
    curr = curr[curr["TRIMMED_MARK"] != ""]
    own = primary_owners(owners if include_private_owners else redact_owners(owners))
    marks = curr["TRIMMED_MARK"].str.upper()

    def owner(col):
        return marks.map(own[col]).fillna("").replace("", None)

    owner_type = owner("TYPE_OF_OWNER_E")

    def org_only(col):
        # Names and cities only for organizations unless asked; see the module docstring
        if include_private_owners:
            return owner(col)
        return owner(col).where(is_organization(owner_type), None)

    out = pd.DataFrame({
        "mark": marks,
        "registration": "C-" + marks,
        "make": curr["COMMON_NAME"],
        "manufacturer": curr["ID_PLATE_MANUFACTURERS_NAME"],
        "model": curr["MODEL_NAME"],
        "serial_no": curr["MANUFACTURERS_SERIAL_NUMBER"],
        "category": curr["AIRCRAFT_CATEGORY_E"],
        "engine_category": curr["ENGINE_CATEGORY_E"],
        "num_engines": curr["NUMBER_OF_ENGINES"].map(lambda v: _number(v, int)),
        "num_seats": curr["NUMBER_OF_SEATS"].map(lambda v: _number(v, int)),
        "weight_kg": curr["AIR_WEIGHT_KILOS"].map(_number),
        "year_mfr": curr["DATE_MANUFACTURE_ASSEMBLY"].map(_year),
        "status": curr["REGISTRATION_AUTH_STATUS_E"],
        "is_registered": curr["REGISTRATION_AUTH_STATUS_E"] == "Registered",
        "purpose": curr["REGISTERED_PURPOSE_E"],
        "flight_authority": curr["FLIGHT_AUTHORITY_E"],
        "base_province": curr["BASE_PROVINCE_OR_STATE_E"],
        "base_location": curr["CITY_AIRPORT"],
        "type_certificate": curr["TYPE_CERTIFICATE_NUMBER"],
        "mode_s_code_hex": curr["MODE_S_TRANSPONDER_BINARY"].map(mode_s_hex),
        "owner_type": owner_type,
        "owner_name": org_only("FULL_NAME"),
        "owner_trade_name": org_only("TRADE_NAME"),
        "owner_city": org_only("CITY"),
        "owner_province": owner("PROVINCE_OR_STATE_E"),
        "owner_country": owner("COUNTRY_E"),
        "modified_date": pd.to_datetime(curr["MODIFIED_DATE"], format="%Y/%m/%d", errors="coerce"),
    })
    for col in ("num_engines", "num_seats", "year_mfr"):
        out[col] = out[col].astype("Int64")
    out = out.replace({"": None})
    if out["mark"].duplicated().any():
        dupes = out.loc[out["mark"].duplicated(), "mark"].head(5).tolist()
        raise ValueError(f"duplicate marks in {CURR_FILE}: {dupes}")
    return out[OUTPUT_COLUMNS].reset_index(drop=True)


def read_raw(directory: str | Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Read carscurr.txt and carsownr.txt as raw (stripped) frames."""
    directory = Path(directory).expanduser()
    for name in (CURR_FILE, OWNR_FILE):
        if not (directory / name).exists():
            raise FileNotFoundError(f"{directory / name} not found (expected a CCARCS dump folder)")
    return _read(directory / CURR_FILE, CURR_COLUMNS), _read(directory / OWNR_FILE, OWNR_COLUMNS)


def read_ccarcs(directory: str | Path, include_private_owners: bool = False) -> pd.DataFrame:
    """Read a CCARCS dump directory into the ca_aircraft table."""
    return parse_ccarcs(*read_raw(directory), include_private_owners=include_private_owners)
