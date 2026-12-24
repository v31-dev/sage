# Running workers

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- ⚡ ❌ 🔻 A worker's machine is renamed in the tailnet: Sage knows a worker by its hostname alone, so it is offline for good. Rename it back, or delete its containers, remove it and add it under its new name. `app/services/tailscale.py:observe_workers`
- ⚡ ❌ ⚠️0 A worker's machine gets more or less memory without being out of contact for a minute: the page shows at once what applications may use of the new size, but the limit on the worker stays the old one until its next setup, so they may be ended below what the page says. `app/services/workers/state.py:worker_payload`
