# Removing Sage

Sage cleans up after itself as you delete applications and workers: their containers, data, Sage's services and files
on the workers, and the Cloudflare records and tunnels they used. What belongs to the manager itself, and what is yours
(the tailnet, the S3 bucket, the tokens), is left for you. Follow the steps in order: each one relies on the one
before.

## 1. Keep what you need

Deleting an application deletes its volume backups from S3, so save what you want first:

- To keep the option of bringing Sage back, take a platform backup (**Create Backup** on the Backups page) and keep it
  with `ENCRYPTION_KEY`, which every backup needs.
- Download the volume backups you want to keep from each volume's Restore dialog. Settings → S3 shows how to open one.

## 2. Delete the applications

On each application's page, delete every container (**Delete Container**), then the application, then its project
on the Applications page.

Deleting a container removes it from its worker with its volumes' data, and deletes its domains with their DNS
records. Deleting an application also deletes its volume backups from S3 when S3 is set up.

## 3. Delete the workers

Delete each worker from its page (**Delete Worker**) while it is online. Sage then stops its services on it, removes
its firewall and its files (`/opt/sage`), turns Tailscale's source NAT back on, deletes the worker's tunnel and DNS
record, and revokes its certificate.

The machine keeps what isn't Sage's: Docker and the images Sage pulled (`docker image prune -a` removes them), any
Docker settings you changed for Sage (`/etc/docker/daemon.json`), the distribution's `nftables` service you
disabled, and Tailscale with SSH on. Retire the machine, or keep it for other uses.

### A worker that is offline

A worker that doesn't answer is removed from Sage only: its tunnel and DNS record are deleted, but everything on the
machine stays and keeps running. Clean it up by hand as root once you can reach it. First check that it was this
Sage's: the file holds an id and the domain of the Sage that set it up, and the worker's name.

```bash
cat /opt/sage/revisions/owner
```

Then stop and remove what Sage left (a command that finds nothing to remove may fail; carry on with the next):

```bash
systemctl stop 'sage-container-*' 'sage-cmd-*'
systemctl stop sage-build.service sage-prune.service
systemctl stop sage-worker.service
docker compose -p sage down --remove-orphans
for id in $(ls /opt/sage/containers 2>/dev/null); do
  docker compose -p "sage-$id" down --volumes --rmi all --remove-orphans
done
docker images -q --filter 'reference=sage-*' | xargs -r docker rmi -f
docker network rm sage_edge
systemctl disable --now sage-firewall.service
rm -f /etc/systemd/system/sage-firewall.service
systemctl daemon-reload
rm -rf /opt/sage
systemctl revert sage-apps.slice
tailscale set --snat-subnet-routes=true
```

The first lines stop the work Sage had under way, its services and the applications, and remove the applications'
images, those Sage built included; then come its network, its firewall, its files, its limits on the applications'
memory, and Tailscale's source NAT.

## 4. Stop the manager

Stop the manager and remove its container (`docker rm -f sage`, or `docker compose down`), so that no restart policy
starts it again. While it runs, Sage puts back its Cloudflare tunnel and records whenever they are deleted. Keep its
volume until the last step.

## 5. Clean up Cloudflare

Three resources belong to the manager and are never deleted by Sage. Delete them in Cloudflare:

- In the domain's DNS: `<TS_NAME>.core.<DOMAIN>` (comment `sage-manager`) and `discovery.<DOMAIN>` (comment
  `sage-tunnel`).
- In the account's tunnels: `sage-<DOMAIN>`.

After a clean removal nothing else of Sage's is left. Anything that went wrong, or a domain, account or `TS_NAME`
used before, can leave more: a DNS record whose comment starts with `sage-`, or a tunnel named `sage-<DOMAIN>-…`.
[Cloudflare Resources](architecture.md#cloudflare-resources) lists every one. Several Sages may share an account, so
delete only the tunnels named for this domain.

Then delete the API token in `CLOUDFLARE_API_TOKEN` (My Profile › API Tokens).

## 6. Clean up the tailnet

In the Tailscale admin console:

- Remove the manager's machine (`TS_NAME`).
- Remove the workers' machines if you retired them. A worker you keep can turn Tailscale SSH off with
  `tailscale set --ssh=false`.
- Revoke the auth keys you made for the manager and the workers.
- Remove Sage's tags (`tag:sage`, `tag:sage-worker` in the README's example) and their rules from the tailnet
  policy, unless another Sage in the same tailnet uses them.

## 7. Clean up S3

What is left in the bucket is under the S3 path set in Sage: the platform backups (`<path>/backups/platform/`), and
under `<path>/backups/applications/` the volume backups that weren't deleted with their application, because S3 was
set up later or pointed at another bucket or path then. Delete them unless you keep them (with `ENCRYPTION_KEY`),
then the access key Sage used, or the bucket. While the manager still runs, Settings → S3 → ⋯ → Delete all backups deletes
`<path>/backups/` for you.

## 8. The rest

- Delete the manager's volume (`/app/data`: the database, logs, metrics and its tailnet identity) and the `.env`.
- Delete the Discord webhook if notifications were set up.
- Revoke the tokens your applications used, such as a `GIT_AUTH_TOKEN` build secret.

## What changes outside Sage

- Every name Sage served stops answering: public and internal names, and discovery. Update the clients that call
  them, OAuth providers that redirect to them and services that send webhooks to them.
- The manager's certificate and the shared discovery certificate stay valid until they expire, within 45 days; their
  keys went with the manager's volume and the workers' files. The names Sage got certificates for stay in the public
  Certificate Transparency logs.
