# Sage UI

Vue 3 + TypeScript + Vite frontend for Sage. See [docs/frontend.md](../docs/frontend.md) for architecture and conventions, and [docs/development.md](../docs/development.md) for local setup.

## Commands

Run from `ui/`:

```bash
npm run dev              # Vite dev server
npm run format:check     # Prettier check (fix: npm run format)
npm run lint             # ESLint with zero-warning gate (fix: npm run lint:fix)
npm run build            # vue-tsc + Vite production build
npm run typecheck:tests  # Type-check Vitest specs
npm test                 # Vitest run with coverage
```
