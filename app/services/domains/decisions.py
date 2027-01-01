"""A Domain's apply status, decided from what its owners hold: its desired fingerprints, what the scan found on each
worker it has a file on and in DNS, any per-worker route or DNS write errors for the current expected configuration,
and whether a reconciliation is under way."""
from dataclasses import dataclass
from datetime import datetime

STATUSES = ("syncing", "pending", "synced", "error")
ROUTES = ("unobserved", "present", "absent", "unreachable")


@dataclass(frozen=True)
class RouteObservation:
  """What the scan found of the domain's routing file: present with the fingerprint its header names (None when the
  header is not its own), absent, or not known."""
  kind: str
  fingerprint: str | None = None


@dataclass(frozen=True)
class WorkerRoute:
  """Its file on one worker: the fingerprint it should carry (None while that isn't known), what the scan found,
  whether the worker is ready, and any route write error recorded for `expected`."""
  worker: str
  expected: str | None
  observed: RouteObservation
  ready: bool | None
  error: str | None = None


@dataclass(frozen=True)
class DomainFacts:
  """`fingerprint` is its configuration's; `worker_ready` is its own worker's; `routes` are its files on its own worker
  and each caller's; `dns_conforms` is None when the zone was not compared; `dns_error` is any DNS write error recorded
  for its current DNS configuration; `syncing_since` is when the oldest of its reconciliations queued or running was
  queued, None without one; `available` is its container's `available` and `tunnel_down` whether a public name's tunnel
  is known to be down, which only discovery reads."""
  fingerprint: str
  worker_ready: bool | None
  routes: tuple[WorkerRoute, ...]
  dns_conforms: bool | None
  dns_error: str | None = None
  syncing_since: datetime | None = None
  available: bool | None = None
  tunnel_down: bool = False


@dataclass(frozen=True)
class DomainView:
  status: str
  conforms: bool | None
  reason: str | None = None
  error: str | None = None


def route_conforms(route: WorkerRoute) -> bool | None:
  """Whether `route`'s observed file matches its expected fingerprint; None when unobserved, unreachable or unknown."""
  if route.observed.kind in ("unobserved", "unreachable") or route.expected is None:
    return None
  return route.observed.kind == "present" and route.observed.fingerprint == route.expected


def decide_domain(facts: DomainFacts) -> DomainView:
  """Whether its artifacts conform, and its status: synced when every worker's file and DNS conform; syncing while a
  reconciliation for a non-conforming artifact is under way; error when a route or DNS write failed for the current
  expected configuration; otherwise pending, with why. A file whose expected fingerprint isn't known counts as not
  known, never as drifted. Its files stand whether its container runs or not: Traefik answers for a container that
  doesn't."""
  parts = (*(route_conforms(route) for route in facts.routes), facts.dns_conforms)
  conforms = False if False in parts else None if None in parts else True

  if conforms is True:
    return DomainView("synced", True)
  if facts.syncing_since is not None:
    return DomainView("syncing", conforms)
  route_errors = [route.error for route in facts.routes if route.error is not None]
  if route_errors:
    return DomainView("error", conforms, "route", "; ".join(route_errors))
  if facts.dns_error is not None:
    return DomainView("error", conforms, "dns", facts.dns_error)
  if conforms is False:
    return DomainView("pending", conforms, "drifted")
  if facts.worker_ready is False or any(route.ready is False for route in facts.routes):
    return DomainView("pending", conforms, "worker_not_ready")
  return DomainView("pending", conforms, "not_applied")


def dns_conforms(records: list[dict], wanted: dict[str, str]) -> bool:
  """Whether the Domain's records (those of its comment in the zone) are exactly `wanted`, name to target, as proxied
  CNAME records."""
  return len(records) == len(wanted) and all(
      record["name"] in wanted and record.get("content") == wanted[record["name"]] and record.get("type") == "CNAME"
      and record.get("proxied") is True for record in records)
