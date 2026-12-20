import { enableAutoUnmount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach } from 'vitest'

// Every component a test mounts goes away after it, so its watchers, topics and timers can't answer the next test.
enableAutoUnmount(afterEach)
beforeEach(() => {
  setActivePinia(createPinia())
})
