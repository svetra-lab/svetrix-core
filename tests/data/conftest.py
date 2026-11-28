"""Synthetic bhavcopy builders. No real exchange data is used or committed."""

import csv
import io
import zipfile
from pathlib import Path

import pytest

HEADER = [
    "TradDt", "BizDt", "Sgmt", "Src", "FinInstrmTp", "FinInstrmId", "ISIN", "TckrSymb",
    "SctySrs", "XpryDt", "FininstrmActlXpryDt", "StrkPric", "OptnTp", "FinInstrmNm",
    "OpnPric", "HghPric", "LwPric", "ClsPric", "LastPric", "PrvsClsgPric", "UndrlygPric",
    "SttlmPric", "OpnIntrst", "ChngInOpnIntrst", "TtlTradgVol", "TtlTrfVal",
    "TtlNbOfTxsExctd", "SsnId", "NewBrdLotQty", "Rmks", "Rsvd1", "Rsvd2", "Rsvd3", "Rsvd4",
]  # fmt: skip


def row(**over):
    base = {
        "TradDt": "2026-01-05", "BizDt": "2026-01-05", "Sgmt": "FO", "Src": "NSE",
        "FinInstrmTp": "IDO", "FinInstrmId": "1", "ISIN": "", "TckrSymb": "NIFTY",
        "SctySrs": "", "XpryDt": "2026-01-13", "FininstrmActlXpryDt": "2026-01-13",
        "StrkPric": "25000.00", "OptnTp": "CE", "FinInstrmNm": "NIFTY26JAN25000CE",
        "OpnPric": "100.00", "HghPric": "120.00", "LwPric": "90.00", "ClsPric": "110.00",
        "LastPric": "110.00", "PrvsClsgPric": "95.00", "UndrlygPric": "25010.00",
        "SttlmPric": "110.00", "OpnIntrst": "1000", "ChngInOpnIntrst": "10",
        "TtlTradgVol": "50", "TtlTrfVal": "357500.00", "TtlNbOfTxsExctd": "9", "SsnId": "F1",
        "NewBrdLotQty": "65", "Rmks": "", "Rsvd1": "", "Rsvd2": "", "Rsvd3": "", "Rsvd4": "",
    }  # fmt: skip
    base.update(over)
    return base


def make_zip(folder: Path, day: str, rows: list[dict], header=HEADER, inner_count=1) -> Path:
    name = f"BhavCopy_NSE_FO_0_0_0_{day}_F_0000.csv"
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=header, extrasaction="ignore")
    writer.writeheader()
    writer.writerows(rows)
    path = folder / f"{name}.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(name, buf.getvalue())
        for extra in range(inner_count - 1):
            z.writestr(f"extra{extra}.csv", "a\n1\n")
    return path


@pytest.fixture
def good_rows():
    return [
        row(FinInstrmId="1"),
        row(FinInstrmId="2", OptnTp="PE", FinInstrmNm="NIFTY26JAN25000PE"),
        row(
            FinInstrmId="3",
            TtlTradgVol="0",
            HghPric="0.00",
            LwPric="0.00",
            OpnPric="0.00",
            TtlTrfVal="0.00",
        ),  # fmt: skip
        row(
            FinInstrmId="4", FinInstrmTp="IDF", StrkPric="", OptnTp="", FinInstrmNm="NIFTY26JANFUT"
        ),  # fmt: skip
    ]
