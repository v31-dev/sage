import { request } from '@/lib/api'
import { applicationPath, download } from './_common'

// Where a backup is: being taken, taken (`succeeded`), or not taken for the row's `reason`.
export type BackupState = 'running' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted'

export const BACKUP_NOTE_MAX_LENGTH = 500

// A backup in the configured store (`storage_id`): the platform's, or a volume's (`application`), with the volume's id
// and the name it had when it was taken, and the container and worker it was taken from. One per slot: the
// schedule's (`automatic`) or a request's, and whether it is being deleted or having its note saved. A platform backup
// names the release and database version that took it, and why it can't be restored, if it can't. One with a
// `worker_hostname` is the copy found on that worker instead, which can only be restored.
export interface Backup {
  id: string
  type: 'platform' | 'application'
  s3_path: string
  storage_id: string
  source_volume_id: string | null
  source_volume_name: string | null
  container_id: string | null
  worker_hostname: string | null
  application: number | null
  slot_at: string | null
  automatic: boolean
  status: BackupState
  deleting: boolean
  saving_note: boolean
  note: string | null
  reason: string | null
  created_at: string
  updated_at: string
  release: string | null
  schema_version: number | null
  restore_refusal: string | null
}

export function backupBusyReason(backup: Backup) {
  if (backup.deleting) return 'This backup is being deleted.'
  if (backup.status === 'running') return 'This backup is still running.'
  return undefined
}

export interface BackupStatus {
  platform_backup_in_progress: boolean
  discovery_in_progress: boolean
  worker_discovery_in_progress: boolean
  clear_in_progress: boolean
  // Whether there is any worker or project: a Sage without one can be restored from a copy on a worker.
  configured: boolean
}

// The platform backups, newest first.
export const fetchBackups = () => request<Backup[]>('GET', '/backups/')

export const fetchBackupStatus = () =>
  request<BackupStatus>('GET', '/backups/platform_backup_status')

export const createBackup = (note?: string | null) =>
  request<{ task_id: string }>('POST', '/backups/', note ? { body: { note } } : undefined)

export const updateBackupNote = (id: string, note: string | null) =>
  request<{ task_id: string }>('PUT', `/backups/${id}`, { body: { note } })

// Lists the backups in S3 that are not listed yet.
export const discoverBackups = () => request<{ task_id: string }>('POST', '/backups/discover')

// Looks on the tailnet's machines for the copies of a lost Sage's configuration.
export const discoverWorkerBackups = () =>
  request<{ task_id: string }>('POST', '/backups/discover/workers')

export interface BackupStore {
  endpoint: string
  bucket: string
  path: string
}

export const clearBackups = (store: BackupStore) =>
  request<{ task_id: string }>('POST', '/backups/clear', { body: store })

// A completed backup's deletion is queued; one that was not completed is deleted at once, with no task.
export const deleteBackup = (id: string) =>
  request<{ task_id: string | null }>('DELETE', `/backups/${id}`)

export const restoreBackup = (id: string) =>
  request<{ task_id: string }>('POST', `/backups/${id}/restore`)

export const downloadBackup = (id: string) => download(`/backups/${id}/download`)

// The backups of a volume of an application.
const volumeBackupsPath = (project: string, application: string, volume: string) =>
  `${applicationPath(project, application)}/volumes/${volume}/backups`

export const fetchVolumeBackups = (project: string, application: string, volume: string) =>
  request<Backup[]>('GET', `${volumeBackupsPath(project, application, volume)}/`)

// A backup of the volume from each of the application's containers, all of them stopped: one task per container.
export const createVolumeBackup = (
  project: string,
  application: string,
  volume: string,
  note?: string | null
) =>
  request<{ task_ids: string[] }>(
    'POST',
    `${volumeBackupsPath(project, application, volume)}/`,
    note ? { body: { note } } : undefined
  )

export const updateVolumeBackupNote = (
  project: string,
  application: string,
  volume: string,
  id: string,
  note: string | null
) =>
  request<{ task_id: string }>('PUT', `${volumeBackupsPath(project, application, volume)}/${id}`, {
    body: { note },
  })

export interface VolumeRef {
  project: string
  application: string
  volume: string
}

// Restores the backup into a container of the application (`container`, by id), into `target` (by name). When
// `source` is given, the backup belongs to that volume instead of this one.
export const restoreVolumeBackup = (
  project: string,
  application: string,
  volume: string,
  id: string,
  container: string,
  target: string,
  source?: VolumeRef
) =>
  request<{ task_id: string }>(
    'POST',
    `${volumeBackupsPath(project, application, volume)}/${id}/restore`,
    { body: { container, volume: target, ...(source && { source }) } }
  )

// As `deleteBackup`, for one of the volume's backups.
export const deleteVolumeBackup = (
  project: string,
  application: string,
  volume: string,
  id: string
) =>
  request<{ task_id: string | null }>(
    'DELETE',
    `${volumeBackupsPath(project, application, volume)}/${id}`
  )

export const downloadVolumeBackup = (
  project: string,
  application: string,
  volume: string,
  id: string
) => download(`${volumeBackupsPath(project, application, volume)}/${id}/download`)
