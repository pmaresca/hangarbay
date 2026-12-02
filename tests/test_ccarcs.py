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


def _owner_row(mark, name, active="A", mail="Y", kind="Entity"):
    row = dict.fromkeys(OWNR_COLUMNS, "")
    row.update({"MARK_LINK": mark, "TRIMMED_MARK": mark, "FULL_NAME": name, "CITY": "Somewhere",
                "ACTIVE_FLAG": active, "MAIL_RECIPIENT": mail, "COUNTRY_E": "CANADA",
                "PROVINCE_OR_STATE_E": "Ontario", "TYPE_OF_OWNER_E": kind})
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
        _owner_row("GHBZ", "Jane Q Private", kind="Individual"),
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


def test_owner_type_is_case_insensitive_and_unknown_types_warn():
    from hangarbay.ccarcs import parse_ccarcs

    curr = pd.DataFrame([_curr_row("FAAA", "Cessna", "172S"), _curr_row("FBBB", "Cessna", "172S")],
                        columns=CURR_COLUMNS)
    owners = pd.DataFrame([_owner_row("FAAA", "Flying Club", kind="ENTITY"),
                           _owner_row("FBBB", "Mystery Owner", kind="Crown Corp")], columns=OWNR_COLUMNS)
    with pytest.warns(UserWarning, match="Crown Corp"):
        df = parse_ccarcs(curr, owners).set_index("mark")
    assert df.at["FAAA", "owner_name"] == "Flying Club"
    assert pd.isna(df.at["FBBB", "owner_name"])               # unknown type: treated as private


def test_private_owners_are_not_kept(dump):
    df = read_ccarcs(dump).set_index("mark")
    assert df.at["GHBZ", "owner_type"] == "Individual"
    assert pd.isna(df.at["GHBZ", "owner_name"])
    assert pd.isna(df.at["GHBZ", "owner_city"])
    assert df.at["GHBZ", "owner_province"] == "Ontario"         # coarse location stays
    assert df.at["FXCA", "owner_city"] == "Somewhere"            # organizations keep it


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

    # The saved owner file has private owners blanked; organizations intact
    saved_owners = (data_root / "sources" / "ccarcs" / "carsownr.txt").read_text(encoding="cp1252")
    assert "Jane Q Private" not in saved_owners
    assert "Air Canada" in saved_owners

    # `make clean` wipes publish/; the saved copy rebuilds the Parquet file
    (publish / "ca_aircraft.parquet").unlink()
    assert restore_ca_aircraft(data_root, quiet=True) == publish / "ca_aircraft.parquet"
    assert restore_ca_aircraft(data_root, quiet=True) is None


DOWNLOAD_PAGE = """<html><body>
<form method="get" name="cse-search-box"><input name="q" type="hidden" value="x"></form>
<form method="post" action="./DDZip.aspx" id="form1">
<input type="hidden" name="__VIEWSTATE" id="__VIEWSTATE" value="abc&#43;123=" />
<input type="hidden" name="__VIEWSTATEGENERATOR" id="__VIEWSTATEGENERATOR" value="D6613057" />
<input type="hidden" name="__EVENTVALIDATION" id="__EVENTVALIDATION" value="ev1" />
<textarea name="ctl00$ContentPlaceHolder1$txtagreement_eng" readonly="readonly">Licence</textarea>
<input type="submit" name="ctl00$ContentPlaceHolder1$btnDownload" value="Download" id="btnDownload" />
</form></body></html>"""


def _zip_of(files: dict) -> bytes:
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_download_form_fields():
    from pipelines.ccarcs import DOWNLOAD_BUTTON, download_form_fields

    fields = download_form_fields(DOWNLOAD_PAGE)
    assert fields == {
        "__VIEWSTATE": "abc+123=",               # HTML entities decoded
        "__VIEWSTATEGENERATOR": "D6613057",
        "__EVENTVALIDATION": "ev1",
        DOWNLOAD_BUTTON: "Download",
    }
    with pytest.raises(ValueError, match="page changed"):
        download_form_fields("<html><form id='other'></form></html>")


def test_extract_dump_only_takes_expected_files(tmp_path):
    from pipelines.ccarcs import extract_dump

    data = _zip_of({
        "CARSCURR.TXT": b"curr", "nested/carsownr.txt": b"ownr", "carslayout.txt": b"layout",
        "../escape.txt": b"nope", "readme.html": b"nope",
    })
    dest = extract_dump(data, tmp_path / "out")
    assert sorted(p.name for p in dest.iterdir()) == ["carscurr.txt", "carslayout.txt", "carsownr.txt"]
    assert not (tmp_path / "escape.txt").exists()

    with pytest.raises(ValueError, match="missing"):
        extract_dump(_zip_of({"carscurr.txt": b"x"}), tmp_path / "partial")
    with pytest.raises(ValueError, match="wasn't a zip"):
        extract_dump(b"<html>error</html>", tmp_path / "html")


def test_import_without_folder_downloads(dump, tmp_path, monkeypatch):
    import requests

    from pipelines import ccarcs

    zipped = _zip_of({p.name: p.read_bytes() for p in dump.iterdir()})
    posts = []

    class FakeResponse:
        def __init__(self, text="", content=b""):
            self.text, self.content = text, content
            self.headers = {"content-type": "application/x-zip-compressed" if content else "text/html"}

        def raise_for_status(self):
            pass

    class FakeSession:
        def __init__(self):
            self.headers = {}

        def get(self, url, timeout):
            assert url == ccarcs.DOWNLOAD_URL
            return FakeResponse(text=DOWNLOAD_PAGE)

        def post(self, url, data, timeout):
            posts.append(data)
            assert self.headers["User-Agent"].startswith("hangarbay/")
            return FakeResponse(content=zipped)

    monkeypatch.setattr(requests, "Session", FakeSession)
    data_root = tmp_path / "data"
    parquet = ccarcs.import_ccarcs(data_root=data_root, quiet=True)

    assert posts and posts[0][ccarcs.DOWNLOAD_BUTTON] == "Download"
    assert len(pd.read_parquet(parquet)) == 4
    assert (data_root / "sources" / "ccarcs" / "carscurr.txt").exists()   # saved copy outlives the temp dir


def test_outdated_import_is_rebuilt_and_redacted(dump, tmp_path):
    """A Parquet file from before owner redaction (no owner_type) is rebuilt from sources."""
    import shutil

    from pipelines.ccarcs import restore_ca_aircraft

    data_root = tmp_path / "data"
    saved = data_root / "sources" / "ccarcs"
    saved.mkdir(parents=True)
    for name in ("carscurr.txt", "carsownr.txt"):
        shutil.copy(dump / name, saved / name)               # raw, unredacted, as older versions saved it
    publish = data_root / "publish"
    publish.mkdir()
    pd.DataFrame({"mark": ["GHBZ"], "owner_name": ["Jane Q Private"]}).to_parquet(publish / "ca_aircraft.parquet")

    assert restore_ca_aircraft(data_root, quiet=True) == publish / "ca_aircraft.parquet"
    df = pd.read_parquet(publish / "ca_aircraft.parquet").set_index("mark")
    assert pd.isna(df.at["GHBZ", "owner_name"])
    assert "Jane Q Private" not in (saved / "carsownr.txt").read_text(encoding="cp1252")
    assert restore_ca_aircraft(data_root, quiet=True) is None   # now current


def test_import_removes_stale_layout_file(dump, tmp_path):
    from pipelines.ccarcs import import_ccarcs

    data_root = tmp_path / "data"
    (dump / "carslayout.txt").write_text("layout v1")
    import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False)
    assert (data_root / "sources" / "ccarcs" / "carslayout.txt").exists()

    (dump / "carslayout.txt").unlink()
    import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False)
    assert not (data_root / "sources" / "ccarcs" / "carslayout.txt").exists()


def test_download_form_fields_any_attribute_order():
    from pipelines.ccarcs import DOWNLOAD_BUTTON, download_form_fields

    page = """<form id="form1" method="post">
    <input value="vs" name="__VIEWSTATE" type="hidden">
    <input name='__EVENTVALIDATION' type='HIDDEN' value='ev'>
    <input type="submit" name="ctl00$ContentPlaceHolder1$btnDownload" value="Download">
    </form>"""
    assert download_form_fields(page) == {
        "__VIEWSTATE": "vs", "__EVENTVALIDATION": "ev", DOWNLOAD_BUTTON: "Download"}


def test_extract_dump_windows_paths(tmp_path):
    from pipelines.ccarcs import extract_dump

    dest = extract_dump(_zip_of({"ccarcsdb\\CARSCURR.TXT": b"c", "ccarcsdb\\carsownr.txt": b"o"}),
                        tmp_path / "out")
    assert sorted(p.name for p in dest.iterdir()) == ["carscurr.txt", "carsownr.txt"]


def test_download_rejects_html_response(tmp_path, monkeypatch):
    import requests

    from pipelines import ccarcs

    class FakeResponse:
        def __init__(self, text="", content=b"", ctype="text/html"):
            self.text, self.content, self.headers = text, content, {"content-type": ctype}

        def raise_for_status(self):
            pass

    class FakeSession:
        headers = {}

        def get(self, url, timeout):
            return FakeResponse(text=DOWNLOAD_PAGE)

        def post(self, url, data, timeout):
            return FakeResponse(text="<html>Session expired</html>")

    monkeypatch.setattr(requests, "Session", FakeSession)
    with pytest.raises(ValueError, match="web page instead of the zip"):
        ccarcs.download_ccarcs(tmp_path, quiet=True)


def test_include_private_owners_is_opt_in_and_remembered(dump, tmp_path):
    import filecmp

    from pipelines.ccarcs import import_ccarcs, restore_ca_aircraft

    data_root = tmp_path / "data"
    saved_owners = data_root / "sources" / "ccarcs" / "carsownr.txt"

    def owner_of(mark):
        df = pd.read_parquet(data_root / "publish" / "ca_aircraft.parquet").set_index("mark")
        return df.at[mark, "owner_name"]

    # Opt in: names kept, owner file saved exactly as published
    import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False, include_private_owners=True)
    assert owner_of("GHBZ") == "Jane Q Private"
    assert filecmp.cmp(dump / "carsownr.txt", saved_owners, shallow=False)

    # Not specified: the previous choice is kept, including for rebuilds after `make clean`
    import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False)
    assert owner_of("GHBZ") == "Jane Q Private"
    (data_root / "publish" / "ca_aircraft.parquet").unlink()
    restore_ca_aircraft(data_root, quiet=True)
    assert owner_of("GHBZ") == "Jane Q Private"

    # Opt back out: names dropped and the saved file redacted again
    import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False, include_private_owners=False)
    assert pd.isna(owner_of("GHBZ"))
    assert owner_of("FXCA") == "Air Canada"
    assert "Jane Q Private" not in saved_owners.read_text(encoding="cp1252")
