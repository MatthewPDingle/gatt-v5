# V5 Project Plan

Status note (2026-03-14): created during bootstrap onboarding after clarifying that `gatt-v5` is a combined repo with reusable platform infrastructure plus a separate validation game.

## Program Summary

- `v5` spans three coordinated workstreams:
- `/home/therealpananon/gatt-harness` for reusable harness/runtime/bootstrap improvements
- the Activity Viewer embedded in the harness runtime copied into this repo
- `/home/therealpananon/gatt-v5` for the validation game that proves those improvements in a real project
- `/home/therealpananon/capture-the-flag` is the source-material repo for asset extraction and visual inspiration, not the implementation baseline for v5

## Scope Lock

- The validation product is a fresh browser-first capture game built in `gatt-v5`.
- The game is inspired by `capture-the-flag` and reuses extracted assets, but it is not a direct code port.
- The initial gameplay slice is a local hot-seat tactical capture experience with movement, turn handoff, flag objective, win/reset loop, and a polished playable shell.
- AI models, bot ladders, self-play arenas, Elo systems, and matchmaking are out of scope for v5.
- Harness and Activity Viewer work must stay reusable; avoid one-off hacks that only work for this repo.

## Success Conditions

- Bootstrap/onboarding clearly distinguishes reusable platform setup from validation-product scope.
- Harness runtime supports project-specific roles in `codex_then_test_gate` mode and validates on-demand worker lifecycle behavior.
- The Activity Viewer gives the operator clear live visibility into worker lifecycle, task state, blockers, recent events, and project progress.
- A reproducible asset flow exists from `/home/therealpananon/capture-the-flag` into the v5 game.
- The v5 game is feature complete, tested, and playable in the browser.

## Execution Principles

- Prefer small, independently executable tasks over long speculative epics.
- Keep harness, viewer, and game work moving in parallel where interfaces are already clear.
- Lock the game slice early so the project does not drift back into AI/arena scope.
- Start with provisional role gates where necessary, then replace them with stronger project-specific gates as the codebase lands.

## Phase Plan

### Phase 1: Scope and Bootstrap Hardening

- Clarify combined-repo bootstrap/onboarding docs.
- Define the v5 role map, runtime mode, and provisional test gates.
- Inventory `capture-the-flag` assets and choose the concrete gameplay slice.

### Phase 2: Platform Improvements

- Improve harness behavior around on-demand workers, assignment flow, operator feedback, and autonomous execution quality.
- Improve the Activity Viewer so worker lifecycle and project progress are easier to inspect in real time.

### Phase 3: Validation Game Build

- Implement the asset extraction/import pipeline for the chosen visual set.
- Build the browser game shell, rules loop, rendering, and interaction model.
- Reach a complete local-playable game with clear objective, win/reset flow, and presentation polish.

### Phase 4: QA and Acceptance

- Replace provisional gates with real verification scripts.
- Add regression coverage for harness/viewer/game touchpoints.
- Run final acceptance for bootstrap clarity, platform visibility, and product playability.

## Initial Backlog Themes

### Harness

- Tighten combined-repo onboarding and planning behavior.
- Improve worker lifecycle, task routing, and operator intervention flow for the v5 team shape.

### Activity Viewer

- Surface clearer live status for on-demand workers and active tasks.
- Improve operator readability for project health, blockers, and progress.

### Validation Game

- Extract and stage reusable visual assets from `capture-the-flag`.
- Define the game rules/spec for the fresh browser implementation.
- Build and test the playable game loop.

### QA

- Establish stronger role gates and acceptance scripts.
- Validate bootstrap, viewer, and game flows end to end.

## Initial Parallelization Strategy

- Start harness, viewer, gameplay-spec, and QA-gate work in parallel.
- Do not begin wide gameplay implementation until the asset inventory and game slice are written down.
- Keep the first QA tasks focused on turning the provisional gates into real project verification.
