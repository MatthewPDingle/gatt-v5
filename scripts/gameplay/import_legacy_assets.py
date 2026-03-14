#!/usr/bin/env python3
"""Copy the recommended legacy gameplay assets into the v5 runtime paths."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_LEGACY_ROOT = Path("/home/therealpananon/capture-the-flag")
DEFAULT_MANIFEST = ROOT / "docs/gameplay/capture-the-flag-asset-manifest.json"


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-root", type=Path, default=DEFAULT_LEGACY_ROOT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    parser.add_argument("--output-root", type=Path, default=ROOT)
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args(argv)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def recommended_assets(manifest: dict) -> list[dict]:
    files = manifest.get("files", [])
    return [
      asset
      for asset in files
      if asset.get("decision") == "import" and asset.get("suggested_v5_path")
    ]


def ensure_assets(assets: list[dict], legacy_root: Path, output_root: Path, dry_run: bool) -> None:
    for asset in assets:
        source = legacy_root / asset["source_path"]
        target = output_root / asset["suggested_v5_path"]
        if not source.is_file():
            raise FileNotFoundError(f"missing source asset: {source}")

        source_hash = sha256_file(source)
        expected_hash = asset.get("sha256")
        if expected_hash and source_hash != expected_hash:
            raise RuntimeError(
                f"hash mismatch for {asset['source_path']}: expected {expected_hash}, found {source_hash}"
            )

        print(f"{source} -> {target}")
        if dry_run:
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)

        copied_hash = sha256_file(target)
        if copied_hash != source_hash:
            raise RuntimeError(f"copy verification failed for {target}")


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    manifest = load_manifest(args.manifest)
    assets = recommended_assets(manifest)
    ensure_assets(
        assets=assets,
        legacy_root=args.legacy_root.resolve(),
        output_root=args.output_root.resolve(),
        dry_run=args.dry_run,
    )
    print(f"imported {len(assets)} assets")
    return 0


if __name__ == "__main__":
    sys.exit(main())
