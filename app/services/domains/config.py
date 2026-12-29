import hashlib
import json
import re
import shlex
from dataclasses import dataclass

import config
from services.containers.placement import runtime_name
from services.db.models import Container, Domain, DomainCaller, GlobalEnv
from services.workers.rendering import REGISTRY_NAME
from utils.common import OPAQUE_ID, enter_dir_or_absent, fill
from values.headers import refers_to_env, resolve_response_headers, response_headers

ROUTING_TEMPLATES = {
    "public": "service_public.yml",
    "internal": "service_internal.yml",
    "tcp": "service_internal_tcp.yml",
}
# The routing templates' digest, part of every fingerprint: they ship in the image, so it is worked out once.
ROUTING_DIGEST = hashlib.sha256(b"".join(
    name.encode() + (config.TEMPLATES_DIR / "worker/traefik" / name).read_bytes()
    for name in sorted(ROUTING_TEMPLATES.values()))).hexdigest()[:16]
ARTIFACTS = {"file": ("domain-", ".yml"), "dns": ("sage-domain-", "")}
# The first line of a routing file, naming the domain and the fingerprint it was rendered from.
ROUTE_HEADER = "# sage-domain"
RESERVED_DOMAIN_NAMES = {"core", "int", "discovery"}
# Sage's own names under a worker's subdomain, which no internal or TCP domain takes.
RESERVED_INTERNAL_NAMES = {REGISTRY_NAME}


def domain_artifact_name(kind: str, domain_id: str) -> str:
  prefix, suffix = ARTIFACTS[kind]
  return f"{prefix}{domain_id}{suffix}"


def domain_artifact_owner(kind: str, value: str) -> str | None:
  prefix, suffix = ARTIFACTS[kind]
  match = re.fullmatch(rf"{re.escape(prefix)}({OPAQUE_ID}){re.escape(suffix)}", value)
  return match[1] if match else None


def routes_command(dynamic: str) -> str:
  """Lists the first line of every routing file in the worker's dynamic directory for `parse_route_listing`."""
  pattern = f"{ARTIFACTS['file'][0]}*{ARTIFACTS['file'][1]}"
  return (f"(set -e\n{enter_dir_or_absent(dynamic)}\n"
          f"files=$(find . -mindepth 1 -maxdepth 1 -name '{pattern}' -print)\n"
          'printf \'%s\\n\' "$files" | while IFS= read -r f; do\n'
          '  test -n "$f" && test -f "$f" || continue\n'
          '  awk \'FNR == 1 { print FILENAME ":" $0; exit }\' "$f"\n'
          'done)')


def parse_route_listing(lines: list[str]) -> dict[str, str | None]:
  """Each routing file's domain id and the fingerprint its header names; None for a file whose first line is not its
  own domain's header."""
  routes = {}
  for line in lines:
    path, separator, first = line.partition(":")
    domain_id = domain_artifact_owner("file", path.rsplit("/", 1)[-1]) if separator else None
    if domain_id is None:
      continue
    match = re.fullmatch(rf"{re.escape(ROUTE_HEADER)} ({OPAQUE_ID}) ([0-9a-f]{{64}})", first)
    routes[domain_id] = match[2] if match and match[1] == domain_id else None
  return routes


def remove_unreadable_command(path: str) -> str:
  """Removes the routing file at `path` if it holds what stops Traefik from loading any file (`values.routing`), a
  `{{` or half of a character escaped as JSON does, and prints `removed` when it did."""
  quoted = shlex.quote(path)
  return (f"if test -f {quoted} && grep -qiE '\\{{\\{{|\\\\ud[89a-f]' {quoted}; then rm -f -- {quoted} && echo removed; fi")


def validate_port(port) -> int:
  if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
    raise ValueError(f"Invalid port {port!r}: must be a number from 1 to 65535.")
  return port


def host(domain: Domain, base_domain: str) -> str | None:
  """The domain's full name; none for an internal or TCP one without a namespace worker."""
  if domain.type == "public":
    return f"{domain.name}.{base_domain}"
  return f"{domain.name}.{domain.namespace_worker.subdomain}.int.{base_domain}" if domain.namespace_worker_id else None


def address(domain: Domain, base_domain: str) -> str | None:
  """How a client reaches it: an https URL, or `host:8443` for TCP."""
  name = host(domain, base_domain)
  if name is None:
    return None
  return f"{name}:8443" if domain.type == "tcp" else f"https://{name}"


def allowed_origins(domain: Domain, base_domain: str) -> tuple[str, ...]:
  """Its explicit CORS origins, or its own address when it has none; none for TCP."""
  if domain.type == "tcp" or host(domain, base_domain) is None:
    return ()
  return tuple(sorted(domain.cors_origins or [address(domain, base_domain)]))


@dataclass(frozen=True)
class DomainConfig:
  """What a domain's routing and DNS are rendered from. `worker` is where its route goes, its container's; `callers`
  are the containers of the applications allowed to call an internal or TCP one, as (worker, container id,
  application id); `refusal` is why its route can't be written, when its headers' references can't be filled in."""
  domain_id: str
  type: str
  host: str | None
  port: int
  worker: str
  container_id: str
  cors_origins: tuple[str, ...]
  headers: tuple[tuple[str, str], ...]
  callers: tuple[tuple[str, str, int], ...]
  templates: str
  refusal: str | None = None

  @classmethod
  def capture(cls, domain: Domain, base_domain: str, templates: str = ROUTING_DIGEST):
    container = domain.container
    if domain.type == "tcp":
      headers, refusal = {}, None
    elif refers_to_env(container.application.response_headers):
      application = container.application
      headers, refusal = resolve_response_headers(
          application.response_headers, application.env or "", application.project.env or "",
          GlobalEnv.get_by_id(1).env or "")
    else:
      headers, refusal = response_headers(container.application.response_headers), None
    return cls(
        domain_id=domain.id, type=domain.type, host=host(domain, base_domain), port=domain.port,
        worker=container.worker_id, container_id=domain.container_id, cors_origins=allowed_origins(domain, base_domain),
        headers=tuple(sorted(headers.items())),
        callers=tuple(sorted((caller.worker_id, caller.id, caller.application_id) for caller in Container.select().join(
            DomainCaller, on=(DomainCaller.application == Container.application)).where(DomainCaller.domain == domain.id)))
        if domain.type != "public" else (),
        templates=templates, refusal=refusal,
    )

  @property
  def content_hash(self) -> str:
    return hashlib.sha256(json.dumps({
        "domain_id": self.domain_id, "type": self.type, "host": self.host, "port": self.port,
        "worker": self.worker, "container_id": self.container_id, "cors_origins": self.cors_origins,
        "headers": self.headers, "templates": self.templates,
    }, sort_keys=True).encode()).hexdigest()

  @property
  def dns_hash(self) -> str:
    """Hash of everything `dns_records()` depends on, independent of route-only fields and callers."""
    key = ("public", self.host, self.worker) if self.type == "public" else ("none",)
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()

  @property
  def workers(self) -> tuple[str, ...]:
    """The workers it has a file on: its own and each with a container of an allowed application."""
    return tuple(sorted({self.worker, *(caller[0] for caller in self.callers)}))

  @property
  def filename(self) -> str:
    return domain_artifact_name("file", self.domain_id)

  @property
  def dns_comment(self) -> str:
    return domain_artifact_name("dns", self.domain_id)

  def route(self) -> str:
    """The routing file, to its container's runtime on the worker's network. Its first line names the domain and this
    fingerprint."""
    template = (config.TEMPLATES_DIR / "worker/traefik" / ROUTING_TEMPLATES[self.type]).read_text()
    return fill(template, {"ID": self.domain_id, "FINGERPRINT": self.content_hash, "HOST": self.host,
                           "SERVICE": runtime_name(self.container_id), "PORT": self.port,
                           "CORS_ORIGINS": json.dumps(list(self.cors_origins), ensure_ascii=False),
                           "HEADERS": json.dumps(dict(self.headers), ensure_ascii=False)})

  def dns_records(self, tunnel: dict | None) -> dict[str, str]:
    if self.type != "public":
      return {}
    if tunnel is None:
      raise ValueError(f"Worker {self.worker} has no tunnel.")
    return {self.host: f"{tunnel['id']}.cfargotunnel.com"}
