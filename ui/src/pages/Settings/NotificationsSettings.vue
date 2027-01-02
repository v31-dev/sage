<script setup lang="ts">
import SettingsSection from './SettingsSection.vue'

const percentage = { type: 'number', min: 1, max: 100 }
const fields = [
  {
    key: 'discord_webhook',
    label: 'Discord Webhook',
    secret: true,
    placeholder: 'e.g. https://discord.com/api/webhooks/...',
  },
  {
    key: 'slack_webhook',
    label: 'Slack Webhook',
    checkOnSave: false,
    description: 'Slack can only be checked by sending, so a problem shows after a failed message.',
    secret: true,
    placeholder: 'e.g. https://hooks.slack.com/services/...',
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
      key: 'container_memory_percent',
      label: 'Container memory usage (%)',
      description: 'Applications with a memory limit, as a share of it. Repeats after 6 hours.',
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
    description="Each webhook receives all notices. Leave both empty to keep notices in Sage only."
    section="notifications"
    test-label="Send test message"
    :fields="fields"
    :local-section="thresholds"
  />
</template>
