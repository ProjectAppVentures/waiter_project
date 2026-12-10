import { createHash } from 'node:crypto'
import { realpathSync } from 'node:fs'
import { resolve } from 'node:path'

import { qaCentralName } from '@/lib/domain/tenant'

function readQaIdentity() {
  if (!qaCentralName() || !process.env.WAITER_QA_RUNTIME) return null
  try {
    const { component, sha, checkout, mount_id, boot_id } = JSON.parse(process.env.WAITER_QA_RUNTIME)
    if (component !== 'frontend' || checkout !== realpathSync(resolve(process.cwd(), '..'))
      || typeof sha !== 'string' || !/^(?:[a-f0-9]{40}|[a-f0-9]{64})$/.test(sha)
      || typeof boot_id !== 'string' || !/^[a-f0-9]{32}$/.test(boot_id)
      || typeof mount_id !== 'string' || mount_id.length > 32 || !/^[a-z0-9]+(?:-[a-z0-9]+)*$/.test(mount_id)) return null
    return { component, sha, mount_id, boot_id, checkout_digest: createHash('sha256').update(checkout).digest('hex') }
  } catch {
    return null
  }
}

export const qaIdentity = readQaIdentity()
const hosts = process.env.WAITER_QA_ACCESS_HOSTS?.split(',') ?? []

export function admiteAccesoQa(host: string): boolean {
  return qaIdentity !== null && hosts.includes(host.toLowerCase())
}

export function origenesDeAccesoQa(): string[] {
  return hosts.map((host) => 'http://' + host)
}
