import ast
import inspect
import sys
from pathlib import Path
from unittest.mock import MagicMock

from services import manager as package
from services.builds.commands import INTERRUPTED, begin_build
from services.db.models import Build, Task, Worker
from services.manager import Manager

PACKAGE = Path(inspect.getsourcefile(Manager)).parent


def test_the_manager_is_made_of_every_mixin_of_its_package():
  mixins = {node.name for path in PACKAGE.glob("*.py") for node in ast.parse(path.read_text()).body
            if isinstance(node, ast.ClassDef) and node.name.endswith("Mixin")}
  assert mixins - {base.__name__ for base in Manager.__mro__} == set()


def test_the_manager_gives_the_queue_every_owners_facts():
  owners = [name for name in dir(Manager) if name.endswith("_queue_facts")]
  source = inspect.getsource(sys.modules[Manager.__module__])
  assert len(owners) >= 6
  assert [name for name in owners if f"self.{name}()" not in source] == []


def test_the_builds_and_tasks_a_restart_cut_off_are_interrupted_as_the_manager_starts(application, worker, register, monkeypatch):
  Worker.update(builds=True).execute()
  begin_build("t1", application.id, "w1", "main", "h")
  for name in ("Logs", "WorkerReports", "Tailscale", "Settings", "Notifications", "S3", "Certs", "Metrics"):
    register(getattr(package, name), MagicMock())
  monkeypatch.setattr(Manager, "notify_migration", lambda self, boot: None)
  for status in ("queued", "running"):
    Task.create(task_id=status, name="deploy", executor="main", status=status)
  Task.create(task_id="deletion", name="delete_archive", executor="main", status="running",
              params={"s3_path": "sage/a", "storage_id": "sa"}, labels={"Backup of": "data"})
  manager = Manager()
  assert {task.task_id: task.status for task in Task.select()} == {
      "queued": "interrupted", "running": "interrupted", "deletion": "interrupted",
      **{task["task_id"]: "queued" for task in manager.task_snapshot()["queued"]}}
  assert [(task["name"], task["key"]) for task in manager.task_snapshot()["queued"]] == [
      ("delete_archive", ["delete_archive", "sa", "sage/a"])]
  build = Build.get(Build.task_id == "t1")
  assert (build.status, build.reason, build.finished_at is not None) == ("interrupted", INTERRUPTED, True)
