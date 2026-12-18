#!/usr/bin/env python3
"""Safe Fenestra card deployment tool with automatic backup and SHA-256 verification.

Never defaults to a physical card drive letter. Pass --card explicitly.
Strictly preserves protected files inside FENESTRA (GATE.CFG, S_236BBD.*,
B_236BBD.FLG) and all files outside FENESTRA. Never flashes or writes NVM.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

PROTECTED_PATTERNS = (
    "GATE.CFG",
    "S_236BBD.*",
    "B_236BBD.FLG",
)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def is_protected(relative_path: Path | str) -> bool:
    """Return True if a path inside FENESTRA must never be overwritten or deleted."""
    name = Path(relative_path).name.upper()
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in PROTECTED_PATTERNS)


def _matches_only(relative_posix: str, only_patterns: tuple[str, ...]) -> bool:
    if not only_patterns:
        return True
    rel_lower = relative_posix.lower()
    name_lower = Path(relative_posix).name.lower()
    for pattern in only_patterns:
        pat = pattern.strip().replace("\\", "/").lower()
        if not pat:
            continue
        if "/" in pat:
            if fnmatch.fnmatchcase(rel_lower, pat):
                return True
        else:
            if fnmatch.fnmatchcase(name_lower, pat) or fnmatch.fnmatchcase(rel_lower, pat):
                return True
    return False


def _resolve_src_root(src: Path) -> Path:
    nested = src / "FENESTRA"
    if nested.is_dir():
        return nested
    return src


def _snapshot_tree(root: Path) -> dict[str, dict]:
    records: dict[str, dict] = {}
    if not root.exists():
        return records
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.is_symlink():
            continue
        rel = path.relative_to(root).as_posix()
        records[rel] = {
            "bytes": int(path.stat().st_size),
            "sha256": sha256_file(path),
        }
    return records


def _snapshot_card_root_files(card: Path) -> dict[str, dict]:
    records: dict[str, dict] = {}
    for entry in sorted(card.iterdir()):
        if entry.name.upper() == "FENESTRA":
            continue
        if entry.is_file() and not entry.is_symlink():
            records[entry.name] = {
                "bytes": int(entry.stat().st_size),
                "sha256": sha256_file(entry),
            }
    return records


def _atomic_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".fenestra-tmp-", dir=str(dst.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_stream, src.open("rb") as in_stream:
            shutil.copyfileobj(in_stream, out_stream, length=1024 * 1024)
            out_stream.flush()
            os.fsync(out_stream.fileno())
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _create_backup(fenestra_dir: Path, backup_dir: Path,
                   pre_snapshot: dict[str, dict]) -> tuple[Path, bool]:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = backup_dir / f"fenestra-backup-{stamp}-{os.getpid()}"
    counter = 0
    while target.exists():
        counter += 1
        target = backup_dir / f"fenestra-backup-{stamp}-{os.getpid()}-{counter}"
    target.mkdir(parents=False)
    for rel, meta in pre_snapshot.items():
        src_file = fenestra_dir / Path(rel)
        dst_file = target / Path(rel)
        dst_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dst_file)
        if sha256_file(dst_file) != meta["sha256"]:
            raise RuntimeError(f"backup SHA-256 mismatch for {rel}")
    manifest = {
        "created_utc": stamp,
        "source_dir_name": fenestra_dir.name,
        "files": pre_snapshot,
    }
    (target / "backup-manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return target, True


def deploy_to_card(
    card: Path,
    src: Path,
    *,
    backup_dir: Path | None = None,
    only: tuple[str, ...] = (),
    dry_run: bool = False,
) -> dict:
    """Safely deploy selected Fenestra artifacts into <card>/FENESTRA."""
    card = card.resolve()
    src = src.resolve()
    if not card.is_dir():
        raise FileNotFoundError(f"card directory does not exist: {card}")
    if not src.is_dir():
        raise FileNotFoundError(f"source directory does not exist: {src}")
    if not dry_run and backup_dir is None:
        raise ValueError("--backup-dir is required when not using --dry-run")

    src_root = _resolve_src_root(src)
    fenestra_dir = card / "FENESTRA"
    pre_fenestra = _snapshot_tree(fenestra_dir)
    pre_root_files = _snapshot_card_root_files(card)
    pre_protected = {
        rel: meta for rel, meta in pre_fenestra.items() if is_protected(rel)
    }

    planned_updates = []
    skipped_protected = []
    filtered_out = []

    for path in sorted(src_root.rglob("*")):
        if not path.is_file():
            continue
        if path.is_symlink():
            raise ValueError(f"refusing symlink in source directory: {path.name}")
        rel_path = path.relative_to(src_root)
        if ".." in rel_path.parts:
            raise ValueError(f"refusing path traversal in source: {rel_path}")
        rel = rel_path.as_posix()
        if is_protected(rel_path):
            skipped_protected.append(rel)
            continue
        if not _matches_only(rel, only):
            filtered_out.append(rel)
            continue
        src_hash = sha256_file(path)
        src_size = int(path.stat().st_size)
        previous = pre_fenestra.get(rel)
        planned_updates.append({
            "path": rel,
            "bytes": src_size,
            "sha256": src_hash,
            "previous_sha256": previous["sha256"] if previous else None,
            "action": "overwrite" if previous else "add",
        })

    planned_set = {entry["path"] for entry in planned_updates}
    preserved_fenestra = [
        rel for rel in sorted(pre_fenestra) if rel not in planned_set
    ]

    result = {
        "ok": True,
        "mode": "dry-run" if dry_run else "apply",
        "flash_write": False,
        "nvm_write": False,
        "firmware_write": False,
        "protected_patterns": list(PROTECTED_PATTERNS),
        "planned_updates": planned_updates,
        "skipped_protected": skipped_protected,
        "filtered_out": filtered_out,
        "preserved_fenestra_files": preserved_fenestra,
        "preserved_root_files": sorted(pre_root_files),
        "backup_created": False,
        "backup_path": None,
        "backup_verified": False,
        "updated_files": [],
        "deploy_verified": False,
        "protected_verified": False,
    }

    if dry_run:
        return result

    resolved_backup_dir = backup_dir.resolve()
    if resolved_backup_dir == card or card in resolved_backup_dir.parents:
        raise ValueError("--backup-dir must be outside --card")

    backup_path, backup_verified = _create_backup(
        fenestra_dir, resolved_backup_dir, pre_fenestra
    )
    result["backup_created"] = True
    result["backup_path"] = str(backup_path)
    result["backup_verified"] = backup_verified

    fenestra_dir.mkdir(parents=True, exist_ok=True)
    updated_files = []
    for entry in planned_updates:
        rel = entry["path"]
        if is_protected(rel):
            raise RuntimeError(f"internal guard refused protected path: {rel}")
        src_file = src_root / Path(rel)
        dst_file = fenestra_dir / Path(rel)
        _atomic_copy(src_file, dst_file)
        dst_hash = sha256_file(dst_file)
        if dst_hash != entry["sha256"]:
            raise RuntimeError(f"deployed SHA-256 mismatch for {rel}")
        updated_files.append({
            "path": rel,
            "bytes": entry["bytes"],
            "src_sha256": entry["sha256"],
            "dst_sha256": dst_hash,
            "verified": True,
        })

    post_fenestra = _snapshot_tree(fenestra_dir)
    post_root_files = _snapshot_card_root_files(card)

    for rel, meta in pre_protected.items():
        if post_fenestra.get(rel) != meta:
            raise RuntimeError(f"protected file changed after deploy: {rel}")
    for rel in preserved_fenestra:
        if post_fenestra.get(rel) != pre_fenestra[rel]:
            raise RuntimeError(f"preserved FENESTRA file changed after deploy: {rel}")
    for rel, meta in pre_root_files.items():
        if post_root_files.get(rel) != meta:
            raise RuntimeError(f"card root file changed after deploy: {rel}")

    result["updated_files"] = updated_files
    result["deploy_verified"] = True
    result["protected_verified"] = True
    return result


def _parse_only(values: list[str] | None) -> tuple[str, ...]:
    if not values:
        return ()
    items = []
    for value in values:
        for part in value.split(","):
            stripped = part.strip()
            if stripped:
                items.append(stripped)
    return tuple(items)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", type=Path, required=True,
                        help="explicit card root directory containing FENESTRA/")
    parser.add_argument("--src", type=Path, required=True,
                        help="source artifact directory (or dist root with FENESTRA/)")
    parser.add_argument("--backup-dir", type=Path,
                        help="directory outside --card where timestamped backup is created")
    parser.add_argument("--only", action="append",
                        help="glob or relative path filter (repeatable or comma-separated)")
    parser.add_argument("--dry-run", action="store_true",
                        help="plan and verify hashes without writing backup or card")
    parser.add_argument("--report", type=Path,
                        help="optional exclusive new JSON report output path")
    args = parser.parse_args(argv)

    if args.report is not None and (args.report.exists() or args.report.is_symlink()):
        parser.error("--report must not already exist")
    if not args.dry_run and args.backup_dir is None:
        parser.error("--backup-dir is required unless --dry-run is specified")

    try:
        report = deploy_to_card(
            args.card,
            args.src,
            backup_dir=args.backup_dir,
            only=_parse_only(args.only),
            dry_run=args.dry_run,
        )
        exit_code = 0
    except Exception as error:
        report = {
            "ok": False,
            "mode": "dry-run" if args.dry_run else "apply",
            "flash_write": False,
            "nvm_write": False,
            "firmware_write": False,
            "error": {
                "type": type(error).__name__,
                "message": str(error),
            },
        }
        exit_code = 2

    payload = json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    if args.report is not None:
        with args.report.open("xb") as stream:
            stream.write(payload.encode("utf-8"))
    print(payload, end="")
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
