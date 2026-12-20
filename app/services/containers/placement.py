"""Where a container lives on its worker and how its runtime is named and labelled, all by its opaque id."""
import re
import shlex

import config
from services.containers.record import Authority, TargetRead, parse_record_listing
from services.workers.rendering import APPLICATION_BRIDGE_PREFIX, worker_scope
from utils.common import OPAQUE_ID, enter_dir_or_absent

LABEL_INSTANCE = "sage.instance"
LABEL_GENERATION = "sage.generation"
LABEL_CONTAINER = "sage.container"
LABEL_DEPLOYMENT = "sage.deployment"
LABEL_APPLICATION = "sage.application"
LABELS = (LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_APPLICATION)


def placement_scope(hostname: str, container_id: str) -> str:
  """The queue's scope of the placement: its record, runtime and volumes."""
  return f"{worker_scope(hostname)}:container:{container_id}"


UNIT_PREFIX = "sage-run"


def placement_unit(container_id: str) -> str:
  """The name prefix of the systemd units the placement's runtime commands run as on its worker."""
  return f"{UNIT_PREFIX}-{container_id}"


def stop_units_command(prefix: str) -> str:
  """Stops every unit whose name starts with the prefix, then fails while any of them is still active."""
  return f"systemctl stop '{prefix}-*'; ! systemctl is-active -q '{prefix}-*'"


# In the environment of a volume's command run in its container, so a command its client left running can be found:
# Docker does not stop an exec'd process when its client ends.
COMMAND_MARKER = "SAGE_VOLUME_COMMAND=1"


def stop_leftovers_command(container_id: str) -> str:
  """Stops the placement's units, then kills the processes in its container that carry `COMMAND_MARKER`, read from
  the host by their host process ids; fails while a unit is still active or such a process is still there."""
  commands = (f"for pid in $(docker top {runtime_name(container_id)} -eo pid 2>/dev/null | tail -n +2); do "
              f"tr '\\0' '\\n' < /proc/$pid/environ 2>/dev/null | grep -qx '{COMMAND_MARKER}' && echo $pid; done")
  return (f"{stop_units_command(placement_unit(container_id))} && {{ commands() {{ {commands}; }}; "
          "commands | xargs -r kill -KILL; for try in 1 2 3 4 5; do [ -z \"$(commands)\" ] && break; sleep 1; done; "
          "[ -z \"$(commands)\" ]; }")


def placements_dir(home: str) -> str:
  return f"{home}/containers"


def placement_dir(home: str, container_id: str) -> str:
  return f"{placements_dir(home)}/{container_id}"


def record_path(home: str, container_id: str) -> str:
  return f"{placement_dir(home, container_id)}/record.json"


def volume_dir(home: str, container_id: str, volume_id: str) -> str:
  return f"{placement_dir(home, container_id)}/volumes/{volume_id}"


def file_path(file_id: str) -> str:
  """Where a deployment writes a file it mounts, in its placement's folder."""
  return f"files/{file_id}"


def records_command(home: str, container_id: str = "*") -> str:
  """Lists the container's record, or every record on the worker, for `record.parse_record_listing`."""
  if container_id == "*":
    return (f"(set -e\n{enter_dir_or_absent(placements_dir(home))}\n"
            'entries=$(find . -mindepth 1 -maxdepth 1 -print)\n'
            'printf \'%s\\n\' "$entries" | while IFS= read -r d; do\n'
            '  test -n "$d" && test -d "$d" || continue\n'
            '  f="$d/record.json"\n'
            '  if ! test -f "$f"; then\n'
            '    entry=$(find "$d" -maxdepth 1 -name record.json -print)\n'
            '    test -z "$entry" && continue\n'
            '    echo "Cannot read $f" >&2\n'
            '    exit 1\n'
            '  fi\n'
            '  awk \'BEGIN { seen = 0 } { seen = 1; print FILENAME ":" $0 } END { if (!seen) print FILENAME ":" }\' "$f"\n'
            'done)')
  directory = placement_dir(home, container_id)
  quoted = shlex.quote(f"{directory}/record.json")
  return (f"(set -e\n{enter_dir_or_absent(directory)}\n"
          'if ! test -f record.json; then\n'
          '  entry=$(find . -maxdepth 1 -name record.json -print)\n'
          '  test -z "$entry" && exit 0\n'
          '  echo "Cannot read record.json" >&2\n'
          '  exit 1\n'
          'fi\n'
          f'awk -v p={quoted} \'BEGIN {{ seen = 0 }} {{ seen = 1; print p ":" $0 }} END {{ if (!seen) print p ":" }}\' record.json)')


# Between the directories and the records in a listing of placements.
PLACEMENTS_END = "--- records"


def placements_command(home: str) -> str:
  """Lists the worker's placement directories, then every record, for `parse_placements`."""
  return (f"(set -e\n{enter_dir_or_absent(placements_dir(home))}\n"
          'entries=$(find . -mindepth 1 -maxdepth 1 -print)\n'
          'test -z "$entries" || printf \'%s\\n\' "$entries" | sed \'s|^\\./||\') '
          f"&& echo '{PLACEMENTS_END}' && {records_command(home)}")


def parse_placements(lines: list[str]) -> tuple[set[str], dict[str, TargetRead]]:
  """The container ids of the placement directories and the records `placements_command` listed."""
  if PLACEMENTS_END not in lines:
    raise ValueError("Not a listing of placements.")
  end = lines.index(PLACEMENTS_END)
  return {name for name in lines[:end] if re.fullmatch(OPAQUE_ID, name)}, parse_record_listing(lines[end + 1:])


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
