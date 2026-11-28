from svetrix_core.data.cli import main
from tests.data.conftest import make_zip


def test_cli_loads_and_reports(tmp_path, good_rows, capsys):
    src = tmp_path / "src"
    src.mkdir()
    make_zip(src, "20260105", good_rows)
    make_zip(src, "20260109", [r | {"TradDt": "2026-01-09"} for r in good_rows])
    assert main(["load-bhavcopy", str(src), "--store", str(tmp_path / "store")]) == 0
    out = capsys.readouterr().out
    assert "2026-01-05 written" in out and "2026-01-09 written" in out
    assert "2026-01-06" in out and "may be holidays" in out and "snapshot hash: sha256:" in out
    assert main(["load-bhavcopy", str(src), "--store", str(tmp_path / "store")]) == 0
    assert "unchanged" in capsys.readouterr().out


def test_cli_with_no_files_fails(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main(["load-bhavcopy", str(tmp_path / "empty"), "--store", str(tmp_path / "s")]) == 2


def test_cli_refuses_a_store_inside_a_git_repository(tmp_path, good_rows, monkeypatch, capsys):
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    src = tmp_path.parent / (tmp_path.name + "_src")
    src.mkdir()
    make_zip(src, "20260105", good_rows)
    assert main(["load-bhavcopy", str(src), "--store", str(tmp_path / "store")]) == 2
    assert "outside the git repository" in capsys.readouterr().err


def test_lot_sizes_command(tmp_path, good_rows, capsys):
    src = tmp_path / "src"
    src.mkdir()
    make_zip(src, "20260105", good_rows)
    store = str(tmp_path / "store")
    assert main(["load-bhavcopy", str(src), "--store", store]) == 0
    capsys.readouterr()
    assert main(["lot-sizes", "--store", store]) == 0
    assert "lot size 65: 2026-01-05 to 2026-01-05" in capsys.readouterr().out
    assert main(["lot-sizes", "--store", store, "--symbol", "NOSUCH"]) == 2
