import { describe, expect, it } from 'vitest'
import { taskSummary } from '@/lib/tasks'

describe('taskSummary', () => {
  it('names a task in words, followed by what it acts on', () => {
    expect(
      taskSummary({ name: 'deploy_container', labels: { Application: 'shop / web', Worker: 'w1' } })
    ).toBe('Deploy container · shop / web · w1')
  })

  it('names a task that acts on nothing in particular by its name alone', () => {
    expect(taskSummary({ name: 'observe_workers', labels: {} })).toBe('Observe workers')
  })
})
