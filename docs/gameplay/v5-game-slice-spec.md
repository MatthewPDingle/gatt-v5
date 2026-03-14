# V5 First Playable Game Slice

This document locks the first browser-playable gameplay slice for `gatt-v5`. It keeps the legacy blue-versus-red flag race and extracted art direction, but narrows the rules so gameplay, QA, and viewer work can converge on one deterministic target.

## References

- Asset source and import guidance: `docs/gameplay/capture-the-flag-asset-inventory.md`
- Smoke-test expectations: `docs/qa/gameplay_smoke_contract.md`

## Scope and Assumptions

- This is a fresh browser implementation, not a straight code port of the legacy DOS or Godot project.
- The first slice is hot-seat only: two humans share one browser session on the same machine.
- Slice 1 uses extracted legacy art from `capture-alpha.png` and `title-banner.png`.
- Slice 1 uses a single fixed scenario derived from `WOODRDS1.MAP`, simplified into four terrain classes.
- Slice 1 does not include fog-of-war, stance changes, probabilistic combat, AI, PBEM, scoring, or multiple scenarios.

## Match Objective

- Blue and red race to capture the opposing home flag.
- A team wins immediately when one of its units enters the enemy flag tile.
- Flags are fixed objectives, not carried items. There is no return-to-base step in slice 1.

## Board Structure

- Coordinate system: origin at top-left, `x` increases to the right, `y` increases downward.
- Board size: `20` columns by `12` rows.
- Territory split:
  - Blue home territory: columns `0..8`
  - Neutral strip: columns `9..10`
  - Red home territory: columns `11..19`
- Terrain classes:

| Symbol | Class | Meaning | Move Cost |
| --- | --- | --- | --- |
| `.` | Open | grass / clear path | `1` |
| `~` | Rough | scrub / shallow obstruction | `2` |
| `#` | Woods | dense cover / forest | `3` |
| `X` | Blocked | rock / deep obstruction | impassable |

- Simplified first-slice layout, curated from `WOODRDS1.MAP` into the terrain classes above:

```text
   01234567890123456789
00 XX..###..~~..###..XX
01 X...##...~~...##...X
02 ....#....~~....#....
03 ..~~.....##.....~~..
04 .~~..###....###..~~.
05 ......##....##......
06 ......##....##......
07 .~~..###....###..~~.
08 ..~~.....##.....~~..
09 ....#....~~....#....
10 X...##...~~...##...X
11 XX..###..~~..###..XX
```

- Objective and spawn coordinates:
  - Blue flag: `(1,5)`
  - Red flag: `(18,5)`
  - Blue unit spawns: `(3,4)`, `(2,5)`, `(3,6)`
  - Red unit spawns: `(16,4)`, `(17,5)`, `(16,6)`
- Home flag tiles are reserved objective tiles. Friendly units cannot end movement on their own flag tile. An attacking unit may enter the enemy flag tile only as a winning move.

## Units

- Each team has `3` identical scouts.
- Each scout refreshes to `4` move points at the start of its side's turn.
- Units have no health, stance, cooldown, or hidden stats in slice 1.

## Controls

| Action | Mouse / Touch | Keyboard |
| --- | --- | --- |
| Start match | Click primary start button | `Enter` or `Space` on focused start button |
| Select active unit | Click a friendly unit | `Tab` cycles active-side units |
| Move selected unit | Click a highlighted adjacent tile | `Arrow` keys or `WASD` move one legal tile |
| End turn | Click `End Turn` | `E` |
| Continue hot-seat handoff | Click `Continue` | `Enter` |
| Reset after win | Click `Play Again` | `R` |

- Only the active side's units are selectable.
- The board must stay fully usable with either mouse-only or keyboard-only input.
- Handoff and victory overlays suspend board input until their primary action is confirmed.

## Turn Flow

1. The game opens on a title screen with the legacy banner and a single `Start Match` action.
2. Blue always takes the first turn in slice 1.
3. At the start of a turn, all active units refresh to `4` move points.
4. The board begins each turn with no unit pre-selected; the active player picks the first unit by click or `Tab`.
5. The active player may move units in any order until all move points are spent or they choose `End Turn`.
6. A unit may stop moving with unspent move points and the player may come back to that unit later in the same turn.
7. If a unit reaches the enemy flag, the match ends immediately.
8. If no one wins, the game shows a full-screen handoff overlay so the next hot-seat player can take over privately.
9. Pressing `Continue` reveals the board for the next side and begins the new turn.

## Movement Rules

- Movement is orthogonal only. Diagonal movement is not part of slice 1.
- A unit moves one tile at a time and must have enough remaining move points to pay the destination tile's cost.
- Units cannot leave the board, enter blocked tiles, or enter a tile already occupied by another unit.
- Unused move points do not carry over between turns.
- The active player may switch between eligible units at any time before ending the turn.
- There are no reaction moves, overwatch actions, or simultaneous turns.
- Illegal input is a no-op: failed movement or selection attempts leave unit positions, selection, and move points unchanged.

## Capture and Victory

- Slice 1 includes flag capture only. Unit-versus-unit capture is deferred.
- Entering the enemy flag tile ends the match immediately and declares that side the winner.
- Because friendly units cannot occupy their own flag tile, defenders must delay attackers by lane control and movement efficiency instead of body-blocking the objective itself.
- Enemy units are positional blockers only in slice 1. They do not attack, stun, or remove each other.

## Win and Reset Loop

- On victory, the board freezes and a win overlay shows the winning side and total turn count.
- The win overlay offers `Play Again` and `Back to Title`.
- `Play Again` resets the same scenario, same spawns, and same opener.
- A manual reset action may also exist during an active match, but it should require confirmation so hot-seat players do not wipe a live game accidentally.

## Deterministic UI State

- `mode` should use four literal states: `title`, `turn`, `handoff`, and `victory`.
- `turn` counts full match turns starting at `1` for Blue's opening turn.
- Handoff mode fully obscures the board state and disables all unit interaction until `Continue` is pressed.
- Victory mode freezes board state, preserves the final unit positions, and disables movement until `Play Again` or `Back to Title`.
- `Tab` cycles through the active side's units with remaining move points in reading order, wrapping when needed.

## Visual Scope

- Use `assets/legacy/ui/title-banner.png` for the title screen, turn handoff overlay, and victory header once the import task lands.
- Use `assets/legacy/art/capture-alpha.png` for terrain, unit, and flag rendering once the import task lands.
- Present the entire `20x12` board on one screen at once. Slice 1 has no scrolling camera and no minimap.
- UI chrome should stay compact: active team, selected unit, remaining move points, end-turn button, reset button, and win/handoff overlays.
- Motion should stay restrained: short move tween, hover/select highlight, and overlay fades are enough.
- The visual direction should feel like a warm field map with crisp pixel-art pieces, clear blue/red team accents, and readable HUD text on desktop and narrow laptop widths.

## QA Hooks

- The real game should expose `window.render_game_to_text()` and `window.advanceTime(ms)` so the existing smoke runner can observe deterministic state.
- Stable selectors should exist for the main board and primary flow controls: `#game-canvas`, `[data-game-start]`, `[data-end-turn]`, `[data-turn-continue]`, and `[data-reset-match]`.
- `render_game_to_text()` should include at least:
  - `mode`
  - `turn`
  - `activeTeam`
  - `winner`
  - `selectedUnitId`
  - unit positions and remaining move points
  - flag positions
  - whether a winning capture is currently reachable for the selected unit
- The `mode` field should use the exact literals defined in `Deterministic UI State` so the smoke runner can assert state transitions without UI scraping.

## Deferred from Slice 1

- Fog-of-war and discovered-terrain state
- Full `200x100` shareware boards and the legacy `71x71` local viewport
- Multiple stances, variable unit stats, and path-drag movement
- Probabilistic capture, prisons, rescue, and turn replay
- AI opponents, network/PBEM play, and scenario rotation
