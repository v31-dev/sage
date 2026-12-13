from collections.abc import Iterable

from services.db.models import Application, Container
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


def container_changed(container: Container):
  """A container was written: its application's page, its Builds page, its worker's page and the Domains page show it."""
  application_changed(container.application)
  Updates().changed(UpdateSource.WORKER_CONTAINERS, container.worker_id)
  Updates().changed(UpdateSource.DOMAINS)


def hosts_changed(application: Application):
  """What the pages of the workers and the Builds page show of an application (its label, its project's) was
  written, besides the application itself."""
  application_changed(application)
  hostnames = {container.worker_id for container in application.containers}
  for hostname in hostnames:
    Updates().changed(UpdateSource.WORKER_CONTAINERS, hostname)
  if hostnames:
    Updates().changed(UpdateSource.DOMAINS)
