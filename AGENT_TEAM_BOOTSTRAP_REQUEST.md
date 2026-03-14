# Codex Bootstrap Request (New Empty Project)

Status note (2026-03-14): this flow was validated during the accepted `v4` closeout. The bootstrap must stay neutral and must not leak prior validation-project code or scope into a new project.

Use this in a fresh Codex CLI session opened inside an empty project folder.

## Instructions to Codex
1. Install the reusable agent-team harness into this project by running:
   `/home/therealpananon/gatt-harness/scripts/bootstrap_project.sh .`
   This bootstrap should also initialize a local git repo with an initial commit when the target folder is not already git-backed.
2. Confirm doctor checks are all passing.
3. If this repo combines reusable harness/viewer infrastructure with a validation product, capture those scopes separately.
4. Start onboarding interview immediately and gather full project scope.
5. Summarize scope and ask for my explicit confirmation.
6. Update `.team/planning/request.md` with the confirmed goal, deliverables, out-of-scope items, constraints, and acceptance criteria.
7. Update `team.config.yaml` roles and test gates for this project. For autonomous teams, prefer `review.auto_accept_on_green: true` by default. If certain roles still need review, route that review to a dedicated reviewer agent instead of leaving execution lanes parked behind manual review.
8. Create initial project tasks with `./teamctl task create ...`. Those tasks must be granular enough for one agent to execute one feature, one bug, or one focused investigation at a time.
9. Show `./teamctl task list`.
10. Tell me exactly how to start the team, open the Activity Viewer, and submit feedback/direction after onboarding.
11. Do **not** start autonomous runtime until I explicitly approve.

Bootstrap note:
- The installer above is constrained to reusable harness assets, including the Activity Viewer, plus neutral generated planning files. It must not copy product code, tests, docs, package manifests, or progress logs into a fresh project.
- Bootstrap should leave the target git-backed with a committed `HEAD` unless it was already inside another git repo. That keeps autonomous worktree mode available later without a manual repo-init step.
- A freshly bootstrapped repo can be a combined project: reusable harness infrastructure, the Activity Viewer, and a separate validation product or test project. The interview must distinguish those layers instead of treating bootstrap setup as the full product scope.
- If the target directory already contains stale scoped roots such as `src/`, `docs/`, `arena_backend/`, or package/progress manifests, stop and clean that directory before bootstrapping.
- The bootstrap also refuses preexisting harness/planning state such as `.team/planning/request.md`, `.team/planning/tasks.json`, `team.config.yaml`, `AGENTS.md`, or `teamctl`, because those can carry stale scope and task assumptions into a fresh project.
- If stray project docs, tasks, source files, tests, or manifests are already present, do not reuse them as authoritative scope input; confirm whether they should be deleted or explicitly ignored first.
- Until the harness grows a native operator inbox, treat the live Codex chat as the primary operator control surface for feedback, reprioritization, and review decisions during runtime. You may also use `./teamctl task feedback ...` for structured follow-up work.
- If the project enables reviewer-agent handoff, keep the `reviewer` lane in the role map and make sure review-required roles are listed under `review.agent_required_roles` instead of relying on indefinite manual review stalls.

## Output format
- Show exact commands run.
- Show resulting task list (`./teamctl task list`).
- Call out any blockers or missing tool dependencies.
