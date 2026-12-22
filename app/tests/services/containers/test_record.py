import json
import subprocess
from dataclasses import replace
from datetime import datetime

import pytest

from services.containers.placement import placement_dir, records_command
from services.containers.record import (Applied, Authority, Baseline, Operation, Recovery, Settled, TargetRead, TargetRecord, decode_record,
                                        encode_record, parse_record_listing)

AT = datetime(2026, 1, 2, 3, 4, 5, 678901)
HASH = "a" * 64
AUTHORITY = Authority("0123456789abcdef", "1111111111111111", "2222222222222222")
FULL = TargetRecord(
    AUTHORITY,
    Applied("d1", HASH, AT),
    Settled("d1", "running", "succeeded", AT, None, "boot-1"),
    Operation("b1", "backup_preserve", "recovering", AT, None, None,
              Baseline("d1", "running", "d1", ("dockerid1", "dockerid2")), "interrupted", "manager restarted",
              Recovery("unresolved", "old work still settling"), "task1"),
)


def mutated(change, record=FULL) -> str:
  """The record's JSON with `change` applied to it."""
  value = json.loads(encode_record(record))
  change(value)
  return json.dumps(value)


def test_a_record_survives_its_encoding_on_one_line_with_its_format_version():
  text = encode_record(FULL)
  assert "\n" not in text
  assert json.loads(text)["format_version"] == 1
  assert decode_record(text) == FULL


@pytest.mark.parametrize("record", [
    TargetRecord(AUTHORITY),
    TargetRecord(AUTHORITY, operation=Operation("d2", "deploy", "executing", AT, input_hash=HASH, task_ref="t1")),
    TargetRecord(AUTHORITY, operation=Operation("d2", "deploy", "executing", AT, input_hash=HASH,
                                                details={"image": "nginx@sha256:" + "ab" * 32, "version": "latest (abababababab)"})),
    TargetRecord(AUTHORITY, operation=Operation("d2", "deploy", "executing", AT, input_hash=HASH,
                                                details={"image": "nginx@sha256:" + "ab" * 32, "version": "latest (abababababab)",
                                                         "emergency_mode": True})),
    TargetRecord(AUTHORITY, Applied("d2", HASH, AT), Settled("d2", "running", "succeeded", AT),
                 Operation("d2", "deploy", "settled", AT, AT, HASH, outcome="succeeded", verified_on_worker_at=AT)),
    TargetRecord(AUTHORITY, settled=Settled("d3", "stopped", "failed", AT, "pull: timeout"),
                 operation=Operation("d3", "deploy", "recovering", AT, input_hash=HASH, outcome="failed", reason="pull: timeout",
                                     recovery=Recovery("verified"))),
    TargetRecord(AUTHORITY, operation=Operation("s1", "stop", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)),
    TargetRecord(AUTHORITY, Applied("d4", HASH, AT, emergency_mode=True), Settled("d4", "running", "succeeded", AT, boot_id="boot-1")),
    TargetRecord(AUTHORITY, Applied("d5", HASH, AT, image="nginx@sha256:" + "ab" * 32), Settled("d5", "running", "succeeded", AT)),
    TargetRecord(AUTHORITY, Applied("d4", HASH, AT), Settled("r1", "running", "succeeded", AT, boot_id="boot-2"),
                 Operation("r1", "reboot_start", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)),
    TargetRecord(AUTHORITY, Applied("d4", HASH, AT), Settled("d4", "running", "succeeded", AT, boot_id="boot-1"),
                 Operation("l1", "restore_live", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)),
    TargetRecord(AUTHORITY, Applied("d2", HASH, AT), Settled("d2", "running", "succeeded", AT), completed_deploy="q1"),
    TargetRecord(AUTHORITY, settled=Settled("s1", "stopped", "succeeded", AT), restore_incident="r1",
                 operation=Operation("s1", "stop", "settled", AT, AT, outcome="succeeded", verified_on_worker_at=AT)),
], ids=["new", "a deploy running", "a deploy with its details", "a deploy in emergency mode with its details", "a deploy committed",
        "a failed deploy recovered", "a stop", "in emergency mode", "with its image", "a reboot start", "a live restore", "a completed deploy",
        "a stop after an incomplete restore"])
def test_each_shape_of_record_survives_its_encoding(record):
  assert decode_record(encode_record(record)) == record


def test_an_older_records_effect_bound_is_read_past_and_not_written_again():
  record = decode_record(mutated(put(930, "operation", "effect_bound_seconds")))
  assert record == FULL and "effect_bound_seconds" not in json.loads(encode_record(record))["operation"]


def test_a_record_from_before_emergency_mode_reads_as_not_in_it():
  value = json.loads(encode_record(FULL))
  del value["applied"]["emergency_mode"]
  assert decode_record(json.dumps(value)) == FULL


def test_a_record_from_before_images_were_recorded_reads_with_none():
  value = json.loads(encode_record(FULL))
  del value["applied"]["image"]
  assert decode_record(json.dumps(value)).applied.image is None


def test_a_record_from_before_operations_kept_details_reads_with_none():
  value = json.loads(encode_record(FULL))
  del value["operation"]["details"]
  assert decode_record(json.dumps(value)) == FULL


def from_before_incidents(record) -> TargetRecord:
  """The record as read when the Sage that wrote it kept no restore incident."""
  return decode_record(mutated(drop("restore_incident"), record))


RESTORE_RUNS = Operation("r1", "restore_live", "executing", AT)
RESTORE_FAILED = Operation("r1", "restore_stopped", "settled", AT, AT, outcome="failed", reason="disk full", verified_on_worker_at=AT)
STOP_RUNS = Operation("s1", "stop", "executing", AT)
INHERITED = "its restore was interrupted"


@pytest.mark.parametrize("settled, operation, incident", [
    (None, RESTORE_RUNS, "r1"),
    (Settled("r1", "stopped", "failed", AT, "disk full"), RESTORE_FAILED, "r1"),
    (None, replace(RESTORE_FAILED, outcome="interrupted"), "r1"),
    (Settled("s0", "stopped", "succeeded", AT), replace(RESTORE_FAILED, outcome="succeeded", reason=None), None),
    (Settled("d0", "running", "succeeded", AT), replace(STOP_RUNS, reason=INHERITED), "s1"),
    (Settled("s1", "stopped", "failed", AT, INHERITED), replace(RESTORE_FAILED, id="s1", contract="stop", reason=INHERITED), "s1"),
    (Settled("s1", "stopped", "failed", AT, INHERITED), replace(STOP_RUNS, id="s2"), "s1"),
    (Settled("s1", "stopped", "failed", AT, "down failed"), STOP_RUNS, None),
    (Settled("s1", "stopped", "succeeded", AT), STOP_RUNS, None),
], ids=["a restore running", "a restore failed", "a restore recovered", "a restore done", "a stop taking a restore over",
        "that stop settled", "another stop after it", "a stop after another failure", "a stop"])
def test_an_older_record_reads_with_the_restore_incident_it_shows(settled, operation, incident):
  record = from_before_incidents(TargetRecord(AUTHORITY, settled=settled, operation=operation))
  assert record.restore_incident == incident
  assert decode_record(encode_record(record)) == record


def test_a_record_without_a_completed_deploy_reads_with_none():
  value = json.loads(encode_record(replace(FULL, completed_deploy="q1")))
  del value["completed_deploy"]
  assert decode_record(json.dumps(value)) == FULL


def test_a_record_without_a_boot_id_reads_with_none():
  value = json.loads(encode_record(FULL))
  del value["settled"]["boot_id"]
  assert decode_record(json.dumps(value)) == replace(FULL, settled=replace(FULL.settled, boot_id=None))


def drop(*path):
  def change(value):
    for key in path[:-1]:
      value = value[key]
    del value[path[-1]]
  return change


def put(value_at, *path):
  def change(value):
    for key in path[:-1]:
      value = value[key]
    value[path[-1]] = value_at
  return change


@pytest.mark.parametrize("text", [
    "not json",
    "[]",
    mutated(put(1, "extra")),
    mutated(drop("settled")),
    mutated(put(2, "format_version")),
    mutated(put(True, "format_version")),
    mutated(put("container1", "authority", "container_id")),
    mutated(put("abc", "applied", "config_hash")),
    mutated(put("paused", "settled", "runtime_goal")),
    mutated(put("2026-01-01T12:00:00+00:00", "applied", "committed_at")),
    mutated(put("yesterday", "settled", "committed_at")),
    mutated(put("settled", "operation", "phase")),
    mutated(put(None, "operation", "outcome")),
    mutated(put("succeeded", "operation", "outcome")),
    mutated(put("deploy", "operation", "contract")),
    mutated(put(None, "operation", "baseline")),
    mutated(put(HASH, "operation", "input_hash")),
    mutated(put("d1", "operation", "baseline", "docker_ids")),
    mutated(put("x", "operation", "baseline", "extra")),
    mutated(put("abandoned", "operation", "recovery", "result")),
    mutated(put("", "operation", "id")),
    mutated(put("yes", "applied", "emergency_mode")),
    mutated(put("", "applied", "image")),
    mutated(put("", "settled", "boot_id")),
    mutated(put(123, "settled", "boot_id")),
    mutated(put("stopped", "settled", "runtime_goal")),
    mutated(put("", "restore_incident")),
    mutated(put(["image"], "operation", "details")),
    mutated(put({"image": 1}, "operation", "details")),
    mutated(put({"image": ""}, "operation", "details")),
], ids=["not JSON", "not an object", "an unknown field", "a missing field", "another format version", "a boolean version",
        "an authority that is not an id", "a fingerprint that is not one", "an unknown goal", "an aware time", "not a time",
        "settled without a finish", "recovering without an outcome",
        "recovering after success", "a deploy without a fingerprint", "an automatic backup without a baseline",
        "a fingerprint outside a deploy", "docker ids that are not a list", "an unknown baseline field", "an unknown recovery",
        "an empty id", "an emergency mode that is not a boolean", "an empty image", "an empty boot id", "a non-string boot id",
        "a boot id on a stopped outcome", "an empty restore incident", "details that are not an object", "a detail neither text nor a boolean", "an empty detail"])
def test_anything_else_is_refused(text):
  with pytest.raises(ValueError):
    decode_record(text)


SETTLED_STOP = TargetRecord(AUTHORITY, operation=Operation("s1", "stop", "settled", AT, AT, outcome="succeeded",
                                                           verified_on_worker_at=AT))


@pytest.mark.parametrize("field, value, message", [
    ("finished_at", None, "A settled operation has an outcome, a finish and a verification."),
    ("verified_on_worker_at", None, "A settled operation has an outcome, a finish and a verification."),
    ("outcome", None, "A settled operation has an outcome, a finish and a verification."),
], ids=["no finish", "no verification", "no outcome"])
def test_a_settled_operation_has_its_outcome_finish_and_verification(field, value, message):
  with pytest.raises(ValueError, match=message):
    decode_record(mutated(put(value, "operation", field), SETTLED_STOP))


@pytest.mark.parametrize("phase, field, value, message", [
    ("executing", "verified_on_worker_at", AT.isoformat(), "Only a settled operation has a finish and a verification."),
    ("executing", "finished_at", AT.isoformat(), "Only a settled operation has a finish and a verification."),
    ("recovering", "verified_on_worker_at", AT.isoformat(), "Only a settled operation has a finish and a verification."),
    ("executing", "outcome", "failed", "An executing operation has no outcome yet."),
])
def test_an_unsettled_operation_has_no_finish_verification_or_early_outcome(phase, field, value, message):
  def change(record):
    operation = record["operation"]
    operation.update(phase=phase, outcome="interrupted" if phase == "recovering" else None, finished_at=None,
                     verified_on_worker_at=None)
    operation[field] = value
  with pytest.raises(ValueError, match=message):
    decode_record(mutated(change, SETTLED_STOP))


def listing_line(container_id: str, content: str) -> str:
  return f"/opt/sage/containers/{container_id}/record.json:{content}"


def test_a_listing_reads_each_record_by_its_container_and_refuses_what_is_not_one_of_its_own():
  of = {container_id: TargetRecord(replace(AUTHORITY, container_id=container_id))
        for container_id in ("3333333333333333", "5555555555555555")}
  lines = [
      listing_line("2222222222222222", encode_record(FULL)),
      listing_line("3333333333333333", "{broken"),
      listing_line("4444444444444444", encode_record(of["3333333333333333"])),
      listing_line("5555555555555555", encode_record(of["5555555555555555"])),
      listing_line("5555555555555555", encode_record(of["5555555555555555"])),
      "/opt/sage/containers/not-an-id/record.json:{}",
      "grep: /opt/sage/containers/*/record.json: No such file or directory",
  ]

  assert parse_record_listing(lines) == {
      "2222222222222222": TargetRead("present", FULL),
      "3333333333333333": TargetRead("invalid"),
      "4444444444444444": TargetRead("invalid"),
      "5555555555555555": TargetRead("invalid"),
  }


def test_the_listing_command_reads_the_records_of_a_real_placements_directory(tmp_path):
  home = str(tmp_path)
  for record in (FULL, TargetRecord(Authority("0123456789abcdef", "1111111111111111", "3333333333333333"))):
    directory = tmp_path / placement_dir(home, record.authority.container_id).removeprefix(home + "/")
    directory.mkdir(parents=True)
    (directory / "record.json").write_text(encode_record(record))
  (tmp_path / "containers" / "4444444444444444").mkdir()

  output = subprocess.run(["sh", "-c", records_command(home)], capture_output=True, text=True, check=True).stdout

  reads = parse_record_listing(output.splitlines())
  assert reads.keys() == {"2222222222222222", "3333333333333333"}
  assert reads["2222222222222222"] == TargetRead("present", FULL)


def test_the_listing_command_lists_nothing_when_there_are_no_placements(tmp_path):
  result = subprocess.run(["sh", "-c", records_command(str(tmp_path))], capture_output=True, text=True)
  assert (result.returncode, result.stdout) == (0, "")


def test_the_single_record_command_reads_present_missing_empty_and_fails_on_unreadable(tmp_path):
  home = str(tmp_path)
  present = "2222222222222222"
  empty = "3333333333333333"
  unreadable = "4444444444444444"
  for cid, content in ((present, encode_record(FULL)), (empty, ""), (unreadable, encode_record(FULL))):
    directory = tmp_path / placement_dir(home, cid).removeprefix(home + "/")
    directory.mkdir(parents=True)
    (directory / "record.json").write_text(content)

  out = subprocess.run(["sh", "-c", records_command(home, present)], capture_output=True, text=True, check=True).stdout
  assert parse_record_listing(out.splitlines()) == {present: TargetRead("present", FULL)}

  out_empty = subprocess.run(["sh", "-c", records_command(home, empty)], capture_output=True, text=True, check=True).stdout
  assert parse_record_listing(out_empty.splitlines()) == {empty: TargetRead("invalid")}

  missing = subprocess.run(["sh", "-c", records_command(home, "5555555555555555")], capture_output=True, text=True)
  assert (missing.returncode, missing.stdout) == (0, "")

  locked = tmp_path / placement_dir(home, unreadable).removeprefix(home + "/") / "record.json"
  locked.chmod(0o000)
  try:
    failed_single = subprocess.run(["sh", "-c", records_command(home, unreadable)], capture_output=True, text=True)
    failed_all = subprocess.run(["sh", "-c", records_command(home)], capture_output=True, text=True)
  finally:
    locked.chmod(0o600)
  assert failed_single.returncode != 0
  assert failed_all.returncode != 0
