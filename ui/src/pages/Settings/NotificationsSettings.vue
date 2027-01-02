<script setup lang="ts">
import SettingsSection from './SettingsSection.vue'

const percentage = { type: 'number', min: 1, max: 100 }
const fields = [
  {
    key: 'discord_webhook',
    label: 'Discord Webhook',
    description: 'Leave empty to keep notices in Sage only.',
    secret: true,
    placeholder: 'e.g. https://discord.com/api/webhooks/...',
  },
]
const thresholds = {
  title: 'Alert thresholds',
  description:
    'Sage warns when a minute’s peak reaches the threshold, even briefly. Enter whole percentages from 1 to 100.',
  fields: [
    {
      key: 'disk_percent',
      label: 'Disk usage (%)',
      description: 'Manager and workers. Repeats after 6 hours.',
      ...percentage,
    },
    {
      key: 'memory_percent',
      label: 'Memory usage (%)',
      description: 'Manager and workers. Repeats after 30 minutes.',
      ...percentage,
    },
    {
      key: 'load_percent',
      label: 'Worker load (%)',
      description: 'Five-minute load average per core. Repeats after 30 minutes.',
      ...percentage,
    },
    {
      key: 'cpu_percent',
      label: 'Manager CPU usage (%)',
      description: 'Repeats after 30 minutes.',
      ...percentage,
    },
  ],
}
</script>

<template>
  <SettingsSection
    title="Notifications"
    description="Choose where to receive notices about deploys, backups, failures and resource usage."
    section="notifications"
    test-label="Send test message"
    :fields="fields"
    :local-section="thresholds"
  />
</template>
