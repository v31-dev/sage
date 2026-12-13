import contextlib
import importlib
import logging
import os
import sqlite3
from pathlib import Path

import pytest

import config
from services.db import encryption
from services.db.database import Database
from services.db.migration_log import migration_runs
from services.db.models import Build, Container, Domain, DomainCaller, Worker
from services.db.models import db as database

T = "2026-01-01 00:00:00"


def application(id, name):
  return ("INSERT INTO application (id, created_at, updated_at, project_id, name, label, description, type, image, repo, "
          "path, env, args, build_secrets, command, container_count, response_headers, health_check, memory_limit_mb, "
          f"cpu_limit, emergency_mode) VALUES ({id}, '{T}', '{T}', 'shop', '{name}', '{name}', NULL, 'docker', 'nginx', "
          "NULL, 'Dockerfile', NULL, NULL, NULL, NULL, 1, NULL, NULL, NULL, NULL, 0)")


def domain(id, name, type, port, container, namespace):
  return (f"INSERT INTO domain VALUES ('{id}', '{T}', '{T}', '{name}', '{type}', {port}, '{container}', "
          f"{namespace and repr(namespace) or 'NULL'}, NULL, NULL, NULL)")


ROWS = [
    f"INSERT INTO instance VALUES ('aaaaaaaaaaaaaaaa', '{T}', '{T}', 'bbbbbbbbbbbbbbbb')",
    f"INSERT INTO project VALUES ('shop', '{T}', '{T}', 'Shop', NULL, NULL, 2)",
    application(3, "web"), application(4, "db"),
    f"INSERT INTO worker VALUES ('w1', '{T}', '{T}', 'red', 0)",
    f"INSERT INTO worker VALUES ('w2', '{T}', '{T}', 'blue', 1)",
    f"INSERT INTO container VALUES ('c1', '{T}', '{T}', 3, 'w1', 'deploy')",
    f"INSERT INTO container VALUES ('c2', '{T}', '{T}', 4, 'w2', NULL)",
    domain("d1", "registry", "internal", 5000, "c1", "w1"),
    domain("d2", "registry", "tcp", 5432, "c2", "w2"),
    domain("d3", "registry", "public", 80, "c1", None),
    domain("d4", "shop", "internal", 8080, "c1", "w1"),
    f"INSERT INTO domaincaller VALUES (1, '{T}', '{T}', 'd1', 4)",
    f"INSERT INTO domaincaller VALUES (2, '{T}', '{T}', 'd4', 4)",
]


def populate():
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    file.executescript((Path(__file__).parent / "schemas" / "schema_7.sql").read_text() + "PRAGMA user_version = 7;")
    for row in ROWS:
      file.execute(row)
    file.commit()


@pytest.fixture
def cipher(monkeypatch):
  monkeypatch.setattr(encryption, "_cipher", None)
  encryption.initialize_encryption(os.environ["ENCRYPTION_KEY"])


@pytest.fixture
def migrated(data_dir, cipher, caplog):
  """A database at version 7 with internal, TCP and public domains named `registry`, after this version's boot."""
  caplog.set_level(logging.INFO)
  populate()
  Database()
  yield database
  database.close()


def test_every_worker_comes_through_without_builds(migrated):
  assert [(row.hostname, row.subdomain, row.removing, row.builds) for row in Worker.select().order_by(Worker.hostname)] == [
      ("w1", "red", False, False), ("w2", "blue", True, False)]


def test_builds_start_with_no_rows_and_each_intent_is_kept_without_params(migrated):
  assert Build.select().count() == 0
  assert [(row.id, row.intent, row.intent_params) for row in Container.select().order_by(Container.id)] == [
      ("c1", "deploy", None), ("c2", None, None)]


def test_the_internal_and_tcp_domains_named_registry_go_with_their_callers_and_the_others_stay(migrated):
  assert [(row.id, row.name, row.type) for row in Domain.select().order_by(Domain.id)] == [
      ("d3", "registry", "public"), ("d4", "shop", "internal")]
  assert [(row.domain_id, row.application_id) for row in DomainCaller.select()] == [("d4", 4)]


def test_each_deleted_domain_is_an_action_to_add_it_again_under_another_name(migrated):
  [run] = migration_runs()
  assert [line["message"] for line in run["lines"] if line["level"] == "CRITICAL"] == [
      "Sage - The internal domain [registry.red.int.example.test] (port [5000]) of [shop-web] was deleted by this "
      "upgrade: `registry` under a worker's subdomain is now the name of its registry when it runs builds. Add it again "
      "under another name on the card of its container, on its application's page, and point its clients at the new "
      "name.",
      "Sage - The tcp domain [registry.blue.int.example.test] (port [5432]) of [shop-db] was deleted by this upgrade: "
      "`registry` under a worker's subdomain is now the name of its registry when it runs builds. Add it again under "
      "another name on the card of its container, on its application's page, and point its clients at the new name."]


def test_the_run_says_what_it_changed_with_the_ids(migrated):
  [run] = migration_runs()
  messages = [line["message"] for line in run["lines"]]
  assert "Workers get builds, off for every worker." in messages
  assert "Builds get their table, and containers their intent's params, none." in messages
  assert [message for message in messages if message.startswith("Deleted the")] == [
      "Deleted the internal domain [registry.red.int.example.test] ([d1]) of [shop-web] on worker [w1]: `registry` is "
      "now the name of a build worker's registry.",
      "Deleted the tcp domain [registry.blue.int.example.test] ([d2]) of [shop-db] on worker [w2]: `registry` is now "
      "the name of a build worker's registry."]


def test_a_failure_in_the_step_leaves_the_database_at_version_7_as_it_was(data_dir, cipher, monkeypatch):
  populate()
  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    before = file.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall()

  def broken(name):
    raise RuntimeError(f"{name} is not set")
  monkeypatch.setattr(importlib.import_module("services.db.migrations.from_schema_7"), "get_env", broken)
  with pytest.raises(Exception, match="its migration step 8 failed .*DOMAIN is not set"):
    Database()
  database.close()

  with contextlib.closing(sqlite3.connect(config.DB_PATH)) as file:
    assert file.execute("SELECT type, name, sql FROM sqlite_master ORDER BY name").fetchall() == before
    assert file.execute("SELECT count(*) FROM domain").fetchone()[0] == 4
    assert file.execute("SELECT count(*) FROM domaincaller").fetchone()[0] == 2
    assert file.execute("PRAGMA user_version").fetchone()[0] == 7
