# AGENTS — app (manager backend)

Durable backend invariants and non-obvious traps. Read root [../AGENTS.md](../AGENTS.md) first; core backend architecture lives in [docs/backend.md](../docs/backend.md) and system architecture in [docs/architecture.md](../docs/architecture.md).

## Networking (userspace Tailscale)

- Inbound tailnet traffic lands on `127.0.0.1:<port>` inside the manager container. Bind internal-only listeners to `127.0.0.2` or a unix socket — never `0.0.0.0` or `127.0.0.1`.
- The container has no tailnet route: worker SSH uses `tailscale nc` (`asyncssh` `proxy_command`), workers push HTTP to port 9001, and internet calls (Cloudflare, S3, ACME, GitHub, webhooks) go direct.
- Pooled worker SSH connections serve all tasks on that worker: evict only on `LOST` or command-start timeout (`SSH_COMMAND_START_SECONDS`); execution timeouts and other errors end only their own command, and keepalive closes dead connections. Every remote command runs inside a transient systemd unit (`sage-worker`, `sage-prune`, `sage-build`, `sage-container-<id>`, or ephemeral `sage-cmd-*`), and cooperative `CancelToken` cancellation stops the active unit under a shield before raising `TaskCancelled`.
- A command or upload on a worker runs only on its own machine: the tailnet's machine with its name and recorded ID (`match_machine`), whose owner stamp, read there ahead of each, names this Sage, this worker and that ID (`owner_check`). Only reading the stamps and a setup's claim, which writes that one, go without the second (`unclaimed`).
- Stage worker temp files in `config.WORKER_TMP_DIR` (`sync_file` writes atomically) with explicit file modes (`0o600` secrets, `0o700` scripts, `0o644` default) — Tailscale SSH ignores directory modes. Put manager temp files in `config.TMP_DIR`, never the system temp dir.
- Put every manager HTTP/ASGI server behind `RefuseOtherSites` (`utils/api.py`), the single owner of origin checks.

## Code Layout

- Entrypoints: s6-overlay (`s6/`) starts userspace `tailscaled`, then `join_tailnet.sh`, then the image's command, `main.py`, which starts `api_health.py`, `api.py`, `api_ingest.py`, and `scheduler.py`. Read settings via `config.NAME` (`app/config.py`) so tests can override them.
- Resource packages (`services/applications`, `containers`, `domains`, `workers`, `backups`) split by role: `commands.py` (DB writes/validation), `decisions.py` (pure functions of explicit facts), `state.py` / `targets.py` / `payload.py` (observed memory & payloads), `rendering.py` / `config.py` (external artifacts), `updates.py` (topic publication).
- Manager mixins (`services/manager/`) own workflows only (`request_*`, task bodies, readers). They may read a decided view to trigger work, never override its output or recompose a decided question from raw facts — shared questions belong in `decisions.py`.
- Routes hold no policy: call the command or `request_*`, return the reader's payload or task id, and let `app/api.py` map standard errors.

## State & Resource Lifecycle

- **State placement:** DB owns user config, configured membership, and accepted intent; targets own ownership, in-progress, and applied records; memory owns live observations. Reconcile orphans only after verifying Sage ownership and DB absence, and delete a container's or a volume's data only if it was placed since the last platform restore — remote leftovers never recreate deleted config.
- **Operation contracts:** pre-checks run before effects (failed pre-checks make no lifecycle changes). Execution and restart recovery share one contract. A successful user action supersedes a prior failure (history retains it), except a [possibly incomplete volume restore](../docs/volume-backups.md#if-a-restore-does-not-finish), which needs explicit acknowledgement. Maintenance preserves committed intent. Observations alone never authorize starting a container, and missing ones never authorize changing it ([behaviour patterns](../AGENTS.md#core-context-to-preserve)).
- **Restarts & steady state:** an accepted task is stored, unless it runs every few minutes, and one an exit cut off, queued or running, is interrupted at the next start and never runs again: only a new task does its work. What a container was asked resumes from its persisted intent, and started work recovers from target records. Share one reconciliation path across startup, reconnect, and restore. Normal restarts wait until required sources are known — never treat unknown as bad.
- **Bounded unknown:** for discovery and routing, unknown facts hold back convergence for a couple of minutes at most (a container is left alone for as long as its worker is out of contact); unresponsive sources become known from history on their own owner. Unreported downstream facts stay unknown without altering dependents (e.g., a reporting failure faults the worker, not its containers).
- **Deploy behavior:** Deploy all shares one frozen snapshot. Config drift marks a container dirty without stopping it. A Git Deploy waits for its separate build task and uses the image by digest. Zero downtime is not required. Pull before stopping (a failed pull leaves the container running), then stop and verify before applying. Apply failures report error without auto-rollback. [Restart recovery](../docs/backend.md#deploy-after-a-manager-restart) checks request identity before retrying and resumes only matching inputs, and builds again only for a build that was interrupted.

## Services, Locks & Updates

- Services are thread-safe singletons on `services/base.py`.
- **Strict one-way lock order:** `Fact` lock → queue lock, for reads only (nothing runs under the queue lock, and no `Fact` ever mutates or enqueues on `TaskQueue`).
  - The queue's own admission lock comes before its queue lock and is held over one local transaction, so an enqueue can wait for another's write and raises when its own fails. Whatever adds, starts or removes a waiting task or changes the queue's state takes it; a task's end is stored before it leaves the queue.
  - Service locks and DB transactions guard memory, the DB and the local files they own (certificate files, log and metrics shards) — never hold across external I/O (network, SSH, subprocesses), enqueues, `Fact.check()`, or publishes.
  - `Fact` callbacks run under the `Fact`'s lock: they never check another `Fact`, never call `request_*` or `wake_routing`, and never acquire the queue lock — they only publish updates and, until Monitoring turns them into rules, record health/offline observation events and notices.
  - A `Fact`'s computation and callback run under its lock, mostly on the event loop (queue hook, report route, observations): they read owners' memory and local SQLite, never external I/O or subprocesses.
  - A raising `Fact` callback is retried next check — advance internal baselines (`previous`) only after effects succeed and keep repeated work idempotent.
- Refresh DB- or settings-derived memory wherever its source is replaced (settings save, platform restore).
- Routes, `request_*` admission, and `GET /api` (`info` topic) decide from owners' observed memory — never synchronous external I/O or subprocess calls (the one exception, the presigned backup download link, is `SYNC_IO_ALLOWLIST` in `tests/test_engine_invariants.py`).
- Topics recompute when a source fires; owners fire only on diffs. Socket.IO is for async/external updates only; REST routes always return complete payloads ([Pushed Updates](../docs/architecture.md#pushed-updates)).

## Database & Commands

- SQLite runs in WAL mode, opened lazily at `config.DB_PATH` on startup (importing models touches no disk).
- Models declare schema, codecs, and constraints only — no cross-resource side effects in save hooks or signals.
- Resource commands (`services/db/writes.py`) run in their own non-nested `db.atomic("IMMEDIATE")` transaction, re-fetch by id, merge explicit keys, and publish only after commit.
- Raise `ValueError` (400), `LookupError` (404), or `utils.errors.Conflict` (409) with UI-ready messages ([ui/AGENTS.md](../ui/AGENTS.md)); let unexpected errors surface as 500.
- Share pure rules/codecs in `services/db/fields.py`, `services/db/encryption.py`, and `values/`; importing them never initializes encryption or exits.
- Name external artifacts (worker files, markers, DNS comments, S3 archives) by durable resource ID (opaque ID or worker hostname), never mutable names or numbers. Target evidence must match both `Instance.id` and `Instance.state_generation`.
- Retries go through `utils.retry` (`retry`, `retry_async`, `is_transient`, honoring `retry_after_seconds`): single-call retries re-send the call; multi-step/batch retries must preserve completed steps and treat already-reached goals as success.
- Live DB (`data-gitignore/data.db`) is strictly read-only (`sqlite3.connect('file:...?mode=ro', uri=True)`); copy to scratch space to test writes.

## Operation Queue & Scheduler

Core queue mechanics live in [Operation Queue](../docs/backend.md#operation-queue).

- All remote/long concurrency runs through `TaskQueue` (`utils/queue.py`). Routes and scheduler triggers call Manager `request_*` functions; only `main.py` imports `scheduler`.
- **How a task is stored belongs to its name, never to who asked for it:** `TASK_NAMES` gives each its `Store`. Every step is required by default (`REQUIRED`); best effort (`BEST_EFFORT`) for corrective work that is safe without a record; only on failure (`FAILURE`) for what runs every few minutes. Work that needs both gets two names on one key, as a reconcile pass and the `apply_*` a change asks for.
- Register task names (`TASK_NAMES`) and scope roots in `services/manager/queue.py` and lanes in `utils/executor.py`.
- **Keys vs. scopes:** admission compares **keys** (`DEDUP`, `REPLACE`, `REVISE`, `QUEUE`); mutual exclusion is strictly **hierarchical scopes** (FIFO on conflict; non-conflicting tasks run concurrently). Use `add_tasks` for all-or-nothing bulk admission, and its `after` for a task that waits for another admitted with it.
- `refused_by` and `cancels` match by `(name, key_prefix)`, never by scope. Queue readers identify tasks by key/scope/name, never `params`; only `_ask_again` reads them, from an interrupted task's stored row.
- **Scope coverage:** every writer to Sage-managed state holds the resource's package-built scope, except: (a) the queue's exclusive entry (`restore_platform`) or bootstrap before the queue starts; (b) in-memory observations or consumer state written under an owner's lock/revision guard where the next periodic pass corrects a stale write; or (c) local DB writes that re-fetch, merge and commit in one `IMMEDIATE` transaction, local side stores/disposable files serialized by their own thread, lock, or transaction, or best-effort stateless calls touching no shared managed artifact (e.g., isolated probe markers, summary notifications). Hold both sides when mutating a two-root or sibling-scope resource (single side only removes). Re-verify scopes built from mutable bindings at task start before I/O. Never release a scope while children still run.
- **Lanes:** every scoped task runs on `main`; `common` (1 thread) is only for scopeless housekeeping. Never rely on lane size for mutual exclusion.
- **Task lifecycle:**
  - `Container.intent` follows the task that does it: `save_tasks` sets and clears both in one transaction (`follow_task`), and an interruption leaves the intent. Never write it from a request or a task body.
  - Pass IDs/flags in `params` and frozen snapshots/sessions in `inputs` (never ORM objects). Re-fetch rows and re-check observations at task start (missing rows/stale observations return quietly; refused pre-checks record as rejected).
  - Use `DEDUP` for identical repeats or work backed by a periodic pass; use `REPLACE` when a change must run after an in-flight task.
  - Only idempotent tasks may be asked again after an interruption (`_ask_again`): the first may have finished, and the new one runs at any later time, so its stored `params` have to name exactly what it acts on. Any other one-time action goes in `ONE_TIME` alone, which tells of it.
  - Trigger follow-ups from task completion, post-check observation helpers (outside `Fact` locks), or scheduled passes — never from `Fact` callbacks.
- **Pause, restore & stop:** while not `running`, `app/api.py` rejects non-GET mutations with 503 (except pause/resume), and `POST /api/backups/{backup}/restore` refuses with 409 while any other change is in flight (`CHANGES`). Any mutating route outside `app/api.py`'s gate (e.g. `api_ingest.py`) that awaits before writing must re-check for a concurrent restore right before the DB write. On `SIGTERM`, `stop_tasks()` drops pending tasks and cooperatively cancels running tasks (except a running platform restore, and a task past `finish_on_stop()`: a volume restore replacing files, a Deploy stopping the old version) via `CancelToken(shutdown=True)` so worker units stop cleanly and SQLite checkpoints before exit.
- **Scheduler traps:** budget recurring external calls (list once, write on drift). APScheduler `from_crontab` uses `0 = Monday`, while `croniter` volume crons use `0 = Sunday`. Keep `dispatch_tick` `async`.

## Async & `task_id`

- `task_id` propagates via `ContextVar` (`utils/logging.py`) and executor helpers copy context — never pass `task_id` as a parameter.
- Offload blocking I/O via `utils/executor.py` (`run_in_executor_with_context`, `submit_with_context`), never `asyncio.to_thread()`. Tasks inherit their declared lane.
- Never block a sync task on its own lane pool (deadlocks single-worker lanes); fan-out parents must be `async`.
- Keep lightweight SQLite reads/writes inline; offload heavy file I/O (bulk writes, backup/restore copies, encryption) and commit in one `db.atomic()` transaction.

## Migrations

Mechanics live in [docs/development.md](../docs/development.md#migrations).

- `data.db` tracks `PRAGMA user_version` (baseline 0.1.3 = 0) with pure-SQL steps `from_schema_<n>` in `services/db/migrations/` — never import latest models. One step per PR; save frozen `schema_<n>.sql` snapshots beside migration tests before editing models.
- Side SQLite files (`logs/`, `metrics/`) recreate empty on mismatch/failure so only `data.db` can halt boot.
- Nothing outside the databases is migrated: worker setup writes its files afresh when their stamp differs, and no code looks for what an older version left. List dropped artifacts in release notes and return manual follow-ups via step actions.

## Testing

- **Fixtures:** `app/tests/conftest.py` provides `data_dir`, `db`, and `register`.
- **Static invariants:** `tests/test_engine_invariants.py` automatically enforces the engine's structural rules (lock/tx purity, no `await` while a query is stepped, `Fact` lock order, no-enqueue `Fact` callbacks and I/O-free `Fact` computations and callbacks, `common` lane scoping, coroutine bodies for the tasks `PRECEDENCE` cancels, `asyncio.to_thread` ban and no `task_id` parameter hiding its context, queue-reader `params` ban, route/middleware/`GET /api`/topic-loader/`request_*` sync I/O ban, served apps behind `RefuseOtherSites`, pure `decisions.py`/db-codec/`values/` modules, schema-only models, no wildcard imports, the scheduler confined to `main.py` and the queue to the Manager, route import boundaries, settings read as `config.NAME` where used, plain UI text in errors and refusals, retries only through `utils.retry` (botocore's off), Manager mixins taking worker and container questions from their owners, quoted `rm` paths and `0o700` scripts on workers, pure-SQL migrations and disposable side stores, `run_in_executor` only in `utils/executor.py`, temp files under `config.TMP_DIR`, listen addresses from `config.py` and an async `dispatch_tick`, and command writes in a transaction with only a stored task setting an intent). `tests/conftest.py` fails an `xfail`, an unconditional skip and a reasonless `pytest.skip()`.
- **Engine & contracts:** exercise real engine classes (`TaskQueue`, reconcilers, decisions) with mocked task bodies, including `tests/utils/test_queue_scenarios.py`. Test cross-layer contracts (UI/API admission parity, restore + cleanup) across both layers.
- **Runtime verification:** test ingress/proxy changes against real TLS uvicorn + dev Traefik with browser-like headers, Vector config against the workers' Vector image ([Vector Config](../docs/development.md#vector-config)), and migrations from populated 0.1.3 DB + every frozen `schema_<n>.sql` (plus refusal cases).
