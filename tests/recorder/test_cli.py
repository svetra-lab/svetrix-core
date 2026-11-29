import polars as pl

from svetrix_core.marketdata.groww.credentials import CredentialError
from svetrix_core.recorder.cli import main
from tests.recorder.test_recorder import Clock, FakeProvider


def factory(_credentials):
    return FakeProvider(Clock())


def test_once_records_a_round_and_prints_a_summary(tmp_path, capsys):
    store = tmp_path / "store"
    assert main(["run", "--store", str(store), "--once", "--expiries", "1"], factory) == 0
    out = capsys.readouterr().out
    assert "chain: 1 recorded, 0 failed" in out and "provider state: ok" in out
    assert len(list((store / "chain").rglob("*.parquet"))) == 1
    assert pl.read_parquet(next((store / "depth").rglob("*.parquet"))).height > 0


def test_a_store_inside_a_git_repository_is_refused(tmp_path, capsys):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    assert main(["run", "--store", str(tmp_path / "repo" / "d"), "--once"], factory) == 2
    assert "inside the git repository" in capsys.readouterr().err


def test_missing_credentials_are_reported_not_traced(tmp_path, capsys):
    def no_creds(_):
        raise CredentialError("credential folder not found: /x")

    assert main(["run", "--store", str(tmp_path / "s"), "--once"], no_creds) == 2
    assert "credential folder not found" in capsys.readouterr().err


def test_exit_code_is_one_when_nothing_was_recorded(tmp_path):
    from svetrix_core.marketdata.providers import ProviderUnavailable

    class Down(FakeProvider):
        def get_expiries(self, *a, **k):
            raise ProviderUnavailable("down")

    assert main(["run", "--store", str(tmp_path / "s"), "--once"], lambda _: Down(Clock())) == 1


def test_compact_command_merges_a_past_day(tmp_path, capsys):

    from tests.recorder.test_compact import DAY, fill, parts

    store = tmp_path / "store"
    fill(store, n=3)
    assert parts(store)
    assert main(["compact", "--store", str(store), "--date", DAY.isoformat()]) == 0
    assert "compacted" in capsys.readouterr().out and parts(store) == []


def test_compact_without_a_date_handles_every_finished_day(tmp_path, capsys):
    from tests.recorder.test_compact import fill, parts

    store = tmp_path / "store"
    fill(store, n=2)
    assert main(["compact", "--store", str(store)]) == 0
    assert parts(store) == []


def test_a_bad_heartbeat_file_is_reported(tmp_path, capsys):
    hb = tmp_path / "hb"
    hb.write_text("https://x.example/y")
    hb.chmod(0o644)
    assert main(["run", "--store", str(tmp_path / "s"), "--heartbeat-file", str(hb)], factory) == 2
    assert "readable by other users" in capsys.readouterr().err
