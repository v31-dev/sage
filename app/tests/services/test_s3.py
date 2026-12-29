import asyncio
import logging
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from urllib.parse import parse_qs, unquote, urlsplit

import botocore.exceptions
import pytest
from boto3.exceptions import S3UploadFailedError

import config
from services import s3 as s3_module
from services.backups.keys import APPLICATIONS_PREFIX, parse_volume_archive, volume_archive_key
from services.s3 import S3, StorageTarget, client_kwargs, region_of
from services.settings import Settings
from services.updates import UpdateSource
from utils import retry as retry_module
from utils.errors import Conflict
from utils.executor import active_executor

VALUES = {"access_key": "AK", "secret_key": "SK", "bucket": "bucket", "endpoint": "https://s3.example.test", "path": "backups"}
VOLUME_ID, CONTAINER_ID, ARCHIVE_NAME = "1111111111111111", "2222222222222222", "20260102_030405_4444444444444444"


@pytest.fixture
def unconfigured(db):
  return S3()


@pytest.fixture
def make_s3(db):
  """S3 with these settings installed: `make_s3(bucket="other")`."""
  def make(**overrides):
    s3 = S3()
    s3.install({**VALUES, **overrides}, 1)
    return s3
  return make


def parse(url):
  parts = urlsplit(url)
  return parts, {key: values[0] for key, values in parse_qs(parts.query).items()}


class TestInstall:
  def test_until_a_section_is_installed_it_is_off(self, unconfigured):
    with pytest.raises(Conflict, match="S3 is not configured"):
      unconfigured.session()

  def test_incomplete_settings_leave_it_off_and_say_so(self, unconfigured, caplog):
    with caplog.at_level(logging.WARNING, logger="services.s3"):
      unconfigured.install({**VALUES, "bucket": ""}, 1)

    with pytest.raises(Conflict, match="S3 is not configured"):
      unconfigured.session()
    assert "S3 functionality will be disabled" in caplog.text

  def test_complete_settings_turn_it_on(self, make_s3):
    session = make_s3().session()

    assert session.target == StorageTarget.of(VALUES)
    assert session._client.meta.endpoint_url == "https://s3.example.test"

  def test_it_follows_each_installed_section_and_reads_no_saved_settings(self, make_s3):
    s3 = make_s3()
    Settings().set("s3", {**VALUES, "bucket": "saved"})

    s3.install({**VALUES, "bucket": "other"}, 2)
    assert s3.session().target.bucket == "other"

    s3.install({**VALUES, "bucket": ""}, 3)
    with pytest.raises(Conflict, match="S3 is not configured"):
      s3.session()

  def test_a_revision_older_than_the_one_installed_is_ignored(self, make_s3, signals):
    s3 = make_s3()
    s3.install({**VALUES, "bucket": "newer"}, 3)
    signals.clear()
    s3.install({**VALUES, "bucket": "older"}, 2)
    s3.install({**VALUES, "bucket": "again"}, 3)
    assert s3.session().target.bucket == "newer" and signals == []

  def test_another_store_changes_the_backups_and_new_credentials_for_the_same_store_do_not(self, unconfigured, signals):
    changes = []
    for revision, values in enumerate((VALUES, {**VALUES, "access_key": "AK2", "secret_key": "SK2"}, {**VALUES, "path": "elsewhere"},
                                       {**VALUES, "bucket": ""}, {**VALUES, "bucket": ""}), 1):
      signals.clear()
      unconfigured.install(values, revision)
      changes.append(signals.count((UpdateSource.BACKUPS, None)))
    assert changes == [1, 0, 1, 1, 0]


class TestFrozenSession:
  def test_a_session_held_across_a_settings_change_keeps_its_store(self, make_s3):
    s3 = make_s3()
    held = s3.session()

    s3.install({**VALUES, "bucket": "other"}, 2)

    assert (held.target.bucket, s3.session().target.bucket) == ("bucket", "other")
    assert held.identity != s3.session().identity
    assert unquote(urlsplit(held.create_presigned_download_url("x", 60)).path) == "/bucket/backups/x"

  def test_the_identity_names_the_store_without_its_credentials(self):
    target = StorageTarget.of(VALUES)
    assert target.identity == StorageTarget.of({**VALUES, "access_key": "OTHER", "secret_key": "OTHER"}).identity
    assert target.identity == StorageTarget.of({**VALUES, "path": "/backups/"}).identity
    assert all(target.identity != StorageTarget.of({**VALUES, key: value}).identity
               for key, value in (("bucket", "other"), ("endpoint", "https://other.test"), ("path", "elsewhere")))

  def test_the_credentials_stay_out_of_its_representation(self):
    assert "SK" not in repr(StorageTarget.of(VALUES)) and "AK" not in repr(StorageTarget.of(VALUES))


class TestFullPath:
  @pytest.mark.parametrize("base, path, full", [
      ("backups", "platform/data.db.enc", "backups/platform/data.db.enc"),
      ("/backups/", "/platform/data.db.enc/", "backups/platform/data.db.enc"),
      ("a/b", "c", "a/b/c"),
      ("/", "/platform/data.db.enc", "platform/data.db.enc"),
  ])
  def test_full_path_joins_the_base_path_and_the_given_one(self, make_s3, base, path, full):
    assert make_s3(path=base).session().get_full_path(path) == full

  @pytest.mark.parametrize("base", ["/", "sage"])
  def test_a_recorded_key_is_the_one_listed_uploaded_and_downloaded(self, make_s3, base):
    session = make_s3(path=base).session()
    key = session.get_full_path(volume_archive_key(VOLUME_ID, CONTAINER_ID, ARCHIVE_NAME))

    assert key.startswith(session.get_full_path(APPLICATIONS_PREFIX))
    assert parse_volume_archive(key, session.target.path) == (VOLUME_ID, CONTAINER_ID, "20260102_030405")
    for url in (session.create_presigned_upload_url(key, 60, raw_path=True),
                session.create_presigned_download_url(key, 60, raw_path=True)):
      assert unquote(urlsplit(url).path) == f"/bucket/{key}"


class TestRegion:
  @pytest.mark.parametrize("endpoint, region", [
      ("https://s3.us-west-004.backblazeb2.com", "us-west-004"),
      ("https://s3.eu-central-003.backblazeb2.com/", "eu-central-003"),
      ("https://s3.backblazeb2.com", None),
      ("https://s3.us-west-004.backblazeb2.com.evil.test", None),
      ("https://s3.amazonaws.com", None),
      ("https://minio.example.test:9000", None),
      ("", None),
  ])
  def test_only_a_backblaze_endpoint_names_one(self, endpoint, region):
    assert region_of(endpoint) == region


class TestClientKwargs:
  def test_they_carry_the_credentials_and_endpoint(self):
    kwargs = client_kwargs("https://s3.example.test", "AK", "SK")

    assert kwargs["aws_access_key_id"] == "AK"
    assert kwargs["aws_secret_access_key"] == "SK"
    assert kwargs["endpoint_url"] == "https://s3.example.test"
    assert kwargs["config"].signature_version == "s3v4"
    assert "region_name" not in kwargs

  def test_a_backblaze_endpoint_adds_its_region(self):
    assert client_kwargs("https://s3.us-west-004.backblazeb2.com", "AK", "SK")["region_name"] == "us-west-004"

  def test_they_apply_configured_connect_and_read_timeouts(self, monkeypatch):
    default_config = client_kwargs("https://s3.example.test", "AK", "SK")["config"]
    assert (default_config.connect_timeout, default_config.read_timeout, default_config.retries) == (
        config.S3_CONNECT_TIMEOUT_SECONDS, config.S3_READ_TIMEOUT_SECONDS, {"total_max_attempts": 1})
    monkeypatch.setattr(config, "S3_CONNECT_TIMEOUT_SECONDS", 7)
    monkeypatch.setattr(config, "S3_READ_TIMEOUT_SECONDS", 23)
    custom_config = client_kwargs("https://s3.example.test", "AK", "SK")["config"]
    assert (custom_config.connect_timeout, custom_config.read_timeout) == (7, 23)


class TestCheckConfig:
  @pytest.mark.parametrize("path,prefix", [("/", ""), ("/team/prod/", "team/prod/")])
  def test_each_write_check_removes_only_its_own_marker(self, unconfigured, monkeypatch, path, prefix):
    original = {".sage-check": b"root", "/.sage-check": b"leading slash", "team/prod/.sage-check": b"nested"}
    objects = original.copy()
    written = set()

    class Bucket:
      lose_reply = True

      def list_objects_v2(self, **kwargs):
        return {"Contents": [{"Key": f"{prefix}.sage-check"}]}

      def put_object(self, Key, Body, **kwargs):
        objects[Key] = Body
        written.add(Key)
        if self.lose_reply:
          self.lose_reply = False
          raise botocore.exceptions.EndpointConnectionError(endpoint_url=VALUES["endpoint"])

      def delete_object(self, Key, **kwargs):
        del objects[Key]

    bucket = Bucket()
    monkeypatch.setattr(s3_module.boto3.session, "Session", lambda: SimpleNamespace(client=lambda *args, **kwargs: bucket))
    monkeypatch.setattr(config, "SETTINGS_TEST_RETRY_DELAYS", (0,))
    for count in (1, 2):
      unconfigured.check_config({**VALUES, "path": path}, write=True)
      assert objects == original
      assert len(written) == count
      assert all(key.startswith(f"{prefix}.sage-check-") for key in written)

  @pytest.fixture
  def no_client(self, monkeypatch):
    def fail(*args, **kwargs):
      raise AssertionError("a client was built")
    monkeypatch.setattr(s3_module.boto3.session, "Session", fail)

  @pytest.mark.parametrize("config", [{}, {"bucket": ""}, dict.fromkeys(VALUES), dict.fromkeys(VALUES, "")])
  def test_a_config_with_no_values_is_valid_and_touches_nothing(self, unconfigured, no_client, config):
    assert unconfigured.check_config(config) is None

  @pytest.mark.parametrize("missing", list(VALUES))
  def test_a_partly_filled_config_is_refused(self, unconfigured, no_client, missing):
    with pytest.raises(ValueError, match="Fill in every field, or leave them all empty."):
      unconfigured.check_config({**VALUES, missing: ""})

  def test_its_client_waits_the_test_timeout_and_retries_only_through_the_test_delays(self, unconfigured, monkeypatch):
    built, calls, sleeps = [], [], []

    class Client:
      def list_objects_v2(self, **kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
          raise botocore.exceptions.EndpointConnectionError(endpoint_url="https://s3.example")
        return {}

    class Clients:
      def client(self, service, **kwargs):
        built.append(kwargs["config"])
        return Client()

    monkeypatch.setattr(config, "SETTINGS_TEST_TIMEOUT_SECONDS", 3)
    monkeypatch.setattr(config, "SETTINGS_TEST_RETRY_DELAYS", (1, 1))
    monkeypatch.setattr(s3_module.boto3.session, "Session", Clients)
    monkeypatch.setattr(retry_module.time, "sleep", sleeps.append)
    unconfigured.check_config(VALUES)
    [client_config] = built
    assert (client_config.connect_timeout, client_config.read_timeout, client_config.retries) == (3, 3, {"total_max_attempts": 1})
    assert (len(calls), sleeps) == (2, [1])


class TestPresignedUrls:
  def test_upload_url_points_at_the_key_under_the_base_path(self, make_s3):
    url = make_s3().session().create_presigned_upload_url("platform/data.db.enc", 600)

    parts, query = parse(url)
    assert (parts.scheme, parts.netloc) == ("https", "s3.example.test")
    assert unquote(parts.path) == "/bucket/backups/platform/data.db.enc"
    assert query["X-Amz-Expires"] == "600"
    assert query["X-Amz-Credential"].startswith("AK/")

  def test_upload_url_signs_the_content_type(self, make_s3):
    _, query = parse(make_s3().session().create_presigned_upload_url("x", 60))
    assert "content-type" in query["X-Amz-SignedHeaders"].split(";")

  def test_a_raw_path_is_used_as_the_key_without_the_base_path(self, make_s3):
    parts, _ = parse(make_s3().session().create_presigned_upload_url("/raw/key.enc/", 60, raw_path=True))
    assert unquote(parts.path) == "/bucket/raw/key.enc"

  def test_download_url_points_at_the_key_under_the_base_path(self, make_s3):
    parts, query = parse(make_s3().session().create_presigned_download_url("platform/data.db.enc", 60))

    assert unquote(parts.path) == "/bucket/backups/platform/data.db.enc"
    assert query["X-Amz-Expires"] == "60"
    assert "response-content-disposition" not in query

  def test_download_url_with_a_filename_asks_the_browser_to_save_it_under_that_name(self, make_s3):
    _, query = parse(make_s3().session().create_presigned_download_url("x", 60, filename="backup 1.enc"))
    assert query["response-content-disposition"] == 'attachment; filename="backup 1.enc"'

  def test_download_url_accepts_a_raw_path(self, make_s3):
    parts, _ = parse(make_s3().session().create_presigned_download_url("/raw/key.enc", 60, raw_path=True))
    assert unquote(parts.path) == "/bucket/raw/key.enc"

  def test_the_url_is_signed_for_the_region_of_a_backblaze_endpoint(self, make_s3):
    session = make_s3(endpoint="https://s3.us-west-004.backblazeb2.com").session()
    _, query = parse(session.create_presigned_download_url("x", 60))
    assert "/us-west-004/s3/" in query["X-Amz-Credential"]

  def test_both_need_a_configuration(self, unconfigured):
    with pytest.raises(Conflict, match="S3 is not configured"):
      unconfigured.session()


class TestDeleteKey:
  """Retries with the delays in the config, except for invalid credentials."""

  @pytest.fixture(autouse=True)
  def lane(self):
    """The executor a queued task would have bound."""
    pool = ThreadPoolExecutor(max_workers=1)
    token = active_executor.set(pool)
    yield
    active_executor.reset(token)
    pool.shutdown()

  @pytest.fixture
  def sleeps(self, monkeypatch):
    delays = []

    async def sleep(delay):
      delays.append(delay)

    monkeypatch.setattr(config, "S3_RETRY_DELAYS", (1, 2))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    return delays

  def client_error(self):
    return botocore.exceptions.ClientError({"Error": {"Code": "SlowDown"}, "ResponseMetadata": {"HTTPStatusCode": 503}}, "DeleteObjects")

  def with_listing(self, s3, outcomes):
    """`_list_objects` returns or raises each of `outcomes` in turn; deletes answer with every key deleted."""
    s3.attempts = 0

    def list_objects(prefix):
      outcome = outcomes[min(s3.attempts, len(outcomes) - 1)]
      s3.attempts += 1
      if isinstance(outcome, Exception):
        raise outcome
      return outcome

    s3._list_objects = list_objects
    s3._client = SimpleNamespace(delete_objects=lambda Bucket, Delete: {"Deleted": Delete["Objects"]})
    return s3

  async def test_a_filter_keeps_the_other_keys(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [["backups/old_1", "backups/new_1"]])

    assert await s3.delete_key("x", filter=lambda key: "old_" in key) == ["backups/old_1"]

  async def test_a_failure_is_retried_after_each_delay(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [
        self.client_error(), botocore.exceptions.EndpointConnectionError(endpoint_url="https://s3.example"), ["backups/a"]])

    assert await s3.delete_key("old") == ["backups/a"]
    assert s3.attempts == 3
    assert sleeps == [1, 2]

  async def test_an_s3_error_that_persists_is_reported_with_the_attempt_count(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [self.client_error()])

    with pytest.raises(Exception, match="Failed to delete from S3 after 3 attempts"):
      await s3.delete_key("old")
    assert s3.attempts == 3
    assert sleeps == [1, 2]

  async def test_an_error_that_does_not_clear_by_itself_is_raised_at_once(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [ValueError("listing broke")])

    with pytest.raises(ValueError, match="listing broke"):
      await s3.delete_key("old")
    assert (s3.attempts, sleeps) == (1, [])

  async def test_invalid_credentials_are_not_retried(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [botocore.exceptions.NoCredentialsError()])

    with pytest.raises(Exception, match="S3 credentials are not valid."):
      await s3.delete_key("old")
    assert s3.attempts == 1
    assert sleeps == []

  async def test_a_key_the_bucket_refuses_to_delete_is_retried_then_raised(self, make_s3, sleeps):
    s3 = self.with_listing(make_s3().session(), [["backups/a"]])
    s3._client = SimpleNamespace(delete_objects=lambda Bucket, Delete: {"Errors": [{"Key": "backups/a", "Message": "AccessDenied"}]})

    with pytest.raises(Exception, match="Failed to delete backups/a: AccessDenied"):
      await s3.delete_key("old")
    assert sleeps == [1, 2]

  class Bucket:
    """Objects at their keys, deleted as S3 answers DeleteObjects: every key asked for is reported deleted, one it
    doesn't find too. `script` holds what each call does instead, in turn: "lose" deletes then loses the reply, an
    exception is raised, a key is reported in Errors instead of being deleted."""

    def __init__(self, keys, script=()):
      self.keys, self.script, self.calls = set(keys), list(script), 0

    def delete_objects(self, Bucket, Delete):
      self.calls += 1
      step = self.script.pop(0) if self.script else None
      if isinstance(step, Exception):
        raise step
      asked = [item["Key"] for item in Delete["Objects"]]
      refused = [key for key in asked if key == step]
      self.keys -= set(asked) - set(refused)
      if step == "lose":
        raise botocore.exceptions.EndpointConnectionError(endpoint_url="https://s3.example")
      return {"Deleted": [{"Key": key} for key in asked if key not in refused],
              "Errors": [{"Key": key, "Message": "InternalError"} for key in refused]}

  def keys(self, count):
    return [f"backups/k{n:04}" for n in range(count)]

  async def test_a_reply_lost_after_deleting_a_batch_is_sent_again_and_every_key_comes_back_with_one_listing(
          self, make_s3, sleeps):
    keys = self.keys(1500)
    s3 = self.with_listing(make_s3().session(), [keys])
    s3._client = self.Bucket(keys, script=[None, "lose"])
    assert await s3.delete_key("old") == keys
    assert (s3._client.keys, s3._client.calls, s3.attempts, sleeps) == (set(), 3, 1, [1])

  async def test_a_batch_that_reports_a_key_in_errors_is_sent_again(self, make_s3, sleeps):
    keys = self.keys(3)
    s3 = self.with_listing(make_s3().session(), [keys])
    s3._client = self.Bucket(keys, script=[keys[1]])
    assert await s3.delete_key("old") == [keys[0], keys[2], keys[1]]
    assert (s3._client.keys, sleeps) == (set(), [1])

  async def test_a_batch_that_keeps_failing_raises_with_every_key_deleted_until_then(self, make_s3, sleeps):
    keys = self.keys(1003)
    s3 = self.with_listing(make_s3().session(), [keys])
    s3._client = self.Bucket(keys, script=[None, keys[1001], keys[1001], keys[1001]])
    with pytest.raises(s3_module.DeletionFailed, match=f"Failed to delete {keys[1001]}: InternalError") as failed:
      await s3.delete_key("old")
    assert failed.value.deleted == [*keys[:1001], keys[1002]]
    assert s3._client.keys == {keys[1001]}

  async def test_invalid_credentials_on_a_batch_are_not_retried_and_say_what_was_deleted(self, make_s3, sleeps):
    keys = self.keys(1001)
    s3 = self.with_listing(make_s3().session(), [keys])
    s3._client = self.Bucket(keys, script=[None, botocore.exceptions.NoCredentialsError()])
    with pytest.raises(s3_module.DeletionFailed, match="S3 credentials are not valid.") as failed:
      await s3.delete_key("old")
    assert (failed.value.deleted, s3._client.calls, sleeps) == (keys[:1000], 2, [])


class TestObjectIO:
  @pytest.fixture(autouse=True)
  def lane(self):
    pool = ThreadPoolExecutor(max_workers=1)
    token = active_executor.set(pool)
    yield
    active_executor.reset(token)
    pool.shutdown()

  @pytest.fixture
  def sleeps(self, monkeypatch):
    delays = []

    async def sleep(seconds):
      delays.append(seconds)

    monkeypatch.setattr(config, "S3_RETRY_DELAYS", (1, 2))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    return delays

  def client_error(self, code="SlowDown", status=503):
    return botocore.exceptions.ClientError({"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}},
                                           "ObjectOp")

  async def test_a_refusal_is_not_retried(self, make_s3, sleeps):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(get_object=lambda Bucket, Key: (_ for _ in ()).throw(self.client_error("AccessDenied", 403)))
    with pytest.raises(Exception, match="AccessDenied"):
      await s3.get_object("base/a.meta.json", raw_path=True)
    assert sleeps == []

  async def test_put_object_writes_and_retries_transient_errors(self, make_s3, sleeps):
    s3 = make_s3().session()
    calls = []

    def put_object(**kwargs):
      calls.append(kwargs)
      if len(calls) == 1:
        raise self.client_error()

    s3._client = SimpleNamespace(put_object=put_object)
    assert await s3.put_object("base/a.meta.json", b'{"note":"ok"}', content_type="application/json", raw_path=True) == "base/a.meta.json"
    assert len(calls) == 2 and sleeps == [1]
    assert calls[1] == {"Bucket": "bucket", "Key": "base/a.meta.json", "Body": b'{"note":"ok"}', "ContentType": "application/json"}

  async def test_put_object_does_not_retry_invalid_credentials(self, make_s3, sleeps):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(put_object=lambda **kwargs: (_ for _ in ()).throw(botocore.exceptions.NoCredentialsError()))
    with pytest.raises(Exception, match="S3 credentials are not valid."):
      await s3.put_object("a.meta.json", b"{}", raw_path=True)
    assert sleeps == []

  async def test_get_object_reads_bytes_and_returns_none_when_absent_without_retrying(self, make_s3, sleeps):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(get_object=lambda Bucket, Key: {"Body": SimpleNamespace(read=lambda: b'{"note":"hi"}')})
    assert await s3.get_object("base/a.meta.json", raw_path=True) == b'{"note":"hi"}'

    s3._client = SimpleNamespace(get_object=lambda Bucket, Key: (_ for _ in ()).throw(self.client_error("NoSuchKey", 404)))
    assert await s3.get_object("base/missing.meta.json", raw_path=True) is None
    assert sleeps == []

  async def test_get_object_retries_transient_errors_then_raises(self, make_s3, sleeps):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(get_object=lambda Bucket, Key: (_ for _ in ()).throw(self.client_error()))
    with pytest.raises(Exception, match="Failed to read from S3 after 3 attempts"):
      await s3.get_object("base/a.meta.json", raw_path=True)
    assert sleeps == [1, 2]

  async def test_delete_object_retries_transient_errors_and_not_credentials(self, make_s3, sleeps):
    s3 = make_s3().session()
    calls = []

    def delete_object(**kwargs):
      calls.append(kwargs)
      if len(calls) == 1:
        raise self.client_error()

    s3._client = SimpleNamespace(delete_object=delete_object)
    await s3.delete_object("base/a.meta.json", raw_path=True)
    assert calls == [{"Bucket": "bucket", "Key": "base/a.meta.json"}] * 2 and sleeps == [1]

    sleeps.clear()
    s3._client = SimpleNamespace(delete_object=lambda **kwargs: (_ for _ in ()).throw(botocore.exceptions.NoCredentialsError()))
    with pytest.raises(Exception, match="S3 credentials are not valid."):
      await s3.delete_object("base/a.meta.json", raw_path=True)
    assert sleeps == []

  def failing(self, *errors):
    """A call that raises each of `errors` in turn, then returns None; `calls` counts its calls."""
    def call(*args, **kwargs):
      call.calls += 1
      if call.calls <= len(errors):
        raise errors[call.calls - 1]
    call.calls = 0
    return call

  def upload_failed(self, error: botocore.exceptions.ClientError) -> S3UploadFailedError:
    """What boto3's `upload_file` raises for a `ClientError`: the error wrapped, the `ClientError` its context."""
    try:
      raise error
    except botocore.exceptions.ClientError as cause:
      try:
        raise S3UploadFailedError(f"Failed to upload: {cause}")
      except S3UploadFailedError as wrapped:
        return wrapped

  async def test_an_upload_is_retried_on_a_failure_that_clears_by_itself(self, make_s3, sleeps, tmp_path):
    archive = tmp_path / "data.db.enc"
    archive.write_bytes(b"x")
    s3 = make_s3().session()
    s3._client = SimpleNamespace(upload_file=self.failing(
        self.upload_failed(self.client_error()), botocore.exceptions.EndpointConnectionError(endpoint_url="https://s3.example")))

    assert await s3.upload_to_key(archive, "platform") == "backups/platform/data.db.enc"
    assert (s3._client.upload_file.calls, sleeps) == (3, [1, 2])

  async def test_an_upload_the_store_refuses_is_not_retried(self, make_s3, sleeps, tmp_path):
    archive = tmp_path / "data.db.enc"
    archive.write_bytes(b"x")
    s3 = make_s3().session()
    s3._client = SimpleNamespace(upload_file=self.failing(self.upload_failed(self.client_error("AccessDenied", 403))))

    with pytest.raises(Exception, match="AccessDenied"):
      await s3.upload_to_key(archive, "platform")
    assert (s3._client.upload_file.calls, sleeps) == (1, [])

  async def test_a_download_is_retried_on_a_failure_that_clears_by_itself(self, make_s3, sleeps, tmp_path):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(download_file=self.failing(self.client_error("SlowDown", 429)))

    assert await s3.download_key("backups/platform/a.enc", str(tmp_path / "a.enc"), raw_path=True) == str(tmp_path / "a.enc")
    assert (s3._client.download_file.calls, sleeps) == (2, [1])

  async def test_a_listing_is_retried_on_a_failure_that_clears_by_itself(self, make_s3, sleeps):
    s3 = make_s3().session()
    attempts = []

    def list_objects(prefix):
      attempts.append(prefix)
      if len(attempts) == 1:
        raise self.client_error()
      return {"backups/platform/a.enc": 5}

    s3._list_objects = list_objects
    assert await s3.list_objects("platform") == {"backups/platform/a.enc": 5}
    assert (attempts, sleeps) == (["backups/platform/"] * 2, [1])

  async def test_folder_listings_and_deletions_end_with_a_slash_while_raw_delete_does_not(self, make_s3, sleeps):
    s3 = make_s3().session()
    prefixes = []
    s3._list_objects = lambda prefix: (prefixes.append(prefix), {})[1]
    s3._client = SimpleNamespace(delete_objects=lambda Bucket, Delete: {"Deleted": []})

    await s3.list_objects("backups/platform")
    await s3.delete_key("backups/platform")
    await s3.delete_key("backups/platform/a.db.enc", raw_path=True)
    assert prefixes == ["backups/backups/platform/", "backups/backups/platform/", "backups/platform/a.db.enc"]

  async def test_a_size_that_cannot_be_read_is_unknown(self, make_s3, sleeps):
    s3 = make_s3().session()
    s3._client = SimpleNamespace(head_object=lambda Bucket, Key: {"ContentLength": 5})
    assert await s3.object_size("backups/a.enc") == 5
    s3._client = SimpleNamespace(head_object=self.failing(self.client_error("AccessDenied", 403)))
    assert await s3.object_size("backups/a.enc") is None

  def test_an_existence_check_is_retried_on_a_failure_that_clears_by_itself_and_not_on_absence(self, make_s3, monkeypatch):
    waits = []
    monkeypatch.setattr(config, "S3_RETRY_DELAYS", (1, 2))
    monkeypatch.setattr(retry_module.time, "sleep", waits.append)
    s3 = make_s3().session()

    s3._client = SimpleNamespace(head_object=self.failing(self.client_error()))
    assert s3.key_exists("backups/a.enc", raw_path=True) is True
    assert (s3._client.head_object.calls, waits) == (2, [1])

    waits.clear()
    s3._client = SimpleNamespace(head_object=self.failing(self.client_error("404", 404)))
    assert s3.key_exists("backups/missing.enc", raw_path=True) is False
    assert (s3._client.head_object.calls, waits) == (1, [])
