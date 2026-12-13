import { expect, test, type Page } from '@playwright/test'

type Identity = { component: string; mount_id: string; sha: string; boot_id: string; checkout_digest: string }
type Qualificacion = {
  estado: 'pendiente_de_lectura_en_cliente'
  copia: string
  sha: string
  origins: { central: string; api: string; menu: string; platform: string; organizations: Record<string, string> }
  identity: { frontend: Identity; api: Identity }
}

async function identidad(page: Page, origin: string, path: string, identity: Identity, api = false) {
  const response = await page.goto(origin + path)
  if (!response) throw new Error('La sonda de identidad no recibió respuesta.')
  expect(response.status()).toBe(200)
  expect(response.headers()['cache-control']).toContain('no-store')
  expect(new URL(response.url()).origin).toBe(origin)
  const payload = await response.json()
  expect(api ? payload.qa : payload).toEqual(identity)
}

async function apareceCarta(page: Page, origin: string) {
  expect(new URL(page.url()).origin).toBe(origin)
  return page.evaluate(async () => {
    const response = await fetch('/manifest.webmanifest', { cache: 'no-store', redirect: 'manual' })
    if (!response.ok || !/json/.test(response.headers.get('content-type') ?? '')) return false
    const body = await response.json()
    return body.name === 'Carta del restaurante'
  })
}

// Falla si una identidad HTTP válida admite el host equivocado o si la navegación llega a otra copia.
test('WT-116 acredita la superficie y el SHA desde el cliente real', async ({ page }, testInfo) => {
  const receipt = JSON.parse(process.env.WAITER_QA_SESION_CI ?? '{}') as Qualificacion
  expect(receipt.estado).toBe('pendiente_de_lectura_en_cliente')
  const { origins, identity } = receipt

  const login = await page.goto(origins.central + '/login')
  expect(login?.status()).toBe(200)
  await expect(page).toHaveURL(origins.central + '/login')
  await identidad(page, origins.central, '/__waiter_qa/identity', identity.frontend)
  await identidad(page, origins.central, '/experience/api/health/', identity.api, true)

  for (const [slug, origin] of Object.entries(origins.organizations)) {
    await identidad(page, origin, '/__waiter_qa/identity', identity.frontend)
    const organization = await page.goto(origin + '/experience/api/pos/v1/org?org=' + slug)
    if (!organization) throw new Error('La organización no devolvió respuesta.')
    expect(organization.status()).toBe(200)
    expect((await organization.json()).organization.slug).toBe(slug)
  }

  await identidad(page, origins.menu, '/__waiter_qa/identity', identity.frontend)
  await identidad(page, origins.menu, '/api/health/', identity.api, true)
  expect(await apareceCarta(page, origins.menu)).toBe(true)
  await identidad(page, origins.platform, '/__waiter_qa/identity', identity.frontend)
  const platform = await page.goto(origins.platform + '/platform')
  if (!platform) throw new Error('La plataforma no devolvió respuesta.')
  expect(platform.status()).toBe(200)
  expect(new URL(platform.url()).origin).toBe(origins.platform)

  const alias = new URL(origins.menu)
  alias.hostname = alias.hostname.replace(/^menu\./, 'menu-control.')
  await identidad(page, alias.origin, '/__waiter_qa/identity', identity.frontend)
  expect(await apareceCarta(page, alias.origin)).toBe(false)

  await testInfo.attach('wt-116-origenes.json', {
    body: JSON.stringify({ ...receipt, estado: 'origenes_cualificados', alias_menu_rechazado: true }),
    contentType: 'application/json',
  })
})
