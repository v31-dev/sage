from services.builds.commands import CANCELLED, INTERRUPTED, begin_build, forget_builds, forget_digests, interrupt_builds, resolve_build, settle_build
from services.db.models import Application, Build, Worker
from services.updates import UpdateSource


def row(task_id):
  return Build.get_or_none(Build.task_id == task_id)


def test_a_build_starts_running_on_a_worker_that_runs_builds(application, worker):
  Worker.update(builds=True).execute()
  assert begin_build("t1", application.id, "w1", "main", "h" * 64) is None
  build = row("t1")
  assert (build.application_id, build.worker_id, build.ref, build.status, build.sha, build.digest) == (
      application.id, "w1", "main", "running", None, None)


def test_a_build_of_an_application_gone_or_on_a_worker_without_builds_is_not_recorded(application, worker):
  assert begin_build("t1", application.id, "w1", "", "h") == "worker"
  Worker.update(builds=True, removing=True).execute()
  assert begin_build("t1", application.id, "w1", "", "h") == "worker"
  Worker.update(removing=False).execute()
  assert begin_build("t1", application.id + 1, "w1", "", "h") == "application"
  assert Build.select().count() == 0


def test_a_build_ends_once_by_its_task_id_and_a_row_gone_is_left_gone(application, worker):
  Worker.update(builds=True).execute()
  begin_build("t1", application.id, "w1", "", "h")
  resolve_build("t1", "a" * 40)
  settle_build("t1", "cancelled", CANCELLED)
  settle_build("t1", "succeeded", digest="sha256:x")
  assert (row("t1").sha, row("t1").status, row("t1").reason, row("t1").digest) == ("a" * 40, "cancelled", CANCELLED, None)
  assert row("t1").finished_at is not None
  settle_build("gone", "failed", "x")
  assert Build.select().count() == 1


def test_the_builds_a_restart_cut_off_are_interrupted_and_the_others_kept(application, worker):
  Worker.update(builds=True).execute()
  for task_id in ("t1", "t2", "t3"):
    begin_build(task_id, application.id, "w1", "", "h")
  settle_build("t2", "succeeded", digest="sha256:x")
  assert interrupt_builds() == 2
  assert [(build.task_id, build.status, build.reason) for build in Build.select().order_by(Build.task_id)] == [
      ("t1", "interrupted", INTERRUPTED), ("t2", "succeeded", None), ("t3", "interrupted", INTERRUPTED)]


def test_discovery_forgets_only_the_workers_succeeded_builds_it_names(application, worker):
  Worker.create(hostname="w2", subdomain="blue", builds=True)
  Worker.update(builds=True).execute()
  for task_id, hostname in (("t1", "w1"), ("t2", "w1"), ("t3", "w2"), ("t4", "w1")):
    begin_build(task_id, application.id, hostname, "", "h")
  for task_id in ("t1", "t2", "t3"):
    settle_build(task_id, "succeeded", digest="sha256:x")
  assert forget_builds("w1", {"t1", "t3", "t4"}) == 1
  assert forget_builds("w1", set()) == 0
  assert sorted(build.task_id for build in Build.select()) == ["t2", "t3", "t4"]


def test_builds_go_with_their_application_and_their_worker(application, worker):
  Worker.update(builds=True).execute()
  begin_build("t1", application.id, "w1", "", "h")
  Worker.delete().where(Worker.hostname == "w1").execute()
  assert Build.select().count() == 0
  Worker.create(hostname="w1", subdomain="red", builds=True)
  begin_build("t2", application.id, "w1", "", "h")
  Application.delete().where(Application.id == application.id).execute()
  assert Build.select().count() == 0


def test_each_write_of_a_row_tells_the_builds_and_worker_pages_and_a_write_that_changes_none_says_nothing(application, worker, signals):
  Worker.update(builds=True).execute()
  builds = (UpdateSource.APPLICATION, "demo/web")
  worker_entry = (UpdateSource.WORKER_ENTRY, "w1")
  assert begin_build("t1", application.id + 1, "w1", "", "h") == "application" and signals == []
  begin_build("t1", application.id, "w1", "", "h")
  resolve_build("t1", "a" * 40)
  settle_build("t1", "succeeded", digest="sha256:x")
  assert signals == [builds, worker_entry] * 3
  signals.clear()
  resolve_build("t1", "b" * 40)
  settle_build("t1", "failed", "x")
  assert interrupt_builds() == 0 and forget_builds("w1", {"gone"}) == 0 and signals == []
  begin_build("t2", application.id, "w1", "", "h")
  assert interrupt_builds() == 1 and forget_builds("w1", {"t1"}) == 1 and signals == [builds, worker_entry] * 3


def test_the_cleanup_forgets_the_workers_builds_of_the_digests_it_deleted(application, worker):
  Worker.create(hostname="w2", subdomain="blue", builds=True)
  Worker.update(builds=True).execute()
  for task_id, hostname, digest in (("t1", "w1", "sha256:a"), ("t2", "w1", "sha256:a"), ("t3", "w1", "sha256:b"),
                                    ("t4", "w2", "sha256:a")):
    begin_build(task_id, application.id, hostname, "", "h")
    settle_build(task_id, "succeeded", digest=digest)
  assert forget_digests("w1", {"sha256:a"}) == 2
  assert forget_digests("w1", set()) == 0
  assert sorted(build.task_id for build in Build.select()) == ["t3", "t4"]
