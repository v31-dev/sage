import { it } from 'vitest'

export const itWhileBlocked = it.each(['paused', 'stopping'] as const)
