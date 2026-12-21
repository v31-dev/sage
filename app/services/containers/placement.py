"""Where a container lives on its worker and how its runtime is named and labelled, all by its opaque id."""
import re
import shlex

import config
from services.containers.record import Authority, TargetRead, parse_record_listing
from services.workers.rendering import APPLICATION_BRIDGE_PREFIX, worker_scope
from utils.common import OPAQUE_ID, enter_dir_or_absent, new_id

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
  """The name prefix of the systemd units the placement's runtime and filesystem commands run as on its worker."""
  return f"{UNIT_PREFIX}-{container_id}"


# In the environment of a volume's command run in its container, so a command its client left running can be found:
# Docker does not stop an exec'd process when its client ends.
COMMAND_MARKER_PREFIX = "SAGE_VOLUME_COMMAND="


def volume_command_marker() -> str:
  """An operation-specific marker for a volume's exec'd command, so a delayed cleanup can only target previously
  identified work and never a later backup or restore."""
  return f"{COMMAND_MARKER_PREFIX}{new_id()}"


def _scan_volume_commands(name: str, body: str) -> str:
  return f"""commands() {{
    if ! processes=$(docker top {name} -eo pid 2>/dev/null); then
      states=$(docker ps -a --filter name={name} --format '{{{{.Names}}}}|{{{{.State}}}}') || return 1
      for row in $states; do
        case "$row" in
          '{name}|exited'|'{name}|created') ;;
          '{name}|'*) return 1 ;;
        esac
      done
      return 0
    fi
    set -- $processes
    [ "$1" = PID ] || return 1
    shift
    for pid do
      case "$pid" in *[!0-9]*|0) return 1 ;; esac
      {body}
    done
    return 0
  }}"""


def list_volume_commands(container_id: str) -> str:
  """Lists the exact `SAGE_VOLUME_COMMAND=...` markers of live marked processes in the container."""
  name = runtime_name(container_id)
  body = f"""if grep -z '^{COMMAND_MARKER_PREFIX}' /proc/$pid/environ >/dev/null 2>&1; then
        if ! env_lines=$({{ tr '\\0' '\\n' < /proc/$pid/environ; }} 2>/dev/null); then
          grep -q '^State:[[:space:]]*Z' /proc/$pid/status 2>/dev/null || [ ! -d "/proc/$pid" ] || return 1
          continue
        fi
        printf '%s\\n' "$env_lines" | grep '^{COMMAND_MARKER_PREFIX}' || return 1
      elif [ "$?" -ne 1 ]; then
        # An exited process can still be listed until its parent reaps it.
        grep -q '^State:[[:space:]]*Z' /proc/$pid/status 2>/dev/null || [ ! -d "/proc/$pid" ] || return 1
      fi"""
  return f"{{\n  {_scan_volume_commands(name, body)}\n  commands || exit 1\n}}"


def stop_volume_commands(container_id: str, *markers: str) -> str:
  """Kill marked processes carrying one of the exact frozen `markers` and verify no marked process remains."""
  if not markers:
    raise ValueError("stop_volume_commands requires at least one marker.")
  name = runtime_name(container_id)
  flags = " ".join(f"-e {shlex.quote(marker)}" for marker in markers)
  target_body = f"""if grep -zFx {flags} /proc/$pid/environ >/dev/null 2>&1; then
        echo "$pid"
      elif [ "$?" -ne 1 ]; then
        grep -q '^State:[[:space:]]*Z' /proc/$pid/status || [ ! -d "/proc/$pid" ] || return 1
      fi"""
  verify_body = f"""if grep -z '^{COMMAND_MARKER_PREFIX}' /proc/$pid/environ >/dev/null 2>&1; then
        echo "$pid"
      elif [ "$?" -ne 1 ]; then
        grep -q '^State:[[:space:]]*Z' /proc/$pid/status || [ ! -d "/proc/$pid" ] || return 1
      fi"""
  return f"""{{
  target_pids() {{
    {_scan_volume_commands(name, target_body)}
    commands
  }}
  any_marked() {{
    {_scan_volume_commands(name, verify_body)}
    commands
  }}
  pids=$(target_pids) || exit 1
  if [ -n "$pids" ]; then
    kill -KILL $pids
    for try in 0 1 2 3 4 5; do
      left=$(any_marked) || exit 1
      [ -n "$left" ] || break
      [ "$try" -lt 5 ] || exit 1
      sleep 1
    done
  else
    left=$(any_marked) || exit 1
    [ -z "$left" ] || exit 1
  fi
}}"""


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
