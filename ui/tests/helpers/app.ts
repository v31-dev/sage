import type { AppInfo, SettingState } from '@/services/api'
import { useAppStore } from '@/stores/app'

// The app store's info with only the S3 settings section, in `state`.
export function setS3State(state: SettingState) {
  useAppStore().info = { settings: { s3: { state } } } as unknown as AppInfo
}
