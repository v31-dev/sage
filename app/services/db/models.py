from peewee import SQL, BooleanField, CharField, Check, DateTimeField, FloatField, ForeignKeyField, IntegerField, Model
from playhouse.sqlite_ext import AutoIncrementField

from services.db.fields import (AlphaNumericField, ChoiceField, CleanCharField, EncryptedJSONField, EncryptedKeyValueField, EncryptedTextField,
                                JSONField, LabelField, OriginListField)
from utils.common import new_id, utcnow
from utils.db import SqliteFile

# Deferred: opened by Database at startup.
db = SqliteFile(None)


class BaseModel(Model):
  id = AutoIncrementField()
  created_at = DateTimeField(default=utcnow)
  updated_at = DateTimeField(default=utcnow)

  class Meta:
    database = db
    only_save_dirty = True

  def save(self, *args, **kwargs):
    self.updated_at = utcnow()
    return super().save(*args, **kwargs)


class Setting(BaseModel):
  key = AlphaNumericField(primary_key=True)
  value = EncryptedJSONField(null=True)


class Instance(BaseModel):
  """This manager's identity, made on the first boot and kept in the database, so a restored
  backup is the same instance. A worker records it to say whose it is. `state_generation` names
  the installed configuration: a restored database gets a fresh one before it is installed."""
  id = CharField(primary_key=True, default=new_id)
  state_generation = CharField(default=new_id)


class Worker(BaseModel):
  hostname = CleanCharField(primary_key=True)
  # Its internal names are under `<subdomain>.int.<domain>`.
  subdomain = LabelField()
  # Its removal was asked for: the row stays until the removal has cleaned up after it.
  removing = BooleanField(default=False)
  # It runs builds and serves a registry.
  builds = BooleanField(default=False)
  # Tailscale's ID of its machine, which a new name leaves as it is; empty until its first setup when it was added
  # without one.
  node_id = CharField(null=True, unique=True)

  class Meta:
    indexes = ((("subdomain",), True),)


class GlobalEnv(BaseModel):
  """The env every project and application can refer to (`values/references.py`): one row."""
  id = IntegerField(primary_key=True, default=1, constraints=[Check("id = 1")])
  env = EncryptedKeyValueField(null=True, verbose_name="Environment variables")


class Project(BaseModel):
  name = AlphaNumericField(primary_key=True)
  label = CharField()
  description = CharField(null=True)
  env = EncryptedKeyValueField(null=True, verbose_name="Environment variables")
  application_count = IntegerField(default=0, constraints=[Check("application_count >= 0")])


class Application(BaseModel):
  project = ForeignKeyField(Project, backref="applications", on_delete="RESTRICT")
  name = AlphaNumericField()
  label = CharField()
  description = CharField(null=True)
  type = ChoiceField(("docker", "git"), default="docker")
  image = CharField(null=True)
  repo = CharField(null=True)
  path = CharField(default="Dockerfile")
  env = EncryptedKeyValueField(null=True, verbose_name="Environment variables")
  args = EncryptedKeyValueField(null=True, verbose_name="Build arguments")
  build_secrets = EncryptedKeyValueField(null=True, verbose_name="Build secrets")
  command = CharField(null=True)
  container_count = IntegerField(default=0, constraints=[Check("container_count >= 0")])
  response_headers = JSONField(null=True)
  # Null runs the image's own health check (`validate_health_check`).
  health_check = JSONField(null=True)
  # Null for no limit (`validate_memory_limit`, `validate_cpu_limit`).
  memory_limit_mb = IntegerField(null=True)
  cpu_limit = FloatField(null=True)
  # Its containers deploy `sleep` in place of the application, for fixing their volumes (`containers/rendering.py`).
  emergency_mode = BooleanField(default=False)

  class Meta:
    indexes = ((("project", "name"), True),)


class Container(BaseModel):
  id = CharField(primary_key=True, default=new_id)
  application = ForeignKeyField(Application, backref="containers", on_delete="RESTRICT")
  worker = ForeignKeyField(Worker, backref="containers")
  # What the user last asked of it that has not reached its outcome: a restart resumes it. Not its status.
  intent = ChoiceField(("deploy", "stop", "delete"), null=True)
  # Written and cleared with the intent: the id of the task that does it, and for a Deploy the input fingerprint and any
  # Git build ID.
  intent_params = JSONField(null=True)

  class Meta:
    indexes = ((("application", "worker"), True),)


class Build(BaseModel):
  """A build of an application's image on a build worker, for a Deploy, by its task's id: what its worker's registry
  holds once it succeeded (`digest`, tagged `<application id>:<sha>-<build_hash>`), and its history. Gone with its
  application or its worker, whose registry goes with it."""
  task_id = CharField(primary_key=True)
  application = ForeignKeyField(Application, backref="builds", on_delete="CASCADE")
  worker = ForeignKeyField(Worker, backref="registry_builds", on_delete="CASCADE")
  # The ref asked for (empty for the repository's default branch), and the commit it resolved to.
  ref = CharField()
  sha = CharField(null=True)
  digest = CharField(null=True)
  build_hash = CharField()
  status = ChoiceField(("running", "succeeded", "failed", "cancelled", "interrupted"))
  reason = CharField(null=True)
  started_at = DateTimeField()
  finished_at = DateTimeField(null=True)
  repo = CharField(null=True)


class Domain(BaseModel):
  """A name of one container, which it routes to on `port`, deleted with it: public `<name>.<domain>`, or internal or
  TCP `<name>.<subdomain>.int.<domain>` under its namespace worker's subdomain, its container's worker. `service`
  groups names for discovery, apart for each namespace (public, or internal and TCP), and `pool` is a subgroup of a
  service."""
  id = CharField(primary_key=True, default=new_id)
  name = LabelField()
  type = ChoiceField(("internal", "public", "tcp"), default="internal")
  port = IntegerField(constraints=[Check("port BETWEEN 1 AND 65535")])
  container = ForeignKeyField(Container, backref="domains", on_delete="CASCADE")
  namespace_worker = ForeignKeyField(Worker, backref="domains", null=True, on_delete="RESTRICT")
  service = LabelField(null=True)
  pool = LabelField(null=True)
  cors_origins = OriginListField(null=True)


# A name once among the public domains, and once per worker among the internal and TCP ones.
Domain.add_index(Domain.index(Domain.name, SQL("coalesce(namespace_worker_id, '')"), unique=True,
                              name="domain_name_namespace_worker"))


class DomainCaller(BaseModel):
  """An application allowed to call an internal or TCP domain from its containers' networks, gone with either."""
  domain = ForeignKeyField(Domain, backref="callers", on_delete="CASCADE")
  application = ForeignKeyField(Application, backref="calls", on_delete="CASCADE")

  class Meta:
    indexes = ((("domain", "application"), True),)


class Volume(BaseModel):
  id = CharField(primary_key=True, default=new_id)
  name = AlphaNumericField()
  path = CharField()
  backup_schedule = JSONField(null=True)
  backup_command = CharField(null=True)
  restore_command = CharField(null=True)
  application = ForeignKeyField(Application, backref="volumes", on_delete="CASCADE")

  class Meta:
    indexes = ((("application", "name"), True),)


class File(BaseModel):
  """A file the application's containers mount read-only at `path`, its content's references filled in at each deploy."""
  id = CharField(primary_key=True, default=new_id)
  path = CharField()
  content = EncryptedTextField()
  application = ForeignKeyField(Application, backref="files", on_delete="CASCADE")

  class Meta:
    indexes = ((("application", "path"), True),)


EVENT_TRANSITIONS = ("admitted", "rejected", "succeeded", "failed", "interrupted", "recovered", "recovery_failed",
                     "verified", "observed")


class BaseEvent(BaseModel):
  """A step of an operation on a resource, or an observed change of it: history, never what decides what runs.
  Deleting the resource clears its link; `subject_id` and the context beside it keep what it was."""
  subject_id = CharField()
  operation_id = CharField(null=True, index=True)
  transition = ChoiceField(EVENT_TRANSITIONS)
  reason = JSONField(null=True)
  task_id = CharField(null=True)
  dedupe_key = CharField(null=True, unique=True)

  class Meta:
    indexes = ((("created_at",), False),)


class ContainerEvent(BaseEvent):
  container = ForeignKeyField(Container, backref="events", null=True, on_delete="SET NULL")
  action = ChoiceField(("deploy", "stop", "delete", "backup_stopped", "backup_live", "backup_preserve",
                        "backup_live_automatic", "restore_stopped", "restore_live", "reset", "health", "reboot_start"))
  application_name = CharField()
  worker_hostname = CharField()

  class Meta:
    table_name = "container_event"


class WorkerEvent(BaseEvent):
  worker = ForeignKeyField(Worker, backref="events", null=True, on_delete="SET NULL")
  action = ChoiceField(("add", "remove", "configure", "infrastructure", "repair", "reboot", "connectivity", "readiness",
                        "ownership", "registry_cleanup", "prune", "tmp_cleanup", "certificates"))

  class Meta:
    table_name = "worker_event"


class Notification(BaseModel):
  type = ChoiceField(("info", "success", "warning", "error"), default="info")
  content = CharField()
  link = CharField(null=True)
  key = CharField(null=True)  # the operation and its subject's ids, joined by ":"

  class Meta:
    indexes = ((("created_at",), False),)


class Backup(BaseModel):
  id = CharField(primary_key=True, default=new_id)
  type = ChoiceField(("platform", "application"), default="platform")
  s3_path = CharField()
  # The store it was written to (`S3Session.identity`): a backup is reached only through that store.
  storage_id = CharField()
  # Not foreign keys: a backup outlives its project, application, volume and container.
  source_project_name = CharField(null=True)
  source_application_name = CharField(null=True)
  source_volume_id = CharField(null=True)
  source_volume_name = CharField(null=True)
  container_id = CharField(null=True)
  worker_hostname = CharField(null=True)
  # One row per slot: the instant it was taken for, its schedule's when `automatic`.
  slot_at = DateTimeField(null=True)
  automatic = BooleanField(default=False)
  # Of a volume's: its files as they were, or by its backup command.
  method = ChoiceField(("files", "command"), null=True)
  # The archive's bytes in the store; none until it is known.
  size = IntegerField(null=True)
  status = ChoiceField(("running", "succeeded", "failed", "cancelled", "interrupted", "corrupted"), default="succeeded")
  reason = CharField(null=True)
  note = CharField(null=True)
  # Deleted by the user: hidden, and its slot stays taken.
  deleted_at = DateTimeField(null=True)


# A task that was asked for and not ended yet, and one that ended: `interrupted` when nobody knows how.
TASK_OPEN = ("queued", "running")
TASK_ENDED = ("completed", "failed", "cancelled", "interrupted")


class Task(BaseModel):
  # The queue's tasks, each stored as it is accepted, starts and ends, or only if it fails (`Store`). What runs and waits is decided from the queue's memory, never from here.
  # `created_at` is when the task was queued.
  task_id = CharField(primary_key=True)
  name = CharField()
  scopes = JSONField(null=True)
  params = JSONField(null=True)
  labels = JSONField(null=True)
  executor = CharField()
  status = ChoiceField((*TASK_OPEN, *TASK_ENDED))
  started_at = DateTimeField(null=True)  # none for a task that ended before it started
  finished_at = DateTimeField(null=True)  # none while it is open; of an interrupted one, when Sage found it

  class Meta:
    # The purge, then the history and the open tasks (no `finished_at`), and the history by status and by name.
    indexes = ((("created_at",), False), (("finished_at",), False), (("status", "finished_at"), False), (("name", "finished_at"), False))
