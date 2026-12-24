# Scenarios

What Sage does in each situation: what happens to the application, what the page shows, what Sage does next by itself
and what is left to you. It is a reference for debugging and for checking a design against what happens today. The
behaviour it follows is in [Recovery](backend.md#recovery).

The entries come from reading the code, not from running it, and "(not verified)" marks what was inferred. Each ends with
where the behaviour is decided. Only the `scenario-catalog` skill updates this file, one category
at a time, and each says at which commit it was last checked. Later changes may not be in it yet: where they differ, the code is
right.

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
  manager stuck, or something false shown as true
- ⚠️ Sage doesn't follow one of these [patterns](backend.md#recovery) here, so the code or the pattern has to change:
  - ⚠️1 Act on what is known
  - ⚠️2 A failure reaches no further than what it touched
  - ⚠️3 An interruption doesn't change what was asked
  - ⚠️4 A failure is an answer
  - ⚠️5 Partial data is never treated as good
  - ⚠️6 What can't be trusted is stopped
  - ⚠️7 Failed work is told where the user will see it

## Applications

### Projects, applications and their configuration

_Creating, editing, importing, exporting, cloning and deleting projects and applications, with their variables, files, volumes and response headers, and what a change means for what already runs. The backups that a deleted volume leaves are in Stored backups._
_Last checked: never._

### Deploying, stopping and deleting containers

_Adding a container to a worker, and its Deploy, Stop and Delete, for one or for all, from the request to its end, also when it waits, fails or is cut off. Building an image is in Builds, and a container nobody is acting on in Running containers._
_Last checked: `269a4ab`._

- 👤 ✅ You add a container on a worker: it appears as "checking" for up to a minute, then "inactive" with "Not deployed". Nothing runs until you deploy it, and no Deploy follows by itself. `app/services/applications/commands.py:attach_container`
  - ✅ The worker is offline: it can be added all the same and shows "unreachable", or "checking" while nothing is known of the worker yet. A Deploy has to wait for the worker, since one asked now is refused. `app/services/containers/decisions.py:decide_container`
- 👤 ❌ Adding a container is refused in the dialog when the worker already holds one of this application (also one still being deleted), is being removed or is gone, when the application was deleted, or while Sage is paused, restoring or stopping. `app/services/applications/commands.py:attach_container`
- 🚀 ✅ You deploy a container: its image is pulled while the old version still runs, then the old version is stopped, its files are written and the new one is started and checked. The page shows "deploying", then "active", a notice names the version, and Event Logs and the application's logs keep it. The application is down between the stop and the start. `app/services/manager/containers.py:deploy_container`
  - ✅ Nothing changed since the last Deploy: it is replaced and started anew all the same, with the image its tag names now. There is no separate restart, so this is how to restart one. `app/services/manager/containers.py:deploy_container`
  - ✅ The application has a health check: the Deploy ends once the container is healthy. Without one it ends as soon as the process runs, so an application that fails some seconds later was deployed with success and then shows "exited". `app/templates/worker/application/compose.yml`
  - ✅ Emergency mode is on: `sleep` runs in place of the application, with its volumes and files. The page shows "emergency" and the notice says so, but the application itself answers nobody until you turn the mode off and deploy again. `app/services/containers/rendering.py:render_placement`
  - ✅ You leave or close the page: the Deploy goes on, and its end is told by the notice. `app/utils/queue.py:TaskQueue`
- 🚀 ✅ 🗑️ A Deploy after a volume was deleted from the application removes that volume's folder from the worker. Until that Deploy the data is still there; afterwards only its backups are left. Only the task's log says what was removed. `app/services/manager/containers.py:deploy_container`
- 🚀 ✅ 🗑️ A Deploy or a Stop removes the old container itself, so whatever the application wrote outside its volumes is lost, also in a folder its image declares as a volume but Sage doesn't know (that data stays on the worker in a Docker volume nothing uses again). `app/services/manager/lifecycle.py:stop_runtime`
- 🚀 ✅ You deploy a Git application: its image is built first, and the container runs on as "Deploy waiting for its build". Once it is built, the Deploy pulls it onto the container's worker and goes on as any other. `app/services/manager/containers.py:request_deploy`
- 🚀 ✅ You ask Deploy all: every container gets a Deploy with the same settings, taken as you asked, and a Git application is built once for all. They run at the same time, so all of them can be down together; each succeeds or fails by itself. `app/services/manager/containers.py:request_deploy_all`
- 👤 ❌ A Deploy is refused at once, with the reason on the button or in a message, and nothing changes: no image or repository is set, a reference has no value, the registry credentials aren't valid JSON, no worker that builds is online, the container is gone, busy with another action, being stopped, deleted or recovered, or has a restore to acknowledge, or Sage is paused, restoring or stopping. `app/services/containers/decisions.py:container_refusal`
  - ❌ Sage can't write its database (its disk is full, say): a Deploy, a Stop or a Delete is refused with that reason, and one already waiting doesn't start until it can be written again. `app/utils/queue.py:TaskQueue`
- 👤 ❌ Deploy all or Stop all is refused for every container when one of them can't take it, for example one still being deleted from an offline worker, and when there is no container. The others can still be deployed or stopped one by one. `app/services/manager/lifecycle.py:application_containers`
- 👤 ⏳ A Deploy waits while Sage prepares, cleans or restarts the worker, or another action such as an automatic backup or a start after a reboot runs on the container. The page shows "Deploy waiting", not what for, and the container runs on meanwhile; it starts once that has ended, with no limit to the wait. `app/utils/queue.py:next_to_start`
  - ✅ You edit the application meanwhile: the Deploy still uses the settings as they were when you asked, and afterwards the page shows "Configuration changed". `app/services/applications/deploy_input.py:capture_deploy_config`
  - ✅ You ask for a Deploy again before it started: the newer one takes its place, with the settings as they are now. Once it runs, another is refused as busy. `app/utils/queue.py:admit`
  - ✅ You no longer want the Deploy: Cancel ends it, but Cancel is the container's Stop, so the version still running is stopped too. Only a Git application's Deploy can be given up alone, by cancelling its build. `ui/src/pages/Application/StopApplicationButton.vue`
  - ⏳ Sage is paused: a waiting Deploy, Stop or Delete starts once you resume it, or after a restart of Sage; one already running goes on to its end. `app/utils/queue.py:next_to_start`
- 🚀 ❌ The image can't be pulled: a wrong name or tag, missing or refused credentials, a registry that is down or limits you, a full disk on the worker, Docker not answering, the connection lost, or more than 15 minutes. The container is left as it was, still running its old version, a notice says why, and Sage doesn't try again. `app/services/manager/containers.py:pull_image`
  - ❌ A Git application's image was built, but the worker that holds it is offline or was removed: the same, and a new Deploy builds it on another worker if one is online. `app/services/manager/containers.py:pull_build`
  - ❌ What earlier work left running on the worker can't be stopped first: the same, and nothing is pulled. `app/services/manager/lifecycle.py:begin_lifecycle`
  - ❌ ⚠️7 You deploy again within 15 minutes and it is refused or fails with the same message: no second notice is sent, and where the container was left as it was the page goes back to its earlier state. Only Event Logs and Tasks show the second failure. `app/services/notification.py:Notifications`
- 🚀 ❌ ⚠️7 A Deploy is accepted and then refused as it starts, and nothing tells you: its worker can't be reached, its CPU limit is more than the worker has, the action before it was cut off or left an incomplete restore, a volume was deleted as you asked, or another Sage's record is there. The container is left as it was, the page shows "deploying" and then its earlier state, and only Event Logs and Tasks say "rejected". Sage doesn't try again. `app/services/manager/lifecycle.py:begin_lifecycle`
- 🚀 ❌ The build a Deploy waits for fails: every Deploy waiting for it is refused, the containers run on with their old version, and one notice, the build's, says why. `app/services/manager/containers.py:deploy_container`
  - ❌ You cancel the build: its Deploys end as refused and the containers are left as they were, with no notice, only in Event Logs and Tasks. `app/services/manager/builds.py:cancel_build`
  - ❌ ⚠️7 You deploy one container while a build for several is waiting or running: the build is cancelled, so the Deploys of the other containers are refused and those keep their old version. The question before it names only the build, and no notice tells of the others. `app/services/manager/builds.py:build_request`
- 🚀 ❌ 🔻 The new version doesn't start: its command is wrong, it exits, runs out of memory, turns unhealthy, isn't up within 15 minutes, or a CPU limit is over what the worker has and Sage didn't know. The old version is already gone, and nothing puts it back: the container is stopped and shows "failed" with the reason, a notice says why, and it stays down until you deploy it again. `app/services/manager/lifecycle.py:fail_lifecycle`
  - ❌ 🔻 The application is a job that does its work and ends: that counts as a failed Deploy too, since a container has to keep running. `app/services/manager/containers.py:deploy_container`
  - ❌ 🔻 The old version can't be stopped, or the new files can't be written (the worker's disk is full): the same end. A container that can't be confirmed stopped shows "recovering", and the stop is repeated every minute while the worker reports. `app/services/manager/containers.py:recover_container`
- 🚀 ❌ 🔻 ⚠️2 The worker's disk is too full for the note Sage makes there before it stops the old version: the Deploy fails with a notice, and the old version, which it hadn't touched, is stopped as well. As that can't be noted either, the page shows "exited" as if the application had stopped by itself. It stays down until you free space and deploy again (not verified). `app/services/manager/lifecycle.py:fail_lifecycle`
- 🚀 ❌ 🔻 The worker or its Docker restarts, or the connection to it is lost, after the old version was being stopped: the Deploy failed, with a notice. The page shows "recovering"; once the worker reports again, whatever runs there is stopped, the container shows "failed" with a second notice, and you have to deploy it again, since the Deploy may be what took the worker down. `app/services/manager/containers.py:recover_container`
  - ✅ The connection drops for a moment just as one of the Deploy's commands starts: Sage connects again and goes on. `app/services/tailscale.py:Tailscale`
  - ✅ The worker's reports stop while SSH works: the Deploy runs and succeeds all the same, and the page turns to "checking" half a minute later until reports come back. `app/services/containers/runtime.py:runtime_of`
- 🔧 ✅ Sage stops, restarts or is killed while a Deploy waits or runs. Afterwards the page shows "Deploy waiting", and once the worker reports again Sage asks for it anew, for a Git application with the build it had. A container it was already changing is first stopped, with a warning notice, and is then deployed. `app/services/manager/containers.py:observe_containers`
  - ✅ The Deploy had already ended on the worker: it isn't done again, only its history and, for a success, its notice are added. `app/services/manager/lifecycle.py:record_completed_deploy`
  - ⏳ The worker doesn't report, or the one that holds the built image is offline: the Deploy keeps waiting, without saying what for, for days if need be, and goes ahead when they are back. `app/services/containers/decisions.py:reconciliation`
  - ✅ Its build was cut off as well: the build is asked again, once for all the Deploys that wait for it, with the branch's commit as it is by then. `app/services/manager/builds.py:request_build_again`
  - ❌ 🔻 The application's settings changed meanwhile, its build was cancelled or its image is gone, or no worker is enabled for builds any more: it isn't deployed, and a notice says why and that it wasn't resumed. If the old version was already stopped it stays down until you deploy it. `app/services/manager/containers.py:resumable_deploy`
  - ❌ 🔻 Sage's record on the worker can't be read, so the Deploy may have ended already: the container is stopped, a notice asks for a new Deploy, and nothing is repeated. `app/services/manager/containers.py:recover_container`
  - ❌ 🔻 ⚠️7 Stopping what the cut-off Deploy left doesn't work: the page stays "recovering" and Sage repeats it every minute, while Deploy is refused. No notice says that it keeps failing, only Event Logs. `app/services/manager/containers.py:recover_container`
- 🔧 ✅ Sage's database can't be written while a Deploy runs (its disk is full): what was done on the worker stands. Once it can be written again, a Deploy that had ended there gets its history, and its notice if it succeeded; one that hadn't is done again. `app/services/manager/queue.py:check_stored_tasks`
- 🚀 ✅ You stop a container: the page shows "stopping", the application gets Docker's 10 seconds to end before it is killed, and the container is "inactive" with a notice. It stays stopped, also after its worker or Sage restarts, until you deploy it; there is no Start that keeps the version it ran. `app/services/manager/containers.py:stop_container`
  - ✅ It had failed, crashed or was being recovered: Stop clears that, and it is "inactive". A stopped container's Stop button is disabled, but Stop all and the API stop it once more, with another notice. `ui/src/pages/Application/StopApplicationButton.vue`
  - ✅ Its last volume restore may be incomplete: it is stopped, and the notice, a warning, says that the restore still has to be acknowledged. `app/services/manager/containers.py:stop_container`
- 🚀 ✅ You stop a container while something is waiting or running on it (the button then reads Cancel): what waits is removed, what runs is cut off, and then the container is stopped. A Deploy counts as cancelled, also one that was only pulling, and a running backup is cancelled. `app/services/containers/decisions.py:PRECEDENCE`
  - ✅ A Deploy was waiting for its build: the build goes on to its end though nothing waits for it. Only Stop all cancels the build too. `app/services/manager/containers.py:request_stop_all`
  - ✅ You, or someone else, ask for the Stop again: it joins the one already asked. A Deploy asked before the Stop is done is refused. `app/services/manager/lifecycle.py:lifecycle_request`
- 👤 ❌ A Stop is refused at once while the container is being deleted or is gone, and while Sage is paused, restoring or stopping. `app/services/containers/decisions.py:container_refusal`
- 🚀 ⏳ A Stop can't be done: its worker can't be reached, or Docker there doesn't stop the container. A notice says so, the page stays "stopping", and Sage asks again every minute for as long as the worker reports, with a notice at most every 15 minutes, until it is done. Meanwhile the application may still run, and only a Delete is accepted. `app/services/manager/containers.py:observe_containers`
  - ⏳ The worker is offline or sends no reports: nothing is tried until it reports again, whether that takes minutes or weeks, and then the container is stopped without asking you. `app/services/containers/decisions.py:reconciliation`
  - ✅ Sage or the worker restarts while the Stop waits or runs: it is asked again once the worker reports, without a warning. `app/services/containers/commands.py:follow_task`
- 🚀 ✅ 🗑️ You delete a container: it is stopped and removed with the data of its volumes on that worker, and its Domains, which the question names; it doesn't name the volumes. The page shows "deleting", then a notice. Backups in S3 stay, and the application's logs until they expire, but its Event Logs go. `app/services/manager/containers.py:delete_container`
  - ✅ Something waits or runs on it, a Stop included: that is removed or cut off first, and a running backup is cancelled. A build that its Deploy waited for goes on. `app/services/containers/decisions.py:PRECEDENCE`
  - ✅ You add the application to the same worker again: that is a new container with empty volumes. Neither this nor a container on another worker gets the old data, unless you restore a backup into it. `app/services/containers/placement.py:volume_dir`
  - ✅ You ask for the Delete again: it joins the first one, and the button is disabled. It can't be taken back: Deploy and Stop are refused from then on. `ui/src/pages/Application/DeleteContainerButton.vue`
- 👤 ❌ A Delete is refused at once only when the container is gone already, when a forced Delete of it is under way, or while Sage is paused, restoring or stopping. `app/services/manager/lifecycle.py:lifecycle_container`
- 🚀 ⏳ 🔻 A Delete can't be done: its worker can't be reached, or stopping it or removing its files fails, also because the worker's disk is full. A notice says so, the page stays "deleting", and Sage asks again every minute while the worker reports. Until it is done the worker can't be removed, nor the application deleted. `app/services/manager/containers.py:delete_container`
  - ⏳ 🔻 The worker never comes back: the Delete waits for good. The Worker page then offers Force Delete, once the worker is shown as "offline". `ui/src/pages/Worker/WorkerContainerCard.vue`
  - ⏳ 🔻 Sage can't reach the worker while its tunnel still answers ("tunnel only"): Force Delete isn't offered, so the container can only be waited for, or deleted through the API with `force`. `app/services/workers/decisions.py:connectivity`
  - ⏳ 🔻 The record on the worker is another Sage's: every Delete and Stop is refused, also a forced Delete while the worker answers, with a notice, and is asked again without an end (not verified how it comes to that). `app/services/containers/decisions.py:lifecycle_refusal`
  - ✅ Sage or the worker restarts while the Delete waits or runs: it is asked again once the worker reports, whatever was already removed. `app/services/containers/commands.py:follow_task`
- 🚀 ✅ You force a Delete on an offline worker's page: the container goes from Sage at once with its Domains, and nothing is done on the worker, where it may still run. A warning notice says that its files stay there. `app/services/manager/containers.py:delete_container`
  - ✅ The worker answers after all: it is an ordinary Delete, its files included. `app/services/manager/lifecycle.py:begin_lifecycle`
  - ✅ 🗑️ ⚠️0 The worker comes back later, still in Sage: Sage stops what it finds of the container and deletes its files, the volumes' data included, with only "Removed a leftover container". Both the question and the notice of the forced Delete had said that the files stay as they are. `app/services/manager/containers.py:cleanup_orphan`
  - ⏳ ⚠️3 Sage restarts before the forced Delete ran: it comes back as an ordinary one, which waits for the worker. Nothing says so; the page stays "deleting" until you force it again. `app/services/containers/decisions.py:INTENTS`
- 👤 ❌ Your request gets no answer because the connection to Sage drops: the page shows an error though the Deploy, Stop or Delete may have been accepted. The container's state on the page tells once it is connected again (not verified). `ui/src/pages/Application/DeployApplicationButton.vue`
- ⚡ ✅ A new image is pushed under the tag an application uses, or a new commit to its repository: nothing is deployed and the page doesn't show it. The next Deploy takes it. `app/services/manager/containers.py:request_deploy`

### Builds

_Building a Git application's image: the choice of its worker, the build, its cancellation and history, and each build worker's registry with its cleanup and repair. Pulling a built image onto a container's worker is in Deploying, stopping and deleting containers._
_Last checked: never._

### Running containers

_What happens to a container while nobody is acting on it: its application crashes, hangs or turns unhealthy, its worker reboots or goes silent, it is changed by hand, or its record or its runtime is missing, unreadable or left over. A cut-off Deploy, Stop or Delete is in Deploying, stopping and deleting containers, a cut-off backup or restore in Volume backups or Volume restores._
_Last checked: never._

### Domains and discovery

_A Domain's creation, change and deletion, its DNS records and routes, the requests that reach an application through it, calls between applications, and the discovery files. Certificates, tunnels and the account behind them are in Certificates and Cloudflare._
_Last checked: never._

## Backups

### Volume backups

_Backing up a container's volumes, by hand, by a schedule or for a slot missed while Sage was down, with the application stopped, paused or running, and what becomes of the container. Its file in S3 afterwards is in Stored backups._
_Last checked: never._

### Volume restores

_Putting a backup into a container's volume, its own or another's, with and without commands, and the acknowledgement of a restore that didn't finish._
_Last checked: never._

### Stored backups

_The backups already in S3, of volumes and of the platform: listing, finding, downloading, noting and deleting them, clearing the store, their retention, and what is changed in S3 by hand or by another Sage._
_Last checked: never._

- 👤 ✅ ⚠️0 You save an S3 bucket and path that another Sage uses too: neither notices. Each lists the other's platform backups as its own and deletes the other's old backups after 14 days, and Delete all backups deletes those of both. `app/services/manager/backup_catalog.py:clear_store`

### Platform backups and restores

_Backing up Sage's own configuration, by hand or by its schedule, and restoring it, also on a new Sage, with what a restore means for the workers, containers and Domains as they are by then. A platform backup's slot missed while Sage was down is here too._
_Last checked: never._

## Workers

### Adding, changing and removing workers

_A worker's setup: adding it, changing its subdomain or its builds, setting it up again by itself or by a resync, a worker of another Sage, and removing it, also when it can't be reached._
_Last checked: never._

### Running workers

_A worker that is set up: its connection, reports and status, its reboot, its own services with their repair, its disk, memory and clock, and the daily cleanup on it. What its containers do meanwhile is in Running containers, its registry in Builds, its tunnel in Certificates and Cloudflare._
_Last checked: never._

## Sage

### Certificates and Cloudflare

_The certificates of Sage and of the workers, from their issue to their renewal and retirement, the Cloudflare account, zone and token, and the tunnels, also when they are changed by hand. A Domain's own records and routes are in Domains and discovery._
_Last checked: never._

### Settings and notifications

_Saving, testing and checking the settings, S3 and the notification channels among them, the status each section shows, what saving another S3 means for the backups, the sending of notices and of the daily summary, and the overview on Home. What an unavailable service does to other work is with that work._
_Last checked: `269a4ab`._

- 👤 ✅ You save valid values in a section: they are stored and in use at once, without a restart. The page says "… settings saved", shows "Applying", and then what the check of them found. They are not checked before they are stored, so wrong ones stay saved until you change them. `app/services/manager/settings.py:settings_saved`
  - ✅ Nothing differs from what is saved: Save is disabled ("Nothing has changed."), and through the API it does nothing. So saving again doesn't check the section again. `app/services/settings.py:set`
  - ✅ You close the page or go elsewhere before saving: the page asks first, and Reset brings back what is saved. `ui/src/pages/Settings/SettingsSection.vue`
  - ✅ Two pages change the same section: the last Save wins with every field of its page, also those only the other one changed. Neither page is told, and an open one keeps showing what it loaded. `ui/src/pages/Settings/SettingsSection.vue`
  - ✅ A check of the earlier values is still running, or Sage stops right after the Save: the result for the earlier values is dropped, and the saved ones are checked, after a stop at the next start. `app/services/settings.py:record_check`
  - ❌ Sage refuses the values: only some of the S3 fields are filled in, or the endpoint is not a valid HTTP or HTTPS address; through the API also an unknown field or a value that isn't text. The reason shows under the form and the old values stay. S3 always needs a base path, and "/" stands for the bucket's root. `app/services/settings.py:validate_section`
  - ❌ Sage is paused, restoring or stopping, or can't write to its database: nothing is saved or tested, and the page says why. While Sage is paused the buttons are disabled and the fields read-only. `app/api.py:refuse_changes_unless_running`
  - ❌ ⚠️0 The database fails just after new S3 values were stored: the page says that Sage can't write to its database, though the values are saved and in use. The backups in that S3 are not looked for until Sage restarts or you choose Discover backups. `app/services/manager/settings.py:settings_saved`
  - ❌ The page can't load the saved values: it says so instead of showing the fields, with a Retry button. `ui/src/pages/Settings/SettingsSection.vue`
- 👤 ✅ You save S3, for the first time or for another bucket, endpoint or path: new backups go there, and Sage lists the backups it already finds there. Nothing is copied or moved. `app/services/manager/settings.py:settings_saved`
  - ✅ There were backups in the earlier place: they stay there, but Sage no longer shows, restores, expires or deletes them. Saving the earlier values again lists them again. `app/services/backups/payload.py:platform_backups`
  - ✅ A backup or restore is running: it finishes in the S3 it began with, and its backup is then not listed. One that is still waiting fails, since "the backup storage has changed". `app/services/manager/backups.py:configured_session`
  - ✅ Only the keys changed: the listed backups stay. Work already running goes on with the earlier keys, and fails if those are revoked meanwhile (not verified). `app/services/s3.py:S3Session`
  - ❌ ⚠️7 S3 can't be reached or refuses as you save: the values are saved, the section shows "Retrying" or "Error", and the backups already there aren't listed. Sage doesn't look for them again when S3 answers later, and only the failed task on the Tasks page says so: choose Discover backups on the Backups page. `app/services/manager/backup_catalog.py:discover_backups`
  - ✅ You empty all S3 fields: the section shows "Not configured", backups can't be asked for, and the scheduled ones are skipped without a notice. The backups stay in the bucket, no longer listed, and show again once you save the same S3. `app/services/manager/platform.py:request_platform_backup`
- 👤 ✅ ⚠️0 You save a Discord webhook: every notice sent from then on goes there too, those already waiting included. The page says that saving sends a test message, but none is sent: only Send test message does that. `app/services/manager/settings.py:check_setting`
  - ❌ ⚠️0 The address answers but is no webhook, such as the link of an ordinary web page: the section shows "OK" and "Webhook valid: Discord", while no message ever arrives and only Sage's log says so. Send test message shows the failure. `app/services/notification.py:check_config`
  - ✅ You empty the webhook: the section shows "Not configured". Notices then show only in Sage, and the daily summary is not made. `app/services/manager/summary.py:request_summary`
- 🚀 ✅ You test S3 or notifications, with the values as typed, saved or not: S3 is listed and a small object written and deleted, and Discord gets a test message. Every open page of the section shows the result. Nothing is saved, and the section's status changes only at its next check. `app/services/manager/settings.py:run_test`
  - ❌ The test fails, because a field is missing, the service can't be reached or refuses, or the S3 keys may read but not write or delete: the reason shows under the form. A call that gets no answer is given up after 5 seconds and tried once more. `app/services/manager/settings.py:describe_check_error`
  - ❌ A test of the section is already waiting or running: the button is busy, and through the API a second one is refused. `app/services/manager/settings.py:request_test`
  - ❌ ⚠️7 A test fails after you left the page, or while the page has no connection to Sage: its reason shows only in the task's log on the Tasks page. No notice is sent, and the section's page doesn't show it later. `app/services/manager/settings.py:run_test`
  - ❌ ⚠️7 Sage stops or is killed during a test: the button is free again after the restart, without a result or a notice, and the Tasks page shows it as interrupted. Test again. `app/services/manager/queue.py:ONE_TIME`
  - ❌ The S3 test is cut off, or its keys may not delete: its empty object `.sage-check-…` stays under the base path. It does no harm, and Sage never removes it, also not with Delete all backups. `app/services/s3.py:check_config`
- 👤 ❌ You want to change or test the Tailscale or Cloudflare settings in Sage: their pages are read-only, without Save or Test. Change the environment variables and restart Sage. `app/services/settings.py:SETTING_DEFINITIONS`
- ⏰ ✅ At its start and every 5 minutes, Sage checks each configured section without changing anything: S3 is listed, the webhook read, the Cloudflare token, zone, account and tunnel looked up, and the manager's tailnet node asked. The sidebar and the page show "OK" and what was verified. `app/services/manager/settings.py:request_settings_checks`
  - ⏳ There is no result yet, after a start, a Save or a platform restore: the section shows "Applying" and "Checking…". A section that isn't configured is not checked and shows "Not configured". `app/services/settings.py:section_status`
  - ⏳ The service can't be reached, is failing or asks Sage to slow down: the check tries once more, then the section shows "Retrying" with the reason, and the next check sees when it is back. No notice is sent. A mistyped host name shows as "Retrying" too, though it never clears by itself. `app/services/manager/settings.py:check_setting`
  - ❌ 🔻 The service refuses: the S3 keys were revoked, the bucket is gone, the webhook was deleted, or the Cloudflare token lost its rights. The section shows "Error" with the reason, and no notice is sent. Sage goes on trying its work with these settings, and each such piece fails on its own, until you save others (for Cloudflare, change the variables and restart) or the service accepts them again. `app/services/manager/settings.py:check_setting`
  - ✅ The S3 keys may read but not write: the check only lists the bucket, so the section shows "OK" and "Bucket reachable.", while backups fail. Only a test finds it before a backup does. `app/services/manager/settings.py:_test_s3`
  - ⏳ Sage is paused before a check or a test has started: it waits until Sage resumes. Until then the section keeps its last status, or "Applying" after a Save. `app/utils/queue.py:next_to_start`
  - ❌ 🔻 The saved S3 endpoint, accepted by an earlier version of Sage, is no longer valid: Sage starts with S3 off, and the section shows "Error" with what to correct. A backup you ask for is refused with "S3 is not configured.", and the scheduled ones are skipped without a notice until you save a valid endpoint. `app/services/s3.py:install`
  - ✅ 🗑️ A new version of Sage no longer has a section or a field: its saved value is deleted at the start. Only Sage's own output says so for a section, and nothing for a field. `app/services/settings.py:load_all`
- 🔧 ✅ Cloudflare is connected and its last check was good: its section shows "OK", with the tunnel's health and when the first certificate expires. It stays "OK" while that health is "down", as only the text says. `app/services/settings.py:section_status`
  - ⏳ Certificates are being renewed: the section shows "Applying" until that ends. `app/services/manager/settings.py:APPLYING_TASKS`
  - ⏳ Sage isn't connected to Cloudflare since its start: the section shows "Retrying", or "Error" when Cloudflare refused, with "Not connected to Cloudflare" and the reason. Sage tries again every 2 minutes. `app/services/cloudflare.py:connection`
  - ❌ A certificate is not valid or could not be renewed: the section shows "Error" and names it. While the check itself fails, the section shows only that, and the certificate's error is on its card below. `app/services/settings.py:section_status`
  - ⏳ The platform's tunnel was deleted in Cloudflare: the section shows "Error" once a check finds it missing, until Sage has made it again, within 2 minutes, and the next check has passed. `app/services/manager/settings.py:_test_cloudflare`
  - ⏳ Cloudflare limits Sage's requests and says for how long: the check waits that long, and the section keeps its last status meanwhile. `app/utils/retry.py:retry`
- 🔧 ✅ The manager's tailnet node runs: the Tailscale section shows "OK", the node's name and how many other machines it sees. When another machine already had TS_NAME, it says which name the node got instead, still as "OK". `app/services/manager/settings.py:_test_tailscale`
  - ❌ 🔻 The node is logged out, stopped, or doesn't answer Sage within 5 seconds: the section shows "Error" with the reason, and no notice is sent. Sage's page is reached through the same node, so you may only see that it doesn't open (not verified). `app/services/manager/settings.py:_test_tailscale`
- 🔧 ✅ Sage has something to tell, a success as well as a failure: the notice shows at once in the bell's list of every open page, which marks it as new, and is sent to Discord with a link to its page. Errors and warnings are also on Home for 24 hours. You can't choose which notices Discord gets. `app/services/notification.py:notify`
  - ✅ No webhook is set: the notice shows only in Sage. `app/services/notification.py:dispatch`
  - ✅ A page was closed or had no connection: it loads what it missed when it is back. Notices in a row that are the same show as one with their number. `ui/src/components/layout/NotificationsList.vue`
  - ❌ ⚠️0 The bell's list can't be loaded: it says "No notifications", though there may be some, until the page is reloaded or connects again. `ui/src/components/layout/NotificationsList.vue`
  - ✅ ⚠️7 Sage's data was replaced by a platform restore or started anew: a browser that saw more notices before doesn't mark new ones on the bell, failures included, until you open the bell once or their number has caught up. They are in the list all the same. `ui/src/components/layout/NotificationsList.vue`
  - ✅ TS_NAME or the domain changed since the notice: its link still leads to Sage's address of that time. `app/services/notification.py:notify`
- 🔧 ✅ The same error or warning comes up again within 15 minutes: it is only logged, neither listed nor sent. A failure that goes on is so told about every 15 minutes, for as long as it lasts. `app/services/notification.py:_is_repeat`
  - ✅ Its text differs, a success of the same thing came between, or Sage restarted: it is told at once. Successes and plain information are never held back. `app/services/notification.py:_is_repeat`
- ⚡ ❌ Discord can't be reached or refuses the message: Sage tries once more after 2 seconds if that may help, then gives up and never sends it later. The notice stays in Sage's list; that Discord didn't get it is only in Sage's log, and the section shows it only if its own check fails too. `app/services/notification.py:dispatch`
  - ❌ Many notices come at once, as after Deploy all: they are sent one after another, so late ones arrive late. Those that Discord refuses for coming too fast are tried once more after 2 seconds, however long it asks to wait, and are then lost there. `app/services/notification.py:_request_webhook`
  - ❌ The text is longer than Discord takes, such as an error naming very many Domains: Sage doesn't shorten it, so Discord refuses it (not verified). `app/services/notification.py:_discord_payload`
  - ❌ Sage stops or is killed before the message is sent: Discord never gets it, and the notice is in Sage's list. `app/utils/executor.py:submit_with_context`
- 🔧 ✅ Sage can't write to its database: a notice is still sent to Discord, but is not in the bell's list, also not later. `app/services/notification.py:notify`
  - ❌ ⚠️7 No webhook is set, or Discord can't be reached either: the notice is only in Sage's own output, and the same one is held back for 15 minutes. The red banner on every page says that the database can't be written, not what failed. `app/services/notification.py:notify`
- ⏰ ✅ At 08:00, in UTC unless the container has another time zone, Discord gets the daily summary: the workers, containers and Domains as they are now, and the deploys, backups, errors and warnings of the last 24 hours. It is marked as an error or a warning when something is wrong. The bell's list doesn't have it. `app/services/manager/summary.py:send_summary_notification`
  - ✅ Sage's history was emptied by a platform restore: the deploys, errors and warnings count only what came after it. `app/services/manager/summary.py:get_system_summary`
  - ⏳ Sage is paused at that time: the summary is sent when it resumes, as things are then. A pause of several days sends one. `app/services/manager/summary.py:request_summary`
  - ❌ Sage is down, restoring or can't write to its database at that time, or stops before the summary is made: it is not sent later, and no notice says so. The next one covers only its own 24 hours. `app/services/manager/summary.py:request_summary`
  - ❌ ⚠️7 Discord can't be reached or refuses it: it is tried once more after 2 seconds if that may help, then lost. The task shows as completed and its log says that the summary was sent, followed by the line that it failed; no notice says so. `app/services/manager/summary.py:send_summary_notification`

### Metrics, logs and history

_What is collected and kept to look at later: the graphs, the logs of applications, requests and tasks, the events and the history of tasks, with the gaps in them, their retention and the daily cleanup of what Sage keeps itself._
_Last checked: never._

### Sage itself

_The manager's own life: its first start, a restart, stop, kill or pause, its queue and database, disk and tailnet connection, changed environment variables, a second Sage beside it, removing it, and its pages losing contact with it. What an interruption does to one piece of work is with that work. Upgrades are in Upgrading Sage._
_Last checked: never._

- 🔧 ❌ ⚠️7 Sage starts but can't set up its domain, because Cloudflare refuses or can't be reached and Sage has no valid certificate yet: after its tries it exits, and its page never opens. Discord got "Manager started." before that, and gets it again at each further start, but no notice of the failure: only the container's output says why. `app/main.py:main`

### Upgrading Sage

_New releases and how Sage finds them, an upgrade with what it changes in Sage's data and leaves to do by hand, a start that refuses the data, and going back to an earlier version. The workers' setup after an upgrade is in Adding, changing and removing workers._
_Last checked: never._
