import {
  BOARD_HEIGHT,
  BOARD_ROWS,
  BOARD_SCENE_ID,
  BOARD_WIDTH,
  FLAG_POSITIONS,
  SCOUT_MOVE_POINTS,
  TEAM_COLORS,
  TILE_TYPES,
  createInitialUnits,
  readingOrderForTeam,
} from "./game/scaffold-data.js";
import {
  buildMapManifest,
  createShellAssetState,
  registerImageAsset,
} from "./game/legacy-assets.js";
import {
  getLegacyFlagRegion,
  getLegacyTerrainRegionForSymbol,
  getLegacyUnitRegion,
} from "./game/legacy-atlas.js";

const CELL_SIZE = 40;
const BOARD_ORIGIN = { x: 140, y: 176 };
const BOARD_FRAME = {
  height: BOARD_HEIGHT * CELL_SIZE + 36,
  width: BOARD_WIDTH * CELL_SIZE + 36,
  x: BOARD_ORIGIN.x - 18,
  y: BOARD_ORIGIN.y - 18,
};
const ORTHOGONAL_DELTAS = [
  { dx: 0, dy: -1, key: "north" },
  { dx: 1, dy: 0, key: "east" },
  { dx: 0, dy: 1, key: "south" },
  { dx: -1, dy: 0, key: "west" },
];

const elements = {
  actionLabel: document.querySelector("[data-action-label]"),
  assetImages: {
    atlas: document.querySelector('[data-asset-image="atlas"]'),
    banner: document.querySelector('[data-asset-image="banner"]'),
    title: document.querySelector('[data-asset-image="title"]'),
  },
  assetStatusList: document.querySelector("[data-asset-status-list]"),
  backToTitleButtons: [...document.querySelectorAll("[data-back-to-title]")],
  canvas: document.getElementById("game-canvas"),
  continueButton: document.querySelector("[data-turn-continue]"),
  endTurnButton: document.querySelector("[data-end-turn]"),
  handoffCopy: document.querySelector("[data-handoff-copy]"),
  handoffOverlay: document.querySelector('[data-overlay="handoff"]'),
  handoffTeam: document.querySelector("[data-handoff-team]"),
  mapLinks: document.querySelector("[data-map-links]"),
  matchResetButton: document.querySelector('[data-reset-match-mode="title"]'),
  modeLabel: document.querySelector("[data-mode-label]"),
  moveLabel: document.querySelector("[data-move-label]"),
  readyCopy: document.querySelector("[data-ready-copy]"),
  resetCancelButton: document.querySelector("[data-reset-cancel]"),
  resetConfirmButton: document.querySelector("[data-reset-confirm]"),
  resetCopy: document.querySelector("[data-reset-copy]"),
  resetOverlay: document.querySelector('[data-overlay="reset-confirm"]'),
  resetButtons: [...document.querySelectorAll("[data-reset-match]")],
  selectedLabel: document.querySelector("[data-selected-label]"),
  shell: document.querySelector("[data-game-shell]"),
  shellResetButton: document.querySelector("[data-shell-reset]"),
  startButton: document.querySelector("[data-game-start]"),
  statusLabel: document.querySelector("[data-status-label]"),
  teamLabel: document.querySelector("[data-team-label]"),
  titleOverlay: document.querySelector('[data-overlay="title"]'),
  turnLabel: document.querySelector("[data-turn-label]"),
  victoryCopy: document.querySelector("[data-victory-copy]"),
  victoryOverlay: document.querySelector('[data-overlay="victory"]'),
  victoryTeam: document.querySelector("[data-victory-team]"),
  victoryTurn: document.querySelector("[data-victory-turn]"),
};

const ctx = elements.canvas.getContext("2d");
const state = createState();

function createState() {
  return {
    activeTeam: "blue",
    assets: {
      maps: buildMapManifest(),
      shell: createShellAssetState(),
    },
    coordinateSystem: "origin top-left; +x right; +y down",
    interactionFeedback: "Load the legacy art, then start the match.",
    lastAction: "boot",
    mode: "title",
    resetPromptVisible: false,
    selectedUnitId: null,
    shell: {
      ready: false,
      stage: "board-render",
    },
    terrainLegend: Object.fromEntries(
      Object.entries(TILE_TYPES).map(([symbol, tile]) => [
        symbol,
        { cost: tile.cost, label: tile.label },
      ]),
    ),
    timeMs: 0,
    turn: 1,
    units: createInitialUnits(),
    winner: null,
  };
}

function beginShell() {
  bindAssetImages();
  populateMapLinks();
  bindControls();
  syncDomState();
  render();
}

function bindAssetImages() {
  for (const [key, element] of Object.entries(elements.assetImages)) {
    registerImageAsset(state.assets.shell[key], element, () => {
      updateReadyState();
      render();
    });
  }
}

function bindControls() {
  elements.startButton.addEventListener("click", () => {
    startMatch("start-match");
  });
  elements.endTurnButton.addEventListener("click", openHandoff);
  elements.continueButton.addEventListener("click", continueTurn);
  elements.shellResetButton.addEventListener("click", backToTitle);
  elements.resetConfirmButton.addEventListener("click", confirmMatchReset);
  elements.resetCancelButton.addEventListener("click", cancelMatchReset);

  for (const button of elements.resetButtons) {
    button.addEventListener("click", () => {
      if (button.dataset.resetMatchMode === "replay") {
        restartMatch();
        return;
      }
      requestMatchReset("button");
    });
  }

  for (const button of elements.backToTitleButtons) {
    button.addEventListener("click", backToTitle);
  }

  elements.canvas.addEventListener("click", handleCanvasClick);
  window.addEventListener("keydown", handleKeyDown);
}

function handleKeyDown(event) {
  const lowerKey = event.key.length === 1 ? event.key.toLowerCase() : event.key;

  if (state.resetPromptVisible) {
    if (event.key === "Enter") {
      event.preventDefault();
      confirmMatchReset();
      return;
    }

    if (event.key === "Escape") {
      event.preventDefault();
      cancelMatchReset();
      return;
    }

    if (event.key !== "Tab") {
      event.preventDefault();
    }
    return;
  }

  if (event.key === "Tab" && state.mode === "turn") {
    event.preventDefault();
    cycleSelection();
    return;
  }

  if (isSpaceKey(event)) {
    if (state.mode === "title") {
      event.preventDefault();
      startMatch("start-match");
      return;
    }
    if (state.mode === "handoff") {
      event.preventDefault();
      continueTurn();
      return;
    }
    if (state.mode === "victory") {
      event.preventDefault();
      restartMatch();
      return;
    }
    if (state.mode === "turn") {
      event.preventDefault();
      cycleSelection();
      return;
    }
  }

  if (event.key === "Enter") {
    if (state.mode === "title") {
      event.preventDefault();
      startMatch("start-match");
      return;
    }
    if (state.mode === "handoff") {
      event.preventDefault();
      continueTurn();
      return;
    }
    if (state.mode === "victory") {
      event.preventDefault();
      restartMatch();
      return;
    }
  }

  if (lowerKey === "r") {
    event.preventDefault();
    if (state.mode === "victory") {
      restartMatch();
      return;
    }
    if (state.mode === "turn" || state.mode === "handoff") {
      requestMatchReset("keyboard");
      return;
    }
    backToTitle();
    return;
  }

  if (state.mode !== "turn") {
    return;
  }

  if (lowerKey === "e" || lowerKey === "b") {
    event.preventDefault();
    openHandoff();
    return;
  }

  const delta = movementDeltaForKey(lowerKey);
  if (!delta) {
    return;
  }

  event.preventDefault();
  const unit = getSelectedUnit();
  if (!unit) {
    setFeedback("move:no-selection", "Select a scout before moving.");
    return;
  }

  attemptMoveSelectedUnitTo(unit.x + delta.dx, unit.y + delta.dy, lowerKey);
}

function isSpaceKey(event) {
  return event.key === " " || event.code === "Space";
}

function movementDeltaForKey(key) {
  switch (key) {
    case "ArrowUp":
    case "w":
      return { dx: 0, dy: -1 };
    case "ArrowRight":
    case "d":
      return { dx: 1, dy: 0 };
    case "ArrowDown":
    case "s":
      return { dx: 0, dy: 1 };
    case "ArrowLeft":
    case "a":
      return { dx: -1, dy: 0 };
    default:
      return null;
  }
}

function updateReadyState() {
  const assetEntries = Object.values(state.assets.shell);
  const pending = assetEntries.filter((entry) => entry.status === "pending");
  state.shell.ready = pending.length === 0;
  elements.shell.dataset.ready = String(state.shell.ready);
  elements.canvas.dataset.ready = String(state.shell.ready);
  elements.startButton.disabled = !state.shell.ready;

  if (!state.shell.ready) {
    elements.readyCopy.textContent = "Waiting for imported legacy board assets.";
    return;
  }

  const failures = assetEntries.filter((entry) => entry.status !== "loaded");
  if (failures.length > 0) {
    elements.readyCopy.textContent =
      "Board scene ready with fallback rendering. Re-run the importer if legacy art is missing.";
    return;
  }

  elements.readyCopy.textContent =
    "Legacy atlas, title art, and banner are imported. The capture loop is ready for hot-seat play.";
}

function populateMapLinks() {
  elements.mapLinks.replaceChildren(
    ...state.assets.maps.map((item) => {
      const row = document.createElement("li");
      const link = document.createElement("a");
      link.href = item.path;
      link.textContent = `${item.label} runtime path`;

      const copy = document.createElement("p");
      copy.textContent = item.path;

      row.append(link, copy);
      return row;
    }),
  );
}

function backToTitle() {
  seedFreshMatch();
  state.interactionFeedback = "Match reset to title. Start when both players are ready.";
  state.lastAction = "reset-match";
  state.mode = "title";
  syncDomState();
  render();
}

function restartMatch() {
  startMatch("play-again");
}

function startMatch(action = "start-match") {
  if (!state.shell.ready) {
    return;
  }

  seedFreshMatch();
  state.interactionFeedback = "Blue to act. Select a scout to begin moving.";
  state.lastAction = action;
  state.mode = "turn";
  syncDomState();
  render();
}

function seedFreshMatch() {
  state.activeTeam = "blue";
  state.resetPromptVisible = false;
  state.selectedUnitId = null;
  state.timeMs = 0;
  state.turn = 1;
  state.units = createInitialUnits();
  state.winner = null;
}

function openHandoff() {
  if (state.mode !== "turn" || state.resetPromptVisible || state.winner !== null) {
    return;
  }

  state.interactionFeedback = `Pass the board to ${capitalize(nextTeam())}.`;
  state.lastAction = "open-handoff";
  state.mode = "handoff";
  state.selectedUnitId = null;
  syncDomState();
  render();
}

function continueTurn() {
  if (state.mode !== "handoff" || state.resetPromptVisible) {
    return;
  }

  state.activeTeam = nextTeam();
  refreshTeamMovePoints(state.activeTeam);
  state.interactionFeedback = `${capitalize(state.activeTeam)} to act. Select a scout.`;
  state.lastAction = "continue-turn";
  state.mode = "turn";
  state.selectedUnitId = null;
  state.turn += 1;
  syncDomState();
  render();
}

function refreshTeamMovePoints(team) {
  for (const unit of state.units) {
    if (unit.team === team) {
      unit.movePoints = SCOUT_MOVE_POINTS;
    }
  }
}

function cycleSelection() {
  if (state.mode !== "turn" || state.resetPromptVisible) {
    return;
  }

  const candidates = selectableUnitsForTeam(state.activeTeam);
  if (candidates.length === 0) {
    state.selectedUnitId = null;
    setFeedback("cycle-selection:none", "No scouts with move points remain. End the turn.");
    return;
  }

  const currentIndex = candidates.findIndex((unit) => unit.id === state.selectedUnitId);
  const nextIndex = currentIndex === -1 ? 0 : (currentIndex + 1) % candidates.length;
  selectUnit(candidates[nextIndex], `cycle-selection:${candidates[nextIndex].id}`);
}

function handleCanvasClick(event) {
  if (state.mode !== "turn" || state.resetPromptVisible) {
    return;
  }

  const rect = elements.canvas.getBoundingClientRect();
  const scaleX = elements.canvas.width / rect.width;
  const scaleY = elements.canvas.height / rect.height;
  const localX = (event.clientX - rect.left) * scaleX;
  const localY = (event.clientY - rect.top) * scaleY;
  const boardX = Math.floor((localX - BOARD_ORIGIN.x) / CELL_SIZE);
  const boardY = Math.floor((localY - BOARD_ORIGIN.y) / CELL_SIZE);

  if (!isInsideBoard(boardX, boardY)) {
    return;
  }

  const clickedUnit = getUnitAt(boardX, boardY);
  if (clickedUnit && clickedUnit.team === state.activeTeam) {
    selectUnit(clickedUnit, `select:${clickedUnit.id}`);
    return;
  }

  attemptMoveSelectedUnitTo(boardX, boardY, "click");
}

function selectUnit(unit, actionLabel) {
  if (unit.team !== state.activeTeam) {
    setFeedback("select:inactive", "Only the active side's scouts can be selected.");
    return false;
  }

  if (unit.movePoints <= 0) {
    setFeedback(`select-spent:${unit.id}`, `${formatUnitLabel(unit)} has no move points left this turn.`);
    return false;
  }

  state.selectedUnitId = unit.id;
  state.interactionFeedback = `${formatUnitLabel(unit)} selected with ${unit.movePoints} move points.`;
  state.lastAction = actionLabel;
  syncDomState();
  render();
  return true;
}

function attemptMoveSelectedUnitTo(targetX, targetY, source) {
  if (state.mode !== "turn" || state.resetPromptVisible) {
    return false;
  }

  const unit = getSelectedUnit();
  if (!unit) {
    return false;
  }

  const validation = validateStepMove(unit, targetX, targetY);
  if (!validation.ok) {
    setFeedback(`illegal-move:${validation.reason}`, validation.message);
    return false;
  }

  unit.x = targetX;
  unit.y = targetY;
  unit.movePoints -= validation.cost;

  if (validation.willCapture) {
    state.interactionFeedback = `${capitalize(unit.team)} captured the enemy flag on turn ${state.turn}.`;
    state.lastAction = `capture-flag:${unit.id}`;
    state.mode = "victory";
    state.selectedUnitId = unit.id;
    state.winner = unit.team;
    syncDomState();
    render();
    return true;
  }

  state.lastAction = `move:${unit.id}:${targetX},${targetY}`;

  if (unit.movePoints > 0) {
    state.selectedUnitId = unit.id;
    state.interactionFeedback =
      `${formatUnitLabel(unit)} moved ${movementLabel(source)} to (${targetX},${targetY}). ` +
      `${unit.movePoints} move points left.`;
  } else {
    const nextUnit = selectableUnitsForTeam(state.activeTeam).find((candidate) => candidate.id !== unit.id) || null;
    state.selectedUnitId = nextUnit ? nextUnit.id : null;
    state.interactionFeedback = nextUnit
      ? `${formatUnitLabel(unit)} is spent. ${formatUnitLabel(nextUnit)} is ready to move.`
      : `${formatUnitLabel(unit)} is spent. End the turn when ready.`;
  }

  syncDomState();
  render();
  return true;
}

function movementLabel(source) {
  if (source === "click") {
    return "by click";
  }
  return "by key";
}

function validateStepMove(unit, targetX, targetY) {
  if (!isInsideBoard(targetX, targetY)) {
    return {
      message: "That move would leave the board.",
      ok: false,
      reason: "out-of-bounds",
    };
  }

  if (Math.abs(unit.x - targetX) + Math.abs(unit.y - targetY) !== 1) {
    return {
      message: "Movement is orthogonal and one tile at a time.",
      ok: false,
      reason: "non-adjacent",
    };
  }

  if (isFriendlyFlagTile(unit.team, targetX, targetY)) {
    return {
      message: "Friendly scouts cannot end movement on their own flag.",
      ok: false,
      reason: "friendly-flag",
    };
  }

  const occupant = getUnitAt(targetX, targetY);
  if (occupant && occupant.id !== unit.id) {
    return {
      message: "That tile is occupied.",
      ok: false,
      reason: "occupied",
    };
  }

  const tile = tileAt(targetX, targetY);
  if (!tile || tile.cost === null) {
    return {
      message: "Blocked terrain cannot be entered.",
      ok: false,
      reason: "blocked",
    };
  }

  if (tile.cost > unit.movePoints) {
    return {
      message: `That tile costs ${tile.cost} move points, but only ${unit.movePoints} remain.`,
      ok: false,
      reason: "insufficient-points",
    };
  }

  return {
    cost: tile.cost,
    ok: true,
    reason: "ok",
    symbol: boardSymbolAt(targetX, targetY),
    willCapture: isEnemyFlagTile(unit.team, targetX, targetY),
  };
}

function syncDomState() {
  const selectedUnit = getSelectedUnit();
  const inLiveMatch = state.mode === "turn" || state.mode === "handoff";
  const inResetPrompt = state.resetPromptVisible;
  const inTurn = state.mode === "turn";
  const inHandoff = state.mode === "handoff";
  const inVictory = state.mode === "victory";

  elements.modeLabel.textContent = state.mode === "turn" ? "Turn" : capitalize(state.mode);
  elements.teamLabel.textContent = capitalize(state.activeTeam);
  elements.turnLabel.textContent = String(state.turn);
  elements.actionLabel.textContent = state.lastAction;
  elements.selectedLabel.textContent = selectedUnit ? formatUnitLabel(selectedUnit) : "None";
  elements.moveLabel.textContent = selectedUnit ? String(selectedUnit.movePoints) : "-";
  elements.statusLabel.textContent = state.interactionFeedback;

  elements.endTurnButton.disabled = !inTurn || inResetPrompt;
  elements.endTurnButton.textContent = inTurn ? `End ${capitalize(state.activeTeam)} Turn` : "End Turn";
  elements.continueButton.disabled = !inHandoff || inResetPrompt;
  elements.continueButton.textContent = inHandoff ? `Continue to ${capitalize(nextTeam())}` : "Continue";
  elements.matchResetButton.disabled = !inLiveMatch || inResetPrompt;
  elements.resetOverlay.hidden = !inResetPrompt;
  elements.titleOverlay.hidden = state.mode !== "title";
  elements.handoffOverlay.hidden = !inHandoff;
  elements.victoryOverlay.hidden = !inVictory;

  elements.handoffTeam.textContent = capitalize(nextTeam());
  elements.handoffCopy.textContent =
    `Pass the screen to the ${capitalize(nextTeam())} player. ` +
    `Turn ${state.turn + 1} begins after you continue.`;
  elements.resetCopy.textContent =
    state.mode === "handoff"
      ? `The match is mid-handoff. Resetting now sends both players back to the title screen.`
      : `The live match will be cleared and both sides will return to the title screen.`;
  elements.victoryTeam.textContent = capitalize(state.winner || state.activeTeam);
  elements.victoryTurn.textContent = String(state.turn);
  elements.victoryCopy.textContent =
    state.winner === null
      ? "Capture the opposing flag to win the match."
      : `${capitalize(state.winner)} captured the opposing flag.`;

  updateAssetStatusList();
}

function updateAssetStatusList() {
  elements.assetStatusList.replaceChildren(
    ...Object.values(state.assets.shell).map((entry) => {
      const row = document.createElement("li");
      const description = document.createElement("div");
      const details = document.createElement("small");
      description.innerHTML = `<strong>${capitalize(entry.id)}</strong> <code>${entry.src}</code>`;
      details.textContent =
        entry.status === "loaded"
          ? `${entry.width}x${entry.height} loaded`
          : entry.error || `${entry.status}...`;
      row.append(description, details);
      return row;
    }),
  );
}

function render() {
  ctx.clearRect(0, 0, elements.canvas.width, elements.canvas.height);
  drawBackdrop();
  drawSceneHeader();
  drawBoard();
  drawTerritoryBands();
  drawMoveHints();
  drawFlagMarkers();
  drawUnits();
  drawBoardLabels();
  drawShellSummary();
}

function drawBackdrop() {
  const gradient = ctx.createLinearGradient(0, 0, 0, elements.canvas.height);
  gradient.addColorStop(0, "#f7edd4");
  gradient.addColorStop(1, "#ddc58f");
  ctx.fillStyle = gradient;
  ctx.fillRect(0, 0, elements.canvas.width, elements.canvas.height);

  ctx.fillStyle = "rgba(57, 91, 63, 0.08)";
  for (let stripe = -4; stripe < 18; stripe += 1) {
    ctx.beginPath();
    ctx.moveTo(stripe * 120, 0);
    ctx.lineTo(stripe * 120 + 80, 0);
    ctx.lineTo(stripe * 120 + 280, elements.canvas.height);
    ctx.lineTo(stripe * 120 + 200, elements.canvas.height);
    ctx.closePath();
    ctx.fill();
  }

  if (state.assets.shell.title.status === "loaded") {
    ctx.save();
    ctx.globalAlpha = 0.12;
    drawRoundedImage(
      elements.assetImages.title,
      { height: 480, width: 640, x: 0, y: 0 },
      { height: 210, width: 280, x: 28, y: 46 },
      26,
    );
    ctx.restore();
  }
}

function drawSceneHeader() {
  const panel = {
    height: 102,
    width: BOARD_FRAME.width,
    x: BOARD_FRAME.x,
    y: 40,
  };

  ctx.save();
  ctx.fillStyle = "rgba(249, 241, 221, 0.95)";
  roundRect(panel.x, panel.y, panel.width, panel.height, 28);
  ctx.fill();
  ctx.restore();

  if (state.assets.shell.banner.status === "loaded") {
    drawRoundedImage(
      elements.assetImages.banner,
      { height: 180, width: 640, x: 0, y: 0 },
      { height: 74, width: 300, x: panel.x + panel.width - 324, y: panel.y + 14 },
      18,
    );
  }

  ctx.fillStyle = "#2f3125";
  ctx.textAlign = "left";
  ctx.font = '700 26px Georgia, "Times New Roman", serif';
  ctx.fillText("First playable objective loop", panel.x + 22, panel.y + 35);
  ctx.font = '14px "Courier New", monospace';
  ctx.fillText("Select a scout, spend terrain-cost move points, and hand the board to the next side.", panel.x + 22, panel.y + 58);
  ctx.fillText("Hot-seat handoff, flag capture, and replay reset are now wired into one local loop.", panel.x + 22, panel.y + 78);
}

function drawBoard() {
  ctx.save();
  ctx.fillStyle = "rgba(250, 244, 224, 0.9)";
  roundRect(BOARD_FRAME.x, BOARD_FRAME.y, BOARD_FRAME.width, BOARD_FRAME.height, 28);
  ctx.fill();
  ctx.restore();

  for (let y = 0; y < BOARD_HEIGHT; y += 1) {
    for (let x = 0; x < BOARD_WIDTH; x += 1) {
      const symbol = BOARD_ROWS[y][x];
      const cellX = BOARD_ORIGIN.x + x * CELL_SIZE;
      const cellY = BOARD_ORIGIN.y + y * CELL_SIZE;
      drawTerrainCell(symbol, x, y, cellX, cellY);
    }
  }
}

function drawTerritoryBands() {
  drawTerritory(0, 8, "rgba(40, 93, 135, 0.13)");
  drawTerritory(9, 10, "rgba(136, 110, 69, 0.12)");
  drawTerritory(11, 19, "rgba(168, 67, 49, 0.14)");
}

function drawTerritory(startColumn, endColumn, fill) {
  ctx.save();
  ctx.fillStyle = fill;
  ctx.fillRect(
    BOARD_ORIGIN.x + startColumn * CELL_SIZE,
    BOARD_ORIGIN.y,
    (endColumn - startColumn + 1) * CELL_SIZE,
    BOARD_HEIGHT * CELL_SIZE,
  );
  ctx.restore();
}

function drawMoveHints() {
  if (state.mode !== "turn") {
    return;
  }

  const selectedUnit = getSelectedUnit();
  if (!selectedUnit) {
    return;
  }

  const legalMoves = legalMovesForUnit(selectedUnit);
  for (const move of legalMoves) {
    const cellX = BOARD_ORIGIN.x + move.x * CELL_SIZE;
    const cellY = BOARD_ORIGIN.y + move.y * CELL_SIZE;

    ctx.save();
    ctx.fillStyle = move.willCapture ? "rgba(231, 153, 90, 0.4)" : "rgba(245, 239, 188, 0.36)";
    ctx.fillRect(cellX + 4, cellY + 4, CELL_SIZE - 8, CELL_SIZE - 8);
    ctx.strokeStyle = move.willCapture ? "#fff2bc" : "rgba(86, 64, 31, 0.42)";
    ctx.lineWidth = 2;
    ctx.strokeRect(cellX + 4, cellY + 4, CELL_SIZE - 8, CELL_SIZE - 8);
    ctx.restore();

    ctx.save();
    ctx.fillStyle = "rgba(31, 36, 24, 0.84)";
    roundRect(cellX + 7, cellY + 7, 16, 16, 5);
    ctx.fill();
    ctx.fillStyle = "#f8efd9";
    ctx.font = 'bold 11px "Courier New", monospace';
    ctx.textAlign = "center";
    ctx.fillText(String(move.cost), cellX + 15, cellY + 19);
    ctx.restore();
  }
}

function drawBoardLabels() {
  ctx.fillStyle = "#2d2a21";
  ctx.font = '16px "Courier New", monospace';
  ctx.textAlign = "center";
  for (let x = 0; x < BOARD_WIDTH; x += 1) {
    ctx.fillText(String(x).padStart(2, "0"), BOARD_ORIGIN.x + x * CELL_SIZE + CELL_SIZE / 2, BOARD_ORIGIN.y - 18);
  }

  ctx.textAlign = "right";
  for (let y = 0; y < BOARD_HEIGHT; y += 1) {
    ctx.fillText(String(y).padStart(2, "0"), BOARD_ORIGIN.x - 12, BOARD_ORIGIN.y + y * CELL_SIZE + 26);
  }
}

function drawFlagMarkers() {
  drawFlag("blue", FLAG_POSITIONS.blue);
  drawFlag("red", FLAG_POSITIONS.red);
}

function drawFlag(team, position) {
  const baseX = BOARD_ORIGIN.x + position.x * CELL_SIZE + CELL_SIZE / 2;
  const baseY = BOARD_ORIGIN.y + position.y * CELL_SIZE + CELL_SIZE / 2;
  const colors = TEAM_COLORS[team];
  const selectedUnit = getSelectedUnit();
  const isThreatened =
    state.mode === "turn" &&
    selectedUnit &&
    getOpposingTeam(selectedUnit.team) === team &&
    canUnitReachEnemyFlagThisTurn(selectedUnit);

  ctx.save();
  ctx.fillStyle = isThreatened ? `${colors.fill}66` : `${colors.fill}3d`;
  ctx.beginPath();
  ctx.arc(baseX, baseY, isThreatened ? 22 : 18, 0, Math.PI * 2);
  ctx.fill();
  ctx.restore();

  if (state.assets.shell.atlas.status === "loaded") {
    drawSprite(elements.assetImages.atlas, getLegacyFlagRegion(team), {
      height: 34,
      width: 34,
      x: baseX - 18,
      y: baseY - 26,
    });
    return;
  }

  ctx.strokeStyle = "#f6f0dd";
  ctx.lineWidth = 3;
  ctx.beginPath();
  ctx.moveTo(baseX - 8, baseY + 12);
  ctx.lineTo(baseX - 8, baseY - 14);
  ctx.stroke();

  ctx.fillStyle = colors.fill;
  ctx.beginPath();
  ctx.moveTo(baseX - 8, baseY - 14);
  ctx.lineTo(baseX + 10, baseY - 8);
  ctx.lineTo(baseX - 8, baseY - 1);
  ctx.closePath();
  ctx.fill();
}

function drawUnits() {
  for (const unit of state.units) {
    const colors = TEAM_COLORS[unit.team];
    const cellX = BOARD_ORIGIN.x + unit.x * CELL_SIZE;
    const cellY = BOARD_ORIGIN.y + unit.y * CELL_SIZE;
    const centerX = cellX + CELL_SIZE / 2;
    const centerY = cellY + CELL_SIZE / 2;
    const isSelected = state.selectedUnitId === unit.id;
    const isActive = state.mode === "turn" && unit.team === state.activeTeam;
    const isSpent = isActive && unit.movePoints === 0;

    if (isSelected) {
      ctx.save();
      ctx.strokeStyle = "#fff2bc";
      ctx.lineWidth = 3;
      ctx.setLineDash([6, 4]);
      ctx.strokeRect(cellX + 4, cellY + 4, CELL_SIZE - 8, CELL_SIZE - 8);
      ctx.restore();
    } else if (isActive && unit.movePoints > 0) {
      ctx.save();
      ctx.strokeStyle = "rgba(255, 244, 195, 0.54)";
      ctx.lineWidth = 2;
      ctx.strokeRect(cellX + 6, cellY + 6, CELL_SIZE - 12, CELL_SIZE - 12);
      ctx.restore();
    }

    ctx.save();
    ctx.globalAlpha = !isActive && state.mode === "turn" ? 0.76 : 1;
    if (state.assets.shell.atlas.status === "loaded") {
      const stance = isSelected ? "moving" : "standing";
      const spriteWidth = stance === "moving" ? 36 : 32;
      ctx.fillStyle = "rgba(28, 25, 18, 0.7)";
      ctx.beginPath();
      ctx.ellipse(centerX, cellY + CELL_SIZE - 7, 11, 5, 0, 0, Math.PI * 2);
      ctx.fill();

      drawSprite(elements.assetImages.atlas, getLegacyUnitRegion(unit.team, stance), {
        height: 42,
        width: spriteWidth,
        x: centerX - spriteWidth / 2,
        y: centerY - 24,
      });
    } else {
      ctx.fillStyle = colors.fill;
      ctx.beginPath();
      ctx.arc(centerX, centerY, 13, 0, Math.PI * 2);
      ctx.fill();

      ctx.strokeStyle = isSelected ? "#fff2bc" : colors.ring;
      ctx.lineWidth = isSelected ? 4 : 2.5;
      ctx.stroke();

      ctx.fillStyle = colors.text;
      ctx.font = 'bold 14px "Courier New", monospace';
      ctx.textAlign = "center";
      ctx.fillText(String(unit.order + 1), centerX, centerY + 4);
    }
    ctx.restore();

    drawUnitBadge(String(unit.order + 1), cellX + 6, cellY + 6, colors);
    drawMovePointBadge(unit.movePoints, cellX + 18, cellY + 18, isSpent);
  }
}

function drawMovePointBadge(movePoints, x, y, spent) {
  ctx.save();
  ctx.fillStyle = spent ? "rgba(65, 59, 49, 0.9)" : "rgba(246, 239, 217, 0.94)";
  roundRect(x, y, 16, 16, 6);
  ctx.fill();
  ctx.fillStyle = spent ? "#f6ecd3" : "#272015";
  ctx.font = 'bold 11px "Courier New", monospace';
  ctx.textAlign = "center";
  ctx.fillText(String(movePoints), x + 8, y + 12);
  ctx.restore();
}

function drawShellSummary() {
  const summaryX = 62;
  const summaryY = 676;
  const selectedUnit = getSelectedUnit();
  const legalMoves = selectedUnit ? legalMovesForUnit(selectedUnit) : [];

  ctx.fillStyle = "rgba(35, 34, 26, 0.86)";
  roundRect(summaryX, summaryY, 956, 64, 20);
  ctx.fill();

  ctx.fillStyle = "#f8efd9";
  ctx.textAlign = "left";
  ctx.font = '15px "Courier New", monospace';
  ctx.fillText(`scene=${BOARD_SCENE_ID}`, summaryX + 18, summaryY + 24);
  ctx.fillText(`mode=${state.mode}`, summaryX + 248, summaryY + 24);
  ctx.fillText(`team=${state.activeTeam}`, summaryX + 392, summaryY + 24);
  ctx.fillText(`turn=${state.turn}`, summaryX + 562, summaryY + 24);
  ctx.fillText(`assetsLoaded=${loadedAssetCount()}/3`, summaryX + 724, summaryY + 24);
  ctx.fillText(`selected=${state.selectedUnitId || "-"}`, summaryX + 18, summaryY + 47);
  ctx.fillText(`mp=${selectedUnit ? selectedUnit.movePoints : "-"}`, summaryX + 288, summaryY + 47);
  ctx.fillText(`legalMoves=${legalMoves.length}`, summaryX + 392, summaryY + 47);
  ctx.fillText(`lastAction=${truncate(state.lastAction, 30)}`, summaryX + 532, summaryY + 47);
}

function loadedAssetCount() {
  return Object.values(state.assets.shell).filter((entry) => entry.status === "loaded").length;
}

function roundRect(x, y, width, height, radius) {
  ctx.beginPath();
  ctx.moveTo(x + radius, y);
  ctx.arcTo(x + width, y, x + width, y + height, radius);
  ctx.arcTo(x + width, y + height, x, y + height, radius);
  ctx.arcTo(x, y + height, x, y, radius);
  ctx.arcTo(x, y, x + width, y, radius);
  ctx.closePath();
}

function drawTerrainCell(symbol, boardX, boardY, cellX, cellY) {
  const tile = TILE_TYPES[symbol];

  if (state.assets.shell.atlas.status === "loaded") {
    drawSprite(elements.assetImages.atlas, getLegacyTerrainRegionForSymbol(symbol, boardX, boardY), {
      height: CELL_SIZE,
      width: CELL_SIZE,
      x: cellX,
      y: cellY,
    });
  } else {
    ctx.fillStyle = tile.color;
    ctx.fillRect(cellX, cellY, CELL_SIZE, CELL_SIZE);
  }

  if (symbol === "~") {
    ctx.strokeStyle = "rgba(255, 245, 214, 0.34)";
    ctx.beginPath();
    ctx.moveTo(cellX + 6, cellY + 18);
    ctx.bezierCurveTo(cellX + 12, cellY + 9, cellX + 26, cellY + 28, cellX + 34, cellY + 18);
    ctx.stroke();
  }

  if (symbol === "#") {
    ctx.fillStyle = "rgba(30, 53, 26, 0.16)";
    ctx.fillRect(cellX, cellY, CELL_SIZE, CELL_SIZE);
  }

  if (symbol === "X") {
    ctx.fillStyle = "rgba(50, 55, 60, 0.38)";
    ctx.fillRect(cellX, cellY, CELL_SIZE, CELL_SIZE);
    ctx.strokeStyle = "rgba(255, 235, 223, 0.35)";
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(cellX + 8, cellY + 8);
    ctx.lineTo(cellX + 32, cellY + 32);
    ctx.moveTo(cellX + 32, cellY + 8);
    ctx.lineTo(cellX + 8, cellY + 32);
    ctx.stroke();
  }

  ctx.strokeStyle = "rgba(54, 42, 29, 0.18)";
  ctx.lineWidth = 1;
  ctx.strokeRect(cellX, cellY, CELL_SIZE, CELL_SIZE);
}

function drawUnitBadge(label, x, y, colors) {
  ctx.save();
  ctx.fillStyle = colors.fill;
  roundRect(x, y, 16, 16, 6);
  ctx.fill();
  ctx.fillStyle = colors.text;
  ctx.font = 'bold 11px "Courier New", monospace';
  ctx.textAlign = "center";
  ctx.fillText(label, x + 8, y + 12);
  ctx.restore();
}

function drawSprite(image, source, destination) {
  if (!image || !source || !destination) {
    return;
  }

  ctx.save();
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(
    image,
    source.x,
    source.y,
    source.width,
    source.height,
    destination.x,
    destination.y,
    destination.width,
    destination.height,
  );
  ctx.restore();
}

function drawRoundedImage(image, source, destination, radius) {
  if (!image) {
    return;
  }

  ctx.save();
  roundRect(destination.x, destination.y, destination.width, destination.height, radius);
  ctx.clip();
  ctx.drawImage(
    image,
    source.x,
    source.y,
    source.width,
    source.height,
    destination.x,
    destination.y,
    destination.width,
    destination.height,
  );
  ctx.restore();
}

function buildStateSnapshot() {
  const selectedUnit = getSelectedUnit();
  const selectedLegalMoves = selectedUnit ? legalMovesForUnit(selectedUnit) : [];
  const selectedCanCapture = selectedUnit ? canUnitReachEnemyFlagThisTurn(selectedUnit) : false;

  return {
    activeTeam: state.activeTeam,
    assets: {
      maps: state.assets.maps,
      shell: Object.fromEntries(
        Object.entries(state.assets.shell).map(([key, entry]) => [
          key,
          {
            error: entry.error,
            height: entry.height,
            src: entry.src,
            status: entry.status,
            width: entry.width,
          },
        ]),
      ),
    },
    board: {
      height: BOARD_HEIGHT,
      renderStyle: "legacy-atlas",
      rows: BOARD_ROWS,
      sceneId: BOARD_SCENE_ID,
      width: BOARD_WIDTH,
    },
    controls: {
      continueVisible: !elements.handoffOverlay.hidden,
      endTurnEnabled: !elements.endTurnButton.disabled,
      resetPromptVisible: !elements.resetOverlay.hidden,
      startEnabled: !elements.startButton.disabled,
      victoryVisible: !elements.victoryOverlay.hidden,
    },
    coordinateSystem: state.coordinateSystem,
    flags: FLAG_POSITIONS,
    interactionFeedback: state.interactionFeedback,
    lastAction: state.lastAction,
    mode: state.mode,
    selectedUnitId: state.selectedUnitId,
    selectedUnit:
      selectedUnit === null
        ? null
        : {
            id: selectedUnit.id,
            legalMoves: selectedLegalMoves,
            movePoints: selectedUnit.movePoints,
            reachableEnemyFlag: selectedCanCapture,
            team: selectedUnit.team,
            x: selectedUnit.x,
            y: selectedUnit.y,
          },
    shell: { ...state.shell },
    turn: state.turn,
    units: state.units.map((unit) => ({
      id: unit.id,
      movePoints: unit.movePoints,
      team: unit.team,
      x: unit.x,
      y: unit.y,
    })),
    winner: state.winner,
  };
}

function setFeedback(action, message) {
  state.lastAction = action;
  state.interactionFeedback = message;
  syncDomState();
  render();
}

function requestMatchReset(source) {
  if (state.mode !== "turn" && state.mode !== "handoff") {
    backToTitle();
    return;
  }

  state.resetPromptVisible = true;
  state.lastAction = `request-reset:${source}`;
  state.interactionFeedback = "Confirm reset to return to the title screen.";
  syncDomState();
  render();
}

function confirmMatchReset() {
  backToTitle();
}

function cancelMatchReset() {
  if (!state.resetPromptVisible) {
    return;
  }

  state.resetPromptVisible = false;
  state.lastAction = "cancel-reset";
  state.interactionFeedback =
    state.mode === "handoff"
      ? `Reset cancelled. Continue when ready to reveal ${capitalize(nextTeam())}.`
      : `Reset cancelled. ${capitalize(state.activeTeam)} still to act.`;
  syncDomState();
  render();
}

function getSelectedUnit() {
  if (!state.selectedUnitId) {
    return null;
  }
  return state.units.find((unit) => unit.id === state.selectedUnitId) || null;
}

function selectableUnitsForTeam(team) {
  return readingOrderForTeam(state.units, team).filter((unit) => unit.movePoints > 0);
}

function legalMovesForUnit(unit) {
  return ORTHOGONAL_DELTAS.map((delta) => {
    const targetX = unit.x + delta.dx;
    const targetY = unit.y + delta.dy;
    const validation = validateStepMove(unit, targetX, targetY);
    if (!validation.ok) {
      return null;
    }
    return {
      cost: validation.cost,
      direction: delta.key,
      willCapture: validation.willCapture,
      x: targetX,
      y: targetY,
    };
  }).filter(Boolean);
}

function canUnitReachEnemyFlagThisTurn(unit) {
  const target = FLAG_POSITIONS[getOpposingTeam(unit.team)];
  const occupied = new Set(
    state.units
      .filter((other) => other.id !== unit.id)
      .map((other) => positionKey(other.x, other.y)),
  );
  const frontier = [{ cost: 0, x: unit.x, y: unit.y }];
  const bestCosts = new Map([[positionKey(unit.x, unit.y), 0]]);

  while (frontier.length > 0) {
    frontier.sort((left, right) => left.cost - right.cost);
    const current = frontier.shift();
    if (!current) {
      break;
    }

    if (current.x === target.x && current.y === target.y) {
      return true;
    }

    for (const delta of ORTHOGONAL_DELTAS) {
      const nextX = current.x + delta.dx;
      const nextY = current.y + delta.dy;
      if (!isInsideBoard(nextX, nextY)) {
        continue;
      }
      if (isFriendlyFlagTile(unit.team, nextX, nextY)) {
        continue;
      }

      const tile = tileAt(nextX, nextY);
      if (!tile || tile.cost === null) {
        continue;
      }

      const key = positionKey(nextX, nextY);
      if (occupied.has(key) && !(nextX === target.x && nextY === target.y)) {
        continue;
      }

      const nextCost = current.cost + tile.cost;
      if (nextCost > unit.movePoints) {
        continue;
      }

      if (nextCost >= (bestCosts.get(key) ?? Number.POSITIVE_INFINITY)) {
        continue;
      }

      bestCosts.set(key, nextCost);
      frontier.push({ cost: nextCost, x: nextX, y: nextY });
    }
  }

  return false;
}

function getUnitAt(x, y) {
  return state.units.find((unit) => unit.x === x && unit.y === y) || null;
}

function boardSymbolAt(x, y) {
  return BOARD_ROWS[y]?.[x] ?? null;
}

function tileAt(x, y) {
  const symbol = boardSymbolAt(x, y);
  return symbol ? TILE_TYPES[symbol] : null;
}

function isInsideBoard(x, y) {
  return x >= 0 && x < BOARD_WIDTH && y >= 0 && y < BOARD_HEIGHT;
}

function isFriendlyFlagTile(team, x, y) {
  const flag = FLAG_POSITIONS[team];
  return flag.x === x && flag.y === y;
}

function isEnemyFlagTile(team, x, y) {
  const flag = FLAG_POSITIONS[getOpposingTeam(team)];
  return flag.x === x && flag.y === y;
}

function getOpposingTeam(team) {
  return team === "blue" ? "red" : "blue";
}

function nextTeam() {
  return getOpposingTeam(state.activeTeam);
}

function positionKey(x, y) {
  return `${x},${y}`;
}

function formatUnitLabel(unit) {
  return `${capitalize(unit.team)} ${unit.order + 1}`;
}

function capitalize(value) {
  return value.charAt(0).toUpperCase() + value.slice(1);
}

function truncate(value, length) {
  if (value.length <= length) {
    return value;
  }
  return `${value.slice(0, length - 3)}...`;
}

window.render_game_to_text = function renderGameToText() {
  return JSON.stringify(buildStateSnapshot());
};

window.advanceTime = function advanceTime(ms) {
  state.timeMs += Number(ms) || 0;
  render();
  return state.timeMs;
};

beginShell();
