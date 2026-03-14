# Project Request
Status note (2026-03-14): scope confirmed during bootstrap onboarding after clarifying that `gatt-v5` is a combined repo containing the reusable harness, the Activity Viewer, and a separate validation game.

## Goal
- Deliver `gatt-v5` as a combined validation repo that improves the reusable `gatt-harness` and Activity Viewer while shipping a fresh browser-playable test game built from assets extracted from `/home/therealpananon/capture-the-flag`.

## Deliverables
- Updated bootstrap/onboarding guidance that makes the combined-repo model explicit for future versions.
- Harness improvements focused on on-demand worker lifecycle, role/task autonomy, operator feedback handling, and token-efficient execution.
- Activity Viewer improvements focused on real-time visibility into role status, worker lifecycle, blockers, recent activity, and project progress.
- A reproducible asset extraction and import path from `/home/therealpananon/capture-the-flag`.
- A fresh browser-based validation game, scoped as a local hot-seat tactical capture experience that uses extracted legacy art assets but is implemented independently in this repo.
- Verification coverage strong enough to keep harness, viewer, and game work moving safely toward acceptance.

## Out Of Scope
- AI models, bot ladders, self-play, arenas, Elo ratings, or matchmaking services.
- A straight code port of the existing `/home/therealpananon/capture-the-flag` implementation.
- Backend services unless later tasks prove they are necessary for the scoped game.
- Autonomous runtime launch before explicit operator approval.

## Constraints
- Treat `/home/therealpananon/capture-the-flag` as the asset/source-material repo; extract and reuse art/data assets, but build a fresh v5 implementation here.
- Prefer a lightweight browser-first stack for the validation game so the harness and viewer can exercise a visible interactive project without unnecessary infrastructure.
- Keep bootstrap neutral in the reusable harness repo; combined-repo distinctions must be documented instead of hard-coded into future fresh boots.
- Use the live Codex/operator chat as the control surface for feedback, direction, and review while the harness evolves.
- Start with provisional role gates where needed, then tighten them as the game and QA scaffolds land.

## Acceptance Criteria
- Bootstrap/onboarding docs clearly distinguish platform bootstrap from scoped validation-product planning.
- `team.config.yaml` is project-specific, enables `codex_then_test_gate`, and uses on-demand workers so v5 can validate dynamic spin-up/spin-down behavior.
- The Activity Viewer surfaces enough live status and project-health context for the operator to track agent progress and intervene effectively.
- A reproducible asset flow exists from `capture-the-flag` into `gatt-v5`.
- The v5 game is feature complete, tested, and playable: a human-usable browser experience with core turn flow, movement, capture objective, win/reset loop, and extracted visual identity.
- The task plan stays aligned with this scoped game and does not reintroduce AI or arena requirements.
