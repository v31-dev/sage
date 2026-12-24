# Projects, applications and their configuration

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- 👤 ❌ You delete a volume while a backup of it runs, or while any backup waits or runs on a container of the application: it is refused, and the button is disabled with the reason. `app/services/applications/commands.py:delete_volume`
