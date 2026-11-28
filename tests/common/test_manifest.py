import json
import subprocess
from datetime import UTC, datetime, timedelta

import pytest

from svetrix_core.common.environment import capture_environment, git_state
from svetrix_core.common.errors import ManifestError
from svetrix_core.common.hashing import hash_config
from svetrix_core.common.manifest import RunManifest, compute_result_hash, new_run_id

T0 = datetime(2026, 11, 28, 10, 0, 0, tzinfo=UTC)


def make(**overrides):
    base = dict(
        run_id="R-20261128T100000Z-a1b2c3",
        hypothesis_id="H-001",
        git_sha="a" * 40,
        dirty=False,
        config_hash=hash_config({"x": 1}),
        data_snapshot_hash=hash_config({"data": 1}),
        seed=7,
        cost_model_version="none",
        started_at=T0,
        finished_at=T0 + timedelta(seconds=5),
        trade_count=3,
        metrics={"mean": 0.5, "n": 3},
        trial_counter=1,
        environment=capture_environment(),
    )
    base.update(overrides)
    return RunManifest.create(**base)


def test_roundtrip_through_json():
    m = make()
    assert RunManifest.from_json(m.to_json()) == m


def test_json_is_deterministic_for_same_inputs():
    assert make().to_json() == make().to_json()


def test_roundtrip_through_file(tmp_path):
    m = make()
    path = tmp_path / "manifest.json"
    m.write(path)
    assert RunManifest.read(path) == m


def test_result_hash_ignores_time_and_run_id():
    a = make()
    b = make(
        run_id="R-20261129T100000Z-ffffff",
        started_at=T0 + timedelta(days=1),
        finished_at=T0 + timedelta(days=1, seconds=9),
    )
    assert a.result_hash == b.result_hash


def test_result_hash_changes_with_metrics():
    assert make().result_hash != make(metrics={"mean": 0.6, "n": 3}).result_hash


def test_tampered_metrics_are_detected():
    raw = json.loads(make().to_json())
    raw["metrics"]["mean"] = 9.9
    with pytest.raises(ManifestError, match="result_hash"):
        RunManifest.from_json(json.dumps(raw))


def test_missing_field_is_rejected():
    raw = json.loads(make().to_json())
    del raw["seed"]
    with pytest.raises(ManifestError, match="missing"):
        RunManifest.from_json(json.dumps(raw))


def test_unknown_field_is_rejected():
    raw = json.loads(make().to_json())
    raw["surprise"] = 1
    with pytest.raises(ManifestError, match="unknown"):
        RunManifest.from_json(json.dumps(raw))


@pytest.mark.parametrize(
    "overrides",
    [
        {"git_sha": "xyz"},
        {"run_id": "bad"},
        {"hypothesis_id": ""},
        {"trial_counter": 0},
        {"trade_count": -1},
        {"seed": True},
        {"cost_model_version": ""},
        {"metrics": {"nested": {"a": 1}}},
        {"finished_at": T0 - timedelta(seconds=1)},
        {"started_at": datetime(2026, 11, 28, 10, 0, 0)},
    ],
)
def test_invalid_values_are_rejected(overrides):
    with pytest.raises(ManifestError):
        make(**overrides)


def test_non_finite_metric_is_rejected():
    with pytest.raises(Exception):  # noqa: B017 - HashingError or ManifestError, both fail closed
        make(metrics={"x": float("nan")})


def test_result_hash_function_matches_manifest():
    m = make()
    assert m.result_hash == compute_result_hash(m.metrics, m.trade_count)


def test_new_run_id_has_expected_shape():
    rid = new_run_id(T0)
    assert rid.startswith("R-20261128T100000Z-")
    assert len(rid) == len("R-20261128T100000Z-a1b2c3")
    assert new_run_id(T0) != rid


def _git(repo, *args):
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "PATH": "/usr/bin:/bin:/opt/homebrew/bin",
            "HOME": str(repo),
        },
    )


def test_git_state_reports_sha_and_dirty(tmp_path):
    _git(tmp_path, "init", "-q")
    (tmp_path / "f.txt").write_text("1")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "x")
    sha, dirty = git_state(tmp_path)
    assert len(sha) == 40 and dirty is False
    (tmp_path / "f.txt").write_text("2")
    assert git_state(tmp_path)[1] is True


def test_git_state_fails_closed_outside_a_repo(tmp_path):
    with pytest.raises(ManifestError):
        git_state(tmp_path)
