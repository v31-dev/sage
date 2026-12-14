<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import PageShell from '@/components/PageShell.vue'
import ReleaseCard from './ReleaseCard.vue'
import UpgradeStepsCard from './UpgradeStepsCard.vue'

const route = useRoute()
// The run a notification's link names opens the Migration Logs at once.
const migrationRun = computed(() =>
  typeof route.query.migration === 'string' ? route.query.migration : undefined
)
</script>

<template>
  <PageShell>
    <UpgradeStepsCard :migration-run="migrationRun" />
    <ReleaseCard />
  </PageShell>
</template>
