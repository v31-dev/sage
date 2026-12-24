# Stored backups

The marks, and what this category covers, are explained in [Scenarios](../scenarios.md).

- 👤 ✅ ⚠️0 You save an S3 bucket and path that another Sage uses too: neither notices. Each lists the other's platform backups as its own and deletes the other's old backups after 14 days, and Delete all backups deletes those of both. `app/services/manager/backup_catalog.py:clear_store`
