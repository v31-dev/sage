"""Where a container lives on its worker and how its runtime is named and labelled, all by its opaque id."""
import posixpath
import re
import shlex

import config
from services.containers.record import INCIDENT_FILE, RECORD_FILE, Authority, TargetRead, parse_record_listing
from services.workers.rendering import APPLICATION_BRIDGE_PREFIX, workload_scope
from utils.common import OPAQUE_ID, enter_dir_or_absent

LABEL_INSTANCE = "sage.instance"
LABEL_GENERATION = "sage.generation"
LABEL_CONTAINER = "sage.container"
LABEL_DEPLOYMENT = "sage.deployment"
LABEL_APPLICATION = "sage.application"
LABELS = (LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_APPLICATION)


def placement_scope(hostname: str, container_id: str) -> str:
  """The queue's scope of the placement: its record, runtime and volumes."""
  return f"{workload_scope(hostname)}:container:{container_id}"


UNIT_PREFIX = "sage-container"


def placement_unit(container_id: str) -> str:
  """The name of the systemd unit the placement's runtime and filesystem commands run as on its worker."""
  return f"{UNIT_PREFIX}-{container_id}"


def placements_dir(home: str) -> str:
  return f"{home}/containers"


def placement_dir(home: str, container_id: str) -> str:
  return f"{placements_dir(home)}/{container_id}"


def record_path(home: str, container_id: str) -> str:
  return f"{placement_dir(home, container_id)}/{RECORD_FILE}"


def incident_path(home: str, container_id: str) -> str:
  return f"{placement_dir(home, container_id)}/{INCIDENT_FILE}"


def volume_dir(home: str, container_id: str, volume_id: str) -> str:
  return f"{placement_dir(home, container_id)}/volumes/{volume_id}"


def file_path(file_id: str) -> str:
  """Where a deployment writes a file it mounts, in its placement's folder."""
  return f"files/{file_id}"


def move_away_command(folder: str, removed: str) -> str:
  """Moves `folder` to `removed`, in the worker's temp folder, and prints that it did; nothing when it isn't there, and
  the whole command ends when it can't. On one filesystem that is a single step, so what is deleted from there is never found half gone in its own place."""
  return f"if test -d {folder}; then mkdir -p {posixpath.dirname(removed)} && mv -T {folder} {removed} && echo moved || exit 1; fi"


def records_command(home: str, container_id: str = "*") -> str:
  """Lists the container's record and incident, or those of every container on the worker, for
  `record.parse_record_listing`."""
  files = f"""for f in {RECORD_FILE} {INCIDENT_FILE}; do
  if ! test -f "$d/$f"; then
    entry=$(find "$d" -maxdepth 1 -name "$f" -print)
    test -z "$entry" && continue
    echo "Cannot read $d/$f" >&2
    exit 1
  fi
  awk -v p="$p/$f" 'BEGIN {{ seen = 0 }} {{ seen = 1; print p ":" $0 }} END {{ if (!seen) print p ":" }}' "$d/$f"
done"""
  if container_id == "*":
    return (f"(set -e\n{enter_dir_or_absent(placements_dir(home))}\n"
            'entries=$(find . -mindepth 1 -maxdepth 1 -print)\n'
            'printf \'%s\\n\' "$entries" | while IFS= read -r d; do\n'
            '  test -n "$d" && test -d "$d" || continue\n'
            f'  p=$d\n{files}\n'
            'done)')
  directory = placement_dir(home, container_id)
  return f"(set -e\n{enter_dir_or_absent(directory)}\nd=.\np={shlex.quote(directory)}\n{files})"


# In a listing of placements, between the Compose files and the directories, and between those and the records.
FILES_END, PLACEMENTS_END = "--- directories", "--- records"


def placements_command(home: str) -> str:
  """Lists every Compose file on the worker, then the placement directories and those of their volumes, then every record,
  for `parse_placements`. In this order, since a Deploy removes a deleted volume's folder before it writes the Compose
  file that no longer mounts it: a folder listed here was still there after the file was read."""
  enter = enter_dir_or_absent(placements_dir(home))
  return (f"(set -e\n{enter}\n"
          'for f in ./*/docker-compose.yml; do\n'
          '  if test -e "$f"; then p=${f#./}; awk -v p="${p%/*}" \'{ print p ":" $0 }\' "$f"; fi\n'
          f"done) && echo '{FILES_END}' && (set -e\n{enter}\n"
          'entries=$(find . -mindepth 1 -maxdepth 1 -print; for v in ./*/volumes/*; do if test -d "$v"; then echo "$v"; fi; done)\n'
          'test -z "$entries" || printf \'%s\\n\' "$entries" | sed \'s|^\\./||\') '
          f"&& echo '{PLACEMENTS_END}' && {records_command(home)}")


def parse_placements(lines: list[str]) -> tuple[dict[str, set[str]], dict[str, TargetRead], dict[str, str]]:
  """The volume ids of the folders in each placement directory, the records, and the Compose files' texts that
  `placements_command` listed, each by container id."""
  if FILES_END not in lines or PLACEMENTS_END not in lines:
    raise ValueError("Not a listing of placements.")
  files_end, end = lines.index(FILES_END), lines.index(PLACEMENTS_END)
  files: dict[str, list[str]] = {}
  for container_id, _, text in (line.partition(":") for line in lines[:files_end]):
    files.setdefault(container_id, []).append(text)
  directories: dict[str, set[str]] = {name: set() for name in lines[files_end + 1:end] if re.fullmatch(OPAQUE_ID, name)}
  for line in lines[files_end + 1:end]:
    if (match := re.fullmatch(rf"({OPAQUE_ID})/volumes/({OPAQUE_ID})", line)) and match[1] in directories:
      directories[match[1]].add(match[2])
  return (directories, parse_record_listing(lines[end + 1:]),
          {container_id: "\n".join(texts) for container_id, texts in files.items()})


# How `du` ends the error of a file that went while it read.
VANISHED = ": No such file or directory"


def disk_usage_command(home: str, container_ids: list[str]) -> str:
  """Measures the folder of each of the containers that has one, at the lowest priority: its id, then `du`'s errors and the
  KiB it found, for `parse_disk_usage`."""
  return (f"(set -e\n{enter_dir_or_absent(placements_dir(home))}\n"
          f'for d in {" ".join(map(shlex.quote, container_ids))}; do\n'
          '  test -d "$d" || continue\n'
          '  echo "$d"\n'
          '  if LC_ALL=C nice -n 19 ionice -c 3 du -sk -- "$d" 2>&1; then :\n'
          "  elif test $? -ne 1; then echo \"du could not run on $d\"; fi\n"  # 1: it says what it couldn't read
          "done)")


def parse_disk_usage(lines: list[str]) -> tuple[dict[str, int], list[str]]:
  """The KiB each container's folder takes, by container id, and the errors. One with an error has no size, since it would be
  partial; a file that went meanwhile is none."""
  found: dict[str, list[str]] = {}
  for line in lines:
    if re.fullmatch(OPAQUE_ID, line):
      found[line] = section = []
    elif not found:
      raise ValueError(f"Not a measurement of disk use: {line}")
    else:
      section.append(line)
  sizes, errors = {}, []
  for container_id, section in found.items():
    size = next((int(line.split("\t")[0]) for line in section if re.fullmatch(rf"\d+\t{container_id}", line)), None)
    failed = [line for line in section if not re.fullmatch(rf"\d+\t{container_id}", line) and not line.endswith(VANISHED)]
    errors += failed
    if size is not None and not failed:
      sizes[container_id] = size
  return sizes, errors


def runtime_name(container_id: str) -> str:
  """The Compose project, the Docker container and the network of the placement."""
  return f"sage-{container_id}"


def shell_command(hostname: str, container_id: str) -> str:
  """The command a user runs in their own terminal for a shell in the placement's running container, as its user."""
  # Docker does not end an exec'd shell when its client goes, so `TMOUT` ends one left idle.
  remote = (f"docker exec -it -e TMOUT={config.SHELL_IDLE_SECONDS} {runtime_name(container_id)} "
            "sh -c \"command -v bash >/dev/null && exec bash || exec sh\"")
  return f"tailscale ssh {shlex.quote(f'root@{hostname}')} -t {shlex.quote(remote)}"


def networks_command() -> str:
  """Lists the worker's applications' networks, a line each for `workers.decisions.parse_networks`: its name, its
  container's id, its subnets and its members, each list comma-separated."""
  fields = (f"{{{{.Name}}}} {{{{index .Labels \"{LABEL_CONTAINER}\"}}}} {{{{range .IPAM.Config}}}}{{{{.Subnet}}}},{{{{end}}}} "
            "{{range .Containers}}{{.Name}},{{end}}")
  return (f"ids=$(docker network ls -q --filter label={LABEL_CONTAINER}); [ -z \"$ids\" ] || "
          f"docker network inspect -f '{fields}' $ids")


def remove_runtimes_command(instance_id: str) -> str:
  """Removes every application container of the Sage `instance_id` on the worker, running or not, with the volumes Docker
  made for it; fails when they can't be listed or one can't be removed."""
  return (f"ids=$(docker ps -aq --filter label={LABEL_INSTANCE}={instance_id}) && "
          "{ [ -z \"$ids\" ] || docker rm -f -v $ids >/dev/null; }")


def bridge_name(container_id: str) -> str:
  """The interface of the placement's network: the applications' prefix and as much of the id as Linux's 15
  characters for an interface name leave."""
  return f"{APPLICATION_BRIDGE_PREFIX}{container_id[:15 - len(APPLICATION_BRIDGE_PREFIX)]}"


def runtime_owner(name: str) -> str | None:
  """The container id a runtime name belongs to."""
  match = re.fullmatch(rf"sage-({OPAQUE_ID})", name)
  return match[1] if match else None


def labels_authority(labels: dict[str, str]) -> Authority | None:
  """The authority a runtime's labels name; None unless all three are there."""
  values = [labels.get(label) for label in (LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER)]
  return Authority(*values) if all(values) else None
