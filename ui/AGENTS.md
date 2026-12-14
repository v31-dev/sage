# AGENTS — ui (Vue frontend)

Durable UI-wide rules. Read root [../AGENTS.md](../AGENTS.md) first; feature specs (forms, domains, certificates, indicators, pushed topics, API layer) live in [docs/frontend.md](../docs/frontend.md) and [docs/architecture.md](../docs/architecture.md).

- **CSP & assets:** CSP allows own origin only (`SECURITY_HEADERS` in `app/values/headers.py`). Bundle icons from `lucide-vue-next`; never load external CDNs, fonts, icon APIs, or remote images.
- **Directory & ownership:**
  - `components/ui/`: shadcn-vue primitives (add via shadcn rather than hand-rolling HTML/CSS or extra UI libraries; excluded from lint and coverage).
  - `components/layout/`: app shell only (`AppSidebar`, `Header`, `NotificationsList`, banners/overlays).
  - `components/`: cross-page shared primitives and widgets used by 2+ features. Single-page sub-components live beside their owning page in `pages/<Feature>/`.
  - `lib/`: non-component TypeScript (transport clients, pure indicator mappers in `lib/indicators.ts`, tones, formatters); no Vue lifecycle or injection hooks, composables, routing, stores, components, or pages.
  - `composables/`: reusable Vue reactive/lifecycle hooks (`use*`).
  - `stores/`: Pinia stores for global reactive state and store-backed selectors only — pure stateless mappers belong in `lib/`.
- **Component patterns & linting:**
  - Props down, emits up (`defineEmits`) for change notices. A promise-returning callback prop is for a control that stays pending until it settles: a confirmation or dialog control, or an action that awaits its page's `refresh` so it stays busy until the fresh state lands (cards between may forward it).
  - Parameterized pages derive `computed` route params and react to changes instead of reading `route.params` once at setup.
  - Keep components focused on one concern; split complex forms, dialogs, or page sections into sub-components so pure logic can be unit-tested directly without Pinia or full page mounts.
  - `npm run lint` (`eslint.config.js`) enforces Vue/TypeScript rules (`<script>` → `<template>` → `<style>`, type-based macros, no `any`, no `console.log`, no direct `fetch`, no `@/services/api/*` sub-imports or raw `request` outside the API layer, no `../` imports in `src/`, `lib/` purity, no `watchState` in components, no `Date` in API types, no parked or focused tests, no "queued"/"initiated" in toasts) with `--max-warnings 0`; `tests/eslint.test.ts` checks each boundary still fires, since a later config block replaces an earlier one's options for the same rule.
- **UI text & refusals:** write for people — summarize user intent/state plainly without commands, file names, or Sage internals (queue, tasks, records, worker stack). In-progress toasts read "Backing up volume data", completed toasts "Domain deleted" — never "queued" or "initiated". Refusals state plainly what isn't allowed (no consequences or remedies).
- **Conventions (specs in [docs/frontend.md](../docs/frontend.md)):**
  - Forms: example-only `"e.g. …"` placeholders, prefilled defaults, `"(optional)"` labels.
  - Buttons: a form's own at its bottom right, primary last (dialogs and settings alike); links elsewhere bottom left; actions on a card's subject top right, rare or destructive ones in a ⋯ menu.
  - State colours & cues: use tones (`lib/tone.ts`) and `StateIndicator` — never raw palette classes (`tests/palette.test.ts` scans for them).
  - Dates: display via `formatDate` / `formatDateStringAgo` (`ui/src/lib/utils.ts`), never raw.
- **State & pushed updates:** the app store follows `info` and `workers`; pages follow their own topics with no polling of their own: state topics via `useWatchedState` (components never call `watchState` directly; lint enforces it), feeds via `useFeedList` or `watchFeed` (`ui/src/lib/updates.ts`). When an action's request returns, update the store at once and let the next push confirm.
- **In-progress feedback:** any queued action must immediately show in-progress state wherever the server tracks one (a dialog's `submitting` spinner covers its own control; update app-store state optimistically — and revert on error — only when other parts of the page display it).
- **Admission parity:** a single action's availability must mirror the manager's admission (an enabled action the manager refuses is a bug). Bulk actions (Deploy all, Stop all, volume Backup all) disable whenever any container would refuse its own request.
- **Ordering & refresh safety:** overlapping refreshes/timers stay a single chain. Each page's state has one ordering owner across initial loads, post-action reloads (keeping the page visible), and pushes so late responses or errors never overwrite newer state or resurrect deleted items.
- **API layer:** every manager API call is a named, typed function in `ui/src/services/api/`, even when one component uses it (this overrides the global rule against pass-through helpers), imported via `@/services/api` — components never write HTTP methods, paths, or `request(...)`. Type JSON timestamps as `string` (read via `parseDate`), never `Date`.
