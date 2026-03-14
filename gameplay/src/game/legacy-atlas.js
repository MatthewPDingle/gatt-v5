const TERRAIN_ORIGIN_X = 0;
const TERRAIN_ORIGIN_Y = 32;
const TERRAIN_SLOT_PITCH = 24;
const TERRAIN_SLOT_SIZE = 20;
const TERRAIN_ATLAS_COLUMNS = 20;
const MIN_TERRAIN_RAW_CODE = 20;
const MAX_TERRAIN_RAW_CODE = 99;

const UNIT_REGIONS = {
  blue: {
    moving: { height: 32, width: 28, x: 64, y: 0 },
    standing: { height: 32, width: 24, x: 0, y: 0 },
  },
  red: {
    moving: { height: 32, width: 28, x: 288, y: 0 },
    standing: { height: 32, width: 24, x: 224, y: 0 },
  },
};

const FLAG_REGIONS = {
  blue: { height: 32, width: 32, x: 96, y: 0 },
  red: { height: 32, width: 32, x: 320, y: 0 },
};

const TERRAIN_VARIANTS = {
  ".": [46, 67],
  "~": [57, 58, 59],
  "#": [49, 55, 56],
  X: [41],
};

function clampRawCode(rawCode) {
  return Math.max(MIN_TERRAIN_RAW_CODE, Math.min(MAX_TERRAIN_RAW_CODE, rawCode));
}

export function getLegacyTerrainRegionForRawCode(rawCode) {
  const atlasIndex = clampRawCode(rawCode) - MIN_TERRAIN_RAW_CODE;
  const column = atlasIndex % TERRAIN_ATLAS_COLUMNS;
  const row = Math.floor(atlasIndex / TERRAIN_ATLAS_COLUMNS);

  return {
    height: TERRAIN_SLOT_SIZE,
    width: TERRAIN_SLOT_SIZE,
    x: TERRAIN_ORIGIN_X + column * TERRAIN_SLOT_PITCH,
    y: TERRAIN_ORIGIN_Y + row * TERRAIN_SLOT_PITCH,
  };
}

export function getLegacyTerrainRegionForSymbol(symbol, x = 0, y = 0) {
  const variants = TERRAIN_VARIANTS[symbol] || TERRAIN_VARIANTS["."];
  const rawCode = variants[(x * 5 + y * 3) % variants.length];
  return getLegacyTerrainRegionForRawCode(rawCode);
}

export function getLegacyUnitRegion(team, stance = "standing") {
  const teamRegions = UNIT_REGIONS[team] || UNIT_REGIONS.blue;
  return teamRegions[stance] || teamRegions.standing;
}

export function getLegacyFlagRegion(team) {
  return FLAG_REGIONS[team] || FLAG_REGIONS.blue;
}
