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
- `workers`
- `notifications`
- `tasks`
- `updates`, the Socket.IO server at `/api/socket.io/` (see Pushed Updates)

Nested routes cover:

- applications
- containers
- volumes
- volume backups

The ingestion API is separate in `app/api_ingest.py` and serves what the workers push on port 9001: Telegraf's reports at `/api/telegraf/report` (kept in memory by `services/worker_reports.py`, read by the operation queue; a report from a hostname that is not a configured worker is refused with a 404 and logged once) and Vector's logs at `/api/vector/logs`: Traefik's and the applications' lines (the worker's Vector ships Traefik and the containers with the `sage.container` label, each line naming its application from `sage.application`, and sends each event with only the container's name, the time, the stream and the message, in batches of at most 4 MB). The intake refuses a push over `LOG_INTAKE_MAX_BYTES` with a 413, and decodes and writes it on `LOGS_EXECUTOR` (`Logs.ingest`), off the event loop, one write per file: Traefik's access lines go to the requests in columns and its own lines are dropped, each application's lines to its shard. A line that is not an event is skipped and counted in a warning. A write that fails answers 503, which Vector sends again after; a file already written then gets that batch twice.

## Pushed Updates

`services/updates.py` (`Updates`) pushes state to the UI's Socket.IO connections, and `routes/updates.py` holds the Socket.IO server (`sio`). A topic is a resource: a connection that follows it is sent its whole state each time it changes, as the JSON of the REST route for it. Subscribing sends nothing; a page loads the first copy from the route. A feed is a list that grows: a connection that follows it is sent each row that is published to it.

- **Transport.** Socket.IO at `/api/socket.io/` (`python-socketio` and `python-engineio`, pinned in `requirements.txt`). The browser starts with long-polling and upgrades to a WebSocket, which uvicorn serves through `websockets` (also pinned); reconnecting, and falling back to long-polling, are the libraries'. `api.build_asgi_app` gives the hub the `TOPICS` table (`Updates().serve`) and puts the Socket.IO server in front of the FastAPI app, so the API's refusal of changes while paused (an HTTP middleware) does not apply to it, and in production wraps both in `OnlyManagerAddress`.
- **Events.** Client to server: `subscribe` and `unsubscribe`, with a topic name. `subscribe` is acknowledged once the connection is subscribed, which is the point from which every change reaches it. Server to client: `state` `{topic, data}` (for a feed, `data` is a list of rows, one list per published batch) and `topic_error` `{topic, status}` for an unknown topic (404) and for a followed topic whose route answers with an error instead of its state (a 404 for a worker or an application that is gone; the hub sends it in place of a state and does not log it). A message that is not a topic name is ignored.
- **Topics** are the `TOPICS` table in `routes/updates.py`: a loader (the REST function, so a route and its topic cannot differ) and the sources whose change makes it worth computing again. The names are the `UpdateTopic` enum (state topics) and the `UpdateFeed` enum (feeds), and the sources are `UpdateSource` (all in `services/updates.py`, each value unique), so a name cannot be reused by accident and `publish` takes only a feed. `info` (`GET /api`) follows `queue_state`, `restoring`, `settings_applying`, `settings_testing`, `checks`, `certificates` and `latest_version`; `workers` (`GET /workers`, each worker's payload) follows `worker_list`; `domains` (`GET /domains/`, every Domain's payload and every container one can be linked to) follows `domains`; `tasks` (`GET /tasks`, the running and queued tasks) follows `tasks`; `backup-status` (`GET /backups/platform_backup_status`) follows `backup_status`; `backups` (`GET /backups`, the platform backups) follows `backups`; `release` (`GET /info/release`) follows `release`. Three topics take an argument and are followed as `name:argument` (`Topic(parameterised=True)`, whose loader is given the argument; a name with an argument that the topic does not take, or without one that it needs, is a 404 like an unknown topic, and a name is forgotten when its last follower leaves): `worker:<hostname>` (`GET /workers/{hostname}`: the worker's payload with its containers' payloads and why it can't be removed now, `removal_refusal`) follows `worker_entry` and `worker_containers`; `application:<project>/<name>` (the application route's payload) follows `application`; `volume-backups:<volume id>` (`GET …/volumes/{volume}/backups/`, the volume's backups by its id, so a rename keeps it) follows `volume_backups`. Their sources are keyed: `Updates().changed(source, key)` sends only the topic whose argument is that key, a keyed source never reaches a topic without an argument and an unkeyed one never reaches a topic with one. `notifications` and `task-history` are feeds and have no loader: the routes `GET /notifications` and `GET /tasks/history` (the newest `limit` finished tasks, at most `LIST_MAX_ROWS`, newest finished first, filtered by name, scope and its children (`*` for any characters, in any case), executor, status and a window the task was active in; with how many match, and the filters' choices at `GET /tasks/history/filters`) are where a page gets the rows it starts with and the ones it missed. `setting-tests:<section>` (parameterised) carries a settings Test's outcome as it ends and is stored nowhere, so it has no route: a page that is not following it misses it. Three more feeds carry the logs as they are written: `task-logs:<task>`, published by the drain thread one line at a time; `application-logs:<project>-<app>` (the shard's name) and `requests`, published by the intake, one batch per file and push. The first two are parameterised feeds (`Feed(parameterised=True)`, followed as `name:argument` and forgotten when the last follower leaves), and `publish(feed, rows, key)` sends a parameterised feed's rows to the followers of that key. A feed nobody follows is not even encoded: a view that follows it from then on loads what was stored before. Their routes take `after_id`, the last row a view holds, which is what a view loads each time the socket connects.
- **Sources** only say "I changed", with no detail, and their owner fires one only when what it owns differs from before, so the hub does not compare anything. `Updates().changed(source)` is safe from any thread (it hands the change to the event loop) and does nothing before the first connection. Several come from the queue, and each is declared by the owner of the data. A `Fact` (`services/updates.py`) is a value an owner works out from something that changes: `check()` works it out and, when it differs from the last time, calls its callback with the new value and then fires its source; the value is worked out and handed to the callback under a lock of its own, since the queue's hook runs on many threads, so the callback gets the values in the order they were worked out. A callback that raises is logged and has not taken the value: the next check calls it again with the value worked out then, and each callback moves its own baseline only after its effects, so nothing it was asking for is lost. `Manager.queue_facts` is the list of every owner's facts, put together in `Manager.__init__` from `tasks_queue_facts` (the queue: `tasks`, the snapshot of the running and queued tasks, and `queue_state`), `settings_queue_facts` (`settings_applying`, the task that makes each section apply), `platform_queue_facts` (`restoring`, the backup being restored, and `backup_status`, whether a platform backup runs and whether backups are being discovered), `containers_queue_facts` (the operations running on containers and the requests queued on them, which tell those containers' pages), `domains_queue_facts` (the applies queued or running, which tell those Domains' pages) and `workers_queue_facts` (the worker tasks queued or running, which tell those workers' pages). `Manager._queue_changed`, the `TaskQueue` hook (called outside its lock on any change of the running or queued tasks or the state), only checks each one; it knows no owner. The others: `worker_list`, from the worker list (below); `worker_entry`, from the worker list, once for each worker whose entry differs; `worker_containers` and `application`, from the code that writes the rows (below); `checks`, for each settings check (it records a new `checked_at`); `latest_version`, when `refresh_latest_release` finds a version that differs; and `release`, whenever a release was fetched (its `fetched_at` is new). A new topic is a loader and its sources; what a topic shows that no source covers stays stale until the next change, so a source is tested to fire when its owner's state changes and not when it does not.
- **The workers.** Each worker's state is worked out when asked (`Manager().worker_states()`, `services/workers/state.py`) from the facts their owners hold: its SSH server's answer and its address in the tailnet (`Tailscale.ssh` and `Tailscale.address`, from the 30-second `observe_workers`), its tunnel's health (`Cloudflare.tunnel`, from the minutely `list_tunnels`), its setup outcome since the manager started (the `Workers` owner), its newest report (`WorkerReports`), the worker tasks queued or running for it and the start-up grace; `decide_worker` (`services/workers/decisions.py`) gives its status, reason and readiness. Two more decisions there answer what tasks ask of a worker: `workable`, whether Sage can act on it (its SSH server answers and it was set up since the manager started), which the certificate copy, discovery's files, the stack repair, the reboot and a Domain apply's route check before they act, and by which the Domain pass, the renewal and the discovery request pick their workers; and `addressable`, whether it answers at an address in the tailnet, which its setup and the path refresh check. A task reads them through `is_workable` and `is_addressable` (`services/workers/state.py`), a worker's state through its `workable` and `addressable`. Pages are told through `worker_list` and `worker_entry`: a fact over every worker's state, checked at each observation, path refresh and report, tells only the workers whose state changed, and a queue fact tells a worker whose task is queued, starts or ends.
- **The rows of applications, containers and Domains** say so where they are written, with the key of what they changed: each resource command tells after its commit, through `services/applications/updates.py` and `services/domains/updates.py`. `application_changed` tells the application's page; `container_changed` the application's page, the page of the container's worker and the Domains page; `hosts_changed` the application's page and those of every worker it is on, for what a worker's page shows of an application (its label, its project's); `domain_changed` the Domains page and the pages of its container's application and worker (`domains_changed` the Domains page alone, which a worker's new subdomain calls too). The `Containers` owner tells a container's pages when the record it holds changes, and the report intake those of the containers a report changed (`containers_reported`). `Domains` tells a Domain's pages when what it holds of the Domain changes, and queue changes tell the same topics for a container's running and queued operations and a Domain's `syncing`. At the end of a platform restore the UI reloads (`restoring`). Nothing hooks the database.
- **The rows of backups** say so where they are written: the Backup commands (`services/backups/commands.py`) fire, through `backups_changed` (`services/backups/updates.py`), `backups` and `volume_backups` keyed by each volume whose rows they wrote, for the rows a backup task records as it starts (`add_backups`) and settles (`settle_backups`, `cancel_unfinished_backups`), the rows deletion marks deleted (`mark_deleted`), and the rows discovery and retention add, settle or remove (`apply_catalog`). The pages list only the configured store's backups, so the S3 owner fires them too, for every volume, when the configured store changes (`S3.install`, `store_changed`).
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
- **What a task carries.** `key` is what its request competes for: the operation's name, then its subject's ids and its intent, e.g. `("apply_domain", domain_id)`. Requests that take turns on one subject share a key: a container's lifecycle requests (Deploy, Stop) are all `("lifecycle", container_id)`, so a container has at most one running and one pending. `name` is what the task does, shown and recorded; it is the key's first part unless given. `params` are JSON-safe ids and flags, passed to the task, recorded and shown. `inputs` are passed to the task only: never recorded, pushed or shown. `labels` say what people call the task's subjects, e.g. `{"Application": "shop / web", "Worker": "w1"}`, taken when it is queued, so a task built on opaque ids can be told apart on the Tasks page and history keeps the names the task was queued under.
- **Scopes** are `:`-delimited and hierarchical. The Manager's roots are declared in `services/manager/queue.py`: `worker`, `domain`, `certificate`, `backup`, `discovery`, `settings`, `metrics`, `cloudflare`. A parent scope conflicts with all of its children; siblings never conflict. The platform restore holds no scope: it is the queue's own entry (see Pause And Stop). Conflicting tasks are mutually excluded. Scope roots and executor lanes are registered independently, and so is every task's name (`TASK_NAMES`, beside the roots), which the queue checks like the roots and lanes and the finished tasks' Name filter lists, with any older name still in the history; a task can require several scopes and use one existing lane. A task's scopes always include its subject's own scope, so two tasks with one key exclude each other.
- **Dispatch.** A one-second APScheduler interval tick calls `dispatch_tick`, which starts every pending task whose scopes conflict with no running task and no task queued before it. One dispatcher makes the scan race-free; a `threading.Lock` guards the queue because producers run on FastAPI/loop threads. **Among conflicting tasks the one queued first starts first**, both ways: a queued host-wide `worker:<host>` task that waits for one of that host's container tasks holds back the host's container tasks queued after it, and a container task that waits holds back a host-wide task queued after it. Tasks that do not conflict start together, whatever their place in the queue. A task waits only for running work and work queued before it, never for work queued later; while a broad task waits, the later work under it waits too, for as long as what runs before it. A new task is queued at the end, and nothing ever preempts running work. The scan (`next_to_start`) and admission (`admit`) are pure functions of plain data in `utils/queue.py`, which the queue applies under its lock.
- **Admission policy — `on_conflict` on `add_task`** (enum `OnConflict`; decided atomically under the queue lock). Admission decides whether a request queues a task, comparing **keys, never scopes**; mutual exclusion is **separate and always scope-based** — the dispatcher serializes conflicting scopes regardless of mode, so a queued task simply waits for its scope to free. `add_task` returns `Added(outcome, task_id)`: `accepted` (queued, its id), `existing` (the pending or running task with the key does it, that task's id), `busy` (REVISE: the task with the key is running, that task's id; nothing is queued or recorded), `blocked` (a task it is refused by is pending or running; see Precedence) or `refused` (the queue is stopping: recorded as cancelled, its id; or a restore while the queue isn't running: no id).
  - `DEDUP` (default) — a pending task with the key, else a running one, is the request's task: `existing`. Prevents reconciler pile-ups and double-triggers (e.g. a second deploy of the same container). A task with *another* key holding a conflicting scope does **not** stop a new one — it is queued and waits behind that task. (So a background sync never rejects a user action; the action just defers behind it.)
  - `QUEUE` — always enqueue and wait, whatever the key. For work where every request must run.
  - `REPLACE` — cancel the **pending** tasks with the key, even when their scopes differ (a Domain moved to another worker), then enqueue and wait; a running one keeps running, with the new one as its successor.
  - `REVISE` — `busy` while a task with the key runs; otherwise cancel the pending tasks with the key, whatever their name, and enqueue. A container's Deploys use it, and its manual backups and restores in a key of their own: the latest replaces the one waiting (a Deploy's replacement brings the latest snapshot), and none is taken while one runs. Automatic maintenance on the container has its own key too, so a request made during it waits behind it.
  - A weaker background request and a stronger explicit one (a 30 s ensure and a forced resync) get different keys, so one never stands in for the other.
- **Precedence — `refused_by` and `cancels` on `add_task`**, decided in the same atomic admission. `refused_by` lists key prefixes: while a pending or running task's key starts with one, the request is `blocked` (`Added.task_id` is that task, `Added.blocked_by` the prefix), whatever its policy, and leaves no trace, like `busy`. `cancels` lists key prefixes too: an accepted request supersedes the pending tasks whose key starts with one, after those with its key, recorded as cancelled, and cancels the running coroutine tasks whose key starts with one (on the loop, `call_soon_threadsafe`); each of those keeps its scopes until it has ended, its own cleanup included, so what waits on them starts after it; it is recorded `cancelled`, its lines kept. A sync task is left to finish, since its thread can't be stopped. It goes by key, never by scope, so a task whose key starts with none is left whatever scopes it shares: Traefik's attachment, holding the stack's and several containers' scopes, does work for the others too, so a Stop of one of them leaves it queued, and it runs before the Stop. A container's Stop and Delete each name the container's requests they outrank (`PRECEDENCE`), and every request either outranks is refused by its key (`("stop", <id>)`, `("delete", <id>)`), so no request can slip in between the superseding and the enqueue. A request that cancels is admitted one at a time with those that have an `on_admit`, so it never supersedes a task whose write is still in progress. A `CancelledError` the queue didn't ask for is the loop's shutdown, as before.
- **Held admission — `on_admit` on `add_task`.** A request whose task must not start before something is written (a container's intent) passes the write as `on_admit`. Once the queue accepts the request, its task is queued **held**: it shows as queued, counts for `has_task` and holds back the conflicting tasks queued after it, but the dispatcher doesn't start it. `on_admit` then runs outside the queue's lock, and the task is released when it returns; when it raises, the task is withdrawn, recorded as cancelled, and the error goes to the caller. It runs only for an accepted request, never for `existing`, `busy` or `refused`. Requests with an `on_admit` are admitted one at a time, behind a lock of their own taken before the queue's lock, so their writes land in the order the queue admitted them; a request without one is unaffected.
- **`quiet`** (separate flag) — record only on failure, and keep the task's log lines only on failure (see below). A visible request matching a quiet task makes it visible: under DEDUP the pending or running task is recorded when it ends, and a running one's held lines are written at once, in order, then every later line; under REPLACE and REVISE the successor of a visible pending task is visible.
- **Persistence.** The queue calls a `record` hook (`Manager._persist_task`, which stores through `record_task` in `services/history.py`) at each terminal state. Only `completed`/`failed`/`cancelled` are written to the `Task` table, with the task's name, scopes, params and labels; running and queued tasks live in memory and are exposed via `snapshot()` for the UI (key, labels and params included, inputs never). A task keeps when it was queued (`QueuedTask.queued_at`) and when it started (`started_at`, set as the queue starts it); its row keeps them as `created_at` and `started_at` (none for a cancelled task, which never started), beside `finished_at`. `quiet=True` tasks skip the `completed` record, and the `cancelled` record when superseded or drained while queued, so scheduled housekeeping doesn't flood the table — failures still record. The table is the history of operations worth debugging; the same module reads it (`task_history`, `task_history_filters`, which `routes/tasks.py` answers with): a name, executor and status match exactly, a scope matches itself and its children, and a label matches any label holding the text, in any case. A quiet task also never makes a settings section show as applying. Status vocabulary: `cancelled` means the task **never started** (REPLACE or REVISE supersession, a cancel, a request that names its key in `cancels`, the drain on stop) or was **stopped mid-run by a request** that cancels it (`cancels`); a task interrupted mid-run by the loop's shutdown, which cancels its coroutine, records as `failed` (started but did not complete). A forced stop (second signal, or the runtime's kill after its grace period) ends the process with the running task unrecorded.

- **Cancel.** `cancel(key, name, scope)` (`Manager().cancel_tasks`) removes the pending tasks that have the key, the name, and a scope at or below `scope` (each when given; a key or a scope is required) and records them as cancelled; a running one is left to finish, and the restore is never cancelled, since only it ends the restoring state. It returns the ids it cancelled. The Manager's container requests supersede and cancel through admission instead (`cancels`; see Precedence).

To make a deliberate user action coalesce with a recurring one, give both the same key and policy (DEDUP for "one at a time is enough", REPLACE for "the latest request wins"); the user's visible request keeps the task visible, and no per-operation locks or pending flags are needed.

## Pause And Stop

Sage never restarts or upgrades itself; the runtime stops and starts its container
(Settings → Upgrade lists the manual steps). Three states quiesce it. All are a state on
the `TaskQueue` (`QueueState`: `running`, `paused`, `restoring`, `stopping`), exposed as
`Manager().pause_tasks()` / `resume_tasks()` / `stop_tasks()` / `task_state()`:

- **Pause** (`POST /settings/pause`, `/resume`; Settings → Upgrade, banner while paused).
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
  restore ends the state with `Manager().end_restore()` in a `finally`, whatever its outcome;
  nothing waits behind it. When it took effect, what runs at startup is requested
  (`request_startup`) and the UI reloads. A stop signal cancels a restore that hasn't started; one
  that is running finishes first.
- **Stop signal** (`app/main.py`). The first SIGTERM/SIGINT shuts the scheduler down and
  stops the queue: queued tasks, and any added later (e.g. a follow-up queued by a
  finishing task), are recorded as `cancelled`; running ones finish, the database's WAL is
  written into `data.db` and emptied (`Database.checkpoint`), so the file alone holds every
  committed change, then the API server stops. The `-wal` and `-shm` files stay, the WAL
  empty, since other threads' connections are open until the process exits. There is no cap in Sage: the runtime's stop grace period bounds it. A second
  signal stops right away. The ingest server (`api_ingest`) doesn't handle signals, so
  worker logs keep arriving until the process exits.

`GET /api` reports that `state` and the `settings` status; the workers are the `workers` topic's, not part of it. It reads memory only (the certificate expiry too: `Certificate.load` reads the PEM at startup and after each write), because the pause banner and the restore overlay depend on it while the database is being replaced; if building the settings status fails, that part is `null` and the rest is still returned. While it isn't `running`,
`api.py` refuses changes with 503: every method but GET/HEAD/OPTIONS, except pause/resume. A change that was let in
while another request started a restore answers the same 503 once it has run: the restore replaces what it wrote, and
the queue refused any task it asked for. A pause or a stop meanwhile leaves its answer alone: its write stays, and its
task waits for resume or is recorded as cancelled.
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

A lane thread is held only by blocking work: Cloudflare, S3, ACME's DNS polling, the `tailscale` CLI, httpx, encryption, and local SQLite and files. A worker's commands, a deploy's included, are asyncssh on the event loop and hold none, and a volume's archives go between the worker and S3 over presigned links, so a deploy or a volume backup takes no lane thread. Worker counts are **fixed limits on that blocking work, not derived from `os.cpu_count()`**, which in a CPU-limited container reports host cores rather than the container's allowance. A task is running, holding its scopes, from its dispatch, before it has a thread, so **every task that holds a scope runs on `main`**: on a one-thread lane it would hold its scopes while it waits behind the work there. `common` runs only scheduled housekeeping that holds no scope, one task at a time, and nothing waits for it. No task relies on a lane's size to keep it apart from another; scopes do that. `main`'s 6 threads cover the heaviest burst, the startup (about ten workers' setups with their Cloudflare calls, the renewal and the Domain pass), each call bounded by its timeout; not measured. Concurrent DB writes from lane threads are safe: Peewee keeps per-thread SQLite connections and the DB runs WAL + `busy_timeout`.

A task callable is sync or async, and `run_task` handles both:

- **async task** — awaited on the event loop; it fans blocking leaves out to its lane with `run_in_executor_with_context`. The task coroutine itself never occupies a pool worker.
- **sync task** — run entirely on its lane pool via `run_in_executor_with_context`.

**Ambient executor.** Before running a task, `run_task` binds its lane to the `active_executor` `ContextVar`. Any `run_in_executor_with_context(fn)` inside the task with no explicit `executor=` offloads to that lane, so the lane is declared once at `add_task` and inner call sites don't repeat it. `active_executor` is a `ContextVar`, so concurrent tasks on different lanes never see each other's binding.

**Fan-out is safe because orchestrators are async.** The Domain pass `await`s `asyncio.gather(...)` over its offloaded listings and removals. The async parent runs on the loop (holds no worker), so children just queue and drain on the lane pool — no parent-starves-child deadlock. A task is marked "running" once its scope is acquired, independent of pool-thread availability, so its offloads may briefly queue inside the pool; that is bounded throughput, not a stall. The invariant: **never make a sync task that submits to its own lane and blocks on the result** — that deadlocks a single-worker lane. (`run_in_executor_with_context` enforces part of this by requiring a running loop; keep any raw `submit` calls fire-and-forget.)

## Choosing A Task Shape

Three shapes are in use; pick by how the units of work relate:

- **One async task that `asyncio.gather`s its offloaded leaves** — for several *independent* remote operations that belong to one logical action and share one scope. The async parent holds no pool worker; the blocking leaves fan out and drain on the task's lane (bounded by its pool size). Use when the work is one operation internally parallelisable across targets: the Domain pass's listings of every worker, the zone and the tunnels.
- **Per-entity fan-out — one `add_task` per entity** — for *independent* work where each unit deserves its own scope, lifecycle, failure isolation, and DEDUP. The scheduler/orchestrator enqueues one task per entity with a per-entity scope: each container's lifecycle request, automatic backup or recovery (`worker:<host>:container:<id>`), each worker's setup, discovery files and certificate copy, each Domain's apply. One slow or failing entity only affects its own task, and each is independently coalesced/rejected.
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
  - the requests, `logs/requests.db`: Traefik's access lines parsed into start time, worker, host, method, path, status, duration, router, service, client and size, with no full-text index. `GET /requests/`, with a worker, a method, a status class, text in the host or the path, a minimum duration, only those a router matched (`routed`), a window and a `limit` (as the application logs'), returns the newest `limit` that match, newest first, and whether there were more.
  - the task logs, `logs/tasks.db`, with no full-text index: the lines the manager logs inside its queued tasks, read by task. `GET /tasks/{task_id}/logs` returns every line, in the order they were written. Each container operation is a task of its own, so a container's lines are its operation's task's.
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

The `settings` part of `GET /api` gives each section (tailscale, cloudflare, s3, notifications) a state: `not_configured`, `applying` (a check or apply task is queued or running, except a quiet one such as the scheduled 5-minute check; its `task_id` is included; which tasks count is `APPLYING_TASKS` in `services/manager/settings.py`, by name; Tailscale's is its check alone, so its state is the manager's own tailnet node), `ok`, `retrying` (the last check failed in a way that clears on its own — network, timeout, 5xx/429; the 5-minute check retries) or `error` (needs the user — bad credentials, missing bucket or zone). While Sage is not connected to Cloudflare (`Cloudflare.connection`: the zone, its account or the platform tunnel not found yet), Cloudflare is `retrying` or `error` with the reason the last connect failed, ahead of its check; a change of it is the `cloudflare` source of the info topic. Cloudflare is also `error` for invalid certificates or retained maintenance errors, including failed renewal of a still-valid certificate, and its entry carries `details` for the read-only page: account and tunnel ids (dashboard links), the platform tunnel's health (`healthy`, `degraded`, `down`, `inactive`, or none while not known) from the minutely tunnel listing (`list_tunnels` reads every tunnel of the account in one list call; `Cloudflare.tunnel_statuses` is each one's health, none once they have not been listed for `TUNNEL_LISTING_STALE_SECONDS`, and a change of it is the `tunnels` source of the info topic; each worker's state shows its own tunnel's, `WorkerState.tunnel`; the Cloudflare check only confirms the platform tunnel is in the account), a certificate inventory (`id`, desired `names`, `valid`, `expiry`, `error`) for the manager, discovery and each worker, including pending retirement. Tailscale and Cloudflare are env vars, so they're always configured and checked as set. Notifications are independent channels (`CHANNELS` in `services/notification.py`, one settings field each): the section is configured once any channel is set, and its check covers every configured channel, reading each webhook without posting. One failing channel fails the section as `error` (`retrying` only when every channel failed in a way that clears by itself), the message names the failing channels, and the status entry's `channels` maps each failing field to its reason so the page can show it beside the field. `POST /settings/{s3|notifications}/test` checks the values in the request (saved or not) with side effects: the S3 test writes and deletes a marker object, the notifications test sends a message. Check failures never include a webhook URL (it holds the token). Apart from that state, each section's `testing` says whether its Test (`test_<section>`) is queued or running, found in the queue by key (`testing_sections`, its Fact firing `settings_testing`).

A Save of a section (`settings_saved`, `services/manager/settings.py`) comes after its values are validated and saved: it installs the section's consumer (`S3`, `Notifications`) from the saved snapshot, which keeps the revision it installed and ignores an older one, so of two Saves running at once the later one's values are in use; it asks for the backup discovery of a saved store, and queues a visible check of the section when it is configured, so the section shows applying until the check ends. The scheduled check (`request_settings_checks`, every 5 minutes and at startup) queues a quiet check of each configured section; both hold `settings:<section>` on the `common` lane with REPLACE on `("check_<section>",)`, and a quiet request while a visible check waits leaves it visible. A check records its result for the revision it checked (`Settings.record_check`), so a Save meanwhile drops it and the Save's own check counts. An explicit Test (`request_test`, `POST /settings/{section}/test`) is the task `test_<section>` on `common`, apart from the section's check: no scopes, DEDUP on its key with a request that finds one queued or running answered 409, its candidate values an input; each provider call waits `SETTINGS_TEST_TIMEOUT_SECONDS` and is retried after `SETTINGS_TEST_RETRY_DELAYS`, as the scheduled check's are. Its outcome is one line of its log and one row of the feed `setting-tests:<section>`, which only a page following it then sees; nothing keeps it.

Backups live in S3, which is optional: creating, discovering, restoring or downloading a backup is refused with 409 until S3 is configured, and the backup triggers skip. Deleting a completed backup queues its archive's deletion, after which its rows are marked deleted; a deletion refused because its store is no longer configured leaves those rows alone. A backup that was not completed has no archive and is marked deleted at once; one still being taken can't be deleted.

**Downloading a backup** (`GET /backups/{b}/download`, also nested under a volume): the manager refuses a backup that was not completed, checks the object is still in S3 and answers with a presigned GET link that expires after 60 seconds (`BROWSER_LINK_SECONDS` in `services/s3.py`) and asks for the file as an attachment with a name that says which volume it is from. The browser then fetches the file from S3 directly, so no backup passes through the manager. The link is made when asked for, never stored or listed, and S3 checks its expiry when a request starts, so a download already under way isn't cut off. Whoever has a link can read the file until it expires, but the file is encrypted and authenticated with `ENCRYPTION_KEY` (see Settings → S3 for the `openssl` command that opens it). Who may ask for a link is the same as for every other route: whoever the tailnet policy lets reach the manager. Every presigned link states its validity: the links handed to workers for volume backup and restore use `WORKER_LINK_SECONDS` (1200 s; the upload starts after the archive is built, which the script's 900 s command timeout bounds) and reach `curl` through a `--config` file, so they stay out of its command line. The download route is a GET, so it also works while Sage is paused or restoring. The S3 endpoint has to be reachable from the browser, and over https (a browser may refuse to save a file from a plain-http endpoint opened from an https page).

A container's operations (Deploy, Stop, Delete, backups, a volume restore, recovery and reset) and a Domain's apply re-fetch their target by id with `get_or_none` and treat a missing row as a **quiet no-op**; a volume restore whose backup or target volume is gone is refused with a `rejected` event. Instant deletes can interleave with queued work; Domain artifacts keep their record id for the pass's cleanup. `remove_worker` returns for a missing worker, but fails loudly when its precondition re-check finds containers. See [consistency boundaries](operations.md#consistency-boundaries).

Each Backup has an opaque primary key; backup action URLs, catalog deletion plans and queued source references use
that id. Lists order by `created_at` descending, with the opaque id breaking timestamp ties consistently. A volume
restore requires that selected source row before lifecycle effects; a missing selection is rejected. Once checked,
the captured source and storage session are used
through the download and result, even if another store's discovery removes its catalog row.

Container create is an **instant route-side model write**, like most entities' CRUD — not a queued task: its command (`attach_container`) recomputes the application's `container_count` from the rows in its own transaction. Only a container's Delete is queued (it does remote cleanup).

**Container lifecycle.** Deploy, Stop and Delete are per-container tasks (`services/manager/containers.py`) on the container's scope `worker:<host>:container:<id>`, each in its slot, and how they stand to each other and to a manual backup, a volume restore and an automatic backup is a table, `PRECEDENCE` in `services/manager/lifecycle.py`, applied in the queue's own admission (`refused_by`, `cancels`). A Deploy is keyed `("lifecycle", <id>)`, a manual backup `("maintenance", <id>, "backup", <volume ids>)` and a restore `("maintenance", <id>, "restore", <volume id>)`, all with REVISE, so the latest of the same request replaces one waiting and one while it runs is refused; none replaces another, so a backup asked while a Deploy waits queues behind it, and its check then refuses it on a container that runs. A Stop (`("stop", <id>)`, DEDUP) outranks them: as it is admitted it removes the container's queued Deploy, manual backup, restore, automatic backup and corrections, and cancels the running one, and runs once that has ended; a queued task it does not name, such as Traefik's attachment for this and other containers, stays and runs before it; while it is queued or running every other request on the container is refused, an automatic backup quietly, and another Stop joins it. Any request but a Delete is refused before it is queued while the container refuses it (`request_refusal`, which reads the same table): a Stop or Delete of it is queued or running, for all but a Stop one of its own operations runs (a request waits its turn behind an automatic backup), or it is `recovering` (from the same status decision). A request on all of an application's containers (Deploy all, Stop all, a manual backup) runs that check on every container before it queues anything and is refused whole when any of them refuses; otherwise it queues each container's request as that container's own would be. A container is stopped only while it is `inactive`: a manual backup and a volume restore are refused at their request unless each container they take is (`_request_refusal`, which then applies `maintenance_refusal`), and a volume's delete (`request_volume_deletion`) unless every container of its application is `inactive` with nothing queued on it (a queued Deploy mounts the volumes its snapshot holds); the next Deploy of each container prunes the deleted volume's folder. A Delete outranks a Stop: it is queued under its own key `("delete", <id>)` with DEDUP, `("delete", <id>, "force")` when forced, removes and cancels as it is admitted what a Stop does and the Stop, and a forced one the Delete too, so a forced Delete is the way out; every other request on the container is refused by it in the queue's own admission while it is queued or running, a resumed one included, which the minutely look then leaves, and a Delete is refused by a forced one. There is no separate Cancel: a Stop is it. A Deploy, Stop or Delete request records what was asked as the container's intent (`Container.intent`, `services/containers/commands.py`) in its `on_admit`, once the queue takes it and before its task can start, so a request the queue doesn't take writes nothing and the resume never finds an intent whose task isn't queued yet; a Deploy clears its own at its outcome (success, failure or refusal), and a Stop or Delete only when it succeeds, so a failed one stays pending; a coroutine cancelled by the loop's shutdown is not an outcome and leaves it. While a Stop or Delete is pending, queued or failed and to be asked again, the container's headline is `stopping` or `deleting` (from the intent, ahead of recovering, error and checking; routing still follows the record and runtime alone), every request it outranks is refused (`request_refusal` reads the intent as it reads the queue), an automatic backup skips it, and a refusal at its start sends a notice like a failure. The minutely `observe_containers` asks again for an intent's request, through the same request function and so the same task, on a worker that reports, with no request of the container queued or running: a Deploy once the container needs nothing of reconciliation (its record read and its operation settled, a recovery first), and a pending Stop or Delete before any correction, since it takes the record over, every minute until it succeeds; a resumed request is admitted with DEDUP and cancels nothing, so one asked meanwhile does it instead. A resumed Deploy captures the inputs as they are then, and one that can no longer be deployed is not asked, its intent cleared with an error notice; a resumed Delete is not forced. A platform backup clears every intent. Config edits stay instant and apply to the **next** deploy: a Deploy request captures the application's `DeployConfig` once (Deploy all once for all its containers, each still its own task) and hands it to the task as an input. Under its scope the task re-fetches the row (gone: nothing to do) and reads the container's record from its worker through the `Containers` owner (`services/containers/targets.py`). It is refused, with a `rejected` event and no other effect, when the worker can't be asked, the record can't be read or is another Sage's, or its operation never settled (`lifecycle_refusal`); a record of this Sage from before a restore (another state generation) whose operation settled does not refuse it, and gives the new record nothing. The task then writes the record with the operation executing, stops the container (`docker compose -p sage-<id> down`) and checks nothing of it runs. A Deploy then writes the placement's files (`services/containers/rendering.py`), keeps the snapshot's volume directories and prunes Sage's others, runs `compose up --wait --build`, checks the container runs this deployment, and commits `applied`, `settled` and the operation with the worker's time of that check (`verified_on_worker_at`, rounded up to the second). A placement's runtime commands (Compose's `up`, `down`, `stop` and `start`, `backup.sh` and `restore.sh`) run as transient systemd units, `sage-run-<container id>-<random id>` (`placement_unit`), since Tailscale SSH keeps a command running after its connection is gone: when the connection drops, or the worker answers nothing past the command's deadline, `exec_command` reconnects and stops the unit, and raises the failure once nothing of it runs, or a `CommandError` marked `running` when that stop can't be confirmed; cancelled, it stops the unit over the same connection before the cancellation goes on, and a stop that fails is logged, the unit left to the next cleanup of the placement's leftover units. A failure after the record was written stops the container and settles it stopped with the failure, or leaves the operation recovering when the stop can't be verified or the failed command may still run, with nothing run beside it; there is no rollback. A Stop and a Delete never wait for old work (`TAKE_OVER`): an unsettled or unreadable record does not refuse them, the operation they take over gets its `interrupted` event, and each first stops whatever the placement's units left running (`systemctl stop 'sage-run-<id>-*'`, then checks none is active; when it can't confirm that, its record is left recovering) and cancels the container's backups still queued or running, which nothing else can be running by then. A Stop then stops the container and settles it stopped: succeeded, so it is `inactive`, or failed with the reason it inherits from the operation it took over (`inherited_failure`), only for a volume restore, which may have left the volume part replaced (`its restore was interrupted`, so it is `error`); an automatic backup it took over is left stopped, not brought back. A Delete stops the container (`down --volumes --rmi local --remove-orphans`: the images the placement built go, a pulled image another container may be pulling or using stays), removes its placement directory, volume data included, records its success, then removes the row with its domains (`detach_container`) and the `Containers` owner forgets it; what old work recreates afterwards belongs to no container and is an orphan. A forced Delete on a worker that can't be asked removes only the row, and its history says the worker was not cleaned up.

**Config-changed indicator.** A deploy's record keeps `applied.config_hash`, its deployment's hash (`deployment_hash`, `app/services/containers/rendering.py`): its snapshot's `content_hash` (SHA-256 over type, image, repo, path, env, args, build secrets, command, project env and the sorted (volume id, mount path) pairs) with the Compose templates' digest, so a release that changes a template shows every deployed container as changed. The container's view compares it with the current inputs' deployment hash (`decide_container`): current, dirty, not deployed, or unknown without a readable record of this Sage.

**Container status.** A container's status is not stored: `Manager().container_states(containers)` decides it when asked (`services/containers/state.py`), from the record the `Containers` owner last read or wrote, the worker's newest report through `runtime_of`, the operation running on it (from the queue), its intent (a Stop or Delete not done yet makes it `stopping` or `deleting`) and the fingerprint of its application's current inputs. The requests queued on it leave the decision as they are: they are in its state and payload apart (`queued`, in their turn, each with its task). The decision (`decide_container`) gives the headline, the configuration comparison and, for an error, a reason; a record or runtime of this Sage from before a platform restore is `restored`, another Sage's is `authority`. A container is `recovering`, with the reason `interrupted` or `invalid_record`, while no operation runs on it and its record shows one that never settled (an automatic backup's is `checking`, being put back) or can't be read: reconciliation recovers it before anything else runs on it. Pages are told when it may have changed: the `Containers` owner when a read or write changes the record it holds, the report intake for the containers a report changed (`containers_reported`), a queue fact when an operation on a container starts or ends or a request on it is queued or cancelled, and the quiet minutely `observe_containers`, whose fact holds every container's last state and tells only the containers whose state changed with time alone (a report grown stale).

**Container reconciliation.** After telling the pages, `observe_containers` asks one pure decision per container what to do (`correction` in `services/containers/decisions.py`). Nothing is done about a container with an operation running on it. A record never read is read (`read_record`, quiet, under the container's scope, so it never crosses a write); everything else waits until the worker's newest report is current: a record whose read failed is read again, an unreadable record or an operation that never settled is recovered, this Sage's record from before a restore is reset, and so is a current runtime labelled as this Sage's that contradicts its record (running after a settled stop, another deployment, another state generation, or running with its record confirmed absent). Only a current runtime counts, and only one labelled as this Sage's; a reset only stops, and another Sage's record or runtime is left alone. Recovery (`recover_container`, a visible task under the container's scope) is asked at each look while the incident, an operation or an unreadable record, is there, and does it in one pass: it stops whatever the placement's units left running, then the container, and settles the record stopped, failed by the interruption (an unreadable record as a reset operation), under the current authority and with the applied deployment kept only from the same authority; a later Deploy then runs. A stop that fails or can't be confirmed is `recovery_failed`, and the record stays recovering until the next look. A reset (`reset_container`, visible) reads the record and inspects the runtime again under the scope, decides again with that direct look, and only if a reset is still called for stops the container and records the cause, in words (`RESETS`), as its settled failure. Both append container events (interrupted, recovered or recovery_failed; reset admitted, succeeded or failed) and a log marker. Every 10 minutes `list_records` lists every placement directory and record on each reporting worker and asks for a read of each container whose listed record is not the one held; the listing, taken outside the containers' scopes, never replaces what the `Containers` owner holds.

**Volume backups.** A backup is per container (`services/manager/backups.py`): each archives the chosen volumes from its own placement (`containers/<id>/volumes/<volume id>`) with `backup.sh`, which encrypts the archive and uploads it through a presigned link, under `backups/applications/<volume id>/<container id>/<timestamp>_<archive id>.tar.gz.enc` in the store. The request writes no Backup row, so a task replaced, cleared or refused leaves none. As it starts, the task records one row per volume still configured, running, with that key (named by when it starts), its slot (a manual backup's is the request's time) and the store's identity (`storage_id`); a task that finds its container or volumes gone does nothing, and one whose store changed by then records none and is refused. Each archive settles its row succeeded once uploaded or failed with its error, a volume deleted meanwhile cancels its row, a Stop or Delete of the container cancels those still running as its first step, even when it is then refused, and a refusal or any other failure fails those left with its reason (`failing`). A task cut off by a shutdown leaves its rows unfinished for the next start's discovery. Nothing is retried: an archive that fails fails its row with its error. The store's identity is captured when the backup is requested and held as `backup:store:<identity>:write:<container id>`; the task takes one session at its start and is refused when the configured store is another by then. A manual backup (`backup_stopped`, on the container's maintenance slot) needs the container stopped: `request_backup` queues one per container of the application, refused unless every one is `inactive`, and its task checks again with the runtime read now; its key names its volumes (`("maintenance", <id>, "backup", <volume ids>)`), so only a request for the same volumes replaces one waiting, and a request for others waits its turn; a failed archive fails it like any manual action (stopped, error), the archives that succeeded kept. An automatic backup (`backup_preserve`, its own key by container, volumes and slot on the container's scope, so every slot is queued and taken after the one before, queued each minute for the containers of an application whose volumes' `backup_cron` matches; its task skips each volume whose slot a backup holds (`slot_due`, as the [Scheduler Timetable](operations.md#scheduler-timetable) says) and does nothing when none is left; its rows are `automatic`, their slot the minute. Once after the Manager starts, `request_backup_catch_up` (a startup job of its own, not part of `request_startup`, so a platform restore does not ask for it) requests the same for each schedule's most recent slot before the start, and the platform's) needs the container's last intentional outcome to have succeeded and its runtime to agree with it; a refusal, its worker unreachable included, fails the task at once; it is not retried. Before it quiesces anything it records its baseline in the operation (whether the container ran, the deployment and Docker's ids of the containers it ran); it pauses the container with `docker compose stop`, archives, and resumes it with `docker compose start` whatever the archives did, checking that the same Docker containers run the same deployment. A failed archive with the runtime back fails the task and leaves the container's settled outcome as it was; a runtime that does not come back the same is stopped and settled failed. Refusals are `rejected` container events and failed tasks. A volume restore (`restore_stopped`, on the maintenance slot) puts a backup of one of the application's volumes into any volume of a container of that application, on any worker, so data moves between containers and workers and one volume's data can go into another; tasks and markers name both volumes. It needs the container stopped, or never deployed, so a new container can receive data before its first Deploy: its request is refused unless the container is `inactive`, and its task checks again with the runtime read now; it holds its archive's scope, `backup:store:<identity>:archive:<hash of its key>` (the one a deletion of that archive holds), and is refused when the store changed or the backup or volume is gone. `restore.sh` downloads the archive through a presigned link, checks its MAC, unpacks it into its temp folder and moves the archived volume's folder into the target volume's place. Success commits the container stopped/succeeded; a failure leaves it stopped and in error, the volume possibly part replaced, and a Deploy allowed, or a Stop, which settles it stopped/succeeded so a restore can run again: a manual backup or restore refuses a container whose last action failed. No Backup row is written. Reconciliation recovers an interrupted automatic backup: once what its units left running is stopped, it is brought back to its baseline at once, its settled outcome kept; one it can't bring back, or one from before a platform restore, is stopped and settled failed, and one whose start may still run is left recovering.

**Backup catalog.** The Backup table holds one row per backup slot, with its `status` (running, succeeded, failed, cancelled, interrupted), the container it was taken from and its worker then (`container_id`, `worker_hostname`, kept when the container goes; any container of the application can receive it), its slot (`slot_at`, `automatic`), a `reason` and the user's deletion (`deleted_at`). Its completed rows mirror the configured store (`services/manager/backup_catalog.py`, with the pure `reconcile_catalog` and the writes in `services/backups/`). Every archive is named by when it was taken and its own opaque id (`<timestamp>_<archive id>`, `services/backups/keys.py`), a platform backup as `backups/platform/<name>_<release>_<schema version>.db.enc`, naming the Sage release and the database's `user_version` that took it, so two taken in the same second are two objects; discovery and retention take only keys of that form. The pages show a platform backup's release, and a restore of one a later Sage took (a higher schema version) is refused when requested (`platform_restore_refusal`), its Restore disabled with the reason, since its install would refuse it. Each task carries the store's identity, holds `backup:store:<identity>` (discovery, retention) or a child of it (one archive's write, read or deletion), and does nothing to another store: a store configured since is never touched. Deleting a completed backup queues `delete_archive`, which deletes exactly that key from the store the row named, then marks the rows for that same store and key deleted (`mark_deleted`); a row that was not completed is marked at once, with no task, and one still running can't be deleted. A deleted row stays, so its slot stays taken and its key recorded; it is hidden from the pages and the lookups. A failed or cancelled deletion keeps its rows; a store no longer configured is refused before effects. Discovery (`discover_backups`, at startup, on request, after an S3 save or a platform restore) lists the store's platform backups and volume archives, then reads the rows, and in one transaction drops rows of another store and completed, undeleted rows of an object gone, settles the rows an earlier run of the Manager left running (last written before its start: succeeded when the object is there, else interrupted), and adds listed backups that no row records, deleted or not, a volume archive only while its volume is configured (matched by id, its current name and source container recorded). A row that was not completed, or was deleted, is kept without its object. An archive whose deletion is queued or running stays listed until it is removed from the store; discovery drops a stale row if the archive was removed before Sage restarted. Deleting a volume, refused while one of its backups is running, deletes its backups too: `delete_volume_archives` removes everything under `backups/applications/<volume id>/` in the configured store with one listing, holding the store so it follows a backup still writing there, then marks the volume's rows deleted; deleting an application does it for each of its volumes, whose rows went by the cascade. Without a store, the archives are left where they are. Retention (`prune_backups`, daily) deletes the store's backups older than `config.RETENTION_DAYS`, then their rows and the store's rows of that age that are not completed or were deleted. The pages list only the configured store's rows that were not deleted, each with its status (`services/backups/payload.py`): another store's are hidden at once and dropped by the next discovery. Only a completed backup can be downloaded or restored.

**Platform backup and restore.** A platform backup (`backup_platform`, `services/manager/platform.py`) holds the configuration only: `Database.snapshot` copies the live database with SQLite's backup API on the `main` lane, empties the history (container and worker events, notifications, tasks) and the Backup rows (they mirror the store) and compacts it; it is encrypted and uploaded at its Backup row's key. Its task records that row as it starts, running (`automatic` for the schedule's, which names its slot in its key and skips it while a backup holds it, by the same rule as a volume's), and settles it as the volume backups do; a user's request has the key `("backup_platform",)`, so one waits at most and one asked during a run is queued after it. Its copies, like a restore's download, are made in the manager's temp folder (`config.TMP_DIR`, `data/tmp`), which the Manager empties at every boot before anything runs, so a copy a killed process left goes at the next start. It holds only `backup:store:<identity>:write:platform`, so it runs alongside other work. A restore (`restore_platform`) is a pseudo restart: it runs in the restoring state above, downloads the backup from the store it was requested for, and `Database.install` (on the `main` lane) first makes the downloaded file the restored state: a fresh `state_generation` (a backup without that column gets one from its migration step), the configured S3 settings, read before the download, over the backup's, and the history and the Backup rows emptied. It then takes a safety copy of the live database, copies the backup in, which SQLite commits whole or not at all, and migrates it as at boot (an older backup is brought up to the models by its steps). A process killed after the copy therefore boots into a complete restore, with the safety copy left beside the database until the daily cleanup removes it past `RETENTION_DAYS`; any failure copies the safety copy back, and the safety copy is removed either way. Then the settings are loaded, their consumers installed, and the memory of the old configuration cleared as a fresh process starts (held records, worker setups and applied certificates, Domain facts, the Manager's bookkeeping); observations of hosts stay, being facts about the machines. Once the restoring state ends, `request_startup` asks for what runs when Sage starts: the workers' observation, whose setups follow by their stamps, and their paths; the containers' observation, which stops the containers whose records predate the restore; certificate renewal; the Domain pass and its discovery; backup discovery; the settings checks; the release check.

**Release, summary and history retention.** `Releases` (`services/releases.py`) holds the newest release as GitHub last answered and its version, the running one until a fetch finds another; `request_release_check` queues its refresh, quietly from the 4-hour schedule and at startup and visibly from the Upgrade page; a request finding one queued or running joins it. The summary (`get_system_summary`, `services/manager/summary.py`) counts the workers, containers and Domains by their states from the read models the pages use, and adds the last 24 hours' deploys (an interrupted one failed), backups and error and warning notices; the home page reads it, and the daily message (`send_summary_notification`) sends it to the notification channels without a notice of its own, as an error when a notice was or a container or Domain is in error or a worker offline, and as a warning when a notice was or a worker is otherwise not online. The daily cleanup (`request_cleanup`) queues each part as a quiet task of its own: the metrics and logs past their retention, the history (`purge_history`: container and worker events, notifications, tasks) and an interrupted restore's safety copies older than `RETENTION_DAYS` and the copies a boot took before migrating older than `MIGRATION_COPY_RETENTION_DAYS` (`Database.remove_safety_copies`), each worker's temp folder (`cleanup_worker_tmp`, holding the worker, once every `sage-run-*` unit there is stopped), and the store's backup retention.

**Notices.** `Notifications().notify(message, type, link)` (`services/notification.py`) logs a notice at its level, records it as a Notification row, pushes it on the `notifications` feed and sends it to the channels on their pool; `link` is the path of a page of the UI, recorded as the manager's full address so a channel's message links to it too. A notice names what the UI shows: a container as "<project> / <application> on <worker>" with its application's page (`container_notice`), a volume by its name, a Domain by its host, a worker by its hostname and a backup by when it was taken (`taken_at`), never by a key or an id. Notices are sent for a container's deploy, stop, delete, backup and restore and their failures; for what Sage did by itself (an interrupted operation settled, a container reset, an orphan removed, a worker's stack started, a certificate issued); for failed maintenance (certificate renewal and copies, Domain applies and the Domain pass, discovery, backup deletion and retention, a worker's setup, the platform backup and restore); for a worker added, removed (with what is left to remove by hand) or rebooted, and the failure of each; and for a worker going offline from an observed status and being reachable again. The daily summary goes to the channels without one.

**Orphans.** What this Sage left on a worker for a container that has no row there (a force-deleted container on a worker that came back, a row a platform restore does not have, a removal cut off) is an orphan: a placement directory or record in the listing, unless its record is another Sage's (worker setup refuses a worker another Sage claims, so a bare directory is this Sage's), or a runtime `sage-<id>` in the worker's newest report labelled as this Sage's. Placements are named by container id and an id is never reused, so a new container never meets an orphan's directory. `cleanup_orphan` (visible, under the orphan's own scope `worker:<host>:container:<id>`) re-checks that the row is still absent and that neither the record nor the runtime is another Sage's, then, while its record or runtime is left, stops whatever the placement's units left running, runs `down --volumes --rmi local --remove-orphans` by project name and checks, and removes the placement, volume data included, with no wait for old work. When nothing of it is left, as when the worker's newest report was gathered before the container's Delete ended, it does nothing and sends no notice. An orphan has no routes, its domains having gone with its row.

**Worker states.** Whether a worker's SSH server answers is held in memory by `Tailscale` (`observe_workers`), checked the way commands reach it (`Tailscale.reachable`: its banner through `tailscale nc`): reachable at the first answer, unreachable after two misses in a row or when the tailnet does not list it (one not seen yet stays unobserved until then), and unknown, with what was found before kept and no miss counted, while the manager's own node is cut off from the tailnet: no worker answered and the node is not connected to the coordination server (its own `Online` flag). One worker's answer shows the manager is in the tailnet, so while the coordination server can't be reached the others' misses count as their own. An observation that fails (a `tailscale status` that times out, say) changes nothing and fails its task; two in a row count as the manager being cut off, until one succeeds. Neither a peer's `Online` flag nor `tailscale ping` is used for a worker: the flag is the coordination server's view and can lag by many minutes in both directions, and a disco ping gives a false offline while a path is cold. How a worker answers (`connectivity`, `services/workers/decisions.py`) adds its tunnel's health from the minutely tunnel listing (`Cloudflare.tunnel`; `healthy` or `degraded` is connected, `down` or `inactive` is not, and none is not known): it is offline when neither its SSH server nor its tunnel answers (the manager cut off counting as no answer), or when its SSH server does not answer and its tunnel is not known; it answers only through its tunnel when its SSH server does not answer and its tunnel is connected; and it is unknown while the manager is cut off and its tunnel is not known to be down. A worker whose SSH server stops answering loses its setup outcome, so it is set up again when it returns. Readiness needs a current report (`REPORT_STALE_SECONDS`) with its stack running and a positive Traefik check; a worker that has not reported is checking for `REPORT_STARTUP_GRACE_SECONDS` after the manager starts and not ready after it, and the grace never makes it ready. A container's runtime is unreachable while its worker's SSH server is (`services/containers/state.py`). An observed change between offline, not ready and online, from the last of them the worker was observed in (whatever it was checking in between; none yet after the manager starts or the worker is added), is recorded once as a worker event: connectivity when one side is offline, readiness otherwise.

**Adding, removing and rebooting a worker.** Workers are added by hand. The request (`request_add_worker`) takes the machine the tailnet lists (`Tailscale.find_peer` resolves a hostname or Tailscale IP; one it does not list is refused, and so is the manager's own name), named by its hostname in lowercase (`tailscale nc` resolves a name in any case) and its subdomain, one DNS label and unique, which its internal names are under (`<name>.<subdomain>.int.<domain>`); the command writes the row (`services/workers/commands.py`), and the add task, holding `worker:<host>`, looks at the worker (`Tailscale.observe_worker`) and runs its first convergence inline. A worker whose first setup fails, or whose SSH server does not answer, is kept: it shows not ready or offline and is set up again like any other, and the add's failure stays in its history. What an earlier worker of that hostname left needs nothing more: the convergence reuses its tunnel and rewrites its record, a stale infra stamp is applied again, its container placements are orphans the container cleanup removes, and another Sage's owner stamp is refused. A new subdomain (`set_worker_subdomain`, then `worker_subdomain_changed`) converges the worker, after a convergence already running (REPLACE, since that one read the old subdomain), which moves its record, applies its internal and TCP Domains again and renews its certificate. Removal (`request_remove_worker`) is refused while the worker has containers (`removal_refusal`); otherwise its command marks the row (`Worker.removing`, `mark_removal`) before the task is queued, so the removal survives a restart. A marked worker is not workable (`workable`), so nothing else acts on it: observation neither sets it up nor repairs it, its setup returns at once, discovery leaves it out and deletes its record, renewal leaves its names out and retires its certificate, and placing a container on it, changing its subdomain or rebooting it is refused. The task, under `worker:<host>`, runs `docker compose down --remove-orphans`, disables and deletes the firewall's unit (which removes its table), removes Sage's home on it, clears the applications slice's cap (`systemctl revert`) and turns Tailscale's source NAT back on when the worker answers and its owner stamp is this instance's, deletes its DNS records (by their comment, `sage-worker-<hostname>`) and its tunnel (`sage-<domain>-<hostname>`), and only then deletes the row and has the sources forget it. A Cloudflare failure keeps the row marked and fails the task, with an error notice and a `failed` event for the first of a run of failures only. Observation asks again for the removal of every marked worker (DEDUP, so one queued or running absorbs it) once its SSH server's answer is known, never on an answer not known yet, and `WORKER_SETUP_RETRY_SECONDS` after its last failure (`removal_failures`, dropped when the row goes): a removal cut off by a restart, a platform restore of a backup taken during one, or one Cloudflare failed resumes by itself. A worker that does not answer, or whose stack can't be stopped, is removed from Sage all the same, and the VM has to be cleaned up by hand. A reboot (`request_reboot`, `worker:<host>`) is refused unless the worker answers and is set up; it reads `/proc/sys/kernel/random/boot_id`, sends the reboot once and every `WORKER_REBOOT_POLL_SECONDS` reads the boot id again: on a new one it converges the worker inline, and it is verified once the worker is ready on a report that arrived after the new boot was seen. Not verified within `WORKER_REBOOT_LIMIT_SECONDS`, it fails with how far it got (still the old boot, not ready, or unknown); a later return is ordinary observation. The task holds the worker while it waits, so a manager shutdown during a reboot waits for it. Each step is a worker event (add, remove, reboot: admitted, then succeeded or verified, failed or rejected).

**Worker status.** In this order: `removing` while its row is marked for removal; `adding` or `rebooting` while that worker task is queued or running; `offline` when it answers neither way (`unreachable`, or `ssh_unreachable` when its tunnel is not known); `not ready` (`tailnet_unreachable`) when it answers only through its tunnel; `checking` while the manager is cut off from the tailnet and its tunnel is not known to be down, or the worker is not observed or not set up since the manager started; `not ready` when another Sage owns it, its setup failed, it is not reporting, part of its stack is down or Traefik does not answer (the reason says which); otherwise `online`, the only status where it is ready (unknown while checking). Its `path` is how the last `tailscale ping` reached it (`direct`, or `relay <region>` for a DERP relay), refreshed every 60 s for the reachable workers (`refresh_worker_paths`).

Worker convergence (`converge_worker`, `services/manager/workers.py`) holds the worker's own scope `worker:<host>`, so it waits for that worker's container tasks and holds them back while it rewrites and restarts the stack; other workers' work goes on. `observe_workers` asks one pure decision per worker what to do (`correction` in `services/workers/decisions.py`: its removal, convergence or stack repair), and asks for convergence for each reachable worker not set up since the manager started or since it came back, whose address differs from the one its last setup applied, or whose last setup failed or was refused at least `WORKER_SETUP_RETRY_SECONDS` ago (the Manager keeps when, `setup_failures`). It reads the worker's stamps, refuses another Sage's worker (setup outcome `refused`, shown as not ready, recorded once as an ownership event), claims an unclaimed one, makes the worker's tunnel and its `*.<subdomain>.int.<domain>` record, creates the edge network (`sage_edge`) if it is missing and reads its subnets (`edge_network_command`, `edge_subnets`), and, when the infra stamp differs from `infra_fingerprint` or on force, writes the stack's files (`render_infrastructure`), removes every entry of `traefik/dynamic/` and `traefik/certs/` in none of the forms this version writes there (`stray_traefik_files`: the stack's `config.yml`, the certificates' `certs.yml` and `managed/`, the Domains' `domain-<id>.yml` and the discovery files), so an upgrade, which changes the stamp, clears what an older version left, runs `compose up --wait`, restarts Traefik, Vector and Telegraf and writes the stamp last; otherwise it starts what is stopped, as stack repair does. Either way it then caps the applications' systemd slice (`config.APPLICATIONS_SLICE`, `sage-apps.slice`) at the worker's memory (`MemTotal`) less `WORKER_MEMORY_RESERVE_MB` (512), which the host and the stack keep (`systemctl set-property … MemoryMax=`, applied at once and kept across reboots). Every application container runs in that slice (`cgroup_parent` in its Compose file, from its next Deploy), so applications that together run out of memory have one of theirs killed inside it, never the host or the stack. The cap is set again at every setup, so a worker resized while offline gets its new one when it comes back. Builds run outside the slice. Every setup also turns off Tailscale's source NAT of what it forwards (`tailscale set --snat-subnet-routes=false`, kept across reboots): Docker forwards Traefik's published ports from `tailscale0` to its container, which Tailscale would masquerade as the bridge's address, so Traefik sees the tailnet client's address instead. Every setup then loads the firewall of the applications' networks ([Application Networks](architecture.md#application-networks)): it reads the resolvers Docker records for a container with no DNS settings of its own (`cloudflared`'s `resolv.conf`, `dns_exceptions`), renders the table and its boot unit (`render_firewall`), installs them when the firewall stamp differs from `firewall_fingerprint` or on force (the unit into `/etc/systemd/system`, enabled, with the stamp written after), and restarts the unit, which loads the table whole, so a table deleted by hand comes back; a table that can't be loaded, or a `resolv.conf` with no resolvers recorded, fails the setup. It records the setup outcome and the address applied (`Workers`), and an applied or failed infrastructure as a worker event. Force (`request_convergence(host, force=True)`, its own visible key) applies whatever the stamp says and deletes no stamp. Stack repair (`repair_worker_stack`) starts what is stopped of a set-up worker that is not ready because part of its stack is down, Traefik does not answer, or it has been silent for `WORKER_STACK_SILENCE_SECONDS`, at most once per `WORKER_STACK_REPAIR_COOLDOWN_SECONDS` (`stack_repairs`), and only while the worker is still reachable and set up when it runs; it holds the stack's own scope `worker:<host>:stack`, so a deploy does not delay it while convergence and reboot exclude it. Before starting it, stack repair creates the edge network if it is missing (removed by hand after the stack's containers), so the stack can start, and then requests the worker's convergence, which writes the new subnet into Traefik's trust. Starting what is stopped recreates the stack's services that are not running (`compose ps --services --status running`, then `compose up -d --force-recreate` of the others) and leaves those that run alone. Docker does not retry a container whose start failed, which is what happens to Traefik when a worker boots before its Tailscale address exists, and a container whose process was killed while Docker restarted it (a worker out of memory) can be left with a task containerd won't create again (`mkdir …: file exists`), so it can only be replaced. Traefik's attachments to the applications' networks and the names on them are worked out by `_attach_traefik` and written in two phases. The check, `sync_traefik_networks`, holds the stack's scope `worker:<host>:stack` (REPLACE on `("sync_traefik_networks", <host>)`, quiet). It lists the networks labelled `sage.container` with their subnets and members (`parse_networks`), records them in `Workers`, and reads the worker's Container rows and the Domains that allow callers (`called_names`). From those it works out where Traefik joins the network of a row it is not on, with the names that application may call as aliases (`caller_aliases`, `routed`: a name on this worker, or on one whose address is known), where it joins again because its aliases differ (`parse_aliases`, `alias_changes`: Docker changes aliases only by disconnecting), and which networks of containers gone only Traefik is on (`traefik_network_changes`). It removes those itself and requests the change, `attach_traefik_networks`, for the containers whose networks it would join. The change holds the stack and each of those containers' scopes (REPLACE on `("attach_traefik_networks", <host>)`, quiet), lists again at its start, changes only the networks it holds, and requests the check again when changes are due on other containers. A container's `compose down` removes its network when nothing is on it, and fails when Traefik joins between Compose's look and its removal, so a join holds the container's scope; the check, holding none, waits for no container's work. A network that went meanwhile is not a failure. A successful Deploy, a Delete and an orphan's cleanup request the check on their worker as they end, and stack repair once the stack runs, since recreating Traefik drops its attachments; a Domain's create, edit or delete, a Delete of a container with domains, a worker's subdomain change, a setup at a new address and each Domain pass request it on every worker reachable and set up. Setup changes every network inline once the stack runs, holding the whole worker. None of them runs a network command of its own. A Compose project's `down` leaves its network while Traefik is on it, so a Stop or a Deploy keeps the attachment, and the network goes with its container's row. The manager issues required certificates in-process (`Certs`, via ACME DNS-01), sequentially within the global operation; Traefik watches its dynamic configuration and reloads certificate changes without a restart.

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

The route follows the container's `routable` when the apply runs (`route_goal`): present while it can be routed to,
absent once it cannot, and left as it is while that is not known, so missing observations
never remove a working route. A container is routable when its record and runtime make it active, whatever operation
runs on it: an operation records that it began before it stops the container; every one of its files follows it. A
file is written or removed only on a worker whose SSH server answers and whose setup succeeded since the Manager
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

Routing is applied before DNS. Each Domain owns the exact comment `sage-domain-<id>`: a public name points at its
worker's tunnel (`<tunnel id>.cfargotunnel.com`), and a stopped container keeps it to avoid negative caching.
Internal and TCP Domains have no record under their comment. Grouped DNS sync removes obsolete names and
corrects the requested fields, including proxy mode. Worker wildcard records belong to worker setup.

`Domains` holds, by Domain id, the outcome of the last apply for the fingerprint it applied (succeeded, or failed with
its phase, `route` or `dns`, and error), what was last seen of its file on each worker it was looked for on, and
whether its DNS conformed for a fingerprint; an apply records what it did to each. An apply succeeds only when it
applied every file too: one that left a file because a worker could not be written to, its container's state was not
known or a remote file's address wasn't, records no outcome. `decide_domain` turns these, the container's
`routable`, each of its workers' readiness and the queue into `syncing`, `pending` (with why), `synced` or `error`: it
conforms when every file carries the fingerprint expected on its worker (`worker_fingerprints`) and its DNS conforms,
and a file whose expected fingerprint isn't known yet counts as not known, never as drifted. The configuration's
fingerprint covers the rendered inputs, the container and worker the route goes to, the applications it allows with
where their containers run, and the routing templates, not whether the container runs; renaming its application does
not change it. The fingerprint a file carries is the configuration's on the Domain's own worker with no callers there;
elsewhere it also covers the callers' subnets on that worker and, on a caller's worker, the Domain's worker's address,
so a caller redeployed onto a new subnet shows the Domain drifted until it is applied. A change to what a Domain allows
shows it syncing like any edit, and a failure to write a caller's file is the Domain's apply failure. A Deploy, a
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

Domain edits, the end of a container's Deploy or Stop (or the failure of either), a container becoming routable or
no longer routable at the minutely observation (a change between unknown and known requests nothing), worker
subdomain changes (its internal and TCP Domains) and a worker's
resync (the Domains routed to it) request the affected Domains' applies. Container creation has no domains to apply.

`reconcile_domains` is the pass over every Domain's artifacts: it sees what they are, removes those left behind and
requests the applies they call for. It is quiet, holds `domain`, so no apply runs while it looks and nothing it records
can cross an apply's write, and uses the `main` lane. Requests coalesce with `REPLACE` on `("reconcile_domains",)`: one
that arrives while a pass runs gets a pass of its own after it. It runs every five minutes and at startup, at the end
of each worker setup, so a returning worker's routes are seen and applied again at once, and after a change that
leaves a route behind: a container deletion that took Domains with it, and Domain edits and deletes.

It lists in parallel, on each worker whose SSH server answers and whose setup succeeded, the Domains' files (the first
line of each, `routes_command`) and the applications' networks (`networks_command`), in one command with a 30-second
timeout; every record of the zone and the account's tunnels (two Cloudflare calls); and only then reads the Domain
rows, so a Domain created meanwhile is never taken for one gone. It records each listed worker's networks in `Workers`.
On each listed worker it removes, in one command, the files whose Domain is gone or has no file there (neither its own
worker nor one with a container of an application it allows); a file whose Domain has one on that worker stays whatever
its container's state, since whether it is there is its apply's. It deletes the records under each `sage-domain-<id>`
comment whose Domain is gone. Only exact `domain-<id>.yml` files and `sage-domain-<id>` comments carry Domain
ownership; infrastructure, certificate and discovery files and other records are left alone. No old-worker list,
tombstone or cleanup column is stored: a worker that was out keeps its old routes until it is set up again, which
removes them first.

It then records what it saw in `Domains`: each Domain's file on each of its workers (present with the fingerprint its
header names, absent, or unreachable when that worker was not listed) and, when the zone and the tunnels were both listed,
whether its records are exactly those its configuration gives (names, CNAME, target and proxy mode). A listing that
fails is unknown, never an empty inventory. It drops what `Domains` held of Domains gone and requests the apply of each
Domain in error, drifted, or not applied; one pending because its container's state is not known or a worker is not ready waits.
It also requests `sync_traefik_networks` on every worker reachable and set up, which retries Traefik's attachments and
aliases every five minutes. A failed
listing, removal or DNS deletion fails the pass after the rest of it ran, without changing a Domain's own results.

A worker's setup, holding `worker:<host>`, lists the worker's Domain files right after claiming it and removes those
of Domains gone or with no file there before its stack starts: by binding only, so a container whose state is not
known loses nothing.

Discovery lists every Domain with a service and a full name, its pool with it, whatever the state of its worker or
container: each name has a Boolean availability parameter, `;online` for true and
`;online=?0` for false (`discovery_services` in `services/domains/discovery.py`). A name is online only while its
Domain is synced for its current configuration, its container can be routed to and its worker is ready, as the
Domain's state decides them when a worker's files are written, and offline once one of those is known not to hold:
its container not routable, its worker not ready, its Domain in error or drifted. Otherwise it is not known
yet: an apply of its Domain is queued or running, or what its Domain, container or worker is has not been observed
since the Manager started. The names follow the Domain table at every publication, whatever is known of them; only
the availability of a name not known yet waits: it keeps what the worker's file publishes for it (offline where it
publishes none) for `UNKNOWN_HOLD_SECONDS` (two minutes) at most, from when its Domain's apply was queued while one is
under way, else from the Manager's start, and is offline after that. So a restart rewrites nothing, and an edited
name keeps its availability until its apply ends. Discovery neither probes targets nor runs container reconciliation.
All-offline services still have a discovery router.

`publish_discovery(<hostname>)` writes one worker's files. `request_discovery` queues it for every worker reachable
and set up, each quiet with `REPLACE` on `("publish_discovery", <hostname>)` under `worker:<hostname>:discovery`, so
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

`publish_discovery_dns` (quiet, `REPLACE` on `("publish_discovery_dns",)`, under `discovery`), queued with every
request, makes the shared records from one list of the zone: `discovery.int.<domain>` an A record (DNS-only) to each
worker reachable and set up, ready or not, under `sage-discovery-<hostname>`; and `discovery.<domain>` a proxied CNAME
to the platform's tunnel under `sage-tunnel`, which every worker's platform connector serves. Whether a worker has its
record is `discovery_member` (`services/workers/decisions.py`): the record of a worker known to be out (its SSH server
unreachable, its setup failed or refused) or removed is deleted. That of one not known yet is left as it is: while the
Manager is cut off from the tailnet, and otherwise (not observed, or not set up since the Manager started) for
`UNKNOWN_HOLD_SECONDS` after the Manager started, after which it is out. So a restart deletes none.

Discovery is requested at the end of every Domain apply, failed ones included, and of every Domain pass, which every
five minutes also repairs it; when whether a container with a service's Domain can be routed to changes, its becoming
known included (the minutely container observation); and when the ready workers, or the workers reachable and set up
with their addresses, change (each worker observation and report). A worker's setup and a subdomain change reach it
through the pass and the applies they request. Published availability reflects detection and report lag, queue and
worker I/O, and the client's cache lifetime; rapid changes coalesce into the latest state.

**Revision stamps make stale worker state detectable.** Every worker carries
`{worker_home}/revisions/` — one hash stamp per artifact class, written by
whatever applied the artifact, and deliberately **outside** `traefik/dynamic/`
(which Traefik watches). Expected hashes are computed from current configuration on demand. The stamps:
`infra` — `infra_fingerprint` of the stack's inputs and templates, written
as the **final step** of `converge_worker` so it is a commit marker (an interrupted
setup leaves the old stamp and gets retried); `certs` — a JSON map of independent `worker` and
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

`distribute_certificates(<hostname>)` copies a worker's own and the shared discovery certificate to it: quiet with
`REPLACE` on `("distribute_certificates", <hostname>)` (forced, visible, on its own key with `"force"`), under
`certificate:worker:<hostname>`, so renewal, holding `certificate`, never has a chain replaced under a copy, and
`worker:<hostname>:tls`, so the worker's setup, reboot or removal excludes it while other workers' copies go on. It
checks again that the worker is there, reachable and set up. A worker uses
`traefik/certs/managed/{worker|discovery}-<hash>.{pem|key}` (keys `0600`) and a stock `tls.certificates` list in
`traefik/dynamic/certs.yml`; only valid material is published. Complete pairs precede the list; unwanted managed files
are removed and proofs written last. The actual file set and the list's digest are checked as well as the proofs, so
a missing or unwanted file is repaired under a matching stamp; forced, everything is written again. Certificate-template changes belong to these proofs, rather than the infrastructure stamp.
Valid material remains published through failed routine renewal. Offline edited workers converge when they return;
offline removed VMs still require manual decommissioning. Shared discovery remains an explicit shared key.

Artifact fingerprints fold in their **template files themselves**, since templates ship inside the image and a changed template must reach the workers without another input changing. A worker's infra stamp holds `infra_fingerprint` (`services/workers/rendering.py`): its address, the manager's, the domain, the platform's and the worker's tunnels, the version, the report interval, the edge network's subnets and the stack's templates, so a recreated edge network is applied at the next setup; `render_infrastructure` writes the files from the same inputs, the Compose file as it is (its `${...}` are Compose's own, read from the `.env` beside it). Domain routing has its own digest (`ROUTING_DIGEST` in `services/domains/config.py`), as have discovery (`TEMPLATES_DIGEST` in `services/domains/discovery.py`) and certificates (`TEMPLATE_DIGEST` in `services/certs.py`), each computed once at import. Templates pushed unconditionally, such as the revision writer and the per-application compose/backup/restore scripts, need no digest. A container's deployment is its record's `applied.deployment_id`, which its runtime carries as the `sage.deployment` label with the instance, generation and container ids; the status decision compares them, so a runtime of another deployment or authority is an error, not active.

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
serves defined keys. A Save (`PUT /settings/{section}`) puts the fields sent over the saved values,
checks them locally (`validate_section`: only the section's fields, text or nothing in each, S3's all or none), saves
them (`Settings().set`) and hands on to `settings_saved`, which installs the consumer from the saved snapshot, asks a
saved store for its backup discovery and queues a visible check.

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
- worker application backup and restore scripts
