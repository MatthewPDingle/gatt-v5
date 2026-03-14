#!/usr/bin/env python3
"""Generate a stable inventory of reusable assets from capture-the-flag."""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path

DEFAULT_LEGACY_ROOT = Path("/home/therealpananon/capture-the-flag")
DEFAULT_OUTPUT = Path("docs/gameplay/capture-the-flag-asset-manifest.json")

MAP_WIDTH = 200
MAP_HEIGHT = 100
MAP_TILE_COUNT = MAP_WIDTH * MAP_HEIGHT
PAIR_EXPANSION_TABLE = [
    74, 69, 50, 70, 74, 94, 75, 95, 32, 52,
    33, 53, 22, 46, 27, 46, 28, 46, 56, 37,
    36, 87, 49, 94, 50, 95, 49, 69, 75, 70,
    51, 71, 48, 68, 57, 59, 79, 77, 80, 46,
]
HEAVY_CODES = {35, 36, 37, 47, 49, 50, 55, 56, 69, 70, 74, 75, 87, 94, 95}
MEDIUM_CODES = {
    29, 30, 32, 33, 34, 48, 51, 52, 53, 54, 57, 58, 59,
    68, 71, 73, 76, 77, 78, 79, 89, 90, 92, 93, 96, 98, 99,
}

FILE_DECISIONS = {
    "CAPFLAG.BIN": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Keep the original archive as provenance for later extraction work; do not ship it as a runtime asset.",
    },
    "CAPFLAG.ICO": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Low-value Windows shell icon. It does not help the browser-first v5 game loop.",
    },
    "WOODRDS1.MAP": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/maps/woodrds1.map",
        "why": "Primary tactical map. It contributes unique dense-forest tile families and is the best first showcase board.",
    },
    "MERCED2.MAP": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/maps/merced2.map",
        "why": "High-variety lighter-terrain map. It contributes the most unique raw codes of any single board.",
    },
    "HW2.MAP": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/maps/hw2.map",
        "why": "Needed to close the remaining raw-code gaps. The three-map subset reaches full shareware tile-code coverage.",
    },
    "BARREN4.MAP": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Useful later for scenario variety, but redundant for the first import pass because it contributes no unique raw codes beyond the other three maps.",
    },
    "fixtures/extracted/CAPTURE_.PCX": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Raw archive extraction. Preserve for provenance, but prefer browser-native PNG derivatives in v5.",
    },
    "fixtures/extracted/TITLE___.PCX": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Raw archive extraction. Preserve for provenance, but prefer browser-native PNG derivatives in v5.",
    },
    "fixtures/extracted/CAPTURE_.GFT": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Legacy GEM font data is promising, but v5 does not yet have a browser renderer for it.",
    },
    "fixtures/extracted/CAPTURE_.FLD": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Field payload semantics are still unresolved upstream, so importing it now would add dead weight.",
    },
    "fixtures/rendered/capture.png": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Useful visual reference, but capture-alpha.png is the better direct runtime atlas.",
    },
    "fixtures/rendered/title.png": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Rendered title art reference. Prefer the Godot-ready title PNG for the actual import target.",
    },
    "src/CaptureTheFlag.Godot/Assets/Original/capture.png": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Keeps the full board art intact for inspection, but the alpha atlas is the runtime-ready choice.",
    },
    "src/CaptureTheFlag.Godot/Assets/Original/capture-alpha.png": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/art/capture-alpha.png",
        "why": "Best browser-ready gameplay atlas. It already exposes terrain, unit, and flag art with transparent palette entries.",
    },
    "src/CaptureTheFlag.Godot/Assets/Original/title.png": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/ui/title.png",
        "why": "High-value shell art for splash and menu presentation.",
    },
    "src/CaptureTheFlag.Godot/Assets/Original/title-banner.png": {
        "decision": "import",
        "suggested_v5_path": "assets/legacy/ui/title-banner.png",
        "why": "Convenience crop for headers and attract-mode UI. Saves a re-crop step in the fresh browser shell.",
    },
}

ARCHIVE_ENTRY_DECISIONS = {
    "CAPTURE .PCX": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Canonical art provenance inside CAPFLAG.BIN, but not the format v5 should consume directly in the browser.",
    },
    "TITLE   .PCX": {
        "decision": "reference_only",
        "suggested_v5_path": None,
        "why": "Canonical title provenance inside CAPFLAG.BIN, but not the runtime format for v5.",
    },
    "CAPTURE .GFT": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Potential future UI font source. Defer until a browser-side GEM font path exists.",
    },
    "CAPTURE .FLD": {
        "decision": "defer",
        "suggested_v5_path": None,
        "why": "Still-unmapped legacy field data. Track it, but do not import it into v5 yet.",
    },
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--legacy-root", type=Path, default=DEFAULT_LEGACY_ROOT)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()

    legacy_root = args.legacy_root.resolve()
    manifest = build_manifest(legacy_root)

    output_path = args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(manifest, indent=2, sort_keys=False) + "\n", encoding="utf-8")
    return 0


def build_manifest(legacy_root: Path) -> dict:
    archive_path = legacy_root / "CAPFLAG.BIN"
    archive_entries = read_archive_entries(archive_path)

    file_assets = [
        build_file_asset(legacy_root, Path("CAPFLAG.BIN")),
        build_file_asset(legacy_root, Path("CAPFLAG.ICO")),
        build_map_asset(legacy_root, Path("WOODRDS1.MAP")),
        build_map_asset(legacy_root, Path("MERCED2.MAP")),
        build_map_asset(legacy_root, Path("HW2.MAP")),
        build_map_asset(legacy_root, Path("BARREN4.MAP")),
        build_file_asset(legacy_root, Path("fixtures/extracted/CAPTURE_.PCX")),
        build_file_asset(legacy_root, Path("fixtures/extracted/TITLE___.PCX")),
        build_file_asset(legacy_root, Path("fixtures/extracted/CAPTURE_.GFT")),
        build_file_asset(legacy_root, Path("fixtures/extracted/CAPTURE_.FLD")),
        build_file_asset(legacy_root, Path("fixtures/rendered/capture.png")),
        build_file_asset(legacy_root, Path("fixtures/rendered/title.png")),
        build_file_asset(legacy_root, Path("src/CaptureTheFlag.Godot/Assets/Original/capture.png")),
        build_file_asset(legacy_root, Path("src/CaptureTheFlag.Godot/Assets/Original/capture-alpha.png")),
        build_file_asset(legacy_root, Path("src/CaptureTheFlag.Godot/Assets/Original/title.png")),
        build_file_asset(legacy_root, Path("src/CaptureTheFlag.Godot/Assets/Original/title-banner.png")),
    ]

    map_assets = [asset for asset in file_assets if asset["kind"] == "map"]
    enrich_map_coverage(map_assets)

    selected_maps = [asset for asset in map_assets if asset["decision"] == "import"]
    selected_map_codes = sorted(
        {
            raw_code
            for asset in selected_maps
            for raw_code in asset["map_stats"]["unique_raw_codes"]
        }
    )
    all_map_codes = sorted(
        {
            raw_code
            for asset in map_assets
            for raw_code in asset["map_stats"]["unique_raw_codes"]
        }
    )

    archive_assets = [build_archive_entry_asset(entry) for entry in archive_entries]
    selected_asset_ids = [asset["id"] for asset in file_assets if asset["decision"] == "import"]

    return {
        "manifest_version": 1,
        "legacy_root": str(legacy_root),
        "selection_summary": {
            "assumptions": [
                "Prefer browser-native PNG art and exact legacy .MAP files over DOS-native PCX, GFT, and FLD payloads for the first v5 import pass.",
                "Minimize redundant imports while preserving complete terrain-code coverage for the playable shareware map subset.",
                "Treat CAPFLAG.BIN and raw extractions as provenance/reference material unless the fresh browser implementation proves it needs them directly.",
            ],
            "recommended_subset_asset_ids": selected_asset_ids,
            "selected_map_coverage": {
                "selected_map_asset_ids": [asset["id"] for asset in selected_maps],
                "selected_unique_raw_code_count": len(selected_map_codes),
                "all_shareware_unique_raw_code_count": len(all_map_codes),
                "coverage_percent": round((len(selected_map_codes) / len(all_map_codes)) * 100, 1),
            },
        },
        "catalog_counts": {
            "archive_entries": len(archive_assets),
            "file_assets": len(file_assets),
            "import_recommended": len(selected_asset_ids),
            "reference_only": sum(1 for asset in file_assets if asset["decision"] == "reference_only") + sum(1 for asset in archive_assets if asset["decision"] == "reference_only"),
            "deferred": sum(1 for asset in file_assets if asset["decision"] == "defer") + sum(1 for asset in archive_assets if asset["decision"] == "defer"),
        },
        "archive_entries": archive_assets,
        "files": file_assets,
    }


def build_file_asset(legacy_root: Path, relative_path: Path) -> dict:
    path = legacy_root / relative_path
    rel = relative_path.as_posix()
    config = FILE_DECISIONS[rel]

    asset = {
        "id": asset_id_for_path(rel),
        "source_path": rel,
        "kind": classify_file_kind(path),
        "format": path.suffix.upper().lstrip("."),
        "size_bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "decision": config["decision"],
        "suggested_v5_path": config["suggested_v5_path"],
        "why": config["why"],
    }

    if path.suffix.upper() == ".PNG":
        asset["image"] = png_metadata(path)
    elif path.suffix.upper() == ".PCX":
        asset["image"] = pcx_metadata(path.read_bytes())
    elif path.suffix.upper() == ".GFT":
        asset["font"] = gft_metadata(path.read_bytes())
    elif path.suffix.upper() == ".ICO":
        asset["icon"] = ico_metadata(path.read_bytes())
    elif path.suffix.upper() == ".BIN":
        asset["archive"] = {"entry_count": len(read_archive_entries(path))}

    if rel == "fixtures/rendered/capture.png":
        asset["derived_from"] = ["CAPFLAG.BIN::CAPTURE .PCX"]
    elif rel == "fixtures/rendered/title.png":
        asset["derived_from"] = ["CAPFLAG.BIN::TITLE   .PCX"]
    elif rel == "src/CaptureTheFlag.Godot/Assets/Original/capture.png":
        asset["derived_from"] = ["fixtures/rendered/capture.png"]
    elif rel == "src/CaptureTheFlag.Godot/Assets/Original/capture-alpha.png":
        asset["derived_from"] = ["src/CaptureTheFlag.Godot/Assets/Original/capture.png"]
    elif rel == "src/CaptureTheFlag.Godot/Assets/Original/title.png":
        asset["derived_from"] = ["fixtures/rendered/title.png"]
    elif rel == "src/CaptureTheFlag.Godot/Assets/Original/title-banner.png":
        asset["derived_from"] = ["src/CaptureTheFlag.Godot/Assets/Original/title.png"]

    return asset


def build_map_asset(legacy_root: Path, relative_path: Path) -> dict:
    asset = build_file_asset(legacy_root, relative_path)
    map_codes = decode_map((legacy_root / relative_path).read_bytes())
    density_counts = {"light": 0, "medium": 0, "heavy": 0, "out_of_bounds": 0}
    for raw_code in map_codes:
        if raw_code == 41:
            density_counts["out_of_bounds"] += 1
        elif raw_code in HEAVY_CODES:
            density_counts["heavy"] += 1
        elif raw_code in MEDIUM_CODES:
            density_counts["medium"] += 1
        else:
            density_counts["light"] += 1

    asset["map_stats"] = {
        "dimensions": {"width": MAP_WIDTH, "height": MAP_HEIGHT},
        "unique_raw_codes": sorted(set(map_codes)),
        "density_counts": density_counts,
    }
    return asset


def build_archive_entry_asset(entry: dict) -> dict:
    config = ARCHIVE_ENTRY_DECISIONS[entry["entry_name"]]
    asset = {
        "id": asset_id_for_archive_entry(entry["entry_name"]),
        "source_path": f'CAPFLAG.BIN::{entry["entry_name"]}',
        "container_path": "CAPFLAG.BIN",
        "entry_name": entry["entry_name"],
        "format": entry["entry_name"].split(".")[-1].strip(),
        "offset": entry["offset"],
        "size_bytes": entry["length"],
        "checksum_hex": f'0x{entry["checksum"]:08X}',
        "decision": config["decision"],
        "suggested_v5_path": config["suggested_v5_path"],
        "why": config["why"],
    }

    payload = entry["payload"]
    if asset["format"] == "PCX":
        asset["image"] = pcx_metadata(payload)
    elif asset["format"] == "GFT":
        asset["font"] = gft_metadata(payload)
    elif asset["format"] == "FLD":
        asset["field"] = {"status": "unmapped", "note": "Legacy payload extracted successfully, but semantic decoding is still unresolved."}

    return asset


def enrich_map_coverage(map_assets: list[dict]) -> None:
    by_id = {asset["id"]: set(asset["map_stats"]["unique_raw_codes"]) for asset in map_assets}
    for asset in map_assets:
        other_codes = set().union(*(codes for asset_id, codes in by_id.items() if asset_id != asset["id"]))
        unique_only = sorted(by_id[asset["id"]] - other_codes)
        asset["map_stats"]["unique_vs_other_shareware_maps"] = unique_only


def read_archive_entries(path: Path) -> list[dict]:
    archive_bytes = path.read_bytes()
    entries_by_offset: dict[int, dict] = {}
    scan_limit = min(len(archive_bytes) - 16, 0x400)
    for offset in range(0x40, scan_limit):
        entry = try_read_archive_entry(archive_bytes, offset)
        if entry is None:
            continue
        entries_by_offset[entry["offset"]] = entry

    return [entries_by_offset[key] for key in sorted(entries_by_offset)]


def try_read_archive_entry(archive_bytes: bytes, offset: int) -> dict | None:
    if archive_bytes[offset] != 0:
        return None

    name_start = offset + 1
    name_end = name_start
    while name_end < len(archive_bytes) and archive_bytes[name_end] != 0:
        name_end += 1

    if name_end <= name_start or name_end + 12 >= len(archive_bytes):
        return None

    name_bytes = archive_bytes[name_start:name_end]
    if not looks_like_dos_archive_name(name_bytes):
        return None

    data_offset = int.from_bytes(archive_bytes[name_end + 1:name_end + 5], "little", signed=True)
    data_length = int.from_bytes(archive_bytes[name_end + 5:name_end + 9], "little", signed=True)
    checksum = int.from_bytes(archive_bytes[name_end + 9:name_end + 13], "little", signed=False)
    if data_offset <= 0 or data_length <= 0 or data_offset + data_length > len(archive_bytes):
        return None

    return {
        "entry_name": name_bytes.decode("ascii"),
        "offset": data_offset,
        "length": data_length,
        "checksum": checksum,
        "payload": archive_bytes[data_offset:data_offset + data_length],
    }


def looks_like_dos_archive_name(name_bytes: bytes) -> bool:
    if len(name_bytes) < 5 or len(name_bytes) > 12:
        return False

    dot_count = 0
    for value in name_bytes:
        if value == ord("."):
            dot_count += 1
            continue
        if value in {ord(" "), ord("_")}:
            continue
        if ord("0") <= value <= ord("9"):
            continue
        if ord("A") <= value <= ord("Z"):
            continue
        return False

    return dot_count == 1


def decode_map(raw_bytes: bytes) -> list[int]:
    if len(raw_bytes) < 3:
        raise ValueError("Legacy .MAP payload is too small.")
    if raw_bytes[0] != 0x0B:
        raise ValueError(f"Unexpected .MAP signature byte: 0x{raw_bytes[0]:02X}")

    output: list[int] = []
    input_index = 1
    while len(output) < MAP_TILE_COUNT:
        if input_index >= len(raw_bytes):
            raise ValueError("Legacy .MAP payload ended before decoding 20,000 tile codes.")

        token = raw_bytes[input_index]
        input_index += 1

        if token < 100:
            output.append(token)
            continue
        if token < 120:
            pair_index = (token - 100) * 2
            output.extend(PAIR_EXPANSION_TABLE[pair_index:pair_index + 2])
            continue
        if token < 200:
            output.extend([token - 100, token - 100])
            continue

        if input_index >= len(raw_bytes):
            raise ValueError("Legacy .MAP repeat token was missing its payload.")
        repeat_count = token - 200
        repeated_value = raw_bytes[input_index]
        input_index += 1
        output.extend([repeated_value] * repeat_count)

    if input_index >= len(raw_bytes) or raw_bytes[input_index] != 0xFF:
        raise ValueError("Legacy .MAP payload did not end with 0xFF.")

    return output[:MAP_TILE_COUNT]


def png_metadata(path: Path) -> dict:
    payload = path.read_bytes()
    if payload[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"{path} is not a valid PNG.")

    width = height = bit_depth = color_type = None
    has_trns = False
    chunks: list[str] = []
    position = 8
    while position < len(payload):
        chunk_length = struct.unpack(">I", payload[position:position + 4])[0]
        chunk_type = payload[position + 4:position + 8].decode("ascii")
        chunk_data = payload[position + 8:position + 8 + chunk_length]
        chunks.append(chunk_type)
        if chunk_type == "IHDR":
            width, height, bit_depth, color_type = struct.unpack(">IIBB", chunk_data[:10])
        elif chunk_type == "tRNS":
            has_trns = True
        position += chunk_length + 12
        if chunk_type == "IEND":
            break

    return {
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "color_type": color_type,
        "has_palette_transparency": has_trns,
        "chunks": chunks,
    }


def pcx_metadata(payload: bytes) -> dict:
    if len(payload) < 128 or payload[0] != 0x0A:
        raise ValueError("Legacy PCX payload is invalid.")

    x_min = int.from_bytes(payload[4:6], "little")
    y_min = int.from_bytes(payload[6:8], "little")
    x_max = int.from_bytes(payload[8:10], "little")
    y_max = int.from_bytes(payload[10:12], "little")

    return {
        "width": (x_max - x_min) + 1,
        "height": (y_max - y_min) + 1,
        "bits_per_plane": payload[3],
        "color_planes": payload[65],
    }


def gft_metadata(payload: bytes) -> dict:
    if len(payload) < 84:
        raise ValueError("Legacy GFT payload is too small.")

    return {
        "min_character_code": int.from_bytes(payload[36:38], "little"),
        "max_character_code": int.from_bytes(payload[38:40], "little"),
        "bitmap_row_byte_width": int.from_bytes(payload[80:82], "little"),
        "glyph_height": int.from_bytes(payload[82:84], "little"),
    }


def ico_metadata(payload: bytes) -> dict:
    if len(payload) < 22:
        raise ValueError("ICO payload is too small.")
    image_count = int.from_bytes(payload[4:6], "little")
    width = payload[6] or 256
    height = payload[7] or 256
    color_count = payload[8] or 256
    return {
        "image_count": image_count,
        "first_image": {
            "width": width,
            "height": height,
            "color_count": color_count,
        },
    }


def classify_file_kind(path: Path) -> str:
    suffix = path.suffix.upper()
    if suffix == ".MAP":
        return "map"
    if suffix in {".PNG", ".PCX", ".ICO"}:
        return "art"
    if suffix in {".GFT", ".FLD", ".BIN"}:
        return "data"
    return "file"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def asset_id_for_path(relative_path: str) -> str:
    stem = relative_path.lower().replace("/", "-").replace(".", "-").replace("_", "-")
    while "--" in stem:
        stem = stem.replace("--", "-")
    return stem.strip("-")


def asset_id_for_archive_entry(entry_name: str) -> str:
    entry = entry_name.lower().replace(" ", "-").replace(".", "-")
    while "--" in entry:
        entry = entry.replace("--", "-")
    return f"capflag-bin-{entry.strip('-')}"


if __name__ == "__main__":
    raise SystemExit(main())
