import { request } from '@/lib/api'
import { saveJson } from '@/lib/utils'
import type { Fields } from './_common'
import type { ApplicationExport, ApplicationSummary } from './applications'

export interface Project {
  name: string
  label: string
  description: string | null
  env: string | null
  application_count: number
  created_at: string
  updated_at: string
}

// A project with its applications' summaries, by name.
export interface ProjectPage extends Project {
  applications: ApplicationSummary[]
}

export interface ProjectExportFile {
  sage: string
  kind: 'project'
  project: Pick<Project, 'name' | 'label' | 'description' | 'env'> & {
    applications: ApplicationExport[]
  }
}

// The env every project and application can refer to as `${global.KEY}`.
export interface GlobalEnv {
  env: string | null
  updated_at: string
}

export const fetchGlobalEnv = () => request<GlobalEnv>('GET', '/env/')

export const updateGlobalEnv = (data: Fields) => request<GlobalEnv>('PUT', '/env/', { body: data })

export const fetchProjects = () => request<ProjectPage[]>('GET', '/projects/')

export const fetchProject = (name: string) => request<ProjectPage>('GET', `/projects/${name}`)

export const createProject = (data: Fields) =>
  request<Project>('POST', '/projects/', { body: data })

export const updateProject = (name: string, data: Fields) =>
  request<Project>('PUT', `/projects/${name}`, { body: data })

export const deleteProject = (name: string) => request<unknown>('DELETE', `/projects/${name}`)

// A new project named from `label`, a copy of this one with the applications named, or all of them when none is.
export const cloneProject = (name: string, data: { label: string; applications: string[] }) =>
  request<Project>('POST', `/projects/${name}/clone`, { body: data })

// A new project from an export file (`file`), named from `label`.
export const importProject = (data: Fields) =>
  request<Project>('POST', '/projects/import', { body: data })

// With the applications named, or all of them when none is; saved as `<project>.json`.
export const exportProject = async (name: string, applications: string[]) =>
  saveJson(
    `${name}.json`,
    await request<ProjectExportFile>('GET', `/projects/${name}/export`, { query: { applications } })
  )
