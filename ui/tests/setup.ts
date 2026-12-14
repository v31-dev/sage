import { enableAutoUnmount } from '@vue/test-utils'
import { afterEach } from 'vitest'

// Every component a test mounts goes away after it, so its watchers, topics and timers can't answer the next test.
enableAutoUnmount(afterEach)
