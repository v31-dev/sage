import type { Container, ContainerTarget } from '@/services/api'

// A container as the manager sends it: active and current, its runtime running, nothing queued; `overrides` over it.
export function container(overrides: Partial<Container> = {}): Container {
  const id = overrides.id ?? 'c1'
  const hostname = overrides.worker?.hostname ?? 'w1'
  return {
    id,
    worker: { hostname, subdomain: 'red' },
    application: { name: 'web', label: 'Web', project: { name: 'demo', label: 'Demo' } },
    view: { headline: 'active', config: 'current', reason: null, detail: null },
    target: { kind: 'present', record: null },
    restore_incident: null,
    restore_acknowledgement_refusal: null,
    runtime: {
      knowledge: 'known',
      reading: {
        state: 'running',
        deployment_id: 'd1',
        health: null,
        exit_code: null,
        oom_killed: false,
        failing_streak: null,
      },
    },
    live: null,
    queued: [],
    domains: [],
    scope: `worker:${hostname}:workload:container:${id}`,
    shell_command:
      'tailscale ssh root@w1 -t \'docker exec -it -e TMOUT=900 sage-c1 sh -c "command -v bash >/dev/null && exec bash || exec sh"\'',
    created_at: '2026-01-01T00:00:00',
    updated_at: '2026-01-01T00:00:00',
    ...overrides,
  }
}

// The target of a container deployed and then left `runtimeGoal` by a succeeded action.
export function deployedTarget(runtimeGoal: 'running' | 'stopped'): ContainerTarget {
  const at = '2026-01-01T00:00:00'
  return {
    kind: 'present',
    record: {
      applied: { deployment_id: 'd1', config_hash: 'h1', committed_at: at },
      settled: { runtime_goal: runtimeGoal, result: 'succeeded', committed_at: at },
    },
  }
}
