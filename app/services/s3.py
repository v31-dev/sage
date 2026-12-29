import hashlib
import json
import logging
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from urllib.parse import urlparse

import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

import config
from services.backups.keys import full_key
from services.backups.updates import store_changed
from services.base import Base
from services.settings import SETTING_DEFINITIONS, fields_set, validate_section
from utils.common import new_id
from utils.errors import Conflict
from utils.executor import run_in_executor_with_context
from utils.retry import retry, retry_async

logger = logging.getLogger(__name__)


class DeletionFailed(Exception):
  """A deletion from the store that failed after deleting `deleted` (full keys)."""

  def __init__(self, message: str, deleted: list[str]):
    super().__init__(message)
    self.deleted = deleted


@dataclass(frozen=True)
class StorageTarget:
  """Where backups are stored: an endpoint, a bucket and the base path in it, with the credentials for them."""
  endpoint: str
  bucket: str
  path: str
  access_key: str = field(repr=False)
  secret_key: str = field(repr=False)

  @classmethod
  def of(cls, values: dict) -> "StorageTarget":
    return cls(values["endpoint"], values["bucket"], values["path"].strip("/"), values["access_key"], values["secret_key"])

  @property
  def identity(self) -> str:
    """The store it names, apart from the credentials that reach it."""
    return hashlib.sha256(json.dumps([self.endpoint, self.bucket, self.path]).encode()).hexdigest()[:16]


def region_of(endpoint: str) -> str | None:
  hostname = urlparse(endpoint).hostname or ""
  if hostname.startswith("s3.") and hostname.endswith(".backblazeb2.com"):
    parts = hostname.split(".")
    if len(parts) >= 4:
      return parts[1]
  return None


def client_kwargs(endpoint: str, access_key: str, secret_key: str) -> dict:
  kwargs = {
      "aws_access_key_id": access_key,
      "aws_secret_access_key": secret_key,
      "endpoint_url": endpoint,
      # Retries are `utils.retry`'s, on the failures it takes as clearing by themselves.
      "config": Config(
          signature_version='s3v4',
          connect_timeout=config.S3_CONNECT_TIMEOUT_SECONDS,
          read_timeout=config.S3_READ_TIMEOUT_SECONDS,
          retries={"total_max_attempts": 1},
      ),
  }
  if region := region_of(endpoint):
    kwargs["region_name"] = region
  return kwargs


class S3(Base):
  """The configured store, as a session that `install` replaces when the settings are saved or restored."""

  def __init__(self):
    super().__init__()
    self._session = None
    self._revision: int | None = None

  def install(self, values: dict, revision: int):
    """Use the store `values` name, the S3 section saved at `revision`; none unless every field is set. A revision
    older than the one installed is ignored, so the last save is the one in use."""
    session = None
    if fields_set("s3", values):
      try:
        validate_section("s3", values)
        session = S3Session(StorageTarget.of(values))
      except (ValueError, BotoCoreError) as error:
        logger.warning(f"S3 disabled until its settings are corrected: {error}")
    else:
      logger.warning("No complete S3 config found in settings, S3 functionality will be disabled")
    with self.lock:
      if self._revision is not None and revision <= self._revision:
        return
      previous, self._session, self._revision = self._session, session, revision
    if (previous and previous.identity) != (session and session.identity):
      store_changed()

  def session(self) -> "S3Session":
    """The configured store's session, for an operation to hold from start to end; a Conflict when S3 is not set."""
    with self.lock:
      session = self._session
    if session is None:
      raise Conflict("S3 is not configured.")
    return session

  def check_config(self, values: dict, write: bool = False):
    """Check a candidate S3 config against its bucket; raises with the reason. A config with
    no values at all is valid (S3 off). With write, also writes and deletes a marker object."""
    validate_section("s3", values)
    if not any(values.get(key) for key in SETTING_DEFINITIONS["s3"]):
      return

    kwargs = client_kwargs(values["endpoint"], values["access_key"], values["secret_key"])
    kwargs["config"] = Config(signature_version='s3v4', connect_timeout=config.SETTINGS_TEST_TIMEOUT_SECONDS,
                              read_timeout=config.SETTINGS_TEST_TIMEOUT_SECONDS, retries={"total_max_attempts": 1})
    client = boto3.session.Session().client('s3', **kwargs)
    prefix = values["path"].strip('/')
    retry(lambda: client.list_objects_v2(Bucket=values["bucket"], Prefix=prefix, MaxKeys=1),
          delays=config.SETTINGS_TEST_RETRY_DELAYS)
    if write:
      marker = full_key(prefix, f".sage-check-{new_id()}")
      retry(lambda: client.put_object(Bucket=values["bucket"], Key=marker, Body=b""), delays=config.SETTINGS_TEST_RETRY_DELAYS)
      retry(lambda: client.delete_object(Bucket=values["bucket"], Key=marker), delays=config.SETTINGS_TEST_RETRY_DELAYS)


class S3Session:
  """One storage target with its own client. An operation holds one session from start to end, so a settings save
  meanwhile never moves its work to another store."""

  def __init__(self, target: StorageTarget):
    self.target = target
    self._client = boto3.session.Session().client(
        's3', **client_kwargs(target.endpoint, target.access_key, target.secret_key))

  @property
  def identity(self) -> str:
    return self.target.identity

  def get_full_path(self, s3_path):
    """The key of `s3_path` under the target's base path."""
    return full_key(self.target.path, s3_path)

  def create_presigned_upload_url(self, s3_path, expires_in, raw_path=False):
    """
    Create a presigned PUT URL for direct uploads.
    """
    if raw_path:
      s3_key = s3_path.strip('/')
    else:
      s3_key = self.get_full_path(s3_path)

    return self._client.generate_presigned_url(
        'put_object',
        Params={
            'Bucket': self.target.bucket,
            'Key': s3_key,
            'ContentType': 'application/octet-stream',
        },
        ExpiresIn=expires_in,
        HttpMethod='PUT',
    )

  def create_presigned_download_url(self, s3_path, expires_in, raw_path=False, filename=None):
    """
    Create a presigned GET URL for direct downloads. With a filename, the response asks
    the browser to save the file under that name.
    """
    if raw_path:
      s3_key = s3_path.strip('/')
    else:
      s3_key = self.get_full_path(s3_path)

    params = {
        'Bucket': self.target.bucket,
        'Key': s3_key,
    }
    if filename:
      params['ResponseContentDisposition'] = f'attachment; filename="{filename}"'

    return self._client.generate_presigned_url(
        'get_object',
        Params=params,
        ExpiresIn=expires_in,
        HttpMethod='GET',
    )

  def key_exists(self, s3_path, raw_path=False) -> bool:
    """True if the object is in the bucket, retried with `S3_RETRY_DELAYS` on a failure that clears by itself.
    Blocking."""
    s3_key = s3_path.strip('/') if raw_path else self.get_full_path(s3_path)
    try:
      retry(lambda: self._client.head_object(Bucket=self.target.bucket, Key=s3_key), delays=config.S3_RETRY_DELAYS)
      return True
    except ClientError as e:
      if e.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
        return False
      raise

  async def object_size(self, s3_key: str) -> int | None:
    """The bytes of the object at the full key. Only shown, so None, with a warning, when it can't be read."""
    try:
      return (await retry_async(lambda: run_in_executor_with_context(
          self._client.head_object, Bucket=self.target.bucket, Key=s3_key), delays=config.S3_RETRY_DELAYS))["ContentLength"]
    except Exception as error:
      logger.warning(f"Could not read the size of {s3_key}: {error}")
      return None

  async def put_object(self, s3_path: str, body: bytes, content_type: str = "application/octet-stream",
                       raw_path: bool = False) -> str:
    """Write `body` directly to one object, retried with `S3_RETRY_DELAYS` on a failure that clears by itself."""
    s3_key = s3_path.strip('/') if raw_path else self.get_full_path(s3_path)

    async def attempt():
      await run_in_executor_with_context(
          self._client.put_object, Bucket=self.target.bucket, Key=s3_key, Body=body, ContentType=content_type)
      return s3_key

    try:
      return await retry_async(
          attempt, delays=config.S3_RETRY_DELAYS)
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to upload to S3 after {len(config.S3_RETRY_DELAYS) + 1} attempts: {e}")

  async def get_object(self, s3_path: str, raw_path: bool = False) -> bytes | None:
    """Read one object's bytes, or None when it is absent, retried with `S3_RETRY_DELAYS` on a failure that clears by
    itself."""
    s3_key = s3_path.strip('/') if raw_path else self.get_full_path(s3_path)

    def read():
      try:
        response = self._client.get_object(Bucket=self.target.bucket, Key=s3_key)
      except ClientError as e:
        if e.response.get('Error', {}).get('Code') in ('404', 'NoSuchKey', 'NotFound'):
          return None
        raise
      return response['Body'].read()

    try:
      return await retry_async(
          lambda: run_in_executor_with_context(read), delays=config.S3_RETRY_DELAYS)
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to read from S3 after {len(config.S3_RETRY_DELAYS) + 1} attempts: {e}")

  async def delete_object(self, s3_path: str, raw_path: bool = False):
    """Delete one object, retried with `S3_RETRY_DELAYS` on a failure that clears by itself."""
    s3_key = s3_path.strip('/') if raw_path else self.get_full_path(s3_path)

    async def attempt():
      await run_in_executor_with_context(self._client.delete_object, Bucket=self.target.bucket, Key=s3_key)

    try:
      await retry_async(
          attempt, delays=config.S3_RETRY_DELAYS)
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to delete from S3 after {len(config.S3_RETRY_DELAYS) + 1} attempts: {e}")

  async def delete_key(self, s3_path, filter=None, raw_path=False):
    """Deletes the objects under `s3_path` (relative to the base path, or the full key with `raw_path`) that `filter`
    accepts, every one when it is None, and returns the full keys deleted. The folder is listed once, then each batch
    of up to 1000 is deleted on its own, each retried after every one of `config.S3_RETRY_DELAYS` on a failure that
    clears by itself: a batch sent again reports the keys an earlier attempt deleted as deleted, as S3 answers for a key it
    doesn't find. A batch that still fails raises `DeletionFailed` with every key deleted until then."""
    prefix = s3_path.strip('/') if raw_path else self.get_full_path(s3_path)
    if not raw_path and prefix:
      prefix = f"{prefix}/"
    try:
      keys = await retry_async(lambda: run_in_executor_with_context(self._list_objects, prefix), delays=config.S3_RETRY_DELAYS)
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to delete from S3 after {len(config.S3_RETRY_DELAYS) + 1} attempts: {e}")
    targets = [key for key in keys if filter is None or filter(key)]
    deleted: dict[str, None] = {}

    async def attempt(batch):
      response = await run_in_executor_with_context(
          self._client.delete_objects, Bucket=self.target.bucket, Delete={'Objects': batch})
      deleted.update(dict.fromkeys(item['Key'] for item in response.get('Deleted', [])))
      for error in response.get('Errors', []):
        failure = Exception(f"Failed to delete {error['Key']}: {error['Message']}")
        failure.transient = True
        raise failure

    for i in range(0, len(targets), 1000):
      try:
        await retry_async(partial(attempt, [{'Key': key} for key in targets[i:i + 1000]]), delays=config.S3_RETRY_DELAYS)
      except NoCredentialsError:
        raise DeletionFailed("S3 credentials are not valid.", list(deleted))
      except ClientError as e:
        raise DeletionFailed(f"Failed to delete from S3 after {len(config.S3_RETRY_DELAYS) + 1} attempts: {e}", list(deleted))
      except Exception as e:
        raise DeletionFailed(str(e), list(deleted))
    return list(deleted)

  def _upload_file(self, local_path: str, s3_key: str):
    """`upload_file`, raising the `ClientError` its `S3UploadFailedError` wraps, so `is_transient` reads its status.
    Blocking."""
    try:
      self._client.upload_file(local_path, self.target.bucket, s3_key)
    except S3UploadFailedError as error:
      if isinstance(error.__context__, ClientError):
        raise error.__context__
      raise

  async def upload_to_key(self, file_path, s3_path):
    """
    Upload file or directory to S3 (async), each file retried with `S3_RETRY_DELAYS` on a failure that clears by
    itself.
    - If file_path is a file, upload it directly
    - If file_path is a directory, upload all files recursively

    Args:
      file_path: Local file or directory path to upload
      s3_path: S3 path relative to base config path (will be combined)
    """
    async def upload(local: Path, key: str):
      await retry_async(lambda: run_in_executor_with_context(self._upload_file, str(local), key),
                        delays=config.S3_RETRY_DELAYS)

    try:
      # Combine base path with s3_path using explicit / separator
      base_s3_path = self.get_full_path(s3_path)
      local_path = Path(file_path)

      if not local_path.exists():
        raise FileNotFoundError(f"The file or directory {file_path} was not found.")

      if local_path.is_file():
        # Single file upload
        s3_path = f"{base_s3_path}/{local_path.name}"
        await upload(local_path, s3_path)
        return s3_path

      elif local_path.is_dir():
        # Directory upload - recursively upload all files
        uploaded_files = []
        for file in local_path.rglob('*'):
          if file.is_file():
            relative_path = file.relative_to(local_path)
            s3_path = f"{base_s3_path}/{local_path.name}/{relative_path}"
            await upload(file, s3_path)
            uploaded_files.append(s3_path)

        return uploaded_files  # Return list of uploaded file paths

    except FileNotFoundError as e:
      raise Exception(str(e))
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to upload to S3: {e}")

  async def download_key(self, s3_path, local_path, raw_path=False):
    """
    Download file from S3 to local filesystem, retried with `S3_RETRY_DELAYS` on a failure that clears by itself.

    Args:
      s3_path: Full S3 key/path (relative to bucket, not combined with base config path)
      local_path: Local file path where to save
      raw_path: If True, s3_path is treated as the full key without combining with base path

    Returns:
      Path to downloaded file
    """
    try:
      # Use the provided s3_path as-is (should already be the full key from Backup record)
      bucket_name = self.target.bucket
      # Ensure s3_key doesn't have leading slash (S3 keys don't start with /)
      s3_key = s3_path.strip('/')
      if not raw_path:
        s3_key = self.get_full_path(s3_key)

      # Ensure local directory exists
      Path(local_path).parent.mkdir(parents=True, exist_ok=True)

      await retry_async(lambda: run_in_executor_with_context(self._client.download_file, bucket_name, s3_key, local_path),
                        delays=config.S3_RETRY_DELAYS)
      return local_path

    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to download from S3: {e}")
    except Exception as e:
      raise Exception(f"Failed to download from S3: {e}")

  def _list_objects(self, full_prefix: str) -> dict[str, int]:
    """The size of every object under a full prefix, skipping directory markers. Blocking."""
    paginator = self._client.get_paginator('list_objects_v2')
    return {
        obj['Key']: obj['Size']
        for page in paginator.paginate(Bucket=self.target.bucket, Prefix=full_prefix)
        for obj in page.get('Contents', [])
        if not obj['Key'].endswith('/')
    }

  async def list_objects(self, prefix) -> dict[str, int]:
    """
    Get every object under the given prefix, the listing retried with `S3_RETRY_DELAYS` on a failure that clears by
    itself.

    Args:
      prefix: Relative path prefix (e.g., "/backups/platform")

    Returns:
      The size in bytes of each object found, by its full S3 key (relative to bucket)
    """
    folder = self.get_full_path(prefix)
    full_prefix = f"{folder}/" if folder else ""
    try:
      return await retry_async(lambda: run_in_executor_with_context(self._list_objects, full_prefix),
                               delays=config.S3_RETRY_DELAYS)
    except NoCredentialsError:
      raise Exception("S3 credentials are not valid.")
    except ClientError as e:
      raise Exception(f"Failed to list S3 keys: {e}")
    except Exception as e:
      raise Exception(f"Failed to list S3 keys: {e}")
