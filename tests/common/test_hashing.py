import pytest

from svetrix_core.common.errors import HashingError
from svetrix_core.common.hashing import (
    canonical_json,
    hash_config,
    hash_file,
    hash_snapshot,
    sha256_bytes,
)


def test_sha256_known_answer():
    # SHA-256 of the empty string.
    expected = "sha256:e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    assert sha256_bytes(b"") == expected


def test_config_hash_ignores_key_order():
    assert hash_config({"a": 1, "b": [1, 2]}) == hash_config({"b": [1, 2], "a": 1})


def test_config_hash_changes_with_value():
    assert hash_config({"a": 1}) != hash_config({"a": 2})


@pytest.mark.parametrize("bad", [float("nan"), float("inf")])
def test_canonical_json_rejects_non_finite(bad):
    with pytest.raises(HashingError):
        canonical_json({"x": bad})


def test_canonical_json_rejects_unserialisable():
    with pytest.raises(HashingError):
        canonical_json({"x": object()})


def test_hash_file_matches_bytes(tmp_path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"hello")
    assert hash_file(f) == sha256_bytes(b"hello")


def test_hash_file_refuses_symlink(tmp_path):
    target = tmp_path / "t.txt"
    target.write_bytes(b"x")
    link = tmp_path / "l.txt"
    link.symlink_to(target)
    with pytest.raises(HashingError):
        hash_file(link)


def _make(tmp_path, files):
    for rel, data in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return tmp_path


def test_snapshot_is_stable_and_order_independent(tmp_path):
    a = _make(tmp_path / "a", {"x/1.bin": b"1", "y.bin": b"2"})
    b = _make(tmp_path / "b", {"y.bin": b"2", "x/1.bin": b"1"})
    assert hash_snapshot(a) == hash_snapshot(b)


def test_snapshot_changes_when_content_changes(tmp_path):
    a = _make(tmp_path / "a", {"x.bin": b"1"})
    before = hash_snapshot(a)
    (a / "x.bin").write_bytes(b"2")
    assert hash_snapshot(a) != before


def test_snapshot_changes_when_file_renamed(tmp_path):
    a = _make(tmp_path / "a", {"x.bin": b"1"})
    before = hash_snapshot(a)
    (a / "x.bin").rename(a / "z.bin")
    assert hash_snapshot(a) != before


def test_snapshot_refuses_symlink_inside(tmp_path):
    a = _make(tmp_path / "a", {"x.bin": b"1"})
    (a / "link.bin").symlink_to(a / "x.bin")
    with pytest.raises(HashingError):
        hash_snapshot(a)


def test_snapshot_requires_a_directory(tmp_path):
    with pytest.raises(HashingError):
        hash_snapshot(tmp_path / "missing")


def test_empty_snapshot_is_hash_of_empty_input(tmp_path):
    empty = tmp_path / "e"
    empty.mkdir()
    assert hash_snapshot(empty) == sha256_bytes(b"")
