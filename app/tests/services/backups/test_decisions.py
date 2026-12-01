from datetime import datetime, timedelta

import pytest

from services.backups.decisions import platform_restore_refusal, slot_due

SLOT, BUFFER = datetime(2026, 1, 2, 3, 0), timedelta(minutes=5)


def test_a_slot_without_a_backup_is_due():
  assert slot_due([], SLOT, BUFFER)


@pytest.mark.parametrize("offset, held", [(-5, True), (-4, True), (0, True), (5, True), (-6, False), (6, False)])
def test_any_backup_within_the_buffer_holds_it(offset, held):
  assert slot_due([SLOT + timedelta(minutes=offset)], SLOT, BUFFER) is not held


def test_one_backup_within_the_buffer_among_others_outside_holds_it():
  assert not slot_due([SLOT - timedelta(minutes=9), SLOT + timedelta(minutes=2), SLOT + timedelta(minutes=9)], SLOT, BUFFER)


@pytest.mark.parametrize("key, refusal", [
    ("base/backups/platform/20260102_030405_4444444444444444_0.3.0_4.db.enc", "A backup from a later version of Sage can't be restored."),
    ("base/backups/platform/20260102_030405_4444444444444444_0.2.0_3.db.enc", None),
    ("base/backups/platform/20260102_030405_4444444444444444_0.1.3_0.db.enc", None),
], ids=["a later schema", "this one", "an earlier one"])
def test_a_platform_backup_restores_unless_a_later_sage_took_it(key, refusal):
  assert platform_restore_refusal(key, 3) == refusal
