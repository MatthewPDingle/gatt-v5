# Capture-the-Flag Asset Inventory

This document catalogs the reusable art and data assets in `/home/therealpananon/capture-the-flag` and names the subset worth importing into the fresh browser-first v5 game.

## Assumptions

- v5 should prefer browser-native PNG art and exact `.MAP` payloads over DOS-native `PCX`, `GFT`, and `FLD` formats for the first import pass.
- The goal is a fresh implementation with extracted visual identity, not a straight port of the DOS or Godot code.
- Licensing and redistribution terms were not re-reviewed in this task; this inventory assumes local operator-controlled reuse inside the v5 validation repo.

## What Exists

The checked-in manifest at `docs/gameplay/capture-the-flag-asset-manifest.json` tracks hashes, sizes, and format metadata for:

- 4 shareware map files: `WOODRDS1.MAP`, `MERCED2.MAP`, `HW2.MAP`, `BARREN4.MAP`
- 4 extractable archive entries inside `CAPFLAG.BIN`: `CAPTURE .PCX`, `TITLE   .PCX`, `CAPTURE .GFT`, `CAPTURE .FLD`
- 4 raw extracted fixtures under `fixtures/extracted/`
- 2 rendered PNG fixtures under `fixtures/rendered/`
- 4 Godot-ready PNG derivatives under `src/CaptureTheFlag.Godot/Assets/Original/`
- 1 Windows icon: `CAPFLAG.ICO`

The most useful art source is `src/CaptureTheFlag.Godot/Assets/Original/capture-alpha.png`. Upstream Godot code already treats it as the terrain/unit/flag atlas, and it includes palette transparency so it is directly useful in a browser renderer.

## Recommended Import Subset

Import these six assets first:

| Source | Why it is worth importing now | Suggested v5 target |
| --- | --- | --- |
| `src/CaptureTheFlag.Godot/Assets/Original/capture-alpha.png` | Best direct gameplay atlas. It already exposes transparent terrain, unit, and flag art without needing PCX decoding. | `assets/legacy/art/capture-alpha.png` |
| `src/CaptureTheFlag.Godot/Assets/Original/title.png` | Full legacy title art for splash/menu identity. | `assets/legacy/ui/title.png` |
| `src/CaptureTheFlag.Godot/Assets/Original/title-banner.png` | Pre-cropped banner that fits shell/header UI without extra processing. | `assets/legacy/ui/title-banner.png` |
| `WOODRDS1.MAP` | Strong first scenario and the main source of dense-forest tile families. | `assets/legacy/maps/woodrds1.map` |
| `MERCED2.MAP` | Broadest single-map tile variety, especially lighter/open terrain. | `assets/legacy/maps/merced2.map` |
| `HW2.MAP` | Supplies the remaining unique raw codes needed to reach full shareware tile-code coverage. | `assets/legacy/maps/hw2.map` |

Why these three maps:

- `WOODRDS1.MAP` contributes unique codes `35, 36, 37, 47, 55, 56, 63, 87`
- `MERCED2.MAP` contributes unique codes `42, 60, 62, 64, 67, 80, 85`
- `HW2.MAP` contributes unique codes `22, 23, 27, 28`
- Together they cover `71 / 71` unique raw terrain codes found across the bundled shareware boards

That gives v5 a full visual tile-code span without importing a redundant fourth map on day one.

## Reference-Only Assets

Keep these available for provenance and debugging, but do not treat them as first-pass runtime imports:

- `CAPFLAG.BIN`
- `CAPFLAG.BIN::CAPTURE .PCX`
- `CAPFLAG.BIN::TITLE   .PCX`
- `fixtures/extracted/CAPTURE_.PCX`
- `fixtures/extracted/TITLE___.PCX`
- `fixtures/rendered/capture.png`
- `fixtures/rendered/title.png`
- `src/CaptureTheFlag.Godot/Assets/Original/capture.png`

These assets are still useful. They preserve the original source material and intermediate conversions, but the browser game should consume the Godot-ready PNGs instead of carrying multiple near-duplicate runtime copies.

## Deferred Assets

Defer these until a later task proves they are needed:

- `BARREN4.MAP`: adds scenario variety, but no unique raw tile codes beyond the chosen three-map subset
- `CAPFLAG.BIN::CAPTURE .GFT` and `fixtures/extracted/CAPTURE_.GFT`: interesting future UI/font input, but v5 has no browser GEM-font path yet
- `CAPFLAG.BIN::CAPTURE .FLD` and `fixtures/extracted/CAPTURE_.FLD`: extracted successfully, but the payload semantics are still unresolved upstream
- `CAPFLAG.ICO`: Windows-specific shell icon, low value for browser gameplay

## Rebuild Command

Regenerate the manifest after any upstream asset changes with:

```bash
python3 scripts/gameplay/catalog_capture_the_flag_assets.py \
  --legacy-root /home/therealpananon/capture-the-flag \
  --output docs/gameplay/capture-the-flag-asset-manifest.json
```

The checked-in manifest is stable and is intended to be diffed in CI or role gates.

## Import Into gatt-v5

Once the manifest is in place, copy the recommended runtime subset into this repo with:

```bash
python3 scripts/gameplay/import_legacy_assets.py
```

That importer reads the checked-in manifest, verifies upstream hashes, and copies the six recommended runtime assets into `assets/legacy/` so the browser shell can bind to stable local paths.
