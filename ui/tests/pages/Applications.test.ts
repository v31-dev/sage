import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import { beforeEach, expect, it, vi } from 'vitest'
import Applications from '@/pages/Applications'
import ProjectCard from '@/pages/Applications/ProjectCard.vue'
import CloneDialog from '@/components/CloneDialog.vue'
import ExportDialog from '@/components/ExportDialog.vue'
import { fetchProjects, type ApplicationSummary, type ProjectPage } from '@/services/api'

vi.mock('@/services/api', async importOriginal => ({
  ...(await importOriginal<typeof import('@/services/api')>()),
  fetchProjects: vi.fn(),
}))

function application(
  name: string,
  active: number,
  total: number,
  overrides: Partial<ApplicationSummary> = {}
): ApplicationSummary {
  return {
    id: 1,
    name,
    label: name.toUpperCase(),
    description: `${name} notes`,
    type: 'docker',
    image: 'nginx:latest',
    repo: null,
    container_count: total,
    active_count: active,
    created_at: '2026-01-01T12:00:00',
    updated_at: '2026-01-01T12:00:00',
    ...overrides,
  }
}

function project(name: string, applications: ApplicationSummary[]): ProjectPage {
  return {
    name,
    label: `${name} label`,
    description: `${name} description`,
    env: null,
    application_count: applications.length,
    created_at: '2026-01-01T12:00:00',
    updated_at: '2026-01-01T12:00:00',
    applications,
  }
}

const projects = [
  project('shop', [
    application('web', 1, 2),
    application('api', 0, 0, { type: 'git', image: null, repo: 'https://github.com/org/api' }),
  ]),
  project('empty', []),
]

async function mountPage(path = '/applications') {
  setActivePinia(createPinia())
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/applications', component: Applications },
      { path: '/applications/:projectId/:appId', component: { template: '<div />' } },
    ],
  })
  await router.push(path)
  await router.isReady()
  return {
    router,
    wrapper: mount(Applications, { global: { plugins: [router] } }),
  }
}

function deleteButton(card: ReturnType<ReturnType<typeof mount>['findComponent']>) {
  return card.findAll('button').find(button => button.attributes('aria-label') === 'Delete')!
}

beforeEach(() => {
  vi.spyOn(console, 'error').mockImplementation(() => {})
  vi.mocked(fetchProjects).mockReset().mockResolvedValue(structuredClone(projects))
})

it('shows each project with its own applications, source, links, and active counts', async () => {
  const { wrapper } = await mountPage()
  await flushPromises()
  const cards = wrapper.findAllComponents(ProjectCard)
  const [shop, empty] = cards.map(card => card.text())

  expect(shop).toContain('shop label')
  expect(shop).toContain('shop description')
  expect(cards[0]!.get('[data-name]').text()).toBe('shop')
  expect(shop).toContain('WEB')
  expect(shop).toContain('nginx:latest')
  expect(shop).toContain('https://github.com/org/api')
  expect(shop).toContain('1 of 2 active')
  expect(shop).toContain('No containers')
  expect(empty).toContain('No applications')
  expect(empty).not.toContain('WEB')
  expect(cards[0]!.find('a').attributes('href')).toBe('/applications/shop/web')
})

it('allows deleting only a project with no applications', async () => {
  const { wrapper } = await mountPage()
  await flushPromises()
  const [shop, empty] = wrapper.findAllComponents(ProjectCard)

  expect(deleteButton(shop!).attributes('disabled')).toBeDefined()
  expect(deleteButton(empty!).attributes('disabled')).toBeUndefined()
})

it("shows a project's New Application, Edit, Delete and more actions as icons, in that order", async () => {
  const { wrapper } = await mountPage()
  await flushPromises()
  const header = wrapper.findAllComponents(ProjectCard)[0]!.get('[data-slot=card-action]')

  expect(
    header.findAll('button').map(button => [button.text(), button.attributes('aria-label')])
  ).toEqual([
    ['', 'New Application'],
    ['', 'Edit'],
    ['', 'Delete'],
    ['', 'More actions'],
  ])
})

it('filters by search text and by ?project= query parameter with clear controls', async () => {
  const { wrapper, router } = await mountPage('/applications?project=shop')
  await flushPromises()

  expect(wrapper.find('[data-project-filter]').text()).toContain('Project: shop')
  expect(wrapper.findAllComponents(ProjectCard)).toHaveLength(1)

  // Search narrows to the matching application inside the project.
  const search = wrapper.get('input[aria-label="Filter projects and applications"]')
  await search.setValue('github.com/org/api')
  expect(wrapper.findAllComponents(ProjectCard)).toHaveLength(1)
  expect(wrapper.text()).toContain('API')
  expect(wrapper.text()).not.toContain('WEB')

  // Unmatched search shows filtered empty state and Clear filters resets both search and query.
  await search.setValue('nonexistent')
  expect(wrapper.text()).toContain('No matching projects or applications')
  await wrapper.get('[data-page-state="empty"] button').trigger('click')
  await flushPromises()

  expect(router.currentRoute.value.query.project).toBeUndefined()
  expect(wrapper.findAllComponents(ProjectCard)).toHaveLength(2)
})

it('keeps every project application in Export and Clone choices while searching', async () => {
  const { wrapper } = await mountPage()
  await flushPromises()

  const search = wrapper.get('input[aria-label="Filter projects and applications"]')
  await search.setValue('github.com/org/api')
  await flushPromises()

  // Only the matching application card is visible.
  const card = wrapper.getComponent(ProjectCard)
  expect(card.text()).toContain('API')
  expect(card.text()).not.toContain('WEB')

  // Both Export and Clone still receive all project members.
  const exportDialog = card.getComponent(ExportDialog)
  const cloneDialog = card.getComponent(CloneDialog)
  expect(exportDialog.props('applications')?.map(app => app.name)).toEqual(['web', 'api'])
  expect(cloneDialog.props('applications')?.map(app => app.name)).toEqual(['web', 'api'])
})

it('shows an empty state when there are no projects', async () => {
  vi.mocked(fetchProjects).mockResolvedValueOnce([])
  const { wrapper } = await mountPage()
  await flushPromises()

  expect(wrapper.text()).toContain('No projects yet')
})

it('shows an error state with retry when loading fails', async () => {
  vi.mocked(fetchProjects).mockRejectedValueOnce(new Error('Database offline'))
  const { wrapper } = await mountPage()
  await flushPromises()

  expect(wrapper.text()).toContain('Failed to load applications')
  expect(wrapper.text()).toContain('Database offline')

  vi.mocked(fetchProjects).mockResolvedValueOnce(structuredClone(projects))
  await wrapper.get('[data-page-state="error"] button').trigger('click')
  await flushPromises()

  expect(wrapper.findAllComponents(ProjectCard)).toHaveLength(2)
})

it('keeps the newer list when an older reload answers after it', async () => {
  const { wrapper } = await mountPage()
  await flushPromises()
  let answerOlder: (rows: ProjectPage[]) => void = () => {}
  vi.mocked(fetchProjects)
    .mockReturnValueOnce(new Promise(resolve => (answerOlder = resolve)))
    .mockResolvedValueOnce([project('newer', [])])

  const card = wrapper.findComponent(ProjectCard)
  card.vm.$emit('changed')
  card.vm.$emit('changed')
  await flushPromises()

  answerOlder([project('older', [])])
  await flushPromises()

  expect(wrapper.text()).toContain('newer label')
  expect(wrapper.text()).not.toContain('older label')
})
