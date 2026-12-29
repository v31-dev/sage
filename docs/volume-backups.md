# Backing up volumes

A volume's backup is an encrypted archive of everything in it, uploaded to the S3 store set in Settings. Each
container of the application has its own copy of the volume, so a backup makes one archive per container. A backup
runs from the volume's **Backup** button or on its schedule (in UTC). Sage stores the project, application, volume
and worker names, whether it was scheduled, how it was taken and any note in plain JSON beside each archive
(`<archive>.meta.json`). You can edit the note later.

To restore, open **Restore** on the destination volume and pick the project, application and volume whose backups
you want. Volumes that are gone, for example after restoring an older platform backup, are listed too, marked
**(unknown)** and with their ID, which tells apart those that had the same name. Select the backup, check the destination container and volume, then
choose **Restore here**. The destination's restore rules apply.

Deleting a volume or application keeps its backups unless you select **Also delete the S3 backups**. Find retained
archives under **Backups → Unknown volumes** to download them, edit notes or delete them. Recreating a volume
with the same name gives it a new identity. Its predecessor's backups stay listed as unknown.

Sage keeps volume backups for 60 days and protects the newest 3 usable backups per volume and container until
you delete them. Discovery marks an archive with missing or invalid metadata **Corrupted** and shows why.
You can delete it. Restore, download and note editing are unavailable. Corrupted archives expire normally and
do not count towards the newest 3. After correcting the metadata in S3, run **Discover backups** to check it again.

A volume is backed up in one of two ways, decided by whether it has a **backup command**.

| | Without a backup command | With a backup command |
| --- | --- | --- |
| What is archived | The volume's files as they are | What the command wrote into the volume |
| Backup button | Needs the container stopped | Needs the container running |
| Scheduled backup | Stops a running container while the volume is archived and uploaded, then starts it again | Runs the command while the container keeps running; skipped while the container is meant to be stopped |
| Restore | Needs the container stopped (or never deployed) | Container running or stopped; running when the volume has a restore command |
| Fits | Any image: Sage archives the folder on the worker | Images with a shell and the dump tool, for a server that can dump while it runs |

A backup or restore takes the volume's commands as they are when it starts. An edit of them made while it waits
applies to it. One made once it has started fails that volume's backup, unless the volume is already being archived,
and the other volumes of the same backup carry on; it fails a restore unless the files are already being put back.
Deleting the volume while it is restored fails the restore too. Run it again after the edit.

## If a restore does not finish

Sage downloads, verifies and unpacks the backup before replacing files. If that preparation fails, the volume
and container stay as they were. Once replacement can begin, a failure or interruption may leave the volume
partly replaced. A restore command can also leave the application's database partly updated.

Sage stops the container and shows **restore incomplete**. The warning survives Stop, Stop all and restarts.
Deployments, further volume restores and backups of this container are blocked, including scheduled backups.
Until you acknowledge the restore, you also cannot delete any volume of the application, even if every
container is stopped. You can still stop or delete the affected container.

Check the data and the restore's logs, then choose **Acknowledge restore** on its card on the Application page. This
stops the container if it still runs, leaves it stopped, and allows those actions again. If Sage can't finish it, for
example because the worker can't be reached, the warning stays: acknowledge it again.
Acknowledgement does not repair the data. If you need to repeat the restore, consider disabling the volume's
schedule first so a scheduled backup cannot capture incomplete data in the meantime.

## Without a backup command

Sage archives the volume's folder on the worker, so the image needs nothing. The container must not write while the
archive is made: the Backup button needs it stopped, and a scheduled backup of a running container stops it, archives
and uploads the volume, then starts the same container again, running the deployment it ran before. The downtime
lasts as long as the archive and the upload; a stopped container is archived as it is and stays stopped.
A volume added since the last Deploy isn't on the worker yet: its scheduled backups fail with a notice, without stopping
the container, until you deploy it.

If Sage cannot confirm that the container is back, it notifies you, says whether the volume was backed up, and tries
once more within a few minutes, or once it reaches the worker again. The container shows as **resuming** until then. If
that fails too, Sage stops the container and notifies you: check the reason and deploy it again. A finished backup is
kept either way.

This is the right backup for an application that keeps its data in files or an embedded database: SQLite apps such as
Pocket ID, Vaultwarden, Uptime Kuma or Gitea on SQLite, and Redis. Give the data volume a schedule and no commands.
Such an application can only take its data back while stopped, which is what a restore of this kind does.

A restore needs the container stopped, or never deployed, so a new container can receive the data before its first
Deploy. It replaces the volume's files with the backup's; deploy the container afterwards.

## With a backup command

The command runs inside the running container before each backup of the volume, and Sage archives what it leaves in
the volume. The container keeps running throughout. A database server uses this with a **dump volume**: a volume of
its own, say `/dump`, into which the command writes a dump of the database.

Keep the database's data volume apart, without a command and without a schedule: its files change under a running
server, so an archive of them is not a usable backup, and a restore into it would replace them while the server runs.

What a command can rely on:

- It is a shell script, run with `sh` in the container as the image's user. Several lines are allowed. Its exit code
  is that of its last line, so start a script of several lines with `set -e`, and prefer a tool's own output option
  (`-f`, `--archive=`) over a pipe, whose failure `sh` doesn't report.
- It sees the container's environment variables, such as `$POSTGRES_USER`.
- It writes into the volume's path inside the container. Whatever is in the volume when it ends is archived, so it
  should replace the previous dump rather than add to it.
- The command, the archive and the upload together have 15 minutes. A command that fails or runs out of time fails
  that backup: nothing is uploaded, and the container keeps running.
- Its output appears in the backup's log, and its last lines show with a failure, so it should not print secrets.

A Backup button press needs every container of the application running, and a backup by the schedule skips a container
that was stopped on purpose or never deployed. A container that should be running but isn't fails its scheduled
backup, with a notification.

### Restore command

A restore into a volume with a backup command puts the backup's files in place of the volume's while the container
runs or is stopped. Its optional **restore command** then runs in the running container to load them, for example by
reading the dump back into the database. With a restore command, the container must be running; without one, the
files are only put back.

The restore command has the backup command's environment. The download, putting the files back and the command
together have 15 minutes. If the command fails, the files are already back and Sage
[stops the container](#if-a-restore-does-not-finish). Applications that use the database
keep their connections during a restore and see its tables replaced, so stop them first if a half-restored database
would harm them.

## Fixing a volume in Emergency mode

When an application can't start because of something in its volumes, **Emergency mode** keeps its containers up
without it. Turn it on in Edit application and deploy: each container then runs only `sleep infinity`, with no health
check and no command, so the image needs `sleep` (images based on Debian, Ubuntu or Alpine have it; distroless images
don't). Nothing is served meanwhile: the container shows as emergency, its domains answer 502 and discovery lists it
offline. Open a shell from the container's menu to fix the files.

With the application not running, a database's data volume is still, so a backup of it is usable. One way to go
about it:

1. Stop the container and back up the data volume.
2. Turn Emergency mode on and deploy.
3. Open a shell and fix the files.
4. To start over, stop the container, restore the backup from step 1 and deploy again.
5. Turn Emergency mode off and deploy.

While a container is in Emergency mode, its volumes' Backup and Restore are refused and scheduled backups skip it:
stop the container to back up or restore its files.

For an image without `sleep` or a shell (such as a distroless image), you can still inspect or repair its volume's
data using another application (for example an `ubuntu` or `alpine` container): back up the stopped volume, restore
that backup into the helper application's volume using the Restore dialog's volume picker, fix the files there, back
up the helper volume, and restore it back into the original application's volume.

## Examples

Each example uses a dump volume at `/dump` beside the database's data volume. Replace the variables with the ones your
container sets.

### PostgreSQL

The official image trusts connections over its local socket inside the container, so no password is needed. `--clean
--if-exists` makes the dump drop each object before creating it, so it loads into a database that already has them.

Backup command:

```sh
pg_dump --clean --if-exists -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /dump/db.sql
```

Restore command:

```sh
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -f /dump/db.sql
```

`POSTGRES_USER` defaults to `postgres` and `POSTGRES_DB` to the user's name; set both in the application's
environment, or write the names in the commands. The data volume is `/var/lib/postgresql/data`, or
`/var/lib/postgresql` from version 18.

### MySQL

`--single-transaction` takes a consistent dump of InnoDB tables without locking them. The dump drops and recreates
each table as it loads.

Backup command:

```sh
mysqldump --single-transaction --all-databases -uroot -p"$MYSQL_ROOT_PASSWORD" --result-file=/dump/all-databases.sql
```

Restore command:

```sh
mysql -uroot -p"$MYSQL_ROOT_PASSWORD" < /dump/all-databases.sql
```

### MariaDB

The same, with MariaDB's names for the tools and its image's root password variable.

Backup command:

```sh
mariadb-dump --single-transaction --all-databases -uroot -p"$MARIADB_ROOT_PASSWORD" --result-file=/dump/all-databases.sql
```

Restore command:

```sh
mariadb -uroot -p"$MARIADB_ROOT_PASSWORD" < /dump/all-databases.sql
```

### MongoDB

Without `MONGO_INITDB_ROOT_USERNAME` the server asks for no login, and the `--username`, `--password` and
`--authenticationDatabase` options can go. `--drop` replaces each collection as it is restored.

Backup command:

```sh
mongodump --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD" \
  --authenticationDatabase admin --archive=/dump/db.archive
```

Restore command:

```sh
mongorestore --username "$MONGO_INITDB_ROOT_USERNAME" --password "$MONGO_INITDB_ROOT_PASSWORD" \
  --authenticationDatabase admin --drop --archive=/dump/db.archive
```

## When a command doesn't fit

- **The image has no shell.** Distroless images, such as Pocket ID's official one, can't run a command at all.
- **The image lacks the tool.** Many SQLite apps ship without the `sqlite3` program, so their database can't be
  dumped from inside the container.
- **The data can only be put back while the application is stopped.** An embedded database (SQLite, Redis) is read
  by the running application, and a restore command runs with the container running. Pocket ID's import, for one,
  asks for the instance to be stopped.

For these, back up the data volume without a command: the container pauses for the length of the backup, and a
restore puts the files back while it is stopped.
