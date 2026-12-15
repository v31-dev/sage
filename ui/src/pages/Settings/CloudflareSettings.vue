<script setup lang="ts">
import { computed } from 'vue'
import { ExternalLink } from '@lucide/vue'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import ActionButton from '@/components/ActionButton.vue'
import StateIndicator from '@/components/StateIndicator.vue'
import { issuedCertificateIndicator } from '@/lib/indicators'
import { formatDate } from '@/lib/utils'
import { useAppStore } from '@/stores/app'
import SettingsSection from './SettingsSection.vue'

const appStore = useAppStore()
const details = computed(() => appStore.info?.settings?.cloudflare.details ?? null)

const domain = computed(() => appStore.info?.domain)
const managerAddress = computed(() => `https://${appStore.info?.name}.core.${domain.value}`)
const tunnel = computed(() => {
  const status = details.value?.tunnel_status
  return (details.value?.tunnel_name ?? '') + (status ? ` (${status})` : '')
})

function expiry(value: string | null | undefined) {
  return value ? `Expires ${formatDate(value)}` : 'Not issued yet'
}

const certificateLabels: Record<string, string> = {
  manager: 'Manager certificate',
  discovery: 'Discovery certificate',
  shared: 'Shared worker certificate',
}

const certificateLabel = (id: string) => certificateLabels[id] ?? `Worker ${id.slice(7)}`

// The account's pages in Cloudflare's dashboard, each until its ids are known a disabled button that says so.
const links = computed(() => {
  const account = details.value?.account_id
  const tunnel = details.value?.tunnel_id
  const noAccount = 'The Cloudflare account is not known yet.'
  return [
    {
      label: 'Tunnel in Cloudflare',
      url:
        account && tunnel
          ? `https://dash.cloudflare.com/${account}/tunnels/${tunnel}/overview`
          : null,
      reason: account ? 'The tunnel is not known yet.' : noAccount,
    },
    {
      label: 'DNS records in Cloudflare',
      url: account ? `https://dash.cloudflare.com/${account}/${domain.value}/dns/records` : null,
      reason: noAccount,
    },
  ]
})

const fields = computed(() => [
  { key: 'domain', label: 'Domain', description: 'DOMAIN', readonly: true, value: domain.value },
  {
    key: 'manager_address',
    label: 'Manager Address',
    description: 'The only address the UI is served at',
    readonly: true,
    value: managerAddress.value,
  },
  {
    key: 'tunnel',
    label: 'Platform Tunnel',
    description: "Run on every worker; each worker's own tunnel carries its public names",
    readonly: true,
    value: tunnel.value,
  },
])
</script>

<template>
  <SettingsSection
    title="Cloudflare"
    description="Domain, tunnel and certificates. Set by environment variables: change them and restart Sage. Records and tunnels of a previous domain or account stay in Cloudflare until you remove them."
    section="cloudflare"
    :fields="fields"
  >
    <template #links>
      <template v-for="link in links" :key="link.label">
        <Button
          v-if="link.url"
          as="a"
          variant="outline"
          :href="link.url"
          target="_blank"
          rel="noreferrer"
        >
          <ExternalLink />
          {{ link.label }}
        </Button>
        <ActionButton v-else variant="outline" size="default" disabled :reason="link.reason">
          <ExternalLink />
          {{ link.label }}
        </ActionButton>
      </template>
    </template>

    <template #after>
      <Card v-if="details">
        <CardHeader>
          <CardTitle>Certificates</CardTitle>
        </CardHeader>
        <CardContent>
          <div class="grid grid-cols-1 gap-3 md:grid-cols-2">
            <div
              v-for="certificate in details.certificates"
              :key="certificate.id"
              class="flex flex-col gap-1.5 rounded-lg border bg-muted/20 p-3"
              :data-certificate="certificate.id"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="text-sm font-medium">{{ certificateLabel(certificate.id) }}</span>
                <StateIndicator
                  v-bind="issuedCertificateIndicator(certificate)"
                  show-label
                  class="shrink-0"
                />
              </div>
              <p class="text-xs text-muted-foreground tabular-nums">
                {{ certificate.names.length ? expiry(certificate.expiry) : 'Pending retirement' }}
              </p>
              <ul
                v-if="certificate.names.length"
                class="space-y-0.5 break-all font-mono text-xs"
                data-certificate-names
              >
                <li v-for="name in certificate.names" :key="name">{{ name }}</li>
              </ul>
              <p v-if="certificate.error" class="text-xs text-destructive" data-certificate-error>
                {{ certificate.error }}
              </p>
            </div>
          </div>
        </CardContent>
      </Card>
    </template>
  </SettingsSection>
</template>
