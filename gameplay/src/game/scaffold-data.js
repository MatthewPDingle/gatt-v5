export const BOARD_WIDTH = 20;
export const BOARD_HEIGHT = 12;
export const BOARD_SCENE_ID = "woodrds1-opening";
export const SCOUT_MOVE_POINTS = 4;
export const BOARD_ROWS = [
  "XX..###..~~..###..XX",
  "X...##...~~...##...X",
  "....#....~~....#....",
  "..~~.....##.....~~..",
  ".~~..###....###..~~.",
  "......##....##......",
  "......##....##......",
  ".~~..###....###..~~.",
  "..~~.....##.....~~..",
  "....#....~~....#....",
  "X...##...~~...##...X",
  "XX..###..~~..###..XX",
];

export const TILE_TYPES = {
  ".": { color: "#d6bf85", cost: 1, label: "Open" },
  "~": { color: "#bc9757", cost: 2, label: "Rough" },
  "#": { color: "#67814f", cost: 3, label: "Woods" },
  X: { color: "#675a52", cost: null, label: "Blocked" },
};

export const FLAG_POSITIONS = {
  blue: { x: 1, y: 5 },
  red: { x: 18, y: 5 },
};

export const UNIT_SPAWNS = {
  blue: [
    { id: "blue-1", x: 3, y: 4 },
    { id: "blue-2", x: 2, y: 5 },
    { id: "blue-3", x: 3, y: 6 },
  ],
  red: [
    { id: "red-1", x: 16, y: 4 },
    { id: "red-2", x: 17, y: 5 },
    { id: "red-3", x: 16, y: 6 },
  ],
};

export const TEAM_COLORS = {
  blue: {
    fill: "#2f77a8",
    ring: "#c7e7f2",
    text: "#e6f3f9",
  },
  red: {
    fill: "#a84331",
    ring: "#f2d2be",
    text: "#fff3e7",
  },
};

export const MAP_ASSET_PATHS = [
  { id: "woodrds1", label: "WOODRDS1", path: "/assets/legacy/maps/woodrds1.map" },
  { id: "merced2", label: "MERCED2", path: "/assets/legacy/maps/merced2.map" },
  { id: "hw2", label: "HW2", path: "/assets/legacy/maps/hw2.map" },
];

export function createInitialUnits() {
  return ["blue", "red"].flatMap((team) =>
    UNIT_SPAWNS[team].map((unit, index) => ({
      id: unit.id,
      movePoints: SCOUT_MOVE_POINTS,
      order: index,
      team,
      x: unit.x,
      y: unit.y,
    })),
  );
}

export function readingOrderForTeam(units, team) {
  return units
    .filter((unit) => unit.team === team)
    .sort((left, right) => {
      if (left.y !== right.y) {
        return left.y - right.y;
      }
      if (left.x !== right.x) {
        return left.x - right.x;
      }
      return left.id.localeCompare(right.id);
    });
}
