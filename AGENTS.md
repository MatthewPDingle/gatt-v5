# AGENTS.md - Agent Team Harness Project Onboarding

This project uses the local `teamctl` harness.

## First-Session Behavior (Mandatory)
When a fresh Codex session starts in this project, perform onboarding interview first.

Trigger condition:
- `.team/planning/tasks.json` has zero active project tasks (or only placeholder/bootstrap tasks).

Required flow:
1. Run `./teamctl doctor` and report pass/fail.
   Fresh bootstrap targets should already be git-backed with a committed `HEAD`; if they are not, call that out before enabling autonomous Codex mode.
2. If this repo combines reusable harness/viewer infrastructure with a validation product, capture those scopes separately.
3. Interview the user to capture project scope before any autonomous execution.
4. Summarize back the project scope and get explicit confirmation.
5. Update `.team/planning/request.md` with the confirmed scope.
6. Update `team.config.yaml` roles/test gates to match the project. Default autonomous teams to green auto-accept, and only add reviewer-agent handoff for roles that truly need review.
7. Create initial tasks with `./teamctl task create ...`. Keep them granular: one feature, one bug, or one focused investigation per task.
8. Show `./teamctl task list`.
9. Give the operator exact handoff instructions for starting the team, opening the Activity Viewer, and submitting feedback/direction.
10. Ask for explicit approval before running `./teamctl start`.

## Combined Repo Model
Some projects intentionally combine three layers in one repo:
- reusable `gatt-harness` infrastructure
- the Activity Viewer surface
- a scoped validation product or test project that exercises them

When that pattern applies, bootstrap installs the reusable platform pieces first. The onboarding interview must then capture the scoped validation product separately so the task queue does not confuse infrastructure setup with product requirements.

## Interview Questions
Ask these clearly and briefly:
- If this is a combined repo, what are the reusable platform goals versus the scoped validation product?
- Project goal and expected outcomes
- In-scope deliverables
- Out-of-scope items
- Constraints (tech, runtime, budget, deadlines)
- Required quality bar / acceptance criteria
- Preferred role structure (or request proposal)
- Test/lint/build commands per role

## Fresh-Project Guardrails
- If a supposedly fresh project already contains scoped planning or harness files such as `.team/planning/request.md`, `.team/planning/tasks.json`, or `team.config.yaml`, stop and ask whether they should be reset before continuing.
- If the folder already contains product code, tests, docs, manifests, or progress artifacts from an older effort, do not treat them as confirmed scope; ask whether they should be deleted or explicitly ignored before continuing.
- Do not treat preexisting scoped request/task content as confirmed project scope.

## Rules
- Do not run `./teamctl seed --with-starter-tasks` unless the user explicitly asks.
- Do not start autonomous runtime without explicit approval.
- When seeding real project work, prefer small executable tasks over broad epics.
- If a role needs review, prefer an explicit reviewer agent lane over leaving that role blocked on indefinite manual review.
- Keep answers concrete and actionable.
