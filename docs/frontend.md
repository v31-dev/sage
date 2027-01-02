# Frontend

## Stack

- Vue 3
- TypeScript
- Vite
- Pinia
- Vue Router
- Tailwind CSS v4
- Reka UI
- Unovis

## Source Layout

- `ui/src/components/ui/` — shadcn-vue primitives
- `ui/src/components/layout/` — app shell (`AppSidebar`, `Header`, `NotificationsList`, banners and overlays)
- `ui/src/components/` — cross-page shared primitives and widgets
- `ui/src/pages/` — route views and feature-local sub-components
- `ui/src/composables/` — reusable Vue reactive hooks (`use*`)
- `ui/src/lib/` — pure TypeScript helpers (`api.ts`, `updates.ts`, `indicators.ts`, `tone.ts`, `metrics.ts`, `utils.ts`)
- `ui/src/stores/` — Pinia global state (`app.ts`)
- `ui/src/services/api/` — named, typed API calls and response types
- `ui/src/router/` — Vue Router route definitions

## App Shape

The frontend is a SPA under `ui/` that talks to the backend under `/api`.
In the production image, the backend serves the built SPA at `/` and keeps API traffic under `/api`.

The shell is assembled in `ui/src/App.vue`:

- sidebar layout
- header (the version, the GitHub link and the light/dark toggle sit at the foot of the sidebar; collapsed to icons, the foot shows only an available update)
- loading overlay during boot
- reload dialog on initialization failure
- toast notifications

Initial app boot fetches `GET /api` through the Pinia store in `ui/src/stores/app.ts`. That store owns the manager's status and follows its `info` topic: the version and whether a newer one is out (`updateAvailable`, for the sidebar and the Upgrade page), why the database can't be written (`database`, a red banner on every page), the queue state (the pause banner, the restore overlay, and `changesRefusal`, which disables direct mutation actions and confirmations while paused or stopping and opens form dialogs in read-only mode while keeping reads and Resume available) and the settings status (the sidebar indicators and the settings pages). It also follows the `workers` topic (`workers`, null until loaded, and `workersError` if the first load fails) without holding the app back: the sidebar count (`workersIndicator`), the Workers page, the worker dot of an application's container cards (`workerStatus(hostname)`) and the Add Container dialog (the workers without a container of the application) all read that one list. The manager pushes each change (see Pushed Updates below). After an action the page updates shared manager state at once (`pause()` and `resume()`, which set the state when the
manager answers and pass a refusal on to show, `setState` after starting a restore, `setSettingApplying` after a
settings save, or `refresh()` after emptying a section); the next push confirms it.
Global Environment, S3 and Notifications show their editable fields and form actions only after loading the saved values.
A failed read shows an inline error and Retry. Global Environment reads afresh each time it opens and ignores replies
from earlier openings. Clone Application accepts one request for destination projects at a time.

Dismissing an edit dialog during Save leaves its Edit button or Global Environment menu item busy and disabled
until the save handler finishes, including any refresh it awaits. The dialog tracks this locally.

Resource actions spin while the request runs, then reload their own page's resource. Applications show active/total
container counts, and each container owns its headline, runtime details and queued requests. A part the manager couldn't build comes as `null` and the store keeps the last value. The metrics views poll while they are open; the log views follow feeds (below).

## Pushed Updates

`ui/src/lib/updates.ts` holds the one Socket.IO connection (`/api/socket.io`) and the topics followed over it. A store or composable follows a state topic with `watchState(topic, load, onState, onNotFound?)`, and a component through `useWatchedState` in `ui/src/composables/useWatchedState.ts` (whose topic may change or be null to follow nothing) or a feed with `watchFeed(topic, load, onRows)`, where `load` is the page's own REST call, and calls the returned `stop()` when it goes away; `first` settles with the first load, or rejects if it fails before the page was given a newer state (pushed, loaded after it, or gone), so a page has its data without the socket and a late failure never hides newer data, and `refresh()` triggers an ordered reload that keeps the current state on transient errors. `onNotFound` is called when the manager answers 404 instead of a state, pushed or to a load after the first: the resource is gone. The manager sends nothing when a topic is followed, only each change after that: when the socket is already connected at watch time, the first load runs once after the manager acknowledges the subscription (falling back to an immediate load if the socket disconnects before the acknowledgement); when disconnected, it loads immediately and reloads again once connected and after every reconnect. A state loaded before a newer push or newer load is dropped (along with stale errors); a feed's rows are not, since they are merged. Reconnecting, and the fall back from WebSocket to long-polling, are Socket.IO's, and the UI has no polling of its own for pushed topics (Home and metrics pages poll through `usePolling` in `ui/src/composables/usePolling.ts`, a single-chain timer that drops stale answers across parameter changes). The connection opens with the first watcher and closes when the last one stops. Topics so far, with what follows them:
- `info`: the app store (loading `GET /api`). A settings section's Test button is busy while its `testing` is true, set at once when its request is answered (`setSettingTesting`) and confirmed by the next push. Its `migration` is read by `MigrationNotice` (in `App.vue`), which opens the Upgrade page on a run that left steps to do by hand once per browser (local storage); the Upgrade page opens its Migration Logs on the run its `migration` query names.
- `workers`: the app store (loading `GET /workers`): for each worker its status, address, path, certificates, newest report and newest minute of metrics. The Workers page, the sidebar, the container cards and the Add Container dialog read the store; each card on the Workers page shows the worker's minute from it, so the page asks for no metrics of its own. The graph pages (a worker's and an application's metrics, the Home page) still poll every 60 s.
- `worker:<hostname>`: the Worker page (loading `GET /workers/{hostname}`): the worker with its containers, its stack, its copy of the platform's configuration (`platform_backup`), the folders kept there of containers without an entry (`kept_folders`) and its status, and why the manager would refuse to remove it now (`removal_refusal`), which disables Delete and is shown on the page. The page has no timer; an action on a container reloads it at once through `loadWorkerStatus`. A worker removed while the page is open shows as not found.
  The Restart dialog lists applications on this worker and their configured addresses, including unhealthy,
  paused and restarting containers. It marks unknown runtime states and omits confirmed stopped containers.
  The list follows the page's updates while open. A build worker also warns about its image registry.
  The Worker page flags a restart requested by system updates and shows when Sage cannot tell, including
  when the worker is unreachable or its report is stale.
- `domains`: the Domains page (loading `GET /domains/`): every domain with its container, and every container with its state. The manager pushes it when a domain, a container (its state too) or a worker's subdomain is written, and when per-record sync results or their queued/running tasks change. The page groups the domains by namespace and service, a card each, and a named service's card links to its public or internal discovery URL in a new tab. Each domain's card (`DomainCard`) shows its sync state apart from its container's state, and links to its application and worker, with the worker's status. Domains are added on the Application page; the cards here edit and delete them.
- `application:<project>/<name>`: the Application page (loading the application route). Each push replaces the whole application, including its counts, containers, volumes, those not in use whose data is still on a worker (`kept_volumes`), files, variables and `latest_build` (active or newest finished build for Git apps); an edit dialog keeps the values it copied when it opened. An action on the page reloads it at once through `loadApplication`. An application deleted while the page is open shows as not found.
- `tasks`: the Tasks page (whose Running and Queued lists leave out quiet tasks, which show only once they fail, in the finished list), the Upgrade page (which tasks it waits for before a stop, and how many waiting ones a restart drops: `dropped_by_restart`) and the restore overlay, which follows it only while restoring (loading `GET /tasks`). The overlay counts both running and queued tasks ahead of `restore_platform`; it reloads the page when the restore ends.
- `builds:<project>/<name>`: an application's Builds page (`pages/Application/Builds.vue`, loading `GET /projects/{project}/applications/{application}/builds`, opened from the Application page's Builds button, its active/failed latest-build banner, a waiting container's build link, or a Git container card's deployed build link): desktop master-detail split list (and mobile dropdown) of active then finished builds newest first up to 1000 with deployed-on badges, a summary card leading with status and Git commit (`commit_url`), worker, times, digest, build ID, end reason, waiting deploys and Cancel (for queued/running builds), and compact inline task logs (`components/TaskLogs.vue`). The build chosen stays chosen as builds come, and one that comes while the page is open is marked New (below). In both the application banner and the Builds page, the Cancel dialog closes if the displayed build changes. A cancellation response updates only the build that was confirmed, while it is still active.
- `task-history`, a feed: the Tasks page's finished tasks (`GET /tasks/history`), a list (below).
  - Filtered by name, executor and status (dropdowns from `GET /tasks/history/filters`), a scope (its children too, `*` for any characters), a literal case-insensitive substring of any resource label value, and a From/To window the task was active in.
  - The newest 100 that match at first, newest finished first, and the list grows with the tasks pushed, up to 1000; the title counts all that match, and a note says when not all are shown. There is no paging.
  - The desktop tables and mobile cards show resource labels alongside task details and when each task was queued, started and finished.
- `backup-status`: the Backups page, which hands it to its Create Backup button and its ⋯ menu's Discover backups and Look on workers (offered only while nothing is configured), and Settings → S3's Delete all backups, each mirroring its own flag (loading `GET /backups/platform_backup_status`).
- `unknown-backups`: Backups → Unknown volumes and, while it is open, the application volume Restore dialog, whose picker adds those volumes, each by its ID, under the name its newest backup recorded (loading `GET /backups/unknown`). The Backups page keeps the count current in both views. Restore starts on the destination application.
- `backups`: the Platform view of the Backups page (loading `GET /backups`), newest first, with the copies found on workers while nothing is configured; each pushed list replaces the shown one. A delete on the page loads the list again at once.
- `volume-backups:<volume id>`: a volume's restore dialog while it is open with a configured volume picked (loading `GET …/volumes/{volume}/backups/`), newest first, so a backup shows in progress, and then taken or why it was not; each pushed list replaces the shown one, and a row's open restore closes when its backup can no longer be restored.
- `release`: the Upgrade page (loading `GET /release`). A check for updates is over when a release with a new `fetched_at` is pushed, or after 60 s with an error.
- `task-logs:<task>`, a feed: the task log views (`components/TaskLogs.vue`), a task's on the Tasks page, a build's inline on an application's Builds page and an operation's from a container's or worker's Event Logs; a list (below), of every line, oldest first, with no ceiling (a dialog has no filters).
- `container-events:<container id>` and `worker-events:<hostname>`, feeds: a container's or a worker's Event Logs dialog (`components/ResourceEventsButton.vue`) while it is open (loading `GET …/containers/{container}/events` or `GET /workers/{hostname}/events`, and after a reconnect the events after the newest held, `after_id`), newest first by when they were recorded; each event is sent once, as it is recorded, with its task's queued and started times. The dialog also follows `task-history`, kept to the container's or worker's scope (loading the newest 100 of it), for its runs' finish times. The run chosen stays chosen as events come; the newest is chosen on opening. A run that comes while it is open is marked New (below).
- `setting-tests:<section>`, a feed: a settings section's Test outcome as the Test ends, a success toast or the error under the form; stored nowhere, so it has no route and a page that was not open misses it (the task's log keeps its line).
- `application-logs:<project>-<app>`, a feed: the application logs page (`pages/Application/Logs.vue`); a list (below), of the newest 1000 lines that match, oldest first, up to 1000, in one scroll container that follows new lines while it is at the bottom (`composables/useFollowTail.ts`, which the task logs use too).
  - Filtered by the worker (a dropdown, or a click on a line's worker), the search and the From/To window (From starts five minutes back).
  - A marker of what Sage did (`MARKER_STREAM`, `sage`: deployed, stopped, stopped for a backup, …, with its task's id) is drawn apart from the container's lines, with a flag.
- `requests`, a feed: the Requests page; a list (below), of the newest 1000 requests that match, newest first, up to 1000.
- `notifications`, a feed: the header's list, whose `load` asks for the newest 20 while it has none and for the rows after its newest `created_at` otherwise, so it also recovers what it missed; it merges rows by id, newest first, so a row it has is not shown twice and one that arrives out of order lands in place. It shows each run of consecutive rows with the same type, text and key as one entry, its newest row with how many it has. The bell's marker is on while the newest id is above the last one seen, which is kept in `localStorage` when the bell is opened.

The four lists follow one contract, `useFeedList` (`composables/useFeedList.ts`):
- The first load is what the route returns for the filters (the newest that match, as many as the list asks).
- A pushed row is kept when the filters let it through, by the `matches` beside the list's query type in `services/api/` (the dialogs keep every line), merged by key in the list's order, each once.
- Each time the socket connects, what the route returns given the newest row held is merged in: the rows after it (`after_id`), or for the finished tasks the newest again.
- A change of filter starts the list again with a fresh load, and a load asked for filters since changed is dropped.
- A list with a ceiling keeps its newest rows; a note says when the route had more or the oldest were dropped, and its tooltip that only the latest are shown and how to see older ones.
- A list renders as a table from Tailwind's `xl` breakpoint up (where the content beside the open sidebar fits every table) and as cards below it, only one of them at a time (`useDesktop` in `composables/useDesktop.ts`), so a 1,000-row list mounts 1,000 rows, not 2,000.

A view that keeps its chosen row as pushes add rows (the Event Logs dialog and the Builds page) marks each row that came after its first load "New" until it is chosen, so the run or build a Deploy starts isn't missed (`useNewRows` in `composables/useNewRows.ts`, drawn by `components/NewMark.vue`). A dropdown's trigger shows a dot while a new row came since it was last opened. What is new is the view's own: rows are told apart by key, not time, nothing is stored, and closing or leaving the view forgets it. The dropdown's mark sits beside the option's text (`SelectItem`'s `trailing` slot), since the trigger copies that text when the option mounts.

The Requests page, the Tasks page and the application logs share one filter bar (`components/FilterBar.vue`): a dropdown with a choice for any applies when chosen, a field once it is committed (Enter, or leaving it) and only when its value changed; the page holds the filters, `''` for none. The From/To fields hold local times, which `localTimeToUTC` (`lib/utils`) turns into the UTC the routes take, and `toLocalTime` back. The Tasks page starts with the `status`, `from` and `to` (UTC) of its URL, as a notice links to it.

The manager's name at the top left of the sidebar (`components/layout/ManagerLink.vue`) links home and shows the connection from the reactive `connection` object of `lib/updates.ts`: connecting, connected over a WebSocket, connected over the slower fallback, or not connected. A dot on its icon pulses each time the manager's heartbeat (its ping, every 10 s) arrives. Hovering the icon shows a tooltip with the state and when the last heartbeat came.

## Main Pages

Routes in `ui/src/router/index.ts` currently cover:

- `/`
- `/applications` (every project as a card holding its applications; `/applications/:projectId` leads here)
- `/applications/:projectId/:appId`
- `/applications/:projectId/:appId/builds`
- `/applications/:projectId/:appId/logs`
- `/applications/:projectId/:appId/metrics`
- `/requests`
- `/system`
- `/workers`
- `/workers/:hostname`
- `/workers/:hostname/metrics`
- `/backups`
- `/tailscale`, `/cloudflare`, `/s3`, `/notifications`, `/upgrade` (the settings pages, grouped under "Settings" in the sidebar)

## Main Feature Areas

- Home dashboard for platform posture, recent activity, and critical events
- Applications overview: each project with its applications, and their active counts
- Application containers, domains, volumes, and files (mounted read-only; an edit applies at the next deploy)
- Application logs and metrics
- Worker inventory and worker metrics
- Requests view (Traefik's access lines on every worker)
- Backups and restore flows
- Settings: one page per section, listed under a "Settings" group in the sidebar

A container card shows its worker with the worker's status, and a Domains section whose + adds a domain to that
container (`DomainDialog`, the container fixed). Each domain is a `DomainCard`, the Domains page's card without its
application and worker: its type, service, pool, the applications allowed to call it and, for an internal or TCP name,
its worker's certificate, then its address with Edit and Delete. `DomainDialog` chooses those applications, for an
internal or TCP name only, from every project's applications (`fetchProjects`). The card reads `container.domains` from the application's pushed data. A domain stays
on its container: moving a name is deleting it and adding it on another container. A blank CORS origins field is
an active default: the dialog leaves it blank and describes the Domain's current own origin. An explicit origin is
maintained by hand, so the dialog never writes the computed default into the stored field, and a rename never
rewrites another Domain's references.

The Home summary reads project and application counts, worker/container/Domain state counts, succeeded and failed
deploys, platform and volume archives, and recent error/warning notices. Its minute refresh waits for the previous
request to finish. Application counts carry no application lifecycle status. Platform backups are listed in the
newest-first order supplied by the backend.

## Forms

- Placeholders are only examples, written "e.g. …". They never stand in for a label, a
  hint or a default (they vanish on typing and read as a filled-in value).
- A field with a default is prefilled with the actual value.
- Optional fields say "(optional)" in the label; required is the unmarked default.
- Search boxes and select prompts ("Search logs…", "Select backup") are prompts, not
  values, and are fine.
- Help for a field is an info icon beside its label (`FieldLabelHelp`), never inside the
  input. Inside an input, a leading icon marks a state (a lock on a read-only field) and
  trailing icons are actions on the value: at most two (copy, reveal, clear), reveal
  outermost.

## Button Placement

- A form's own buttons (submit, test, reset, cancel) sit at its bottom right with the primary one last,
  in dialogs (`DialogFooter`), confirmations (Cancel, then the confirm button) and settings forms alike.
- Links to places elsewhere (a dashboard, another page) sit at the bottom left.
- Actions on the thing a card shows sit at its header's top right: common ones (Edit) as icon buttons,
  Delete as a red trash icon after them, always confirmed, and rarer ones in a ⋯ "More actions" menu
  (`DropdownMenu` with an `IconButton` trigger). A row with several actions of its own (a backup) keeps
  Delete in its ⋯ menu with them. A menu item that needs confirming opens `ConfirmationDialog` through
  its `open` model; elsewhere `ConfirmationButton` wraps the same dialog around its own trigger.
  Both use the trigger's current refusal to disable Confirm and explain why inside the open dialog.
  When the refusal clears, any required phrase still applies. While a request is pending the spinner
  stays visible until the request settles.
- An entity's everyday actions (Deploy, Stop, Resync, Restart) sit along its card's bottom left.
- On a phone (below `sm`), a form's buttons stack full-width with the primary on top, a card's bottom actions
  fill the footer in equal columns (a narrow card in a grid, such as a container or a volume, at every width),
  a page's own row of actions (Add Worker, Create Backup) fills the width in equal columns, with a trailing ⋯
  menu keeping its own size, and a row's or section's actions stay at the right, also when they wrap below its
  content.
- A disabled action says why in a tooltip, reachable by hover and keyboard: `ActionButton`'s `reason`,
  `ConfirmationButton`'s `disabledReason`, `IconButton`'s `tooltip`; a ⋯ menu item says it in a muted line under
  its label. The reason comes from the same check that disables it; for a container,
  `refusal(container, request)` in `services/api/applications.ts` (`refuses` is whether it has one).

## Status Colours & Primitives

A state's look is chosen by its meaning, never by a palette colour. The theme tokens
`--success`, `--warning`, `--info`, `--destructive`, `--link` and `--chart-1`..`--chart-5` are in
`src/style.css` (light and dark, next to the shadcn tokens, and available as `text-success`,
`bg-warning/10`, `border-info/30`, `text-link`, `text-chart-1`…). `lib/tone.ts` maps a meaning
(`success`, `warning`, `error`, `info`, `neutral`) to the class sets the UI needs (`text`, `chip`,
`soft`, `dot` and `bar`), exports `LINK_CLASS` for interactive task/filter links, and exports
`CHART_COLORS` (`var(--...)` references) for semantic chart series so dark mode and tones stay in
step (the 20-colour palette in `lib/utils.ts` is reserved for arbitrary N-container series). A place
that shows a state maps its own value to a tone: log levels (`levelClass`), notification types, and
health bars and chips on the home page. In progress is `info` (blue) everywhere, including
containers in transition; `warning` (amber) is for warnings. `Alert` supports `default`,
`destructive`, `warning`, and `info` variants. A solid green or red button is a button variant
(`success`, `destructive`), not a class of its own. New states and new places use a tone; no
`text-green-600`, `bg-red-500`, `text-violet-600`, `text-gray-500` and the like.

Shared page primitives live in `components/`:
- `PageShell.vue`: a page's centered container inside the app's one `<main>` (`SidebarInset` in `App.vue`) (`width`: `'default'` or `'narrow'`, `fullHeight` for flex-scroll views).
- `PageState.vue`: unified `loading`, `error`, `notFound`, and `empty` state display.
- `CopyableId.vue`: a container's or a volume's ID with a copy button, shown wherever another of the same name could be mistaken for it. Projects and applications show their name instead, which is unique where their label isn't.
- `LogDialog.vue`: unified wide inspection/log dialog (header with what is shown and its status; a subtitle with the run's ID, `Task` or `Run`, and its times → `Controls` → `Info` card describing the selection → scrollable logs body).
- `NewMark.vue`: the New mark of a row that came while its view was open, and its dot on a dropdown's trigger (`dot`).
- `ResourceEventsButton.vue`: the Event Logs button and dialog for a container or a worker; the caller passes the title, the events fetch, and how an event is named and detailed (`lib/events.ts`). Each operation is listed once by its newest event, headed by its outcome (and a Deploy's by the version it names and its Emergency mode), with its task ID and times beneath (each event carries its task's times: the running queue's while it runs, the Task history's once it has finished), and its task logs.

Routes in `ui/src/router/index.ts` declare `meta.title` and `meta.breadcrumbs` consumed by `Header.vue` (`resolveBreadcrumbs`) and `App.vue` (`resolvePageTitle`, setting `document.title`); on a phone (below `md`) the header keeps only the parent and the page, and the last crumb is also the page's visually hidden `<h1>`.

Each route loads its page lazily, in a chunk of its own (`vite.config.ts` keeps Vue, the UI primitives and the charts in chunks of their own; Rolldown splits the rest by importer, so markdown-it loads with Upgrade). A page that fails to load, most often a chunk an open tab asks for after an upgrade, makes `router.onError` load the page it was going to afresh, once (`sage:reloaded-at` in `sessionStorage`); failing again within 10 s shows a "reload for the latest version" toast instead of looping. The manager serves built files under `assets/` with `Cache-Control: public, max-age=31536000, immutable` and a missing one as a 404 (never the page), and `index.html` with `no-cache` (`SpaStaticFiles` in `app/api.py`).

## State Indicators

`components/StateIndicator.vue` draws a state with its own icon shape as well as a colour,
so colour is never the only cue: `idle`, `busy`, `ok`, `warning` or `error`, each with a label
that is also its accessible name. It is an icon, an icon with the label in a badge
(`show-label`), or a small dot (`dot`, sized and placed by the caller). A badge with a `tooltip` can be
focused and says more there: a container's and a worker's badge is labelled by the reason the
manager gave in a word or two (`containerIndicator(headline, reason)`,
`workerIndicator(status, reason)`), with the reason in full in its tooltip; where only counts or a
dot show the state (Home, the sidebar), the label is the plain state. Pure status-to-indicator and
reason mappers live in `lib/indicators.ts` (`settingIndicator`, `applicationIndicator`,
`containerIndicator`, `workerIndicator`, `workerReason`, `certificateIndicator`, `tunnelIndicator`,
`pathIndicator`, `infraIndicator`, `domainIndicator`, `domainReason`, `buildIndicator`,
`taskIndicator`); store-backed selectors (`sectionIndicator`, `workersIndicator`) live in
`stores/app.ts`. Used by the
settings badge and sidebar, the Workers menu item, the application, container, worker and
task statuses, a domain's sync state and a worker's status beside its name. A title with a
state beside it is a `SectionTitle` with the indicator in its slot. Both Domain views read the same record status:
`pending` (idle), queue-derived `syncing` (busy), `synced` (ok) or `error` (error, labelled “sync failed”).
A domain's failure detail shows as text under its card's fields (`domainReason`). A container has no health badge of its own: an unhealthy one is in
error with the reason `unhealthy`, and Docker's state shows beside the headline only in error, from a current report.

## Dates

Every date shown goes through `formatDate` or `formatDateStringAgo` (`lib/utils.ts`), never
raw. Both parse with `parseDate`: backend timestamps without a timezone are UTC; ones with
`Z` or an offset are read as given.

## Certificate Status

The Worker page shows its wildcard and the shared internal discovery certificate separately, even without a
current worker report. Both come from the worker topic's `certificates.worker` and `certificates.discovery`. A
certificate is ready only when valid and applied; its expiry is shown only with that matching applied proof.
Missing status stays unknown, and pending or stale material has no displayed expiry. Settings inventory expiry
is not used for a worker's applied certificate.

`certificateIndicator` (`lib/indicators.ts`) maps both roles to waiting, syncing or ready. An unusable certificate
with an update error is failed. A ready certificate whose update failed keeps its applied expiry, with a warning
and the error shown alongside it. Connectivity and stack health keep their own states. Ordinary worker pushes
update the fields without page polling.

## Settings Pages

Every settings page is a `SettingsSection.vue` given a `fields` list (`key`, `label`, and optionally `description`, `placeholder`, `type`, `secret`, `checkOnSave`, `readonly`, `value`, `error`), and optionally `subsections`, more groups of fields each under its own title. A `readonly` field shows its `value` and is never loaded or saved. `checkOnSave: false` marks a field whose save starts no check. Tailscale and Cloudflare are env vars, so all their fields are read-only: the section then shows no Save / Test / Reset, and the page adds its dashboard links (`links` slot, at the foot's left: the manager's machine in the Tailscale console; the tunnel and DNS records in Cloudflare) and its certificates (`after` slot). S3 adds a ⋯ menu beside its status (`actions` slot, given the saved values) with Delete all backups, which requires a loaded saved location, shows the endpoint and `s3://<bucket>/<path>/backups/` captured when the dialog opens and submits that same location after the user types “delete all backups”, and a "Deleting all backups…" line while one runs (`status` slot). S3 and notifications have editable fields: for those the section draws the inputs, loads, saves (Save is disabled, saying why, until a field differs from what is saved), tests and resets the values, shows a failing field's reason (its `error`, or the status's) under it, and handles the unsaved-changes dialog and the route-leave guard. Errors show inline; successes as toasts. The sidebar
and the pages read each section's status from the app store (`info.settings`). States are
drawn by `components/StateIndicator.vue` (see State Indicators).

The Heartbeat subsection of Notifications takes the address of a monitoring service outside Sage and shows when the last
[heartbeat](architecture.md#heartbeat) was sent or why it failed (`info.settings.notifications.heartbeat`). It changes neither the
section's status nor what Send test message does.

The Alert thresholds subsection of Notifications sets the warning thresholds for disk and memory usage, container memory usage, worker load and manager CPU usage.
Each takes a whole percentage from 1 to 100. The values apply across all machines and start at 70%, and container memory, a share of the container's own limit, at 90%.
They control notices only. The channel status and test concern delivery, and leaving both webhooks empty keeps notices in Sage.

Every notice goes to each saved webhook. Discord's is read after a save and every 5 minutes, which posts nothing.
Slack offers no such read, so its state is the result of the last message to the saved webhook that finished, a test included,
even one begun before the webhook was cleared and saved again. Until one finishes after a start or a change, it is OK.

Cloudflare's certificate inventory comes from `info.settings.cloudflare.details.certificates`: manager,
shared discovery, and hostname-owned worker entries. Each shows its desired names, local validity, expiry and
maintenance error; removed owners with retained public leaves show pending retirement. This inventory describes
the manager's material; worker pages independently show what is applied.

## API Layer

`ui/src/lib/api.ts` holds `request(method, path, { query, body })`, the only place the UI calls `fetch` for the API: it waits `LOAD_DELAY` (see the development guide), builds the URL under `/api` with the query (leaving out null, undefined and empty values), sends the body as JSON and returns the answer's JSON. A failed answer throws an `APIError` with the manager's `detail` as its message (or which call failed, when there is none) and its `status` and `response`; it logs nothing, the caller does.

`ui/src/services/api/` has a named, typed function for every call, each a line over `request` (`fetchApplication(project, name)`, `deployApplication(project, name)`, `deleteContainer(project, application, containerId, force)`, …), even one that a single component uses, in a module for each resource (`applications.ts`, `tasks.ts`, …) with the shapes it answers with. Everything imports from `@/services/api` (its `index.ts` re-exports every module), never a module, so that a test's mock of it reaches every caller; `_common.ts` holds what the modules share and is not exported. Components import these functions and pass the names of what they act on; they never write a method or a path, and no API client is passed down as a prop. A list's query type has its `matches` beside it (`matchesLogQuery`, `matchesRequestQuery`, `matchesTaskHistoryQuery`): whether its route lets a row through the query, which is what a view keeps of the rows pushed to it. `ui/src/lib/metrics.ts` shapes what the metrics calls return.

The service typings mirror the backend models closely, including:

- projects
- applications
- containers
- domains
- volumes
- settings
- metrics payloads
