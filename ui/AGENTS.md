# AGENTS — ui (Vue frontend)

Durable UI-wide rules. Read root [../AGENTS.md](../AGENTS.md) first; feature specs (forms, domains, certificates, indicators, pushed topics, API layer) live in [docs/frontend.md](../docs/frontend.md) and [docs/architecture.md](../docs/architecture.md).

- **CSP & assets:** CSP allows own origin only (`SECURITY_HEADERS` in `app/values/headers.py`). Bundle icons from `lucide-vue-next`; never load external CDNs, fonts, icon APIs, or remote images.
- **Components:** build from `ui/src/components/ui` (shadcn-vue, adding components as needed) rather than hand-rolled HTML/CSS or extra UI libraries.
- **UI text & refusals:** write for people — summarize user intent/state plainly without commands, file names, or Sage internals (queue, tasks, records, worker stack). In-progress toasts read "Backing up volume data", completed toasts "Domain deleted" — never "queued" or "initiated". Refusals state plainly what isn't allowed (no consequences or remedies).
- **Conventions (specs in [docs/frontend.md](../docs/frontend.md)):**
  - Forms: example-only `"e.g. …"` placeholders, prefilled defaults, `"(optional)"` labels.
  - State colours & cues: use tones (`lib/tone.ts`) and `StateIndicator` — never raw palette classes.
  - Dates: display via `formatDate` / `formatDateStringAgo` (`ui/src/lib/utils.ts`), never raw.
- **State & pushed updates:** the app store follows `info` and `workers`; pages follow their own topics via `watchState` / `watchFeed` (`ui/src/lib/updates.ts`) with no polling of their own. When an action's request returns, update the store at once and let the next push confirm.
- **In-progress feedback:** any queued action must immediately show in-progress state wherever the server tracks one (a dialog's `submitting` spinner covers its own control; update app-store state optimistically — and revert on error — only when other parts of the page display it).
- **Admission parity:** a single action's availability must mirror the manager's admission (an enabled action the manager refuses is a bug). Bulk actions (Deploy all, Stop all, volume Backup all) disable whenever any container would refuse its own request.
- **Ordering & refresh safety:** overlapping refreshes/timers stay a single chain. Each page's state has one ordering owner across initial loads, post-action reloads (keeping the page visible), and pushes so late responses or errors never overwrite newer state or resurrect deleted items.
- **API layer:** every manager API call is a named, typed function in `ui/src/services/api/`, even when one component uses it (this overrides the global rule against pass-through helpers), imported via `@/services/api` — components never write HTTP methods, paths, or `request(...)`. Type JSON timestamps as `string` (read via `parseDate`), never `Date`.
