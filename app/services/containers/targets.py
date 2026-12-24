"""Each placement's record and incident on its worker, as the Manager last read or wrote them."""
import shlex
from dataclasses import replace

import config
from services.applications.updates import container_changed
from services.base import Base
from services.containers.placement import incident_path, record_path, records_command
from services.containers.record import TargetRead, TargetRecord, encode_record, parse_record_listing
from services.db.models import Container
from services.tailscale import Tailscale


class Containers(Base):
  """The last read of each container's record and incident, by container id, unobserved until the first. Only the Manager writes
  a record, under the container's scope, so once a write returns the worker holds what it wrote. An incident is written
  by the restore's own script (`restore_apply.sh`), so it is known from the next read."""

  def __init__(self):
    super().__init__()
    self._reads: dict[str, TargetRead] = {}

  def target(self, container_id: str) -> TargetRead:
    with self.lock:
      return self._reads.get(container_id, TargetRead("unobserved"))

  async def read(self, container: Container) -> TargetRead:
    """The container's record on its worker: present, absent or invalid; unreachable, with the last record kept, when
    the worker cannot be asked. With its incident either way."""
    try:
      _, lines = await Tailscale().exec_command(
          container.worker_id, records_command(config.WORKER_HOME_DIR, container.id), timeout=30, listing=True)
    except Exception:
      read = replace(self.target(container.id), kind="unreachable")
    else:
      read = parse_record_listing(lines).get(container.id, TargetRead("absent"))
    self._hold(container, read)
    return read

  async def write(self, container: Container, record: TargetRecord):
    """Replaces the container's record whole, and leaves its incident; raises when it may not have been written."""
    await Tailscale().sync_file(container.worker_id, config.TEMPLATES_DIR / "worker/file",
                                record_path(config.WORKER_HOME_DIR, container.id), {"CONTENT": encode_record(record)})
    self._hold(container, TargetRead("present", record, self.target(container.id).incident))

  async def clear_incident(self, container: Container):
    """Removes the container's incident, once its restore succeeded or the operator acknowledged it; raises when it may
    still be there."""
    await Tailscale().exec_command(
        container.worker_id, f"rm -f {shlex.quote(incident_path(config.WORKER_HOME_DIR, container.id))}", timeout=30)
    self._hold(container, replace(self.target(container.id), incident=None))

  def forget(self, container_id: str):
    """Drops the container's read once its row is gone."""
    with self.lock:
      self._reads.pop(container_id, None)

  def clear(self):
    """Drops every read, as when the Manager starts: after a platform restore."""
    with self.lock:
      self._reads.clear()

  def _hold(self, container: Container, read: TargetRead):
    with self.lock:
      changed = self._reads.get(container.id) != read
      self._reads[container.id] = read
    if changed:
      container_changed(container)
