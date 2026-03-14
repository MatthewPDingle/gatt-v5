(function () {
  const canvas = document.getElementById("game-canvas");
  const ctx = canvas.getContext("2d");
  const startButton = document.querySelector("[data-smoke-start]");

  const state = {
    captureAvailable: false,
    coordinateSystem: "origin top-left; +x right; +y down",
    lastAction: "idle",
    mode: "menu",
    objective: { flag: { x: 2, y: 1 } },
    turn: "blue",
    units: [
      { id: "blue-1", team: "blue", x: 0, y: 1 },
      { id: "red-1", team: "red", x: 4, y: 1 },
    ],
  };

  function clamp(value, min, max) {
    return Math.min(max, Math.max(min, value));
  }

  function renderBoard() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    ctx.fillStyle = "#efe5ca";
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    ctx.fillStyle = "#7e9b4a";
    for (let x = 0; x < 5; x += 1) {
      for (let y = 0; y < 3; y += 1) {
        ctx.strokeStyle = "#d0bea1";
        ctx.strokeRect(32 + x * 80, 56 + y * 48, 64, 40);
      }
    }

    ctx.fillStyle = "#c0392b";
    ctx.fillRect(32 + state.objective.flag.x * 80 + 22, 56 + state.objective.flag.y * 48 + 10, 20, 18);

    for (const unit of state.units) {
      ctx.fillStyle = unit.team === "blue" ? "#1f78b4" : "#8e2f2f";
      ctx.fillRect(32 + unit.x * 80 + 16, 56 + unit.y * 48 + 8, 32, 24);
    }

    ctx.fillStyle = "#1f1f1f";
    ctx.font = "16px monospace";
    ctx.fillText(`mode: ${state.mode}`, 16, 24);
    ctx.fillText(`turn: ${state.turn}`, 16, 42);
    ctx.fillText(`last: ${state.lastAction}`, 220, 24);
  }

  function refreshCaptureAvailability() {
    const unit = state.units[0];
    state.captureAvailable = unit.x >= state.objective.flag.x && unit.y === state.objective.flag.y;
  }

  function startGame() {
    if (state.mode === "playing") {
      return;
    }
    state.mode = "playing";
    state.lastAction = "start";
    renderBoard();
  }

  function moveBlueUnit(dx, dy) {
    if (state.mode !== "playing") {
      return;
    }
    const unit = state.units[0];
    unit.x = clamp(unit.x + dx, 0, 4);
    unit.y = clamp(unit.y + dy, 0, 2);
    state.lastAction = `move:${dx},${dy}`;
    refreshCaptureAvailability();
    renderBoard();
  }

  function captureFlag() {
    if (state.mode !== "playing" || !state.captureAvailable) {
      return;
    }
    state.lastAction = "capture";
    renderBoard();
  }

  window.advanceTime = function advanceTime() {
    renderBoard();
  };

  window.render_game_to_text = function renderGameToText() {
    return JSON.stringify(state);
  };

  startButton.addEventListener("click", startGame);
  window.addEventListener("keydown", (event) => {
    switch (event.key) {
      case "ArrowRight":
        moveBlueUnit(1, 0);
        break;
      case "ArrowLeft":
        moveBlueUnit(-1, 0);
        break;
      case "ArrowUp":
        moveBlueUnit(0, -1);
        break;
      case "ArrowDown":
        moveBlueUnit(0, 1);
        break;
      case "Enter":
        startGame();
        break;
      case "c":
      case "C":
        captureFlag();
        break;
      default:
        break;
    }
  });

  refreshCaptureAvailability();
  renderBoard();
})();
