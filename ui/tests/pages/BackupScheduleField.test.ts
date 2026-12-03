import { mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import BackupScheduleField, {
  describeBackupSchedule,
  localBackupSchedule,
} from '@/pages/Application/BackupScheduleField.vue'
import type { BackupSchedule } from '@/services/api'

const inline = { template: '<div><slot /></div>' }
const select = {
  props: ['modelValue'],
  emits: ['update:modelValue'],
  template: '<div data-select :data-value="modelValue"><slot /></div>',
}
const stubs = {
  Select: select,
  SelectTrigger: inline,
  SelectContent: inline,
  SelectValue: inline,
  SelectItem: { props: ['value'], template: '<div data-option>{{ value }}</div>' },
}

// The browser's zone: its name and how many minutes it is ahead of UTC today.
function inZone(timeZone: string, ahead: number) {
  vi.spyOn(Date.prototype, 'getTimezoneOffset').mockReturnValue(-ahead)
  vi.spyOn(Intl.DateTimeFormat.prototype, 'resolvedOptions').mockReturnValue({
    timeZone,
  } as Intl.ResolvedDateTimeFormatOptions)
}

afterEach(() => vi.restoreAllMocks())

describe('describeBackupSchedule', () => {
  it.each([
    [null, 'Not scheduled'],
    [{ every: 'hours', interval: 1, minute: 5 }, 'Every hour at :05 UTC'],
    [{ every: 'hours', interval: 6, minute: 15 }, 'Every 6 hours at :15 UTC'],
    [{ every: 'day', hour: 3, minute: 0 }, 'Daily at 03:00 AM UTC'],
    [{ every: 'day', hour: 0, minute: 0 }, 'Daily at 12:00 AM UTC'],
    [{ every: 'day', hour: 12, minute: 0 }, 'Daily at 12:00 PM UTC'],
    [{ every: 'week', weekday: 7, hour: 23, minute: 30 }, 'Weekly on Sunday at 11:30 PM UTC'],
    [{ every: 'month', day: 28, hour: 3, minute: 0 }, 'Monthly on day 28 at 03:00 AM UTC'],
  ] as [BackupSchedule | null, string][])('says %j as %s', (schedule, words) => {
    expect(describeBackupSchedule(schedule)).toBe(words)
  })
})

describe('localBackupSchedule', () => {
  it.each([
    [{ every: 'hours', interval: 6, minute: 15 }, 'at :45 past the hour, your time (Asia/Kolkata)'],
    [{ every: 'day', hour: 3, minute: 0 }, '08:30 AM your time (Asia/Kolkata)'],
    [{ every: 'day', hour: 22, minute: 0 }, '03:30 AM your time (Asia/Kolkata)'],
    [
      { every: 'week', weekday: 7, hour: 23, minute: 0 },
      'Monday 04:30 AM your time (Asia/Kolkata)',
    ],
    [{ every: 'month', day: 1, hour: 3, minute: 0 }, '08:30 AM your time (Asia/Kolkata)'],
    [{ every: 'day', hour: 6, minute: 30 }, '12:00 PM your time (Asia/Kolkata)'],
    [{ every: 'day', hour: 18, minute: 30 }, '12:00 AM your time (Asia/Kolkata)'],
    [
      { every: 'month', day: 28, hour: 20, minute: 0 },
      'the next day at 01:30 AM your time (Asia/Kolkata)',
    ],
  ] as [BackupSchedule, string][])('gives %j at UTC+5:30 as %s', (schedule, words) => {
    inZone('Asia/Kolkata', 330)
    expect(localBackupSchedule(schedule)).toBe(words)
  })

  it('names the day before and the weekday before when the browser is behind UTC', () => {
    inZone('America/New_York', -300)
    expect(localBackupSchedule({ every: 'month', day: 1, hour: 0, minute: 0 })).toBe(
      'the day before at 07:00 PM your time (America/New_York)'
    )
    expect(localBackupSchedule({ every: 'week', weekday: 1, hour: 2, minute: 0 })).toBe(
      'Sunday 09:00 PM your time (America/New_York)'
    )
  })

  it('says nothing without a schedule or in a browser on UTC', () => {
    inZone('Asia/Kolkata', 330)
    expect(localBackupSchedule(null)).toBeNull()
    inZone('UTC', 0)
    expect(localBackupSchedule({ every: 'day', hour: 3, minute: 0 })).toBeNull()
  })
})

describe('BackupScheduleField', () => {
  function setup(schedule: BackupSchedule | null) {
    const wrapper = mount(BackupScheduleField, {
      props: {
        id: 'backup',
        modelValue: schedule,
        'onUpdate:modelValue': (value: BackupSchedule | null) =>
          wrapper.setProps({ modelValue: value }),
      },
      global: { stubs },
    })
    return wrapper
  }

  const repeat = (wrapper: ReturnType<typeof setup>) => wrapper.findAllComponents(select)[0]!

  it('offers no schedule and each kind', () => {
    const options = repeat(setup(null))
      .findAll('[data-option]')
      .map(option => option.text())
    expect(options).toEqual(['none', 'hours', 'day', 'week', 'month'])
  })

  it('prefills the kind it is given', async () => {
    const wrapper = setup(null)
    await repeat(wrapper).vm.$emit('update:modelValue', 'hours')
    expect(wrapper.props('modelValue')).toEqual({ every: 'hours', interval: 1, minute: 0 })
    await repeat(wrapper).vm.$emit('update:modelValue', 'month')
    expect(wrapper.props('modelValue')).toEqual({ every: 'month', day: 1, hour: 0, minute: 0 })
  })

  it('keeps the time between daily, weekly and monthly', async () => {
    const wrapper = setup({ every: 'day', hour: 3, minute: 15 })
    await repeat(wrapper).vm.$emit('update:modelValue', 'week')
    expect(wrapper.props('modelValue')).toEqual({ every: 'week', weekday: 1, hour: 3, minute: 15 })
  })

  it('takes a time in UTC from its time field', async () => {
    const wrapper = setup({ every: 'day', hour: 3, minute: 0 })
    await wrapper.find('input[type="time"]').setValue('08:30')
    expect(wrapper.props('modelValue')).toEqual({ every: 'day', hour: 8, minute: 30 })
  })

  it('clears the schedule with none', async () => {
    const wrapper = setup({ every: 'hours', interval: 6, minute: 15 })
    await repeat(wrapper).vm.$emit('update:modelValue', 'none')
    expect(wrapper.props('modelValue')).toBeNull()
  })

  it('shows the time in the browser beside the UTC one', () => {
    inZone('Asia/Kolkata', 330)
    expect(setup({ every: 'day', hour: 3, minute: 0 }).text()).toContain(
      '08:30 AM your time (Asia/Kolkata)'
    )
  })
})
