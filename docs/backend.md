# Backend

## Stack

- Python 3.14
- FastAPI
- APScheduler + croniter
- Peewee + SQLite
- httpx (also the Cloudflare API, called directly)
- Tailscale CLI
- boto3 (sync, offloaded to the task's pool)

## Configuration

`app/config.py` holds the locations (`DATA_DIR`, `DB_PATH`, `STATIC_DIR`, the worker home
directory), external endpoints and timings (retry delays, certificate waits, link expiries,
retention). A module reads a value as `config.NAME` where it is used, not `from config import
NAME`, so a test can override one attribute. The required env vars are read with `get_env`.

The main database is deferred: `Database` opens it at `config.DB_PATH` at startup, so importing
the models touches no disk.

Stored-value codecs live in `services/db/fields.py`; pure name, origin and multiline key/value rules
live in `values/`. Importing these modules needs no runtime configuration and loads no database models
or signals. Bootstrap explicitly calls `initialize_encryption` from `services/db/encryption.py` before
encrypted storage access. JSON fields share serialization, encrypted fields share Fernet conversion,
and `EncryptedKeyValueField` validates text without rewriting comments or quoting. `ChoiceField`
derives Python write validation and a SQLite `CHECK` from the same allowed values.

## API Surface

The main API is mounted in `app/api.py` and exposes route groups for:

- `info`
- `domains`
- `backups`
- `settings`
- `projects`
- `env`, the global env
- `workers`
- `notifications`
- `tasks`
- `updates`, the Socket.IO server at `/api/socket.io/` (see Pushed Updates)

Nested routes cover:

- applications (including builds)
- containers
- volumes
- volume backups

The ingestion API is separate in `app/api_ingest.py` and serves what the workers push on port 9001: Telegraf's reports at `/api/telegraf/report` (kept in memory by `services/worker_reports.py`, read by the operation queue; a report from a hostname that is not a configured worker is refused with a 404 and logged once) and Vector's logs at `/api/vector/logs`: Traefik's and the applications' lines (the worker's Vector ships Traefik and the containers with the `sage.container` label, each line naming its application from `sage.application`, and sends each event with only the container's name, the time, the stream and the message, in batches of at most 4 MB). The intake refuses a push over `LOG_INTAKE_MAX_BYTES` with a 413, and decodes and writes it on `LOGS_EXECUTOR` (`Logs.ingest`), off the event loop, one write per file: Traefik's access lines go to the requests in columns and its own lines are dropped, each application's lines to its shard. A line that is not an event is skipped and counted in a warning. A write that fails answers 503, which Vector sends again after; a file already written then gets that batch twice.

## Pushed Updates

`services/updates.py` (`Updates`) pushes state to the UI's Socket.IO connections, and `routes/updates.py` holds the Socket.IO server (`sio`). A topic is a resource: a connection that follows it is sent its whole state each time it changes, as the JSON of the REST route for it. Subscribing sends nothing; a page loads the first copy from the route. A feed is a list that grows: a connection that follows it is sent each row that is published to it.

- **Transport.** Socket.IO at `/api/socket.io/` (`python-socketio` and `python-engineio`, pinned in `requirements.txt`). The browser starts with long-polling and upgrades to a WebSocket, which uvicorn serves through `websockets` (also pinned); reconnecting, and falling back to long-polling, are the libraries'. `api.build_asgi_app` gives the hub the `TOPICS` table (`Updates().serve`) and puts the Socket.IO server in front of the FastAPI app, so the API's refusal of changes while paused (an HTTP middleware) does not apply to it, and in production wraps both in `OnlyManagerAddress`.
- **Events.** Client to server: `subscribe` and `unsubscribe`, with a topic name. `subscribe` is acknowledged once the connection is subscribed, which is the point from which every change reaches it. Server to client: `state` `{topic, data}` (for a feed, `data` is a list of rows, one list per published batch) and `topic_error` `{topic, status}` for an unknown topic (404) and for a followed topic whose route answers with an error instead of its state (a 404 for a worker or an application that is gone; the hub sends it in place of a state and does not log it). A message that is not a topic name is ignored.
- **Topics** are the `TOPICS` table in `routes/updates.py`: a loader (the REST function, so a route and its topic cannot differ) and the sources whose change makes it worth computing again. Names use `UpdateTopic` (state topics), `UpdateFeed` (feeds), and `UpdateSource` (sources) in `services/updates.py` (all unique values), so names cannot collide and `publish` takes only a feed.
  - *Unparameterised topics:*
    - `info` (`GET /api`) → `queue_state`, `restoring`, `settings_applying`, `settings_testing`, `checks`, `certificates`, `tunnels`, `cloudflare`, `latest_version`.
    - `workers` (`GET /workers`, each worker's payload) → `worker_list`.
    - `domains` (`GET /domains/`, every Domain's payload and every container one can be linked to) → `domains`.
    - `tasks` (`GET /tasks`, running and queued tasks) → `tasks`.
    - `backup-status` (`GET /backups/platform_backup_status`) → `backup_status`.
    - `backups` (`GET /backups`, platform backups) → `backups`.
    - `release` (`GET /info/release`) → `release`.
  - *Parameterised topics* (`Topic(parameterised=True)`, followed as `name:argument`; loader receives the argument; invalid or missing argument is 404; forgotten when last follower leaves; keyed sources via `Updates().changed(source, key)` reach only that key and never cross unkeyed/keyed boundaries):
    - `worker:<hostname>` (`GET /workers/{hostname}`: worker payload, its containers' payloads, `removal_refusal`, and `registry` for a build worker: its host, whether a registry cleanup is queued or running, its active builds, and the succeeded builds its registry holds with `deployed_on`, else null) → `worker_entry` (also fired by its builds and registry cleanups), `worker_containers`.
    - `application:<project>/<name>` (application route's payload, with `latest_build` for Git apps and each Git container's deployed `build`) → `application`.
    - `builds:<project>/<name>` (`GET /projects/{project}/applications/{application}/builds`: the application's running and queued builds with waiting Deploys, and its finished Build rows newest first up to `LIST_MAX_ROWS`, with `commit_url` and `deployed_on`) → `application` (keyed by `<project>/<name>`).
    - `volume-backups:<volume id>` (`GET …/volumes/{volume}/backups/`, keyed by id so renames preserve it) → `volume_backups`.
  - *Feeds (no loader):*
    - `notifications` (`GET /notifications`) and `task-history` (`GET /tasks/history`: newest `limit` finished tasks up to `LIST_MAX_ROWS`, newest finished first, filtered by name, scope and its children with case-insensitive `*` wildcards, executor, status, and active window, plus total count; filter choices at `GET /tasks/history/filters`).
    - `setting-tests:<section>` (parameterised): carries a settings Test's outcome as it ends and is stored nowhere (no route; unsubscribed pages miss it).
    - `container-events:<container id>` and `worker-events:<hostname>` (parameterised; `GET …/containers/{container}/events` and `GET /workers/{hostname}/events`, newest first, `after_id` for the catch-up): `services/history.py` publishes each event as it is recorded, with its task's queued and started times from the running task's context (`task_times` beside `task_id`). An observation (`observed`) belongs to no task. A run's finish comes from `task-history`, which the view follows too.
    - Log feeds: `task-logs:<task>` (published line-by-line by the drain thread), `application-logs:<project>-<app>` (shard name), and `requests` (published by intake, one batch per file and push). The first two use `Feed(parameterised=True)` and `publish(feed, rows, key)`. Unfollowed feeds are not encoded; routes take `after_id` so views catch up on connect.
- **Sources** signal only "I changed" with no payload; each owner fires only on a diff, so the hub does no comparison. `Updates().changed(source)` is thread-safe (hands off to the event loop) and is a no-op before the first connection.
  - *`Fact` (`services/updates.py`):* `check()` computes a value under its own lock (queue hooks run on many threads, preserving value order) and, on diff, calls its callback with the new value then fires its source. If the callback raises, it is logged and the value is not consumed: the next check retries with the value then, so callbacks advance internal baselines only after effects succeed.
  - *Queue facts (`Manager.queue_facts`)* — assembled in `Manager.__init__`, checked by `TaskQueue` hook `Manager._queue_changed` (called outside the queue lock on running/queued/state changes; knows no owner):
    - `tasks_queue_facts`: `tasks` (running/queued snapshot) and `queue_state`.
    - `settings_queue_facts`: `settings_applying` (task making each section apply).
    - `platform_queue_facts`: `restoring` (backup being restored) and `backup_status` (platform backup running / backups discovering).
    - `backup_catalog_queue_facts`: archives being deleted and notes being saved.
    - `containers_queue_facts`: running operations and queued requests per container.
    - `domains_queue_facts`: queued or running domain applies.
    - `workers_queue_facts`: queued or running worker tasks.
    - `builds_queue_facts`: each application's queued and running builds with their waiting Deploys (firing keyed `application`, which both `application:<project>/<name>` and `builds:<project>/<name>` follow).
  - *Other sources:* `worker_list` and `worker_entry` (worker list, per-worker on diff), `worker_containers` and `application` (row write commands), `checks` (settings checks, new `checked_at`), `latest_version` (`refresh_latest_release` on version diff), and `release` (any fetch, new `fetched_at`).
  - A new topic needs a loader and sources covering everything it displays; test that each source fires on state change and stays quiet otherwise.
- **The workers.** Each worker's state is worked out when asked (`Manager().worker_states()`, `services/workers/state.py`) from the facts their owners hold: its SSH server's answer and its address in the tailnet (`Tailscale.ssh` and `Tailscale.address`, from the 30-second `observe_workers`), its tunnel's health (`Cloudflare.tunnel`, from the minutely `list_tunnels`), its setup outcome since the manager started (the `Workers` owner), its newest report (`WorkerReports`), the worker tasks queued or running for it and the start-up grace; `decide_worker` (`services/workers/decisions.py`) gives its status, reason and readiness. Two more decisions there answer what tasks ask of a worker: `workable`, whether Sage can act on it (its SSH server answers and it was set up since the manager started), which the certificate copy, discovery's files, the stack repair, the reboot and a Domain apply's route check before they act, and by which the Domain pass, the renewal and the discovery request pick their workers; and `addressable`, whether it answers at an address in the tailnet, which its setup and the path refresh check. A task reads them through `is_workable` and `is_addressable` (`services/workers/state.py`), a worker's state through its `workable` and `addressable`. Pages are told through `worker_list` and `worker_entry`: a fact over every worker's state, checked at each observation, path refresh and report, tells only the workers whose state changed, and a queue fact tells a worker whose task is queued, starts or ends.
- **The rows of applications, containers and Domains** say so where they are written, with the key of what they changed: each resource command tells after its commit, through `services/applications/updates.py` and `services/domains/updates.py`. `application_changed` tells the application's page; `container_changed` the application's page, the page of the container's worker, those of the workers holding builds of its application (whose registry says where each is deployed) and the Domains page; `hosts_changed` the application's page and those of every worker it is on or holding builds of it, for what a worker's page shows of an application (its label, its project's) and for a volume's create, edit and delete (which change its containers' deploy config); `callers_changed` the pages of each Domain allowing an application, for what they show of it. A project or application edit and an application's deletion tell both, the deletion with the build workers and allowing Domains it had before its rows cascade; `domain_changed` the Domains page and the pages of its container's application and worker (`domains_changed` the Domains page alone, which a worker's new subdomain calls too). The `Containers` owner tells a container's pages when the record it holds changes, and the report intake those of the containers a report changed (`containers_reported`). `Domains` tells a Domain's pages when what it holds of the Domain changes, and queue changes tell the same topics for a container's running and queued operations and a Domain's `syncing`. At the end of a platform restore the UI reloads (`restoring`). Nothing hooks the database.
- **The rows of backups** say so where they are written: the Backup commands (`services/backups/commands.py`) fire, through `backups_changed` (`services/backups/updates.py`), `backups` when they wrote a platform backup's row and `volume_backups` keyed by each volume whose rows they wrote, for the rows a backup task records as it starts (`add_backups`) and settles (`settle_backups`, `cancel_unfinished_backups`), the rows deletion marks deleted (`mark_deleted`), the notes updated (`set_backup_note`), and the rows discovery, clear and retention add, settle, update notes on or remove (`apply_catalog`). The pages list only the configured store's backups, so the S3 owner fires them too, the platform's and every volume's, when the configured store changes (`S3.install`, `store_changed`).
- **The rows of builds** say so where they are written: the Build commands (`services/builds/commands.py`), `update_worker` turning builds off, `remove_worker`, `delete_application`, and `hosts_changed` all fire `application` through `application_changed` / `applications_changed` (`services/applications/updates.py`, keyed by `<project>/<name>`), which both `application:<project>/<name>` and `builds:<project>/<name>` follow.
- **Feeds** are sent rows, not told of a change: `Updates().publish(feed, rows)` (rows in the REST route's shape, safe from any thread, nothing before the first connection) sends them to the feed's subscribers without reading anything. `Notifications().notify` publishes each stored notification, and `Manager._persist_task` each finished task once it is stored, as `model_to_dict` of the row, which is the shape the list returns. Each published batch is its own frame, in the order published, and a frame is never replaced by a later one. The UI gets the rows a page starts with, and the ones it missed while disconnected, from `GET /notifications` (see frontend.md), and merges by id.
- **What is sent.** After a change the hub waits `UPDATES_COALESCE_SECONDS` (3 s) so a burst is one pass, then computes each topic somebody follows that depends on a source that changed, on `UPDATES_EXECUTOR`, and sends it to its subscribers. A topic is computed one at a time, so an older state never overtakes a newer one, and a change that arrives during a computation is computed once more afterwards. A connection holds only the newest pending frame for each topic (the rows of a feed are the exception, none replaces another), so a slow browser skips states and never queues them, and one that cannot be written to does not hold up the others. A loader that fails is logged and nothing is sent; the topic is computed again at the next change.
- **Heartbeat.** The server pings each connection every `UPDATES_PING_INTERVAL_SECONDS` (10 s) and drops one that does not answer within `UPDATES_PING_TIMEOUT_SECONDS` (10 s). The UI shows each ping as the heartbeat of its indicator.
- **The handshake.** A browser lets any page connect to the manager and CORS does not stop it, so the manager's pages are told apart in front of Socket.IO, by `RefuseOtherSites` (see [Requests From Other Sites](architecture.md#requests-from-other-sites)): a handshake whose browser says another site's page opened it, or whose `Origin` is not `https://<TS_NAME>.core.<DOMAIN>`, is refused; a client that sends neither is not a page and is accepted. Socket.IO's own origin check is off (`cors_allowed_origins=[]`), since the origin is the manager's address whether a proxy is in front (development) or not. In production `OnlyManagerAddress` (pure ASGI, so it sees HTTP and WebSockets) answers only at the manager's address: another name is redirected, or for a WebSocket refused. This adds no authentication; it keeps the exposure of the read API as it was.
- **Access log.** Socket.IO's path (`SOCKET_IO_PATH`, `/api/socket.io`) is left out of the access log, since long-polling is a request every few seconds.
- **Tests.** `tests/routes/test_updates.py` serves the real app with uvicorn, over plain HTTP and with TLS of its own as in production, and connects with `socketio.Client` over long-polling, a WebSocket and the upgrade from one to the other, from the manager's origin, another one and none (`websocket-client` is a test requirement).

## Orchestration Layer

`app/services/manager/` is a package of mixins composed into the `Manager` singleton, the workflows' coordinator:

- containers' lifecycle, recovery, resets and orphans (`containers.py`, `lifecycle.py`)
- volume backups and restores, and the backup catalog (`backups.py`, `backup_catalog.py`)
- Domain applies, the Domain pass and discovery (`domains.py`, `discovery.py`)
- workers' observation, setup, stack repair, add, removal and reboot (`workers.py`)
- certificate renewal and distribution (`certificates.py`)
- the platform backup and restore, what runs at startup, and the daily cleanup (`platform.py`)
- settings checks (`settings.py`) and the summary (`summary.py`)
- the queue's Manager-facing surface and its facts (`queue.py`)

Each resource's own rules, decisions and facts live in its package under `services/` (its commands, decisions, state
and rendering); the mixins call them.

Most high-level backend behavior ultimately flows through this service, and almost all of it is dispatched through the operation queue (below).

## Important Services

- `services/base.py`
  - thread-safe singleton base class with `RLock`
- `services/db/`
  - Peewee models and database bootstrap
- `services/settings.py`
  - persistent settings state for S3 and notifications; every field is optional and set from the UI
- `services/cloudflare.py`
  - Cloudflare DNS and tunnel management, configured from env (`DOMAIN`, `CLOUDFLARE_API_TOKEN`); finds the domain's active zone and, from it, the account that holds it; connects at startup (`setup_domain`), then every 2 minutes (`connect_cloudflare`), which finds what is not found yet and repairs the platform tunnel, its ingress and the manager's record when they drift; a call that needs an id not found yet fails at once. `sync_dns_records` makes the records with each comment exactly a given set, from one list of the zone (the workers' `*.<subdomain>.int` records, the public names, discovery's). A record of another comment that Cloudflare won't keep beside one of them (`blocking_records`: a CNAME stands alone among A, AAAA and CNAME records at its name) refuses the whole sync before any change, naming that record: Sage never deletes a record it can't tell is its own
- `services/certs.py`
  - owns manager, shared discovery and hostname-keyed worker certificate material, exact SAN/key validation,
    ACME DNS-01 issuance, retirement/revocation, startup retry and the manager's TLS reload; memory-only
    inventory/status fires the certificate source when validity, names, expiry or errors change
- `services/tailscale.py`
  - Tailscale status, SSH command execution and SFTP file sync to workers (asyncssh over `tailscale nc`, since the manager's tailscaled runs in userspace mode)
- `services/manager/certificates.py`
  - the certificates' renewal and the setup of the manager's domain and certificate before serving (mixin)
- `services/metrics/` (`peaks.py`, `sampler.py`, `series.py`, `shards.py`)
  - metrics (workers' per-minute peaks from Telegraf's reports, written by the queue; the manager's own container in-process). A minute is written to its shard once it has ended; the queries add the minutes still in memory, so the latest reading is at most two reports old and the `1m` view is the last two minutes
- `services/worker_reports.py`
  - Telegraf's reports: parsing a batch into gathers, each worker's newest gather held until a later one arrives (Telegraf sends on a timer not aligned with its gathers, so a gather can come in two reports, joined here), the snapshots of the complete ones, and the newest snapshots of each worker in memory
- `services/logs/`: the one `Logs()`, a mixin for each concept
  - `store.py`: the files of the logs directory, each opened once, their size limits, the retention and the orphan sweep, and the stored time (`stored_time`)
  - `applications.py`: each application's shard and its full-text search
  - `requests.py`: Traefik's access lines as requests in columns
  - `tasks.py`: the lines of the manager's queued tasks, captured in-process into the task logs
  - `intake.py`: a Vector push split between the requests and the applications
- `services/s3.py`
  - S3 validation, upload, delete, and presigned URL support
- `services/notification.py`
  - notices (`notify`: the Notification row, the `notifications` feed and the off-thread delivery), formatting and webhook send

## Logging And Task Context

The backend relies on `app/utils/logging.py` for task tracing.

Key rules:

- Every line logged inside a queued task carries its `task_id`; a request has none. Each container operation is a task of its own, and its `ContainerEvent`s carry the task's id.
- `task_id` lives in a `ContextVar`.
- The operation queue's `run_task` sets the `task_id` for each queued task; the offload helpers copy the context so worker threads keep it.
- Each line on stdout shows its task's id (`TaskIdFilter`).
- The access log is uvicorn's, without the requests asked every few seconds or more: a route marks itself, `@router.get(path, openapi_extra=NO_ACCESS_LOG)` (the health check, the log, metrics and task log loads, and the workers' pushes), and Socket.IO's path (`SOCKET_IO_PATH`) is left out too. `main.py` reads the marked paths from the two apps' OpenAPI description, which lists the routes of every router they include, when it sets up the logging (`unlogged_paths`, `setup_logger`). No server turns `access_log` off: the access logger is shared, so that would silence it for all of them.

This is a project-wide pattern, not a local implementation detail.

## Async And Blocking Work

- Local Peewee + SQLite calls run inline (WAL mode; cheap and local).
- Blocking network/remote I/O is offloaded onto a thread pool — never `asyncio.to_thread()`, which runs on the default executor, outside the lane pools. Two helpers in `app/utils/executor.py`:
  - `run_in_executor_with_context(func, *args, executor=None)` — awaited, from async code. Resolves the pool as explicit `executor` → the running task's lane (`active_executor`) → otherwise raises. Returns an awaitable.
  - `submit_with_context(executor, func, *args)` — fire-and-forget, works without a running loop (e.g. `Notifications.notify` webhook sends).
- Both `copy_context()` so the worker thread keeps the caller's `ContextVar`s — notably `task_id` for log correlation.

## Operation Queue

The Manager owns a single in-memory `TaskQueue` (`app/utils/queue.py`). It is the one place concurrency is controlled; the scheduler only enqueues.

- **Enqueue.** Every operation runs via `Manager().add_task(task=..., key=..., scopes=..., executor=..., params=..., inputs=..., labels=..., ...)`. Handlers receive ids (not ORM objects) and re-fetch, so nothing carries a stale snapshot across the queue boundary; a frozen input that must not change after the request (a deploy snapshot, an S3 session) travels in `inputs`.
- **What a task carries.** `key` is what its request competes for: the operation's name, then its subject's ids and its intent, e.g. `("apply_domain", domain_id)`. Requests that take turns on one subject share a key (`REQUESTS` in `services/manager/lifecycle.py`): a container's Deploys share `("lifecycle", container_id)` (`REVISE`), its manual backups and restores share `("maintenance", container_id, ...)` (`REVISE`), and Stop and Delete take their own slots `("stop", container_id)` and `("delete", container_id[, "force"])` (`DEDUP`), with admission precedence (`PRECEDENCE`) deciding which requests refuse or cancel others. `name` is what the task does, shown and recorded; it is the key's first part unless given. `params` are JSON-safe ids and flags, passed to the task, recorded and shown. `inputs` are passed to the task only: never recorded, pushed or shown. `labels` say what people call the task's subjects, e.g. `{"Application": "shop / web", "Worker": "w1"}`, taken when it is queued, so a task built on opaque ids can be told apart on the Tasks page and history keeps the names the task was queued under.
- **Scopes** are `:`-delimited and hierarchical. The Manager's roots are declared in `services/manager/queue.py`: `worker`, `domain`, `certificate`, `backup`, `discovery`, `settings`, `metrics`, `cloudflare`. A parent scope conflicts with all of its children; siblings never conflict. The platform restore holds no scope: it is the queue's own entry (see Pause And Stop). Conflicting tasks are mutually excluded. Scope roots and executor lanes are registered independently, and so is every task's name (`TASK_NAMES`, beside the roots), which the queue checks like the roots and lanes and the finished tasks' Name filter lists, with any older name still in the history; a task can require several scopes and use one existing lane. A key never excludes on its own: a task whose scope is chosen when it is requested (a build's worker, a backup store) can run beside a task with its key bound elsewhere, so such tasks never rely on their key for exclusion.
- **Dispatch.** A one-second APScheduler interval tick calls `dispatch_tick`, which starts every pending task whose scopes conflict with no running task and no task queued before it. One dispatcher makes the scan race-free; a `threading.Lock` guards the queue because producers run on FastAPI/loop threads. **Among conflicting tasks the one queued first starts first**, both ways: a queued host-wide `worker:<host>` task that waits for one of that host's container tasks holds back the host's container tasks queued after it, and a container task that waits holds back a host-wide task queued after it. Tasks that do not conflict start together, whatever their place in the queue. A task waits only for running work and work queued before it, never for work queued later; while a broad task waits, the later work under it waits too, for as long as what runs before it. A new task is queued at the end, and nothing ever preempts running work. The scan (`next_to_start`) and admission (`admit`) are pure functions of plain data in `utils/queue.py`, which the queue applies under its lock.
- **Admission policy — `on_conflict` on `add_task`** (enum `OnConflict`; decided atomically under the queue lock). Admission decides whether a request queues a task, comparing **keys, never scopes**; mutual exclusion is **separate and always scope-based** — the dispatcher serializes conflicting scopes regardless of mode, so a queued task simply waits for its scope to free. `add_task` returns `Added(outcome, task_id)`: `accepted` (queued, its id), `existing` (the pending or running task with the key does it, that task's id), `busy` (REVISE: the task with the key is running, that task's id; nothing is queued or recorded), `blocked` (a task it is refused by is pending or running; see Precedence) or `refused` (the queue is stopping: recorded as cancelled, its id; or a restore while the queue isn't running: no id). `add_tasks` takes several requests, each with `add_task`'s arguments, and admits them all or none in the same atomic admission: each in turn against the queue as the ones before it leave it, and when one is `busy` or `blocked`, none is queued, nothing is superseded, cancelled or recorded, and the others answer `withheld`; `add_task` is its one-request case.
  - `DEDUP` (default) — a pending task with the key, else a running one, is the request's task: `existing`. Prevents reconciler pile-ups and double-triggers (e.g. a second Stop of the same container). A task with *another* key holding a conflicting scope does **not** stop a new one — it is queued and waits behind that task. (So a background sync never rejects a user action; the action just defers behind it.)
  - `QUEUE` — always enqueue and wait, whatever the key. For work where every request must run.
  - `REPLACE` — cancel the **pending** tasks with the key, even when their scopes differ (a Domain moved to another worker), then enqueue; a running one keeps running, and the new one waits behind it when their scopes conflict (on a non-conflicting scope, both can run together, since exclusion is scope-based).
  - `REVISE` — `busy` while a task with the key runs; otherwise cancel the pending tasks with the key, whatever their name, and enqueue. A container's Deploys use it, and its manual backups and restores in a key of their own: the latest replaces the one waiting (a Deploy's replacement brings the latest snapshot), and none is taken while one runs. Automatic maintenance on the container has its own key too, so a request made during it waits behind it.
  - A weaker background request and a stronger explicit one (a 30 s ensure and a forced resync) get different keys, so one never stands in for the other.
- **Precedence — `refused_by` and `cancels` on `add_task`**, decided in the same atomic admission. Both list tasks by name, each with the start of its key on the subject (`("deploy", ("lifecycle", <id>))`), and a task matches an entry only when it has that name and its key starts that way. `refused_by`: while a pending or running task it names exists, the request is `blocked` (`Added.task_id` is that task, `Added.blocked_by` the entry), whatever its policy, and leaves no trace, like `busy`. `cancels`: an accepted request supersedes the pending tasks it names, after those with its key, recorded as cancelled, and cancels the running coroutine tasks it names (on the loop, `call_soon_threadsafe`); each of those keeps its scopes until it has ended, its own cleanup included, so what waits on them starts after it; it is recorded `cancelled`, its lines kept. A sync task is left to finish, since its thread can't be stopped. It goes by name and key, never by scope, so a task no entry names is left whatever its key or scopes: Traefik's attachment, holding the stack's and several containers' scopes, does work for the others too, so a Stop of one of them leaves it queued, and it runs before the Stop. `PRECEDENCE` (`services/containers/decisions.py`) names, by task, what refuses each of a container's requests and what each supersedes; `precedence` adds each task's key start on the container, its slot or else its name; a task the table names nowhere is never refused or superseded by them. `refused_by` and `cancels` are directional: cancelling a task does not by itself refuse later enqueues of that task unless the other task declares `refused_by`. A container's Stop and Delete each cancel the container's tasks they outrank, while only requests that declare `refused_by` in `PRECEDENCE` (lifecycle, maintenance, `reboot_start`, and lower-ranking Stop/Delete) are refused while a higher-ranking Stop or Delete is queued or running; internal tasks such as `read_record`, `recover`, and `reset` carry no `refused_by` and instead wait behind it on the container's scope. A `CancelledError` the queue didn't ask for is the loop's shutdown, as before.
- **`quiet`** (separate flag) — record only on failure, and keep the task's log lines only on failure (see below); only for the scheduled tasks that run more often than every 5 minutes (`observe_workers`, `refresh_worker_paths`, `list_tunnels`, `observe_containers`, `flush_metrics`, `connect_cloudflare`). A task is quiet or not as it was requested: a request that joins or replaces it leaves that as it is.
- **Persistence.** The queue calls a `record` hook (`Manager._persist_task`, which stores through `record_task` in `services/history.py`) at each terminal state. Only `completed`/`failed`/`cancelled` are written to the `Task` table, with the task's name, scopes, params and labels; running and queued tasks live in memory and are exposed via `snapshot()` for the UI (key, labels and params included, inputs never). A task keeps when it was queued (`QueuedTask.queued_at`) and when it started (`started_at`, set as the queue starts it); its row keeps them as `created_at` and `started_at` (none for a cancelled task, which never started), beside `finished_at`. `quiet=True` tasks skip the `completed` record, and the `cancelled` record when superseded or drained while queued, so scheduled housekeeping doesn't flood the table — failures still record. The table is the history of operations worth debugging; the same module reads it (`task_history`, `task_history_filters`, which `routes/tasks.py` answers with): a name, executor and status match exactly, a scope matches itself and its children, and a label matches any label holding the text, in any case. A quiet task also never makes a settings section show as applying. Status vocabulary: `cancelled` means the task **never started** (REPLACE or REVISE supersession, a cancel, a request that names its key in `cancels`, the drain on stop) or was **stopped mid-run by a request** that cancels it (`cancels`); a task interrupted mid-run by the loop's shutdown, which cancels its coroutine, records as `failed` (started but did not complete). A forced stop (second signal, or the runtime's kill after its grace period) ends the process with the running task unrecorded.

- **After — `after` on `add_tasks`.** A request can name the task id of an earlier request of the same `add_tasks` call that is accepted as a new task; anything else (an id not earlier in the call, or one absorbed into an existing task by `DEDUP`) is a `ValueError` and nothing is queued. The task doesn't start while that one is pending or running, and its scopes don't count as taken meanwhile, so it holds back nothing: work queued after it on its scopes can start first. Once that one left the queue (finished, failed, cancelled or superseded) it is a pending task like any other, at its own place, so it waits only for conflicting work running or queued ahead of it, and later work waits for it. A waiting task takes no scope and the one it waits for is always ahead of it: no cycle forms. Cancelling it cancels none of the tasks waiting for it. `snapshot()` shows `after`. A Git application's Deploys wait for its build this way (see Containers).
- **Cancel.** `cancel(key, name, scope)` (`Manager().cancel_tasks`) removes the pending tasks that have the key, the name, and a scope at or below `scope` (each when given; a key or a scope is required) and records them as cancelled; a running one is left to finish, and the restore is never cancelled, since only it ends the restoring state. It returns the ids it cancelled. The Manager's container requests supersede and cancel through admission instead (`cancels`; see Precedence). `cancel_task(task_id)` (`Manager().cancel_task`) cancels one task by its id, and says which of these it did (`Cancelled`): a pending one is removed and recorded as cancelled (`removed`); a running coroutine is cancelled through the same code as admission's `cancels`, recorded as cancelled once it has ended and its scopes held until then (`cancelling`); a running sync task and the restore, waiting or running, are never cancelled (`kept`); an id neither pending nor running is `unknown`. It only triggers and returns at once: the task's own cleanup stops its unit. A task already being cancelled, by either, isn't cancelled again, which would cut off its cleanup. An application's Builds page Cancel uses it by the application's id and the build's id (`Manager().cancel_build`, a `LookupError` when no build of that application and id is queued or running), never the application's key alone, so a newer build of the application (and other applications' builds) are left alone.

To make a deliberate user action coalesce with a recurring one, give both the same key and policy (DEDUP for "one at a time is enough", REPLACE for "the latest request wins"); no per-operation locks or pending flags are needed.

## Pause And Stop

Sage never restarts or upgrades itself; the runtime stops and starts its container
(the Upgrade page lists the manual steps). Three states quiesce it. All are a state on
the `TaskQueue` (`QueueState`: `running`, `paused`, `restoring`, `stopping`), exposed as
`Manager().pause_tasks()` / `resume_tasks()` / `stop_tasks()` / `task_state()`:

- **Pause** (`POST /settings/pause`, `/resume`; the Upgrade page, banner while paused).
  `dispatch_tick` starts nothing: running tasks finish, queued tasks wait. Cron triggers
  keep firing and their tasks queue as usual, so a pause behaves like one long task holding
  every scope; DEDUP/REPLACE keep each recurring task to one pending copy, and they run on
  resume. The scheduled backups are the exception: their requests skip while the queue is not
  running, and the catch-up at the next start takes each schedule's most recent slot. In memory
  only, so a restart comes back running.
- **Restoring** (a platform restore). The restore is the queue's own entry
  (`TaskQueue.request_restore`, through `Manager().add_restore`), keyed by the archive it restores
  (`("restore_platform", <s3 path>)`), with no scope or admission policy: refused unless the queue
  is running, it sets the state at once. From then on every other request is refused, with no
  record; the tasks queued before it start as usual, and the restore starts once nothing runs or
  waits, so it runs alone. The UI shows a blocking overlay (`RestoreOverlay`) from `GET /api` — the
  state and `restoring_from`, the backup's timestamp — so a refreshed page shows the same. The
  restore ends the state with `Manager().end_restore()` in a `finally` and requests what runs at
  startup (`request_startup`), whatever its outcome (reconciling any follow-ups refused while
  draining); nothing waits behind it. When it took effect, the UI reloads. A stop signal cancels
  a restore that hasn't started; one that is running finishes first.
- **Stop signal** (`app/main.py`). The first SIGTERM/SIGINT shuts the scheduler down and
  stops the queue: queued tasks, and any added later (e.g. a follow-up queued by a
  finishing task), are recorded as `cancelled`. A user's request among them never started and wrote nothing, so it
  is the user's to ask again, an accepted loss; what it superseded or cancelled stays as it was left, so a Deploy that
  a dropped Stop or Delete cancelled is resumed from its intent at the next start. Running ones finish, the database's WAL is
  written into `data.db` and emptied (`Database.checkpoint`), so the file alone holds every
  committed change, then the API server stops. The `-wal` and `-shm` files stay, the WAL
  empty, since other threads' connections are open until the process exits. There is no cap in Sage: the runtime's stop grace period bounds it. A second
  signal stops right away. The ingest server (`api_ingest`) doesn't handle signals, so
  worker logs keep arriving until the process exits.

`GET /api` reports that `state` and the `settings` status; the workers are the `workers` topic's, not part of it. It reads memory only (the certificate expiry too: `Certificate.load` reads the PEM at startup and after each write), because the pause banner and the restore overlay depend on it while the database is being replaced; if building the settings status fails, that part is `null` and the rest is still returned. While it isn't `running`,
`api.py` refuses changes with 503: every method but GET/HEAD/OPTIONS, except pause/resume. The middleware counts each
change it lets in (`CHANGES` in `utils/api.py`, in the same step as its check), and `POST /api/backups/{backup}/restore`
(`async def`, on the event loop with no await before `add_restore`) refuses with 409 while any other change is in
flight, so zero other main-API changes are running once `restoring` begins. A pause or a stop meanwhile leaves an
in-flight change's answer alone: its write stays, and its task waits for resume or is recorded as cancelled.
A read is a GET. Pause comes only before a shutdown or an upgrade, so the settings test (a POST, since it takes the
values to check in its body) is refused too.

## Execution Modes And Pools

Pools (lanes) are defined in `app/utils/executor.py`. `LANES` holds the queue's executor pools, selected by a task's `executor` independently of its scopes; the rest are off-queue.

| Pool | Workers | Used by |
| --- | --- | --- |
| `LANES["main"]` | 6 | `main` lane — every task that holds a scope, and the observations: containers', workers' and Domains' operations, discovery, certificates (renewal included), the platform backup and restore, backup discovery, deletion and retention, the settings checks and Tests, the release check, the tunnel listing, the metrics flush and its cleanup; the domain setup at boot |
| `LANES["common"]` | 1 | `common` lane — scheduled housekeeping that holds no scope: the logs cleanup, the history purge, the safety copies' cleanup, the daily summary |
| `UPDATES_EXECUTOR` | 2 | the pushed topics of the UI's Socket.IO connection (off-queue) |
| `NOTIFICATIONS_EXECUTOR` | 1 | `Notifications.notify` webhook sends (off-queue, fire-and-forget) |
| `LOGS_EXECUTOR` | 1 | Workers' Vector log ingestion and Sage's markers (off-queue, request-path; the one inserter of application and request lines) |

A lane thread is held only by blocking work: Cloudflare, S3, ACME's DNS polling, the `tailscale` CLI, httpx, encryption, and local SQLite and files. A worker's commands, a deploy's included, are asyncssh on the event loop and hold none, and a volume's archive transfer goes between the worker and S3 over presigned links, so a deploy takes no lane thread and a volume backup only uses one briefly if it writes a note sidecar to S3. Worker counts are **fixed limits on that blocking work, not derived from `os.cpu_count()`**, which in a CPU-limited container reports host cores rather than the container's allowance. A task is running, holding its scopes, from its dispatch, before it has a thread, so **every task that holds a scope runs on `main`**: on a one-thread lane it would hold its scopes while it waits behind the work there. `common` runs only scheduled housekeeping that holds no scope, one task at a time, and nothing waits for it. No task relies on a lane's size to keep it apart from another; scopes do that. `main`'s 6 threads cover the heaviest burst, the startup (about ten workers' setups with their Cloudflare calls, the renewal and the Domain pass), each call bounded by its timeout; not measured. Concurrent DB writes from lane threads are safe: Peewee keeps per-thread SQLite connections and the DB runs WAL + `busy_timeout`.

A task callable is sync or async, and `run_task` handles both:

- **async task** — awaited on the event loop; it fans blocking leaves out to its lane with `run_in_executor_with_context`. The task coroutine itself never occupies a pool worker.
- **sync task** — run entirely on its lane pool via `run_in_executor_with_context`.

**Ambient executor.** Before running a task, `run_task` binds its lane to the `active_executor` `ContextVar`. Any `run_in_executor_with_context(fn)` inside the task with no explicit `executor=` offloads to that lane, so the lane is declared once at `add_task` and inner call sites don't repeat it. `active_executor` is a `ContextVar`, so concurrent tasks on different lanes never see each other's binding.

**Fan-out is safe because orchestrators are async.** The Domain pass `await`s `asyncio.gather(...)` over its offloaded listings and removals. The async parent runs on the loop (holds no worker), so children just queue and drain on the lane pool — no parent-starves-child deadlock. A task is marked "running" once its scope is acquired, independent of pool-thread availability, so its offloads may briefly queue inside the pool; that is bounded throughput, not a stall. The invariant: **never make a sync task that submits to its own lane and blocks on the result** — that deadlocks a single-worker lane. (`run_in_executor_with_context` enforces part of this by requiring a running loop; keep any raw `submit` calls fire-and-forget.)

## Choosing A Task Shape

Three shapes are in use; pick by how the units of work relate:

- **One async task that `asyncio.gather`s its offloaded leaves** — for several *independent* remote operations that belong to one logical action and share one scope. The async parent holds no pool worker; the blocking leaves fan out and drain on the task's lane (bounded by its pool size). Use when the work is one operation internally parallelisable across targets: the Domain pass's listings of every worker, the zone and the tunnels.
- **Per-entity fan-out — one `add_task` per entity** — for *independent* work where each unit deserves its own scope, lifecycle, failure isolation, and DEDUP. The scheduler/orchestrator enqueues one task per entity with a per-entity scope: each container's lifecycle request or recovery, and each automatic backup of a volume on a container (`worker:<host>:container:<id>`), each worker's setup, discovery files and certificate copy, each Domain's apply. One slow or failing entity only affects its own task, and each is independently coalesced/rejected.
- **Sequential `await`s in one task** — for *ordered or dependent* steps that must not overlap: stop a container *then* back its volumes up; write a worker's config files *then* `compose up`. Parallelising these would corrupt ordering, so they stay serial even though they hold their scope for the full duration.

The invariant above still governs all three: a fan-out parent must be async (never a sync task blocking on its own lane).

**When adding or changing a task:** pick the shape above, declare its `key`, `scopes`, `executor` lane, `on_conflict` and `labels` at the single `add_task` call site, and **add a row to the [Task Catalog](operations.md#task-catalog)**. Keep comments and docs describing the *current* behaviour only — never the prior design.

## Data And Persistence

Main database:

- `/app/data/data.db`
- SQLite
- WAL mode enabled
- numeric primary keys in the main database use SQLite AUTOINCREMENT; resource models can declare opaque or natural
  primary keys, and log/metric shards have their own schemas
- some fields are encrypted through custom Peewee field types
- its schema is versioned by `PRAGMA user_version`, and at boot and after a platform restore the migration steps
  bring it to the models, in one transaction with foreign keys off (SQLite's procedure for changes that rebuild a
  table). An empty database is created from the models at the latest version; one at version 0 must have 0.1.3's
  schema, the baseline, and one from before it or from a newer Sage is refused. The pending steps run in order, each
  taking its version's schema to the next, and the runner (`migrator.migrate`) then compares each table with the model's,
  built in a throwaway in-memory database: columns, types, `NOT NULL`, primary and foreign keys, `CHECK` clauses and
  indexes. A difference, a failing step or data that refuses the change (a unique index, the foreign key check) rolls
  all of it back, `user_version` included, and raises `SchemaRefused`: the boot stops with one `[CRITICAL]` line
  naming what failed and linking the running version's release, and the database is as it was. The side SQLite
  files (logs, task logs, metrics shards) carry their own `user_version` and steps the same way and are migrated at
  boot too; holding history only, one that doesn't fit, whose migration fails or that isn't a sound database is
  recreated empty, so only `data.db`, migrated first, can stop the boot. What a run logs while it migrates,
  recreates or refuses a file goes in its log, `data/migrations/migration-<run>.log` (`GET /api/migrations`). How to
  write a step:
  [Migrations](development.md#migrations)

A Domain row holds its configuration only. Its apply results and what was seen of its artifacts are memory, held by
the `Domains` owner, and its status is decided from them when it is read: after a restart it is pending until an
apply or a scan. Running and queued operations belong to the in-memory task queue.

Additional storage:

- metrics SQLite shards
- the logs, a SQLite file for each kind and for each application under `logs/` (`services/logs/`):
  - each application's shard, `logs/<project>-<app>.db`: its lines as Vector sends them, with a full-text index (FTS5). `GET /projects/{project}/applications/{application}/logs`, with a worker, a search, a window and a `limit` (at most `LIST_MAX_ROWS`, 1000, which is also the default), returns the newest `limit` that match, in the order they were stored, and whether there were more.
  - markers: what Sage did to a container, written when the action ends with its outcome and its task's id (`mark` in `services/manager/lifecycle.py`, `Logs.write_marker`): a line of the container's worker at the manager's time, in a stream of its own, `sage`, written on `LOGS_EXECUTOR`. A deploy, stop or delete, a failed action, a reset, a recovery, a backup, a volume restore and a worker's reboot each leave one; a marker that cannot be written is a warning, never the action's failure.
  - the search finds the text anywhere in a line, in any case: a `LIKE` on the index, which the `trigram` tokenizer serves for three characters or more, walked newest first and stopped at the cap. A shard made before the tokenizer is scanned.
  - the requests, `logs/requests.db`: Traefik's access lines (none from the registry's router, which turns them off, or from the routes Traefik answers itself: discovery and the `/ping` probes) parsed into start time, worker, host, method, path, status, duration, router, service, client and size, with no full-text index. `GET /requests/`, with a worker, a method, a status class, text in the host or the path, a minimum duration, only those a router matched (`routed`), a window and a `limit` (as the application logs'), returns the newest `limit` that match, newest first, and whether there were more.
  - the task logs, `logs/tasks.db`, with no full-text index: the lines the manager logs inside its queued tasks, read by task. `GET /tasks/{task_id}/logs` returns every line, in the order they were written. Each container operation is a task of its own, so a container's lines are its operation's task's. A task removed before it starts has its `<name>: cancelled` line in its own log (the queue sets `task_lines` to it around that line), and the request that removed it a line naming it in its own. A command on a worker is one line with the command, and its output lines unless it is a read-only listing (`exec_command`'s `listing`); a file written to a worker is one line naming it.
  - every time in them, and every time a query or the retention compares with them, is UTC with nine digits of fraction and `Z` (`stored_time`), so that times compare as text: Vector and Traefik leave out trailing zeros.
  - A shard is bounded by size as well as age (`Logs.trim_shard`, `Logs.trim_total`; limits in `config.py`, see architecture.md). A shard file does not shrink when rows are deleted, but later writes reuse the freed pages, so the limit applies to the data (pages less free pages) and a file that is far bigger than the limit is rewritten (`VACUUM`). Deleting by `ts` uses an index on it, which also serves the time-range queries of the log view. Writes use `BEGIN IMMEDIATE`: the full-text index trigger reads before it writes, and a plain `BEGIN` fails with "database is locked" when another connection writes at the same time (the trim or the cleanup).
- on each worker, Traefik config and revision stamps under `/opt/sage`

## Scheduler Notes

The [scheduler and data-write reference](operations.md) shows the execution flows, exact
[scheduler timetable](operations.md#scheduler-timetable), scopes, synchronous route writes,
startup work and other model writers. `app/scheduler.py` owns the cron/interval registrations;
the operation queue owns execution and mutual exclusion.

## Task Catalog

The complete [Task Catalog](operations.md#task-catalog) lists every operation, its initiating
sources, scope set, executor, admission policy and state changes. It includes internal
follow-ups and distinguishes inline work from independently queued tasks.

## Settings Status

The `settings` part of `GET /api` gives each section (`tailscale`, `cloudflare`, `s3`, `notifications`) a state and optional details:

- **Section states:**
  - `not_configured`: optional service not configured (Tailscale and Cloudflare are env vars, so they are always configured and checked as set).
  - `applying`: a check or apply task is queued or running (`APPLYING_TASKS` in `services/manager/settings.py`, by key, including `task_id`), excluding the scheduled 5-minute check (`("check_<section>", "scheduled")`). Tailscale's applying check covers only the manager's own tailnet node.
  - `ok`: last check passed.
  - `retrying`: last check failed with a transient error (network, timeout, 5xx/429); the 5-minute check retries.
  - `error`: needs user action (bad credentials, missing bucket/zone).
  - Separately, each section's `testing` flag reports whether `test_<section>` is queued or running (found in the queue by key via `testing_sections`, firing `settings_testing`).
- **Cloudflare specifics:**
  - While disconnected (`Cloudflare.connection`: zone, account, or platform tunnel not found yet), Cloudflare reports `retrying` or `error` with the last connect failure ahead of its check (fires `cloudflare` on `info`).
  - Also `error` for invalid certificates or retained maintenance errors (including failed renewal of a still-valid certificate).
  - `details` for the read-only page carries: account and tunnel ids (dashboard links), platform tunnel health (`healthy`, `degraded`, `down`, `inactive`, or none while unknown) from minutely `list_tunnels` (`Cloudflare.tunnel_statuses`, cleared after `TUNNEL_LISTING_STALE_SECONDS`, firing `tunnels` on `info`; each worker's `WorkerState.tunnel` reads the same listing; the Cloudflare check only confirms the platform tunnel is in the account), and the certificate inventory (`id`, desired `names`, `valid`, `expiry`, `error`) for manager, discovery, and each worker (including pending retirement).
- **S3 endpoints:** Save checks the HTTP or HTTPS URL, host and optional port before writing settings. If startup or platform restore loads a malformed endpoint, Sage keeps the saved values editable, disables S3 and skips backup discovery. The scheduled check reports the error in Settings. Saving a corrected endpoint re-enables S3 without restarting.
- **Notifications specifics:**
  - Independent channels (`CHANNELS` in `services/notification.py`, one settings field each); the section is configured once any channel is set, and its check reads every configured webhook without posting.
  - Any failing channel puts the section in `error` (`retrying` only when every failing channel had a transient error); the message names failing channels and `channels` maps each failing field to its reason. Check failures never include a webhook URL (contains the token).
- **Save, scheduled check, and explicit Test:**
  - **Save (`settings_saved`, `services/manager/settings.py`):** after validation and persistence, installs the section's consumer (`S3`, `Notifications`) from `Settings().snapshot(key)` (consumers keep the revision they installed, ignore older ones, and never read `Settings` directly), requests backup discovery for a saved store, and queues a visible check when configured (`applying` until done). Optional services (`S3`, `Notifications`) are guarded before use — scheduled triggers skip quietly when unconfigured, user actions get a 4xx; Cloudflare is always configured and never guarded.
  - **Scheduled check (`request_settings_checks`, every 5 minutes and at startup):** queues `("check_<section>", "scheduled")` so it does not show `applying`. Both Save's check and scheduled checks hold `settings:<section>` on `main` with `REPLACE` on their key, so they take turns. Checks record results against the revision checked (`Settings.record_check`), so a concurrent Save drops stale results.
  - **Explicit Test (`request_test`, `POST /settings/{s3|notifications}/test`):** checks request values (saved or not) with side effects (S3 writes/deletes a marker object; notifications posts a message). Runs as `test_<section>` on `main` with no scopes, `DEDUP` on its key (409 if one is already queued or running), and candidate values in `inputs`; uses `SETTINGS_TEST_TIMEOUT_SECONDS` and `SETTINGS_TEST_RETRY_DELAYS` like scheduled checks. Outcome goes to one task log line and one row on feed `setting-tests:<section>` (ephemeral, only active followers see it).

Backups live in S3, which is optional: creating, discovering, restoring or downloading a backup is refused with 409 until S3 is configured, and the backup triggers skip. Deleting a completed backup queues its archive's deletion, after which its rows are marked deleted; until then it is listed as being deleted, and a restore or download of it is refused; a deletion refused because its store is no longer configured leaves those rows alone. A backup that was not completed has no archive and is marked deleted at once; one still being taken can't be deleted.

**Downloading a backup** (`GET /backups/{b}/download`, also nested under a volume): the manager refuses a backup that was not completed or is being deleted, checks the object is still in S3 and answers with a presigned GET link that expires after 60 seconds (`BROWSER_LINK_SECONDS` in `services/s3.py`) and asks for the file as an attachment with a name that says which volume it is from. The browser then fetches the file from S3 directly, so no backup passes through the manager. The link is made when asked for, never stored or listed, and S3 checks its expiry when a request starts, so a download already under way isn't cut off. Whoever has a link can read the file until it expires, but the file is encrypted and authenticated with `ENCRYPTION_KEY` (see Settings → S3 for the `openssl` command that opens it). Who may ask for a link is the same as for every other route: whoever the tailnet policy lets reach the manager. Every presigned link states its validity: the links handed to workers for volume backup and restore use `WORKER_LINK_SECONDS` (1200 s; the upload starts after the archive is built, which the script's 900 s command timeout bounds) and reach `curl` through a `--config` file, so they stay out of its command line. The download route is a GET, so it also works while Sage is paused or restoring. The S3 endpoint has to be reachable from the browser, and over https (a browser may refuse to save a file from a plain-http endpoint opened from an https page).

A container's operations (Deploy, Stop, Delete, backups, a volume restore, recovery and reset) and a Domain's apply re-fetch their target by id with `get_or_none` and treat a missing row as a **quiet no-op**; a volume restore whose backup or target volume is gone is refused with a `rejected` event. Instant deletes can interleave with queued work; Domain artifacts keep their record id for the pass's cleanup. `remove_worker` returns for a missing worker, but fails loudly when its precondition re-check finds containers. See [consistency boundaries](operations.md#consistency-boundaries).

Each Backup has an opaque primary key; backup action URLs, catalog deletion plans and queued source references use
that id. Lists order by `created_at` descending, with the opaque id breaking timestamp ties consistently. A volume
restore requires that selected source row before lifecycle effects; a missing selection is rejected. Once checked,
the captured source and storage session are used
through the download and result, even if another store's discovery removes its catalog row.

### Containers

Container create is an **instant route-side model write**, like most entities' CRUD — not a queued task: its command (`attach_container`) recomputes the application's `container_count` from the rows in its own transaction. Only a container's Delete is queued (it does remote cleanup).

**Container lifecycle.** Deploy, Stop, and Delete are per-container tasks (`services/manager/containers.py`) on scope `worker:<host>:container:<id>`:

- **Keys, precedence, and admission (`PRECEDENCE` in `services/containers/decisions.py`):**
  - Applied in queue admission via `refused_by` and `cancels`. There is no separate Cancel — Stop is Cancel.
  - Keys: Deploy `("lifecycle", <id>)`, manual backup `("maintenance", <id>, "backup", <volume ids>)`, restore `("maintenance", <id>, "restore", <volume id>)` — all `REVISE` (latest replaces a waiting request of the same kind; refused while running; distinct kinds queue behind one another so a backup queued behind a Deploy is refused once the container runs).
  - Stop (`("stop", <id>)`, `DEDUP`): removes queued Deploy, manual backup, restore, automatic backup, and corrections, and cancels the running one before running itself. Shared tasks it does not name (such as Traefik's attachment) stay and run before it. While queued or running, other requests on the container are refused (automatic backup quietly) and another Stop joins it.
  - Delete (`("delete", <id>)`, `DEDUP`) outranks Stop; forced Delete (`force_delete`, key `("delete", <id>, "force")`, intent `delete`, shown as Delete) outranks Delete too as the escape hatch. Both remove/cancel what Stop does plus Stop (and Delete for forced), refuse all lower-precedence requests in admission (including a resumed Delete, which the minutely look then skips), and regular Delete is refused by forced Delete.
  - Any request except Delete is pre-checked via `request_refusal` → `container_refusal`: refused if a Stop/Delete is queued or running, if another own operation runs (except Stop; requests wait behind an automatic backup), or if `recovering`.
  - Bulk requests (Deploy all, Stop all, application manual backup) pre-check every container first and refuse whole if any refuses; otherwise they admit all containers atomically via `add_tasks` (any concurrent `blocked`/`busy` refuses the whole batch).
  - Stopped-container checks: manual backup and restore require each target container to be `inactive` (`maintenance_admission` → `maintenance_refusal`). Volume deletion (`request_volume_deletion`) requires every container of the application to be `inactive` with nothing queued; `delete_volume` also refuses in its transaction while any container has `intent=deploy`. Conversely, Deploy (after recording its intent) refuses a snapshot naming a volume deleted since (`volume_deleted`) or a CPU limit exceeding the worker's current reported CPUs (`cpu_limit`); the next Deploy prunes deleted volume folders.
- **Intent persistence (`Container.intent`, `services/containers/commands.py`) and resumption:**
  - Written as the task's **first step under the container's scope** (so unadmitted requests write nothing, writes serialize in start order, and resume never sees an intent whose task didn't start).
  - Unstarted queued requests are cancelled on Manager exit and not resumed; a Stop/Delete that cancelled a running Deploy leaves the Deploy's intent until the Stop/Delete starts.
  - Deploy clears its intent on outcome (success, failure, or refusal); Stop and Delete clear theirs only on success (failed ones stay pending). Loop shutdown cancellation is not an outcome and leaves the intent.
  - While a Stop or Delete is pending (queued or failed awaiting retry), headline is `stopping` or `deleting` (from queue while queued, else from intent; Delete ahead of Stop, ahead of `recovering`, `error`, and `checking`; `available` still follows record and runtime alone), lower-precedence requests are refused (`request_refusal` reads intent as well as queue), automatic backups skip it, and a start-time refusal sends a notice like a failure.
  - Minutely `observe_containers` resumes standing intents through the same `request_*` function on reporting workers with nothing queued/running (`DEDUP`, cancels nothing): Deploy resumes once reconciliation is clear (record read, settled, recovery done), capturing fresh inputs (clearing intent with an error notice if no longer deployable); a Git Deploy never builds when resumed: it runs the build its task recorded with the intent (`Container.intent_params`, written and cleared with the intent, `{"build": <task id>}`), refused as not deployable when that build is gone, didn't succeed or was of other build inputs than the fresh snapshot's, and asked again at the next look (`Conflict`) while its build worker isn't online; Stop/Delete resumes before any correction every minute until it succeeds (resumed Delete is not forced). A platform backup clears every intent and its params.
- **Execution, records, and containment:**
  - Config edits are instant and apply on the next Deploy; Deploy captures `DeployConfig` once (Deploy all shares one snapshot across independent per-container tasks).
  - Under scope, the task re-fetches the row (missing → quiet no-op) and reads the worker's record via `Containers` (`services/containers/targets.py`). Refused (`rejected` event, no effects) if worker unreachable, record unreadable or another Sage's, or prior operation unsettled (`lifecycle_refusal`). A settled pre-restore record of this Sage (different `state_generation`) does not refuse and contributes nothing to the new record.
  - The task runs `stop_leftovers`, records the executing operation, stops the container (`docker compose -p sage-<id> down`) and verifies nothing runs. Runtime checks use `docker ps -a` and match the exact container name. Only a successful listing can establish absence.
  - **Deploy gets its image first**, in `begin_lifecycle`'s `prepare` while the container still runs, after the `volume_deleted` and `cpu_limit` pre-checks and `stop_leftovers`, each command a placement unit:
    - Git: the Deploy's `build` param names its build (below); unless that `Build` row succeeded with the build hash of the Deploy's own snapshot it is refused, `build_missing` (gone, or of other build inputs) or `build_failed` with the row's reason, with no notice of its own (the build sent it). Then `docker pull` of `<application id>:<sha>-<build hash>@<digest>` from the build worker's registry: on the build worker itself at `127.0.0.1:5000` (`LOCAL_REGISTRY`), on another worker at `registry.<subdomain>.int.<domain>`, that worker's subdomain now (while a subdomain change converges, such a pull fails, before the stop); what runs and is recorded is that reference.
    - Docker: `docker pull <image>` (`PULL_TIMEOUT_SECONDS`), with its `DOCKER_AUTH_CONFIG` in a private `config.json` under `WORKER_TMP_DIR` that the pull removes ([Env References](architecture.md#env-references)); the digest from that pull's own `Digest:` line, so what runs, `<image>@sha256:<digest>`, is what is recorded even if another pull of the tag lands meanwhile.
    - A failure is a refusal with a detail (`leftovers` or `pull_failed`, `Refused.detail`): `rejected` event with the detail, the record and the running container untouched, an error notice with the detail, the intent settled. A cancel during it leaves the record untouched.
    - What it got becomes the operation's `details` (`Prepared`, `deploy_details`): the image by digest, a Git application's `build`, `ref` (none for the default branch) and `commit`, and `version`, `<tag> (<short digest>)` (`latest` without a tag, only the digest when pinned by one) or `<ref or default branch> (<short commit>)`, and `emergency_mode: true` for a Deploy in Emergency mode (absent otherwise). `record.json` keeps them with the operation, and every event of the operation names them under its own reason (`record_container_event`), `admitted` through `failed`, `interrupted` and `recovered` from any task; the success notice names the version and Emergency mode ("deployed v1.2 (…) in Emergency mode"), as do the task log and the marker in the application's logs.
  - **The build (`build`, `services/manager/builds.py`)** is a task of its own on its build worker's build lock (`worker:<host>:build`, `build_scope`, a sibling of the stack and the placements, so one build runs at a time there and worker-wide tasks exclude it), keyed `("build", <application id>)` with `REPLACE` and `cancels` of the running one: a new Deploy or Deploy all of the application supersedes its build queued and cancels the one running, so the Deploys waiting on those refuse at their pre-check. A Git Deploy or Deploy all makes the build's id (`new_id()`), chooses the build worker from memory (`choose_build_worker`, `build_worker`: of the workers enabled for builds that are reachable and set up, a target of the request, else the one with the fewest builds queued or running, then the first; a `ValueError` with none enabled, a `Conflict` with none online), and admits in one `add_tasks` the build, then each Deploy `after` it with the id in its `params["build"]`. The build takes the request's frozen `DeployConfig` and:
    - re-checks that its application exists (else does nothing) and that its worker runs builds and is set up (else fails with a notice), and records its `Build` row `running` (`begin_build`);
    - stops the worker's leftover `sage-build-*` units (`stop_build_leftovers`), as the build lock's writers and the whole-worker ones do, before any other step;
    - resolves its ref to a commit (`resolved_sha`: a full commit as it is, else an annotated tag's commit, a tag, a branch, or the default branch without a ref) with the worker's `git ls-remote` (a build worker needs `git`; without it the command fails and so does the build), a `sage-build` unit; an application's `GIT_AUTH_TOKEN` build secret reaches it from a private env file in the run dir, sourced by its shell, as BuildKit sends it (`http.extraHeader`, Basic `x-access-token`), never on a command line;
    - asks its registry for the tag `<application id>:<sha>-<build hash>` (`curl -I` on the worker at `127.0.0.1:5000`, accepting every kind of manifest; a worker that runs builds needs `curl`), which ends it when the tag is there; the build hash (`build_hash`) covers the repository, the Dockerfile's path, the build args and the build secrets (only their hash), their references filled in ([Env References](architecture.md#env-references));
    - else runs `build.sh` in its private run dir under `WORKER_TMP_DIR` (`0700`, each build secret and a `DOCKER_AUTH_CONFIG`'s `config.json` a `0600` file, removed as the script exits), a `sage-build` unit: `docker buildx build --push --metadata-file … --cgroup-parent /sage.slice/sage-apps.slice` (`config.APPLICATIONS_SLICE`'s cgroup path, so `RUN` steps share the applications' memory limit and an out-of-memory kill stays in the slice) of `<repo>#<sha>[:<folder>]`, the digest from the metadata's `containerimage.digest`; `BUILD_TIMEOUT_SECONDS`;
    - records its row `succeeded` with the commit and digest as its last step, after every await (a run dir the script didn't take over removed first), so a cancel at any await records it `cancelled`; or `failed` with the reason (exit 137 or "killed" reported as out of memory, naming the worker and its memory, `build_failure`) and one error notice for the Deploys it holds back, or `cancelled` before any await of its cleanup. Its last write goes by task id and changes nothing once the row is gone.
  - **`Build` rows** mirror what each registry holds (succeeded rows) and keep each build's outcome; they go with their application or worker (foreign keys cascade), with a worker's builds turned off (`update_worker`), with their digest when the registry cleanup deletes it (`forget_digests`), and, once they ended without an image, with the history after `RETENTION_DAYS` (`purge_builds`). Rows left `running` are settled `interrupted` from the database alone at Manager startup and after a platform restore, before the queue reopens (`interrupt_builds`). **Build discovery** (`discover_builds`, under the build lock, at the end of each successful setup of a worker that runs builds, so after startup and a restore too) deletes a row only when the registry, asked on the worker at `127.0.0.1:5000`, answers `/v2/` with 200 and the manifest with 404; any other answer keeps every row.
  - **Deploy then** writes placement files (`services/containers/rendering.py`: one Compose template running the image it got with `pull_policy: never`, and the application's [files](architecture.md#application-files) in a `files/` dir emptied first, mounted read-only; a `secrets/` dir left by an older release is removed), keeps the dirs of the snapshot's volumes and of any volume configured since (a restore may have filled one while a Git Deploy waited on its build) and prunes Sage's others, those of deleted volumes, runs `compose up -d --wait --remove-orphans`, verifies this deployment runs, and commits `applied` (with `image`, the pulled image by digest, and for a Git application `build`, the build's task id), `settled` (with worker `boot_id` from `inspect_runtime`), and `verified_on_worker_at` (rounded up to the second). Application containers carry no Docker restart policy, so crashes stay exited until user action.
  - **Transient systemd units (`placement_unit`: `sage-run-<container id>-<random id>`):** wrap Compose `up`/`down`/`stop`/`start`, the Deploy's `docker pull`, cleanup of secrets and files, volume directory creation and pruning, placement removal by Delete or orphan cleanup, `backup.sh`, `restore_stage.sh`, and `restore_apply.sh` because Tailscale SSH leaves remote commands running after disconnect.
    - Under the owning queue scope, the Manager lists the matching units and validates their complete service names before sending any stop. Only those exact names go to `systemctl stop`, so a delayed stop cannot select a later operation's unit. A failed stop can mean the unit is already gone. Sage requires a successful, empty `systemctl list-units` result for the original group after stopping it, or for the exact name when stopping one command directly. This check only sees units registered with systemd at inspection time.
    - A failed `docker top` only clears the placement when a successful Docker listing confirms the exact container is absent, created or exited. An unreadable process environment blocks cleanup unless the process has disappeared or its status confirms it is a zombie. After killing marked processes, Sage checks again for up to five seconds.
    - On dropped connection or deadline timeout, `exec_command` stops the unit (over a fresh connection after evicting a lost one; over the same connection on timeout, leaving it pooled for other tasks until keepalive closes a dead one) and raises either a normal failure once stopped or `CommandError(running=True)` if stop cannot be confirmed.
    - Channel close without exit status/signal counts as a dropped connection (stops unit, does not evict). Only a lost connection is evicted from the pool (specifically the connection it came from, never a newer one).
    - Each command gets 30 seconds (`SSH_COMMAND_START_SECONDS`) to open its SSH channel and receive the execution acknowledgement on a connected worker. The execution deadline starts separately. A startup timeout keeps the connection pooled and ends the attempt without replay. Before channel open no command has run. After open, timeout or cancellation closes that channel and attempts to stop the possibly running unit. The stop command has the same startup bound.
    - Connection drop after channel open while starting stops the unit and retries once under the same name if stop is confirmed; drop during channel open (nothing ran) and unitless short commands retry immediately.
    - On task cancellation, stops the unit over the same connection before propagating; a failed stop is logged and left to the next leftover stop.
  - **Failures and unconditional `stop_leftovers`:** a failure once the operation began (including its record's write) stops the container and settles stopped/failed, or leaves it `recovering` if the stop cannot be verified or the failed command may still run (no rollback). Every placement writer (Deploy, Stop, Delete, reset, recovery, `reboot_start`, orphan cleanup, every backup and restore, and Traefik's attachment to the networks of the containers it holds) unconditionally stops leftover units and marked volume commands before its first image, runtime, volume or Docker-network step and before its record, whatever it observed, and aborts without further work (leaving the record `recovering` where written; a Deploy, which stops them before its image and its record, is refused) if unconfirmed.
  - **Stop and Delete (`TAKE_OVER`):** never wait for old work — an unsettled or unreadable record does not refuse them; the superseded operation gets an `interrupted` event; both unconditionally stop leftover units (by exact name under `sage-run-<id>-*`, verifying none active, else leaving `recovering`) and cancel queued/running backups for the container.
    - Stop runs `compose down` and settles stopped: `inactive` on success, or `error` when inheriting an interrupted volume restore failure (`inherited_failure`, `"its restore was interrupted"`); an interrupted automatic backup is left stopped, not resumed.
    - Delete runs `down --volumes --remove-orphans` (removing no image), deletes the placement dir including volume data, records success, deletes the row and domains (`detach_container`), and forgets it in `Containers` (any recreated artifact becomes an orphan). If directory removal may still be running, Sage records the failure locally and keeps the Delete intent for retry without writing inside the directory. Forced Delete on an unreachable worker deletes only the row and notes the worker was not cleaned up.

**Config-changed indicator.** A deploy's record keeps `applied.config_hash`, its deployment's hash (`deployment_hash`, `app/services/containers/rendering.py`): its snapshot's `content_hash` (SHA-256 over type, image, repo, path, and env, args, build secrets and command with their references filled in, the sorted (volume id, mount path) pairs, the (file id, mount path, filled-in content) triples by path, the health check and the limits) with the Compose template's digest, so a release that changes the template shows every deployed container as changed. The container's view compares it with the current inputs' deployment hash (`decide_container`): current, dirty, not deployed, or unknown without a readable record of this Sage.

**Container status.** Status is derived on demand by `Manager().container_states(containers)` (`services/containers/state.py`) via `decide_container` — never stored in the DB:

- **Inputs:** the `Containers` owner's last read/written record, the worker's newest report via `runtime_of`, the running queue operation, pending `Container.intent` (pending Stop/Delete → `stopping`/`deleting`), and the current application inputs' deployment hash. Queued requests do not alter the headline decision and are exposed separately in the payload (`queued`, in order with task ids).
- **Headline vs. runtime invariants:**
  - Unreachable worker → headline `error`, runtime unknown/unreachable, last observation kept.
  - Reachable worker with stale report → headline `checking`; routing and discovery remain unchanged.
  - Running unhealthy container → headline `error` (`unhealthy`), offline in discovery, its routes kept, never stopped or restarted.
  - Failed manual lifecycle action → settles `error`, which a running observation does not erase.
  - Pre-restore record/runtime of this Sage → reason `restored`; another Sage's → reason `authority`.
  - Emergency mode (`Applied.emergency_mode` from `emergency_mode`, running `sleep infinity` with `init` and no health check/command) → headline `emergency`, not available (its routes stay and answer 502, discovery offline), active for Deploy/Stop/Delete, refused (`emergency`) for live manual backup/restore, skipped by automatic backups.
  - Unsettled or unreadable record with no running operation → `recovering` (`interrupted` or `invalid_record`; an interrupted automatic backup shows `checking` while being restored).
- **Change publication:** pages are notified when `Containers` updates a record, when a report changes a container (`containers_reported`), when queue facts see a container's running/queued tasks change, and via quiet minutely `observe_containers` (whose fact notifies only containers whose state changed with time alone, e.g., stale report).

**Container reconciliation.** After notifying pages, `observe_containers` runs `correction` (`services/containers/decisions.py`) and `reconciliation` (intent vs. correction precedence). Containers with a running operation are skipped.

- **Triggers:** unread record → `read_record` (under container scope); everything else waits for a current worker report: failed record read → re-read; unreadable/unsettled record → `recover_container`; pre-restore record or current runtime contradicting its record (running after settled stop, wrong deployment, wrong `state_generation`, or running with record confirmed absent) → `reset_container`; settled running deployment not running after worker reboot (reported `boot_id != settled.boot_id`, with no Deploy/Stop/Delete pending and no Deploy queued) → `reboot_start` (same `boot_id` crash is never auto-started). Only current runtimes count; another Sage's record/runtime is untouched.
- **`recover_container`** (visible, container scope): requested every minute while an incident stands; stops leftover units and container, settles stopped/failed (`interrupted`, or reset for unreadable record) under current authority (keeping `applied` only if same authority) so a subsequent Deploy can run. Unconfirmed stop → `recovery_failed`, stays `recovering`.
- **`reset_container`** (visible, container scope): re-reads record and inspects runtime directly under scope, re-decides, and only if still needed stops the container and records the cause (`RESETS`) as settled failure.
- **`reboot_start`** (visible, container scope; outranked/cancelled by Stop and Delete, refused while Deploy queued/running, headline `starting`): re-fetches container, skips if intent pending, re-reads record/runtime/`boot_id` under scope, runs `stop_leftovers` and `docker compose -p sage-<id> start` as a transient unit, verifies applied deployment runs, settles `record.json` with new `settled.boot_id` keeping `applied` unchanged (preserving `dirty` and Emergency mode), and requests Traefik networks. Failure goes through `fail_lifecycle` (contained, settled stopped/failed, notice, no retry loop). `reboot_worker` triggers `observe_containers` immediately on verification. All three reconciliation tasks append container events and a log marker.
- **`list_records`** (every 10 minutes): lists placement directories and records on each reporting worker outside container scopes (never overwriting `Containers`) and queues `read_record` for any container whose listed record differs from the held one.

### Backups And Restore

**Volume backups.** Backups are per container (`services/manager/backups.py`), archiving chosen volumes from `containers/<id>/volumes/<volume id>` via `backup.sh` (encrypted and uploaded via presigned link to `backups/applications/<volume id>/<container id>/<timestamp>_<archive id>.tar.gz.enc`).

- **Row lifecycle and store pinning:**
  - The request writes no `Backup` row (so replaced, cleared, or refused tasks leave none). At start, the task records one `running` row per still-configured volume with start-time key, slot (manual: request time), and `storage_id`; missing container/volumes is a no-op, and a changed store records nothing and is refused.
  - Each archive runs the volume's backup command captured at task start and settles succeeded/failed (no retries); a deleted volume cancels its row, a changed backup command fails that volume before archiving (others proceed), a Stop/Delete cancels running rows as its first step (even if later refused), and other failures fail remaining rows (`failing`). Tasks cut off by shutdown leave unfinished rows for startup discovery.
  - Store identity is captured at request time under scope `backup:store:<identity>:write:<container id>`; the task takes one session at start and refuses if the configured store changed.
- **Manual backups (`backup`, maintenance slot):** kind is determined by the volumes at task start; mixing volumes with and without commands is refused at request and re-checked at start (`mixed_volumes`).
  - *Without backup command (`backup_stopped`):* `request_backup` queues one per application container, refused unless every container is `inactive` (re-checked against live runtime at start); key `("maintenance", <id>, "backup", <volume ids>)` replaces only waiting requests for the same volume set. A failed archive fails the container like any manual action (stopped, error) while keeping archives that succeeded.
  - *With backup command (`backup_live`):* refused unless every container is `active` (re-checked at start against applied deployment). Writes no container record and never touches runtime: runs `stop_leftovers`, executes each volume's command via `docker exec` from `backup.sh` (stdin script, marked with a fresh `SAGE_VOLUME_COMMAND=<id>` so `stop_leftovers` lists and kills only previously identified orphaned exec'd processes on disconnect/failure), and archives the volume. Command failure/timeout fails that volume with nothing uploaded and runs `stop_leftovers` again; failure sends a notice + `backup_live` event and leaves the container running.
- **Automatic backups (`backup_automatic`):**
  - *With backup command (`backup_live_automatic`):* never pauses the container; skips held slots and silently no-ops (no row/event) when the container is `stopped_by_intent` (no record, or own current record stopped and settled) or `emergency_by_intent`. If the container should run and doesn't, fails with a notice.
  - *Without backup command (`backup_preserve`):* one volume per task, keyed by container + volume + slot on the container's scope (so volumes on the same `backup_schedule_cron` pause the container once each; slots run sequentially). Silently no-ops if slot already held (`slot_due`, see [Scheduler Timetable](operations.md#scheduler-timetable)), volume gone, or `emergency_by_intent`. Startup catch-up (`request_backup_catch_up`, separate from `request_startup` so platform restore doesn't trigger it) queues each schedule's most recent pre-start slot (including platform). Requires last intentional outcome succeeded and matching runtime (refusal/unreachable fails immediately, no retry). Records baseline in the operation (running state, deployment, Docker container IDs), pauses via `docker compose stop`, archives, and resumes via `docker compose start` regardless of archive outcome, verifying the same Docker containers run the same deployment. Failed archive with runtime restored keeps settled outcome and fails the task; failed resume stops and settles failed. Refusals record `rejected` events, fail the task, and send a notice.
- **Volume restore (`restore`, maintenance slot):** restores any configured volume's archive into any volume of any container of the application on any worker (tasks and markers name both volumes). Omitting `volume` selects the volume in the URL. A supplied target must be a nonempty volume name. Holds `backup:store:<identity>:archive:<hash of key>` (shared with archive deletion); refuses if store changed or backup/volume missing; writes no `Backup` row. Runs in two phases (both wrapped in `placement_unit`):
  - *Phase 1 (pre-effect staging):* `restore_stage.sh` locks down its temp folder (`0700`), downloads via presigned link, verifies MAC, decrypts, unpacks into `unpacked/` (`0700`), and deletes its temp work dir and script (secrets) before exiting; the task then stops leftovers (`stop_leftovers`) and re-verifies that the volume still exists with unchanged backup/restore commands and that the runtime still matches the restore rule. Any failure, cancellation, or crash before the executing record is written cleans up the temp folder and leaves `record.json`, the volume, and the container's runtime untouched (`Stop` settles `stopped/succeeded`).
  - *Phase 2 (point of no return):* writes the executing `record.json`, then runs `restore_apply.sh` (verifies the staged directory exists before wiping the target volume's contents, moves files in preserving mount point and archive mode/owner, removes the temp folder, and runs any `restore_command` inside the container via `docker exec`). Any Phase-2 failure (including a failed `restore_command`, `still_running` disconnect, or runtime mismatch) stops leftovers where confirmed and composes the container down via `fail_lifecycle` (`stopped/failed`, or `recovering` if `still_running` / unconfirmed stop); any `Stop` or Manager crash inherits `"its restore was interrupted"` (`inherited_failure` / `recover_container`) and stops the container `stopped/failed`.
  - *Without backup command (`restore_stopped`):* requires `inactive` (or never deployed, re-checked at start and after staging). Phase-2 success commits `stopped/succeeded`; Phase-2 failure or interruption leaves `stopped/failed` (volume possibly part-replaced), allowing Deploy or Stop (which settles `stopped/succeeded` so restore can retry; manual backup/restore refuse a container whose last action failed).
  - *With backup command (`restore_live`):* in-place restore; requires `active` or `inactive` (or never deployed), and `active` when a restore command is set (re-checked at start and after staging). While executing in Phase 2, `available` is `False`, so discovery may go offline on the next check until the restore settles. Phase-2 success verifies the runtime still matches the prior settled goal, settles the operation keeping `applied`/`settled` unchanged. Phase-2 failure or interruption composes down to `stopped/failed` (retrying with a `restore_command` requires Deploy — or Emergency mode to inspect/fix — first; without one, Stop clears the error).
  - *Recovery:* reconciliation recovers an interrupted automatic backup by stopping leftover units and restoring its baseline immediately (keeping settled outcome), or stops/settles failed if restoration fails or predates a platform restore (leaves `recovering` if start may still run).

**Backup catalog.** The `Backup` table tracks one row per backup slot (`status`: running, succeeded, failed, cancelled, interrupted; `container_id` and `worker_hostname` kept even after container deletion; `slot_at`, `automatic`, `reason`, `deleted_at`):

- **Mirroring and key format (`services/manager/backup_catalog.py`, `reconcile_catalog`, `services/backups/`):**
  - Volume archives use `<timestamp>_<archive id>` (`services/backups/keys.py`); platform backups use `backups/platform/<name>_<release>_<schema version>.db.enc` (unique even within the same second; discovery and retention accept only matching keys).
  - Platform backups with a higher schema version than this Sage are refused at request time (`platform_restore_refusal`, UI disabled with reason).
  - Store tasks pin store identity and hold `backup` (clearing), `backup:store:<identity>` (discovery, retention, volume archive deletion), or a child scope (single archive write/read/delete), never touching a newly configured store.
- **Deletion, volume/app cleanup, clearing, and retention:**
  - Deleting a completed backup queues `delete_archive`, which removes that exact key from its recorded store and then calls `mark_deleted` for matching store + key (retaining the row hidden from pages/lookups so its slot and key stay recorded; failed/cancelled deletion keeps rows; unconfigured store refuses before effects). Non-completed rows are marked deleted immediately with no task; running backups cannot be deleted.
  - `delete_volume_archives` (queued on volume delete — refused while a backup runs — and per-volume on application delete, whose rows cascade) lists and deletes `backups/applications/<volume id>/` under store scope then marks rows deleted (no-op if unconfigured).
  - `clear_store` (Settings → S3 → Delete all backups) requires the confirmed endpoint, bucket and base path to match the configured store before admission. Leading and trailing slashes on the base path are ignored. The task deletes `<path>/backups/` under `backup` scope then deletes all rows of that store (failure triggers discovery). Note: a volume backup whose worker went unreachable before its script stopped may still upload until `WORKER_LINK_SECONDS` expires; clearing again removes it.
  - `prune_backups` (daily) deletes S3 objects older than `config.RETENTION_DAYS`, then deletes corresponding rows (including already-deleted items before any folder failure) and old non-completed/deleted rows.
  - `S3Session.delete_key` lists its prefix once and retries each batch independently (keys already gone from a prior attempt with a lost reply report as deleted).
- **Discovery (`discover_backups`, at startup, on request, after S3 save, or platform restore):** lists platform + volume objects, then in one transaction drops other-store rows and undeleted completed rows whose object is gone, settles pre-start `running` rows (`succeeded` if object present else `interrupted`), and inserts unlisted objects (volume archives only if volume is still configured by id, updating name/source). Non-completed and deleted rows stay without objects. Archives with queued/running deletion stay listed with `deleting` (`deleting_archives` from queue key) until removed; discovery drops stale rows if removed before restart.
- **Listing and access:** pages list only undeleted rows of the configured store (`services/backups/payload.py`; other stores hide immediately and drop at next discovery). Only completed backups not being deleted can be downloaded or restored.

**Platform backup and restore.**
- **Platform backup (`backup_platform`, `services/manager/platform.py`):** configuration only — `Database.snapshot` uses SQLite's backup API on `main`, clears history (container/worker events, notifications, tasks) and `Backup` rows, compacts, encrypts, and uploads. Records its `Backup` row at start (`automatic` keyed by slot, skipping held slots; manual keyed `("backup_platform",)` so at most one waits behind a running one). Uses `config.TMP_DIR` (`data/tmp`, emptied on boot). Holds only `backup:store:<identity>:write:platform`, running concurrently with other work.
- **Platform restore (`restore_platform`):** runs as a pseudo-restart in the `restoring` queue state. Downloads from the requested store, then `Database.install` (on `main`) prepares the downloaded DB: assigns a fresh `state_generation` (migrating older backups if needed), preserves the pre-download S3 settings over the backup's, and empties history and `Backup` rows. Copies the live DB to a safety copy, atomically copies the backup in via SQLite, and runs boot migrations (any failure restores the safety copy; safety copies are removed on completion or cleaned up past `RETENTION_DAYS` after crashes). Reloads settings, installs consumers, clears config-derived memory (records, worker setups, applied certs, Domain facts, Manager bookkeeping), and trims host observations to the restored worker set (`Tailscale.retain`). Once `restoring` ends, calls `request_startup` (worker observation/paths, container observation to stop pre-restore containers, certificate renewal, Domain pass + discovery, backup discovery, settings checks, release check).

**Release, summary and history retention.** `Releases` (`services/releases.py`) holds the newest release as GitHub last answered and its version, the running one until a fetch finds another; `request_release_check` queues its refresh, from the 4-hour schedule, at startup and from the Upgrade page; a request finding one queued or running joins it. The summary (`get_system_summary`, `services/manager/summary.py`) counts the workers, containers and Domains by their states from the read models the pages use, and adds the last 24 hours' deploys (an interrupted one failed), backups and error and warning notices; the home page reads it, and the daily message (`send_summary_notification`) sends it to the notification channels without a notice of its own, as an error when a notice was or a container or Domain is in error or a worker offline, and as a warning when a notice was or a worker is otherwise not online. The daily cleanup (`request_cleanup`) queues each part as a task of its own: the metrics and logs past their retention, the history (`purge_history`: container and worker events, notifications, tasks, and the Build rows that ended without an image) and an interrupted restore's safety copies older than `RETENTION_DAYS` and the copies a boot took before migrating older than `MIGRATION_COPY_RETENTION_DAYS` (`Database.remove_safety_copies`), what each worker's temp folder held when its cleanup started (`cleanup_worker_tmp`, holding the worker, once every `sage-worker-*`, `sage-run-*` and `sage-build-*` unit there is stopped), each worker's images no container uses and build cache, older than `WORKER_PRUNE_AFTER_HOURS` (`prune_worker`, holding the worker, after the same stop), each build worker's registry (`clean_registry`, holding its build lock and stack: the images no container on any worker uses whose newest Build row on it is older than `RETENTION_DAYS` or that no row names are deleted by digest with their rows, nothing while a worker's containers can't be listed, then its storage is collected with the registry stopped, as one `sage-worker` unit), and the store's backup retention.

**Notices.** `Notifications().notify(message, type, link, key)` (`services/notification.py`) logs a notice at its level, records it as a Notification row with its key, pushes it on the `notifications` feed and sends it to the channels on their pool, except an error or warning the same as one recorded in the last 15 minutes (its type, text and key), which is only logged, unless a success of its key was recorded after that one; the key names the operation and its subject's ids (`("deploy", <container id>)`), shared by its success and its failure; `link` is the path of a page of the UI, recorded as the manager's full address so a channel's message links to it too. A notice names what the UI shows: a container as "<project> / <application> on <worker>" with its application's page (`container_notice`), a volume by its name, a Domain by its host, a worker by its hostname and a backup by when it was taken (`taken_at`), never by a key or an id. Notices are sent for a container's deploy, stop, delete, backup and restore and their failures; for what Sage did by itself (an interrupted operation settled, a container reset, an orphan removed, Sage's services on a worker restarted, a certificate issued); for failed maintenance (certificate renewal and copies, Domain applies and the Domain pass, discovery, backup deletion and retention, a worker's setup, the platform backup and restore); for a worker added, removed (with what is left to remove by hand) or restarted, and the failure of each; and for a worker going offline from an observed status and being back online. The daily summary goes to the channels without one.

**Orphans.** What this Sage left on a worker for a container that has no row there (a force-deleted container on a worker that came back, a row a platform restore does not have, a removal cut off) is an orphan: a placement directory or record in the listing, unless its record is another Sage's (worker setup refuses a worker another Sage claims, so a bare directory is this Sage's), or a runtime `sage-<id>` in the worker's newest report labelled as this Sage's. Placements are named by container id and an id is never reused, so a new container never meets an orphan's directory. `cleanup_orphan` (visible, under the orphan's own scope `worker:<host>:container:<id>`) re-checks that the row is still absent and that neither the record nor the runtime is another Sage's, then stops whatever the placement's units left running, whatever it found, and, while its record or runtime is left, runs `down --volumes --remove-orphans` by project name and checks, then removes the placement, volume data included, with no wait for old work. When nothing of it is left, as when the worker's newest report was gathered before the container's Delete ended, it does nothing but that stop and sends no notice. An orphan has no routes, its domains having gone with its row.

**Shell command.** A container's payload carries `shell_command` (`shell_command` in `services/containers/placement.py`), which a user copies into their own terminal: `tailscale ssh root@<worker> -t` running `docker exec -it` in `sage-<id>`, bash if the image has it, else `sh`, as the image's user with the container's variables. It works only while the container runs and only from a device the tailnet policy allows SSH to the workers. Sage does not track the shell: Docker leaves an exec'd shell running when its client goes, so it is started with `TMOUT` (`config.SHELL_IDLE_SECONDS`) and exits after that long idle at its prompt, and it ends with the container's process at a Deploy, Stop, Delete, reset or automatic backup's pause; one left running a command stays until then.

### Workers

**Worker states.**
- **SSH reachability (`Tailscale.reachable`, via `observe_workers`):** probes the SSH banner over `tailscale nc` (never peer `Online` flag, which lags, or `tailscale ping`, which false-negatives on cold paths). Reachable on first answer; unreachable after two consecutive misses or when absent from the tailnet listing (unseen peers stay unobserved); unknown (keeping prior state, counting no misses) while the manager itself is cut off (no worker answered and manager's own `Online` is false; one worker answering proves the manager is on the tailnet). A failed `tailscale status` leaves state unchanged and fails its task; two failures in a row mark the manager cut off until one succeeds.
- **Connectivity (`connectivity`, `services/workers/decisions.py`):** combines SSH reachability with minutely tunnel health (`Cloudflare.tunnel`: `healthy`/`degraded` = connected, `down`/`inactive` = down, none = unknown):
  - `offline`: neither SSH nor tunnel answers (manager cut off counts as no answer), or SSH down and tunnel unknown.
  - tunnel-only (`tailnet_unreachable`): SSH down while tunnel is connected.
  - unknown: manager cut off and tunnel not known down.
- **Setup, readiness, and events:** losing SSH clears the worker's setup outcome so it re-converges on return. Readiness requires a fresh report (`REPORT_STALE_SECONDS`) with the stack's essential services running and a positive Traefik check; `config.WORKER_STACK_SERVICES` marks each stack service essential or not (Traefik, Telegraf and both cloudflared services are; Vector, the log shipper, and the registry are not), and a worker with only a non-essential service down stays ready; the services expected on a worker (`stack_services`, for its report, readiness and stack repair) take its `builds` flag as a fact: `config.BUILD_STACK_SERVICES` (the registry) only on a worker that runs builds; before reporting, a worker shows `checking` for `REPORT_STARTUP_GRACE_SECONDS` after manager start and `not ready` afterwards (grace never grants readiness). A container's runtime is unreachable while its worker's SSH is (`services/containers/state.py`). Observed transitions between `offline`, `not ready`, and `online` (ignoring intermediate `checking`, none before first observation) emit one worker event (`connectivity` if involving `offline`, else `readiness`).

**Adding, removing, and rebooting a worker.** Each step records worker events (`add`, `remove`, `reboot`: admitted, then succeeded/verified, failed, or rejected):

- **Add (`request_add_worker`):** resolves hostname or Tailscale IP from `Tailscale.listed_peers` (populated every 30 s by `observe_workers`; refuses unlisted peers, the manager's own name, or while listing is unknown before first observation / while cut off). Normalizes hostname to lowercase, validates unique DNS-label `subdomain` (`<name>.<subdomain>.int.<domain>`), writes the row (`services/workers/commands.py`), and queues `add_worker` under `worker:<host>` to run `Tailscale.observe_worker` and initial convergence inline. A worker whose first setup fails or doesn't answer is kept (shows not ready / offline and retries normally; add failure stays in history). Prior remnants of the same hostname are absorbed (tunnel reused, record rewritten, stale stamps re-applied, leftover placements cleaned as orphans; foreign Sage owner stamp is refused).
- **Subdomain change (`update_worker` → `worker_edited`):** queues convergence (`REPLACE` behind any running convergence) to update its DNS record and its registry's route, re-apply internal/TCP Domains, and renew its certificate.
- **Builds (`Worker.builds`, off by default; `update_worker` → `request_convergence(host, changed=True)`):** a worker that runs builds serves a registry: the stock `registry` image (pinned, deletion enabled with `REGISTRY_STORAGE_DELETE_ENABLED=true`, storage `${SAGE_HOME}/registry`, `read_only`, no capabilities, 256 MB), a service of its stack on the stack's own network, published on the worker's loopback only (`127.0.0.1:5000`, `LOCAL_REGISTRY`), rendered into the Compose file (`registry/service.yml` at its `${REGISTRY}` line) only while builds are on. Traefik serves it at `registry.<subdomain>.int.<domain>` (`traefik/dynamic/registry.yml`, written only while builds are on) on `websecure` with the worker's wildcard certificate, behind the `tailscale-only` allowlist and without auth. Everything on the worker itself reaches its registry at `127.0.0.1:5000` over plain HTTP, which Docker allows on loopback without configuration: a build's look for its tag and its push, build discovery, the registry cleanup, and the pull of a Deploy on that worker. No name, certificate or DNS is involved there, so a subdomain change or a subdomain moving between workers never touches them. The other workers pull by the name; a wrong answer there only fails a Deploy's pull, before its stop, since a pull by digest gets that image or nothing. The firewall drops what the applications and builds send to loopback (`sage.nft`). The flag and the subdomain are part of `InfraInputs`, so a change rewrites the stack: turned off, `up --remove-orphans` removes the registry's container and the stray-file pass its route, and every setup of a worker without builds removes the storage (`/opt/sage/registry`, best effort); the worker's `Build` rows go as the flag is turned off. Each successful setup of a worker that runs builds requests build discovery. The registry is repaired when down but never decides readiness. `registry` is refused as an internal or TCP Domain name (`RESERVED_INTERNAL_NAMES`).
- **Remove (`request_remove_worker`):** refused while the worker has containers (`removal_refusal`); otherwise marks `Worker.removing` (`mark_removal`) before queueing so removal survives restarts. A marked worker is not `workable` (ignored by observation/setup/repair, excluded from discovery with record deleted, excluded from renewal with cert retired, refuses container placement, subdomain change, and reboot).
  - Under `worker:<host>`, if the worker answers and has this instance's owner stamp, runs `docker compose down --remove-orphans`, disables/removes the firewall unit, deletes Sage's home dir, reverts `sage-apps.slice` (`systemctl revert`), and re-enables Tailscale SNAT. Then deletes Cloudflare DNS records (`sage-worker-<hostname>`) and tunnel (`sage-<domain>-<hostname>`), deletes the DB row, and forgets per-worker source memory (`observe_workers` sweeps stray concurrent writes via `retain`).
  - Cloudflare failure keeps the row marked and fails (error notice + `failed` event on first failure in a run). `observe_workers` retries marked workers (`DEDUP`) once SSH answer is known (never while unknown) after `WORKER_SETUP_RETRY_SECONDS` (`removal_failures`, dropped with the row), covering restart, restore, and Cloudflare retry. An unreachable worker (or one whose stack can't stop) is still removed from Sage; VM cleanup is manual.
- **Reboot (`request_reboot`, `worker:<host>`):** refused unless reachable and set up. Reads `/proc/sys/kernel/random/boot_id`, triggers reboot once, polls `boot_id` every `WORKER_REBOOT_POLL_SECONDS`, converges inline on new boot, and verifies readiness on a post-boot report within `WORKER_REBOOT_LIMIT_SECONDS` (else fails reporting how far it got; later return is ordinary observation). Holds `worker:<host>` throughout, so manager shutdown waits for it.

**Worker status.** In this order: `removing` while its row is marked for removal; `adding` or `rebooting` while that worker task is queued or running; `offline` when it answers neither way (`unreachable`, or `ssh_unreachable` when its tunnel is not known); `not ready` (`tailnet_unreachable`) when it answers only through its tunnel; `checking` while the manager is cut off from the tailnet and its tunnel is not known to be down, or the worker is not observed or not set up since the manager started; `not ready` when another Sage owns it, its setup failed, it is not reporting, an essential service of its stack is down or Traefik does not answer (the reason says which; for `stack_down`, its detail names only the essential services down); otherwise `online`, the only status where it is ready (unknown while checking). Its `path` is how the last `tailscale ping` reached it (`direct`, or `relay <region>` for a DERP relay), refreshed every 60 s for the reachable workers (`refresh_worker_paths`).

**Worker convergence, stack repair, and Traefik networks.**
- **Convergence (`converge_worker`, `services/manager/workers.py`, scope `worker:<host>`):** excludes that worker's container tasks while other workers proceed. `observe_workers` consults `correction` (`services/workers/decisions.py`: removal, convergence, or stack repair) and requests convergence for reachable workers not set up since manager start/return, whose address, platform tunnel, subdomain, builds flag or observed edge subnets changed, or whose last setup failed/refused at least `WORKER_SETUP_RETRY_SECONDS` ago (`setup_failures`).
  - Reads stamps (refuses foreign Sage → `refused`, recorded once as an ownership event; claims unclaimed). A failed listing or stamp read stops setup before it changes the worker. Then ensures tunnel and `*.<subdomain>.int.<domain>` record, ensures `sage_edge` network and reads subnets (`edge_network_command`, `edge_subnets`, recorded in `Workers`).
  - When `infra_fingerprint` differs or `force=True` (`request_convergence(host, force=True)` uses its own visible key and keeps stamps): removes `revisions/infra` before mutating files, writes stack files (`render_infrastructure`), deletes `stray_traefik_files` in `traefik/dynamic/` and `traefik/certs/` (anything outside `config.yml`, `certs.yml`, `registry.yml` on a worker that runs builds, `managed/`, `domain-<id>.yml`, and discovery files), runs `compose up --wait` of the essential services and restarts Traefik and Telegraf (a failure of either fails the setup), then recreates the non-essential services (`up -d --force-recreate`, so they read the new files and image) and, when that fails, removes them with `compose rm -sf` (a warning is logged, the setup succeeds and the `infrastructure` event names them; a failed removal fails the setup), and writes the infra stamp last. Otherwise starts stopped stack services as stack repair does.
  - Always configures: (1) `config.APPLICATIONS_SLICE` (`sage-apps.slice`) via `systemctl set-property … MemoryMax=` at `MemTotal` minus `WORKER_MEMORY_RESERVE_MB` (512 MB; persistent across reboots; containers run via `cgroup_parent` so OOM kills app containers before host/stack; builds' `RUN` steps run inside it too, with `--cgroup-parent`); (2) `tailscale set --snat-subnet-routes=false` (persistent, so Traefik sees tailnet client IPs from `tailscale0` instead of bridge NAT); (3) application-network firewall ([Application Networks](architecture.md#application-networks)): reads Docker DNS resolvers from `cloudflared`'s `resolv.conf` (`dns_exceptions`, fails if empty), removes `revisions/firewall` and renders/installs table + systemd boot unit into `/etc/systemd/system` (`render_firewall`, enabled) on `firewall_fingerprint` drift or force (stamp written after), and restarts the unit so hand-deleted tables reload. Records setup outcome, applied address, platform tunnel id, subdomain, builds flag, and edge subnets in `Workers` and emits a worker event.
- **Transient worker units (`WORKER_UNIT`: `sage-worker-<random id>`, and `worker_network_unit`: `sage-worker-network-<container id>-<random id>`):** wrap stack `compose up --wait`, restarts, starting stopped services, removing non-essential services that can't start, worker maintenance (`cleanup_worker_tmp`, `prune_worker`), registry garbage collection (`clean_registry`, whose `docker run` container is named `sage-registry-gc`), and removal cleanup; Traefik network attachment and removal commands each run under `sage-worker-network-<container id>-<random id>` so stack writers (`sage-worker-*`) and that placement's own writers (`stop_leftovers(hostname, container_id)`) both contain them without interrupting unrelated containers. Every stack or whole-worker writer (convergence, stack repair, Traefik sync/attach, registry cleanup, worker maintenance, removal) unconditionally stops leftover `sage-worker-*` units (by exact name, checking none active) and removes any leftover `sage-registry-gc` container (by frozen container ID, checking none remain) on verified own workers first and aborts if unconfirmed.
- **Transient build units (`BUILD_UNIT`: `sage-build-<random id>`):** wrap a build's `git ls-remote`, `build.sh`, and `clean_registry`'s manifest deletion; stopped on disconnect and cancel like placement units. Every task holding a worker's build lock (`build`, `discover_builds`, `clean_registry`) or the whole worker (convergence, removal, `cleanup_worker_tmp`, `prune_worker`) stops its leftover `sage-build-*` units first and aborts if unconfirmed; stack repair never stops them and never waits for a build (a build is a client of the registry, never a writer of the stack).
- **Stack repair (`repair_worker_stack`, scope `worker:<host>:stack`):** runs for set-up reachable workers not ready due to stopped essential stack services, unresponsive Traefik, or silence for `WORKER_STACK_SILENCE_SECONDS`, and for ready workers with any stack service stopped (cooldown `WORKER_STACK_REPAIR_COOLDOWN_SECONDS`, `stack_repairs`). Does not block deploys; excluded by convergence/reboot. Recreates `sage_edge` if missing, records its observed subnets in `Workers` before starting services (requesting convergence when they differ from what setup applied, and letting `observe_workers` catch it if the repair fails or the request is refused), and recreates only non-running services (`compose ps --services --status running`, then `compose up -d --force-recreate` on the rest — replacing containers Docker won't auto-retry or containerd left stuck with `mkdir …: file exists`): the essential ones first, whose failure fails the repair, then the non-essential ones, whose failure is logged and leaves the repair succeeded for the next one to try again (a failure that leaves the command possibly running, `still_running`, is never swallowed, so it fails either step). When a service was not running, the `repair` event and the notice name the services started and those that couldn't be; when none was, nothing is recorded.
- **Traefik network attachment (`_attach_traefik`, two phases):**
  - *Check (`sync_traefik_networks`, scope `worker:<host>:stack`, `REPLACE` on `("sync_traefik_networks", <host>)`):* lists `sage.container`-labelled networks (`parse_networks`), stores them in `Workers`, reads Container rows and Domains allowing callers (`called_names`), computes missing joins + `caller_aliases` (`routed`), alias diffs (`parse_aliases`, `alias_changes` — Docker requires disconnect/reconnect to change aliases), and stale networks where only Traefik remains (`traefik_network_changes`). Queues `attach_traefik_networks` for all containers needing joins, alias updates, or removals.
  - *Change (`attach_traefik_networks`, holds stack + each target container's scope, `REPLACE` on `("attach_traefik_networks", <host>)`):* re-lists at start, modifies only held containers (so `compose down` from a lifecycle operation or `cleanup_orphan` cannot race with Traefik joining or removing a network; vanished networks are not errors), and re-queues `sync_traefik_networks` if other containers still need changes.
  - *Triggers:* Deploy, Delete, orphan cleanup, and stack repair trigger `sync_traefik_networks` on their worker; Domain create/edit/delete, Delete of a container with domains, subdomain change, setup at new address, and each Domain pass trigger it on all reachable set-up workers. Convergence attaches all networks inline under `worker:<host>`. `compose down` keeps the network while Traefik is attached (so Stop/Deploy preserve attachment; network goes after container Delete).
- **Certificates:** issued in-process (`Certs`, ACME DNS-01) sequentially under global scope; Traefik hot-reloads its dynamic cert config without restart.

## Cloudflare Request Failures

`Cloudflare.request` classifies HTTP 429, HTTP 5xx and transport failures as retryable. It uses
`config.CLOUDFLARE_RETRY_DELAYS` (1 and 2 seconds: at most three attempts). A valid `Retry-After` on an error is parsed
as nonnegative delay seconds or an HTTP date in UTC. The resulting `CloudflareError.retry_after_seconds` is a
minimum wait in the shared `retry`/`retry_async` helpers: each wait is the greater of that minimum and its configured
backoff. Missing or malformed values use the configured delay; a past date contributes zero. The header does not
add attempts or make a permanent failure retryable. The final error retains Cloudflare's reason and its wait hint.
See [Retry-After](https://www.rfc-editor.org/rfc/rfc9110.html#section-10.2.3).

Waiting occupies the operation's existing executor thread and keeps its task scopes held. There is no shared
cooldown, proactive pacing or separate retry scheduler. DNS/API budgets are described in
[architecture.md](architecture.md#dns-and-api-limits).

Domain apply and discovery reconciliation own their failure notifications. A failed apply holds its phase and error
for the fingerprint it applied and sends an error notification linked to Domains before failing the task. Parent failures aggregate inventory, cleanup and publication errors into one
notification per failed pass; other workers still progress and successful Domain proofs remain intact. The queue
records failed tasks, including quiet tasks, in task history. UI notifications use the existing notification feed.

## Domain Apply And Discovery

`apply_domain` owns one Domain's files and DNS records. A Domain has a `domain-<id>.yml` on each of its workers
(`DomainConfig.workers`): its own worker, where the file is its route with a router for each of its callers there,
and each worker with a container of an application it allows, where the file passes those callers' connections
through to its own worker. `request_domain_applies` captures each Domain's `DomainConfig` and queues its apply with
`REPLACE` on `("apply_domain", <id>)`, holding `domain:<id>` and its file on
each of its workers (`worker:<host>:routing:<id>`). It does not hold a container's scope, so a long deploy does not
hold back a Domain edit; a worker's convergence and reboot, holding `worker:<host>`, exclude it. The task re-fetches
the row: a missing one is a quiet no-op that drops what `Domains` held of it, and a set of workers that
changed since the request (a move, a caller placed or deleted) queues it again with the right
scopes before any remote work.

The route stands while the Domain exists, whether its container runs or not: an HTTP name of a stopped, failed,
crashed or Emergency-mode container answers Traefik's 502 (Cloudflare's own 502 page on a public name), and a TCP
name's connection is closed, while discovery lists it offline. Traefik's `HEAD /ping` probe still answers then; discovery's `online` flag, not the probe,
tells a client the container serves. Every one of its files is written alike. A file is written only on a worker whose SSH server answers and whose setup succeeded since the Manager
started; otherwise it is left for a later apply. On a worker that hosts callers, the apply first lists the
applications' networks there (`networks_command`) and records them in `Workers`, stamped with when the listing
began, so an older listing never replaces a newer one; it builds the file from that listing and the rows, letting
through only the allowed containers' subnets (`ClientIP`). A file on a caller's worker also needs the Domain's own
worker's tailnet address, and waits while it isn't known. `domain-<id>.yml` (`domain_file`; on the Domain's own
worker with no callers there, `DomainConfig.route` as it is) starts `# sage-domain <id> <fingerprint>`, the proof a scan
reads back, and has router/service identity `domain_<id>`, the current host and port, and the container's runtime,
`sage-<container id>` on the container's own network, which Traefik joins, as backend. HTTP names also get a `HEAD /ping` probe answered by Traefik's
`ping@internal` with `Timing-Allow-Origin: *`, `Access-Control-Allow-Origin: *` and `Cache-Control: no-store`; GET
reaches the application. `sync_file` writes through a temporary name in the worker's temp folder and renames it, and Traefik's file
provider reloads the directory.

Routing is applied before DNS, and DNS is left alone when a file failed to be written. Each Domain owns the exact comment `sage-domain-<id>`: a public name points at its
worker's tunnel (`<tunnel id>.cfargotunnel.com`), and a stopped container keeps it to avoid negative caching.
Internal and TCP Domains have no record under their comment. Grouped DNS sync removes obsolete names and
corrects the requested fields, including proxy mode. Worker wildcard records belong to worker setup.

`Domains` holds, by Domain id, the outcome of the last apply for the fingerprint it applied (succeeded, or failed with
its phase, `route` or `dns`, and error), what was last seen of its file on each worker it was looked for on, and
whether its DNS conformed for a fingerprint; an apply records what it did to each. An apply succeeds only when it
applied every file too: one that left a file because a worker could not be written to or a remote file's address
wasn't known records no outcome. `decide_domain` turns these, each of its workers' readiness and the queue into `syncing`, `pending` (with why), `synced` or `error`: it
conforms when every file carries the fingerprint expected on its worker (`worker_fingerprints`) and its DNS conforms,
and a file whose expected fingerprint isn't known yet counts as not known, never as drifted. The configuration's
fingerprint covers the rendered inputs, the container and worker the route goes to, the applications it allows with
where their containers run, and the routing templates, not whether the container runs; renaming its application does
not change it. The fingerprint a file carries is the configuration's on the Domain's own worker with no callers there;
elsewhere it also covers the callers' subnets on that worker and, on a caller's worker, the Domain's worker's address,
so a caller redeployed onto a new subnet shows the Domain drifted until it is applied. A change to what a Domain allows
shows it syncing like any edit, and a failure to write a caller's file is the Domain's apply failure. A failure on one worker does not stop the apply writing the others; their errors are reported together. A Deploy, a
Stop, a lifecycle failure and a Delete of a container request the applies of the Domains allowing its application
(`allowing`), so a subnet freed with its network never stays in a router. `Workers` tells the pages of the Domains
concerned when a worker's networks change. A result of a configuration edited during the apply counts only for the fingerprint
it applied, and the edit queues another apply. A failure fails the task and is not retried by itself: the scheduled
scan tries again. `Domains` publishes the Domain's pages when what it holds changes, and the queue's applies show and
end `syncing` the same way: `domains` and the linked application and worker topics. A worker's readiness change
shows its Domains again. Application rows hold no domain progress state.

The required `Domain.container` foreign key gives each Container its `domains` backref; a Domain is added on its
container, never moves to another, and is deleted with it (`ON DELETE CASCADE`), so moving a name to another
container is deleting it and adding it there. A container's payload
(`container_payload`, `services/containers/state.py`) includes that collection, each through the Domain's payload
(addresses, sync state and binding). Application and worker details nest these container payloads;
applications have no domain collection of their own.

Domain also owns nullable `cors_origins`, a JSON list validated by `OriginListField` on every database write.
Blank derives the record's own current HTTPS origin. Explicit origins are normalized HTTP(S) origins, `*` or `null`;
paths, queries, fragments, userinfo, control characters and subdomain wildcard patterns are refused. The effective
list enters `DomainConfig` and its fingerprint. Editing it invalidates routing proof without changing deployment
inputs. Unrelated saves preserve concurrent edits to the field. A rename never updates other records' explicit lists.

Each HTTP record file contains `domain_<id>_cors`, attached to the application router after the internal allow-list.
Its stock headers middleware clears a backend Allow-Origin value, then supplies the matching configured origin;
an unmatched request cannot inherit a backend's allow-all value. Other application headers are preserved.
Fixed credentialless preflight defaults allow methods `*`, headers `*` plus explicit `Authorization`, with a
300-second preflight cache and `Vary: Origin`. Methods, headers and cookies have no editor. The higher-priority
HEAD probe uses the separate shared probe middleware. TCP clears its inapplicable override and has no CORS middleware.

Domain edits that change a field or the allowed applications (one that changes nothing queues nothing), an application
edit changing its response headers, worker subdomain changes (its internal and TCP
Domains) and a worker's resync (the Domains routed to it) request the affected Domains' applies; the end of a
container's Deploy or Stop (or the failure of either) requests only the Domains allowing its application. Container creation has no domains to apply.

`reconcile_domains` is the pass over every Domain's artifacts: it sees what they are, removes those left behind and
requests the applies they call for. It holds `domain`, so no apply runs while it looks and nothing it records
can cross an apply's write, and uses the `main` lane. Requests coalesce with `REPLACE` on `("reconcile_domains",)`: one
that arrives while a pass runs gets a pass of its own after it. It runs every five minutes and at startup, at the end
of each worker setup, so a returning worker's routes are seen and applied again at once, and after a change that
leaves a route behind: a container deletion that took Domains with it, and Domain edits and deletes.

It lists in parallel, on each worker whose SSH server answers and whose setup succeeded, the Domains' files (the first
line of each, `routes_command`) and the applications' networks (`networks_command`), in one command with a 30-second
timeout; every record of the zone and the account's tunnels (two Cloudflare calls); and only then reads the Domain
rows, so a Domain created meanwhile is never taken for one gone. It records each listed worker's networks in `Workers`.
On each listed worker it removes, in one command, the files whose Domain is gone or has no file there (neither its own
worker nor one with a container of an application it allows); a file whose Domain has one on that worker stays, since its
apply owns it. It deletes the records under each `sage-domain-<id>`
comment whose Domain is gone. Only exact `domain-<id>.yml` files and `sage-domain-<id>` comments carry Domain
ownership; infrastructure, certificate and discovery files and other records are left alone. No old-worker list,
tombstone or cleanup column is stored: a worker that was out keeps its old routes until it is set up again, which
removes them first.

It then records what it saw in `Domains`: each Domain's file on each of its workers (present with the fingerprint its
header names, absent, or unreachable when that worker was not listed) and, when the zone and the tunnels were both listed,
whether its records are exactly those its configuration gives (names, CNAME, target and proxy mode). A listing that
fails is unknown, never an empty inventory. It drops what `Domains` held of Domains gone and requests the apply of each
Domain in error, drifted, or not applied; one pending because a worker is not ready waits.
It also requests `sync_traefik_networks` on every worker reachable and set up, which retries Traefik's attachments and
aliases every five minutes. A failed
listing, removal or DNS deletion fails the pass after the rest of it ran, without changing a Domain's own results.

A worker's setup, holding `worker:<host>`, lists the worker's Domain files right after claiming it and removes those
of Domains gone or with no file there before its stack starts: by binding only, so a container whose state is not
known loses nothing.

Discovery lists every Domain with a service and a full name, its pool with it, whatever the state of its worker or
container: each name has a Boolean availability parameter, `;online` for true and
`;online=?0` for false (`discovery_services` in `services/domains/discovery.py`). A name is online only while its
Domain is synced for its current configuration, its container serves (`available`: running its deployment by
its record and runtime, not reported unhealthy, not in Emergency mode) and its worker is ready, as the Domain's state decides them when a worker's files are written, and offline
once one of those is known not to hold: its container not serving, its worker not ready, its Domain in error or
drifted. Otherwise it is not known
yet: an apply of its Domain is queued or running, or what its Domain, container or worker is has not been observed
since startup or platform restore. The names follow the Domain table at every publication, whatever is known of them; only
the availability of a name not known yet waits: it keeps what the worker's file publishes for it (offline where it
publishes none) for `UNKNOWN_HOLD_SECONDS` (two minutes) at most, from when its Domain's apply was queued while one is
under way, else from startup or platform restore, and is offline after that. So a restart rewrites nothing, and an edited
name keeps its availability until its apply ends. Discovery neither probes targets nor runs container reconciliation.
All-offline services still have a discovery router.

`publish_discovery(<hostname>)` writes one worker's files. `request_discovery` queues it for every worker reachable
and set up, each with `REPLACE` on `("publish_discovery", <hostname>)` under `worker:<hostname>:discovery`, so
the worker's setup, reboot or removal, holding `worker:<hostname>`, excludes it while the other workers' go on; the
task checks again that the worker is there, reachable and set up. Each file's first line is its proof,
`# sage-discovery <fingerprint>`: the fingerprint of its service's names with their availability, the domain, the
templates and the response cache time. The task lists the first line and the `Sage-Endpoints` line of every
`_discovery-*.yml` on the worker (`files_command`, `parse_file_listing`): each file's proof and the availability it
publishes for each name. It writes each service's file whose proof is not the one its service gives now (every one
when forced), then removes in one command the files of services no Domain has.
A failure part-way leaves the files not written with their old proof, and the next publication writes them.

Every worker reachable and set up receives `_discovery-<namespace>-<service>.yml`, a router on `discovery.<domain>`
(public, `web`) or `discovery.int.<domain>` (internal and TCP, `websecure`, tailnet only), matching
`?service=<service>` and HEAD, GET or OPTIONS. Its headers middleware supplies `Sage-Endpoints` (names, pools and
availability as an RFC 9651 list), `Cache-Control: private, max-age=30` (`config.DISCOVERY_CACHE_SECONDS`) and CORS.
CORS preflight max-age is 300 seconds.

`publish_discovery_dns` (`REPLACE` on `("publish_discovery_dns",)`, under `discovery`), queued with every
request, makes the shared records from one list of the zone: `discovery.int.<domain>` an A record (DNS-only) to each
worker reachable and set up, ready or not, under `sage-discovery-<hostname>`; and `discovery.<domain>` a proxied CNAME
to the platform's tunnel under `sage-tunnel`, which every worker's platform connector serves. Whether a worker has its
record is `discovery_member` (`services/workers/decisions.py`): the record of a worker known to be out (its SSH server
unreachable, its setup failed or refused) or removed is deleted. That of one not known yet is left as it is: while the
Manager is cut off from the tailnet, and otherwise (not observed, or not set up) for
`UNKNOWN_HOLD_SECONDS` after startup or platform restore, after which it is out. So a restart deletes none.

Discovery is requested at the end of every Domain apply, failed ones included, and of every Domain pass, which every
five minutes also repairs it; when whether a container with a service's Domain can be routed to changes, its becoming
known included (the minutely container observation); when a worker's readiness (its becoming known included) or the
workers reachable and set up with their addresses change (each worker observation and report); and when an unknown
availability or DNS-membership hold expires (`UNKNOWN_HOLD_SECONDS`, checked during each worker observation). A worker's
setup and a subdomain change reach it through the pass and the applies they request. Published availability reflects
detection and report lag, queue and worker I/O, and the client's cache lifetime; rapid changes coalesce into the latest
state.

### Certificates And Stamps

**Revision stamps make stale worker state detectable.** Every worker carries
`{worker_home}/revisions/` — one hash stamp per artifact class, written by
whatever applied the artifact, and deliberately **outside** `traefik/dynamic/`
(which Traefik watches). Expected hashes are computed from current configuration on demand. The stamps:
`infra` — `infra_fingerprint` of the stack's inputs and templates, removed before mutating covered files and written
as the **final step** of `converge_worker` so it is a commit marker (an interrupted or reverted
setup leaves the stamp absent and gets rewritten); `firewall` follows the same rule for the firewall files; `certs` — a JSON map of independent `worker` and
`discovery` proofs, each folding the leaf-chain fingerprint and certificate-template digest, written last by
`distribute_certificates` and read into `Workers` at each setup. Each worker's state carries both certificates
(`certificates`, by role) from `Certs`, judged against its current subdomain and the proofs it applied; each holds
`covered`, `synced`, `expiry` (only for a valid matching applied proof) and `error`, and stays out of readiness;
`owner` — `<instance id> <domain>` of the Sage that manages the worker, written first by `converge_worker`, which
another Sage refuses to set up. Each Domain's applied proof on a worker is its file's first line there, `# sage-domain <id> <fingerprint>`,
and each discovery file's is its own first line, `# sage-discovery <fingerprint>`.

ACME orders require the advertised `config.ACME_PROFILE` (`tlsserver`), which issues 45-day certificates. An
unavailable profile fails issuance rather than falling back. Renewal uses the actual signed expiry and
`config.RENEWAL_THRESHOLD_DAYS` (seven days), read when checked. The daily/startup certificate task only issues
when the certificate is invalid or due; a failed renewal leaves its current PEM files in place.

`Certs` stores manager material under `certs/manager`, shared discovery under `certs/discovery`, and each worker
under `certs/workers/<hostname>`. Exact SAN equality and a matching private key are required. A rename/removal
moves the public leaf into that owner's `retired/` directory and deletes its private key. Public leaves remain
until revocation succeeds, `alreadyRevoked` is returned, or they expire; startup/daily/on-demand maintenance finds
removed owners on disk. A certificate shared by every worker, `certs/workers/{fullchain,key}.pem` beside the workers'
folders, is used by none: found at start, it is listed as `shared` with no names, so the renewal retires it like a
removed owner's, its leaf kept in `certs/shared-retired/` (every folder in `certs/workers` is read as a worker's), and
it leaves the inventory once retired. A revocation failure blocks that owner's replacement and reports an error, while the pass
continues with independent owners. A certificate returned after its owner changes is retained for revocation.

Renewal (`renew_certificates`, under `certificate`) sets the worker names from the Worker rows, then takes one
certificate at a time: it retires what no longer covers its names, a removed worker's included, and issues what is
missing or due. A worker's setup requests it when the worker's own or the discovery certificate does not cover its
names, and so do a worker's removal and subdomain change. Renewal ends by requesting the distribution of every
worker reachable and set up; a worker's setup requests its own when the proofs its `certs` stamp holds are not the
current ones.

`distribute_certificates(<hostname>)` copies a worker's own and the shared discovery certificate to it, with
`REPLACE` on `("distribute_certificates", <hostname>)` (forced, on its own key with `"force"`), under
`certificate:worker:<hostname>`, so renewal, holding `certificate`, never has a chain replaced under a copy, and
`worker:<hostname>:tls`, so the worker's setup, reboot or removal excludes it while other workers' copies go on. It
checks again that the worker is there, reachable and set up. A worker uses
`traefik/certs/managed/{worker|discovery}-<hash>.{pem|key}` (keys `0600`) and a stock `tls.certificates` list in
`traefik/dynamic/certs.yml`; only valid material is published. Complete pairs precede the list; unwanted managed files
are removed and proofs written last. The actual file set and the list's digest are checked as well as the proofs, so
a missing or unwanted file is repaired under a matching stamp; forced, everything is written again. Certificate-template changes belong to these proofs, rather than the infrastructure stamp.
Valid material remains published through failed routine renewal. Offline edited workers converge when they return;
offline removed VMs still require manual decommissioning. Shared discovery remains an explicit shared key.

Artifact fingerprints fold in their **template files themselves**, since templates ship inside the image and a changed template must reach the workers without another input changing. A worker's infra stamp holds `infra_fingerprint` (`services/workers/rendering.py`): its address, the manager's, the domain, the platform's and the worker's tunnels, the version, the report interval, the edge network's subnets, its subdomain, whether it runs builds and the stack's templates, so a recreated edge network is applied at the next setup; `render_infrastructure` writes the files from the same inputs, the Compose file with only its `${REGISTRY}` line filled (its other `${...}` are Compose's own, read from the `.env` beside it). Domain routing has its own digest (`ROUTING_DIGEST` in `services/domains/config.py`), as have discovery (`TEMPLATES_DIGEST` in `services/domains/discovery.py`) and certificates (`TEMPLATE_DIGEST` in `services/certs.py`), each computed once at import. Templates pushed unconditionally, such as the revision writer and the per-application compose/backup/restore scripts, need no digest. A container's deployment is its record's `applied.deployment_id`, which its runtime carries as the `sage.deployment` label with the instance, generation and container ids; the status decision compares them, so a runtime of another deployment or authority is an error, not active.

**Name components are collision-free by construction.** Every name that ends
up in a filename or constructed identity is **rejected, never cleaned**, on any
write path: project and application names, volume names and setting keys are
`AlphaNumericField` (lowercase alphanumerics starting with a letter), and
domain names, services and pools and worker subdomains are `LabelField` (one
DNS label: lowercase letters, digits and dashes, at most 63, not starting or
ending with a dash). Project/application names are derived from the free-text
`label` via `values.names.derive_name`, which raises when no valid name
can be derived (no letters, or digits before the first letter); the others are
typed directly by the user and rejected as-is on violation. A qualified name therefore contains exactly one dash, so it is
injective and no qn can dash-prefix another — every `{qn}-` glob and prefix
match below is exact. A container's runtime is named by its id, `sage-<container id>`, a unique Docker DNS name on
its own network, which Traefik joins, that its Domains' routes send to. Worker
hostnames are Tailscale's identity, not ours: the one remaining
`CleanCharField` (dashes allowed, still rejected-not-cleaned on violation).
`ValueError` is the house convention for invalid user input: a global
exception handler in `api.py` maps it to a 400 carrying the message, so
routes and commands raise it bare.

## Settings And Worker Resync

Cloudflare and Tailscale are configured by required env vars (`DOMAIN`,
`CLOUDFLARE_API_TOKEN`), so changing them is a
restart. On start, `setup_domain` sets up the new domain (zone, tunnel, the manager's
record, the manager's certificate) before serving, the `renew_certificates` startup run
issues the shared discovery and per-worker certificates, and each worker's setup converges it once it
answers: the `infra` stamp includes the domain and the ids of the
platform's tunnel and of the worker's own (a new account means new tunnels), the `certs` stamp proves the two applied certificate pairs, and each
Domain configuration fingerprint includes its full host. Resources of a previous domain or account stay
in Cloudflare.

The `Setting` table holds S3 and notifications only; every field is optional and set from
the UI. A database, or a restored backup, can hold rows for keys that aren't defined; they
are dropped whenever the settings load (`Settings.load_all`), and `routes/settings.py` only
serves defined keys. A Save (`PUT /settings/{section}`) passes the submitted fields to `Settings().set`, which merges
them over the saved values, checks the merged section locally (`validate_section`: only the section's fields, text or
nothing in each, S3's all or none), and, when a field differs, persists atomically under `Settings.lock` and a write
transaction, moves the section's revision (dropping its current check) and tells the `info` topic; then, only when a
field changed, the route hands on to `settings_saved`, which installs the consumer from the saved snapshot, asks a
saved store for its backup discovery and queues a visible check. A Save that changes nothing does none of this.

A worker's resync is its forced setup (`converge_worker` with `force`, its own visible task), one worker at a time.
It is the one manual repair, for what Sage keeps on the worker that looks right to its stamps
and headers but is not: it writes the stack's files and restarts the stack whatever the `infra` stamp says, then
requests a forced certificate distribution, the applies of the Domains routed to it (an apply always writes the
routing file) and a forced discovery publication on it, and a renewal when its own or the discovery certificate does
not cover its names. Shared records (each Domain's DNS, the discovery records) need no manual action: the Domain pass
and the discovery DNS publication correct them every five minutes, and the daily renewal retries a failed issue.

## Templates

`app/templates/` contains generated runtime inputs for:

- worker compose files
- worker Traefik config
- worker Vector config
- worker application build, backup and restore scripts
