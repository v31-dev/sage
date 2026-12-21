import os
import subprocess
from pathlib import Path

import pytest

from services.containers.placement import (LABEL_APPLICATION, LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_GENERATION, LABEL_INSTANCE, LABELS,
                                           bridge_name, labels_authority, list_volume_commands, parse_placements, placement_dir, placement_scope,
                                           placements_command, record_path, runtime_name, runtime_owner, shell_command, stop_volume_commands,
                                           volume_command_marker, volume_dir)
from services.containers.record import Authority, TargetRead
from services.workers.rendering import APPLICATION_BRIDGE_PREFIX, stack_scope, worker_scope
from utils.common import new_id
from utils.queue import _scope_conflict

AUTHORITY = Authority("0123456789abcdef", "1111111111111111", "2222222222222222")


def runtime_labels(authority: Authority, deployment_id: str, application: str) -> dict[str, str]:
  """The labels a deployment's Compose file gives its runtime."""
  return {LABEL_INSTANCE: authority.instance_id, LABEL_GENERATION: authority.state_generation,
          LABEL_CONTAINER: authority.container_id, LABEL_DEPLOYMENT: deployment_id, LABEL_APPLICATION: application}


def test_a_placement_and_its_record_and_volumes_are_under_its_container_id():
  assert placement_dir("/opt/sage", "2222222222222222") == "/opt/sage/containers/2222222222222222"
  assert record_path("/opt/sage", "2222222222222222") == "/opt/sage/containers/2222222222222222/record.json"
  assert volume_dir("/opt/sage", "2222222222222222", "3333333333333333") == (
      "/opt/sage/containers/2222222222222222/volumes/3333333333333333")


def test_a_runtime_is_named_by_its_container_id_and_the_name_gives_it_back():
  container_id = new_id()
  assert runtime_owner(runtime_name(container_id)) == container_id


@pytest.mark.parametrize("name", ["traefik", "2222222222222222", "sage-2222222222222222x", "sage-2222222222222222-1",
                                  "SAGE-2222222222222222", "sage-22222222222222", "demo-web"])
def test_any_other_runtime_name_is_not_a_placement(name):
  assert runtime_owner(name) is None


def test_a_placements_bridge_is_the_applications_prefix_and_its_id_within_an_interface_names_15_characters():
  ids = [new_id() for _ in range(50)]
  names = [bridge_name(container_id) for container_id in ids]
  assert all(len(name) <= 15 and name.startswith(APPLICATION_BRIDGE_PREFIX) for name in names)
  assert len(set(names)) == len(ids) and bridge_name("0123456789abcdef") == "sage0123456789a"


def test_a_runtimes_labels_give_back_its_authority():
  labels = runtime_labels(AUTHORITY, "d1", "demo-web")
  assert set(labels) == set(LABELS)
  assert labels_authority(labels) == AUTHORITY


@pytest.mark.parametrize("missing", [LABEL_INSTANCE, LABEL_GENERATION, LABEL_CONTAINER])
def test_labels_without_all_of_the_authority_name_none(missing):
  labels = runtime_labels(AUTHORITY, "d1", "demo-web")
  del labels[missing]
  assert labels_authority(labels) is None


def test_a_listing_of_placements_is_their_directories_and_records(tmp_path):
  home = str(tmp_path)
  for name in ("0123456789abcdef", "fedcba9876543210", "not-an-id"):
    Path(placement_dir(home, name)).mkdir(parents=True)
  Path(record_path(home, "0123456789abcdef")).write_text("not a record\n")
  output = subprocess.run(["sh", "-c", placements_command(home)], capture_output=True, text=True, check=True).stdout
  directories, records = parse_placements(output.splitlines())
  assert (directories, records) == ({"0123456789abcdef", "fedcba9876543210"}, {"0123456789abcdef": TargetRead("invalid")})


def test_a_worker_without_placements_lists_none(tmp_path):
  output = subprocess.run(["sh", "-c", placements_command(str(tmp_path / "home"))], capture_output=True, text=True, check=True).stdout
  assert parse_placements(output.splitlines()) == (set(), {})


def test_a_listing_of_placements_fails_when_the_directory_is_unreadable(tmp_path):
  home = str(tmp_path)
  placements = tmp_path / "containers"
  placements.mkdir()
  placements.chmod(0o000)
  try:
    result = subprocess.run(["sh", "-c", placements_command(home)], capture_output=True, text=True)
  finally:
    placements.chmod(0o700)
  assert result.returncode != 0


def test_an_answer_that_is_not_a_listing_is_refused():
  with pytest.raises(ValueError):
    parse_placements(["0123456789abcdef"])


def test_a_placement_is_under_its_worker_and_apart_from_the_workers_other_placements_and_stack():
  first, second = new_id(), new_id()
  assert _scope_conflict(worker_scope("w1"), placement_scope("w1", first))
  assert not any(_scope_conflict(placement_scope("w1", first), other)
                 for other in (placement_scope("w1", second), stack_scope("w1"), worker_scope("w2"), placement_scope("w2", first)))


@pytest.mark.parametrize("hostname", ["worker-red", "100.64.0.7"])
def test_a_shell_command_reaches_its_worker_as_root_and_opens_bash_in_the_running_container(tmp_path, hostname):
  # Stand-ins on PATH: `tailscale` records its arguments and runs the remote command through a shell, as the worker's
  # login shell does; `docker` records its own and runs what follows the container's name, where `bash` answers.
  for name, body in (("tailscale", 'printf "%s\\n" "$@" > "$DIR/tailscale.args"; exec sh -c "$4"'),
                     ("docker", 'printf "%s\\n" "$@" > "$DIR/docker.args"; shift 5; exec "$@"'),
                     ("bash", "echo bash")):
    (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n")
    (tmp_path / name).chmod(0o755)
  container_id = "0123456789abcdef"
  command = shell_command(hostname, container_id)
  result = subprocess.run(["sh", "-c", command], capture_output=True, text=True, check=True,
                          env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "DIR": str(tmp_path)})
  tailscale = (tmp_path / "tailscale.args").read_text().splitlines()
  docker = (tmp_path / "docker.args").read_text().splitlines()
  assert tailscale[:3] == ["ssh", f"root@{hostname}", "-t"] and len(tailscale) == 4
  assert docker == ["exec", "-it", "-e", "TMOUT=900", runtime_name(container_id), "sh", "-c",
                    "command -v bash >/dev/null && exec bash || exec sh"]
  assert result.stdout == "bash\n"


def test_an_unreadable_live_process_environment_blocks_cleanup():
  shell = """
docker() { echo PID; echo $$; }
grep() {
  case "$*" in
    */environ) return 2 ;;
    *) command grep "$@" ;;
  esac
}
"""
  for command in (list_volume_commands(new_id()), stop_volume_commands(new_id(), volume_command_marker())):
    result = subprocess.run(["sh", "-c", shell + command], capture_output=True, text=True)
    assert result.returncode != 0


def test_failed_process_and_container_listings_cannot_confirm_absence():
  shell = "docker() { return 1; }; "
  for command in (list_volume_commands(new_id()), stop_volume_commands(new_id(), volume_command_marker())):
    result = subprocess.run(["sh", "-c", shell + command], capture_output=True, text=True)
    assert result.returncode != 0


def test_list_volume_commands_emits_no_output_on_stopped_container_or_exited_process():
  container_id = new_id()
  name = runtime_name(container_id)
  stopped = f"""
docker() {{
  if [ "$1" = top ]; then
    echo "Error response from daemon: container {name} is not running" >&2
    return 1
  fi
  echo "{name}|exited"
}}
"""
  exited = "docker() { echo PID; echo 99999999; }; "
  for shell in (stopped, exited):
    result = subprocess.run(["sh", "-c", shell + list_volume_commands(container_id)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    assert result.returncode == 0
    assert result.stdout == ""
