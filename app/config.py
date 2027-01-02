"""Locations, endpoints, timings and the running version, shared by the backend. Modules read a value as `config.NAME`
where it is used, never `from config import NAME`, so a test can override one attribute."""
import os
from pathlib import Path

DATA_DIR = Path("/app/data")
DB_PATH = DATA_DIR / "data.db"
# The manager's temporary files, emptied at boot.
TMP_DIR = DATA_DIR / "tmp"
STATIC_DIR = Path("/app/static")
TEMPLATES_DIR = Path(__file__).parent / "templates"
WORKER_HOME_DIR = "/opt/sage"
# Everything temporary Sage writes on a worker, removed whole by the daily cleanup.
WORKER_TMP_DIR = f"{WORKER_HOME_DIR}/tmp"
CGROUP_ROOT = Path("/sys/fs/cgroup")

VERSION = (Path(__file__).parent / "VERSION").read_text().strip()

CLOUDFLARE_API_URL = "https://api.cloudflare.com/client/v4"
ACME_DIRECTORY = "https://acme-v02.api.letsencrypt.org/directory"
ACME_PROFILE = "tlsserver"
LATEST_RELEASE_URL = "https://api.github.com/repos/v31-dev/sage/releases/latest"
RELEASE_PAGE_URL = "https://github.com/v31-dev/sage/releases/tag/v{version}"

# The manager's servers listen on loopback only: tailscaled (userspace networking) delivers the tailnet's connections
# there, and nothing on the container's own network reaches them.
LISTEN_HOST = "127.0.0.1"
HTTPS_PORT = 443
HTTP_PORT = 80
# The workers' Telegraf and Vector configurations name this port too.
INGEST_PORT = 9001
# Development's plain-HTTP API, behind the dev Traefik in the same network namespace.
DEV_API_PORT = 9000
# The one server on the container's own network, for a platform's health probe and Docker's HEALTHCHECK: it answers only
# that the process runs.
HEALTHCHECK_PORT = int(os.getenv("HEALTHCHECK_PORT") or 8080)

# How long what Sage keeps on its host and the workers is kept: logs, metrics, events, notifications, task history,
# restore safety copies and unused images (the daily cleanup).
RETENTION_DAYS = 14
# How long the platform and volume backups in S3 are kept; the UI, the README and the docs name it.
BACKUP_RETENTION_DAYS = 60
# How many of the newest platform backups, and of each volume's from each container, stay in S3 however old they are.
BACKUPS_ALWAYS_KEPT = 3
# How long S3 keeps the platform backups the schedule takes, several a day.
AUTOMATIC_PLATFORM_BACKUP_RETENTION_DAYS = 14
# A schedule's slot takes a platform backup though nothing changed once the newest is this old, so that one is always kept.
PLATFORM_BACKUP_MAX_AGE_HOURS = 24
# How long the copy of `data.db` a boot takes before migrating it (`data.db.migration-<version>`) is kept.
MIGRATION_COPY_RETENTION_DAYS = 90

# The Socket.IO connection: the first change starts this wait, and the topics that depend on the changes made within it
# are recomputed together once it ends.
UPDATES_COALESCE_SECONDS = 3
# The server pings every connection this often, and drops one that does not answer within the timeout.
UPDATES_PING_INTERVAL_SECONDS = 10
UPDATES_PING_TIMEOUT_SECONDS = 10

# Log size limits. A container's logs, or the task logs, are trimmed, oldest lines first, when their data passes
# LOG_SHARD_MAX_BYTES, and all the logs when together they pass the smaller of LOG_TOTAL_MAX_BYTES and
# LOG_TOTAL_MAX_DISK_SHARE of the data volume. A trim leaves LOG_TRIM_TO_SHARE of the limit and keeps each file's newest
# LOG_KEEP_NEWEST_ROWS lines. Sizes are checked after a write at most every LOG_SIZE_CHECK_SECONDS, and lines go
# LOG_TRIM_BATCH_ROWS at a time. After lines are deleted, a file bigger than LOG_SHARD_VACUUM_RATIO times
# the data left in it is rewritten: merging the full-text index alone leaves one up to 1.6 times its data.
LOG_SHARD_MAX_BYTES = 256 * 1024 * 1024
LOG_TOTAL_MAX_BYTES = 2 * 1024 * 1024 * 1024
LOG_TOTAL_MAX_DISK_SHARE = 0.10
LOG_TRIM_TO_SHARE = 0.9
LOG_KEEP_NEWEST_ROWS = 1000
LOG_SIZE_CHECK_SECONDS = 30
LOG_TRIM_BATCH_ROWS = 10000
LOG_SHARD_VACUUM_RATIO = 2

# The most rows a list route (an application's logs, the requests, the finished tasks) returns, and what it returns
# when a view does not ask for fewer.
LIST_MAX_ROWS = 1000

# Cloudflare network errors, rate limits and server errors are retried after these delays (seconds).
CLOUDFLARE_RETRY_DELAYS = (1, 2)
# S3 deletes are retried after these delays (seconds), and S3 requests wait at most these connect/read timeouts.
S3_RETRY_DELAYS = (1, 2)
S3_CONNECT_TIMEOUT_SECONDS = 15
S3_READ_TIMEOUT_SECONDS = 60
# A settings section's checks against its provider, an explicit Test's and the scheduled one's: each call waits at most
# this long (seconds) and is retried after these delays.
SETTINGS_TEST_TIMEOUT_SECONDS = 5
SETTINGS_TEST_RETRY_DELAYS = (1,)
# A notice is sent to each channel's webhook, and the heartbeat to its address, within this long (seconds), and once
# more after each of these delays when that fails in a way that clears by itself.
NOTIFICATION_TIMEOUT_SECONDS = 5
NOTIFICATION_RETRY_DELAYS = (2,)
# A cold start without a certificate retries before giving up (seconds).
STARTUP_RETRY_DELAYS = (60, 240, 960)
# A schedule's slot is taken by any backup of the same container's volume, or of the platform, this close to it (seconds).
BACKUP_SLOT_BUFFER_SECONDS = 300
# Default repeat window in seconds for warnings and errors matching by type, key and template.
# A success clears the window for its key.
NOTIFICATION_REPEAT_WINDOW_SECONDS = 900
# How long a container has to have been exited, with the same Docker running, to have crashed: as Docker or the worker
# shuts down, a last report can list what they stopped. Docker gives each container 10 seconds to end.
CRASH_SETTLE_SECONDS = 60
RENEWAL_THRESHOLD_DAYS = 7
DNS_PROPAGATION_TIMEOUT = 180
DNS_POLL_INTERVAL = 5
FINALIZE_TIMEOUT_SECONDS = 180

DISCOVERY_CACHE_SECONDS = 30

# The manager samples its own usage every few seconds and reports the per-minute peak
METRICS_SAMPLE_INTERVAL = 5
# Peak usage as a percentage of capacity. Load is the five-minute average per worker core.
RESOURCE_WARNING_PERCENT = 70
# An application container's peak memory as a percentage of its own limit, which is often set close to its use.
CONTAINER_MEMORY_WARNING_PERCENT = 90

# Telegraf on a worker gathers and pushes a report this often. The port-9001 server keeps an
# idle connection longer than that (uvicorn's 5 s default would close it between reports). A
# report is refused above REPORT_MAX_BYTES once decompressed.
REPORT_INTERVAL_SECONDS = 10
REPORT_KEEP_ALIVE_SECONDS = 30
REPORT_MAX_BYTES = 8 * 1024 * 1024
# A push of logs from a worker's Vector is refused above this; Vector's batches are capped at half of it.
LOG_INTAKE_MAX_BYTES = 8 * 1024 * 1024

# A worker's report is current for this long after it arrived.
REPORT_STALE_SECONDS = 30
# The snapshots kept for each worker, newest last.
REPORT_HISTORY_SIZE = 5
# Readings are held in memory this long before they are written, so a replay of a worker's Telegraf buffer after the
# manager was away (10,000 metrics: about an hour at a worker's fewest metrics a gather) keeps every minute of it.
METRICS_HELD_MINUTES = 60
# Each container's folder is sized by reading through it, so seldom and with a limit.
DISK_MEASURE_INTERVAL_SECONDS = 3600
DISK_MEASURE_TIMEOUT_SECONDS = 600
# After the manager starts, a worker that has not reported yet is not called not ready for this long.
REPORT_STARTUP_GRACE_SECONDS = 60
# A fact not known yet holds back the others for this long at most: a discovery name still not known is offline after it.
UNKNOWN_HOLD_SECONDS = 120
# The names of unknown senders remembered so that each is logged once.
REPORT_UNKNOWN_LIMIT = 100
# A worker's newest minute of metrics is shown in the worker list while it began less than this long ago: a minute is
# written by the first minutely flush after it ends, so a worker that reports has one that began at most about 2
# minutes ago.
WORKER_METRICS_STALE_SECONDS = 180

# The services of the worker stack, which `docker compose up -d` starts and which are also the names of their
# containers, each with whether it is essential: a worker is not ready while an essential service is down, since they
# serve its traffic (Traefik, the tunnels) or send the reports its readiness is decided from (Telegraf). One that is not
# essential is started again when it is down, but doesn't take the worker out of service.
WORKER_STACK_SERVICES = {"traefik": True, "vector": False, "telegraf": True, "cloudflared": True, "cloudflared-discovery": True,
                         "registry": False}
# The services of the worker stack that only a worker enabled for builds runs.
BUILD_STACK_SERVICES = ("registry",)
# The systemd slice every application container runs in, capped at the worker's memory less this reserve, which the
# host and the stack keep.
APPLICATIONS_SLICE = "sage-apps.slice"
WORKER_MEMORY_RESERVE_MB = 512

# The account's tunnels are listed every minute; a tunnel's health is not known once they have not been listed for
# this long.
TUNNEL_LISTING_STALE_SECONDS = 240
# A worker is offline after this many checks in a row went unanswered (about a minute).
OFFLINE_AFTER_MISSED_CHECKS = 2
# How long to wait for a worker's SSH banner.
SSH_BANNER_TIMEOUT_SECONDS = 3
PING_TIMEOUT_SECONDS = 3
# How long to look on one machine for a copy of the platform's configuration.
CONFIG_COPY_LOOK_SECONDS = 60

# A requested reboot is verified (a new boot of the worker, set up again and ready) within this, its boot looked at this
# often.
WORKER_REBOOT_LIMIT_SECONDS = 300
WORKER_REBOOT_POLL_SECONDS = 10

# How long to keep a check for a restart requested by system updates.
WORKER_RESTART_CHECK_HOURS = 12

# A worker that is set up and has a service of its stack down, or is silent for this long, gets the services not
# running started, at most once per cooldown.
WORKER_STACK_SILENCE_SECONDS = 60
WORKER_STACK_REPAIR_COOLDOWN_SECONDS = 60
# A worker whose setup failed or was refused is set up again at most this often while it answers.
WORKER_SETUP_RETRY_SECONDS = 300

# Opening a session and getting the worker's acknowledgement, including for cleanup commands.
SSH_COMMAND_START_SECONDS = 30
# A command on a worker is wrapped in `timeout`, which stops it at its deadline and, if it
# ignores that, kills it this many seconds later. The manager waits this much longer than the
# deadline before it gives up on a worker that answers nothing.
COMMAND_KILL_AFTER_SECONDS = 5
COMMAND_WAIT_GRACE_SECONDS = 15
# A Git application's image build on its build worker, and an image's pull before a container is stopped.
BUILD_TIMEOUT_SECONDS = 1800
PULL_TIMEOUT_SECONDS = 900
# A build's resolution of its Git ref to a commit, and a look at a registry.
GIT_RESOLVE_TIMEOUT_SECONDS = 120
REGISTRY_CHECK_TIMEOUT_SECONDS = 60
# The daily housekeeping: a worker's images created and build cache last used longer ago than this, and no container
# uses, are pruned; the prune and a registry's garbage collection get these timeouts.
WORKER_PRUNE_AFTER_HOURS = 168
WORKER_PRUNE_TIMEOUT_SECONDS = 600
REGISTRY_COLLECT_TIMEOUT_SECONDS = 600
# A container's `docker compose up --wait` (its start and health check), and its `down`, `stop` or `start`.
CONTAINER_UP_TIMEOUT_SECONDS = 900
CONTAINER_DOWN_TIMEOUT_SECONDS = 60
# A volume's archive and upload on its worker, or its download and unpacking.
BACKUP_TIMEOUT_SECONDS = 900
# A shell opened with a container's copied shell command exits after this long idle at its prompt (`TMOUT`).
SHELL_IDLE_SECONDS = 900
# How long to wait for a closed SSH connection to finish closing.
SSH_CLOSE_WAIT_SECONDS = 5

# UI download presigned link expiry
BROWSER_LINK_SECONDS = 60
# A worker's upload or download presigned link expiry
WORKER_LINK_SECONDS = BACKUP_TIMEOUT_SECONDS + 60
