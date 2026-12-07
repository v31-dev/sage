# AGENTS

This is a living project-context file for AI coding agents. Keep it concise, current, and focused on durable rules that should survive across sessions, handoffs, and context compaction.

## Start Here

- Read [README.md](README.md) in full, and [app/AGENTS.md](app/AGENTS.md) and [ui/AGENTS.md](ui/AGENTS.md), at the start of every session.
- Read the relevant files under [docs/](docs/) before proposing or making changes.
- Treat `README.md` plus the focused docs as the primary project context.

## Project Summary

Sage is a lightweight manager-and-workers micro-PaaS that uses Tailscale for node connectivity, Cloudflare (required) for the domain, DNS and tunnels, Traefik for ingress, Vector for worker logs (the manager stores its queued tasks' lines in-process; its other lines are in stdout, for `docker logs`), Telegraf for worker metrics and container state (the manager self-collects its own container metrics in-process), SQLite for persistence, APScheduler as a cron/interval trigger feeding an in-memory operation queue, and Vue 3 for the UI.

"Other products" or "competitors" means Dokploy, Coolify, Dockhand, Dockge, CapRover and the cloud PaaS offerings (Railway, Render, Heroku, Fly.io and the like): when planning a feature, look at how they do it.

## Core Context To Preserve

These facts hold on every task:

- Manager plus workers over Tailscale is the core architecture.
- Where things run: the manager runs anywhere Docker runs (a laptop, a PaaS, a VM) and needs nothing else; keep it free of host dependencies. A worker is a hardened, bare VM with Docker, dedicated to Sage with no other applications on it, so don't design for workers shared with other software.
- Sage is sized for one customer and one domain: about 10 workers and 50 applications, on machines from 1 core and 1 GB up to about 4 cores and 8 GB. Another landscape runs another Sage; replicas and horizontal scaling are not a goal, and no design is built for beyond this.
- Authentication is out of scope for now: the tailnet and the hosts are assumed secure. The manager API/UI has no login and is reached only over the tailnet, whose policy is the only gate. Don't add login or access control, secret masking, ingestion or agent tokens, agent authentication or SSH host-key pinning unless asked, and keep the README stating that there is no login. Hardening that is not authentication (least-privilege containers, file modes, network isolation) is fine.
- The manager is a single container with its own userspace Tailscale node (`app/entrypoint.sh`). Required env vars: `TS_AUTH_KEY`, `TS_NAME`, `ENCRYPTION_KEY` (can't change after the first boot: startup refuses a different one), `DOMAIN`, `CLOUDFLARE_API_TOKEN` (the Cloudflare account is the one holding `DOMAIN`'s active zone); changing them is a restart, and startup converges workers by stamp. Workers are added by hand (hostname or Tailscale IP); each records the owning instance (`Instance` row) in its `revisions/owner` stamp, and another Sage's worker is refused (it has to be deleted from that Sage first). S3 and notifications are optional UI settings (`Setting` table). Startup sets up the domain and the manager's certificate before serving (retries, then exits); the UI is only at `https://<TS_NAME>.core.<DOMAIN>`.
- Configuration split: required env vars are cold config the core depends on (Tailscale, Cloudflare, `ENCRYPTION_KEY`) — changing one is a restart. Optional services that don't break the core when missing or wrong (S3, notifications) are hot config, edited in the UI and applied at runtime.
- Long or remote-touching operations run through the Manager's in-memory operation queue (`app/utils/queue.py`); entity CRUD is an instant route-side model write, except where it needs the remote side: `add_worker`, `remove_worker` and `delete_container` are queued, and `delete_backup`, `delete_volume` and `delete_application` queue their S3 cleanup.
- Upgrades are automatic from 0.1.3 on: a change an existing install can't take as it is ships with its migration (database steps by `PRAGMA user_version`, convergence for what Sage keeps on workers, in the store and in Cloudflare), and release notes carry a manual step only in an emergency the migration can't solve. The rules: [app/AGENTS.md](app/AGENTS.md#migrations).
- State changes (deploys, routing, workers) are infrequent: Sage reacts to them and corrects the config, and up to a minute of lag is fine. Clean design still comes first; the allowance is a reason not to build machinery for per-second precision, not a reason to accept a worse design. It holds for a user's request too: a fact an observation already keeps (the tailnet's machines, a worker's state) is read from its owner's memory, even when a live lookup would see a change from the last few seconds.
- Integrity is the priority. What can lose or corrupt data or committed state, leave a target contradicting its record, or stop the Manager working until someone acts, is held to every rule here: a task doing it is resumed or recovered after a restart, and its writes are kept apart by scopes. A run of housekeeping, notifications or telemetry (cleanup, retention, summaries, the release check, metrics) that is lost, delayed or repeated corrupts nothing, so it is accepted and waits for its next trigger; such work still never overlaps a writer of what it touches.

After compaction, reread the relevant `docs/` page before continuing.

## Architecture Map

| Path | Purpose |
| --- | --- |
| `app/entrypoint.sh` | Container entrypoint: starts the manager's userspace `tailscaled`, then the manager process |
| `app/main.py` | Starts the health check first, then the main API, vector ingestion API, and APScheduler scheduler |
| `app/config.py` | Locations, endpoints and timings; read as `config.NAME` where used so tests can override them |
| `app/tests/` | Backend unit tests (`pytest` from `app/`); `conftest.py` provides the `data_dir`, `db` and `register` fixtures |
| `ui/tests/` | UI unit tests (`npm test` from `ui/`, Vitest and happy-dom), in the layout of `ui/src/`; `ui/vitest.config.ts` holds the config |
| `app/api.py` | Main FastAPI application |
| `app/api_ingest.py` | Worker ingestion FastAPI application: Telegraf reports and Vector logs |
| `app/api_health.py` | Health check FastAPI application, the one server on the container's own network |
| `app/routes/` | API route handlers |
| `app/services/` | Singleton service layer |
| `app/services/manager/` | Manager singleton (mixins): the operation orchestrator |
| `app/services/db/` | Peewee models, storage fields, encryption, DB bootstrap and the migration runner (`migrator.py`); `data.db`'s baseline and steps in `migrations/`, a module each, as each package owning SQLite files keeps its own |
| `app/services/applications/` | Project, Application, Volume and container-placement commands, their value rules, deploy input capture, lookups, the application and project payloads and update publication |
| `app/services/domains/` | Domain commands, routing config, artifact names and route listing, host and origin derivation, a Domain's callers (its file on each worker, their fingerprints and the aliases), the pure apply-status decision, discovery's services, files and fingerprint, and update publication |
| `app/services/workers/` | Worker row commands (add with a subdomain, subdomain change, removal), the `Workers` owner of setup outcomes and applied certificates, the worker state and payload, infrastructure rendering and its fingerprint, and the pure worker status and reboot decisions |
| `app/services/history.py` | Container and worker event append, task parts and history retention |
| `app/services/backups/` | Backup key policy (archives by volume and placement id), the catalog's reconciliation with the configured store, Backup row commands, download links and the backups' payload |
| `app/services/containers/` | Container target record (types, codec, listing), placement names and labels, deployment rendering, the `Containers` owner of each placement's last record read, the runtime read from reports, the state and payload a page shows, and the pure status decision |
| `app/values/` | Pure name, origin, security header and multiline key/value rules |
| `app/scheduler.py` | APScheduler cron/interval triggers that enqueue operations |
| `app/utils/queue.py` | In-memory operation queue (scopes + single-dispatcher) |
| `app/utils/executor.py` | Thread-pool lanes + context-preserving offload helpers |
| `app/templates/` | Generated manager and worker runtime files |
| `app/utils/` | Logging, API helpers and independent mechanics |
| `ui/` | Vue 3 frontend |
| `docs/` | Human-facing project docs |

## Working Rules

1. Preserve the manager/worker architecture and existing operational assumptions.
2. Sage is in development, so every change is the final state of the code, and the no-history rule for comments holds for docs, this file, release notes and UI text too: no dates, sprint or milestone names, "was X before" or migration steps. The one exception is a migration step, which names the version it converts from.
3. One owner per fact and per piece of logic. A service class owns its facts and the Manager mixin derives from it; the Manager itself holds only its own bookkeeping (what it decided or asked for: check results, the worker list with the reboots it asked, the stack repairs it started), and a per-worker entry goes when the worker is removed or its time is up; variants are data (a table or config tuple such as `CHANNELS`, `APPLYING_TASKS`, a menu item's `indicator`), not special cases in code; a UI component owns its logic end to end (props, not slot plumbing or a separate composable). Before adding a file, store, composable, flag or special case, check whether an existing owner can hold it, and when something general appears, scan for its other users. A new setting, field, status or channel should touch one place. A file that mixes concepts is split by concept, not by layer, even when that adds files; where ownership and fewer files pull apart, ownership wins.
4. Verification matches the change. Backend: run the code path against a stub or in the dev image and report what was run. UI: when alignment or colour is the point, render it (headless Chrome against the built CSS) instead of reasoning from classes. The user live-tests S3, backup, Cloudflare and Railway flows, so don't build mock S3 servers; say what is left for live testing.
5. Unit tests cover Sage's own code. Every external service (Cloudflare, S3, Tailscale SSH, Docker, ACME, Discord) is replaced by mock data that feeds the code a situation: a failure, a slow answer, a response shape the service documents, or a scenario that does not depend on the service's behaviour. A test asserts a decision our code makes, not what the mock was told to say; if the mock already holds the expected value, the test is not written. The good targets are pure logic (retry policy, classification, decision tables, parsers) and real local state (SQLite, files). What a service really does is left to live testing against the real services: which calls Sage makes to it, in what order and with what parameters, is not unit-tested against a mock but covered by live integration tests. Don't add unit tests for an area the backlog says will be reworked; its tests come with the rework, and ask when unsure.
6. Clean code beats a small gain. A minor cosmetic fix or a jagged optimization that needs machinery (widths computed from character counts, offsets kept in step with a measured height) is left alone, in the UI and the backend alike: say it isn't clean, name the clean partial option if there is one, and don't build it.
7. A stock tool comes before custom code. If an existing tool or a library's built-in behaviour does the job, use it and render its config; a custom agent is the last resort, above all for secondary concerns like logs and metrics. Keep what runs on a worker minimal, treat the manager's cost (CPU, memory, requests per worker) as the budget, and prefer simple code that is easy to maintain over squeezing out memory.
8. A bug a test finds is never parked: no `xfail`, `skip` or any other marker that keeps the suite green. Record it in the todo item, then fix it in the same change, naming the production change to the user, or leave the test failing so nothing merges over it. `skip` is only for a test that cannot run on the machine, such as a missing tool.
9. Every resource operation declares its preconditions, intended outcome and failure/recovery outcome before effects. Failed pre-checks create no lifecycle changes or reconciliation intent. Execution and restart recovery use the same recorded contract under current resource authority. A successful intentional action commits a new clean state and supersedes the prior failed action on that resource; history retains the failure. Maintenance preserves committed intent and cannot clear an unrelated failed user action. Observations alone do not authorize starting a container.
10. Store Sage-managed user configuration in the database. What Sage did on a target is recorded on the target: its ownership, an operation in progress with its baseline, and what was applied. A request accepted before it reaches the target is kept and resumed by the database until its outcome: a container's from its start (`Container.intent`), a worker's removal from its request (`Worker.removing`); one still queued when the Manager exits is cancelled: a user's request that never started wrote nothing, so its loss is accepted and left to the user to ask again, and what it superseded or cancelled stays as it was left, while work that started is resumed from its intent (a request it cancelled while running included, like one the restart cut off) or recovered from what it recorded on its target; the Backup table is the store's catalog, never resumed. Rebuild live operational facts in memory from system observations and derive consumer decisions from those facts. A scope names one resource Sage writes, and every writer of that resource holds it; each data kind and scope is in [Resources and scopes](docs/operations.md#resources-and-scopes). Give durable apply/recovery evidence its own explicit owner and contract. Use the same resource reconciliation after startup, worker reconnect and platform restore. A normal Manager restart (no upgrade, restore or migration) does not break the steady state: a write that depends on several sources waits until each is known, and a fact not known yet is never read as a bad one. Outside the steady state some downtime is expected, but bounded: after a restart and while running alike, a fact not known yet holds back the others and convergence for a couple of minutes at most, and a source that keeps not answering becomes known from its history (missed checks, a report's age, with the Manager's start as the marker before a first report). The source's own owner shows that state, and what the source alone could tell stays not known without a bound and changes nothing that depends on it: a worker that answers but no longer reports is the worker's error, not its containers'.
11. The DB owns configured resource membership. Reconcile orphaned artifacts through their resource owner after establishing Sage ownership and the absence of a configured owner; remote leftovers do not recreate deleted configuration.
12. Application owns shared configuration and container membership; each Container owns its lifecycle, status and target evidence. Application views show counts such as active/total, with no application status. Deploy all/Stop all dispatch independent container operations, admitted exactly when every container would admit its own request (else refused whole, in the API and the UI); Deploy all shares one frozen input snapshot. Configuration drift marks the affected container dirty and does not by itself stop it.
13. Zero downtime is not a requirement. After preconditions pass, container deployment stops its target before build/pull/apply and proceeds only after stop is confirmed. Failure reports error and does not automatically restore or roll back to an older deployment.
14. Breaking changes don't constrain a design: existing installs are the automatic migration's and the release notes' concern, and the dev instance isn't started until a logical unit of work is done, so states between steps need not run.

## Build And Verify

Backend commands from `app/`:

```bash
ruff check
autopep8 --in-place --recursive .
isort .
pytest
python main.py
```

Frontend commands from `ui/`:

```bash
npm run format:check
npm run format
npm run build
npm run dev
npm test
npm run typecheck:tests
```

A backend change passes `ruff check`, `isort --check-only .`, `autopep8 --diff --recursive --exit-code .` and `pytest` before hand-over, as CI runs them: the fixers above rewrite files without failing, so they don't show what CI rejects.

A UI change passes `format:check`, `build`, `typecheck:tests` and `npm test` before hand-over, as CI runs them: `build` type-checks `src/` only, and Vitest doesn't type-check.

Local dev stack (`docker-compose.yml` is dev-only; deploying the image is in the README):

```bash
docker compose up --build --watch
```

## Release Notes

Skills live in `.agents/skills/`; each has a relative symlink at `.claude/skills/<name>`, where Claude Code finds them, added with the skill.

How to write release notes is in [.agents/skills/release-notes/SKILL.md](.agents/skills/release-notes/SKILL.md).

## Documentation Rules

- Keep `README.md` as the simple top-level entrypoint.
- Put detail in `docs/` when a topic grows beyond a quick summary.
- How the project works goes in `docs/`, for people. What an agent must do or avoid goes in the `AGENTS.md` that owns it: this file for the whole repo, [app/AGENTS.md](app/AGENTS.md) or [ui/AGENTS.md](ui/AGENTS.md) for a module.
- Update the owning `AGENTS.md` when durable architecture, workflow, or agent-facing constraints change.
- Keep transient implementation notes out of `AGENTS.md` files; use issues, comments, or focused docs instead.

## Agent Memory

Agent memory, the todo tracker and the global working rules for this project live in a separate private memory repo. Its path differs per machine, so find it in this order:

1. The path of `rules.md` in your context, if the global rules loaded.
2. The session's working directories, if the user added it to the workspace: a folder holding a `rules.md`.
3. `autoMemoryDirectory` in `.claude/settings.local.json`: the repo is two levels above that folder.
4. A folder named `memory` beside this repository, holding a `rules.md`.

All work in this repo is tracked in the memory repo. If you can't find it, ask the user to add it to the workspace or give its path, and wait before starting the task.

At the start of every session, read its `rules.md` and `<memory repo>/sage/memory/MEMORY.md`, then the relevant indexed notes. Reading the rules and index initializes the session for any agent; keep notes and todos in the memory repo using file operations. This repo is the only store for persistent agent memory and todos; do not use a separate client memory store.

If this machine's link is missing or stale and the memory repo is in the workspace or the user gave its path, follow Recovery in its `README.md`. If you found it any other way, tell the user in one line and carry on, tracking the work there.
