# Scheduler and data writes

This is the reference for **what starts work, which work can overlap, and which state it changes**.
The diagrams show the main flows; the tables list every queued operation and the writers outside the queue.
Names in code font are searchable function, task or model names.

- [Execution flow](#execution-flow)
- [Resources and scopes](#resources-and-scopes)
- [Admission](#admission)
- [Scheduler timetable](#scheduler-timetable)
- [Task catalog](#task-catalog)
- [Follow-up flows](#follow-up-flows)
- [Synchronous routes](#synchronous-routes)
- [Startup and other writers](#startup-and-other-writers)
- [Model writer index](#model-writer-index)
- [Consistency boundaries](#consistency-boundaries)

## Execution flow

**Scopes protect queued task bodies. Direct route writes do not acquire queue scopes.** A task's executor
chooses its pool for blocking work; it does not determine which other tasks are excluded.

```mermaid
%%{init: {"themeVariables": {"lineColor": "#ef4444"}, "themeCSS": ".marker { overflow: visible; } .arrowMarkerPath { stroke-width: 2px !important; } .edge-pattern-dotted { stroke-dasharray: 8 6 !important; }"}}%%
flowchart TB
    clock["APScheduler<br/>cron, intervals and startup triggers"]
    route["HTTP action<br/>or worker report event"]
    direct["Direct CRUD / request helper<br/>model write without queue scope"]
    queue["Manager.add_task<br/>admit, deduplicate or replace"]
    tick["Dispatcher every second<br/>queue state permits work?<br/>no conflict with running<br/>or earlier queued work?"]
    task["Run operation<br/>hold scopes until body ends<br/>bind task_id and executor"]
    main[("Main SQLite model")]
    effects["Other state<br/>worker files, Docker, Cloudflare, S3<br/>certificates, shards and memory"]

    clock --> queue
    route -->|"route CRUD / Domain request"| direct --> main
    route --> queue
    direct -.->|"follow-up work"| queue
    queue --> tick --> task
    task -->|"operation and shared-hook writes"| main
    task --> effects
    task -.->|"separately scoped follow-ups"| queue
    linkStyle default stroke:#ef4444,stroke-width:3px
```

The scheduler's container and backup triggers read rows to select work; the dispatcher itself enqueues nothing.
A worker's report tells the pages of what it changed, and a change of the ready workers requests discovery.
[Startup, ingestion and service threads](#startup-and-other-writers) have additional write paths, including Vector's
direct writes to log shards.

Task completion, failure and pending-task cancellation can create a `Task` row. **Quiet tasks record only
failure** and retain task-log lines only on failure. `Notifications.notify` writes a `Notification` immediately in
its caller, then hands webhook delivery to a separate pool. An error or warning the same as one written within
`NOTIFICATION_REPEAT_WINDOW_SECONDS` (15 minutes; the same type, text and key, the key naming the operation and its
subject's ids) is only logged: no row, no push, no webhook, unless a success of its key was written after that one.
Those shared effects are additional to the operation-specific writes below; ordinary log statements do not create
notifications.

Sources: [scheduler](../app/scheduler.py), [queue engine](../app/utils/queue.py),
[history writer](../app/services/history.py), [notification writer](../app/services/notification.py),
[pools](../app/utils/executor.py).

## Resources and scopes

What Sage holds falls into seven kinds, each with one place and one meaning:

| Kind | Where | What it is for |
| --- | --- | --- |
| Configuration | `data.db`: Project, Application, Volume, File, Container, Domain, DomainCaller, Worker (hostname, subdomain, builds), Setting, Instance | What the user asked Sage to run; written by the routes' commands, read by every task at its start |
| Accepted intent | `data.db`: `Container.intent` with `Container.intent_params`, `Worker.removing` | A request accepted before it reaches its target, kept across a restart (the queue is memory) and resumed until its outcome: a container's from its task's start, with what its resume needs (a Deploy's build), a worker's removal from its request |
| Catalog | `data.db`: Backup, Build | The store's archives as Sage knows them, and each backup asked for or taken with its outcome; backup discovery reconciles it with the store, and a row an earlier run left running is settled from the store, never resumed. The images each build worker's registry holds as Sage knows them (succeeded Build rows), and each build with its outcome; a succeeded row is deleted when its image is gone (build discovery when its registry says for certain the image is gone, the registry cleanup after deleting it) or its registry goes with it (builds turned off on its worker, the worker's deletion), and can outlive its image until the next build discovery (a push of the same inputs moves their tag, and the collection removes the image left untagged), a row that ended without an image goes with the history, and a row left running is settled interrupted at startup and after a platform restore, never resumed |
| Target records | On the target: a container's `record.json`, a worker's stamps under `revisions/`, the proof lines in Sage's worker files, the comments on Sage's DNS records, the tunnels' names | Who owns it and what was done there: Sage's ownership and authority (a worker's owner stamp, a record's instance and state generation, the owning resource's id in a DNS comment or a tunnel's name), an operation in progress and its baseline, and what was applied from which configuration (the stamps, the proof lines, a record's settled outcome); recovery, drift and orphan cleanup are read from them |
| Observations | Memory, in their owners (below) | Live status, rebuilt after a restart from reports, listings and checks; never authority to start a container |
| Applied artifacts | Workers, Docker, Cloudflare, S3, the manager's certificate store | What Sage writes outside its database from the configuration; each has one scope, and every writer holds it |
| History and telemetry | `data.db`: ContainerEvent, WorkerEvent, Notification, Task; the log, request, task-log and metric shards | Appended as things happen, kept for the retention period, never authority |

### Scopes

A scope names one resource Sage writes: something outside its database, or a result in memory that one kind of task writes (a section's check), whose REPLACE request made while one runs must wait for it. DEDUP joins a running task and REVISE answers busy, so a task under either needs no scope to keep its repeats apart. `:` builds the hierarchy: a scope conflicts with itself, its ancestors and its
descendants, and siblings never conflict. Each scope is built by its resource's package; a task holding a whole root
calls the root's builder with no argument. `<id>` is the resource's id; braces mean all listed scopes are held
together.

| Scope | Built by | The resource it holds | Writers (scopes held) |
| --- | --- | --- | --- |
| `worker:<host>` | `worker_scope` (`services/workers/rendering.py`) | The whole worker: everything below, plus its owner, infra and firewall stamps, the stack's files, the firewall's table and unit, the applications' slice memory limit, Tailscale's SNAT setting, Sage's temp folder there, its images and build cache, a former registry's storage, and its tunnel and `*.<subdomain>.int` record in Cloudflare | `converge_worker`, inline in `add_worker` and `reboot_worker`; `reboot_worker` (the host's reboot, dropping its setup outcome); `remove_worker` (reverting the slice limit and SNAT); `cleanup_worker_tmp`; `prune_worker` |
| `worker:<host>:container:<id>` | `placement_scope` (`services/containers/placement.py`) | A placement: its directory and `record.json`, its runtime and its volumes' copies | `deploy`, `stop`, `delete`, `recover`, `reset`, `reboot_start`, `backup`, `backup_automatic`, `restore`, `cleanup_orphan`; `read_record` reads; `attach_traefik_networks` joins its network |
| `worker:<host>:stack` | `stack_scope` | The stack's runtime: Traefik, Telegraf, Vector, cloudflared, the registry of a worker that runs builds, the `sage_edge` Docker network, and the Docker networks Traefik is on | `repair_worker_stack`; `sync_traefik_networks`; `attach_traefik_networks` {stack, each container whose network it changes}; `clean_registry` {build lock, stack} (stops and starts the registry) |
| `worker:<host>:build` | `build_scope` | The worker's builds: one at a time, their `sage-build-*` units and their run dirs, and what they push to its registry (a client of the registry, never a writer of the stack) | `build`; `discover_builds` (reads the registry, deletes Build rows); `clean_registry` {build lock, stack} (deletes manifests and Build rows) |
| `worker:<host>:routing:<id>` | `route_scope` (`services/domains/config.py`) | A Domain's `domain-<id>.yml` on that worker | `apply_domain`; removed by `reconcile_domains` (holding `domain`) and `converge_worker` (holding `worker:<host>`) |
| `worker:<host>:discovery` | `discovery_files_scope` (`services/domains/discovery.py`) | The worker's `_discovery-*.yml` files | `publish_discovery` |
| `worker:<host>:tls` | `certificate_files_scope` (`services/certs.py`) | The certificate files and `certs.yml` on the worker, and its `certs` stamp | `distribute_certificates` {`certificate:worker:<host>`, `worker:<host>:tls`} |
| `domain` | `domain_scope()` | Every Domain's route files and DNS records together | `reconcile_domains`: removes what no Domain owns |
| `domain:<id>` | `domain_scope(id)` | A Domain's `sage-domain-<id>` DNS records | `apply_domain` {`domain:<id>`, `worker:<host>:routing:<id>` for each of its workers} |
| `discovery` | `discovery_scope()` | Discovery's DNS records: `discovery.int.<domain>` A records (`sage-discovery-<host>`) and the `discovery.<domain>` CNAME (`sage-tunnel`) | `publish_discovery_dns` |
| `cloudflare` | `cloudflare_scope()` (`services/cloudflare.py`) | The platform's tunnel with its ingress, and the manager's `sage-manager` DNS record | `connect_cloudflare`; `setup_domain`, before the queue starts |
| `certificate` | `certificate_scope()` | The manager's certificate store: every certificate's key and chain, the retired leaves, and the ACME challenge records | `renew_certificates` |
| `certificate:worker:<host>` | `certificate_scope(host)` | The manager's material for that worker, as one copy reads it | `distribute_certificates` (reads) |
| `backup` | root scope | Every backup store together | `clear_store` |
| `backup:store:<identity>` | `store_scope` (`services/backups/keys.py`) | Every archive in one store | `discover_backups` (reads), `prune_backups`, `delete_volume_archives` |
| `backup:store:<identity>:write:<part>` | `archive_write_scope` | The new archives and `.meta.json` sidecars one part writes (and archive rollback deletes on sidecar failure): a container's, or the platform's; safe against `archive_scope` while its Backup row stays `running`; a platform backup asked for while one runs in the same store waits for it | `backup`, `backup_automatic` {placement, write}; `backup_platform` |
| `backup:store:<identity>:archive:<key>` | `archive_scope` | One existing archive and its `.meta.json` sidecar, by a digest of the archive's key: a restore reads the archive, a note update writes or deletes its sidecar, and a deletion removes both, one after the other | `restore` {placement, archive} (reads); `update_backup_note`; `delete_archive` |
| `metrics` | `metrics_scope()` (`services/metrics`) | The metric shards | `flush_metrics`, `metrics_cleanup` |
| `settings:<section>` | `settings_scope` (`services/settings.py`) | That section's check result, in memory | `check_<section>` |

A resource under two roots is held on both sides by a writer that changes it: a Domain's route (`domain:<id>` and
`worker:<host>:routing:<id>`) and a worker's certificate files (`certificate:worker:<host>` and `worker:<host>:tls`). A
writer holding a single side only removes. A Domain's apply holds its route's scope under its worker, not its
container's: it does not wait for the container's operations, and the worker's convergence and reboot exclude it.
`sync_traefik_networks` holds only the stack, so a routing change never waits for a container's operation or holds
one back; what it can't change without a container's scope it requests as `attach_traefik_networks`, which holds
those containers too.
A lane's pool size is not a lock: async task bodies overlap while their offloads wait for a thread.

### Writers without a scope

| Writer | What it writes | What keeps it apart instead |
| --- | --- | --- |
| The routes' commands | Configuration, a worker's removal mark, and the deletion mark of a backup not completed, in `data.db` | Its own `IMMEDIATE` transaction; a task re-fetches at its start and a frozen snapshot travels in `inputs` |
| `setup_domain`, at boot | The platform tunnel and the manager's DNS record (`cloudflare`'s), and the manager's certificate | Runs before the queue starts |
| `restore_platform` | All of `data.db` | The queue's own entry: the restore route refuses with 409 while any other main-API change is in flight (`CHANGES`), and once admitted every other request is refused and it starts alone once nothing runs or waits |
| `purge_history` | History rows past retention, and the Build rows that ended without an image (failed, cancelled or interrupted) | Rows no other writer changes: a build's own writes change only its running row, and discovery and the registry cleanup delete only rows with a digest; DEDUP keeps one |
| `observe_workers`, `refresh_worker_paths`, `list_tunnels` | Observations in memory | Their owners' locks; DEDUP keeps one of each |
| `observe_worker`, inline in `add_worker` and `reboot_worker` under `worker:<host>` | One worker's SSH answer and address in `Tailscale`, which `observe_workers` writes too | `Tailscale`'s lock; `observe_workers` writes only the workers it was given, from what its lock holds then, so an answer written meanwhile for another worker stays |
| `reconcile_domains` under `domain`, through `Cloudflare.tunnels` | The tunnels' health and when they were listed in `Cloudflare`, which `list_tunnels` writes too | `Cloudflare`'s lock; a listing that started earlier and ends later replaces a newer one for at most a listing's length, accepted lag the next minute's `list_tunnels` corrects |
| `apply_domain` under `domain:<id>` and its routes, `reconcile_domains` under `domain`, `_attach_traefik` from `converge_worker` under `worker:<host>` and from `sync_traefik_networks` and `attach_traefik_networks` under `worker:<host>:stack` | A worker's application networks and their subnets in `Workers` (`record_networks`) | `Workers`' lock; each listing carries when it started, and an older one than the listing held is dropped |
| `observe_workers` | A worker's setup outcome in `Workers`, dropped when its SSH server stops answering (`Workers.ssh_observed`); `converge_worker` and `reboot_worker` write it under `worker:<host>` | `Workers`' lock; a drop that crosses a setup only causes another setup |
| `repair_worker_stack` under `worker:<host>:stack`, `converge_worker` under `worker:<host>` | A worker's observed `sage_edge` subnets in `Workers` (`record_edge_subnets`) | `Workers`' lock; `worker:<host>` excludes `worker:<host>:stack` |
| `observe_workers`, any command run on a worker without its scope (`list_records`, `reconcile_domains`), `reconcile_domains` through `Workers.record_networks`, and `flush_metrics` | What `remove_worker` has the sources forget, put back by a write that crossed it: the worker's SSH answer, address and pooled connection in `Tailscale`, its networks in `Workers`, its newest minute in `Metrics` | Nothing reads a worker without a row; the next `observe_workers` reads the rows again and keeps only those workers in `Tailscale`, `Workers`, `WorkerReports`, `Metrics` and the Manager's own per-worker entries |
| `observe_containers` | A container's accepted intent, cleared when asking for its request again is refused; the request it asks again writes it as its task starts | `settle_intent`'s `IMMEDIATE` transaction, which clears it only while it is still that intent |
| Report intake (Telegraf) | Reports and metric peaks in memory; through the containers' state Fact it checks, a container's `health` ContainerEvent and its Notification | `WorkerReports`' lock; the Fact's lock, the rows appended by inserts of their own that no other writer changes, and the route's check for a restore after its last await |
| The manager's metric sampler (`metrics-sampler` thread) | The manager's minute peaks in memory | `Metrics`' lock, under which `flush_metrics` drains them |
| A volume backup's `backup.sh` whose unit could not be stopped after its connection was lost (`CommandError.running`), or a cancelled `backup`'s in-flight `write_backup_metadata` (`put_object` / `delete_object`) on `LANES["main"]` | One archive in the store uploaded through its presigned link, or that backup's `.meta.json` sidecar (or archive rollback delete), after its task has released its scopes | Nothing but the link's validity, `WORKER_LINK_SECONDS` (1200 s), or `boto3`'s timeout: a store-wide deletion (`clear_store`, `delete_volume_archives`) that runs meanwhile can leave that archive or orphan sidecar behind, while its unique key and non-succeeded row keep it off every live backup; discovery ignores orphan sidecars and lists a completed archive while its volume is configured, and `prune_backups` or clearing again removes it |
| A placement unit its cancel couldn't stop: its task cancelled a second time while stopping it, or cancelled while the command started | That placement's runtime and files, or an image tagged by its task (a Deploy's build), after its task has released its scope | Every placement-scoped writer stops its leftover units and marked volume commands (`stop_leftovers`) before its record and its first image, runtime, volume or Docker-network step there, so its failure paths run none beside them either, and whole-worker writers whose only placement step is Docker networks (`converge_worker`) stop all leftover placement units (`sage-run-*`; marked volume commands inside containers do not touch networks); a stop it can't confirm fails that writer with none of those steps run |
| A build unit its cancel couldn't stop: its task cancelled a second time while stopping it, cancelled while the command started, or a manager killed past the stop grace | Its `git ls-remote` or its build and push into the worker's registry (an image under its inputs' tag, `<application id>:<sha>-<build hash>`, never a Build row), after its task has released `worker:<host>:build` | Every task holding the build lock (`build`, `discover_builds`, `clean_registry`) or the whole worker (`converge_worker`, `remove_worker`, `cleanup_worker_tmp`, `prune_worker`) stops the worker's leftover `sage-build-*` units before its first step; a stop it can't confirm fails it with none of its steps run. Until then such a unit is bounded by its `timeout` (`BUILD_TIMEOUT_SECONDS` for a build); what it pushes is an image of the commit and inputs its tag names, which no row names: a later build of those inputs, which stopped it first, finds the tag and records that image as its own, and otherwise registry housekeeping removes it |
| A `cleanup_worker_tmp` unit whose stop could not be confirmed (`CommandError.running`) | `WORKER_TMP_DIR` entries not newer than the pre-created timestamp marker | Its timeout is 120 s plus `COMMAND_KILL_AFTER_SECONDS` (5 s). Leftover worker, placement and build units are stopped and verified before the marker is created and the cleanup unit starts, so the cleanup unit stops no units itself. Because the marker is created before the cleanup unit launches, files staged afterward are left alone, and if the marker is already gone the cleanup deletes nothing. |
| A `prune_worker` or `clean_registry` collection unit whose stop could not be confirmed (`CommandError.running`), or a `sage-registry-gc` container left running after its `docker run` client died | The worker's unused images and build cache, or its registry's storage and container, after its task has released its scopes | Its `timeout` cap (`WORKER_PRUNE_TIMEOUT_SECONDS` or `REGISTRY_COLLECT_TIMEOUT_SECONDS`, 600 s, + `COMMAND_KILL_AFTER_SECONDS`). A prune removes only images no container uses, so a Deploy whose freshly pulled image it removes before the apply fails its apply; a collection leaves the registry stopped at worst, which refuses pulls and pushes until it starts again (its `docker start`, or the next stack writer, whose leftover stop stops `sage-worker-*` units and removes any leftover `sage-registry-gc` container by frozen container ID, verified absent, before starting the registry or touching its storage). |
| `test_<section>` | A result row pushed to its page; the S3 Test writes and deletes `<path>/.sage-check-<id>` in the candidate bucket, which can be the configured store's; the notifications Test sends a message to each configured channel | DEDUP, a second request refused; each test uses a fresh marker outside `<path>/backups/`, where every other store writer and backup discovery stay |
| `settings_saved`, from PUT `/settings/{s3,notifications}` | The S3 or Notifications consumer, installed in memory from the saved snapshot | Each consumer keeps the revision it installed and ignores an older one |
| `send_summary_notification` | A message to the channels | DEDUP keeps one |
| `refresh_latest_release` | The latest release, in memory | `Releases`' lock; DEDUP keeps one |
| Vector log intake and `Logs.write_marker` | Application and request log shards | `LOGS_EXECUTOR`, one thread |
| Task-log capture | `logs/tasks.db` | Its drain thread, SQLite's `BEGIN IMMEDIATE` and the trim lock |
| `logs_cleanup` | Every log shard: old lines, orphan application shards, trims | SQLite's `BEGIN IMMEDIATE` and the trim lock; DEDUP keeps one |
| `safety_copies_cleanup` | The `data.db.restore-*` and `data.db.migration-*` copies | Files no running writer touches; DEDUP keeps one |

The platform restore holds no scope: it is the queue's own entry and starts once nothing runs or waits.

## Admission

| Admission | Effect on an operation with the same **key** (by default its name, subject ids and intent; a container's Deploys share `("lifecycle", <container id>)`, a manual backup of its volumes `("maintenance", <container id>, "backup", <volume ids>)` and a restore into one `("maintenance", <container id>, "restore", <volume id>)`), whatever its scopes |
| --- | --- |
| `DEDUP` | A pending task with the key, else a running one, does the request (`existing`, with its id); otherwise enqueue. Default. |
| `REPLACE` | Supersede the pending tasks with the key, even on other scopes; keep a running one and enqueue the new one (it waits behind the running one only when their scopes conflict). |
| `REVISE` | `busy` (with the running task's id) while a task with the key runs; otherwise supersede the pending ones and enqueue. |
| `QUEUE` | Keep every request. |

Pending tasks can be cancelled by key or by a scope and the scopes below it, optionally narrowed by name (`cancel_tasks`; a key or a scope is required), and one task, pending or a running coroutine, by its id (`cancel_task`). A request can also be refused by tasks it names (`refused_by`), and supersede the pending tasks and cancel the running ones it names (`cancels`) as it is admitted, each named by task name and the start of its key: a container's Stop and Delete each remove its queued requests and cancel its running ones that they outrank, leaving a task shared with other containers (Traefik's attachment), and refuse its other requests while queued or running (a Delete refuses a Stop, a forced Delete a Delete).

Requests added together can name an earlier one of them accepted as a new task as the one they wait for (`after`): such a task doesn't start while that one is pending or running and holds back nothing meanwhile, and once that one left the queue, whatever its outcome, it waits at its own place like any pending task; cancelling that one cancels none of those waiting for it. A Git application's Deploys wait for its build this way.

A request joining or replacing a quiet task leaves it quiet. Conflicting scopes defer admitted work; they do not reject it. A pending task holds back the later tasks it
conflicts with: among conflicting tasks the one queued first starts first, and tasks that do not conflict start together. Paused queues admit work but start nothing; restoring starts the tasks queued
before the restore, then the restore once nothing runs or waits; stopping cancels pending/new work and drains running tasks. The main API refuses mutations while
the queue is not running, except pause/resume. The separate ingestion API keeps accepting pushes.
See [queue semantics](backend.md#operation-queue) and [pause/restore/stop](backend.md#pause-and-stop).

## Scheduler timetable

Times below are **the manager process's scheduler timezone**: `AsyncIOScheduler` has no explicit timezone
override. Volume schedules are matched against naive UTC from `utcnow()`. They agree when the manager uses UTC.
Cron rows fire at wall-clock boundaries; interval rows run relative to scheduler start. These are enqueue
times, not execution deadlines. APScheduler coalesces missed fires, permits one instance per trigger, and
uses a 30-second misfire grace period.

| Trigger | Cadence | Also once at scheduler startup? | Work selected |
| --- | --- | --- | --- |
| `dispatch_tick` | Interval 1 s | No | Start eligible queued operations; no task of its own |
| `observe_workers` | Interval 30 s | Yes | `observe_workers` |
| `refresh_worker_paths` | Interval 60 s | Yes | `refresh_worker_paths` |
| `list_tunnels` | Cron `* * * * *` | Yes | `list_tunnels` |
| `connect_cloudflare` | Every 2 min, `*/2 * * * *` | No | `request_cloudflare_connection`: a quiet `connect_cloudflare` |
| `observe_containers` | Every minute, `* * * * *` | Yes | `observe_containers` |
| `list_container_records` | Every 10 minutes, `*/10 * * * *` | No | One `list_records` per worker whose report is current |
| `schedule_application_backups` | Every minute, `* * * * *` | No | One `backup_automatic` per due volume and container of its application; nothing without a store or while the queue is not running |
| `flush_metrics` | Every minute, `* * * * *` | No | `request_metrics_flush`: `flush_metrics` |
| `reconcile_domains` | Every 5 min, `*/5 * * * *` | Yes | `reconcile_domains` |
| `check_settings` | Every 5 min, `*/5 * * * *` | Yes | `request_settings_checks`: a `check_<section>` for each configured section, on its own key |
| `refresh_latest_release` | Every 4 h, `0 */4 * * *` | Yes | `request_release_check`: `refresh_latest_release` |
| `backup_database` | 00:00 and 12:00, `0 */12 * * *` (`PLATFORM_BACKUP_CRON`) | No | `backup_platform` for the slot, unless a backup holds it; nothing without a store or while the queue is not running |
| `renew_certificates` | Daily 03:00, `0 3 * * *` | Yes | `renew_certificates` |
| `cleanup` | Daily 04:00, `0 4 * * *` | No | `request_cleanup`: independent tasks, `metrics_cleanup`, `logs_cleanup`, `purge_history`, `safety_copies_cleanup`, `cleanup_worker_tmp` and `prune_worker` for each worker reachable and set up, `clean_registry` for each build worker reachable and set up, and `prune_backups` (nothing without a store) |
| `send_summary_notification` | Daily 08:00, `0 8 * * *` | No | `request_summary`: `send_summary_notification`; nothing without a notification channel |
| `start_work` | Startup only | Yes | `request_startup`: the workers' observation and paths, the tunnel listing, the containers' observation, certificate renewal, the Domain pass, backup discovery, the settings checks, the release check; also after a platform restore |
| `catch_up_backups` | Startup only | Yes | `request_backup_catch_up`: for each volume on each container, and for the platform, the schedule's most recent slot before the start, which its task skips while a backup holds it; not after a platform restore, whose Backup table starts empty |

A volume's schedule (`Volume.backup_schedule`) is one of `BACKUP_SCHEDULES` (`services/applications/rules.py`): every
1, 2, 3, 4, 6, 8 or 12 hours at a minute (the hours at multiples of the interval from 00:00), or daily, weekly or
monthly (days 1 to 28) at a time, all in UTC, so it runs at most once an hour. Its slot is the UTC minute the cron
`backup_schedule_cron` gives for it matches (at the catch-up, its most recent match before the start). Each container gets one automatic backup of each scheduled volume for each slot, queued without looking at
the rows; the task skips its volume when a backup holds its slot (`slot_due`, `services/backups/decisions.py`): any Backup
row of that container and volume in the configured store within `BACKUP_SLOT_BUFFER_SECONDS` (300) of it, manual or
automatic, of any outcome, deleted or not. A slot is never taken again: a failed, cancelled or interrupted backup
holds it.
A schedule's weekday is 1 (Monday) to 7 (Sunday); its cron uses `croniter`'s Sunday = 0, while APScheduler's numeric
weekday 0 means Monday.
Sources: [trigger definitions](../app/scheduler.py), [due-volume selection](../app/services/manager/backups.py).

## Task catalog

Each operation appears once below, with source-dependent admission variants in its row. **Q** means quiet (only the tasks scheduled more often than every 5 minutes);
**H** means normal terminal history. Sources listed as follow-ups enqueue independent tasks. An inline call
is part of its caller and acquires no additional scope. Table effects exclude the shared Task/Notification
effects described [above](#execution-flow). What each scope holds is in [Resources and scopes](#resources-and-scopes).

### Applications and volumes

Implementation: [container lifecycle](../app/services/manager/containers.py),
[container requests and their steps](../app/services/manager/lifecycle.py),
[backup/restore operations](../app/services/manager/backups.py).
Route paths use `<app>` for `/projects/{project}/applications/{application}`; all paths are under `/api`.

| Operation | Scopes · executor | Admission / history | Every initiating source | Model writes and other effects |
| --- | --- | --- | --- | --- |
| `deploy` (`deploy_container`) | `worker:<host>:container:<id>` · main | REVISE on `("lifecycle", <id>)`, refused while a Stop or Delete of it is pending or running / H; DEDUP when resumed. A Git application's is admitted after its `build` in one `add_tasks` and waits for it (`after`), the build's id in its params and, from its start, in `Container.intent_params` | `request_deploy`, `request_deploy_all` (refused while the container, or for Deploy all any container of the application, refuses its own request: `request_refusal`; a Git application's also with no worker enabled for builds, 400, or none online, 409); `observe_containers`, resuming the container's intent (a Git application's with its recorded build only: refused, its intent cleared with a notice, when that build is gone, didn't succeed or was of other build inputs, and asked again later while its worker isn't online) | ContainerEvents (admitted, rejected, succeeded, failed); no other main-DB write but the container's intent and its params. Refused at its start, untouched, when a volume of its snapshot was deleted since its request, for a Git application when its Build row is gone or of other build inputs (`build_missing`) or did not succeed (`build_failed` with the row's reason; the build noticed it), or (with a notice) when, after `systemctl stop` of the placement's `sage-run-<id>-*` units and the check, those units or its pull fail: `docker pull` of the Docker image, or of the build's `<application id>:<sha>-<build hash>@<digest>` from its build worker's registry (at `127.0.0.1:5000` on the build worker itself, else at `registry.<subdomain>.int.<domain>`). Reads and writes the worker's `record.json`; stops the container, writes `.env`, Compose file and volume directories, `compose up`, verifies; the `Containers` owner holds the record. Requests `apply_domain` for the Domains allowing its application (on success or failure); a successful one also requests `sync_traefik_networks`. |
| `stop` (`stop_container`) | `worker:<host>:container:<id>` · main | DEDUP on `("stop", <id>)`, refused while a Delete of it is pending or running; removes the container's queued, and cancels its running, Deploy, manual backup, restore, automatic backup, recovery, reset, start after reboot and record read as it is admitted, and in Stop all the application's `build` too (cancelled once) / H; DEDUP, cancelling nothing, when resumed | `request_stop`, `request_stop_all` (refused while the container, or for Stop all any container of the application, refuses its own request: `request_refusal`); `observe_containers`, asking it again every minute while its worker reports until it succeeds (its intent is kept through a failure) | ContainerEvents (the operation it takes over `interrupted`); the worker's `record.json`; the container's Backup rows still queued or running, cancelled; `systemctl stop` of the placement's `sage-run-<id>-*` units and the check, `compose down`, verifies nothing runs; settled stopped, failed when it took over a volume restore. Never refused for old work: it takes over an unsettled or unreadable record. Requests `apply_domain` for the Domains allowing its application (on success or failure). |
| `delete`, `force_delete` when forced (`delete_container`) | `worker:<host>:container:<id>` · main | DEDUP on `("delete", <id>)`, refused while a forced one is pending or running, or on `("delete", <id>, "force")` when forced; removes and cancels what a Stop does and the Stop, and a forced one the Delete too, as it is admitted / H; DEDUP, cancelling nothing and never forced, when resumed | `request_delete`; `observe_containers`, asking it again every minute while its worker reports until it succeeds (its intent is kept through a failure) | ContainerEvents (the operation it takes over `interrupted`); the container's Backup rows still queued or running, cancelled; the worker's `record.json`; `systemctl stop` of the placement's `sage-run-<id>-*` units and the check, `compose down --volumes --remove-orphans`, removes the placement directory; then deletes the Container row with its Domains through `detach_container`, requests `apply_domain` for the Domains allowing its application, requests `reconcile_domains` when it had Domains or a Domain allows its application, and requests `sync_traefik_networks` (on every worker when it had Domains, else its own). Force on a worker that can't be asked: only the row. |
| `build` (`build_application`) | `worker:<host>:build` · main | REPLACE on `("build", <application id>)`, cancelling the application's running build / H | `request_deploy`, `request_deploy_all` of a Git application, on the build worker chosen from memory at the request (`build_worker`: an online target that runs builds, else the online build worker with the fewest builds queued or running, then the first) | Its Build row, written as it starts (with the commit once resolved) and ended by task id: succeeded with the digest after its last await, failed with its reason (out of memory named), cancelled before any await of its cleanup; nothing when the application is gone; fails, noticed, when the worker no longer runs builds or isn't set up. Takes the frozen `DeployConfig`. Stops the worker's leftover `sage-build-*` units and checks; writes its build secrets (and with a `GIT_AUTH_TOKEN` an env file sending it as BuildKit does) into a private run dir under `WORKER_TMP_DIR`; resolves the ref with the worker's `git ls-remote` (a `sage-build` unit); asks its registry for the tag (`curl -I`, at `127.0.0.1:5000` on the worker), which ends it when the tag is there; else `docker buildx build --push --metadata-file` from `build.sh` (a `sage-build` unit, its `RUN` steps in the applications' slice), the digest from the metadata. A failure sends one error notice for the Deploys waiting on it, which refuse without their own. |
| `discover_builds` | `worker:<host>:build` · main | DEDUP / H | The end of each successful `converge_worker` of a worker that runs builds (so after startup and a platform restore, which leave every worker to be set up again); a failed delete step in `clean_registry` | Deletes the worker's succeeded Build rows whose manifest its registry, asked on the worker at `127.0.0.1:5000` (`curl -I`), answers 404 while `/v2/` answers 200; any other answer keeps every row. Stops the worker's leftover `sage-build-*` units and checks first. Nothing on a worker that doesn't run builds or isn't set up. |
| `clean_registry` | {`worker:<host>:build`, `worker:<host>:stack`} · main | DEDUP / H | `request_registry_cleanup`: daily 04:00 (`request_cleanup`), for each worker that runs builds and is reachable and set up; `request_worker_registry_cleanup`: the Worker page's registry cleanup (POST `/workers/{host}/registry/cleanup`), refused for a worker that doesn't run builds or isn't reachable and set up | Deletes Build rows by digest (`forget_digests`); WorkerEvents. Re-checks the worker; stops its leftover `sage-build-*` and `sage-worker-*` units and checks; lists the images every worker's containers use (`docker ps -a`), deleting nothing when a worker not being removed isn't reachable and set up or can't be listed; lists its registry at `127.0.0.1:5000` on the worker (catalog, tags, each tag's digest); deletes by digest (as a `sage-build-*` unit; a failed delete requests `discover_builds`) each manifest no container uses whose newest Build row on this worker started over `RETENTION_DAYS` ago or that no row names (`unused_digests`), then that worker's rows of the deleted digests; when it deleted any, one `sage-worker-*` unit stops the registry, runs `registry garbage-collect --delete-untagged` on its storage with the registry's own image and starts it again (a registry left stopped is started by the next stack repair). |
| `observe_containers` | none · main | DEDUP / Q | Every minute; end of a verified `reboot_worker` | No main-DB write but a container's intent, cleared when asking for its request again is refused. Decides every container's state, tells the pages of those whose state changed, and asks for each container's correction: a record read, a recovery, a reset or a start after reboot (using the worker's reported `boot_id`); for a container needing none, or with a Stop/Delete intent, or a Deploy intent ahead of a reboot start, on a worker that reports, with no lifecycle or Delete request, its intent's request again. |
| `recover` (`recover_container`) | `worker:<host>:container:<id>` · main | DEDUP on `("recover", <id>)` / H | `observe_containers`: at each look while an operation is interrupted or a record unreadable | ContainerEvents; the worker's `record.json` (settled stopped/failed); `systemctl stop` of the placement's `sage-run-<id>-*` units and the check, then `compose down` and the check. An interrupted automatic backup: `compose start` back to its baseline with its settled outcome kept (updating `settled.boot_id` when resumed running), or stopped and settled failed when it does not come back or its authority is from before a platform restore. |
| `reset` (`reset_container`) | `worker:<host>:container:<id>` · main | DEDUP on `("reset", <id>)` / H | `observe_containers`: a runtime that contradicts its record, or a record from before a restore | ContainerEvents; reads the record and inspects the runtime again; `compose down`, the check, the record with the cause. |
| `reboot_start` (`reboot_start`) | `worker:<host>:container:<id>` · main | DEDUP on `("reboot_start", <id>)`, refused while a Deploy, Stop or Delete of it is pending or running / H | `observe_containers`: a settled running container not running on a worker whose reported `boot_id` differs from `settled.boot_id` | ContainerEvents; skips if the container is gone, has a pending intent, or `correction()` no longer calls for it after re-reading `record.json` and inspecting runtime + `boot_id`; stops leftovers, runs `compose start` as a transient unit, verifies the applied deployment runs, settles `record.json` with the new `settled.boot_id` keeping `applied` unchanged, marks application logs, and requests `sync_traefik_networks`; failures settle stopped/failed via `fail_lifecycle`. |
| `read_record` | `worker:<host>:container:<id>` · main | DEDUP / H | `observe_containers` (a record never read, or whose read failed while the worker reports); `list_records` (a listed record that differs) | No main-DB write. Reads the container's `record.json`; the `Containers` owner holds it. |
| `list_records` | none · main | DEDUP / H | Every 10 minutes, for each worker whose report is current | No main-DB write. Lists every placement directory and record on the worker; requests `read_record` for a container whose listed record differs from the held one and `cleanup_orphan` for this Sage's placements with no row. |
| `cleanup_orphan` | `worker:<host>:container:<id>` · main | DEDUP on `("cleanup_orphan", <host>, <id>)` / H | `list_records`; `observe_containers` (a reported runtime labelled as this Sage's with no row) | No main-DB write. Re-checks the row and the owner; unconditionally runs `systemctl stop` of the placement's `sage-run-<id>-*` units and checks, then runs `compose down --volumes --remove-orphans` by project name and checks while a record or runtime is left, then removes the placement directory; no notice when nothing of it is left (a report from before its Delete asked for it). Requests `sync_traefik_networks`. |
| `backup` (`backup_volumes`), as `backup_stopped` (`backup_container`) for volumes without a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:write:<id>` · main | REVISE on `("maintenance", <id>, "backup", <volume ids>)`, refused while a Stop or Delete of it is pending or running / H | `request_backup`: one per container of the application (optional `note`), refused unless every one is `inactive` and none refuses its own request (`request_refusal`) | ContainerEvents; the worker's `record.json` (stopped/succeeded, or the failure); its Backup rows, one per volume still configured, recorded running by the task as it starts and settled by it (`storage_id`); when a note is given, writes `<key>.meta.json` beside each archive after upload and best-effort deletes the archive if the sidecar write fails; nothing when the container or its volumes are gone. Refused when the store changed (no rows then), its volumes are of both kinds as it starts, it runs, its last action failed or it was never deployed. |
| `backup` (`backup_volumes`), as `backup_live` (`backup_container_live`) for volumes with a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:write:<id>` · main | REVISE on `("maintenance", <id>, "backup", <volume ids>)`, refused while a Stop or Delete of it is pending or running / H | `request_backup` for volumes with a backup command: one per container of the application, refused unless every one is `active` and none refuses its own request (`request_refusal`) | ContainerEvents; no record write and no runtime change; stops the placement's leftover units and marked volume commands first, and again after a failure; for each volume, runs its command in the container (`docker exec`) and archives the volume; its Backup rows as `backup_stopped`'s. Refused when the store changed, the container does not run the deployment its last action applied or that action failed, it is in Emergency mode, or it was never deployed. A failure leaves the container running with its settled outcome. |
| `backup_automatic` (`backup_automatic`), as `backup_preserve` (`backup_container_preserving`) for a volume without a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:write:<id>` · main | DEDUP on `("backup_automatic", <id>, <volume id>, <slot>)`, refused while a Stop or Delete of it is pending or running / H | `request_automatic_backups`, each minute, for each volume scheduled for the minute and each container of its application; every volume's slot its own; nothing without a store or while the queue is not running | ContainerEvents; the record's operation with its baseline; `compose stop`, the archive, `compose start` and the check of the same Docker containers; its Backup row, when no backup holds the volume's slot, `automatic` for the slot, recorded running by the task as it starts and settled by it; nothing when the slot is held, the volume is gone, or the container is meant to run in Emergency mode (`emergency_by_intent`), and then no row or event. Settled outcome kept unless the runtime does not come back (then stopped/failed). Refused when its last action failed, its runtime disagrees, its worker can't be reached, or the store changed, failing the task with a notice. |
| `backup_automatic` (`backup_automatic`), as `backup_live_automatic` (`backup_container_live`, its automatic variant) for a volume with a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:write:<id>` · main | DEDUP on `("backup_automatic", <id>, <volume id>, <slot>)`, refused while a Stop or Delete of it is pending or running / H | `request_automatic_backups`, as above | As `backup_live`, for its one volume, its row `automatic` for the slot; nothing when the slot is held, the volume is gone, or the container is meant to be stopped (`stopped_by_intent`: no record, or its own current record stopped with nothing unsettled) or to run in Emergency mode (`emergency_by_intent`), and then no row or event. A refusal or failure fails the task with a notice; no notice on success. |
| `restore` (`restore_volume`), as `restore_stopped` (`restore_container`) for a volume without a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:archive:<key>` · main | REVISE on `("maintenance", <id>, "restore", <volume id>)`, refused while a Stop or Delete of it is pending or running / H | `request_restore`: a backup of any configured volume into any volume of a container of the application, on any worker; refused unless that container is `inactive`, while it refuses its own request (`request_refusal`), and while the backup is being deleted | ContainerEvents; no Backup row. Looks up the selected Backup by its opaque primary key before lifecycle effects, then keeps that source through the result. Refused when the store changed, it runs, its last action failed, or the backup or volume is gone; a container never deployed can receive it. Phase 1 (before writing `record.json`): `restore_stage.sh` stages and verifies the archive into a private temp folder (removing its script and secrets on exit), stops leftovers, and re-checks the volume and runtime; failures or cancellation here leave the container and record untouched. Phase 2: writes executing `record.json`, `restore_apply.sh` checks the staged folder and replaces the container's copy of the volume, verifies stopped, and settles `stopped/succeeded` (or `stopped/failed` via `fail_lifecycle` on error, with Deploy or Stop allowed). |
| `restore` (`restore_volume`), as `restore_live` (`restore_container_live`) for a volume with a backup command as it starts | `worker:<host>:container:<id>`, `backup:store:<identity>:archive:<key>` · main | REVISE on `("maintenance", <id>, "restore", <volume id>)`, refused while a Stop or Delete of it is pending or running / H | `request_restore` of a backup of any configured volume into a volume with a backup command: refused unless the container is `active` or `inactive` (with a restore command, `active`), while it refuses its own request, and while the backup is being deleted | ContainerEvents; no Backup row. Refused when the store changed, its last action failed, it is in Emergency mode, its runtime disagrees with it (one never deployed and not running can receive it), with a restore command when it does not run, or the backup or volume is gone. Phase 1 (before writing `record.json`): `restore_stage.sh` stages and verifies the archive into a private temp folder (removing its script and secrets on exit), stops leftovers, and re-checks the volume and runtime; failures or cancellation here leave the container and record untouched. Phase 2: writes executing `record.json` (discovery may list it offline while executing), `restore_apply.sh` checks the staged folder, puts the archive's files in place of the volume's keeping its folder, and runs the volume's restore command in the container (`docker exec`, marked); verifies the runtime still matches its settled goal, settles the operation keeping `applied`/`settled`. Any Phase-2 failure or interruption stops leftovers and composes the container down to `stopped/failed` (or `recovering` if unconfirmed). |

A change of whether a container with a service's Domain can be routed to publishes discovery again. The resource commands tell the affected pages after their commit; container log markers go
to the application's log shard on `LOGS_EXECUTOR`. No deployment follows an ordinary configuration edit.

### Domains and discovery

Implementation: [Domain operations and request helpers](../app/services/manager/domains.py).

| Operation | Scopes · executor | Admission / history | Every initiating source | Model writes and other effects |
| --- | --- | --- | --- | --- |
| `apply_domain` | `domain:<id>`; `worker:<host>:routing:<id>` for its own worker and each with a container of an allowed application · main | REPLACE on `("apply_domain", <id>)` / H | `request_domain_applies`: a Domain's create (`domain_created`) and edit (`domain_edited`, which requests `reconcile_domains` too); the end of a container's Deploy or Stop and a lifecycle failure (`fail_lifecycle`), for the Domains allowing its application (its own routes stand alone); a container's Delete, for the Domains allowing its application; a worker's subdomain change (its internal and TCP Domains); `reconcile_domains` (a Domain in error, drifted or not applied); its own follow-up after an edit during it or a change of its workers before it | No main-DB write. `domain-<id>.yml` on each of its workers (on its own its route with the routers of its callers there; on a caller's, their passthrough, from the networks it lists there and records in `Workers`): written whether its container runs or not, left as it is while the worker is not reachable and set up. Then its `sage-domain-<id>` DNS records: a public name's CNAME to its worker's tunnel, none otherwise. The `Domains` owner holds the outcome for the fingerprint applied (a success only when the route was applied too) and what it did to the route and DNS. A failure fails the task and is not retried by itself. |
| `reconcile_domains` | `domain` · main | REPLACE on `("reconcile_domains",)` / H | `request_domain_reconciliation`: every 5 min and startup; the end of a worker's setup; a container Delete that took Domains with it or whose application a Domain allows; Domain edits and deletes | No main-DB write. Lists the Domains' files and the applications' networks on each worker reachable and set up (one command each), the zone and the tunnels, then reads the Domain rows. Removes the files of Domains gone or with no file on that worker, neither their own nor one with a container of an application they allow (one `rm -f` per worker), and the `sage-domain-<id>` records of Domains gone. `Workers` holds each listed worker's networks; `Domains` holds each Domain's file on each of its workers and whether its DNS conforms, and drops what it held of Domains gone. Requests `apply_domain` for each Domain in error, drifted or not applied, and `sync_traefik_networks` on every worker reachable and set up; when the zone and the tunnels were listed, also `converge_worker` for each of those workers whose own tunnel is not listed or whose `sage-worker-<host>` records are not exactly its `*.<subdomain>.int` A record at its current address (`cloudflare_drift`). A failed listing or removal fails the task after the rest ran. |
| `publish_discovery` | `worker:<host>:discovery` · main | REPLACE on `("publish_discovery", <host>)` / H; forced on its own key with `"force"` | `request_discovery`, for each worker reachable and set up (forced: one worker's resync): the end of every Domain apply and Domain pass; `observe_containers` when whether a container with a service's Domain serves (`available`) changed; a change of the ready workers or of those reachable and set up (worker observation and reports) | No main-DB write. Re-checks the worker; lists each `_discovery-*.yml`'s proof line and `Sage-Endpoints`; writes each service's file whose proof differs (every one when forced), a name not known yet keeping the availability its file publishes for two minutes at most; removes the files of services no Domain has. Requests nothing. |
| `publish_discovery_dns` | `discovery` · main | REPLACE on `("publish_discovery_dns",)` / H | `request_discovery`, with every request | No main-DB write. One zone listing: `discovery.int.<domain>` A records to each worker reachable and set up under `sage-discovery-<host>` (that of a worker known to be out, or removed, deleted; that of one not known yet left as it is while the manager is cut off from the tailnet or the worker answers only through its tunnel, and for two minutes after it started otherwise), and `discovery.<domain>` CNAME to the platform tunnel under `sage-tunnel`. |

A request writes nothing: a Domain's status is decided when it is read. See the [Domain flow](#domain-apply-and-discovery).

### Workers and certificates

Implementation: [worker operations](../app/services/manager/workers.py),
[certificate operations](../app/services/manager/certificates.py).

| Operation | Scopes · executor | Admission / history | Every initiating source | Model writes and other effects |
| --- | --- | --- | --- | --- |
| `observe_workers` | none · main | DEDUP / Q | Interval 30 s | No main-DB write. Asks every configured worker's SSH server (`Tailscale.observe_workers`, which keeps the tailnet's listing of every machine too), drops the setup outcome of a worker that stopped answering, tells the pages of the workers whose state changed (observed status changes are WorkerEvents), and requests `remove_worker` for the workers marked for removal, `converge_worker` and `repair_worker_stack` for the others; then drops what the owners and the Manager hold of a worker no longer configured, read again at that point. |
| `converge_worker` | `worker:<host>` · main | DEDUP / H, REPLACE for a worker's edit (subdomain or builds); force on its own key `("converge_worker", <host>, "force")` | `observe_workers` (not set up since the start or since it came back, a new address, platform tunnel, subdomain, builds flag or observed edge subnets, a failed or refused setup after the retry time); `reconcile_domains`, for a worker whose own tunnel or record in Cloudflare drifted; a worker's subdomain or builds change (`worker_edited`), after a convergence already running; force: the worker's resync | No main-DB write. Once the worker is known to be this Sage's, stops its leftover `sage-worker-*`, `sage-run-*` and `sage-build-*` units and checks; owner stamp; removes the routing files of Domains gone or bound to another worker; worker tunnel and `*.<subdomain>.int` record (Cloudflare), records the observed `sage_edge` subnets in `Workers`, removes `revisions/infra` before writing the stack's files, the removal of what in Traefik's folders is in none of this version's forms, `compose up --wait` of the essential services and the restarts of Traefik and Telegraf, the recreation of the non-essential ones (removed with `compose rm -sf` when they can't start, which leaves the setup succeeded with them named in the `infrastructure` event) and the infra stamp when it differs or on force, else `compose up -d --force-recreate` of the services not running, the essential ones first and the non-essential ones best effort; Traefik's networks, as `sync_traefik_networks` works them out, every one changed at once (it holds the whole worker); removes `revisions/firewall` before writing the firewall's table and boot unit and writes the firewall stamp when it differs or on force, then the unit's restart; the setup outcome, applied address, platform tunnel id, subdomain, builds flag and edge subnets in `Workers`, and the proofs of its `certs` stamp; WorkerEvents. With builds off, removes a former registry's storage (`/opt/sage/registry`), a failure only logged. Requests `renew_certificates` when its own or the discovery certificate does not cover its names, else `distribute_certificates` when it did not apply the current ones; once set up, `reconcile_domains`, and `discover_builds` when it runs builds. Forced (the worker's resync), then also a forced `distribute_certificates`, `apply_domain` for the Domains routed to it and a forced `publish_discovery` on it. |
| `repair_worker_stack` | `worker:<host>:stack` · main | DEDUP / H | `observe_workers`: set up and not ready for its stack, Traefik or a minute's silence, or ready with a service of its stack not running, once per cooldown | No main-DB write. Re-checks the worker reachable and set up; stops its leftover `sage-worker-*` units and checks; ensures the `sage_edge` Docker network exists and records its observed subnets in `Workers`; `compose up -d --force-recreate` of the stack's services that are not running, the essential ones first (a failure fails the task) and then the non-essential ones (a failure is logged); when one was not running, a repair WorkerEvent and a notice naming the services started and those that couldn't be; requests `sync_traefik_networks` on its worker, and `converge_worker` when `sage_edge`'s subnets differ from what setup applied (with `observe_workers` also catching the drift if the repair failed or the request is refused). |
| `sync_traefik_networks` | `worker:<host>:stack` · main | REPLACE on `("sync_traefik_networks", <host>)` / H | `request_traefik_networks`, on its worker: the end of a successful `deploy_container`, `reboot_start`, `delete_container` and `cleanup_orphan`; on every worker reachable and set up: a Domain's create, edit and delete, the end of a `delete_container` whose container had domains, a worker's subdomain change, and the end of a `converge_worker` that applied a new address, and each `reconcile_domains`; on its worker, the end of `repair_worker_stack` and of an `attach_traefik_networks` that found changes due on other containers; inline in `converge_worker` once the stack runs, changing every network | No main-DB write. Re-checks the worker set up; stops its leftover `sage-worker-*` units and checks; lists the `sage.container` networks with their members and reads the worker's Container rows; and records the listing in `Workers`; works out where Traefik joins a row's network it is not on, with the names its application may call as aliases (`caller_aliases`), where again because those differ (`alias_changes`), and which networks of containers gone only Traefik is on (`traefik_network_changes`); requests `attach_traefik_networks` for every container whose network needs a join, alias update, or removal. |
| `attach_traefik_networks` | `worker:<host>:stack`; `worker:<host>:container:<id>` for each container whose network it changes · main | REPLACE on `("attach_traefik_networks", <host>)` / H | `sync_traefik_networks`, when any network needs Traefik joined, re-attached, or removed | No main-DB write. Re-checks the worker set up; stops its leftover `sage-worker-*` units, then each of its containers' leftover units and marked volume commands, and checks; lists the networks again and records the listing in `Workers`; joins, re-attaches, or removes only the networks of its held containers, as `sync_traefik_networks` works them out; requests `sync_traefik_networks` on its worker when changes are due on other containers. |
| `add_worker` | `worker:<host>` · main | DEDUP / H | `request_add_worker`: the machine the tailnet lists by that hostname or Tailscale IP, not the manager's name; the command writes the row first | Looks at the worker, then the first convergence inline; WorkerEvents. A worker whose first setup fails is kept. |
| `remove_worker` | `worker:<host>` · main | DEDUP / H | `request_remove_worker` (refused with containers), whose command marks the row (`Worker.removing`) first; `observe_workers`, for each marked row whose SSH answer is known, `WORKER_SETUP_RETRY_SECONDS` after a failure (`request_removal`) | Stops its leftover `sage-worker-*`, `sage-run-*` and `sage-build-*` units and checks, then stops the stack, removes the firewall's unit and table and removes Sage's home (its registry's storage included) when it answers and is this Sage's; deletes its DNS records and tunnel; then deletes the Worker row through its command (its Build rows cascade) and the sources forget it; WorkerEvents. A Cloudflare failure keeps the row marked and fails. Nothing on a row not marked. |
| `reboot_worker` | `worker:<host>` · main | DEDUP / H | `request_reboot` | No main-DB write but WorkerEvents. Boot id before, one reboot, the boot id again until a new one, inline convergence, readiness on a report after the new boot, within `WORKER_REBOOT_LIMIT_SECONDS`; application log markers; once verified, requests `observe_containers` so the worker's containers start right away. |
| `cleanup_worker_tmp` | `worker:<host>` · main | DEDUP / H | `request_worker_tmp_cleanup`: daily 04:00 (`request_cleanup`), for each worker reachable and set up | No main-DB write but WorkerEvents. Re-checks the worker; stops leftover `sage-worker-*`, `sage-run-*` and `sage-build-*` units by exact name and checks all three groups are empty, creates a timestamp marker in its temp folder (`WORKER_TMP_DIR`, `/opt/sage/tmp`), then runs a `sage-worker-*` unit that removes what the folder held at the marker (`find ! -newer`), where `sync_file` stages its files, each volume backup and restore runs its script and each build keeps its run folder. Holding the whole worker, it runs while no task of this Sage writes there; a lost connection stops its unit before its task ends, and even if that stop can't be confirmed, files staged after the marker are left alone. |
| `prune_worker` | `worker:<host>` · main | DEDUP / H | `request_worker_prune`: daily 04:00 (`request_cleanup`), for each worker reachable and set up | No main-DB write but WorkerEvents. Re-checks the worker; stops leftover `sage-worker-*`, `sage-run-*` and `sage-build-*` units by exact name and checks all three groups are empty, then runs a `sage-worker-*` unit with `docker image prune -a` and `docker builder prune`, both `--filter until=` `WORKER_PRUNE_AFTER_HOURS` (168): images no container (running or stopped) uses, created longer ago, and build cache last used longer ago. A stopped placement's image may go: every Deploy pulls before it applies. Holding the whole worker, no Deploy pulls there meanwhile. |
| `refresh_worker_paths` | none · main | DEDUP / Q | Interval 60 s and startup | No main-DB write. Pings the reachable workers for their paths and tells the pages of the workers whose state changed. |
| `list_tunnels` | none · main | DEDUP / Q | Every minute and startup | No main-DB write. Lists the account's tunnels in one call and keeps each one's health with when it was listed (`Cloudflare.tunnel_statuses`: none once not listed for `TUNNEL_LISTING_STALE_SECONDS`); then, failed or not, tells the info topic when the health known now changed and the pages of the workers whose state changed. |
| `renew_certificates` | `certificate` · main | REPLACE on `("renew_certificates",)` / H | `request_certificate_renewal`: daily 03:00 and startup; a worker's removal or subdomain change; a worker's setup when its own or the discovery certificate does not cover its names; successful restore; a worker's resync when its certificates do not cover its names | No main-DB write. The worker names from the Worker rows; then one certificate at a time: retire what no longer covers its names (a removed worker's found on disk included), revoking its public leaf, and issue what is missing or due; the manager's TLS reloaded in place when it was issued; then `distribute_certificates` requested for each worker reachable and set up. A failed retirement holds back that certificate's issue only; any failure fails the task after the rest ran. |
| `connect_cloudflare` | `cloudflare` · main | DEDUP / Q | Every 2 min | No main-DB write. `Cloudflare.connect`: the zone and its account while not found (they can't change while Sage runs), then the platform tunnel (created when missing, its ingress put when it differs, its id kept) and the manager's record (corrected or created when it differs); each id is kept once found, so a failure leaves the next run only the rest. When an id changed (the first connection after a boot whose `setup_domain` could not connect, or a tunnel recreated), requests `renew_certificates` and `reconcile_domains`; workers follow a new platform tunnel id on the next `observe_workers`. Until the zone, account and tunnel are found, a call that needs one fails at once. |
| `distribute_certificates` | `certificate:worker:<host>`, `worker:<host>:tls` · main | REPLACE on `("distribute_certificates", <host>)` / H; forced on its own key with `"force"` | `request_certificate_distribution`: the end of `renew_certificates`, for each worker reachable and set up; `converge_worker` when the worker did not apply the current certificates; forced: the worker's resync | No main-DB write but WorkerEvents. Re-checks the worker; reads its `certs` stamp, its managed files and its `certs.yml` digest; when any differs (or forced), copies each valid pair, writes the list, removes unwanted files, then the stamp; `Workers` holds the proofs applied. |

A worker's subdomain or builds change (`update_worker`, then `worker_edited`) runs in
the [worker update route](#synchronous-routes).

### Platform, settings and maintenance

Implementation: [platform operations](../app/services/manager/platform.py),
[settings checks](../app/services/manager/settings.py), [release](../app/services/releases.py),
[summary](../app/services/manager/summary.py), [history](../app/services/history.py), [metrics](../app/services/metrics/__init__.py),
[log maintenance](../app/services/logs/store.py).

| Operation | Scopes · executor | Admission / history | Every initiating source | Model writes and other effects |
| --- | --- | --- | --- | --- |
| `backup_platform` | `backup:store:<identity>:write:platform` · main | A user's: REPLACE on `("backup_platform",)`; the schedule's: DEDUP on `("backup_platform", <slot>)` / H | `request_platform_backup`: 00:00/12:00; POST `/backups` (optional `note`); nothing while the queue is not running, and without a store nothing for the schedule's and a 409 for a user's | `Database.snapshot` (configuration only: history and Backup rows emptied, compacted), encrypted and uploaded at its platform Backup row's key, recorded running by the task as it starts (`automatic` for the schedule's slot, which it skips while a backup holds it) and settled by it; when a note is given, writes `<key>.meta.json` beside it and best-effort removes the archive if the sidecar write fails. Runs alongside other work. Refused when the store changed, with no row. |
| `restore_platform` | none · main | The queue's own entry (`TaskQueue.request_restore`), keyed `("restore_platform", <s3 path>)`, outside admission: refused unless running (and 409 at the route while another change is in flight); from then on every other request is refused, the tasks queued before it finish, and it starts alone once nothing runs or waits / H | `request_platform_restore`: POST `/backups/{backup}/restore` (a completed platform backup of the configured store, not being deleted) | A pseudo restart: `Database.install` (the backup file given a fresh `state_generation`, the configured S3 settings and empty history and Backup rows; a safety copy; the backup copied in whole; its migration steps run and its schema checked; rollback on failure), the other consumers installed, the memory of the old configuration cleared; then `end_restore` and `request_startup` (on failure too, reconciling follow-ups refused while draining). The workers' reports are refused with 503 while restoring. |
| `discover_backups` | `backup:store:<identity>` · main | REPLACE on `("discover_backups",)` / H | `request_backup_discovery`: startup; POST `/backups/discover`; PUT `/settings/s3`; platform restore; nothing without a store, a 409 for POST `/backups/discover` | Lists the store, splits archive keys from `.meta.json` sidecars, reads sidecars for platform backups and configured volumes, re-checks the configured store, then reads the rows and makes the table mirror the store in one transaction (`reconcile_catalog`, `apply_catalog`): rows of another store and completed rows of a gone object dropped, rows an earlier run left queued or running settled by their object, notes inserted or updated (cleared when a sidecar is absent, kept on transient read error), listed backups no row records added, a volume archive only while its volume is configured (by its id). Archives awaiting deletion remain listed while present in the store. Nothing when the store changed since the request or during discovery. |
| `update_backup_note` | `backup:store:<identity>:archive:<key>` · main | REPLACE on `("update_backup_note", <identity>, <s3 path>)`, refused while `delete_archive` of it is pending or running / H | `request_backup_note`: PUT `/backups/{backup}` or `<app>/volumes/{volume}/backups/{backup}` with `{"note": ...}`, for a completed backup in the configured store | Verifies the row is still active and the archive still exists in S3 (`key_exists`), writes `<s3 path>.meta.json` (`{"note": ...}`) or deletes it when blank, then updates `Backup.note` (`set_backup_note`). Refused when the store changed or the archive is gone from S3, leaving `Backup.note` unchanged. |
| `delete_archive` | `backup:store:<identity>:archive:<key>` · main | DEDUP on `("delete_archive", <identity>, <s3 path>)` / H | `request_backup_deletion`: DELETE `/backups/{backup}` (a platform backup) or `<app>/volumes/{volume}/backups/{backup}`, for a completed backup; its row remains while queued or running, shown as being deleted, and a restore, download or note edit of it is refused meanwhile | Deletes the archive and its `.meta.json` sidecar from the store the row named, then marks the rows for that store/key deleted (`mark_deleted`); refusal or failure before the archive is deleted leaves them unmarked, while a confirmed archive deletion whose sidecar failed still marks them deleted before failing the task. Refused when that is no longer the configured store, so another store's object of the same key is never touched. |
| `delete_volume_archives` | `backup:store:<identity>` · main | DEDUP on `("delete_volume_archives", <identity>, <volume id>)` / H | `request_volume_archives_deletion`: DELETE of a volume or an application, for each deleted volume; nothing without a store | Deletes every object under `backups/applications/<volume id>/` in that store with one listing, then marks that volume's rows in it deleted (`mark_deleted`); a failure notifies and fails, its rows left. Holding the store, it waits for a backup still writing there. Nothing when the store changed. |
| `clear_store` | `backup` · main | DEDUP on `("clear_store", <identity>)` / H | `request_store_clear`: POST `/backups/clear` (Settings → S3 → Delete all backups) requires `endpoint`, `bucket` and `path` in the request body. Refused with 409 if no store is configured or the confirmed location differs | Deletes every object under `<path>/backups/` in that store with one listing (keys outside that folder, the Test's `.sage-check-<id>` included, are kept), then removes every Backup row of that store, whatever its status (`apply_catalog`), with a success notice. Holding `backup`, it starts after any store's tasks queued or running before it; those queued after it (including after switching to a nested store) run after it. A failure notifies, requests discovery and fails, its rows left. Nothing when the store changed. |
| `prune_backups` | `backup:store:<identity>` · main | DEDUP on `("prune_backups",)` / H | `request_backup_retention`, daily 04:00 | Deletes the store's platform backups, volume archives and `.meta.json` sidecars (orphans included) older than `config.RETENTION_DAYS` (14), then the rows of those deleted and the store's rows of that age not completed or deleted, a prefix that failed failing the task after the other. Nothing when the store changed. |
| `check_<section>` → `check_setting` | `settings:<section>` · main | REPLACE / H: `settings_saved` on `("check_<section>",)`, `request_settings_checks` on `("check_<section>", "scheduled")` | `request_settings_checks`: every 5 min and startup, for configured sections; `settings_saved`: PUT `/settings/{s3,notifications}` that changed a field, when complete | No main-DB write. Records the check for the revision it checked (`Settings.record_check`; dropped when the section was saved meanwhile). The Cloudflare check confirms the platform tunnel is in the zone's account (`find_tunnel`), also while not connected; the tunnels' health is `list_tunnels`'. Sections: tailscale, cloudflare, s3, notifications. |
| `test_<section>` → `run_test` | none · main | DEDUP on `("test_<section>",)`, a request finding one queued or running answered 409; H | `request_test`: POST `/settings/{section}/test` | No main-DB write. Tests the candidate values (an input, never recorded) with the test's effects, apart from the section's check; logs one line and publishes one row (`{ok, message, at}`) to `setting-tests:<section>`, failed when the Test failed. Params name what was tested (S3: endpoint, bucket, base path; notifications: channel names, Discord webhook id), never a secret. Sections: s3, notifications (the env sections are only checked). |
| `refresh_latest_release` → `Releases.refresh` | none · main | DEDUP on `("refresh_latest_release",)` / H | `request_release_check`: every 4 h and startup; POST `/info/release/refresh` | No main-DB write. Fetches GitHub's latest release and keeps it and its version in memory (`Releases`), pushing `release`, and `latest_version` when the version is new; a failed fetch keeps the last. |
| `send_summary_notification` | none · common | DEDUP on `("send_summary_notification",)` / H | `request_summary`: daily 08:00; nothing without a notification channel | No main-DB write. `get_system_summary` (the workers, containers and Domains by their states now, the last 24 hours' deploys, backups and error and warning notices) dispatched to the channels; an error when a notice was, or a container or Domain is in error or a worker offline, a warning when a notice was, a worker is otherwise not online or a container is in Emergency mode. **No Notification row** for the summary. |
| `flush_metrics` → `Metrics.flush` | `metrics` · main | DEDUP on `("flush_metrics",)` / Q | `request_metrics_flush`: every minute | No main-DB write. Writes the completed minutes of the manager's samples and of each worker's reports to their metric shards (`WorkerMeta`, `WorkerMetrics`, `ContainerMetrics`); keeps each worker's newest written minute (`Metrics.newest`), dropped by a flush that writes none for it, and fires `worker_list` and that worker's `worker_entry` when it changed. Never crosses `metrics_cleanup`, which holds `metrics`. |
| `metrics_cleanup` → `Metrics.cleanup` | `metrics` · main | DEDUP on `("metrics_cleanup",)` / H | `request_cleanup`: daily 04:00 | No main-DB write. Delete old metric rows and orphan host shards; read Worker rows to identify live hosts. |
| `logs_cleanup` → `Logs.cleanup` | none · common | DEDUP on `("logs_cleanup",)` / H | `request_cleanup`: daily 04:00 | No main-DB write. Delete old log/request/task-log lines and orphan application shards; trim size limits and optimize indexes. |
| `purge_history` | none · common | DEDUP on `("purge_history",)` / H | `request_cleanup`: daily 04:00 | Deletes the history (ContainerEvent, WorkerEvent, Notification and Task rows) older than `config.RETENTION_DAYS` (14), and the Build rows that ended without an image that long ago (`purge_builds`). Holds no scope; one queued before a platform restore runs first, and none is queued while it waits or runs. |
| `safety_copies_cleanup` → `Database.remove_safety_copies` | none · common | DEDUP on `("safety_copies_cleanup",)` / H | `request_cleanup`: daily 04:00 | No main-DB write. Removes the `data.db.restore-*` files (and their journals) older than `config.RETENTION_DAYS` (14), safety copies that only an install killed part way leaves, and the `data.db.migration-*` copies a boot took before migrating older than `config.MIGRATION_COPY_RETENTION_DAYS` (90). |

## Follow-up flows

### Domain apply and discovery

Solid arrows show work within a path; dashed arrows enqueue a separate task. A parent never waits for a child
while holding `domain`, since that scope excludes every child's `domain:<id>`.

```mermaid
%%{init: {"themeVariables": {"lineColor": "#ef4444"}, "themeCSS": ".marker { overflow: visible; } .arrowMarkerPath { stroke-width: 2px !important; } .edge-pattern-dotted { stroke-dasharray: 8 6 !important; }"}}%%
flowchart TB
    edit["Domain create or edit<br/>direct model write; no scope"]
    trigger["5 min / startup / worker setup /<br/>a change that leaves a route behind"]
    request["request_domain_applies<br/>capture its workers<br/>for the scopes"]
    parent["Domain pass<br/>hold domain<br/>list, remove what is left behind,<br/>find drift"]
    child["Domain apply<br/>hold domain:id,<br/>worker:host:routing:id<br/>re-check its workers"]
    apply["Route, then DNS"]
    result["Domains holds the outcome<br/>for the fingerprint applied"]
    facts["A container's available, or the ready<br/>or reachable workers, change"]
    publish["Publish discovery<br/>each worker under worker:host:discovery,<br/>its DNS under discovery; requests nothing"]
    output["Worker discovery files and DNS<br/>availability from the Domain's state,<br/>its container's available and its worker's readiness"]

    edit --> request
    edit -.-> parent
    trigger -.-> parent
    parent -->|"drifted record"| request
    request -.-> child
    child --> apply --> result
    result -.->|"edited during it: request again"| request
    result -.->|"attempt finished"| publish
    parent -.->|"pass finished"| publish
    facts -.-> publish
    publish --> output
    linkStyle default stroke:#ef4444,stroke-width:3px
```

A Domain whose workers changed after its request is requested again with the right scopes before any I/O. A
container's operation does not hold the apply back: the route stands whether the container runs or not. Failed
applies, and routes left because the worker could not be written to, wait for the Domain pass. Discovery's publication only reads results and requests
no apply, so a failed apply cannot form a retry loop through it. Domain apply proof and discovery availability remain
separate facts.

### Application and worker events

| Event / writer | Immediate state change | Queued consequence |
| --- | --- | --- |
| Deploy or Stop end, or the failure of either | The worker's `record.json` | Apply the Domains allowing its application (callers' subnets) |
| `observe_containers`: whether a container serves (`available`) changes, or it turns unhealthy or healthy again | None | Publish discovery when whether it serves changed (`available`, its becoming known included, of a container with a service's Domain); record a health change with its notice (`health_change`). Checked each minute, at each report that changed a container and at the end of each container operation, so discovery hears of a Deploy's or a Stop's outcome at once |
| Successful container delete | `detach_container` deletes the row with its Domains and recounts the application's containers | The Domain pass when there were any, which removes their routes and records, or when a Domain allows its application, which removes that Domain's file on its worker once no other container of the application is there |
| A worker's readiness changes | None | Publish discovery; the Domains routed to it are shown again |
| Worker setup or offline transition | The setup outcome and applied address in `Workers`, no row write; remote convergence, which removes the routing files of Domains gone or bound elsewhere | After a setup, the Domain pass; publish discovery when the workers reachable and set up, or their addresses, change, its DNS membership with them |
| Worker subdomain edit | Worker row | Convergence; apply its internal and TCP Domains, whose ends publish discovery; renewal; `sync_traefik_networks` on every worker |
| Worker setup whose own or discovery certificate does not cover its names | None | Certificate renewal |
| Worker removal | Marks the Worker row, then the task deletes it | Certificate renewal, which retires its leaf |
| Domain apply ends | `Domains` holds its outcome for the fingerprint applied | Apply again when the Domain was edited during it; publish discovery |
| Domain pass ends | `Domains` holds what it saw of each Domain's route and DNS | Apply each Domain in error, drifted or not applied; publish discovery |

A queue Fact's callback enqueues nothing; the worker state Fact, checked at each observation and report, requests
discovery. [Worker workflows](../app/services/manager/workers.py) and
[container workflows](../app/services/manager/containers.py) own these triggers.

## Synchronous routes

**No queue scopes are held by these writes**, even if they call a Manager helper. All paths have `/api`
prefix; `<app>` has the expansion given in the catalog. Notifications, requests, tasks and info expose no
ordinary CRUD writer beyond the action routes already listed.

| Route | Rows/fields written before the response | Immediate or queued consequence |
| --- | --- | --- |
| POST `/projects` | Project (`create_project`): `name` derived from `label`, `label`, `description` | None |
| POST `/projects/import` | Project, its Applications and their Volumes and Files from an export file (`import_project`), in one transaction: the project named from `label`, its applications keeping the file's names; the file checked against `FIELDS` and every value against the create and edit rules; `application_count` | Tells each application's page |
| POST `/projects/{project}/clone` | What `POST /projects/import` writes, from the project's export with the applications named (`clone_project`) | Tells each application's page |
| PUT `/projects/{project}` | Project `label`, `description`, `env` (`patch_project`) | Tells the pages of its applications and their workers; deploy inputs apply at the next deploy |
| DELETE `/projects/{project}` | Delete Project; refused while it has applications | None |
| POST `<app collection>` | Application (`create_application`): `name` derived from `label`, `label`, `description`; the project's `application_count` | Tells the application's page |
| POST `<app collection>/import` | Application and its Volumes and Files from an export file (`import_application`), in one transaction: named from `label`, checked like a project's import; the project's `application_count` | Tells the application's page |
| POST `<app>/clone` | What `POST <app collection>/import` writes, into the project named (its own by default), from the application's export (`clone_application`) | Tells the new application's page |
| PUT `<app>` | Application `label`, `description`, deploy configuration (`type`, `image`, `repo`, `path`, `env`, `args`, `build_secrets`, `command`, `health_check`, `memory_limit_mb`, `cpu_limit`, `emergency_mode`) and `response_headers` (its changes to the headers its HTTP names send, over `SECURITY_HEADERS`) through `patch_application`: type-dependent fields derived, image and repo checked, the headers reduced to their changes and checked by `validate_response_headers`, the health check by `validate_health_check`, the limits by `validate_memory_limit` and `validate_cpu_limit`, and Emergency mode by `validate_emergency_mode` | Tells the pages of the application and its workers; when a field their routes carry changed (`ROUTE_FIELDS`: its headers), requests the applies of its containers' Domains (`application_edited`); no deploy queued, so its containers show their configuration changed |
| DELETE `<app>` | Delete Application; refused while it has containers, checked first (`check_application_deletion`); the project's `application_count` | Before the delete, cancels its builds (`cancel_builds`: those queued removed, the running one cancelled; its last write by task id then changes nothing, and its registry tags are left to housekeeping). Cascades its Volumes, Backup and Build rows; queues `delete_volume_archives` for each of its volumes (`request_application_deletion`) |
| POST `<app>/containers` | Container (`attach_container`): its application and worker, one per worker; the application's `container_count` | Tells the pages of the application and its worker and the Domains page; no deploy or Domain work |
| POST/PUT/DELETE `<app>/volumes[/{volume}]` | Volume (`create_volume`, `patch_volume`, `delete_volume`): `name`, `path`, `backup_schedule`, `backup_command`, `restore_command` (a restore command is refused without a backup command); a delete is refused while one of its backups is queued or running, and unless every container of the application is `inactive` with nothing queued on it (`request_volume_deletion`) | Tells the application's page; no remote volume operation. A deploy uses the current mounts; the due-backup scan reads the current schedule. A delete queues `delete_volume_archives` (`request_volume_deletion`) |
| POST/PUT/DELETE `<app>/files[/{file}]` | File (`create_file`, `patch_file`, `delete_file`), by id: `path`, `content`; refused at a volume's path, under a file's, or over the size limits (`check_mounts`) | Tells the application's page; nothing remote. The next deploy writes the current files |
| POST `/domains` | Domain (`create_domain`): `name`, `type`, `port`, `service`, `pool`, `cors_origins` and its container; the namespace worker derived | `domain_created`: its apply and `sync_traefik_networks` (`request_traefik_networks`) |
| PUT `/domains/{id}` | The fields sent (`patch_domain`); its container stays, and a `container` field is refused | `domain_edited`: its apply, the Domain pass, and `sync_traefik_networks` (`request_traefik_networks`); tells the pages of its container's application and worker |
| DELETE `/domains/{id}` | Delete Domain (`delete_domain`) | `domain_deleted`: the Domain pass, which removes its route and records, which carry its id, and `sync_traefik_networks` (`request_traefik_networks`) |
| POST `/workers` | Worker (`add_worker` command): hostname and subdomain | Queues `add_worker`, which sets it up |
| PUT `/workers/{host}` | The fields sent of Worker `subdomain` and `builds` (`update_worker`), builds turned off deleting the worker's Build rows in the same transaction; refused while it is being removed | `worker_edited`: convergence (`request_convergence(host, changed=True)`), which also adds or removes the registry on a builds change; a new subdomain also requests the applies of its internal and TCP Domains, certificate renewal, and `sync_traefik_networks` (`request_traefik_networks`) |
| PUT `/settings/{s3,notifications}` | Setting `value`, the fields sent over the saved ones, after local validation (`Settings.set`) | `settings_saved`: the consumer installed from the saved snapshot, a visible check when configured, backup discovery for S3 |
| DELETE `/backups/{id}`, `<app>/volumes/{volume}/backups/{id}` | Backup `deleted_at` (`mark_deleted`) for a backup that was not completed; refused while one is queued or running | For a completed backup, queues `delete_archive` with its key and store; the task marks its rows deleted after archive deletion |

`<app collection>` is `/projects/{project}/applications`. The action routes (deploy, stop, delete, backup,
restore, reboot, resync and registry cleanup) enqueue without writing their target rows in the route, and POST `<app>/builds/{task_id}/cancel`
cancels that build only (`cancel_build`), writing nothing: a queued one is removed, a running one's cleanup settles
its Build row `cancelled`; worker removal marks its row
(`mark_removal`) first.
Pause/resume change only queue memory. `POST /settings/{section}/test` validates/tests provided values against
the provider without persisting them, as the task `test_<section>` (`request_test`): one per section, another
answered 409 while it is queued or running, each call with the short check timeouts. Its test message bypasses the
Notification table.

### Implicit model writes

These run as part of the initiating write, under that writer's scopes (or none). Sources:
[models and foreign keys](../app/services/db/models.py), [resource commands](../app/services/applications/commands.py),
[the commands' transaction](../app/services/db/writes.py).

```mermaid
%%{init: {"themeVariables": {"lineColor": "#ef4444"}, "themeCSS": ".marker { overflow: visible; } .arrowMarkerPath { stroke-width: 2px !important; } .edge-pattern-dotted { stroke-dasharray: 8 6 !important; }"}}%%
flowchart LR
    app["create_application /<br/>delete_application"] -->|"same transaction"| project["Recount Project<br/>application_count"]
    container["attach_container /<br/>detach_container"] -->|"same transaction"| count["Recount Application<br/>container_count"]
    delcontainer["Delete Container"] -->|"SQLite CASCADE"| cdomains["Delete its Domains"]
    delcontainer -->|"SQLite SET NULL"| cevents["ContainerEvent.container = null"]
    delworker["Delete Worker"] -->|"SQLite SET NULL"| wevents["WorkerEvent.worker = null"]
    delapp["Delete Application"] -->|"SQLite CASCADE"| owned["Delete its Volumes<br/>and Backup rows"]
    linkStyle default stroke:#ef4444,stroke-width:3px
```

`BaseModel.save` advances `updated_at`, and `only_save_dirty` writes only the fields a command changed
(`save_changes`). A command that changes membership recounts its counter from the rows in its own transaction; no
save hook or signal writes another row. Deleting a Project with applications, an Application with containers or a
Worker with containers is refused by its command first (and by `RESTRICT` keys). Query-level
updates, bulk inserts and deletes and SQLite FK actions run no `save`; deleting a container's Domains with it runs no
`Domain.save` and tells no page of its own: `detach_container` tells the container's pages, and the deletion requests
the Domain pass.

## Startup and other writers

### Startup

```mermaid
%%{init: {"themeVariables": {"lineColor": "#ef4444"}, "themeCSS": ".marker { overflow: visible; } .arrowMarkerPath { stroke-width: 2px !important; } .edge-pattern-dotted { stroke-dasharray: 8 6 !important; }"}}%%
flowchart TB
    entry["Entrypoint<br/>start userspace tailscaled"]
    key["Validate ENCRYPTION_KEY<br/>initialize the cipher"]
    database["Temp folder emptied<br/>Database opens data.db<br/>migration steps, schema check<br/>create Instance if absent<br/>running builds settled interrupted"]
    services["Initialize services<br/>task-log capture, reports, Tailscale,<br/>Settings.load_all, S3 and notifications installed,<br/>Certs, metrics sampler"]
    notice["Notifications.notify<br/>startup Notification"]
    bootstrap["setup_domain before serving<br/>Cloudflare connect + manager certificate<br/>external files/DNS; no model write"]
    serve["Start the API servers and the scheduler"]
    enqueue["start_work: request_startup<br/>workers' observation and paths, tunnel listing, containers' observation,<br/>renewal, the Domain pass, backup discovery, checks, release"]
    run["Dispatcher runs the tasks<br/>with their scopes"]

    entry --> key --> database --> services --> notice --> bootstrap --> serve --> enqueue --> run
    linkStyle default stroke:#ef4444,stroke-width:3px
```

The migration steps bring the database from its `user_version` to the models, and the schema check compares the
result with them, in one transaction that a failure rolls back whole; then the persistent Instance identity is created when
absent. Settings loading creates missing defined rows and fields and
removes undefined ones. This is synchronous boot work with no queue scope. Nothing dispatches until the scheduler
starts, and the startup requests are not a promise that those operations finish in that order.

Startup resets no container state, since none is stored in the database: the containers' observation reads each
record from its worker, and reconciliation recovers interrupted operations from those records. No build survives a
restart, so the Build rows left running are settled interrupted from the database alone before anything can start a
build. A platform restore
runs the migration steps, the schema check and settings loading again (it runs alone), replaces every configuration row, clears the
in-memory owners of the old configuration, settles the restored Build rows left running as interrupted before the
queue reopens, and requests the same startup work. Certificates, metric shards and log
shards are outside the platform backup.

Sources: [entrypoint](../app/entrypoint.sh), [process startup](../app/main.py),
[Manager initialization](../app/services/manager/__init__.py), [schema](../app/services/db/database.py),
[settings loading](../app/services/settings.py).

### Ingestion, threads and shared hooks

| Process / source | Cadence or trigger | Queue scopes | Writes |
| --- | --- | --- | --- |
| Telegraf report intake | Worker report interval, 10 s (`REPORT_INTERVAL_SECONDS`) | None | WorkerReports snapshots and metric peaks in memory; worker cached report/readiness. The pages of the containers a report changed are told and the containers' state Fact is checked, which appends a ContainerEvent (`health`, `observed`) and a notice for a status turning unhealthy or active again; readiness changes can enqueue discovery; no other main-DB rows. |
| Vector log intake | Worker batch, up to 10 s batching delay; pushes can also flush when full | None; `LOGS_EXECUTOR` | Request/application log shards, with FTS triggers for application lines; post-write size trimming can delete old lines. No main-DB rows. |
| Manager metric sampler | Service-owned daemon, every 5 s (`METRICS_SAMPLE_INTERVAL`) | None | In-memory minute peaks only; `flush_metrics` writes them |
| Task-log capture | Service-owned drain thread, on captured task log lines | None | `logs/tasks.db`; quiet-task lines released on failure; post-write size trimming |
| `mark` / `Logs.write_marker` | Deploy, stop, delete, a failed action, a reset, a recovery, a backup, a volume restore, a reboot | Caller retains scopes while awaiting `LOGS_EXECUTOR` | Application log shard; best-effort marker |
| `Notifications.notify` | Explicit call from an operation, startup, or a state Fact's callback (a worker going offline or back, a container's health turning unhealthy or back) | Caller scopes; none at boot | Notification row immediately with its key, its page's path recorded as the manager's full address, notification feed, then webhook dispatch on `NOTIFICATIONS_EXECUTOR`; an error or warning repeated within the window is only logged |
| Queue terminal hook | Completion, failure, supersession, cancellation or shutdown drain | No new scope; hook can run during enqueue/cancellation as well as task execution | Task history row/feed; quiet completion/cancellation omitted. Running/queued states are memory only |
| Lazy shard open | First metric/log access, including reads | Caller scopes or none | Create shard file, tables and indexes when absent; no main-DB rows |

Sources: [Telegraf route](../app/routes/telegraf.py), [Vector route](../app/routes/vector.py),
[metrics](../app/services/metrics/__init__.py), [task capture](../app/services/logs/tasks.py),
[log storage](../app/services/logs/store.py). Socket.IO loaders read state and emit it; they are not model writers.

## Model writer index

This is the reverse lookup: start with a model to find all its normal writers. **Platform restore can replace
every row below**, and a migration step can change every table. Shared timestamps and the implicit
writes above apply in addition to the listed fields.

| Model | Direct route writer | Queued / shared writer | Other writer |
| --- | --- | --- | --- |
| `Setting` | Settings PUT: merged `value` | Platform restore keeps the S3 value in use | `Settings.load_all` at boot and restore: row and field normalization |
| `Instance` | None | Platform restore installs the backup's, with a fresh `state_generation` | `Database.migrate` creates it if absent |
| `Worker` | Workers POST: the row; PUT: `subdomain`, `builds`; DELETE: `removing` | `remove_worker`: deletes the row through its command | Reachability, setup and readiness are memory, not columns |
| `GlobalEnv` | Env PUT: `env` (`patch_global_env`) | None | `Database.migrate` creates its one row if absent |
| `Project` | Project CRUD: configuration; import and clone (`import_project`) | None | `create_application`, `delete_application` and the imports recount `application_count` |
| `Application` | Application CRUD: configuration; the imports and clones | None | `attach_container` and `detach_container` recount `container_count`; no status column |
| `Container` | Create placement (`attach_container`) | Deploy, Stop and Delete write `intent` with `intent_params` as their tasks start (`record_intent`, replacing the ones before) and clear their own at their outcome (`settle_intent`); `delete_container`: deletes the row (`detach_container`); `observe_containers` clears an `intent` whose request is refused when asked again | Its lifecycle evidence is its record on the worker, held by `Containers`; no status column. Platform backup clears `intent` and `intent_params` |
| `Domain` | Domain CRUD through its commands, which derive the namespace worker and CORS policy | None: an apply's outcome and what it saw are memory (`Domains`) | Container deletion (`detach_container`) deletes its Domains by FK |
| `DomainCaller` | A Domain's create and edit, in its command's transaction (`callers`); making a Domain public drops them | None | A Domain's or an application's deletion deletes them by FK |
| `Volume` | Volume CRUD: name, mount path and backup schedule; the imports and clones | None | Application deletion cascades |
| `File` | File CRUD: mount path and content; the imports and clones | None | Application deletion cascades |
| `Backup` | Deletion of a backup not completed marks it (`mark_deleted`) | The backup tasks record their rows running as they start (`add_backups`, with optional `note`) and settle them (`settle_backups`); a Stop or Delete settles the container's running ones cancelled as its first step, even when it is then refused (`cancel_unfinished_backups`); note updates write `note` after updating `.meta.json` (`set_backup_note`); archive deletion marks rows deleted (`mark_deleted`); discovery, clear and retention insert, settle, update notes or delete (`apply_catalog`) | Application deletion cascades its Backup rows |
| `Build` | Turning a worker's builds off deletes its rows (`update_worker`) | `build` records its row running as it starts, its commit, and its end by task id (`begin_build`, `resolve_build`, `settle_build`); `discover_builds` deletes the worker's rows whose image is gone (`forget_builds`); `clean_registry` deletes the worker's rows of the digests it deleted (`forget_digests`); `purge_history` deletes the rows that ended without an image past retention (`purge_builds`) | Manager startup and a platform restore settle rows left running interrupted (`interrupt_builds`); application and worker deletion cascade |
| `ContainerEvent` | None | Container operations append (`record_container_event`), and the containers' state Fact appends a container's health changes; `purge_history` deletes past retention | Container deletion clears its link; platform backup and restore empty it |
| `WorkerEvent` | None | Worker operations and observed status changes append (`record_worker_event`); `purge_history` deletes past retention | Worker deletion clears its link; platform backup and restore empty it |
| `Notification` | None | `Notifications.notify` inserts; `purge_history` deletes past retention | Startup calls `notify`; summary/test dispatch creates no row |
| `Task` | None | Queue terminal hook inserts; `purge_history` deletes past retention | Pending-task cancellations can invoke hook on producer/shutdown thread |

## Consistency boundaries

These are useful places to check when changing a flow:

- **A scope is not a database lock.** Direct configuration writes and FK actions can overlap queued work. A deploy
  captures its input snapshot when it is requested; a Domain apply re-checks its workers and holds its
  outcome for the fingerprint it applied, so an edit during it is never certified by it. CRUD does not join these
  scopes.
- **Scopes are per resource.** A container's operations hold its own scope under its worker's; a worker's setup,
  reboot and removal hold the whole worker, excluding its containers', routes', discovery and certificate work there,
  while other workers go on. The restore holds no scope: the queue's restoring state refuses new requests and starts
  it alone once nothing runs or waits. Ingestion and the main API's routes are separate writers; the API gate counts each
  change it lets in, and the restore route refuses with 409 while any other change is in flight, so none overlaps `restoring` or the database install.
- **Inline work keeps its caller's scope.** `add_worker` and `reboot_worker` run `converge_worker` inline under
  `worker:<host>`; its preconditions and writes are assessed in that context.
- **Missing-target behavior varies.** A container's operations (Deploy, Stop, Delete, backups, volume restore) and a
  Domain's apply use `get_or_none` and return for a missing target; a restore whose backup or target volume is gone
  is refused with a `rejected` event. A uniform quiet-no-op policy is not implemented across all entity operations.
- **Archive deletion precedes catalog removal.** Backup DELETE keeps its row until its queued archive deletion
  succeeds; discovery lists pending deletions while their archives remain. Volume and Application deletion cascade
  their rows and queue `delete_volume_archives` for each deleted volume in the configured store (leaving archives in
  place only when no store is configured). Container and Domain deletion use separate follow-ups to remove routing
  artifacts.
- **Writes have different publication owners.** FK actions tell no page; the command that caused them does. Resource
  commands tell after their commit, the owners of memory (`Containers`, `Domains`, the worker list) when what they
  hold changes, and the queue's facts for running and queued work. See [pushed updates](backend.md#pushed-updates).
- **Operation state has several stores.** Pending and running tasks, worker readiness, Domain results and each
  container's last record read are memory; a container's lifecycle evidence is its record on its worker; `syncing`
  and a container's running and queued operations come from the queue. A synced Domain can be unavailable. A quiet
  task's absence from history is not evidence that no work ran.
- **Intervals and retries are separate.** The catalog's admission is explicit for each source: the minutely
  observations use DEDUP; Domain applies and discovery's publication use REPLACE on their own keys, and discovery
  requests no apply. A change must keep a follow-up for edits during I/O without creating a parent/child retry loop.

The diagrams describe the source's current behavior. For a change, follow both directions: trigger → scopes →
writer → follow-up, and model → every writer → publication. The linked source files make each edge inspectable.
