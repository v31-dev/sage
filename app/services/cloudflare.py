import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

import config
from services.base import Base
from services.tailscale import Tailscale
from services.updates import Fact, UpdateSource
from utils.common import dict_to_obj, get_env, utcnow
from utils.errors import Conflict
from utils.retry import is_transient, retry

logger = logging.getLogger(__name__)


def cloudflare_scope() -> str:
  """The queue's scope for global Cloudflare operations (`connect_cloudflare` and `reconcile_dns`)."""
  return "cloudflare"


def dns_record_matches(record: dict, desired: dict) -> bool:
  return all(record.get(key) == value for key, value in desired.items())


def blocking_records(zone: list[dict], name: str, type: str | None, comment: str) -> list[dict]:
  """The records at `name` without that comment beside which Cloudflare refuses a record of `type`: a CNAME stands
  alone among A, AAAA and CNAME records, while A and AAAA records share a name."""
  blocked = ("A", "AAAA", "CNAME") if type == "CNAME" else ("CNAME",) if type in ("A", "AAAA") else ()
  return [record for record in zone
          if record["name"] == name and record.get("type") in blocked and record.get("comment") != comment]


WORKER_RECORDS = "sage-worker-"


def taken_over(zone: list[dict], names: dict[str, str]) -> list[dict]:
  """The workers' records in the zone at a name that is another worker's now, given each worker name's comment
  (`Cloudflare.worker_records`): one stays when a worker that can't be set up gave its subdomain to another."""
  return [record for record in zone if (record.get("comment") or "").startswith(WORKER_RECORDS)
          and names.get(record["name"], record["comment"]) != record["comment"]]


class CloudflareError(Exception):
  """The Cloudflare API refused a request; carries the API's own error messages."""

  def __init__(self, status_code: int, reasons: str, retry_after: str | None = None):
    self.status_code = status_code
    self.transient = status_code >= 500 or status_code == 429
    self.retry_after_seconds = None
    if retry_after:
      retry_after = retry_after.strip()
      try:
        if retry_after.isascii() and retry_after.isdecimal():
          self.retry_after_seconds = int(retry_after)
        else:
          retry_at = parsedate_to_datetime(retry_after)
          if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
          self.retry_after_seconds = max(0, (retry_at.astimezone(timezone.utc).replace(tzinfo=None) - utcnow()).total_seconds())
      except (ValueError, TypeError, OverflowError):
        pass
    super().__init__(f"Cloudflare answered HTTP {status_code}" + (f": {reasons}" if reasons else "")
                     + (f" (retry after {self.retry_after_seconds}s)" if self.retry_after_seconds is not None else ""))


class Cloudflare(Base):
  """Cloudflare is part of the platform: its token and domain are required env vars, so
  changing them is a restart. Calls the REST API directly over httpx."""

  def __init__(self):
    super().__init__()
    self.config = {
        "api_token": get_env("CLOUDFLARE_API_TOKEN"),
        "domain": get_env("DOMAIN"),
    }
    self.domain = self.config["domain"]
    # The manager's only address; its DNS-only record points at the tailnet IP.
    self.manager_hostname = f"{get_env('TS_NAME')}.core.{self.domain}"
    self.http = httpx.Client(base_url=config.CLOUDFLARE_API_URL, timeout=15)
    self._zone_id = None
    # The account holding the zone, found with it.
    self._account_id = None
    self._tunnel_id = None
    # How `connect` last failed, as a settings section's state and message; read only while not connected.
    self._failure: tuple[str, str] | None = None
    self.changed = Fact(self.connection, UpdateSource.CLOUDFLARE)
    self.tunnel_name = f"sage-{self.domain}"
    # Each tunnel's health (healthy, degraded, down or inactive) by name, the platform's and the workers', as
    # `tunnels` last listed them, and when.
    self.tunnel_health: dict[str, str] = {}
    self.tunnels_listed_at: datetime | None = None

  @property
  def tunnel_status(self) -> str | None:
    """The platform tunnel's health as known now (`tunnel`)."""
    return self.tunnel(self.tunnel_name)

  def tunnel(self, name: str) -> str | None:
    """The tunnel's health as known now (`tunnel_statuses`); None when it is not known."""
    return self.tunnel_statuses().get(name)

  def tunnel_statuses(self) -> dict[str, str]:
    """Each tunnel's health as last listed, by name; none when they have not been listed within
    TUNNEL_LISTING_STALE_SECONDS."""
    with self.lock:
      if self.tunnels_listed_at is None or (utcnow() - self.tunnels_listed_at).total_seconds() > config.TUNNEL_LISTING_STALE_SECONDS:
        return {}
      return dict(self.tunnel_health)

  def tunnel_down(self, name: str) -> bool:
    """Whether the tunnel carried nothing (down, inactive: never connected, or not there) when the tunnels were last
    listed, however long ago: a listing that fails says nothing new of it. False until they have been listed."""
    with self.lock:
      return self.tunnels_listed_at is not None and self.tunnel_health.get(name, "down") in ("down", "inactive")

  def is_manager_hostname(self, hostname: str | None) -> bool:
    return (hostname or "").lower() == self.manager_hostname.lower()

  def request(self, method: str, path: str, token: str | None = None, delays: tuple[float, ...] | None = None,
              **kwargs) -> dict:
    """One API call; returns the response body. Retries network errors, rate limits and
    server errors after `delays` (CLOUDFLARE_RETRY_DELAYS when not given); raises CloudflareError when the API refuses
    the request. `timeout` among the keyword arguments replaces the client's own."""
    headers = {"Authorization": f"Bearer {token or self.config['api_token']}"}

    def attempt():
      response = self.http.request(method, path, headers=headers, **kwargs)
      if response.is_success:
        return response.json()
      try:
        errors = response.json().get("errors") or []
      except ValueError:
        errors = []
      raise CloudflareError(response.status_code, "; ".join(e.get("message", "") for e in errors), response.headers.get("Retry-After"))

    return retry(attempt, delays=config.CLOUDFLARE_RETRY_DELAYS if delays is None else delays)

  def list_all(self, path: str, per_page: int = 100, timeout=httpx.USE_CLIENT_DEFAULT,
               delays: tuple[float, ...] | None = None, **params) -> list[dict]:
    """Every item of a paginated list."""
    items, page = [], 1
    while True:
      body = self.request("GET", path, params={**params, "page": page, "per_page": per_page}, timeout=timeout,
                          delays=delays)
      items.extend(body["result"])
      if page >= (body.get("result_info") or {}).get("total_pages", 1):
        return items
      page += 1

  def find_zone(self, domain: str, token: str | None = None, **options) -> dict:
    """The active zone of `domain` that the token can see. A domain added to several accounts
    is active in only one of them. Raises with the reason when there is no such zone, or more
    than one."""
    zones = self.request("GET", "/zones", token=token, params={"name": domain, "status": "active"}, **options)["result"]
    if not zones:
      raise ValueError(
          f"No active zone for {domain} is visible to this API token. Check that the domain's "
          "nameservers are Cloudflare's.")
    if len(zones) > 1:
      raise ValueError(f"This API token sees {len(zones)} active zones for {domain}; it must see only one.")
    if not (zones[0].get("account") or {}).get("id"):
      raise ValueError(f"Cloudflare did not say which account holds the zone for {domain}.")
    return zones[0]

  def get_zone_id(self) -> str:
    return self._found(self._zone_id, True)

  def get_account_id(self, required: bool = True) -> str | None:
    """The account holding the zone; without `required`, None while not found."""
    return self._found(self._account_id, required)

  def get_tunnel_id(self, required: bool = True) -> str | None:
    """The platform's tunnel; without `required`, None while not found."""
    return self._found(self._tunnel_id, required)

  def _found(self, id: str | None, required: bool) -> str | None:
    """`id`, one that `connect` finds; raises while it has not found it if `required`."""
    if id is None and required:
      raise RuntimeError("Cloudflare is not connected yet.")
    return id

  def connection(self) -> dict | None:
    """Why Cloudflare is not connected, as a settings section's `state` (retrying or error) and `message`; None once
    the zone, its account and the platform's tunnel are found."""
    if None not in (self._zone_id, self._account_id, self._tunnel_id):
      return None
    state, reason = self._failure or ("retrying", "not tried yet")
    return {"state": state, "message": f"Not connected to Cloudflare: {reason}"}

  def connect(self) -> bool:
    """Fills in what is missing and corrects what drifted, writing only on drift: the zone and its account, found once
    (the token and the domain can't change while Sage runs), the platform's tunnel with its ingress, and the manager's
    DNS record. Each id is kept once found, so after a failure the next run does only the rest. Whether an id that
    other work reads changed."""
    try:
      found = False
      if self._zone_id is None:
        if self.request("GET", "/user/tokens/verify")["result"]["status"] != "active":
          raise ValueError("The Cloudflare API token is not active.")
        zone = self.find_zone(self.domain)
        self._account_id, self._zone_id = zone["account"]["id"], zone["id"]
        found = True
      # The platform's tunnel, which no worker's removal deletes.
      tunnel_id = self.create_tunnel(self.tunnel_name)
      if tunnel_id != self._tunnel_id:
        self._tunnel_id, found = tunnel_id, True
      self.create_dns_record(name=self.manager_hostname, content=Tailscale().ip(), comment="sage-manager", type="A")
    except Exception as error:
      self._failure = ("retrying" if is_transient(error) else "error", str(error) or type(error).__name__)
      raise
    finally:
      self.changed.check()
    if found:
      logger.info(f"Cloudflare connected for domain: {self.domain} with zone ID: {self._zone_id}, tunnel ID: {self._tunnel_id}")
    return found

  def check_config(self, values: dict) -> str:
    """Check a Cloudflare config against the API; raises with the reason. Every field is
    mandatory. The id of the account holding the zone."""
    missing = [field for field in ("api_token", "domain") if not values.get(field)]
    if missing:
      raise ValueError(f"Missing values for: {', '.join(missing)}.")

    token, options = values["api_token"], {"timeout": config.SETTINGS_TEST_TIMEOUT_SECONDS,
                                           "delays": config.SETTINGS_TEST_RETRY_DELAYS}
    if self.request("GET", "/user/tokens/verify", token=token, **options)["result"]["status"] != "active":
      raise ValueError("The API token is not active.")
    zone = self.find_zone(values["domain"], token, **options)
    # Tunnel access for the zone's account
    self.request("GET", f"/accounts/{zone['account']['id']}/cfd_tunnel", token=token, params={"per_page": 1}, **options)
    return zone["account"]["id"]

  def get_dns_records(self, name: str | None = None) -> list[dict]:
    """The zone's records at `name`, or all of them in one call (a page can hold 5,000,000)."""
    if name is None:
      return self.list_all(f"/zones/{self.get_zone_id()}/dns_records", per_page=5000)
    return [record for record in self.list_all(f"/zones/{self.get_zone_id()}/dns_records", name=name)
            if record["name"] == name]

  def sync_dns_records(self, records: dict[str, dict[str, str]], zone: list[dict] | None = None, **fields):
    """Make the zone's records with each comment exactly its set in `records` (comment to name to content), each with
    `fields` (type, proxied), from one list of the zone (`zone`, when it was listed already): those at another name
    are deleted, the others created or corrected. A record of another comment that Cloudflare would not keep beside one
    of them (`blocking_records`) refuses the whole sync with `Conflict` before any change."""
    if zone is None:
      zone = self.get_dns_records()
    for comment, wanted in records.items():
      for name in wanted:
        if blocked := blocking_records(zone, name, fields.get("type"), comment):
          described = " and ".join(
              f"{'an' if record['type'][0] == 'A' else 'a'} {record['type']} record "
              + (f"(comment \"{record['comment']}\")" if record.get("comment") else "(no comment)") for record in blocked)
          raise Conflict(f"{name} already has {described}.")
    for comment, wanted in records.items():
      # Cloudflare matches a comment in any case, so the comparison is here.
      existing = [record for record in zone if record.get("comment") == comment]
      for record in existing:
        if record["name"] not in wanted:
          self.delete_record(record)
      for name, content in wanted.items():
        self.create_dns_record(name, content, comment=comment, existing=existing, **fields)

  def delete_record(self, record: dict):
    """Deletes the record, one of a listing; one that is gone by now is as wanted."""
    try:
      self.request("DELETE", f"/zones/{self.get_zone_id()}/dns_records/{record['id']}")
    except CloudflareError as error:
      if error.status_code != 404:
        raise
    logger.info(f"DNS record for {record['name']} ({record.get('comment') or 'no comment'}) deleted.")

  def worker_records(self, hostname: str, subdomain: str | None = None, ip: str | None = None) -> dict[str, dict[str, str]]:
    """The worker's A records by comment, name to IP: `*.<subdomain>.int.<domain>` to its IP; none without a subdomain."""
    return {f"{WORKER_RECORDS}{hostname}": {f"*.{subdomain}.int.{self.domain}": ip} if subdomain else {}}

  def sync_worker_records(self, hostname: str, subdomain: str | None = None, ip: str | None = None):
    """Point the worker's `*.<subdomain>.int.<domain>` at its IP and delete its records at any other name; without a
    subdomain, delete them all."""
    self.sync_dns_records(self.worker_records(hostname, subdomain, ip), type="A")

  def delete_dns_records(self, name, type=None):
    """Delete every record at `name` (optionally filtered by type)."""
    deleted = 0
    for record in self.get_dns_records(name):
      if type is None or record["type"] == type:
        self.delete_record(record)
        deleted += 1
    if deleted:
      logger.info(f"Deleted {deleted} record(s) at {name}.")

  def create_dns_record(self, name, content, comment=None, existing=None, **fields):
    """
    Create a DNS record if it doesn't already exist, or correct its requested fields. Existence is
    by name and, when given, comment, among `existing` when given, else the records at `name`.
    `fields` are other record fields (type, proxied, ttl).
    """
    # Only DNS-only A records get an explicit TTL
    if fields.get("type") == "A":
      fields.setdefault("ttl", 60)
    record = {"name": name, "content": content, **fields}
    if comment is not None:
      record["comment"] = comment

    existing_record = next(
        (r for r in (self.get_dns_records(name) if existing is None else existing)
         if r["name"] == name and (comment is None or r.get("comment") == comment)), None)

    if existing_record:
      if not dns_record_matches(existing_record, record):
        self.request("PUT", f"/zones/{self.get_zone_id()}/dns_records/{existing_record['id']}", json=record)
        logger.info(f"DNS record for {name} updated.")
      else:
        logger.info(f"DNS record for {name} already exists.")
    else:
      self.request("POST", f"/zones/{self.get_zone_id()}/dns_records", json=record)
      logger.info(f"DNS record for {name} created with content {content}.")

  def worker_tunnel_name(self, hostname: str) -> str:
    return f"sage-{self.domain}-{hostname}"

  def find_tunnel(self, name, account_id: str | None = None, **options) -> dict | None:
    """The tunnel of that name in the account (`account_id`, else the connected one), or None. `options` (a `timeout`,
    `delays`) go to its call."""
    tunnels = self.list_all(f"/accounts/{account_id or self.get_account_id()}/cfd_tunnel", name=name,
                            is_deleted="false", **options)
    return next((t for t in tunnels if t["name"] == name), None)

  def tunnels(self, **options) -> dict[str, dict]:
    """The account's tunnels by name, each with its `id` and health (`status`: healthy, degraded, down or inactive), in
    one call (a page holds up to 1,000); their health is kept as `tunnel_health`, with when they were listed.
    `options` (a `timeout`, `delays`) go to its call."""
    tunnels = {tunnel["name"]: tunnel
               for tunnel in self.list_all(f"/accounts/{self.get_account_id()}/cfd_tunnel", per_page=1000, is_deleted="false",
                                           **options)}
    with self.lock:
      self.tunnel_health, self.tunnels_listed_at = {name: tunnel.get("status") for name, tunnel in tunnels.items()}, utcnow()
    return tunnels

  def create_tunnel(self, name):
    """The id of the tunnel of that name, created when missing, with the static ingress every tunnel carries, put only
    when its rules differ."""
    tunnel, current = self.find_tunnel(name), []
    tunnels = f"/accounts/{self.get_account_id()}/cfd_tunnel"
    if tunnel:
      logger.info(f"Tunnel {name} already exists with id: {tunnel['id']}.")
      current = (self.request("GET", f"{tunnels}/{tunnel['id']}/configurations")["result"].get("config") or {}).get("ingress") or []
    else:
      tunnel = self.request("POST", tunnels, json={"name": name, "config_src": "cloudflare"})["result"]
      logger.info(f"Tunnel {name} created successfully with id: {tunnel['id']}.")

    ingress = [{"hostname": f"*.{self.domain}", "service": "http://traefik:80"}, {"service": "http_status:404"}]
    if len(current) != len(ingress) or not all(rule.get(key) == value for rule, wanted in zip(current, ingress)
                                               for key, value in wanted.items()):
      self.request("PUT", f"{tunnels}/{tunnel['id']}/configurations", json={"config": {"ingress": ingress}})
      logger.info(f"Tunnel {name}'s ingress set.")
    return tunnel["id"]

  def delete_tunnel(self, name):
    """Delete the tunnel of that name, if there is one: its connections first, as a tunnel with any can't be."""
    tunnel = self.find_tunnel(name)
    if tunnel is None:
      logger.info(f"No tunnel {name} to delete.")
      return
    self.request("DELETE", f"/accounts/{self.get_account_id()}/cfd_tunnel/{tunnel['id']}/connections")
    self.request("DELETE", f"/accounts/{self.get_account_id()}/cfd_tunnel/{tunnel['id']}")
    logger.info(f"Tunnel {name} deleted.")

  def get_tunnel_token(self, tunnel_id=None):
    if tunnel_id is None:
      tunnel_id = self.get_tunnel_id()
    token = self.request("GET", f"/accounts/{self.get_account_id()}/cfd_tunnel/{tunnel_id}/token")["result"]
    return dict_to_obj({"id": tunnel_id, "token": token})
