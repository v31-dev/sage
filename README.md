# sage

Sage is a lightweight single-user micro-PaaS for running and managing Docker-based applications across a small set of machines. It uses Tailscale for node connectivity, Cloudflare for domains, DNS and public apps, Traefik for ingress, and a web UI for day-to-day operations.

Detailed technical and development-oriented material lives in [`docs/`](docs/).

## Table of Contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Features](#features)
- [Usage](#usage)
- [More Docs](#more-docs)

## Overview

Sage is built around a manager node that coordinates one or more worker nodes over a private Tailscale network.

- The manager provides the API and web UI.
- Workers run application containers and supporting edge services.
- Cloudflare provides the domain: DNS, a tunnel on each worker for public apps, and the
  DNS-01 validation for Let's Encrypt certificates.
- Traefik on each worker routes its names to its own containers.
- Metrics and logs are collected centrally for visibility and troubleshooting.
- Backups can be stored with S3-compatible object storage.

Sage is designed for small, practical self-hosted deployments rather than large-cluster orchestration. It runs web
services and the databases and caches they use, each application one image in an isolated network; it does not run
Compose stacks or tools that need the host's network, devices or Docker socket (see
[Scope](docs/architecture.md#scope)).

## Architecture

At a high level, Sage has three main layers:

- A manager service that stores platform state, coordinates deployments, and exposes the UI and API
- Worker nodes that run applications, ingress, and supporting runtime services
- Shared platform integrations for networking, DNS, metrics, logs, and backups

The manager-to-workers model over Tailscale is the core operating pattern.

For deeper architecture details, see [docs/architecture.md](docs/architecture.md).

## Features

- Manage projects, applications, containers, domains, volumes, config files, workers, settings, backups, and notifications
- Deploy applications from Docker images or Git repositories (private repos via a `GIT_AUTH_TOKEN` build secret, private registries via `DOCKER_AUTH_CONFIG`, both able to refer to a token kept once in the global env)
- Stop and delete deployed workloads
- Copy a command that opens a shell in a running container from your own terminal, over Tailscale SSH
- Route public and internal traffic through generated Traefik configuration
- Add workers from your tailnet and bootstrap them over Tailscale
- Collect worker and container metrics
- Ingest and search container logs
- Create and restore platform and application backups
- Export a project or an application as a file and import it into this or another Sage, or clone one within Sage:
  its configuration with its variables' keys, without their values or its volumes' data

## Usage

### Manager

The manager is a single container image, `ghcr.io/v31-dev/sage`. It runs anywhere that
runs a container with a persistent volume. It joins your tailnet as its own node, so it
needs no published ports, public URL, host Tailscale or TUN device.

It needs:

- `TS_AUTH_KEY` — a Tailscale auth key for the manager's node. Create it **tagged** (the
  tag becomes the manager's tag) and **not ephemeral**. It is only used while the node has
  no tailnet identity yet (first boot, or after its state is lost). If the node can't join
  the tailnet with it (an invalid or expired key), the container exits at once with a
  `[CRITICAL]` line.
- `TS_NAME` — the manager's tailnet machine name, also its name inside Sage.
- `DOMAIN` — a domain whose DNS is on Cloudflare: its zone must be active (the registrar
  lists Cloudflare's nameservers). Apps get addresses under it, and the UI is served only at
  `https://<TS_NAME>.core.<DOMAIN>`.
- `CLOUDFLARE_API_TOKEN` — a user API token, created under
  [My Profile › API Tokens](https://dash.cloudflare.com/profile/api-tokens) (account-owned
  tokens are not supported), with Account › Cloudflare Tunnel › Edit and Zone › DNS › Edit,
  and nothing else. Limit it to the account and to the one zone of `DOMAIN`. It must see
  only one active zone for `DOMAIN`; Sage uses the account that holds that zone.
- `ENCRYPTION_KEY` — encrypts secrets in the database, platform backups and volume
  backups. Generate a different key for each independent Sage instance, including
  production and development, with `openssl rand -base64 32 | tr '+/' '-_'`. Keep it with
  your S3 credentials: backups can't be restored without it. It can't change after the
  first boot: Sage refuses to start with a different key. To use another key, wipe the
  volume and start again. Restoring a backup needs the key it was made with, so recovering
  onto a new volume means starting with the original key.
- A persistent volume at `/app/data` on a local disk, not a network filesystem (NFS, SMB or object storage mounted
  through FUSE): its SQLite database can't run safely over one.
- Exactly one running instance.
- A stop grace period of a few minutes. On a stop signal Sage starts no new work and stops
  running tasks cleanly, resuming or recovering interrupted work at the next start. It lets
  finish what shouldn't be cut off: a platform restore, a volume restore that is replacing
  files, and a deploy that has begun to stop the old version. Docker's default is 10 seconds
  before it kills the container.
- No other init in the container: Sage's own has to be process 1, so leave out `--init` (`init: true` in
  Docker Compose).

Optional:

- `HEALTHCHECK_PORT` — the port of its health check, `GET /health`, the one thing it serves on
  the container's own network (default `8080`). Point a platform's health check there; it
  answers from the first second, while the first start's setup can take minutes. The image's
  Docker health check uses it too.

`.env`:

```bash
TS_AUTH_KEY=tskey-auth-...
TS_NAME=sage
DOMAIN=example.com
CLOUDFLARE_API_TOKEN=...
ENCRYPTION_KEY=...
```

Leave the values unquoted: `docker run --env-file` keeps quotes as part of the value.

With `docker run`:

```bash
docker run -d --name sage --restart unless-stopped --stop-timeout 300 \
  --env-file .env \
  -v sage-data:/app/data \
  ghcr.io/v31-dev/sage:latest
```

With Docker Compose:

```yaml
services:
  sage:
    image: ghcr.io/v31-dev/sage:latest
    restart: unless-stopped
    stop_grace_period: 5m
    env_file: .env
    volumes:
      - sage-data:/app/data

volumes:
  sage-data:
```

`latest` follows the newest release. Pin a release tag (`ghcr.io/v31-dev/sage:<version>`,
see the [GitHub releases](https://github.com/v31-dev/sage/releases)) to control when you upgrade.

On start, before serving anything, Sage sets up Cloudflare (the platform's tunnel and the
manager's DNS record) and gets the manager's certificate from Let's Encrypt. A first start can take
a few minutes; once Sage serves, its log says `Sage is ready at https://<TS_NAME>.core.<DOMAIN>`. If Cloudflare is unreachable or answers with a server error, Sage retries
for about 20 minutes and then exits, and its log says why. A token Cloudflare rejects, or a
domain the token can't use, exits at once with the reason. With a certificate from an
earlier start, it serves even while the Cloudflare setup fails, and tries again every two minutes; until then, worker
setup, domains and certificates wait. Sage also puts back the platform's tunnel and the manager's record if they are
changed or deleted in Cloudflare.

`unless-stopped` restarts Sage after a crash and after a host reboot, without limit. A
start that keeps failing then loops, which Let's Encrypt tolerates: failed validations are
capped at 5 per hour, Sage stops immediately once it is rate limited, and Let's Encrypt
doesn't ban addresses. If you'd rather it give up, `restart: on-failure:5` (`--restart
on-failure:5`) stops after 5 failed starts, but Docker doesn't restart `on-failure`
containers after a host reboot, so you then start Sage by hand.

### Tailnet

Enable MagicDNS: the manager reaches workers by name. The UI's address,
`<TS_NAME>.core.<DOMAIN>`, is a Cloudflare DNS record pointing at the manager's tailnet
IP, so it only works from the tailnet. Plain `http://<TS_NAME>` redirects to it.

**Sage has no login or access control of its own.** Anyone who can reach the manager over
the tailnet can use the UI and API, including reading the stored S3 keys and Discord and
Slack webhooks. The tailnet policy is the only gate: restrict who can reach the manager,
and never expose it outside the tailnet (no published ports, no public URL). The
manager refuses requests that another site's page sends through the browser of a tailnet
device ([Requests From Other Sites](docs/architecture.md#requests-from-other-sites)).

In the tailnet policy, give the manager and the workers their own tags (the examples use
`tag:sage` and `tag:sage-worker`) and allow the traffic Sage uses. Anything not allowed is
unreachable; tailnet traffic reaches every port the manager container listens on.

```jsonc
{
  "tagOwners": {
    "tag:sage":        ["autogroup:admin"],
    "tag:sage-worker": ["autogroup:admin"]
  },
  "acls": [
    // Your devices → the manager UI (443; 80 only redirects to it)
    {"action": "accept", "src": ["autogroup:member"], "dst": ["tag:sage:80,443"]},
    // Workers → the manager: Telegraf's reports and Vector's logs
    {"action": "accept", "src": ["tag:sage-worker"], "dst": ["tag:sage:9001"]},
    // Manager → workers: SSH (Tailscale SSH)
    {"action": "accept", "src": ["tag:sage"], "dst": ["tag:sage-worker:22"]},
    // Internal and TCP app domains (*.<subdomain>.int), internal discovery and the registries of workers that run
    // builds, served by workers
    {"action": "accept", "src": ["autogroup:member", "tag:sage-worker"], "dst": ["tag:sage-worker:443,8443"]},
    // Optional, for a container's shell: your admins' devices → workers: SSH
    {"action": "accept", "src": ["autogroup:admin"], "dst": ["tag:sage-worker:22"]}
  ],
  "ssh": [
    // Tagged sources must use "accept" (not "check")
    {"action": "accept", "src": ["tag:sage"], "dst": ["tag:sage-worker"], "users": ["root"]},
    // Optional, for a container's shell: sign in again before a root session on a worker
    {"action": "check", "src": ["autogroup:admin"], "dst": ["tag:sage-worker"], "users": ["root"]}
  ]
}
```

A worker enabled for builds (on its page's Edit) also serves a registry: to itself on its loopback
(`127.0.0.1:5000`), and to the other workers on 443 at `registry.<subdomain>.int.<DOMAIN>`, which they pull from: like
the internal domains, it answers tailnet addresses only, and it has no login of its own. `registry` can't be the name of an internal or TCP domain. A Git
application is deployed only while a worker enabled for builds is online: one of them builds its image (one of its
targets when it can), and its containers pull it from there.

Open a shell, in a running container's menu, gives a command to run in your own terminal: `tailscale ssh` to the
container's worker as root, then `docker exec` into the container, as its user. It works only from a device the
policy allows SSH to the workers, as the two optional rules give your tailnet's admins; leave them out and no device
can use it. `check` asks you to sign in again before a session, every 12 hours by default (`checkPeriod`). Anyone who
reaches the UI can copy the command, but only those devices can run it. The shell exits after 15 minutes idle, and
ends when the container is deployed, stopped or deleted.

### Workers

A worker is a Linux machine with systemd, nftables (`nft`) and Docker (including the Compose
plugin) that joins the tailnet with Tailscale SSH enabled; a worker enabled for builds also needs Docker's Buildx plugin,
`git` and `curl`, and one whose volumes are backed up `curl`:

```bash
tailscale up --ssh --auth-key=tskey-auth-...   # a key tagged tag:sage-worker
```

The tag is for the tailnet policy above, which lets the manager reach the machine; Sage does
not read it. Sage turns off Tailscale's source NAT on its workers
(`--snat-subnet-routes=false`), so applications see their tailnet clients' addresses
([Client Address](docs/architecture.md#client-address)); a later
`tailscale up` on a worker has to name that flag too. Add the machine on the Workers page by
its name in Tailscale or its IP: Sage checks that it answers, then sets it up over SSH. In Sage a worker has a subdomain, given when
it is added, which its internal names are under (`<name>.<subdomain>.int.<DOMAIN>`). A new
worker gets its own certificate and private key; changing its subdomain replaces only that
certificate. Workers share a separate certificate for internal discovery. Certificates use
45-day validity and renew with seven days remaining. The worker's page shows each certificate's
status and applied expiry separately; Settings → Cloudflare shows the full inventory and any issuance or
retirement errors. See [Certificate Lifecycle](docs/architecture.md#certificate-lifecycle) for cleanup and rate limits.
Deleting a worker stops
Sage's services on it and removes Sage's files from it, with any container a Force Delete left there. A worker with containers can't be deleted: delete its
containers first, which deletes their domains, even when it is offline. A worker that is
offline or broken is removed from Sage only; its VM has to be cleaned up by hand. A container deleted while its worker is
offline (**Force Delete**) is removed from the worker too once the worker is back online, with its volumes' data unless that is from
before a platform restore: then it is listed under **Kept Data** on the worker's page.
Adding a worker again that this Sage managed before deletes the containers still on it that Sage no longer has, with
their volumes' data, but for those from before a platform restore, which are only stopped.

A worker records which Sage manages it, and which of its workers it is. A machine set up as one worker is refused under
another name while the first is still in Sage, so that the first one's data isn't lost: give the machine its old name
back, or delete the first worker. A worker whose
name in Tailscale is another machine's, or whose machine was renamed, is **broken**: Sage does nothing on it until its own
machine has the name back. To replace a machine, give the new one the worker's name in Tailscale and press **Repair** on
the worker's page, then restore its volumes and deploy. Several Sages can share a tailnet when each has its own
domain, S3 path and workers: a machine that another Sage manages is refused, and has to be
deleted from that Sage first. Give each Sage its own tags in the tailnet policy if one must not
reach the other's workers.

Workers are meant to be dedicated to Sage: a hardened, bare VM with Docker and nothing else
running on it. The manager has no such requirement: it runs on a laptop, a VM or a PaaS that
gives it what [Manager](#manager) lists.

### Sizing

Sage is meant for one domain with about 10 workers and 50 applications; another domain or
landscape runs its own Sage. The smallest recommended machine, for the manager and for each
worker, is 1 GB of memory and 1 core. Give a machine more as its applications and logs grow.

### First steps

Once Sage is up, the UI is at `https://<TS_NAME>.core.<DOMAIN>`. S3 (backups) and
notifications are optional and set in the UI. To be told when the manager itself stops, set a
[heartbeat](docs/architecture.md#heartbeat) there for a monitoring service outside Sage.

An application is reached at the names you give its containers on its page: a public
name `<name>.<DOMAIN>`, or an internal one `<name>.<subdomain>.int.<DOMAIN>` (tailnet only, on
its worker). Names that share a service are listed together for clients that choose one, at
`https://discovery.<DOMAIN>/?service=<service>` (public) or
`https://discovery.int.<DOMAIN>/?service=<service>` (internal), in the `Sage-Endpoints`
header, with an online flag for each name; [Domain Types](docs/architecture.md#domain-types) has the details.
Each HTTP Domain can [allow frontend origins](docs/architecture.md#allowed-origins) for browser API requests, and
each application sends strict [security headers](docs/architecture.md#response-headers) it can loosen.
The [client guide](docs/discovery.md) shows how to discover a backend service, probe its replicas and choose one.

Sage lists the backups already in the S3 bucket and path when you save the S3 settings,
at startup and from Discover backups on the Backups page. Backups, of the platform and of
volumes, are deleted from S3 after 60 days. Sage backs itself up every 3 hours when something changed, at least once
a day, and before a platform restore; these are kept for 14 days. The newest 3 usable platform backups and the newest 3
usable backups of each volume from each container stay until you delete them. Deleting a volume or application keeps its S3 backups
unless you select **Also delete the S3 backups**. Only a running Sage deletes
backups.

| To | Use |
| --- | --- |
| Recover a Sage that was lost | the backups it takes by itself, of the platform and on each volume's schedule |
| Stop Sage and come back later | a platform backup and volume backups taken by hand just before, with `ENCRYPTION_KEY` |
| Move projects to another Sage | [export and import](docs/architecture.md#project-and-application-export-import-and-clone), which leave out variables' values, volume data, Domains' callers and workers |

**Only restore a platform backup to recover the same Sage instance.** The restore brings
back the instance ID and worker registrations. Two managers with that ID can both stop
containers and delete volume data on the same workers. To move configuration between
environments, use [project or application export and import](docs/architecture.md#project-and-application-export-import-and-clone).

On an existing installation, restore its own backup from the Backups page. To recover
onto a new volume, first make sure the old manager is stopped and cannot restart.
Start the replacement with the original `ENCRYPTION_KEY` and `DOMAIN`, then restore a platform backup before adding
anything: set S3 to list those there, or choose ⋯ → Look on workers on the Backups page. Each worker holds an encrypted
copy of the configuration, written within a few minutes of a change if the worker could be reached then, so the newest of
them is usually newer than S3's. It works without S3. Volume backups whose source no longer exists
appear under **Backups → Unknown volumes**. Restore one from the destination volume's **Restore** dialog.
A platform restore replaces the configuration with the backup's, keeps the S3 settings in use, if there are any, and starts the history empty. Containers are then
stopped and show an error until they are deployed again, also when the workers kept serving while
the manager was being recovered, and a container that isn't in the backup is stopped, with its
files and volumes' data kept on its worker in `/opt/sage/containers/<id>`: restore a backup that has it and deploy it to
use them again, or delete it under **Kept Data** on the worker's page. Deleting the worker deletes it too. The data of a volume that isn't in the backup stays in its
container's folder there too, shown on the application's page as a volume not in use. **Add back** there makes it a volume of
the application again, with its data from the next deploy. A worker that isn't in it is no longer managed; see [Platform Backup And Restore](docs/architecture.md#platform-backup-and-restore).
Download a completed S3 backup from the Backups page (platform or unknown volumes) or a volume's Restore dialog.
The link works for a minute, straight from S3. The files are encrypted; Settings → S3 shows how to open one.
[Backing up volumes](docs/volume-backups.md) explains when a volume's backup stops its container and when a backup
command keeps it running, with example commands for databases.
When an application can't start because of its data, [Emergency mode](docs/volume-backups.md#fixing-a-volume-in-emergency-mode)
keeps its containers up without it, so you can open a shell and fix the files.

To change `TS_NAME` or the Cloudflare details, edit the env and restart:
Sage brings the workers in line on start. A new `TS_NAME` renames the manager's tailnet
machine, and the manager's metrics history starts over. Records and tunnels of a previous
domain, account or name stay in Cloudflare until you delete them; they are listed in
[Cloudflare Resources](docs/architecture.md#cloudflare-resources).
See [DNS and API limits](docs/architecture.md#dns-and-api-limits) for Cloudflare's quotas and how Sage reports failures.

Sage doesn't upgrade itself. The version at the foot of the sidebar opens the Upgrade page, with the
release notes and the steps: take a backup, pause Sage and wait until it is safe to stop,
then run the newer image against the same volume. Sage always starts unpaused. The backup
comes first because a paused Sage refuses changes and starts no tasks.

The newer version migrates the data when it starts, from 0.1.3 or any later release; an older
install runs 0.1.3 once first. If the migration fails, Sage stops and leaves the data as it was,
so the previous version still runs on it, and the Upgrade page's Migration Logs show why.

**Downgrading is not supported.** Once migrated, the data no longer opens in an earlier version. Sage keeps a copy
of the database from before the migration (`data.db.migration-<version>` in the data folder, for 90 days) only as a
safety net for an upgrade that went wrong, and there is no supported way to put it back. Never run Sage on an older
copy of its data, such as a snapshot of its machine: it deletes the containers and volumes that the copy doesn't
know from their workers, with their data.

To take Sage out of a landscape, follow [Removing Sage](docs/removing-sage.md): what to delete in Sage, and in what
order, and what is left in Cloudflare, the tailnet and S3 for you to delete.

The repo's [`docker-compose.yml`](docker-compose.yml) and [`sample.env`](sample.env) are
for local development; see [docs/development.md](docs/development.md).

## More Docs

- [docs/architecture.md](docs/architecture.md)
- [docs/backend.md](docs/backend.md)
- [docs/scenarios.md](docs/scenarios.md)
- [docs/frontend.md](docs/frontend.md)
- [docs/development.md](docs/development.md)
- [docs/profiling.md](docs/profiling.md)
- [docs/removing-sage.md](docs/removing-sage.md)
