"""Tests for optional sources in `hangar update` / `hangar status`."""

import shutil

import pandas as pd
import pytest

from pipelines import ccarcs, sources
from tests.test_ccarcs import dump  # noqa: F401  (fixture)


def test_nothing_set_up_means_faa_only(tmp_path):
    assert sources.set_up_sources(tmp_path) == []
    assert sources.refresh_optional_sources(tmp_path, quiet=True) == []
    assert sources.sources_status(tmp_path) == []


def test_parse_only():
    assert sources.parse_only(None) is None
    assert sources.parse_only("FAA, ca") == {"faa", "ca"}
    with pytest.raises(ValueError, match="uk"):
        sources.parse_only("faa,uk")


@pytest.fixture
def ca_set_up(dump, tmp_path, monkeypatch):  # noqa: F811
    """A data root with the Canadian register imported, and downloads served from `dump`."""
    data_root = tmp_path / "data"
    ccarcs.import_ccarcs(dump, data_root=data_root, quiet=True, refresh_db=False)

    def fake_download(dest, timeout=600, quiet=False):
        for p in dump.iterdir():
            shutil.copy(p, dest / p.name)
        return dest

    monkeypatch.setattr(ccarcs, "download_ccarcs", fake_download)
    return data_root


def test_set_up_source_is_detected(ca_set_up):
    assert [s.name for s in sources.set_up_sources(ca_set_up)] == ["ca"]


def test_unchanged_download(ca_set_up):
    results = sources.refresh_optional_sources(ca_set_up, quiet=True)
    assert [(r.source, r.outcome) for r in results] == [("ca", "unchanged")]


def test_changed_download_reimports(ca_set_up, dump):  # noqa: F811
    import csv

    from tests.test_ccarcs import _curr_row

    with open(dump / "carscurr.txt", "a", encoding="cp1252", newline="") as f:
        csv.writer(f, quoting=csv.QUOTE_ALL).writerow(_curr_row("GNEW", "Cessna", "172S"))
    results = sources.refresh_optional_sources(ca_set_up, quiet=True)
    assert [(r.source, r.outcome) for r in results] == [("ca", "updated")]
    df = pd.read_parquet(ca_set_up / "publish" / "ca_aircraft.parquet")
    assert "GNEW" in set(df["mark"])


def test_failed_download_keeps_previous_copy(ca_set_up, monkeypatch):
    def broken(dest, timeout=600, quiet=False):
        raise ConnectionError("site down")

    monkeypatch.setattr(ccarcs, "download_ccarcs", broken)
    before = (ca_set_up / "publish" / "ca_aircraft.parquet").read_bytes()
    results = sources.refresh_optional_sources(ca_set_up, quiet=True)
    assert results[0].outcome == "failed" and "site down" in results[0].message
    assert (ca_set_up / "publish" / "ca_aircraft.parquet").read_bytes() == before


def test_only_filters_sources(ca_set_up):
    assert sources.refresh_optional_sources(ca_set_up, only={"faa"}, quiet=True) == []
    assert len(sources.refresh_optional_sources(ca_set_up, only={"ca"}, quiet=True)) == 1


def test_owner_choice_survives_refresh(ca_set_up, dump):  # noqa: F811
    ccarcs.import_ccarcs(dump, data_root=ca_set_up, quiet=True, refresh_db=False,
                         include_private_owners=True)
    (ca_set_up / "publish" / "ca_aircraft.parquet").unlink()   # force a re-import on refresh
    sources.refresh_optional_sources(ca_set_up, quiet=True)
    df = pd.read_parquet(ca_set_up / "publish" / "ca_aircraft.parquet").set_index("mark")
    assert df.at["GHBZ", "owner_name"] == "Jane Q Private"


def test_status_and_manual_acd(ca_set_up, tmp_path):
    (ca_set_up / "sources" / "acd").mkdir(parents=True)
    (ca_set_up / "sources" / "acd" / "abc123_aircraft_data.xlsx").write_bytes(b"x")

    statuses = {s.source: s for s in sources.sources_status(ca_set_up)}
    assert statuses["ca"].age_days == 0
    assert "private owners omitted" in statuses["ca"].note
    assert "import-acd" in statuses["acd"].note

    results = {r.source: r.outcome for r in sources.refresh_optional_sources(ca_set_up, quiet=True)}
    assert results == {"ca": "unchanged", "acd": "manual"}
