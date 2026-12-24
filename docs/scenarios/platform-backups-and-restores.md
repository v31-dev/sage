# Platform backups and restores

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- 🔧 ✅ 🔻 After a platform restore, each container that Sage's record on its worker shows from before it is stopped once the worker reports, running or not. The page shows "from before restore" and then "failed" with "Not deployed", with a warning notice for each. It stays down until you deploy it. `app/services/manager/containers.py:reset_container`
