import asyncio
import threading

import pytest

from utils.cancel import CancelToken, TaskCancelled, cancel_token, cancellable_sleep, check_cancelled, finish_on_stop, shield_cancel


def test_task_cancelled_is_base_exception():
  assert issubclass(TaskCancelled, BaseException)
  assert not issubclass(TaskCancelled, Exception)
  user = TaskCancelled()
  assert user.shutdown is False
  assert str(user) == "cancelled"
  shut = TaskCancelled(shutdown=True)
  assert shut.shutdown is True
  assert str(shut) == "interrupted by shutdown"


@pytest.mark.asyncio
async def test_cancel_token_first_cancel_wins():
  token = CancelToken(asyncio.get_running_loop())
  assert not token.cancelled
  assert not token.shutdown
  token.check()

  token.cancel()
  assert token.cancelled
  assert not token.shutdown
  with pytest.raises(TaskCancelled) as info:
    token.check()
  assert info.value.shutdown is False

  # A later shutdown cancel does not overwrite an earlier user cancel.
  token.cancel(shutdown=True)
  assert token.cancelled
  assert not token.shutdown
  with pytest.raises(TaskCancelled) as info:
    token.check()
  assert info.value.shutdown is False

  # And a later user cancel does not overwrite an earlier shutdown cancel.
  shut = CancelToken(asyncio.get_running_loop())
  shut.cancel(shutdown=True)
  assert shut.cancelled and shut.shutdown
  shut.cancel()
  assert shut.cancelled and shut.shutdown
  with pytest.raises(TaskCancelled) as info:
    shut.check()
  assert info.value.shutdown is True


@pytest.mark.asyncio
async def test_cancel_token_cross_thread_wakes_wait():
  token = CancelToken(asyncio.get_running_loop())

  def trigger():
    token.cancel(shutdown=True)

  thread = threading.Thread(target=trigger)
  thread.start()
  await asyncio.wait_for(token.wait(), 2)
  thread.join()
  assert token.cancelled
  assert token.shutdown


def test_cancel_on_closed_loop_does_not_raise():
  loop = asyncio.new_event_loop()
  token = CancelToken(loop)
  loop.close()
  token.cancel()
  assert token.cancelled


@pytest.mark.asyncio
async def test_cancel_token_nested_shield():
  token = CancelToken(asyncio.get_running_loop())
  token.cancel()
  with token.shield():
    assert token.shielded
    token.check()
    with token.shield():
      assert token.shielded
      token.check()
    assert token.shielded
    token.check()
  assert not token.shielded
  with pytest.raises(TaskCancelled):
    token.check()


@pytest.mark.asyncio
async def test_context_helpers_and_cancellable_sleep():
  # Without a bound token, helpers are no-ops / plain sleep.
  check_cancelled()
  with shield_cancel():
    check_cancelled()
  await cancellable_sleep(0.01)

  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    check_cancelled()
    await cancellable_sleep(0.01)

    async def cancel_soon():
      await asyncio.sleep(0.02)
      token.cancel()

    asyncio.create_task(cancel_soon())
    with pytest.raises(TaskCancelled) as info:
      await cancellable_sleep(5)
    assert info.value.shutdown is False

    # While shielded, check_cancelled and cancellable_sleep do not raise.
    with shield_cancel():
      check_cancelled()
      await cancellable_sleep(0.01)
  finally:
    cancel_token.reset(var)


@pytest.mark.asyncio
async def test_a_task_that_finishes_on_stop_is_only_cut_off_by_a_cancel():
  finish_on_stop()
  token = CancelToken(asyncio.get_running_loop())
  var = cancel_token.set(token)
  try:
    finish_on_stop()
    token.cancel(shutdown=True)
    check_cancelled()
    await cancellable_sleep(0.01)
    token.cancel()
    with pytest.raises(TaskCancelled) as info:
      check_cancelled()
    assert info.value.shutdown is False
  finally:
    cancel_token.reset(var)


@pytest.mark.asyncio
@pytest.mark.parametrize("shutdown", [True, False])
async def test_a_task_cancelled_before_it_would_finish_on_stop_is_cut_off_there(shutdown):
  token = CancelToken(asyncio.get_running_loop())
  token.cancel(shutdown=shutdown)
  var = cancel_token.set(token)
  try:
    with pytest.raises(TaskCancelled) as info:
      finish_on_stop()
    assert info.value.shutdown is shutdown
  finally:
    cancel_token.reset(var)
