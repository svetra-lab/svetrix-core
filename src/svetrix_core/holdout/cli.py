"""``svetrix-holdout``: plan, seal and verify the 2026 hold-out archive (ADR-015)."""

from __future__ import annotations

import argparse
from datetime import date
from pathlib import Path

from svetrix_core.holdout import registry
from svetrix_core.holdout.restore import RestoreError, discard, restore
from svetrix_core.holdout.seal import (
    DATASETS,
    HOLDOUT_END,
    HOLDOUT_START,
    SealError,
    plan_seal,
    seal,
    verify_archive,
)


def _inside_path(child: Path, parent: Path) -> bool:
    child, parent = child.resolve(), parent.resolve()
    return child == parent or parent in child.parents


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
    app = sub.add_parser(
        "approve",
        help="record the owner's written approval of one hold-out run (owner's word first)",
    )
    app.add_argument("--registry", required=True)
    for field in ("run-id", "config-hash", "code-commit", "snapshot-id", "owner-note"):
        app.add_argument(f"--{field}", required=True)
    amd = sub.add_parser("amend", help="allow one more restore of a run, with the reason")
    amd.add_argument("--registry", required=True)
    amd.add_argument("--run-id", required=True)
    amd.add_argument("--reason", required=True)
    reg = sub.add_parser("registry", help="check the registry chain and list its entries")
    reg.add_argument("--registry", required=True)
    res = sub.add_parser("restore", help="unpack the archive for an approved run")
    res.add_argument("manifest")
    res.add_argument("--registry", required=True)
    res.add_argument("--run-id", required=True)
    res.add_argument("--dest", required=True, help="parent folder, outside the working store")
    res.add_argument("--store", action="append", default=[], help="a working store to stay out of")
    dis = sub.add_parser("discard", help="remove a restored folder after the run")
    dis.add_argument("folder")
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            count = verify_archive(Path(args.manifest))
            print(f"archive verified: {count} files match the manifest")
            return 0
        if args.command == "approve":
            entry = registry.approve_run(
                Path(args.registry).expanduser(),
                run_id=args.run_id,
                config_hash=args.config_hash,
                code_commit=args.code_commit,
                data_snapshot_id=args.snapshot_id,
                owner_note=args.owner_note,
            )
            print(f"approved run {args.run_id} as registry entry {entry.seq}")
            return 0
        if args.command == "amend":
            entry = registry.amend(
                Path(args.registry).expanduser(), run_id=args.run_id, reason=args.reason
            )
            print(f"amended run {args.run_id} as registry entry {entry.seq}")
            return 0
        if args.command == "registry":
            entries = registry.read(Path(args.registry).expanduser())
            print(f"registry chain intact: {len(entries)} entries")
            for e in entries:
                print(f"  {e.seq} {e.ts} {e.kind} {e.data.get('run_id', '')}")
            return 0
        if args.command == "restore":
            for store in args.store:
                if _inside_path(Path(args.dest).expanduser(), Path(store).expanduser()):
                    raise RestoreError(f"--dest is inside the working store {store}")
            where = restore(
                Path(args.manifest),
                Path(args.registry).expanduser(),
                args.run_id,
                Path(args.dest).expanduser(),
            )
            print(f"restored into {where}; remove it after the run with: discard {where}")
            return 0
        if args.command == "discard":
            discard(Path(args.folder).expanduser())
            print("restored folder removed")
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
    except (SealError, RestoreError, registry.RegistryError) as exc:
        print(f"error: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
