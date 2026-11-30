import json
import os
from datetime import date

import polars as pl
import pytest

from svetrix_core.data import indices
from svetrix_core.data.cli import main
from svetrix_core.data.indices import IndexFileError, load_file, load_folder
from svetrix_core.data.store import (
    StoreError,
    index_snapshot_hash,
    read_index_series,
    store_index_series,
)

TRI_NET = '"IndexName","Date","Total Returns Index","Net Total Return Index"\n'
TRI = '"IndexName","Date","Total Returns Index"\n'
PRICE = '"Index Name","Date","Open","High","Low","Close"\n'
VIX = "﻿Date ,Open ,High ,Low ,Close ,Prev. Close ,Change ,% Change \n"


def write(folder, name, text):
    folder.mkdir(exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    return folder / name


def tri_file(folder, a="01012021", b="31122021", rows=None, header=TRI):
    rows = rows or [
        '"NIFTY200 MOMENTUM 30","31 Dec 2021","101.5"',
        '"NIFTY200 MOMENTUM 30","30 Dec 2021","100.25"',
    ]
    return write(
        folder, f"NIFTY200 MOMENTUM 30_Historical_TR_{a}to{b}.csv", header + "\n".join(rows) + "\n"
    )


def test_tri_file_loads_oldest_first_values_untouched(tmp_path):
    spec, clean, bad, source = load_file(tri_file(tmp_path))
    assert spec.slug == "nifty200-momentum-30-tri" and not bad
    assert [r["date"] for r in clean] == [date(2021, 12, 31), date(2021, 12, 30)]
    assert clean[0]["tri"] == 101.5 and clean[0]["net_tri"] is None
    assert source.rows_read == 2 and source.sha256.startswith("sha256:")


def test_nifty50_tri_keeps_the_net_column(tmp_path):
    rows = ['"NIFTY 50","31 Dec 2021","24908.71","22763.01"']
    path = write(
        tmp_path, "NIFTY 50_Historical_TR_01012021to31122021.csv", TRI_NET + rows[0] + "\n"
    )
    spec, clean, _, _ = load_file(path)
    assert (
        spec.slug == "nifty50-tri"
        and clean[0]["tri"] == 24908.71
        and clean[0]["net_tri"] == 22763.01
    )


def test_price_file_and_ohlc_check(tmp_path):
    rows = [
        '"NIFTY 50","31 Dec 2021","17244.50","17400.80","17238.50","17354.05"',
        '"NIFTY 50","30 Dec 2021","17201.45","17100.00","17146.35","17203.95"',
    ]  # high below low
    path = write(
        tmp_path, "NIFTY 50_Historical_PR_01012021to31122021.csv", PRICE + "\n".join(rows) + "\n"
    )
    spec, clean, bad, _ = load_file(path)
    assert spec.slug == "nifty50-price" and len(clean) == 1
    assert [b["reason"] for b in bad] == ["ohlc_inconsistent"]


def test_vix_bom_header_spaces_and_defect_row_quarantined(tmp_path):
    rows = [
        "12-FEB-2021,0,0,0,23.045,0,23.05,NaN",
        "15-FEB-2021,22.0425,22.39,20.8225,21.475,22.0425,-0.57,-2.57",
    ]
    path = write(
        tmp_path, "hist_india_vix_-01-01-2021-to-31-12-2021.csv", VIX + "\n".join(rows) + "\n"
    )
    spec, clean, bad, _ = load_file(path)
    assert spec.slug == "india-vix"
    assert [c["date"] for c in clean] == [date(2021, 2, 15)]
    assert clean[0]["close"] == 21.475 and "prev_close" not in clean[0]
    assert bad[0]["reason"] == "non_positive_value" and bad[0]["date"] == date(2021, 2, 12)
    assert bad[0]["close"] == 23.045  # kept as read, never repaired or filled


@pytest.mark.parametrize(
    "name,text,message",
    [
        (
            "NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv",
            '"A","Date","X"\n"a","31 Dec 2021","1"\n',
            "unexpected header",
        ),
        (
            "NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv",
            TRI + '"OTHER","31 Dec 2021","1"\n',
            "index name",
        ),
        (
            "NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv",
            TRI + '"NIFTY200 MOMENTUM 30","31 Dec 2022","1"\n',
            "outside the file's range",
        ),
        (
            "NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv",
            TRI + '"NIFTY200 MOMENTUM 30","soon","1"\n',
            "unreadable date",
        ),
        ("NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv", TRI, "no data rows"),
        (
            "NIFTY200 MOMENTUM 30_Historical_TR_01012021to31122021.csv",
            TRI + '"NIFTY200 MOMENTUM 30","31 Dec 2021"\n',
            "cells",
        ),
        ("random.csv", TRI, "not a recognised"),
    ],
)
def test_structural_problems_raise(tmp_path, name, text, message):
    with pytest.raises(IndexFileError, match=message):
        load_file(write(tmp_path, name, text))


def test_unparsable_and_negative_numbers_are_quarantined(tmp_path):
    rows = [
        '"NIFTY200 MOMENTUM 30","31 Dec 2021","abc"',
        '"NIFTY200 MOMENTUM 30","30 Dec 2021","-5"',
        '"NIFTY200 MOMENTUM 30","29 Dec 2021","7"',
    ]
    _, clean, bad, _ = load_file(tri_file(tmp_path, rows=rows))
    assert len(clean) == 1 and sorted(b["reason"] for b in bad) == [
        "non_positive_value",
        "unparsable_number",
    ]


def test_folder_groups_series_and_ignores_other_files(tmp_path):
    tri_file(tmp_path, "01012021", "31122021")
    tri_file(tmp_path, "01012022", "31122022", rows=['"NIFTY200 MOMENTUM 30","30 Dec 2022","120"'])
    (tmp_path / "notes.txt").write_text("ignore me")
    out = load_folder(tmp_path)
    assert list(out) == ["nifty200-momentum-30-tri"]
    clean, bad, report = out["nifty200-momentum-30-tri"]
    assert clean["date"].to_list() == sorted(clean["date"].to_list()) and clean.height == 3
    assert (
        report.rows_clean == 3
        and report.first_date == date(2021, 12, 30)
        and report.last_date == date(2022, 12, 30)
    )
    assert len(report.sources) == 2


def test_a_date_in_two_files_raises(tmp_path):
    tri_file(tmp_path, "01012021", "31122021")
    write(
        tmp_path,
        "NIFTY200 MOMENTUM 30_Historical_TR_01122021to31122021.csv",
        TRI + '"NIFTY200 MOMENTUM 30","31 Dec 2021","101.5"\n',
    )
    with pytest.raises(IndexFileError, match="more than once"):
        load_folder(tmp_path)


def test_loading_never_changes_a_source_file(tmp_path):
    path = tri_file(tmp_path)
    before = path.read_bytes(), os.stat(path).st_mtime_ns
    load_folder(tmp_path)
    assert (path.read_bytes(), os.stat(path).st_mtime_ns) == before


def test_store_roundtrip_unchanged_and_refusal(tmp_path):
    src, store = tmp_path / "src", tmp_path / "store"
    tri_file(src)
    clean, bad, report = load_folder(src)["nifty200-momentum-30-tri"]
    assert store_index_series(clean, bad, report, store) == "written"
    assert store_index_series(clean, bad, report, store) == "unchanged"
    assert read_index_series(store, "nifty200-momentum-30-tri").height == 2
    assert read_index_series(store, "nope").is_empty()
    json.loads((store / "index_daily/series=nifty200-momentum-30-tri/report.json").read_text())
    h1 = index_snapshot_hash(store)
    tri_file(src, rows=['"NIFTY200 MOMENTUM 30","31 Dec 2021","999"'])
    c2, b2, r2 = load_folder(src)["nifty200-momentum-30-tri"]
    with pytest.raises(StoreError, match="already stored"):
        store_index_series(c2, b2, r2, store)
    assert store_index_series(c2, b2, r2, store, replace=True) == "replaced"
    assert index_snapshot_hash(store) != h1


def test_cli_end_to_end(tmp_path, capsys):
    src, store = tmp_path / "src", tmp_path / "store"
    tri_file(src)
    rows = [
        "12-FEB-2021,0,0,0,23.045,0,23.05,NaN",
        "15-FEB-2021,22.0425,22.39,20.8225,21.475,22.0425,-0.57,-2.57",
    ]
    write(src, "hist_india_vix_-01-01-2021-to-31-12-2021.csv", VIX + "\n".join(rows) + "\n")
    assert main(["load-indices", str(src), "--store", str(store)]) == 0
    out = capsys.readouterr().out
    assert "india-vix written: 1 clean, 1 quarantined" in out
    assert "series with no files:" in out and "index snapshot hash: sha256:" in out
    assert main(["load-indices", str(src), "--store", str(store)]) == 0
    assert "unchanged" in capsys.readouterr().out
    assert main(["load-indices", str(tmp_path / "missing_dir"), "--store", str(store)]) == 2
    assert "not a folder" in capsys.readouterr().err


def test_series_list_is_complete():
    assert len(indices.SLUGS) == 7 and "india-vix" in indices.SLUGS
    assert isinstance(pl.DataFrame(), pl.DataFrame)
