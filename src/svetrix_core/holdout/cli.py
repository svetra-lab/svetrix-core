"""``svetrix-holdout``: plan, seal and verify the 2026 hold-out archive (ADR-015)."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from svetrix_core.holdout.seal import (
    DATASETS,
    HOLDOUT_END,
    HOLDOUT_START,
    SealError,
    plan_seal,
    seal,
    verify_archive,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="svetrix-holdout", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("plan", "list what would be sealed; reads no file and changes nothing"),
        ("seal", "pack and verify the archive; add --delete-originals to remove the originals"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument(
            "--root", required=True, help="the working store, e.g. ~/svetrix-data/recorded"
        )
        p.add_argument("--from", dest="start", default=HOLDOUT_START.isoformat())
        p.add_argument("--to", dest="end", default=HOLDOUT_END.isoformat())
        p.add_argument("--datasets", nargs="+", default=list(DATASETS))
        if name == "seal":
            p.add_argument("--archive-dir", required=True, help="outside the working store")
            p.add_argument("--delete-originals", action="store_true")
    ver = sub.add_parser("verify", help="check an archive against its manifest")
    ver.add_argument("manifest")
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            count = verify_archive(Path(args.manifest))
            print(f"archive verified: {count} files match the manifest")
            return 0
        plan = plan_seal(
            Path(args.root).expanduser(),
            date.fromisoformat(args.start),
            date.fromisoformat(args.end),
            tuple(args.datasets),
        )
        if args.command == "plan":
            print(f"{len(plan.files)} files, {plan.bytes:,} bytes, {plan.start} to {plan.end}")
            for name, (n, size) in plan.by_dataset().items():
                print(f"  {name}: {n} files, {size:,} bytes")
            return 0
        result = seal(
            plan, Path(args.archive_dir).expanduser(), delete_originals=args.delete_originals
        )
        print(f"sealed {result.files} files into {result.archive}")
        print(f"archive sha256 {result.archive_sha256}")
        print(f"originals deleted: {result.deleted}")
        return 0
    except SealError as exc:
        print(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
