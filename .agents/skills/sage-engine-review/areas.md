# Engine areas

### Queue, updates and process

_The operation queue with its lanes, scheduler, locks, cancellation and stored tasks, the values derived from it and pushed to pages, and how Sage starts, pauses, resumes and stops. SSH commands are in "Worker connections and reports", and the platform restore that runs alone is in "Platform database and settings"._
_Files: `app/utils/`, `app/scheduler.py`, `app/main.py`, `app/api.py`, `app/api_health.py`, `app/services/manager/queue.py`, `app/services/manager/__init__.py`, `app/services/manager/platform.py`, `app/services/updates.py`, `app/services/base.py`, `app/services/history.py`, `app/routes/updates.py`, `app/routes/tasks.py`, `app/routes/info.py`, `app/routes/settings.py`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Worker connections and reports

_The pooled SSH connections, the commands, file copies and units run over them and how each ends, and what Sage observes of each worker: whether it answers, its address, its path and its reports. What a worker's setup writes is in "Worker setup and removal", and what its containers' state leads to is in "Container recovery"._
_Files: `app/services/tailscale.py`, `app/services/worker_reports.py`, `app/services/workers/state.py`, `app/services/workers/decisions.py`, `app/services/manager/workers.py`, `app/utils/cancel.py`, `app/utils/common.py`, `app/api_ingest.py`, `app/routes/telegraf.py`, `app/templates/worker/file`, `app/templates/worker/telegraf/`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Container operations

_What a user asks of a container and its application's containers together: Deploy, Stop, Delete and the acknowledgement of a restore, from the request and its stored intent to the runtime, files and record on the worker. Work that Sage starts by itself is in "Container recovery", backups and restores are in "Volume backups and restores", and the image's build is in "Builds and registries"._
_Files: `app/services/manager/containers.py`, `app/services/manager/lifecycle.py`, `app/services/containers/`, `app/services/applications/deploy_input.py`, `app/routes/containers.py`, `app/templates/worker/application/compose.yml`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Container recovery

_What Sage does about a container by itself: observing its state, reading and listing records, recovering an operation that was cut off, resetting one that contradicts its record, starting it after its worker or Docker restarted, recording a crash, asking again for what was asked, and removing orphans. The operations asked again are in "Container operations", and the pause of a scheduled backup is in "Volume backups and restores"._
_Files: `app/services/manager/containers.py`, `app/services/manager/lifecycle.py`, `app/services/containers/`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Volume backups and restores

_Manual and scheduled backups of a container's volumes and restores into them: the pause and return of the container, the scripts on the worker, the restore's incident, schedule slots and each backup's status. What happens to an archive once it is written is in "Backup store", and the recovery of a backup or restore that was cut off is in "Container recovery"._
_Files: `app/services/manager/backups.py`, `app/services/manager/lifecycle.py`, `app/services/backups/commands.py`, `app/services/backups/decisions.py`, `app/services/backups/keys.py`, `app/services/backups/metadata.py`, `app/routes/volumes.py`, `app/templates/worker/application/backup.sh`, `app/templates/worker/application/restore_stage.sh`, `app/templates/worker/application/restore_apply.sh`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Backup store

_The objects in the S3 store and the rows that mirror them: notes, downloads, discovery, retention, deletion of one archive, of a deleted volume's or of all, and the sessions that reach the store. Writing a volume's archive is in "Volume backups and restores", and the platform's backup is in "Platform database and settings"._
_Files: `app/services/manager/backup_catalog.py`, `app/services/backups/`, `app/services/s3.py`, `app/routes/backups.py`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Builds and registries

_The builds of Git applications and the images in the build workers' registries: choosing a worker, building and pushing, cancelling, settling a build's row, asking again for one that was cut off, finding images gone and cleaning the registry. Pulling an image is in "Container operations"; repairing the registry's service and pruning a worker's unused images are in "Worker setup and removal"._
_Files: `app/services/manager/builds.py`, `app/services/builds/`, `app/services/containers/commands.py`, `app/templates/worker/application/build.sh`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Worker setup and removal

_Everything that changes a worker as a whole: adding, setting up, editing, restarting and removing it, repairs of its stack and registry service, its firewall, stamps, temp folder and unused images. The networks, routes, certificates and discovery files that follow its setup are in "Worker routing", its registry's images are in "Builds and registries", and how Sage learns that it answers is in "Worker connections and reports"._
_Files: `app/services/manager/workers.py`, `app/services/workers/`, `app/routes/workers.py`, `app/templates/worker/docker-compose.yml`, `app/templates/worker/worker.env`, `app/templates/worker/firewall/`, `app/templates/worker/registry/`, `app/templates/worker/telegraf/`, `app/templates/worker/vector/`, `app/templates/worker/traefik/traefik.yml`, `app/templates/worker/traefik/config.yml`, `app/templates/worker/traefik/registry.yml`._
_Last reviewed: `c29f7d81` (2026-12-25)._

### Worker routing

_What Traefik serves on each worker: its networks and their aliases, the Domains' routing files, the discovery files, the copies of the certificates, and what is observed of each. DNS records, tunnels and the issue of certificates are in "Cloudflare and certificates", and Traefik's own configuration is in "Worker setup and removal"._
_Files: `app/services/manager/domains.py`, `app/services/manager/discovery.py`, `app/services/manager/certificates.py`, `app/services/manager/workers.py`, `app/services/workers/state.py`, `app/services/workers/decisions.py`, `app/services/domains/`, `app/templates/worker/traefik/`._
_Last reviewed: `89b736c0` (2026-12-25)._

### Cloudflare and certificates

_The Cloudflare zone and account, whoever writes to them: DNS records of Domains, workers, discovery and certificate challenges, tunnels and their health, and the connection; and the certificates on the Manager, from their names to their issue, renewal and retirement. Their copies on workers are in "Worker routing"._
_Files: `app/services/cloudflare.py`, `app/services/certs.py`, `app/services/manager/certificates.py`, `app/services/manager/domains.py`, `app/services/manager/workers.py`, `app/services/domains/config.py`, `app/services/domains/state.py`._
_Last reviewed: `89b736c0` (2026-12-25)._

### Platform database and settings

_The Manager's database as a whole: its backup, its restore with everything in memory that has to follow, its migrations, copies and shared write rules; and the settings sections, their saves, checks and tests. Edits of single resources are in "Configuration edits", and the queue's side of a restore is in "Queue, updates and process"._
_Files: `app/services/manager/platform.py`, `app/services/manager/settings.py`, `app/services/settings.py`, `app/services/db/`, `app/services/backups/decisions.py`, `app/utils/archive.py`, `app/utils/db.py`, `app/routes/backups.py`, `app/routes/settings.py`._
_Last reviewed: `89b736c0` (2026-12-25)._

### Configuration edits

_Direct edits by the user that commit in the request: projects, applications, volumes, files, the global env, Domains and a container's row, with their import, export and clone, what they check first and what they wake after. A worker's edit is in "Worker setup and removal", settings are in "Platform database and settings", and the work that follows an edit is in the area of what it changes._
_Files: `app/services/applications/`, `app/services/domains/commands.py`, `app/services/domains/updates.py`, `app/services/manager/backup_catalog.py`, `app/services/db/writes.py`, `app/services/db/models.py`, `app/values/`, `app/routes/projects.py`, `app/routes/applications.py`, `app/routes/volumes.py`, `app/routes/files.py`, `app/routes/env.py`, `app/routes/domains.py`, `app/routes/containers.py`._
_Last reviewed: `89b736c0` (2026-12-25)._

### Logs, metrics and notices

_The stores beside the database and what is only told: application, request and task logs, metrics and their files, event history, notices and their channels, the daily summary, the release check, and the daily cleanup of these. Which tasks are stored, and how, is in "Queue, updates and process", and what the workers' reports say of their state is in "Worker connections and reports"._
_Files: `app/services/logs/`, `app/services/metrics/`, `app/services/notification.py`, `app/services/releases.py`, `app/services/history.py`, `app/services/manager/summary.py`, `app/services/manager/platform.py`, `app/routes/vector.py`, `app/routes/requests.py`, `app/routes/notifications.py`, `app/templates/worker/vector/`._
_Last reviewed: `89b736c0` (2026-12-25)._
