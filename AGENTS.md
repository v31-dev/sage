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
- **Cold vs. hot config:** the manager runs userspace Tailscale (`app/entrypoint.sh`) and serves the UI only at `https://<TS_NAME>.core.<DOMAIN>`. Required env vars (`TS_AUTH_KEY`, `TS_NAME`, `ENCRYPTION_KEY` — immutable after first boot, `DOMAIN`, `CLOUDFLARE_API_TOKEN`) are cold config changed by restart, converging workers by stamp. Optional services (S3, notifications) are hot config in the UI (`Setting` table).
- **Worker ownership:** workers are added manually and stamped with their owning `Instance`; foreign workers are refused.
- **Queue vs. CRUD:** long or remote-touching operations run through the in-memory operation queue (`app/utils/queue.py`). Local entity CRUD is an instant route-side DB write, except where remote work is needed (`add_worker`, `remove_worker`, `delete_container`, and S3 cleanups on backup/volume/application delete).
- **Application vs. Container:** Application owns shared config/membership and exposes active/total counts only (no application status). Container owns lifecycle, status, and target evidence. Bulk actions (Deploy all / Stop all / volume Backup all) admit all-or-nothing in both API and UI.
- **Automatic upgrades:** from 0.1.3 on, breaking changes ship with automatic migrations (`PRAGMA user_version` + convergence); see [app/AGENTS.md](app/AGENTS.md#migrations). Breaking changes don't constrain design, and intermediate dev states need not run.
- **Eventual-consistency lag (~1 min) & recovery posture:** state changes are infrequent; Sage converges via observations and periodic passes. The allowance is a reason not to build machinery for per-second precision, never a reason to accept a worse design. Logic must remain sound irrespective of load (scaling is vertical or additional instances), with single faults self-recovering automatically within a ~5-minute cap; for stacked multi-fault or disastrous scenarios, failing visibly and relying on operator recovery (Retry, Resync, Discover, or manual cleanup) is accepted over complex containment machinery.
- **Integrity first:** work that can lose/corrupt data or committed state, leave a target contradicting its record, or deadlock/wedge the Manager is held strictly to scopes and restart recovery. Best-effort housekeeping, notifications, and telemetry (cleanup, retention, summaries, release checks, metrics) corrupt nothing if lost, delayed, or repeated and simply wait for their next trigger — while still never overlapping writers of what they touch.

## Architecture Map

| Path | Purpose |
| --- | --- |
| `app/` | Python/FastAPI manager backend (`entrypoint.sh`, `main.py`, `api*.py`, `routes/`, `templates/`) — see [app/AGENTS.md](app/AGENTS.md) |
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

- Release notes: [.agents/skills/release-notes/SKILL.md](.agents/skills/release-notes/SKILL.md).
- Engine soundness audits (user-invoked): [.agents/skills/sage-engine-review/SKILL.md](.agents/skills/sage-engine-review/SKILL.md).
- Code audit against the rules, with a checks catalog (user-invoked): [.agents/skills/audit-codebase/SKILL.md](.agents/skills/audit-codebase/SKILL.md).

## Agent Memory

Locate the private memory repo in this order (ask the user and wait if not found), then follow its `rules.md` and `sage/memory/MEMORY.md`:

1. Path of `rules.md` in your context, if global rules loaded.
2. A workspace directory holding `rules.md`.
3. Two levels above `autoMemoryDirectory` in `.claude/settings.local.json`.
4. A sibling folder named `memory` holding `rules.md`.
