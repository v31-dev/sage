"""How a request finds an application, or one of its volumes, files or containers, by name or ID."""
from services.db.models import Application, Container, File, Project, Volume


def selected_name(data: dict, field: str, default: str) -> str:
  """Only an omitted selector may use the resource named in the URL."""
  name = data.get(field, default)
  if not isinstance(name, str) or not name.strip():
    raise ValueError(f"Specify a {field} name.")
  return name


def find_application(project: str, name: str) -> Application:
  """The application named so in the project, with its project."""
  application = (Application.select(Application, Project).join(Project)
                 .where((Project.name == project) & (Application.name == name)).first())
  if application is None:
    raise LookupError("Application not found.")
  return application


def find_container(application_id: int, container_id: str) -> Container:
  """The application's container with that id."""
  container = Container.get_or_none((Container.id == container_id) & (Container.application == application_id))
  if container is None:
    raise LookupError("Container not found.")
  return container


def find_volume(application_id: int, name: str) -> Volume:
  """The application's volume of that name."""
  volume = Volume.get_or_none((Volume.application == application_id) & (Volume.name == name))
  if volume is None:
    raise LookupError("Volume not found.")
  return volume


def find_file(application_id: int, file_id: str) -> File:
  """The application's file with that id."""
  file = File.get_or_none((File.id == file_id) & (File.application == application_id))
  if file is None:
    raise LookupError("File not found.")
  return file
