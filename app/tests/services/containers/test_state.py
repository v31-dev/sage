from datetime import datetime

from services.containers.decisions import ContainerView, Runtime, RuntimeReading
from services.containers.placement import placement_scope, shell_command
from services.containers.record import Applied, Authority, Settled, TargetRead, TargetRecord
from services.containers.state import ContainerState, container_payload
from services.db.models import Container

AT = datetime(2026, 1, 1, 9)


def state(container, headline="active", live=None):
  authority = Authority("aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb", container.id)
  record = TargetRecord(authority, Applied("d1", "h1", AT, "nginx"), Settled("d1", "running", "succeeded", AT))
  return ContainerState(ContainerView(headline, "current"), TargetRead("present", record),
                        Runtime("known", RuntimeReading("running", "d1", health="healthy")), live, False)


def test_a_container_is_its_placement_and_its_decided_state_with_what_it_was_decided_from(application, worker):
  container = Container.create(application=application, worker=worker)
  payload = container_payload(container, state(container, "deploying", live="deploy"), [{"id": "domain"}])
  assert (payload["id"], payload["worker"], payload["application"]) == (
      container.id, {"hostname": "w1", "subdomain": "red"},
      {"name": "web", "label": "Web", "project": {"name": "demo", "label": "Demo"}})
  assert payload["view"] == {"headline": "deploying", "config": "current", "reason": None, "detail": None}
  assert (payload["live"], payload["available"], payload["domains"]) == ("deploy", False, [{"id": "domain"}])
  assert payload["scope"] == placement_scope("w1", container.id)
  assert payload["shell_command"] == shell_command("w1", container.id)
  assert payload["target"]["kind"] == "present"
  assert payload["target"]["record"]["applied"] == {"deployment_id": "d1", "config_hash": "h1", "committed_at": AT,
                                                    "emergency_mode": False, "image": "nginx", "build": None}
  assert payload["runtime"]["knowledge"] == "known"
  assert (payload["runtime"]["reading"]["state"], payload["runtime"]["reading"]["health"]) == ("running", "healthy")
  assert "events" not in payload
