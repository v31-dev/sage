# Architecture

## System Summary

Sage is a manager-and-workers platform designed for Docker workloads connected through Tailscale.

- The manager is the control plane.
- Workers run application containers and edge components.
- Cloudflare is required (env vars): DNS records, a tunnel per worker for public apps, and the DNS-01 challenge for Sage's certificates.
- Traefik provides ingress on workers, each routing only to its own containers. The manager issues certificates in-process (ACME DNS-01): its own for `<TS_NAME>.core.<domain>`, whose key never leaves it; one shared exact `discovery.int.<domain>` certificate; and a distinct-key `*.<subdomain>.int.<domain>` certificate for each worker. Each worker receives discovery plus its own wildcard only.
- Vector runs on workers and forwards Traefik's and the applications' logs to the manager, a batch at least every 10 s; the manager captures its tasks' logs in-process.
- Telegraf runs on workers and pushes the host's and the containers' metrics and the containers' state to the manager every 10 s; the manager collects its own container metrics in-process.

Sage requests Let's Encrypt's [`tlsserver` profile](https://letsencrypt.org/docs/profiles/#tlsserver) for 45-day
certificates. Renewal becomes due when seven days remain before the certificate's signed expiry. Certificates
are checked at startup and daily; valid certificates outside that window stay in use.

## Scope

Sage runs one team's applications on one domain, at about 10 workers and 50 applications. It does not do the
following, by design:

- **More than one domain.** The domain runs through every worker's certificate, tunnel and discovery name and the
  manager's own address; another domain runs its own Sage.
- **Users, roles or a login.** The tailnet policy decides who reaches the manager, and everyone who does can do
  everything.
- **Zero-downtime deploys or rollbacks.** A deploy replaces each container in place. Versions are chosen through image
  tags and git refs: deploying an older tag or ref is how to go back.
- **A highly available manager.** Workers keep serving their applications while the manager is down; only changes
  wait for it.
- **Keeping applications up at all costs.** Sage recovers by itself from a restart of the manager, a reboot of a worker,
  a restart of its Docker or a brief loss of connection. An application that ends by itself stays down until you deploy it. When its own work on an application (a deploy, a backup, a restore) is cut off and
  the result can't be confirmed, it may stop the application, show why and notify you, and you deploy it again. Losing
  contact with a worker is never a reason to stop anything: its applications keep running, the page
  shows that it can't be reached, and Sage looks again once the worker is back ([Recovery](backend.md#recovery)).
- **Noticing its own outage, or a status page.** When the manager stops, its notices stop too. A monitoring service
  outside Sage watches for its [heartbeat](#heartbeat) and tells you; a status page is such a service's too.
- **Kubernetes.** Applications run as Docker containers, with volumes and their S3 backups.
- **Compose stacks or workloads that need the host.** An application is one image, run as containers of its own: no
  Compose projects or sidecars, no volume shared between containers, and no host network, devices, privileged mode,
  added capabilities or Docker socket. It serves HTTP, or TCP behind TLS with SNI, and nothing over UDP. It reaches the
  Internet and the internal and TCP names it is allowed to call, never the worker's LAN or the tailnet
  ([Application Networks](#application-networks)), so a database or cache that another application uses is an
  application of its own, called by its TCP name over TLS ([Calls Between Applications](#calls-between-applications)).
  Tools that need the host, such as home automation, DNS or VPN servers, Docker dashboards or hardware transcoding,
  belong on a machine of their own.
- **Automatic scaling.** The number of containers of an application is set by hand.
- **Automatic deploys.** A deploy runs when someone asks for it, with the image tag or git ref they chose: Sage doesn't
  watch registries or repositories for new versions, and the manager, reachable only on the tailnet, takes no inbound
  deploy webhooks.
- **Image update notices and vulnerability scanning.** Keeping an application's image and dependencies current and
  free of known vulnerabilities is its owner's job, best done where the image is built: Sage deploys the tag or ref it
  is given and doesn't report newer versions or scan images.

## Manager Runtime

The container runs two processes under [s6-overlay](https://github.com/just-containers/s6-overlay) (`app/s6/`). It
first starts the manager's own tailnet node, `tailscaled` in userspace networking mode with its state under
`/app/data/tailscale`, then joins the tailnet (`app/join_tailnet.sh`), and starts the manager process, the image's
command, once the node has its tailnet address. s6 starts `tailscaled` again when it dies, while the manager runs on and
reconnects. When the manager ends, the container does too, with its exit code. A stop signal goes to the manager alone,
and `tailscaled` stops once the manager has ended. s6 has to be the container's process 1, so it can't run under another
init (`docker run --init`). The manager reads that address once as it
starts (`Tailscale`), before anything serves, and a failure stops the start; it can't change while the manager runs.
Tailnet connections to the node's IP are delivered to
the same port on `127.0.0.1` inside the container, so `:443`, `:80` and `:9001` need no published
ports — and anything listening there is reachable from the tailnet wherever the tailnet
policy allows. The manager's servers listen on `127.0.0.1` only (`config.LISTEN_HOST`), so nothing on the
container's own network (another container beside it, a platform's private network) reaches them, and the tailnet
policy stays the only way in. The health check is the exception: it answers only that the process runs.

### Requests From Other Sites

A device the tailnet policy allows also carries, in its browser, the requests of any page it opens. Every server
refuses what another site's page sends (`RefuseOtherSites`, `app/utils/api.py`), by any method, over HTTP or a
WebSocket, with a 403 or close code 1008:

- The main server (UI, API, Socket.IO) takes a browser request only from its own pages: the browser's
  `Sec-Fetch-Site` is `same-origin`, or `none` for an address the user typed or bookmarked; from a browser that sends
  no `Sec-Fetch-Site`, its `Origin` is exactly `https://<TS_NAME>.core.<DOMAIN>`. A link followed from another site
  (a notification's, say), a GET loading a whole tab, opens the page; a frame, a fetch, an image, a form and a
  WebSocket from another site, the customer's own names under `<DOMAIN>` included, are refused.
- The plain HTTP server (`:80`) redirects only an address the user typed or a link followed to the main server, by
  the same rules; another site's request gets the 403 there, never a redirect.
- The ingest server (`:9001`) takes no browser request at all: only the workers' Telegraf and Vector call it. It also
  answers only at the manager's tailnet IP, the address their configurations name, with a 421 for any other host, so
  a page whose name was made to resolve to the manager (DNS rebinding) gets nothing.

A request with neither header is not a browser's and passes (curl, the workers).

The manager also sends Sage's strict security headers on everything its main server answers (`SECURITY_HEADERS`,
`app/values/headers.py`), the same ones every application sends by default: a CSP that loads scripts, styles, images,
fonts and connections from its own origin only (inline styles allowed, which its charts and Vue insert, and images and
workers from the `blob:` URLs its own script makes), no framing
(`frame-ancestors 'none'`, `X-Frame-Options: DENY`), `nosniff`, HSTS, `Referrer-Policy: no-referrer` and every powerful
browser feature off. The UI's icons are bundled (`@lucide/vue`), so it fetches nothing from another origin.

In userspace mode the container has no route into the tailnet, so outbound traffic goes
through `tailscaled`: SSH to workers uses asyncssh's `proxy_command` with
`tailscale nc <worker> 22`. For HTTP the workers reach the manager (the reports and logs on
`:9001`), not the other way round.

The manager process starts these concurrent services from `app/main.py`:

1. The health check (`app/api_health.py`), `GET /health` on `0.0.0.0:<HEALTHCHECK_PORT>` (default `8080`), the one
   server on the container's own network, started first so a platform's probe is answered during the setup below
2. Main FastAPI API and UI on port `443`, serving TLS with the manager's own certificate; port `80` only
   redirects there (in development, plain HTTP on `9000` behind the dev Traefik)
3. Ingestion FastAPI API on port `9001` (receives workers' Telegraf reports and Vector log shipments)
4. APScheduler (cron/interval) scheduler

Startup is service-driven:

- `Manager()` initializes the platform services.
- Before serving, with only the health check up, startup sets up the domain (`Manager.setup_domain`, on the `main` lane): connect to Cloudflare (zone, tunnel, the manager's record) and get the manager's certificate, retrying a failure that clears by itself (a network error, HTTP 5xx or 429) after 1, 4 and 16 minutes and then exiting; any other failure, such as a rejected token, and a rate limit exit at once, and a still-valid certificate lets startup continue. The `connect_cloudflare` task then connects every 2 minutes; until it has, every call to Cloudflare fails at once. Once connected, it repairs the platform tunnel, its ingress and the manager's record when they drift; a changed id requests certificate renewal and global DNS reconciliation (`reconcile_dns`), and worker observation converges every worker whose applied platform tunnel id differs. Other startup work that touches the network (release check, worker and discovery certificates, S3 backup discovery, settings checks, each reachable worker's setup, by its stamps) runs as queued tasks once the servers are up. S3 and notifications are optional.
- If service initialization fails, the process exits.

## Worker Runtime

Workers are bootstrapped remotely over Tailscale SSH (asyncssh): the manager runs remote commands and copies files via SFTP from `app/templates/worker/` to `/opt/sage` on each worker, including:

- `docker-compose.yml`
- worker `.env`
- Traefik config
- Vector config
- Telegraf config

The worker stack currently includes:

- `traefik`
- `vector`
- `telegraf`
- `cloudflared`, running the worker's own tunnel
- `cloudflared-discovery`, a replica of the platform's tunnel, which every worker runs

The edge: Traefik answers on the worker's tailnet address on `:443` (internal names) and `:8443` (TCP names) only. The
two tunnels reach its `web` entry point over the edge network (`sage_edge`), which only they and Traefik join and the
worker's setup creates; Traefik takes forwarded headers (the client's address) from that network's subnet alone, read
at each setup, so an application or a tailnet device can't set them. Traefik reads its routes from files and has no
Docker socket, and each tunnel's metrics server listens on its own loopback. Every image is pinned to an exact release
and updated only through Sage releases, which change the infrastructure stamp and converge every worker.

Every service of the stack runs with all its capabilities dropped (Traefik keeps `NET_BIND_SERVICE` for its ports),
`no-new-privileges` and a read-only root filesystem; Telegraf and the tunnels run as non-root users. Traefik and Vector
stay root, which without its other capabilities reads only files root owns: Sage writes the certificates' keys and
Vector's buffer folder as root, so they keep working; a key owned by another user would not be served.

Every application container runs with `no-new-privileges`, so a setuid binary such as `sudo` gains nothing (an
entrypoint that starts as root and drops to a user, with `gosu` or `su-exec`, still works), and without `NET_RAW`, so it
opens no raw sockets: no crafted packets or ARP spoofing on the network it shares, no `tcpdump`. `ping` still works,
through the unprivileged ICMP sockets Docker allows.

An application's **health check** is its image's own (`HEALTHCHECK`) unless the application sets one
(`Application.health_check`, `validate_health_check`): a custom check replaces it with a command run in a shell inside
the container (Docker's `CMD-SHELL`, so it reads the container's environment, such as `$PORT`), with its interval,
timeout, retries and start period in whole seconds; none turns the image's off. A container takes it at its next
Deploy, whose `compose up --wait` fails when the container turns unhealthy and waits for it to run when it has no
check. Telegraf reports each container's health: a running container reported unhealthy shows error (`unhealthy`) and
is offline in discovery until it is reported healthy again, while its routes and DNS stay and nothing stops or
restarts it. Its status turning unhealthy, and turning active right after while it runs the same deployment
(`health_change`), are recorded in the container's history (`health`, with the checks failed in a row), each with a
notice, and listed in the container's Event Logs as an entry naming it, with no log lines since no task ran. The
containers' state is checked at each report that changes a container, at the end of each container operation and each
minute, so a change is seen within a report; a recording that fails is made at the next check. A container already unhealthy when first seen, one whose
health changes while an operation runs on it (a Deploy waiting for its check), and one that stops or is redeployed
while unhealthy get neither.

An application can have a **memory limit** and a **CPU limit** (`memory_limit_mb`, `cpu_limit`; blank for none), which
a container takes at its next Deploy: memory with no swap (Compose's `mem_limit` with an equal `memswap_limit`), so an
application that runs past it is killed alone, inside its own limit; CPUs as a share of the worker's (`cpus`, 0.5 for
half of one). Without a limit, a container is capped only by the applications' slice its worker's setup sets. A Deploy
whose CPU limit is more than its worker's CPUs, by the worker's current report, is refused before it stops anything;
without a current report, Docker refuses it. An application's memory graph shows the limit each running
container has, as its worker reported it, which a changed setting only moves after a Deploy.

`vector` and `telegraf` run with a 128 MiB memory limit, swap included: their executables are large, and the kernel keeps the pages it has read in the container's memory, which on a small worker the applications could use.

Applications themselves are also deployed onto workers as Docker workloads.

### Application Networks

Each container runs on a network of its own, `sage-<container id>`, whose bridge's interface is `sage` and the id's
first 11 characters, a prefix no other interface on a worker uses. Only Traefik joins it beside the container: Traefik
reaches the container there by its name, also `sage-<container id>`, and keeps its own default route on the stack's
network. The network is the container's Compose project's: a Stop or a Deploy keeps it while Traefik is on it, and it
goes once the container is deleted.

From its network an application reaches the Internet, Traefik on that same network and its DNS resolvers, and nothing
private: Sage's own nftables table on the worker (`inet sage`) drops what it sends to the
tailnet (`100.64.0.0/10`), to the private ranges (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`, and `fc00::/7`,
which holds the tailnet's IPv6 range), to link-local addresses (`169.254.0.0/16` and `fe80::/10`, where a cloud's
metadata service answers), to loopback (`127.0.0.0/8` and `::1`) and to the worker itself, published ports included
(those on loopback too, whatever Docker's version). So an application can't reach another worker, the manager or
another tailnet device as its worker, nor the worker's LAN, the host's services or a build worker's registry on its
loopback.

A build's `RUN` steps run untrusted code too (the application's Dockerfile and what it downloads), on Docker's default
bridge (`docker0`), which the table treats as an application's network: they reach the Internet and their DNS
resolvers, and nothing else the paragraph above names. They see only their build context and layers (no host mounts,
no Docker socket), run unprivileged and never on the host's network (Sage grants BuildKit no entitlement), and mount
only their own application's build secrets. BuildKit cache mounts (`RUN --mount=type=cache`) are the exception: they are
shared by id across every build on a build worker, so one application's build can change what another's reads through
one.

The table's chains run ahead of Docker's, Tailscale's and ufw's: a drop there is final whatever they allow, and what it
lets through still goes through their rules, so it never loosens them. A private resolver Docker forwards an
application's DNS to (a VPC resolver set as the daemon's `dns`) is let through on port 53; systemd-resolved's
`127.0.0.53` needs nothing, since Docker reaches it from the host's own network. The worker's setup writes the table
and `sage-firewall.service`, which loads it at boot before the network and Docker start, so no application container
or build runs without it. The distribution's own `nftables` service has to stay disabled: its configuration flushes every
table, Sage's included.

Docker gives each network a subnet from its address pools. With its defaults each network takes a whole `/16` of
`172.17.0.0/16` to `172.31.0.0/16`, then a `/20` of `192.168.0.0/16`, skipping what the host already routes: about 30
networks on a host, four of them the worker's own. A worker therefore holds about 26 containers, and the next Deploy
fails with Docker's "all predefined address pools have been fully subnetted". To hold more, set the pools in the
worker's `/etc/docker/daemon.json` and restart Docker; networks created from then on take them:

```json
{ "default-address-pools": [{ "base": "10.201.0.0/16", "size": 24 }] }
```

Docker then cuts the range into `/24`s by itself, 256 networks. Choose a base that overlaps neither the worker's LAN or
VPC nor the tailnet (`100.64.0.0/10`).

## Certificate Lifecycle

Adding a worker requests its own wildcard leaf. Changing its subdomain removes and revokes its obsolete leaf
before issuance of the replacement; other workers' leaves and the shared discovery certificate remain independent.
Deleting a worker also retires its leaf. Revocation can run while a worker is offline; its next setup repairs the
remote certificate inventory. An offline removed VM still needs manual decommissioning.

Renewal takes one certificate at a time under `certificate`, on the `main` lane. Each worker's copy reads a
lock-atomic PEM and key snapshot from memory during worker control reconciliation under `worker:<host>:control`, so
renewal and each worker's reconciliation go on in parallel.
An individual failure is reported while other certificate owners continue. A valid leaf stays in use if ordinary
renewal fails. Retired public leaves survive restart until revocation succeeds or they expire; their private keys
are removed.

Let's Encrypt's [rate limits](https://letsencrypt.org/docs/rate-limits/) apply across worker certificates:
new names share the registered-domain allowance, and repeated issuance for one exact name set has its own limit.
These limits refill gradually; revocation does not refund issuance capacity. Sage uses one ACME account and
serializes its orders. Provider failures surface in certificate status, tasks and notifications.

## Traffic Model

Current traffic and naming patterns are driven by Cloudflare, Traefik, and Tailscale:

- The manager UI and API are only at `https://<TS_NAME>.core.<domain>`: a DNS-only record pointing at its tailnet IP, served with the manager's own certificate on `:443`. Plain HTTP (`:80`) only redirects there, and so does `:443` for any other hostname (the tailnet name or IP); in dev the dev Traefik enforces the same by matching the hostname. `.core` is a namespace apps never use, and workers hold no certificate for it.
- A domain is a name linked to one container, and the worker that runs it routes it to that container with its own
  Traefik: there is no hop between workers. Domains are managed on the Domains page; an application's page lists the
  linked names on each container's card.
- A worker goes by its machine's name in Tailscale. Sage also records the machine's ID there, which a new name or address
  leaves as it is, so that one machine can't be added as two workers. A worker is **broken** while its name is another
  machine's or its machine has another name: Sage connects only to the machine with both, by its address, so it does
  nothing on a broken worker, whose applications run on. It works again once its own machine has the name back, or after a **Repair**, which
  takes the machine that has the name now. The worker's tunnel is made anew then, so that the old one
  no longer serves its public names.
  Every command and file Sage sends to a worker also checks first, on the machine, that its owner stamp
  (`/opt/sage/revisions/owner`) names this Sage, this worker and this machine, and does nothing otherwise.
  Its reports and logs carry the ID too: another machine's are refused, and a broken worker's reports, but not its logs.
- A worker has a **subdomain** (one DNS label, unique, given when it is added) that its internal names are under.
- Public names are proxied CNAMEs to the tunnel of the worker their container is on. Every worker's tunnel carries the
  same ingress (`*.<domain>` to Traefik, then 404), so the record alone decides the worker.
- Internal and TCP names are `<name>.<subdomain>.int.<domain>`, through one DNS-only `*.<subdomain>.int.<domain>` record
  per worker pointing at its tailnet IP. No record names an application, so application names stay out of public DNS.
- **Discovery** lists a service's names for clients that choose one: `discovery.<domain>?service=<service>` for public
  names (through the platform's tunnel, so any worker answers while the manager is down) and
  `discovery.int.<domain>?service=<service>` for internal and TCP ones (tailnet only, an A record per worker reachable and set up).
  The answer is an RFC 9651 list in `Sage-Endpoints`, for example
  `"a.example.test";pool="eu";online, "b.example.test";pool="eu";online=?0`, to HEAD, GET or OPTIONS.
  `;online` means available; `;online=?0` means offline. Every service-assigned name stays listed, including pending
  or failed syncs. An available name needs an active container, its worker's cached ready status,
  a successful Domain sync for its current configuration and, for a public name, that its worker's tunnel was there and not
  down when Cloudflare last listed the tunnels. This is last-known state, derived when discovery
  config is generated; discovery performs no live health checks. The names follow the Domains at once; a name whose
  state is not known yet (after the manager starts, or while its Domain is being applied) keeps the availability it was
  published with, for two minutes at most. Responses have `Cache-Control: private, max-age=30`
  and CORS for any origin; another method or an unknown service gets a 404. A client can time `HEAD /ping` on the
  available names to choose, which Traefik answers while the container is active (GET still reaches the application).

Each Domain record owns its DNS and Traefik synchronization result. A record is synced once both effects have
completed for its desired configuration. Per-worker control reconciliation (`reconcile_worker`, on demand and every
two minutes under `worker:<host>:control`) converges Traefik networks, certificates, domain routing files (including
orphan removal) and discovery files in one ordered pass. Traefik loads all its files or none, and runs each as a
template, so a Domain's file it couldn't read is never written: that Domain shows the error and keeps its last file,
unless that one can't be read either and is removed. Global DNS reconciliation (`reconcile_dns`, on demand and
every five minutes under `cloudflare`) cleans orphaned domain DNS records, syncs drifted public domain CNAMEs and
discovery DNS records, and checks workable workers for Cloudflare drift. A container's availability changing wakes
reconciliation; a worker's readiness changing, or its tunnel going down or coming back, wakes reconciliation.
Domain sync status remains separate from the derived discovery availability flag.

At the end of a worker reconciliation, Sage checks over SSH whether system updates requested a restart.
It keeps the result in memory for 12 hours, including an inconclusive check. A fresh worker report identifying
a new boot or Docker start makes a new check due. A file at `/run/reboot-required` signals a request. Its
absence counts as no request only on machines with `/etc/debian_version`. Elsewhere, or when the check
fails, the answer is unknown. The check never changes readiness or triggers a restart.

### Cloudflare Resources

Sage finds what it created in Cloudflare by name (a tunnel) or by comment (a DNS record). Tunnels belong to the
account, which several Sages may share, so a tunnel's name holds the domain. Records live in the domain's zone, so a
comment is `sage-<kind>`, with `-<hostname>` where several workers' records share a name. A comment is at most 100
characters on Cloudflare's Free plan, which has no record tags.

| Resource | Name or comment |
| --- | --- |
| The platform's tunnel, run by `cloudflared-discovery` on every worker: created at start, and never deleted with a worker | `sage-<domain>` |
| Each worker's own tunnel, run by its `cloudflared`: created when the worker is set up, deleted when it is removed | `sage-<domain>-<hostname>` |
| `discovery.<domain>`, a proxied CNAME to the platform's tunnel, its one record (any other with its comment is deleted), written by `reconcile_dns` | `sage-tunnel` |
| `<TS_NAME>.core.<domain>`, an A record to the manager's tailnet IP | `sage-manager` |
| `*.<subdomain>.int.<domain>`, an A record to the worker's tailnet IP: kept while the worker is offline, so its names work again as soon as it is back, unless another worker has its subdomain by then; deleted when it is removed | `sage-worker-<hostname>` |
| `discovery.int.<domain>`, an A record to the tailnet IP of each worker reachable and set up, written by `reconcile_dns`: kept while that is not known yet: for two minutes after the manager starts, and while it is cut off from the tailnet; kept too while the worker answers only through its tunnel | `sage-discovery-<hostname>` |
| Each public name linked to a container, a proxied CNAME to its worker's tunnel, written by `reconcile_dns` | `sage-domain-<id>` |
| `_acme-challenge.<name>`, a TXT record while a certificate is issued | `sage-acme-challenge` |

After a change of domain, account or `TS_NAME`, the previous domain's or name's resources stay in Cloudflare until
they are deleted by hand.

### DNS And API Limits

Each linked public Domain uses one CNAME, including a stopped container's name. Internal and TCP names share one
wildcard record per worker. Steady Sage records total **P + W + O + 2**: P linked public Domains, W workers,
O internal discovery records (one per worker reachable and set up), plus the manager and public discovery records. For example, 40 public
Domains and four online workers use 50 records. Allow space for unrelated zone records and temporary ACME TXT records.

Cloudflare's Free quota is 200 records per zone; some Free zones have a 1,000-record quota. Pro and Business allow
3,500; Enterprise uses an account quota. Check the zone's actual allowance in Cloudflare. A larger DNS quota does
not by itself increase the API allowance. See [Cloudflare's DNS quotas](https://developers.cloudflare.com/dns/manage-dns-records/#dns-records-quota).

The API allows 1,200 requests per five minutes per user, shared across tokens and dashboard activity. Exceeding it
can block calls for five minutes with HTTP 429. Global DNS reconciliation (`reconcile_dns`, on demand and every five
minutes under `cloudflare`) lists the zone and the account's tunnels once each and reuses them for orphan cleanup,
domain CNAMEs, discovery DNS and worker Cloudflare drift: two calls with one page per list per pass. Writes happen
only on drift; worker setup, certificates and other operations add calls. Sage applies no proactive rate limiter.
See [Cloudflare's API limits](https://developers.cloudflare.com/fundamentals/api/reference/limits/).

Retryable requests use bounded retries and honor a valid `Retry-After` minimum wait when supplied. Long provider
delays extend the operation. A DNS or route write failure appears in the Domain's sync error, task history and an error
notification without overwriting conforming proofs on unaffected domains. Record quota failures also surface as errors.
Scheduled or manual reconciliation retries once capacity is available; Sage does not increase the provider's quotas.

### Domain Types

A `Domain` is a name (one DNS label: lowercase letters, digits and dashes), a `type`, a port, the container it is
linked to, and optionally a service and a pool:

- `public` — `https://<name>.<domain>`, through the tunnel of its container's worker.
- `internal` — `https://<name>.<subdomain>.int.<domain>`, under its worker's subdomain, on the tailnet only (the
  `tailscale-only` allow list). WebSockets work unchanged (HTTP Upgrade).
- `tcp` — a raw TCP service (redis, postgres, ...) at `<name>.<subdomain>.int.<domain>:8443`, on the tailnet only. TCP
  has no Host header, so Traefik routes by **TLS SNI** on one shared port (`tcps`, `:8443`), ends TLS with that worker's
  wildcard certificate and forwards plain TCP to the container, so the container needs no TLS of its own. Clients connect with
  TLS (e.g. `rediss://`, libpq `sslmode=require`); Traefik handles Postgres STARTTLS (Traefik 3.x), so no
  `sslnegotiation=direct` or sidecar is needed.

A domain belongs to the container it was added on: it stays on that container's worker and is deleted with it.
Moving a name to another container is deleting it and adding it there: a public name can be added again as it was,
and an internal one takes the new worker's subdomain. A public name is one level under `<domain>`, because Cloudflare's
free edge certificate covers only first-level names, and it keeps its record while its container is stopped, so it
doesn't come and go with deploys; Traefik answers it while the container is active.

A public name is unique among the public domains, and an internal or TCP name once on each worker (they share
`<subdomain>.int.<domain>`). `core`, `int` and `discovery` are reserved public names, and `registry` is reserved under
every worker's subdomain, where a worker that runs builds serves its registry.

Names that share a **service** are listed together at discovery, apart for each namespace (public, or internal and
TCP), and a **pool** is a group within a service. Clients without discovery support, such as webhook senders,
use one concrete name. An OAuth provider needs each name it redirects to registered.
The [client guide](discovery.md) covers browser discovery, latency-based selection, caching and failover.

**`tcp` clients must send SNI.** Routing is purely by SNI, so the client must connect
with TLS and present SNI = `<name>.<subdomain>.int.<domain>`. Without it Traefik cannot select the
route and serves its default self-signed cert, so the client fails with a
"self-signed certificate" error. Most clients derive the SNI from the connection host
automatically (`rediss://`, libpq `sslmode=require`, `openssl s_client`), but some do
not — **node-redis** is one: pass the host explicitly as the TLS `servername`:

```js
const url = process.env.REDIS_URL // rediss://<name>.<subdomain>.int.<domain>:8443
createClient({ url, socket: { servername: new URL(url).hostname } })
```

To see what a worker presents for a given SNI (its wildcard certificate or the default one):

```bash
# with -servername -> issued by Let's Encrypt; with -noservername -> TRAEFIK DEFAULT CERT
openssl s_client -connect <name>.<subdomain>.int.<domain>:8443 -servername <name>.<subdomain>.int.<domain> \
  </dev/null 2>/dev/null | openssl x509 -noout -subject -issuer
```

Applications don't reach each other directly: each container is on a network of its own
([Application Networks](#application-networks)), and an internal or TCP name admits tailnet devices and the
applications its Domain allows ([Calls Between Applications](#calls-between-applications)).

### Calls Between Applications

An internal or TCP Domain lists the **applications allowed to call it** (none by default; a public name has none,
since it is open to the Internet). An allowed application's containers, on any worker, call the name exactly as a
tailnet device does (`https://api.red.int.<domain>`, `db.red.int.<domain>:8443`), with no setting of their own, and
see the name's own certificate. Any other application is refused: its lookup finds the worker's tailnet address,
which its network can't reach, so the call times out.

Inside an allowed application's network the name is an alias of Traefik's attachment there, so Docker's DNS answers
it with Traefik on that same network. Traefik tells the caller by its network's subnet, from the Domain's own file on
the caller's worker (`traefik/dynamic/domain-<id>.yml`, which `reconcile_worker` writes on its own worker and on each
worker with a container of an application it allows):

- A name routed on that worker goes to the Domain's own service, with its headers and allowed origins. The application
  sees the caller container's own address in `X-Forwarded-For`.
- A name on another worker passes through unopened to that worker's tailnet address on 443 or 8443, where the
  Domain's route admits it as the tailnet and ends TLS. The application sees the calling worker's tailnet address.

Those files are the Domain's, so a change to what it allows, to its name, to where its callers run or to a caller's
subnet shows it syncing and then synced like any edit, a failure to write one is its route error, and `reconcile_worker`
retries it within two minutes. Rewriting a file can interrupt the name's routes for a moment. A change to the names
an application may call attaches Traefik to its network again, so that application's own names pause for about a
second on that worker.

### Client Address

An application's connection always comes from Traefik, so it finds its client's address in the headers Traefik
sends. On a public name the request comes through Cloudflare and the worker's tunnel; on an internal name it comes
straight from the tailnet, and Traefik replaces any `X-Forwarded-*` or `X-Real-Ip` the client sent.

| Header | Public name | Internal name |
| --- | --- | --- |
| `X-Forwarded-For` | the client as Cloudflare saw it, then the tunnel's address | the client's tailnet address |
| `X-Real-Ip` | the tunnel's address | the client's tailnet address |
| `CF-Connecting-IP` | the client as Cloudflare saw it | not set by Sage; passed on if the client sends it |

On a public name, a client that sends its own `X-Forwarded-For` keeps it: Cloudflare adds the client's address after
it. Sage turns off Tailscale's source NAT on its workers so that internal names see the tailnet address.

To read the right address on both kinds of name, an application trusts the ranges Docker gives networks as its
proxies, since only Traefik shares its network: `172.16.0.0/12` and `192.168.0.0/16` with Docker's default pools, or
the `base` of the worker's `default-address-pools`. It reads `X-Forwarded-For` from the right: it skips the tunnel and
takes the address Cloudflare added on a public name, or the one address on an internal name, and a client can't choose
it. For Pocket ID that is `TRUST_PROXY` with those ranges. Two settings look right but aren't:

- Trusting every address (Pocket ID's `TRUST_PROXY=true`) takes the leftmost `X-Forwarded-For`, which a public client
  can set.
- Trusting `CF-Connecting-IP` (Pocket ID's `TRUSTED_PLATFORM=CF-Connecting-IP`) is right on public names only: an
  internal name has no such header unless the client sends one, and any tailnet client can.

### Allowed Origins

Each HTTP Domain has an optional **Allowed origins** field, one origin per line. Blank allows its own current
HTTPS origin. Use full origins such as `https://app.example.com` or `http://localhost:5173`, without a path; `*`
allows any origin. The standard `null` origin token is also accepted. Names, default ports and root URLs are
normalized when saved, and a host with `{` or `}` is refused. Clearing an override restores the implicit own origin.

For a frontend at `https://app.example.com` calling service `app-api`, assign that service to backend Domains
`app-api-1.example.com` and `app-api-2.example.com` and put `https://app.example.com` in each backend's allowed
origins. The frontend can leave its own field blank. Explicit origins are plain values: renaming the frontend
requires updating each backend's list manually. A blank field follows its own Domain's name and worker placement.

Traefik applies this list to the application's HTTP responses and handles credentialless preflight requests.
Requests may use methods and headers including Authorization; the browser can read the response only when its
Origin matches. The form configures origins only; the security headers are the application's (below), and cookies
have no Sage editor.
TCP has no HTTP CORS policy. CORS changes apply through the Domain's sync, without a container deployment.

### Response Headers

Every HTTP name of an application sends its **response headers**: Sage's strict defaults (`SECURITY_HEADERS`,
`app/values/headers.py`, the manager's own), with the application's changes over them. The defaults grant nothing a page
doesn't ask for but inline styles and the `blob:` images and workers its own script makes: a CSP loading only from the
name's own origin, no framing, `nosniff`, HSTS, `Referrer-Policy: no-referrer` and every powerful browser feature off.
The application page lists what each header sends and edits them, a reset putting one header back to its default. An
application that needs more (images from a map's tile servers, the visitor's location) changes that header. It can also
add headers of its own, named `X-…`. An application that writes its own CSP for each response (a nonce or a hash for
its inline scripts, as Pocket ID and server-rendered frameworks do) can send it instead of Sage's
(`APPLICATION_OWN_HEADERS`, stored as `null`): its routes then name no CSP, so the application's own reaches the
browser, or none if it sends none. `X-Frame-Options` stays Sage's; browsers ignore it when the application's CSP has
`frame-ancestors`. A change holds only header names and values: another name, or a value that is empty or the
default, is dropped without an error, so every other security header always sends at least its default; a header Sage
can't send (an `X-` name that isn't a header token, a
value over one line, too long, not plain ASCII or with a `{{`, a name given twice) is refused. Sage's headers replace the application's own ones of
the same name.

A value can hold [env references](#env-references), whose values anyone who gets a response can read. They are filled in
as the route is written, from the env saved now rather than the one deployed, so an env edit applies again the routes
that refer to env values, without a Deploy. A reference that isn't set, or one that leaves a header blank or with text
that can't be sent, puts the application's HTTP Domains in error with why, and their last routing files stay.

The headers are part of each Domain's route and its fingerprint, so an edit that changes them applies its
Domains, and a changed default reaches every Domain through the Domain pass. TCP names send none.

Discovery remains readable from any origin. A Domain's `HEAD /ping` latency probe also allows any origin, exposes
timing and is not cached; GET `/ping` reaches the application under its configured origins. The probe measures the
network and Traefik path, not application health. Browsers calling an application still need compatible application
state: cookies are scoped by their cookie attributes, and OAuth callback URLs must name the registered frontend.
Webhook senders use a concrete backend hostname rather than the discovery response.

## Main Data Model

The main manager database is SQLite with WAL mode and lives at `/app/data/data.db`.

Core entities:

- `Setting`
- `Instance`
- `GlobalEnv` (one row: the env every project and application can refer to)
- `Worker`
- `Project`
- `Application`
- `Container`
- `Domain`
- `DomainCaller` (an application allowed to call an internal or TCP domain)
- `Volume`
- `File` (a file the application's containers mount read-only)
- `ContainerEvent`
- `WorkerEvent`
- `Notification`
- `Backup`
- `Task` (log of finished queue operations)

Its sensitive fields are encrypted with `ENCRYPTION_KEY` (Fernet, `services/db/encryption.py`).
Bootstrap initializes the cipher explicitly before encrypted storage access; importing value rules or
DB fields does not read the key or open storage. The
same key encrypts platform backups, and one derived from it volume backups (`volume_key`): their workers hold that one
while a backup or restore runs, and it can't be turned back into `ENCRYPTION_KEY`. Both have one format
(`utils/archive.py` on the manager, `backup.sh` and `restore_stage.sh` on workers): `openssl enc -aes-256-cbc
-pbkdf2`, then a 32-byte HMAC-SHA256 trailer that is checked before anything is decrypted.
Files stream through the `openssl` in the image, so memory stays flat however large a
backup is. The key can't change after the first boot: the settings rows are written on the first boot and decrypted on every
later one, so a different key stops startup (`main.py`).

Relationships are centered on:

- project -> applications
- application -> containers, volumes, files, backups
- container -> domains, events
- domain -> the applications allowed to call it
- worker -> containers, internal/TCP domains, events

### Env References

An application's env, build args, build secrets, command, health check command, [files](#application-files) and [response headers](#response-headers) can refer to env values by level: `${global.KEY}` (the
global env, set from the Applications page), `${project.KEY}` (its project's env) and `${app.KEY}` (the application's
own env). The level's name is read in any case (`${APP.KEY}`), the key as written. Any other `$` is plain text, so
shell, Compose and config syntaxes pass through (`values/references.py`), and Sage escapes it in what Compose reads
(`services/containers/rendering.py`).

An env, build args and build secrets are read as `python-dotenv` reads a `.env` file (`values/key_values.py`), and text
it can't read, such as an open quote, is refused when it is saved:

| Written | Value |
| --- | --- |
| `A=abc #def` | `abc`: a `#` after a space starts a comment |
| `A=abc#def`, `A="abc #def"`, `A='abc #def'` | the `#` is kept |
| `A="a\nb"`, `A="a\"b"` | a line break, a `"`: double quotes resolve these escapes, single quotes only `\'` and `\\` |
| a quoted value over several lines | all its lines |

The text is read before its references are filled in, so what a reference gives is never read as a quote, a comment or
another line of it.

Each level is read top to bottom, a value able to refer to the levels above its own and to the keys above it in its
own:

| Text | Refers to |
| --- | --- |
| The global env | its lines above |
| A project's env | the global env, its lines above |
| An application's env | the global and project envs, its lines above |
| Build args, build secrets, command, health check command, files, response headers | all three |

A value is used without its surrounding quotes. A reference that isn't set (a key its level lacks, a line below, a
level the text can't refer to) refuses the Deploy, naming it, while a missing reference inside the global or project
env counts only for the applications that use its key. The project's and global env are never passed into a container
by themselves: only what refers to them. A Deploy fills them in as it captures its snapshot, in the
same read as the application (`resolve_fields`), so the snapshot holds only what is deployed and never the global or
project env, and the config-changed hash covers the filled-in fields: an edit of the global or project env marks only
the containers whose fields use what changed.

**Credentials** are kept under any name at any level (`GITHUB_TOKEN=…` in the global env) and reach only the
applications that refer to them, by two names Sage takes from an application's fields for itself (`CREDENTIALS` in
`app/services/applications/deploy_input.py`) and never passes into its container:

- `GIT_AUTH_TOKEN`, a build secret (`GIT_AUTH_TOKEN=${global.GITHUB_TOKEN}`): BuildKit fetches a private repository
  with it, and `git ls-remote` resolves its ref with it. It isn't part of the build hash, so a new token rebuilds
  nothing.
- `DOCKER_AUTH_CONFIG`, in the application's env: a Docker `config.json` on one line, whose `auths` sign in to any
  number of registries. A Docker application's pull and a Git application's build (its base images) read it from a
  private `config.json` that `DOCKER_CONFIG` points at, removed when the command ends. The build keeps Buildx's
  state in the worker's own folder (`BUILDX_CONFIG`) and lists that folder's `cli-plugins` first in the written
  file's `cliPluginsExtraDirs`, since the CLI looks for its plugins in its config folder. A value that isn't a JSON
  object refuses the Deploy. Without it, a pull or a build signs in with the worker's own `docker login`.

Both are taken out of the container's env file, and the config-changed hash leaves them out, so a new credential marks
no container as changed.

### Application Files

An application's files (`File`) are text it gives its containers at a path, such as a server's config, a certificate
or an init script, written on its page and part of its configuration like its env: in the deploy snapshot and the
config-changed hash, in its export, and in the platform backup, with no backups of their own. Each deploy fills in its
content's references and writes it beside the container's env file on its worker, at `containers/<id>/files/<file
id>`, mode `0444` so whatever user the image runs as can read it, and mounts it read-only (`:ro`); the folder is
emptied first, so a file deleted since is gone. An edit applies at the next Deploy.

They stay read-only because a single-file mount can't serve an application that writes its own config: such an
application saves by writing a new file and renaming it over the old one, which fails over a mounted file. It keeps
that config in a volume instead.

A file's or a volume's path is absolute and made of letters, digits, `.`, `_` and `-` between single `/`, without a `.`
or `..` part, and each path is used once in an application. A file can't share a volume's path and nothing can be mounted under a file's path, while a file under a
volume's path is mounted over it (leaving an empty file of that name in the volume). A file holds at most 256 KiB of
UTF-8 text and an application's files 1 MiB together (`values/mounts.py`).

## Platform Backup And Restore

A platform backup is the configuration: the database without its history (container and worker events,
notifications, tasks), without the builds, whose images are found again in their registry or built again, and without
the Backup rows, whose completed backups are rebuilt from the store's listing. It is taken every 3 hours when the
configuration changed, at least once a day, and from the Backups page, while other work goes on, is encrypted into the
configured S3 store and read back from there. One that Sage took by itself is kept for 14 days, one taken by hand for 60, and the newest 3 (`BACKUPS_ALWAYS_KEPT`) however old they are. A Sage
with nothing configured takes none by itself and deletes none.

Each worker also holds one encrypted copy of the same content, `/opt/sage/backup/<name>`, for what isn't in S3 yet. The
control pass writes it again within about two minutes of a change, and its name says when it was taken and, by the start of
the content's hash, what it holds. The worker's page shows it as its platform backup. The key stays on the manager. A new Sage in place of a lost one, with the same
`ENCRYPTION_KEY` and `DOMAIN` and nothing configured yet, finds these copies with Look on workers on the Backups page
(`discover_config_copies`): it reads the owner stamp and the names in that folder on every machine of the tailnet that
answers, and lists those of its own domain among the backups, held in memory until it restarts. They can only be
restored, without S3 too.
Every S3 archive has a plain JSON metadata file beside it (`<archive>.meta.json`). It holds an optional single-line
note and, for [volume backups](volume-backups.md), the original `project`, `application`, `volume` and `worker` names,
whether it was scheduled (`automatic`) and how it was taken (`method`: `files` or `command`). An archive's size is read
from the store.
Clearing a note keeps the file. If writing the metadata fails, Sage tries to remove the archive and reports failure.
Discovery lists archives with missing or invalid metadata as corrupted. Only deletion is available for those archives,
and they do not count towards the newest 3 kept indefinitely.

A restore puts a backup's configuration in place of the current one:

- A restore is refused while another change is being saved. From the request on, Sage refuses every other change and
  the workers' reports, and the UI shows an overlay. The tasks queued before it finish first; then the restore runs
  alone.
- It installs the backup with a fresh state generation, keeps the S3 settings in use, if there are any (every other
  setting comes from the backup) and starts the history and the backup list empty. Sage then starts its work as it does at startup, which
  lists the store's backups again. The backup is
  checked and migrated in a file of its own and then copied in at once, so a failure or a kill leaves the old database or
  the restored one, never one in between. A restore that fails before that still runs the startup checks to reconcile any
  follow-ups refused while waiting.
- The database from before stays beside it as `data.db.restore-<time>` for 14 days, for safety only. There is no supported way to
  put it back: to go back, restore the platform backup taken just before.
- Each container with a record on its worker from before the restore, running or not, is stopped once its worker
  reports, and shows an error until it is deployed again. This includes recovering onto a new volume while the workers
  kept serving. The applications are down until they are deployed. A platform restore leaves the worker's volume
  data in place, so an [incomplete volume restore](volume-backups.md#if-a-restore-does-not-finish) still needs
  acknowledgement before deployment.
- A container that isn't in the restored configuration is stopped once its worker reports, with a notice, and its whole
  folder stays on the worker, `.env` included: its values may be nowhere else. Restoring a backup that has the container brings
  its entry back, and a Deploy then uses the data again. Sage deletes a container it has no entry for, with its data, only
  if it was placed since the last platform restore, as one a Force Delete left. The folder of a volume that isn't in it stays
  too: a Deploy deletes one it has no entry for only if the last Deploy, made since that restore, mounted it. From a look every
  ten minutes, the worker's page lists the folders kept of such containers and the application's page such volumes, each to be deleted there; a volume can also be added back, as
  a new one with its old ID, which the next Deploy mounts with its data. Deleting
  the worker or the container deletes them too. A folder Sage deletes is first moved to the worker's temp folder (`/opt/sage/tmp`) in one step, so that a
  deletion that is cut off never leaves a part of the data in its place; what is left there goes with the daily cleanup. A Domain that isn't in it has its route and DNS records removed.
- Workers in the restored configuration keep their stack; each is set up again only where its stamps differ.
- A worker that isn't in the restored configuration is left as it is: unmanaged, with its stack and containers still
  running, until it is cleaned up by hand. Added again, it is managed again, and the containers on it that aren't in the
  configuration are stopped, with their folders kept.

## Project And Application Export, Import And Clone

A project, with the applications chosen, or one application exports to a JSON file
(`services/applications/transfer.py`; `GET /projects/{project}/export?applications=…`, every application when none
is named, and `GET /projects/{project}/applications/{application}/export`). The file holds the configuration a
landscape needs to run it: a project's label, description and variables, and each application's settings, variables,
build arguments and secrets, start command, response headers, health check, limits, volumes (path, backup schedule
and commands) and files (path and content). The
applications in a project keep their names. `sage` is the release that wrote it. A field that can be blank
(a description, a command, a health check, a backup schedule, the files) is optional and blank when the file lacks it. Any
other missing field (a name, a label, the type, a path), an unknown one or a value of the wrong type fails the import with the reason, and the file is corrected by hand.

Variables, build arguments and build secrets keep their keys with empty values (`keys_only` in
`values/key_values.py`): every `KEY=value` line becomes `KEY=`, an inline comment going with its value, while comment
and blank lines stay as they are. The other fields are exported as written, a command and a file's content
included: a file's secrets belong in env, referred to from the file. Containers, Domains,
the applications allowed to call a Domain, backups and volume data are not in the file. The file is not encrypted.

An import creates a project (`POST /projects/import`) or an application of a project
(`POST /projects/{project}/applications/import`) from a file, with `label` and `file`. The new project or application
is named from its label and takes the file's description; the applications in a project keep the names in the file. The file is checked
against the fields `transfer.py` writes (`FIELDS`): exactly those at each level, each of its type, and the kind the
route takes. Every value then goes through the rules a create or an edit applies, and a refusal names the application
it is about. A refused import writes nothing. What is imported has no containers, so nothing runs until containers
are added, and its variables have no values until they are filled in.

A clone imports an export under a new label in one request.

- `POST /projects/{project}/clone` takes `label` and an optional list of application names in `applications`.
  Omitting the list or sending `[]` copies every application.
- `POST /projects/{project}/applications/{application}/clone` takes `label` and an optional destination project
  name in `project`. Omitting it keeps the copy in the original project.

A selector of the wrong type returns 400. An unknown project or application returns 404.
The copy includes the source's description, variables with their keys and no values, and volumes without their data.
It has no containers or Domains.

In the UI, Export is in the … menu of a project's card, which lists its applications to choose from, all chosen at
first, and of an application's page. The browser saves the file as `<project>.json` or
`<project>-<application>.json`. Import project is in the … menu beside New Project, and Import application in a
project's … menu: the dialog takes the file and a label, prefilled with the file's, and nothing else; the browser
only checks that the file is JSON. Choosing another file clears the old contents and label immediately. Only the
latest selection in the open dialog can fill the label and enable Import. Clone is in the … menu of a project's card, with its applications to choose from as for
Export, and of an application's page, with the project it goes into; its label starts as the source's. The page stays
where it is after an import or a clone.

## Metrics And Logs Storage

Metrics and logs are intentionally sharded:

- Metrics: one SQLite database per hostname under `/app/data/metrics/`
- Logs: one SQLite database per application under `/app/data/logs/`, and beside them the requests (`requests.db`, Traefik's access lines in columns) and the task logs (`tasks.db`)

Application log search uses SQLite FTS5 with the `trigram` tokenizer, so text is found anywhere in a line. Worker metric shards are populated from
the workers' Telegraf reports (per-minute peaks of 10 s readings); the manager's own shard is populated in-process from cgroup v2 and the data
volume (its single sage container, so no host load average). A container's minute holds only what was measured: a
reading that is missing is empty, never 0. Its disk use is the size of its folder on the worker, which is its volumes
and the few small files Sage writes there, without its image, logs or what it writes outside a volume. Once an hour Sage
sizes the folders on each worker that reports, at the lowest priority, and writes the last size into every minute until the next, also for a
container that isn't running. After a manager restart or a worker's silence the next pass, every 5 minutes, measures
again; one that fails leaves a gap until the next, never a partial size. Traefik's and the applications' logs
arrive via each worker's Vector (the `:9001` ingestion API); the manager keeps the lines of its queued
tasks, captured in-process by a logging handler (no Vector sidecar), as the task logs. Its other lines are
in stdout only, read with `docker logs`.

Log storage is bounded at both ends. On a worker, every container (the four of the stack and each
application) keeps its Docker `json-file` logs in at most five files of 10 MB; the Compose templates set
it, so an application container gets it when it is next deployed. On the manager, a container's shard is
limited to 256 MiB of data and all shards together to 2 GiB or 10% of the data volume, whichever is smaller
(`LOG_SHARD_MAX_BYTES`, `LOG_TOTAL_MAX_BYTES`, `LOG_TOTAL_MAX_DISK_SHARE` in `config.py`), next to the 14-day
retention. Over a limit, the oldest lines go first (by timestamp), down to 90% of it and never below a
container's newest 1,000 lines. The check runs after writes (at most every 30 s) and in the daily cleanup.
The task logs have the same limit as a container's shard and count towards the total.
The limits count the data in the files. After lines are deleted, by a trim or the daily cleanup, a file more than twice
its data (`LOG_SHARD_VACUUM_RATIO`) is rewritten to give its space back, which briefly needs free space for the data left.

## Pushed Updates

The UI keeps one Socket.IO connection to the manager (`/api/socket.io`) and follows topics over it instead of polling: the manager's status (`info`), the workers (`workers`, and one worker as `worker:<hostname>`), an application (`application:<project>/<name>`), the domains (`domains`), the builds and registries (`builds`), the tasks (`tasks`, and the finished ones as `task-history`), the backup and discovery status, the platform backups (`backups`), backups of configured volumes (`volume-backups:<volume id>`) and unknown volumes (`unknown-backups`), a container's or a worker's events (`container-events:<container id>`, `worker-events:<hostname>`), the release, the notifications and the logs (a task's, an application's and the requests). A page loads a topic from its REST route, and the manager pushes the whole state of a state topic each time it changes and each new row of a feed (a notification, a finished task, an event) as it is stored; the page loads again each time the socket connects, so it makes up for what it missed. Socket.IO reconnects and falls back from WebSocket to long-polling by itself, a heartbeat every 10 s shows in an indicator at the top left of the UI, and a connection from another origin is refused. See [backend.md](backend.md) and [frontend.md](frontend.md).

What is pushed, and what the API keeps:
- **A topic is for changes a page did not make:** a background task, the manager's own checks, or another tab. Examples: a container's status while a deploy runs and when it goes to error (`application:<project>/<name>`); a worker going offline or coming back (`workers`, `worker:<hostname>`); a settings check ending (`info`); a worker removed by its background task while its page is open (the topic answers 404 and the page shows not found).
- **A page's own synchronous action is shown by the page,** from the response or by loading again, and needs no topic. Examples: creating or deleting an application (the page that did it reloads or leaves, so a project's application list has no topic); emptying a settings section, which no check follows (the saving page reads `info` back, and another tab sees it at its next `info` push).
- **Where both fit** (a page's own action that another tab or another part of the page also shows), it is decided case by case, in the tracker item that meets it.
- **The API stays complete.** A route returns its whole resource whether or not a topic carries it, and a field is not dropped because the UI gets it from a push: `GET /workers/{hostname}` keeps `ssh` and `setup`, the facts its status was decided from, though the UI reads `view`. What belongs to another resource is not copied in: `GET /api` has no worker count (the workers are `GET /workers`), and an application's containers name their worker without its state (`GET /workers/{hostname}`).

## Heartbeat

With a heartbeat URL saved under Settings → Notifications, the manager sends it a GET request without a body every minute
and after each save of the page. The URL alone says whose heartbeat it is. Each request waits 5 seconds at most and is
sent once more after 2 seconds if the failure clears by itself (a network error, HTTP 5xx or 429); a redirect counts as a failure.

It runs as a task of the operation queue (`send_heartbeat`), so it stops with the manager, its scheduler or its queue, and
while Sage is paused. It goes on while the tailnet or a worker can't be reached, which Sage tells through its own
notices. The page shows when the last one was sent or why it failed, kept in memory only. A failure sends no notice, as the
service then alerts by itself.

### Setting up a monitoring service

1. Create a heartbeat (also called push or cron) check in the service, and have it alert after about 3 minutes
   without a request, so that a restart of Sage doesn't.
2. Copy the check's URL to Settings → Notifications → Heartbeat and save. The page then shows when it was sent.

| Service | Check | URL |
| --- | --- | --- |
| [Healthchecks.io](https://healthchecks.io/docs/http_api/) | Check with a period of 1 minute and a grace time of 2 | its ping URL |
| [Uptime Kuma](https://github.com/louislam/uptime-kuma) | Push monitor | its push URL |
| [Better Stack](https://betterstack.com/docs/uptime/cron-and-heartbeat-monitor/) | Heartbeat | its heartbeat URL |

Any service that takes a GET request on a secret URL works. One that needs a header, such as Gatus, doesn't. Run
a self-hosted one apart from the manager's machine, where the manager reaches it without the tailnet, to which its
container has no route.

## Scheduler And Operation Queue

APScheduler is a pure cron/interval trigger: each scheduled coroutine only calls one of the Manager's request functions (`request_*`), which enqueues the work, and owns no execution or concurrency logic. Recurring triggers cover:

- the workers' observation, which requests their setups and stack repairs, and their paths
- the look at every container's state, and the listing of each worker's container records
- scheduled volume backup dispatch
- per-worker control reconciliation (`reconcile_worker`, every two minutes under `worker:<host>:control`), which converges Traefik networks, certificates, domain routing files and discovery files
- global DNS reconciliation (`reconcile_dns`, every five minutes under `cloudflare`), which removes orphaned domain DNS records, syncs drifted public domain CNAMEs and discovery DNS, and sets up again a worker whose own tunnel or record in Cloudflare drifted
- Cloudflare's connection, which finds what startup did not and repairs the platform tunnel and the manager's record
- the metrics flush
- the settings checks and the release check
- the [heartbeat](#heartbeat)
- platform backup scheduling
- the daily summary, cleanup and certificate renewal

All execution and mutual exclusion live in the operation queue on the `Manager` singleton (`app/utils/queue.py`), which works in memory and stores its tasks as they are accepted, start and end. Routes (deploy, stop, delete, backup, restore, worker removal and reboot) and the cron triggers above enqueue through the same `add_task` path; a single one-second dispatcher starts each pending task whose scopes conflict with no running task and no task queued before it. See [backend.md](backend.md) for the queue model and execution semantics.

## Service Pattern

Services under `app/services/` are global singletons using a shared base pattern:

- one instance per service class
- thread-safe initialization
- per-service reentrant lock for mutable operations

This pattern is central to how the backend is organized.
