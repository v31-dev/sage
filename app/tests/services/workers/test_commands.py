import pytest

from services.builds.commands import begin_build
from services.db.models import Build, Container, Domain, Worker, WorkerEvent
from services.updates import UpdateSource
from services.workers.commands import add_worker, mark_removal, record_machine, remove_worker, update_worker
from utils.errors import Conflict


def stored(hostname):
  return Worker.get_by_id(hostname)


class TestAdd:
  def test_it_keeps_the_subdomain_it_is_given_trimmed(self, db):
    add_worker(" w1 ", " eu1 ")
    assert stored("w1").subdomain == "eu1"

  def test_the_worker_list_is_told(self, db, signals):
    add_worker("w1", "eu1")
    assert signals == [(UpdateSource.WORKER_LIST, None)]

  def test_a_refusal_tells_nothing(self, worker, signals):
    with pytest.raises(Conflict):
      add_worker("w1", "eu1")
    assert signals == []

  def test_a_worker_already_added_is_refused(self, worker):
    with pytest.raises(Conflict, match="Worker w1 is already added."):
      add_worker("w1", "eu1")

  def test_a_subdomain_another_worker_has_is_refused(self, db):
    add_worker("w1", "eu1")
    with pytest.raises(Conflict, match="A worker with subdomain eu1 already exists."):
      add_worker("w2", "eu1")
    assert Worker.select().count() == 1

  def test_a_machine_that_is_a_worker_already_is_refused(self, db):
    add_worker("w1", "eu1", "n1")
    with pytest.raises(Conflict, match="This machine is already worker w1."):
      add_worker("w2", "eu2", "n1")
    add_worker("w2", "eu2")
    add_worker("w3", "eu3")
    with pytest.raises(Conflict, match="This machine is already worker w1."):
      record_machine("w2", "n1")
    assert [(worker.hostname, worker.node_id) for worker in Worker.select().order_by(Worker.hostname)] == [
        ("w1", "n1"), ("w2", None), ("w3", None)]

  def test_a_recorded_machine_is_not_replaced(self, db):
    add_worker("w1", "eu1", "n1")
    record_machine("w1", "n2")
    assert stored("w1").node_id == "n1"

  @pytest.mark.parametrize("hostname, subdomain, message", [
      ("", "eu1", "hostname is required."),
      (None, "eu1", "hostname is required."),
      ("w1", None, "A worker without a subdomain is not allowed."),
      ("w1", "  ", "A worker without a subdomain is not allowed."),
      ("W1", "eu1", "Invalid name"),
      ("w1", "EU1", "lowercase letters, digits and dashes"),
      ("w1", "-eu1", "lowercase letters, digits and dashes"),
  ])
  def test_an_invalid_worker_is_refused_and_not_stored(self, db, hostname, subdomain, message):
    with pytest.raises(ValueError, match=message):
      add_worker(hostname, subdomain)
    assert not Worker.select().exists()


class TestSubdomain:
  @pytest.fixture
  def internal(self, application, worker):
    container = Container.create(application=application, worker=worker)
    return Domain.create(name="shop", type="internal", port=80, container=container, namespace_worker=worker.hostname)

  def test_a_new_subdomain_is_stored_and_tells_the_workers_pages_and_those_of_its_internal_names(self, internal, signals):
    assert update_worker("w1", {"subdomain": " blue "}) == {"subdomain"}
    assert stored("w1").subdomain == "blue"
    assert set(signals) == {(UpdateSource.WORKER_LIST, None), (UpdateSource.WORKER_ENTRY, "w1"), (UpdateSource.DOMAINS, None),
                            (UpdateSource.APPLICATION, "demo/web"), (UpdateSource.WORKER_CONTAINERS, "w1")}

  def test_a_worker_without_domains_tells_its_own_pages(self, db, signals):
    add_worker("w1", "eu1")
    update_worker("w1", {"subdomain": "eu2"})
    assert {(UpdateSource.WORKER_LIST, None), (UpdateSource.WORKER_ENTRY, "w1")} <= set(signals)

  def test_the_same_subdomain_changes_nothing_and_says_nothing(self, db, signals):
    add_worker("w1", "eu1")
    signals.clear()
    assert update_worker("w1", {"subdomain": "eu1"}) == set()
    assert signals == []

  def test_one_another_worker_has_is_refused(self, db, signals):
    add_worker("w1", "eu1")
    add_worker("w2", "eu2")
    signals.clear()
    with pytest.raises(Conflict, match="A worker with subdomain eu1 already exists."):
      update_worker("w2", {"subdomain": "eu1"})
    assert stored("w2").subdomain == "eu2"
    assert signals == []

  @pytest.mark.parametrize("subdomain, error, message", [
      (None, ValueError, "A worker without a subdomain is not allowed."),
      (" ", ValueError, "A worker without a subdomain is not allowed."),
      ("EU", ValueError, "lowercase letters, digits and dashes"),
  ])
  def test_an_invalid_subdomain_is_refused(self, db, subdomain, error, message):
    add_worker("w1", "eu1")
    with pytest.raises(error, match=message):
      update_worker("w1", {"subdomain": subdomain})
    assert stored("w1").subdomain == "eu1"

  def test_a_missing_worker_is_not_found(self, db):
    with pytest.raises(LookupError, match="Worker not found."):
      update_worker("nobody", {"subdomain": "eu1"})


class TestBuilds:
  def test_a_worker_is_added_without_builds(self, db):
    assert add_worker("w1", "eu1").builds is False

  def test_turning_them_on_is_stored_and_tells_the_workers_pages_only(self, db, signals):
    add_worker("w1", "eu1")
    assert update_worker("w1", {"builds": True}) == {"builds"}
    assert stored("w1").builds is True
    assert set(signals) == {(UpdateSource.WORKER_LIST, None), (UpdateSource.WORKER_ENTRY, "w1")}

  def test_turning_them_off_deletes_its_builds_and_tells_the_builds_page_only_when_it_had_some(self, application, signals):
    add_worker("w1", "eu1")
    update_worker("w1", {"builds": True})
    update_worker("w1", {"builds": False})
    assert (UpdateSource.APPLICATION, "demo/web") not in signals
    update_worker("w1", {"builds": True})
    begin_build("b1", application.id, "w1", "", "h")
    signals.clear()
    update_worker("w1", {"builds": False})
    assert not Build.select().exists() and (UpdateSource.APPLICATION, "demo/web") in signals

  def test_the_same_value_changes_nothing_and_says_nothing(self, db, signals):
    add_worker("w1", "eu1")
    signals.clear()
    assert update_worker("w1", {"subdomain": "eu1", "builds": False}) == set()
    assert signals == []

  def test_both_change_in_one_write(self, db):
    add_worker("w1", "eu1")
    assert update_worker("w1", {"subdomain": "eu2", "builds": True}) == {"subdomain", "builds"}
    assert (stored("w1").subdomain, stored("w1").builds) == ("eu2", True)

  @pytest.mark.parametrize("fields, message", [
      ({"builds": "yes"}, "Builds are either on or off."),
      ({"builds": 1}, "Builds are either on or off."),
      ({"builds": None}, "Builds are either on or off."),
      ({"builds": True, "subdomain": ""}, "A worker without a subdomain is not allowed."),
      ({"builds": True, "removing": False}, "Unknown fields: removing."),
  ])
  def test_an_invalid_change_is_refused_whole(self, db, fields, message):
    add_worker("w1", "eu1")
    with pytest.raises(ValueError, match=message):
      update_worker("w1", fields)
    assert (stored("w1").subdomain, stored("w1").builds) == ("eu1", False)

  def test_a_worker_being_removed_cant_be_changed(self, db):
    add_worker("w1", "eu1")
    mark_removal("w1")
    with pytest.raises(Conflict, match="A worker being removed can't be changed."):
      update_worker("w1", {"builds": True})
    assert stored("w1").builds is False


class TestRemove:
  def test_a_worker_with_nothing_on_it_is_removed_and_its_events_keep_its_name(self, worker):
    WorkerEvent.create(worker=worker, subject_id="w1", action="add", transition="succeeded")

    remove_worker("w1")

    assert not Worker.select().exists()
    assert (WorkerEvent.get().worker_id, WorkerEvent.get().subject_id) == (None, "w1")

  def test_removing_a_worker_deletes_its_builds_and_tells_affected_applications_only_when_it_had_some(
          self, application, signals):
    add_worker("w1", "eu1")
    signals.clear()
    remove_worker("w1")
    assert signals == []
    add_worker("w1", "eu1")
    update_worker("w1", {"builds": True})
    begin_build("b1", application.id, "w1", "", "h")
    signals.clear()
    remove_worker("w1")
    assert not Build.select().exists() and signals == [(UpdateSource.APPLICATION, "demo/web")]

  def test_a_worker_with_containers_is_refused_and_left_unmarked(self, application, worker):
    Container.create(application=application, worker=worker)
    with pytest.raises(Conflict, match="A worker with containers can't be removed."):
      mark_removal("w1")
    assert not Worker.get_by_id("w1").removing

  @pytest.mark.parametrize("command", [mark_removal, remove_worker], ids=["marked", "deleted"])
  def test_a_missing_worker_is_not_found(self, db, command):
    with pytest.raises(LookupError, match="Worker not found."):
      command("nobody")
