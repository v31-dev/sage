# Scenarios

What Sage does in each situation: what happens to the application, what the page shows, what Sage does next by itself
and what is left to you. This page explains the marks and lists the categories; the scenarios are in a file for each
category. The behaviour Sage is meant to follow is in [Recovery](backend.md#recovery).

It is a record of what the code did at the commit each category names, written by reading the code and not by running it;
"(not verified)" marks what was inferred. An entry says what happens, not that it is right, and ends with where that is
decided. Only the `scenario-catalog` skill updates these files, one category at a time, so later changes may be missing:
where they differ, the code is right.

Each entry has a number that stays the same, and a variant its entry's number with a letter, so "Builds 12a" names one. New
entries get the next number, wherever they stand in the file.

**What started it** (main entries; the variants under one inherit it)

- 👤 you, done or refused at once
- 🚀 you, as a task that runs in the background
- ⏰ a schedule
- 🔧 Sage itself, after something it noticed
- ⚡ something outside Sage, or an application itself

**How it ended**

- ✅ did what it should, or came back by itself
- ⏳ not finished: Sage waits or keeps trying
- ❌ failed, refused, or left broken

**Flags** (🔻 and 🗑️ describe an outcome that can be as intended; none of them means a bug by itself)

- 🔻 something is left broken or blocked until you act: an application, a DNS record, a worker, a schedule
- 🗑️ data is deleted or lost for good, whether you asked for it or not
- ⚠️0 harm that must never happen, though no pattern names it: data lost or corrupted, another Sage's resources touched, the
  manager stuck, or a false state or result shown as true
- ⚠️ Sage doesn't follow one of these [patterns](backend.md#recovery) here, so the code or the pattern has to change:
  - ⚠️1 Act on what is known
  - ⚠️2 A failure reaches no further than what it touched
  - ⚠️3 An interruption doesn't change what was asked
  - ⚠️4 A failure is an answer
  - ⚠️5 Partial data is never treated as good
  - ⚠️6 What can't be trusted is stopped
  - ⚠️7 Failed work is told where the user will see it

## Applications

### [Projects, applications and their configuration](scenarios/projects-applications-and-their-configuration.md)

_Creating, editing, importing, exporting, cloning and deleting projects and applications, with their variables, files, volumes and response headers, and what a change means for what already runs. The backups that a deleted volume leaves are in Stored backups._
_Last checked: `c8a2adb7` (2026-12-25)._

### [Deploying, stopping and deleting containers](scenarios/deploying-stopping-and-deleting-containers.md)

_Adding a container to a worker, and its Deploy, Stop and Delete, for one or for all, from the request to its end, also when it waits, fails or is cut off. Building an image is in Builds, and a container nobody is acting on in Running containers._
_Last checked: `c3b64af` (2026-12-24)._

### [Builds](scenarios/builds.md)

_Building a Git application's image: the choice of its worker, the build, its cancellation and history, and each build worker's registry with its cleanup and repair. Pulling a built image onto a container's worker is in Deploying, stopping and deleting containers._
_Last checked: `f04a644` (2026-12-24)._

### [Running containers](scenarios/running-containers.md)

_What happens to a container while nobody is acting on it: its application crashes, hangs or turns unhealthy, its worker reboots or goes silent, it is changed by hand, or its record or its runtime is missing, unreadable or left over; and opening a shell in it. A cut-off Deploy, Stop or Delete is in Deploying, stopping and deleting containers, a cut-off backup or restore in Volume backups or Volume restores._
_Last checked: `c3b64af` (2026-12-24)._

### [Domains and discovery](scenarios/domains-and-discovery.md)

_A Domain's creation, change and deletion, its DNS records and routes, the requests that reach an application through it, calls between applications, and the discovery files. Certificates, tunnels and the account behind them are in Certificates and Cloudflare._
_Last checked: `284e9e5` (2026-12-24)._

## Backups

### [Volume backups](scenarios/volume-backups.md)

_Backing up a container's volumes, by hand, by a schedule or for a slot missed while Sage was down, with the application stopped, paused or running, and what becomes of the container. Its file in S3 afterwards is in Stored backups._
_Last checked: `c3b64af` (2026-12-24)._

### [Volume restores](scenarios/volume-restores.md)

_Putting a backup into a container's volume, its own or another's, with and without commands, and the acknowledgement of a restore that didn't finish._
_Last checked: `c8a2adb7` (2026-12-25)._

### [Stored backups](scenarios/stored-backups.md)

_The backups already in S3, of volumes and of the platform: listing, finding, downloading, noting and deleting them, clearing the store, their retention, and what is changed in S3 by hand or by another Sage._
_Last checked: `c3b64af` (2026-12-24)._

### [Platform backups and restores](scenarios/platform-backups-and-restores.md)

_Backing up Sage's own configuration, by hand or by its schedule, and restoring it, also on a new Sage, with what a restore means for the workers, containers and Domains as they are by then. A platform backup's slot missed while Sage was down is here too._
_Last checked: `c3b64af` (2026-12-24)._

## Workers

### [Adding, changing and removing workers](scenarios/adding-changing-and-removing-workers.md)

_A worker's setup: adding it, changing its subdomain or its builds, setting it up again by itself or by a resync, what someone changes by hand of that setup, a worker of another Sage, and removing it, also when it can't be reached._
_Last checked: `929eeb8` (2026-12-24)._

### [Running workers](scenarios/running-workers.md)

_A worker that is set up: its connection, reports and status, its reboot, its own services with their repair, its disk, memory and clock, and the daily cleanup on it. What its containers do meanwhile is in Running containers, its registry in Builds, its tunnel in Certificates and Cloudflare._
_Last checked: `284e9e5` (2026-12-24)._

## Sage

### [Certificates and Cloudflare](scenarios/certificates-and-cloudflare.md)

_The certificates of Sage and of the workers, from their issue to their renewal and retirement, the Cloudflare account, zone and token, and the tunnels, also when they are changed by hand. A Domain's own records and routes are in Domains and discovery._
_Last checked: `929eeb8` (2026-12-24)._

### [Settings and notifications](scenarios/settings-and-notifications.md)

_Saving, testing and checking the settings, S3 and the notification channels among them, the status each section shows, what saving another S3 means for the backups, the sending of notices and of the daily summary, and the overview on Home. What an unavailable service does to other work is with that work._
_Last checked: `269a4ab` (2026-12-23)._

### [Metrics, logs and history](scenarios/metrics-logs-and-history.md)

_What is collected and kept to look at later: the graphs, the logs of applications, requests and tasks, the events and the history of tasks, with the gaps in them, their retention and the daily cleanup of what Sage keeps itself._
_Last checked: `284e9e5` (2026-12-24)._

### [Sage itself](scenarios/sage-itself.md)

_The manager's own life: its first start, a restart, stop, kill or pause, its queue and database, disk and tailnet connection, changed environment variables, a second Sage beside it, removing it, how its pages are reached, and their losing contact with it. What a first start or a changed variable does at Cloudflare and to the certificates is in Certificates and Cloudflare. What an interruption does to one piece of work is with that work. Upgrades are in Upgrading Sage._
_Last checked: `c3b64af` (2026-12-24)._

### [Upgrading Sage](scenarios/upgrading-sage.md)

_New releases and how Sage finds them, an upgrade with what it changes in Sage's data and leaves to do by hand, a start that refuses the data, and going back to an earlier version. The workers' setup after an upgrade is in Adding, changing and removing workers._
_Last checked: `284e9e5` (2026-12-24)._
