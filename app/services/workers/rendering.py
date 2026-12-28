"""The worker's stack as Sage writes it: its files rendered from their inputs, and the fingerprint the worker's infra
stamp holds once they are applied."""
import hashlib
import ipaddress
import json
import shlex
from dataclasses import asdict, dataclass

import config
from utils.common import fill

# What `owner_check_command` prints and exits with on a machine that isn't the worker's.
NOT_OWNED = "sage: this machine is not set up as this worker"
NOT_OWNED_STATUS = 86


def owner_check_command(home: str, instance_id: str, hostname: str, node_id: str | None) -> str:
  """Ends the shell it runs in unless the machine's owner stamp names this Sage, this worker and the machine recorded for it
  (`node_id`, None while none is). A stamp without one of the last two passes for it."""
  def is_or_none(name: str, value: str) -> str:
    return f'{{ [ -z "${name}" ] || [ "${name}" = {shlex.quote(value)} ]; }}'

  machine = f" && {is_or_none('sage_node', node_id)}" if node_id is not None else ""
  return (f"sage_id= sage_name= sage_node=; read -r sage_id _ sage_name sage_node _ < {home}/revisions/owner; "
          f'{{ [ "$sage_id" = {shlex.quote(instance_id)} ] && {is_or_none("sage_name", hostname)}{machine}; }} '
          f"|| {{ echo {shlex.quote(NOT_OWNED)}; exit {NOT_OWNED_STATUS}; }}")


def claim_command(home: str, tmp_dir: str, read: str, stamp: str) -> str:
  """Writes the owner stamp, only over the one that was `read` (empty for none), so that a claim of another Sage since
  stays: a link is never made over a file."""
  owner, new = shlex.quote(f"{home}/revisions/owner"), '"$new"'
  put = (f"ln {new} {owner}" if not read
         else f'{{ [ "$(cat {owner})" = {shlex.quote(read)} ] || {{ echo "Its owner stamp changed meanwhile."; exit 1; }}; }} && mv {new} {owner}')
  return (f"mkdir -p {home}/revisions {tmp_dir} && new=$(mktemp {tmp_dir}/owner.XXXXXX) && trap 'rm -f \"$new\"' EXIT "
          f"&& printf %s {shlex.quote(stamp)} > {new} && chmod 644 {new} && {put}")


def list_config_copies_command(home: str) -> str:
  """Prints the machine's owner stamp on a line, then the names in its folder of the copy of the platform's configuration;
  nothing on a machine without either."""
  return (f"[ -f {home}/revisions/owner ] && [ -d {home}/{CONFIG_COPY_DIR} ] || exit 0; "
          f"cat {home}/revisions/owner && echo && ls {home}/{CONFIG_COPY_DIR}")


def worker_scope(hostname: str) -> str:
  """The queue's scope of the worker, over all it holds: its containers, stack, routes, discovery and certificate files."""
  return f"worker:{hostname}"


def control_scope(hostname: str) -> str:
  """The queue's scope of the worker's control plane: stack repairs, Traefik networks, certificates, routes and discovery files."""
  return f"{worker_scope(hostname)}:control"


def workload_scope(hostname: str) -> str:
  """The queue's scope of the worker's workloads: its builds, its containers and its image/cache prunes."""
  return f"{worker_scope(hostname)}:workload"


def build_scope(hostname: str) -> str:
  """The queue's scope of the worker's builds: one at a time, under its workloads and a sibling of its containers."""
  return f"{workload_scope(hostname)}:build"


# The network of the stack's tunnels and Traefik, named in the Compose template.
EDGE_NETWORK = "sage_edge"


def edge_network_command() -> str:
  """Creates the edge network when it is missing and lists its subnets, one a line, for `decisions.edge_subnets`."""
  return (f"docker network inspect {EDGE_NETWORK} >/dev/null 2>&1 || docker network create {EDGE_NETWORK} >/dev/null; "
          f"docker network inspect -f '{{{{range .IPAM.Config}}}}{{{{println .Subnet}}}}{{{{end}}}}' {EDGE_NETWORK}")


def remove_edge_network_command() -> str:
  """Removes the edge network if it is there."""
  return f"(! docker network inspect {EDGE_NETWORK} >/dev/null 2>&1 || docker network rm {EDGE_NETWORK} >/dev/null)"


# The folders of the stack's Traefik that only Sage writes into, under the worker's home.
TRAEFIK_FOLDERS = ("traefik/dynamic", "traefik/certs")


def traefik_files_command(home: str) -> str:
  """Lists every entry of `TRAEFIK_FOLDERS`, as `<folder>/<name>`, for `decisions.stray_traefik_files`."""
  return f"cd {home} && find {' '.join(TRAEFIK_FOLDERS)} -mindepth 1 -maxdepth 1 2>/dev/null; true"


def tmp_marker_command(tmp_dir: str) -> str:
  """Creates `tmp_dir` if needed and a timestamp marker file inside it, printing its path."""
  return f"mkdir -p {tmp_dir} && mktemp -p {tmp_dir} .sage-tmp-cleanup.XXXXXX"


def tmp_cleanup_command(tmp_dir: str, marker: str) -> str:
  """Removes every entry of `tmp_dir` not newer than the pre-created `marker` file (including `marker` itself). Leaves
  `tmp_dir` untouched and fails if `marker` is missing."""
  quoted = shlex.quote(marker)
  return (f"test -f {quoted} && trap 'rm -f {quoted}' EXIT "
          f"&& find {tmp_dir} -mindepth 1 -maxdepth 1 ! -newer {quoted} -exec rm -rf {{}} +")


def prune_command(hours: int) -> str:
  """Removes the images no container uses that were created more than `hours` ago and the build cache last used more
  than `hours` ago."""
  return (f"docker image prune -a -f --filter until={hours}h "
          f"&& docker builder prune -f --filter until={hours}h")


# What every application bridge's interface name starts with, and no other interface's: the firewall matches them by it.
APPLICATION_BRIDGE_PREFIX = "sage"
# Docker's default bridge, which a build's RUN steps run on (BuildKit in the Docker daemon); the firewall treats it as
# an application bridge.
BUILD_BRIDGE = "docker0"
# What the application bridges may not reach: the tailnet, other private networks and link-local addresses (cloud
# metadata); `fc00::/7` holds the tailnet's IPv6 range.
PRIVATE_RANGES = ("100.64.0.0/10", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7",
                  "fe80::/10")
FIREWALL_TABLE = "sage"
# The name of the systemd unit the stack's starts and a removal's cleanup run as.
WORKER_UNIT = "sage-worker"
# The name of the systemd unit a prune command runs as.
PRUNE_UNIT = "sage-prune"
# The name of the systemd unit a build's commands run as.
BUILD_UNIT = "sage-build"
FIREWALL_UNIT = "sage-firewall.service"
# Where the unit is installed: systemd reads it from there before any other filesystem is mounted.
FIREWALL_UNIT_PATH = f"/etc/systemd/system/{FIREWALL_UNIT}"
# The stack's container with no `dns` of its own, whose `resolv.conf` records the resolvers Docker gives an application.
DEFAULT_DNS_CONTAINER = "cloudflared"
TRAEFIK_CONTAINER = "traefik"
REGISTRY_CONTAINER = "registry"
REGISTRY_GC_CONTAINER = "sage-registry-gc"

# The firewall's files under the worker's home, and the templates they come from under the worker templates.
FIREWALL_FILES = ("firewall/sage.nft", f"firewall/{FIREWALL_UNIT}")


# The templates the stack's files come from, under the worker templates.
INFRA_TEMPLATES = ("docker-compose.yml", "registry/service.yml", "worker.env", "traefik/traefik.yml", "traefik/config.yml",
                   "traefik/registry.yml", "vector/vector.yml", "telegraf/telegraf.conf")
# The name a worker that runs builds serves its registry at under its subdomain, to the other workers, and the file of
# its route among Traefik's dynamic files.
REGISTRY_NAME = "registry"
REGISTRY_ROUTE = "registry.yml"
# Where the registry answers on its own worker, over plain HTTP, which Docker allows on loopback: the builds, their
# discovery and cleanup, and the Deploys on that worker reach it there.
LOCAL_REGISTRY = "127.0.0.1:5000"
# The registry's storage, under the worker's home.
REGISTRY_DIR = "registry"
# The folder, relative to the worker's home, of the copy of the platform's configuration.
CONFIG_COPY_DIR = "backup"


def registry_host(subdomain: str, domain: str) -> str:
  return f"{REGISTRY_NAME}.{subdomain}.int.{domain}"


@dataclass(frozen=True)
class InfraInputs:
  """What the stack's files are rendered from, apart from the tunnel tokens and the Docker socket's group, which never
  change without one of these."""
  hostname: str
  address: str
  manager_address: str
  domain: str
  platform_tunnel: str
  worker_tunnel: str
  version: str
  report_interval: int
  edge_subnets: tuple[str, ...]
  subdomain: str
  builds: bool
  node_id: str


@dataclass(frozen=True)
class StackFile:
  path: str  # relative to the worker's home
  content: str
  mode: int


def applications_memory_mb(total_mb: int) -> int:
  """What the application containers on a worker with `total_mb` of memory may use together."""
  return total_mb - config.WORKER_MEMORY_RESERVE_MB


def infra_fingerprint(inputs: InfraInputs) -> str:
  """The fingerprint of everything the stack's files are rendered from, the templates included."""
  digest = hashlib.sha256(json.dumps(asdict(inputs), sort_keys=True).encode())
  for name in INFRA_TEMPLATES:
    digest.update(name.encode())
    digest.update((config.TEMPLATES_DIR / "worker" / name).read_bytes())
  return digest.hexdigest()[:16]


def render_infrastructure(inputs: InfraInputs, tunnel_token: str, discovery_tunnel_token: str, docker_gid: str,
                          home: str) -> tuple[StackFile, ...]:
  """The stack's files, with the registry's service and route only on a worker that runs builds. Its Compose file's
  `${...}` are Compose's own, read from the `.env` beside it on the worker."""
  def template(name: str) -> str:
    return (config.TEMPLATES_DIR / "worker" / name).read_text()

  registry = (StackFile(f"{TRAEFIK_FOLDERS[0]}/{REGISTRY_ROUTE}", fill(template("traefik/registry.yml"), {
      "HOST": registry_host(inputs.subdomain, inputs.domain)}), 0o644),) if inputs.builds else ()
  return (
      StackFile("docker-compose.yml", fill(template("docker-compose.yml"), {
          "REGISTRY": template("registry/service.yml") if inputs.builds else ""}), 0o644),
      StackFile(".env", fill(template("worker.env"), {
          "SAGE_HOME": home, "TS_IP": inputs.address, "TS_HOSTNAME": inputs.hostname, "TUNNEL_TOKEN": tunnel_token,
          "DISCOVERY_TUNNEL_TOKEN": discovery_tunnel_token, "DOCKER_GID": docker_gid}), 0o600),
      StackFile("traefik/traefik.yml", fill(template("traefik/traefik.yml"), {"EDGE_SUBNETS": json.dumps(list(inputs.edge_subnets))}),
                0o644),
      StackFile("traefik/dynamic/config.yml", template("traefik/config.yml"), 0o644),
      *registry,
      StackFile("vector/config/vector.yml", fill(template("vector/vector.yml"),
                                                 {"IP": inputs.manager_address, "INGEST_PORT": config.INGEST_PORT,
                                                  "HOSTNAME": inputs.hostname, "NODE_ID": inputs.node_id}), 0o644),
      StackFile("telegraf/telegraf.conf", fill(template("telegraf/telegraf.conf"), {
          "IP": inputs.manager_address, "INGEST_PORT": config.INGEST_PORT, "HOSTNAME": inputs.hostname,
          "NODE_ID": inputs.node_id, "TS_IP": inputs.address, "INTERVAL": inputs.report_interval}), 0o644),
  )


def render_firewall(resolvers: tuple[str, ...], home: str) -> tuple[StackFile, ...]:
  """The firewall's table and the boot unit that loads it, with `resolvers` the private resolvers DNS may reach
  (`decisions.dns_exceptions`)."""
  def elements(version: int) -> str:
    found = [address for address in resolvers if ipaddress.ip_address(address).version == version]
    return f"elements = {{ {', '.join(found)} }}" if found else ""

  table, unit = FIREWALL_FILES
  ranges = {version: ", ".join(network for network in PRIVATE_RANGES if ipaddress.ip_network(network).version == version)
            for version in (4, 6)}
  return (
      StackFile(table, fill((config.TEMPLATES_DIR / "worker" / table).read_text(), {
          "TABLE": FIREWALL_TABLE, "APPLICATION_BRIDGES": f"{APPLICATION_BRIDGE_PREFIX}*", "BUILD_BRIDGE": BUILD_BRIDGE,
          "PRIVATE4": ranges[4], "PRIVATE6": ranges[6], "RESOLVERS4": elements(4), "RESOLVERS6": elements(6)}), 0o644),
      StackFile(unit, fill((config.TEMPLATES_DIR / "worker" / unit).read_text(),
                           {"TABLE": FIREWALL_TABLE, "TABLE_FILE": f"{home}/{table}"}), 0o644),
  )


def firewall_fingerprint(files: tuple[StackFile, ...]) -> str:
  """The fingerprint of the firewall's rendered files, which the worker's firewall stamp holds once they are applied."""
  digest = hashlib.sha256()
  for file in files:
    digest.update(file.path.encode())
    digest.update(file.content.encode())
  return digest.hexdigest()[:16]
