# Backend

Developer reference for Sage's manager backend (`app/`): core architecture, execution model, concurrency boundaries,
and pushed updates. Feature-specific workflows live in code (`app/services/`), docstrings, and tests.

## Stack And Layout

- **Stack:** Python 3.14, FastAPI, APScheduler + `croniter`, Peewee + SQLite (WAL mode), `httpx` (outbound HTTP),
  `asyncssh` over `tailscale nc`, `boto3` (sync, offloaded), `python-socketio`.
- **Entrypoints:** s6-overlay (`app/s6/`) starts userspace `tailscaled`, joins the tailnet (`app/join_tailnet.sh`) and
  then runs `app/main.py`, which starts `api_health.py`, `api.py` (main API, UI SPA, Socket.IO), `api_ingest.py` (worker pushes on `:9001`), and `scheduler.py`.
- **Configuration & codecs:** `app/config.py` holds paths, endpoints, and timings (read as `config.NAME` where used so
  tests can override attributes). `Database` opens `config.DB_PATH` lazily at startup. Pure codecs and value rules live
  in `services/db/fields.py`, `services/db/encryption.py`, and `values/` with no disk/env side effects on import.
- **Resource packages (`services/<resource>/`):** split by concept (`commands.py` for DB writes/validation,
  `decisions.py` for pure logic, `state.py`/`targets.py`/`payload.py` for observed memory and read models,
  `rendering.py`/`config.py` for external artifacts, `updates.py` for topic publication).
- **Orchestration (`services/manager/`):** mixins composed into the `Manager` singleton own workflows (`request_*`,
  task bodies, page readers) and the operation queue. Services inherit `services/base.py` (thread-safe singleton with
  `RLock`).

## API Surface And Write Boundaries

- **Routes hold no policy:** a route calls a resource command or a `Manager.request_*` method and returns the reader's
  payload or task ID(s). Global handlers in `app/api.py` map `ValueError` → 400, `LookupError` → 404, and
  `utils.errors.Conflict` → 409. A database that can't be written (a full disk, say) is a 503 that says why.
- **Inline CRUD vs. queued work:**
  - Local configuration CRUD (projects, applications, volumes, files, domains, settings, attaching containers) runs
    synchronously in a single non-nested `db.atomic("IMMEDIATE")` transaction (`services/db/writes.py`), publishes
    UI topic changes after commit, and triggers any required follow-up tasks.
  - Long or remote-touching operations (deploy, stop, delete, builds, backups/restores, worker add/remove/reboot,
    domain applies/reconciliation, certificate renewal/distribution) enqueue through `TaskQueue`.
  - Direct route writes do not hold queue scopes; tasks re-fetch rows by ID at start (treating missing rows as quiet
    no-ops) and carry frozen snapshots in `inputs` when needed.
- **Ingest API (`app/api_ingest.py`, `:9001`):** receives Telegraf worker reports (in-memory `WorkerReports`) and
  Vector log batches (offloaded to `LOGS_EXECUTOR` into per-application and request SQLite shards).
- **Origin guard:** every HTTP/ASGI server is wrapped in `RefuseOtherSites` (`utils/api.py`), and production main
  traffic is additionally restricted to the manager's hostname (`OnlyManagerAddress`).

## Operation Queue

`Manager` owns a single `TaskQueue` (`app/utils/queue.py`), which works in memory and stores its tasks. APScheduler (`app/scheduler.py`) is a pure
trigger layer that only calls `Manager.request_*` functions.

- **Task anatomy:** each queued task declares `name` (validated against `TASK_NAMES` in `services/manager/queue.py`),
  `key` (what admission compares), `scopes` (what mutual exclusion compares), `executor` (pool lane), JSON-safe
  `params` (recorded/shown), `inputs` (never recorded/shown — snapshots, sessions), and human-readable `labels`.
- **Keys vs. scopes:**
  - **Admission (`OnConflict`) compares keys only:** `DEDUP` (join pending/running), `QUEUE` (always enqueue),
    `REPLACE` (supersede pending), `REVISE` (refuse `busy` while running, else supersede pending). `add_tasks` admits
    batches all-or-nothing and supports `after` dependencies between tasks admitted together.
  - **Mutual exclusion is strictly scope-based:** scopes are `:`-delimited hierarchies (`worker:<host>` conflicts with
    `worker:<host>:control` and `worker:<host>:workload:container:<id>`, while siblings run concurrently; global roots
    include `cloudflare`, `backup`, `certificate`, `metrics`). A single 1-second `dispatch_tick` starts every
    pending task whose scopes conflict with no running task and no earlier pending task (FIFO on conflict). A task
    waiting on an `after` dependency does not reserve its scopes or hold back later tasks until its dependency leaves
    the queue.
  - **Precedence (`refused_by` / `cancels`) & cooperative cancellation:** directional admission rules matched by
    `(name, key_prefix)` so higher-priority requests can refuse or cancel lower-priority ones without coupling
    unrelated tasks on the same scope. Running tasks receive a `CancelToken` (`utils/cancel.py`) in a `ContextVar`;
    cancellation stops the active systemd unit on the worker (`sage-worker`, `sage-prune`, `sage-build`, `sage-container-<id>`, or ephemeral
    `sage-cmd-*`) under `token.shield()` and raises `TaskCancelled` (`BaseException`), leaving cleanup and commit
    blocks shielded.
- **Persistence:** what runs and waits is decided in memory (`snapshot()`), and a task is stored in the `Task` table as it is
  accepted (`queued`), starts (`running`) and ends (`completed`, `failed` or `cancelled`, published on `task-history`).
  Its name alone says how strictly (`Store`, given in `TASK_NAMES`):
  - `REQUIRED`: every step has to be stored. A request that can't be is refused, and one already waiting doesn't start
    until its start can be stored.
  - `BEST_EFFORT`: corrective work that is safe without a record, such as cleanups and repairs. It runs even when a step
    can't be stored; the next one that can be adds or updates its row.
  - `FAILURE`: what runs every few minutes, such as polling, checks and reconciles. Only its end is stored, with its log
    lines, and only if it failed or was cancelled as it ran.
- **While nothing can be stored:** a task's request, start or end that can't be saved holds back required starts until a save
  succeeds. Every minute, also while paused, Sage tries a write that changes nothing, so it finds a full disk or a locked
  database while idle and goes on by itself once it can write again. Until then every page shows why (`database` in `GET /api`), and a notice is sent to the
  notification channels, repeated every 15 minutes. A locked database blocks the event loop for up to 5 seconds at each try.
- **Interrupted tasks:** a row is history and never goes back into the queue. One that has no end while the queue
  doesn't hold its task is `interrupted`: at a start, every task the last run left, and later (checked every minute) one
  whose end couldn't be stored. The deletion of a backup, or of a deleted volume's backups, is then asked again by a new
  task with the row's params (`_ask_again`). Only idempotent tasks may be: the first may have finished, and the new one
  runs at any later time, so the params have to name exactly what it acts on. One notice names the other one-time
  actions among them (`ONE_TIME`), such as a backup or a restore, which nothing asks for again, and links to the Tasks
  page filtered to what was found then.
- **Locks:** the admission lock covers a decision about the waiting tasks, the transaction that stores it and the change
  in memory, so both agree. The queue lock, always taken after it, guards the memory alone. A tick that finds the
  admission lock taken starts nothing and leaves it to the next one.

### Deploy after a Manager restart

A container's intent (`Container.intent`) is what was last asked of it and isn't done yet: a Deploy, a Stop or a Delete.
It is set in the transaction that stores the request's task as queued, and cleared in the one that stores its end; a
failed Stop or Delete keeps it and is asked again. An interruption stores no end, so whatever still waited or ran is asked
again after the restart, by a new task that takes the intent over. A forced Delete is asked again as an ordinary one.

Deploy all captures the application once, and each container has an intent of its own. With a Deploy's intent, the Manager
saves its task's ID, the fingerprint of the captured inputs (`DeployConfig.content_hash`) and, for Git, the build ID in
`Container.intent_params`. The resolved snapshot can contain secrets and stays in memory.

An operation in the worker's record has the ID of the task that does it. A Deploy is done when the deployment applied
last is that of the task in the intent, or when it is the record's last operation and succeeded or failed. On restart,
that settles it under the current authority, without another deployment. If the Manager exited before adding that outcome
to the container's history, Sage adds it then, with the success notice, unless a later operation has replaced the Deploy
in the worker record.
A previous Deploy of the same configuration cannot settle a new one. If work remains, Sage recovers any
interrupted effects before resuming. It uses the original Git build. One that was cut off too is asked again, once for all
the Deploys that wait for it, and builds the ref's commit as it then is; each Deploy follows once that build succeeded and
its worker reports. A build that failed or was cancelled is not repeated, and its Deploys are cleared.
If Sage cannot verify that the application inputs still match, it clears the request and notifies the operator to deploy
again. When the worker record cannot be read, the Deploy may already have reached its outcome, so recovery clears the
request, stops the container and notifies the operator that a new Deploy is required. Once Sage has matched the inputs
and queued the retry, the usual snapshot rule applies. Later edits apply to the next Deploy. A change to Sage's Compose
template alone affects the applied configuration fingerprint (`deployment_hash`) but leaves the application's input
fingerprint unchanged.

## Pause, Restore And Stop

Queue lifecycle states (`QueueState`: `running`, `paused`, `restoring`, `stopping`). While the queue is not
`running`, `app/api.py` rejects non-GET mutations with 503 (except pause/resume):

- **Paused:** `dispatch_tick` starts no new tasks while running tasks finish. In memory only.
- **Restoring:** the restore route refuses with 409 while any other main-API mutation is in flight (`CHANGES` in
  `utils/api.py`); once accepted, `request_restore` enters `restoring` immediately. Every subsequent mutation and task
  request is refused, already-queued tasks drain, and `restore_platform` runs alone — replacing `data.db` in one copy,
  with a fresh `state_generation` and only its own task row carried over, reloading settings/memory, and triggering startup
  reconciliation in `finally`. If its start, or that of a required task queued before it, can't be stored, it is given
  up instead of refusing every request until it can: the queue runs again, and startup reconciliation follows.
- **Stopping:** the first `SIGTERM`/`SIGINT` (`app/main.py`) stops the scheduler, drops pending tasks,
  cooperatively cancels running tasks with `shutdown=True` so worker units stop cleanly, drains them, closes SSH
  connections, and checkpoints SQLite WAL before exit. It lets finish what is worse cut off: a running platform restore,
  a volume restore that is replacing files, and a Deploy that has begun to stop the old version (`finish_on_stop`,
  `app/utils/cancel.py`). What outlasts the stop grace period is killed. A second signal exits immediately. The tasks it cuts off are interrupted at the next start, as after a kill ("Interrupted tasks" in
  [Operation Queue](#operation-queue)).

## Recovery

Sage acts on what it knows and waits on what it doesn't. Recovery brings a container to a known, honest state first;
what was last asked of it is then asked again. The worker's `record.json` says what was last applied, how the last
action ended and whether an operation is unfinished. The minutely look at every container (`observe_containers`)
compares it with what the worker reports.

These patterns are how Sage is meant to behave, each with an example or two. [Scenarios](scenarios.md) lists what happens
in every case, with ⚠️ and the pattern's number where Sage doesn't follow it.

1. **Act on what is known.** Lost contact means unknown: Sage changes nothing, shows it, and looks again when contact
   returns, however long that takes. The applications on a worker that can't be reached run on, and a container that
   still matches its record is then left alone.
2. **A failure reaches no further than what it touched.** Each resource has its own status, and whatever the work hadn't
   touched stays as it was. A Deploy pulls or builds its image first, so a wrong tag or a failed build leaves the old
   version running; once the old version is being stopped, a failure ends with the container stopped and an error. A
   backup that fails is a failed backup: its container shows a failure only if Sage can't bring it back.
3. **An interruption doesn't change what was asked.** Afterwards, Sage returns each resource to the state last asked of
   it, if it still knows exactly what that was. An interruption is Sage itself being cut off, a worker or its Docker
   restarting under applications that were running, whoever caused it, or Sage's own pause for a backup. A container that
   ran before its worker or its worker's Docker restarted is started again, one you stopped stays stopped, and a Deploy that a restart of Sage cut
   off is asked again, unless its settings changed meanwhile, and so is the build it waits for. A backup or a restore is an
   action, not a state to return to, so it isn't repeated.
4. **A failure is an answer.** Sage tries again only what is harmless to repeat. For the rest, the user decides. Work
   that Sage sees go wrong has failed, also when it loses its worker: the work may be what took the worker down, so a Deploy
   or a build isn't asked again. A Stop, a Delete or a DNS record is tried again until it is done. A container whose
   Deploy failed stays down until you deploy it. One that ended by itself, whatever its exit code, or was stopped by hand on
   its worker, stays down and shows it until you deploy it, also when its worker restarts. A schedule asks again at its next time.
5. **Partial data is never treated as good.** A volume whose restore didn't finish can't be backed up or deployed until
   you acknowledge it.
6. **What can't be trusted is stopped.** That is a container that contradicts its record, such as one running after a
   Stop, or whose last operation has no known end, such as a Deploy that was cut off. The page shows why. A
   container that was only paused for a backup is brought back first, and stopped only if that fails. A stop that can't be confirmed is repeated.
7. **Failed work is told where the user will see it.** A request refused at once needs only its message on the page. Work
   that fails later sends a notice, since you may have left. Sage also reports problems it observes, including a
   container that stops unexpectedly.

Work on a container begins once its record is written. When that fails, as on a full disk, the work fails with the
container left as it was. A Stop, a Delete and a reset stop the container all the same: a
Delete then goes on to remove its files, which may be what frees the disk, and a Stop is asked again until it is recorded.
A start after a restart of the worker or its Docker writes no record before it, since it is harmless to repeat: one that is cut off is done
again, or only recorded if the application runs by then. One that can't be recorded leaves the application running, sends
a notice and is done again. The record holds the start of Docker the container was left running on, the worker's boot ID with
dockerd's process ID (`docker_start`), and a report with another one tells of a restart. A container that has been exited for
`CRASH_SETTLE_SECONDS` under the same Docker ended by itself, and is recorded as failed. Started again by hand, it is recorded as running. Where a worker has no
`/run/docker.pid`, only its boots are known, and a crash isn't recorded.

A backup writes its container's record only when it pauses the container: a scheduled one of a running container whose
volume has no backup command. It tries once to bring the container back and never stops it for good. Recovery tries the same once more (`resume_runtime`).

Before a volume restore removes the first file, its script writes the operation's ID into `restore_incomplete`, a file of
its own beside `record.json`. It is there or it isn't, so it outlasts a record that is damaged or of another format, a
Stop, a recovery and a platform restore, and partial data is never backed up as good. Only the restore's success or an
[operator acknowledgement](volume-backups.md#if-a-restore-does-not-finish), a Stop that names it, removes it.

## Execution Modes, Pools And Logging

Executor pools live in `app/utils/executor.py`:

| Pool | Workers | Purpose |
| --- | --- | --- |
| `LANES["main"]` | 6 | All scoped tasks and observations; blocking I/O (Cloudflare, S3, ACME, `tailscale` CLI, encryption, heavy file I/O) |
| `LANES["common"]` | 1 | Unscoped scheduled housekeeping (log/history/safety-copy cleanup, daily summary) |
| `UPDATES_EXECUTOR` | 2 | Computing pushed Socket.IO state topics off the event loop |
| `NOTIFICATIONS_EXECUTOR` | 1 | Fire-and-forget notification channel delivery, and the notice that the database can't be written |
| `LOGS_EXECUTOR` | 1 | Worker Vector log ingestion and application log markers |

- **Async vs. sync tasks:** async tasks run on the event loop (holding no pool thread while awaiting `asyncssh`) and
  offload blocking leaves via `run_in_executor_with_context`. Sync tasks run on their declared lane pool.
- **Choosing a task shape:**
  - *One async task with `asyncio.gather`* — independent remote calls that belong to one logical action under one
    scope; the async parent holds no pool thread while offloaded leaves drain on its lane.
  - *Per-entity fan-out (`add_task` per subject)* — independent work where each subject needs its own scope, failure
    isolation, and deduplication.
  - *Sequential `await`s in one task* — ordered, dependent steps that must not overlap while holding the scope.
- **Task context (`app/utils/logging.py`, `app/utils/cancel.py`):** `run_task` binds `task_id`, `task_times`,
  `task_lines`, `active_executor`, and `cancel_token` in `ContextVar`s; executor helpers copy context into worker
  threads so log lines, events, cancellation checks, and nested offloads inherit them automatically. High-frequency
  routes opt out of uvicorn access logs via `openapi_extra=NO_ACCESS_LOG`.

## Repeated notices

A warning or error starts a 15-minute window by default. During that window Sage only logs further notices
with the same type, key and message template. For example, a worker's disk usage rising from 91% to 93%
can share one template with the percentage supplied as a value. Plain messages match by their full text.
The sending call can set `repeat_after` in seconds. A suppressed notice leaves the deadline unchanged.
Info and success notices always go through. A success clears all windows for its key, and a manager restart
clears all windows.

### Operational notices

- Each confirmed unexpected container exit sends its own notice with the exit code and whether Docker
  reported an out-of-memory kill. If the worker cannot confirm the write, the notice includes that failure
  and repeats at most every 15 minutes until the write succeeds. A successful write sends the exit notice.
  Each deployment reports its own change to unhealthy and recovery, even if the previous deployment just failed.
- Worker observations report a worker that is not ready and why. Setup failures already send the underlying
  error. A fresh request for a system restart sends a warning at most once a day per worker.
- Successful Cloudflare listings report a ready worker's tunnel if down, inactive or missing. A listing
  showing it connected again on a ready worker sends a recovery notice if Sage reported the outage.
  DNS reconciliation can refresh the tunnel status without clearing that reminder.
- If renewal fails with a certificate still in its renewal window, the failure notice includes the expiry in UTC.
- Each flush checks newly collected peaks from the two most recent completed minutes, newest first.
  A single sample at or above the threshold is enough, even if it arrives one flush late.
  Each threshold defaults to 70%, or 90% for container memory. The flush reads the thresholds from the in-memory
  notification settings for each host. A save takes effect on the next read.
  Disk warnings repeat after six hours. Memory, manager CPU and worker load warnings repeat after 30 minutes.
  Container memory warnings cover application containers with a memory limit, as a share of the limit
  each runs with, and repeat after six hours. Memory counts active file cache, so one that reads many files can stay high.
  A worker's five-minute load average is compared with its core count. Older replayed minutes still appear
  on graphs. Alerts are checked before writing each host’s metrics. A failed write leaves the flush marked
  failed and the other hosts are still checked. Resource usage returning below the threshold sends no notice.

## Pushed Updates

`services/updates.py` (`Updates`) and `routes/updates.py` (`sio`, `TOPICS`) push changes to the UI over Socket.IO at
`/api/socket.io/`.

- **State topics (`UpdateTopic`):** declared in `TOPICS` with the REST route's loader and its dependent
  `UpdateSource`s (parameterised topics use `name:argument` and keyed sources). Subscribing sends nothing; pages load
  initially via REST. Source notifications coalesce for `UPDATES_COALESCE_SECONDS` (3 s), then recompute followed
  topics one at a time on `UPDATES_EXECUTOR` and offer only the newest frame per connection.
- **Feeds (`UpdateFeed`):** append-only streams (`notifications`, `task-history`, event and log streams) published
  directly via `Updates().publish(feed, rows, key)` without re-querying; frames are never coalesced/dropped.
- **`Fact` diffing:** `Fact(compute, source, on_change)` computes values under its own lock and fires only on diffs
  (retrying raising callbacks on the next check). `Fact` callbacks never enqueue tasks or check other `Fact`s.

## Naming, Stamps And Templates

- **Collision-free naming:** user identifiers used in paths, Docker names, or DNS are validated and rejected (never
  silently cleaned) via `AlphaNumericField` / `LabelField` (`services/db/fields.py`). External artifacts (worker
  directories, DNS comments, S3 keys) are keyed by durable opaque IDs or hostnames, never mutable display names.
- **Target evidence & stamps:** workers carry ownership and revision stamps under `/opt/sage/revisions/` (folding
  inputs and template digests so upgrades converge automatically) and per-container `record.json` files attesting
  authority (`Instance.id`, `Instance.state_generation`) and applied state.
- **Templates (`app/templates/`):** rendered runtime inputs for worker stacks (Compose, Traefik, Vector, Telegraf,
  nftables firewall) and container build/deploy/backup/restore scripts.
