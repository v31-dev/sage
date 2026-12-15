<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'
import SystemMetric from '@/components/SystemMetric.vue'

const route = useRoute()
const hostname = computed(() => String(route.params.hostname))
</script>

<template>
  <SystemMetric :hostname="hostname" />
</template>
