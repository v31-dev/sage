# AGENTS

Concise, repo-wide context for AI agents. Module traps live in [app/AGENTS.md](app/AGENTS.md) / [ui/AGENTS.md](ui/AGENTS.md); detailed specs and tables live in [docs/](docs/).

## Start Here

- Read [README.md](README.md) when you need the product overview or deployment setup.
- Read [app/AGENTS.md](app/AGENTS.md) for backend work and [ui/AGENTS.md](ui/AGENTS.md) for UI work.
- Read the relevant [docs/](docs/) sections before proposing or making changes in their area, and re-read them after context compaction.

## Project Summary

Sage is a single-manager + workers micro-PaaS using Tailscale for node connectivity, Cloudflare (required) for domain/DNS/tunnels, Traefik for ingress, Vector for worker logs (manager task logs in-process; other manager logs to stdout), Telegraf for worker metrics/container state (manager self-collects its own metrics), SQLite for persistence, APScheduler feeding an in-memory operation queue, and Vue 3 for the UI.

"Other products" / "competitors" means Dokploy, Coolify, Dockhand, Dockge, CapRover, and cloud PaaS platforms (Railway, Render, Heroku, Fly.io): compare against them when planning features.

## Core Context To Preserve

- **Architecture:** single manager (runs anywhere Docker runs; no host dependencies) + dedicated bare-VM workers with Docker over Tailscale. Never design for shared hosts.
- **Scale:** one customer, one domain, ~10 workers and ~50 applications on 1–4 core / 1–8 GB machines. Horizontal scaling and multi-tenancy are out of scope.
- **No auth by design:** tailnet policy is the only gate. Never add login, access control, secret masking, agent/ingestion tokens, or SSH host-key pinning unless asked, and keep `README.md` stating there is no login. Non-auth hardening (least-privilege containers, file modes, network isolation) is welcome.
- **Cold vs. hot config:** the manager runs userspace Tailscale (`app/s6/`) and serves the UI only at `https://<TS_NAME>.core.<DOMAIN>`. Required env vars (`TS_AUTH_KEY`, `TS_NAME`, `ENCRYPTION_KEY` — immutable after first boot, `DOMAIN`, `CLOUDFLARE_API_TOKEN`) are cold config changed by restart, converging workers by stamp. Optional services (S3, notifications) are hot config in the UI (`Setting` table).
- **Worker ownership:** workers are added manually and stamped with their owning `Instance`; foreign workers are refused.
- **Queue vs. CRUD:** long or remote-touching operations run through the in-memory operation queue (`app/utils/queue.py`). Local entity CRUD is an instant route-side DB write, except where remote work is needed (`add_worker`, `remove_worker`, `delete_container`, and S3 cleanups on backup/volume/application delete).
- **Application vs. Container:** Application owns shared config/membership and exposes active/total counts only (no application status). Container owns lifecycle, status, and target evidence. Bulk actions (Deploy all / Stop all / volume Backup all) admit all-or-nothing in both API and UI.
- **This version only:** code reads only the forms its own version writes. Earlier versions are supported only by the databases' SQL migration steps ([app/AGENTS.md](app/AGENTS.md#migrations)), which keep rows even if what they point to no longer fits. Anything else in an old form is treated as corrupted: refused, or written afresh where Sage can, never converted or given a path of its own. Only a missing optional field is filled in, with its default, and never one that says whose something is or whether it is complete. What fits is judged by its structure; a release number only says what wrote it. So an old form that fails is no finding, and one that is accepted is. Breaking changes don't constrain design, and intermediate dev states need not run.
- **Eventual-consistency lag (~1 min):** state changes are infrequent; Sage converges via observations and periodic passes. The allowance is a reason not to build machinery for per-second precision, never a reason to accept a worse design.
- **Behaviour patterns** (examples in [Recovery](docs/backend.md#recovery)):
  1. **Act on what is known.** Lost contact means unknown: change nothing, show it, and look again when contact returns, however long that takes.
  2. **A failure reaches no further than what it touched.** Each resource has its own status, and whatever the work hadn't touched stays as it was.
  3. **An interruption doesn't change what was asked.** Afterwards, Sage returns each resource to the state last asked of it, if it still knows exactly what that was.
  4. **A failure is an answer.** Sage tries again only what is harmless to repeat. For the rest, the user decides.
  5. **Partial data is never treated as good.**
  6. **What can't be trusted is stopped:** it contradicts its record, or its last operation has no known end.
  7. **Failed work is told where the user will see it:** on the page if it fails at once, as a notice if it fails later.

  They state principles. A new case goes under the one that covers it, never into the list.
- **How much a failure deserves:**
  1. **Never**, however rare: lose or corrupt data, treat partial data as good, touch another Sage's resources, wedge the Manager, or show a false state or result as true. Scopes and restart recovery hold this strictly.
  2. **Recover alone:** a Manager restart, a worker reboot, or a brief connection drop. This means reaching a known, honest state through the general recovery path.
  3. **Fail visibly:** everything else, including two of these together. When Sage has a reason to act, stopping with a clear error and a notice is always acceptable.

  Repeated work, delay and brief downtime are costs, not harm. Lost housekeeping, notifications and telemetry wait for their next trigger, while still never overlapping writers of what they touch.

## Architecture Map

| Path | Purpose |
| --- | --- |
| `app/` | Python/FastAPI manager backend (`s6/`, `main.py`, `api*.py`, `routes/`, `templates/`) — see [app/AGENTS.md](app/AGENTS.md) |
| `app/services/` | Singleton services, resource packages (`applications`, `containers`, `domains`, `workers`, `backups`), `manager/` orchestration, and `db/` models/migrations |
| `app/utils/queue.py` / `executor.py` | Hierarchical-scope operation queue and context-preserving thread-pool lanes |
| `app/scheduler.py` | APScheduler cron/interval triggers feeding the queue |
| `app/tests/` | Backend pytest suite (including engine invariants in `tests/test_engine_invariants.py`) |
| `ui/` & `ui/tests/` | Vue 3 frontend and Vitest (`happy-dom`) unit tests — see [ui/AGENTS.md](ui/AGENTS.md) |
| `docs/` | Human-facing architecture, backend, frontend, and development docs |

## Working Rules

### Design And Ownership

- **One owner per fact and logic:** services own facts; Manager derives from them and holds only its own bookkeeping. Model variants as data tables, not ad-hoc branches. UI components own their logic via props. Check whether an existing owner fits before adding a file, store, composable, or flag; split files by concept (not layer) when mixed — ownership beats fewer files.
- **Stock tools over custom code:** render config for stock tools (Traefik, Telegraf, Vector) before writing custom agents. Keep workers minimal and manager code simple over micro-optimizing memory.
- **Machinery must earn its place:** judge complexity as the global rules say. New saved state, a flag, a record field, a failure type or a special path needs level 1 or 2 of [how much a failure deserves](#core-context-to-preserve) to justify it.
- **Weigh a finding before fixing it,** whoever reports it: (1) work out what happens from the code, and stop if it follows the [behaviour patterns](#core-context-to-preserve) and does no level 1 harm ([docs/scenarios.md](docs/scenarios.md) may describe it, but records what happens, not what is right); (2) find its cause and what else shares it; (3) ask how much it deserves; (4) look for something to remove before adding; (5) propose to change the code or, seldom, the pattern.
- **A rejection leaves no exception behind.** If a finding is rejected, the rules, docs or code must show why, so that the next review rejects it by itself. Simplify the code or clarify the principle that covers it; never add a rule for the one case, or keep a list of accepted findings anywhere. Warn the user before going on when a rejection would skip this, whether they ask for it in conversation or it comes up while implementing something agreed.
- **Clean code beats a small gain:** skip minor cosmetic tweaks or fragile optimizations requiring awkward machinery (character-width math, measured-height offsets); explain why and offer a clean partial option if one exists.
- **Clean user-facing artifacts:** keep internal dev history (sprints, trackers, "was X before") and manual upgrade steps out of docs, UI text, and release notes (only migration steps name the schema version they convert from; release notes follow `.agents/skills/release-notes/SKILL.md`).

### Testing And Verification

- **Verification matches the change:** run backend paths against stubs or the dev image and report what ran. Render UI layout/colour changes in headless Chrome against built CSS instead of guessing from classes. Leave real S3, Cloudflare, backup, and Railway flows to the user's live testing and note what remains.
- **Unit tests cover Sage's own behavior:** test pure logic (decision tables, retries, parsers) and real local state (SQLite, files). Mock external services only to supply scenarios and assert behavioral outcomes (including that forbidden calls don't happen) — don't write brittle tests that mirror internal mock call sequences. Skip adding tests for areas the backlog marks for rework.
- **Never park a failing test:** no `xfail` or `skip` to keep CI green (`skip` is only for missing host tools). Fix bugs a test uncovers or leave it failing.

## Build And Verify

**Run all CI checks for affected modules before hand-over.** Backend-only changes require backend checks, UI-only changes require frontend checks, and changes affecting both modules or their shared contracts require both. Documentation-only changes need no CI. Fixers rewrite without failing, so run the check commands.

- **Backend (from `app/`):** `ruff check`, `isort --check-only .`, `autopep8 --diff --recursive --exit-code .`, `pytest` (fix: `autopep8 --in-place --recursive .`, `isort .`; run: `python main.py`).
- **Frontend (from `ui/`):** `npm run format:check`, `npm run lint`, `npm run build`, `npm run typecheck:tests`, `npm test` (fix: `npm run format`, `npm run lint:fix`; run: `npm run dev`). Both `build` and `typecheck:tests` are required (`build` skips tests; Vitest skips typechecking).
- **Local dev stack (`docker-compose.yml` is dev-only):** `docker compose up --build --watch`.

## Skills

The engine review and the scenario catalog read the code through scripts that know some names and paths. When a change adds an outside service, a folder directly under `app/` or a new way to start work, or renames or moves the queue, the scheduler or the task names, check their `Refine this skill` sections and propose the update.

- Release notes: [.agents/skills/release-notes/SKILL.md](.agents/skills/release-notes/SKILL.md).
- Engine soundness audits (user-invoked): [.agents/skills/sage-engine-review/SKILL.md](.agents/skills/sage-engine-review/SKILL.md).
- What happens in every scenario, kept in [docs/scenarios.md](docs/scenarios.md) and a file for each category (user-invoked; other work needn't keep them up to date): [.agents/skills/scenario-catalog/SKILL.md](.agents/skills/scenario-catalog/SKILL.md).
- Code audit against the rules, one heading of them at a time (user-invoked): [.agents/skills/audit-codebase/SKILL.md](.agents/skills/audit-codebase/SKILL.md).
- Bug hunt, which runs the three above over all of Sage in threads of their own (user-invoked): [.agents/skills/bug-hunt/SKILL.md](.agents/skills/bug-hunt/SKILL.md).

## Agent Memory

Locate the private memory repo in this order (ask the user and wait if not found), then follow its `rules.md` and `sage/memory/MEMORY.md`:

1. Path of `rules.md` in your context, if global rules loaded.
2. A workspace directory holding `rules.md`.
3. Two levels above `autoMemoryDirectory` in `.claude/settings.local.json`.
4. A sibling folder named `memory` holding `rules.md`.
