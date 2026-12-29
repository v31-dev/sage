from collections.abc import Iterable

from services.db.models import Application, Build, Container
from services.updates import Updates, UpdateSource


def application_changed(application: Application):
  """The application, or a container, domain, volume or build of it, changed: its page and its Builds page are sent
  again."""
  Updates().changed(UpdateSource.APPLICATION, f"{application.project_id}/{application.name}")


def applications_changed(application_ids: Iterable[int]):
  """Each application in `application_ids` has its page and its Builds page sent again."""
  ids = set(application_ids)
  if not ids:
    return
  for application in Application.select(Application.project, Application.name).where(Application.id.in_(ids)):
    application_changed(application)


def containers_changed(container_ids: Iterable[str]):
  """What is kept on the worker of each container in `container_ids` changed: its application's page shows it."""
  applications_changed(Container.select(Container.application).where(Container.id.in_(set(container_ids))).scalars())


def build_hosts(application_id: int) -> set[str]:
  """The workers whose page shows builds of the application: those running and those their registry holds, with where
  each is deployed."""
  return set(Build.select(Build.worker).where(Build.application == application_id).distinct().scalars())


def container_changed(container: Container):
  """A container was written: its application's page, its Builds page, its worker's page, the pages of the workers
  holding builds of its application (where each is deployed) and the Domains page show it."""
  application_changed(container.application)
  for hostname in [container.worker_id, *sorted(build_hosts(container.application_id) - {container.worker_id})]:
    Updates().changed(UpdateSource.WORKER_CONTAINERS, hostname)
  Updates().changed(UpdateSource.DOMAINS)


def hosts_changed(application: Application, build_workers: set[str] | None = None):
  """What the pages of the workers and the Builds page show of an application (its label, its project's) was
  written, besides the application itself: the workers it is on and those holding builds of it (`build_workers`
  when given, for an application deleted with its builds)."""
  application_changed(application)
  hostnames = {container.worker_id for container in application.containers}
  for hostname in sorted(hostnames | (build_hosts(application.id) if build_workers is None else build_workers)):
    Updates().changed(UpdateSource.WORKER_CONTAINERS, hostname)
  if hostnames:
    Updates().changed(UpdateSource.DOMAINS)
