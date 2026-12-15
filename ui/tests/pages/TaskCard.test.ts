import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { duration } from '@/lib/tasks'
import { formatDate } from '@/lib/utils'
import TaskCard from '@/pages/Tasks/TaskCard.vue'
import type { FinishedTask } from '@/services/api'

const at = (minute: number) => `2026-01-01T12:${String(minute).padStart(2, '0')}:00`

const finished: FinishedTask = {
  task_id: 'f1',
  name: 'deploy',
  scopes: ['worker:w1'],
  params: {},
  labels: { application: 'shop / web' },
  executor: 'app',
  status: 'completed',
  created_at: at(0),
  started_at: at(1),
  updated_at: at(3),
  finished_at: at(3),
}

function card(task: FinishedTask) {
  return mount(TaskCard, {
    props: { task, section: 'finished' },
    global: { stubs: { TaskLogsButton: true } },
  })
}

const headings = (wrapper: ReturnType<typeof card>) =>
  wrapper.findAll('label').map(label => label.text())

describe('the task card', () => {
  beforeEach(() => setActivePinia(createPinia()))

  it('lists scopes, then labels, then the times last, as the table does', () => {
    const wrapper = card(finished)

    expect(headings(wrapper)).toEqual(['Task ID', 'Name', 'Executor', 'Scopes', 'Labels', 'Times'])
    expect(wrapper.get('[data-labels] dt').text()).toBe('application')
    expect(wrapper.get('[data-labels] dd').text()).toBe('shop / web')
    expect(wrapper.get('[data-times]').text()).toContain(formatDate(at(3)))
    expect(wrapper.get('[data-durations]').text().replace(/\s+/g, ' ')).toBe(
      `Waited ${duration(at(0), at(1))} · Ran ${duration(at(1), at(3))}`
    )
  })

  it('leaves out the labels when the task has none', () => {
    const wrapper = card({ ...finished, labels: {} })

    expect(headings(wrapper)).toEqual(['Task ID', 'Name', 'Executor', 'Scopes', 'Times'])
  })
})
