import os
import subprocess
from pathlib import Path

import pytest

from services.containers.placement import (LABEL_APPLICATION, LABEL_CONTAINER, LABEL_DEPLOYMENT, LABEL_GENERATION, LABEL_INSTANCE, LABELS,
                                           bridge_name, disk_usage_command, labels_authority, parse_disk_usage, parse_placements, placement_dir,
                                           placement_scope, placements_command, record_path, remove_runtimes_command, runtime_name, runtime_owner,
                                           shell_command, volume_dir)
from services.containers.record import Authority, TargetRead
from services.workers.rendering import APPLICATION_BRIDGE_PREFIX, build_scope, control_scope, worker_scope, workload_scope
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
  for name in ("3333333333333333", "not-an-id"):
    (Path(volume_dir(home, "0123456789abcdef", name)) / "4444444444444444").mkdir(parents=True)
  output = subprocess.run(["sh", "-c", placements_command(home)], capture_output=True, text=True, check=True).stdout
  directories, records, _ = parse_placements(output.splitlines())
  assert (directories, records) == ({"0123456789abcdef": {"3333333333333333"},
                                     "fedcba9876543210": set()}, {"0123456789abcdef": TargetRead("invalid")})


def test_a_worker_without_placements_lists_none(tmp_path):
  output = subprocess.run(["sh", "-c", placements_command(str(tmp_path / "home"))], capture_output=True, text=True, check=True).stdout
  assert parse_placements(output.splitlines()) == ({}, {}, {})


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


def test_a_listing_has_each_compose_file_whole_by_container(tmp_path):
  home, text = str(tmp_path), "services:\n  a: 'b:c'\n--- records\n\nlast"
  for name in ("0123456789abcdef", "2222222222222222", "fedcba9876543210"):
    Path(placement_dir(home, name)).mkdir(parents=True)
    if name != "2222222222222222":
      (Path(placement_dir(home, name)) / "docker-compose.yml").write_text(text)
  output = subprocess.run(["sh", "-c", placements_command(home)], capture_output=True, text=True, check=True).stdout
  assert parse_placements(output.splitlines())[2] == {"0123456789abcdef": text, "fedcba9876543210": text}


def test_a_volume_that_a_deploy_prunes_during_a_listing_is_never_listed_beside_the_new_compose_file(tmp_path):
  home, name = str(tmp_path / "home"), "0123456789abcdef"
  folder, compose = Path(volume_dir(home, name, "3333333333333333")), Path(placement_dir(home, name)) / "docker-compose.yml"
  folder.mkdir(parents=True)
  compose.write_text("old")
  Path(record_path(home, name)).write_text("record\n")
  awk = tmp_path / "bin" / "awk"
  awk.parent.mkdir()
  awk.write_text(f'#!/bin/sh\n/usr/bin/awk "$@"\nrm -rf {folder}\nprintf new > {compose}\n')
  awk.chmod(0o700)
  output = subprocess.run(["sh", "-c", placements_command(home)], capture_output=True, text=True, check=True,
                          env={**os.environ, "PATH": f"{awk.parent}:{os.environ['PATH']}"}).stdout
  directories, _, files = parse_placements(output.splitlines())
  assert (directories, files) == ({name: set()}, {name: "old"})


A, B, C = "0123456789abcdef", "2222222222222222", "fedcba9876543210"


def measured(home, container_ids, **env):
  output = subprocess.run(["sh", "-c", disk_usage_command(home, container_ids)], capture_output=True, text=True, check=True,
                          env={**os.environ, **env}).stdout
  return parse_disk_usage(output.splitlines())


def test_the_disk_use_of_a_container_is_its_whole_folders(tmp_path):
  for name, kib in ((A, 300), (B, 20)):
    folder = Path(volume_dir(str(tmp_path), name, "3333333333333333"))
    folder.mkdir(parents=True)
    (folder / "data").write_bytes(os.urandom(kib * 1024))
  sizes, problems = measured(str(tmp_path), [A, C])
  assert problems == [] and sizes.keys() == {A} and 300 <= sizes[A] < 340
  assert measured(str(tmp_path / "none"), [A]) == ({}, [])


@pytest.mark.parametrize("error, kept", [("No such file or directory", True), ("Permission denied", False)])
def test_only_a_file_that_went_meanwhile_leaves_a_size_whole(tmp_path, error, kept):
  for name in (A, B):
    Path(placement_dir(str(tmp_path), name)).mkdir(parents=True)
  du = tmp_path / "bin" / "du"
  du.parent.mkdir()
  du.write_text(f"""#!/bin/sh
if test "$3" = {A}; then echo "du: cannot access '{A}/x': {error}" >&2; printf '7\\t%s\\n' "$3"; exit 1; fi
printf '8\\t%s\\n' "$3"
""")
  du.chmod(0o700)
  sizes, problems = measured(str(tmp_path), [A, B], PATH=f"{du.parent}:{os.environ['PATH']}")
  assert sizes == ({A: 7, B: 8} if kept else {B: 8})
  assert problems == ([] if kept else [f"du: cannot access '{A}/x': {error}"])


def test_a_measurement_that_could_not_run_says_so(tmp_path):
  Path(placement_dir(str(tmp_path), A)).mkdir(parents=True)
  du = tmp_path / "bin" / "du"
  du.parent.mkdir()
  du.write_text("#!/bin/sh\nexit 137\n")
  du.chmod(0o700)
  assert measured(str(tmp_path), [A], PATH=f"{du.parent}:{os.environ['PATH']}") == ({}, [f"du could not run on {A}"])


def test_an_answer_that_is_not_a_listing_is_refused():
  with pytest.raises(ValueError):
    parse_placements(["0123456789abcdef"])
  with pytest.raises(ValueError):
    parse_placements(["0123456789abcdef", "--- records"])


def test_a_placement_is_under_its_worker_and_workload_and_apart_from_other_placements_builds_and_control():
  first, second = new_id(), new_id()
  assert _scope_conflict(worker_scope("w1"), placement_scope("w1", first))
  assert _scope_conflict(workload_scope("w1"), placement_scope("w1", first))
  assert not any(_scope_conflict(placement_scope("w1", first), other)
                 for other in (placement_scope("w1", second), build_scope("w1"), control_scope("w1"),
                               worker_scope("w2"), workload_scope("w2"), placement_scope("w2", first)))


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


@pytest.mark.parametrize("trouble, removed, ok", [
    (None, "rm -f -v c1 c2", True), ("none there", "", True), ("ps fails", "", False), ("rm fails", "rm -f -v c1 c2", False)])
def test_the_runtimes_of_one_sage_are_removed_and_a_failure_is_one(tmp_path, trouble, removed, ok):
  docker, log = tmp_path / "docker", tmp_path / "removed"
  docker.write_text(f"""#!/bin/sh
if [ "$1" = ps ]; then
  [ "$*" = "ps -aq --filter label={LABEL_INSTANCE}={AUTHORITY.instance_id}" ] || exit 9
  {"exit 1" if trouble == "ps fails" else ":" if trouble == "none there" else "echo c1; echo c2"}
else
  echo "$*" > {log}
  {"exit 1" if trouble == "rm fails" else ":"}
fi
""")
  docker.chmod(0o755)
  result = subprocess.run(["sh", "-c", remove_runtimes_command(AUTHORITY.instance_id)],
                          env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"})
  assert (result.returncode == 0, log.read_text().strip() if log.exists() else "") == (ok, removed)
