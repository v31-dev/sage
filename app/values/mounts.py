"""The rules of an application's volumes and files, checked at a save and before a Deploy."""
import posixpath
import re

MAX_FILE_BYTES = 256 * 1024
MAX_APPLICATION_FILE_BYTES = 1024 * 1024
_MOUNT_PATH = re.compile(r"(/[A-Za-z0-9._-]+)+")
_PATH_RULE = "Use letters, digits, '.', '_' and '-' between single '/', without '.' or '..' parts."


def _is_mount_path(path) -> bool:
  return isinstance(path, str) and bool(_MOUNT_PATH.fullmatch(path)) and not {".", ".."} & set(path.split("/"))


def validate_volume_path(path: str | None) -> str:
  """A volume's mount target, without the trailing `/` it may be given with."""
  target = path.removesuffix("/") if isinstance(path, str) else None
  if not _is_mount_path(target):
    raise ValueError(f"Invalid volume path: {path!r}. Must be an absolute path other than '/'. {_PATH_RULE}")
  return target


def validate_file_path(path: str | None) -> str:
  if not _is_mount_path(path):
    raise ValueError(f"Invalid file path: {path!r}. Must be an absolute path to a file. {_PATH_RULE}")
  return path


def validate_file_content(content) -> str:
  if not isinstance(content, str):
    raise ValueError("A file's content must be text.")
  try:
    size = len(content.encode())
  except UnicodeEncodeError:
    raise ValueError("A file's content must be UTF-8 text.") from None
  if size > MAX_FILE_BYTES:
    raise ValueError(f"A file can hold at most {MAX_FILE_BYTES // 1024} KiB.")
  return content


def _resolved(path: str) -> str:
  return posixpath.normpath("/" + path.lstrip("/"))


def check_mounts(volume_paths: list[str], files: list[tuple[str, str]]):
  """A ValueError unless an application's volumes and files can all be mounted together: no two volumes at one path, no
  file at a volume's path, nothing under a file's path, and the files' content within `MAX_APPLICATION_FILE_BYTES`
  together. A file under a volume's path is mounted over it. Paths are compared as they resolve and not checked
  themselves, so that one saved under looser rules doesn't refuse the correction of another."""
  volumes, file_paths = [_resolved(path) for path in volume_paths], [_resolved(path) for path, _ in files]
  if repeated := sorted({path for path in volumes if volumes.count(path) > 1}):
    raise ValueError(f"Two volumes can't both be mounted at {repeated[0]}.")
  for path in [*volumes, *file_paths]:
    if under := next((file for file in file_paths if path.startswith(f"{file}/")), None):
      raise ValueError(f"Nothing can be mounted under the file {under}.")
  if clash := sorted(set(file_paths) & set(volumes)):
    raise ValueError(f"A file and a volume can't both be mounted at {clash[0]}.")
  if sum(len(content.encode()) for _, content in files) > MAX_APPLICATION_FILE_BYTES:
    raise ValueError(f"An application's files can hold at most {MAX_APPLICATION_FILE_BYTES // 1024 // 1024} MiB together.")
