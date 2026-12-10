import { expect, test, type Page } from '@playwright/test'

import { prepararSesionQa, type SolicitudSesionQa } from './sesionFixture'

type Control = {
  roles: Record<string, SolicitudSesionQa>
  previous: SolicitudSesionQa[]
  expired: SolicitudSesionQa
  origins: { central: string; platform: string; organizations: Record<string, string> }
  sites: Record<string, number>
}

async function cerrarSesion(page: Page, central: string, org?: string) {
  const status = await page.evaluate(async (org) => {
    const api = '/experience/api/' + (org ? 'pos' : 'platform') + '/v1/auth/'
    const headers = new Headers()
    if (org) headers.set('X-Waiter-Org', org)
    const response = await fetch(api + 'logout', { method: 'POST', headers })
    if (!response.ok) throw new Error('El cierre ordinario no se completó.')
    return (await fetch(api + 'me', { headers, cache: 'no-store' })).status
  }, org)
  expect(status).toBe(401)
  await page.goto(central + '/login')
}

// Falla si la preparación autentica un criterio de acceso, acepta otra sesión/copia o cambia los límites reales de un rol.
test('prepara cada rol por el inicio universal y mantiene aislada la sesión', async ({ page }, testInfo) => {
  const config = process.env.WAITER_QA_SESION_CI
  if (!config) throw new Error('El control requiere el montaje desechable de CI.')
  const { roles, previous, expired, origins, sites } = JSON.parse(config) as Control
  const prepare = (input: SolicitudSesionQa) => prepararSesionQa(page, testInfo, input)
  const accessRequests: string[] = []
  page.on('request', (r) => {
    if (r.method() === 'POST' && new URL(r.url()).pathname.startsWith('/experience/api/access/')) {
      accessRequests.push(new URL(r.url()).pathname)
    }
  })

  for (const input of previous) expect((await prepare(input)).status).toBe('estado-previo')
  await expect(prepare(expired)).rejects.toThrow('vencida')
  await expect(prepare({ ...roles.mesero, intento: 'otro' })).rejects.toThrow('ajena')
  const currentEnvironment = process.env.DJANGO_ENV
  try {
    for (const environment of ['staging', 'production']) {
      process.env.DJANGO_ENV = environment
      await expect(prepare(roles.mesero)).rejects.toThrow('modo development')
    }
  } finally {
    if (currentEnvironment === undefined) delete process.env.DJANGO_ENV
    else process.env.DJANGO_ENV = currentEnvironment
  }
  expect(page.url()).toBe('about:blank')
  expect(accessRequests).toHaveLength(0)
  expect((await page.context().cookies()).filter(({ name }) => name.startsWith('waiter_')).length).toBe(0)

  await page.goto(origins.platform + '/__waiter_qa/identity')
  await expect(prepare(roles.mesero)).rejects.toThrow('página aislada de la copia')
  expect(accessRequests).toHaveLength(0)
  await page.goto(origins.central + '/login')

  const a = 'wt2-ci-a'
  const b = 'wt2-ci-b'
  const cases = [
    ['mesero', 'waiter', a, 'Sede QA A1', '/caja', '/caja', false],
    ['cajero', 'cashier', a, 'Sede QA A1', '/caja', '/caja', true],
    ['encargado', 'admin', a, 'Sede QA A2', '/dashboard', '/dashboard', true],
    ['dueno', 'owner', a, 'Sede QA A2', '/organizacion', '/dashboard', true],
    ['mesero.b1', 'waiter', b, 'Sede QA B1', '/caja', '/caja', false],
  ] as const
  const ids = new Set<number>()
  for (const [actor, role, org, site, natural, view, charge] of cases) {
    await test.step(actor, async () => {
      const result = await prepare(roles[actor])
      expect(result).toMatchObject({
        status: 'preparada', natural: origins.organizations[org] + natural,
        vista: origins.organizations[org] + view,
        scope: { kind: 'organization', org, role, site: { id: sites[site] } },
      })
      if (result.scope.kind !== 'organization') throw new Error('Se esperaba una cuenta de organización.')
      ids.add(result.scope.id)
      expect(result.scope.permissions.actions.includes('charge_orders')).toBe(charge)
      if (role === 'owner') {
        expect(result.scope.assigned).toEqual([])
        expect(result.scope.eligible).toEqual([sites['Sede QA A1'], sites['Sede QA A2']].sort((x, y) => x - y))
        const outsideSite = await page.evaluate(async ({ org, id }) =>
          (await fetch('/experience/api/pos/v1/settings?restaurant_id=' + id,
            { headers: { 'X-Waiter-Org': org } })).status, { org, id: sites['Sede QA B1'] })
        expect(outsideSite).toBe(404)
      }
      if (actor === 'mesero') await expect(prepare(roles.cajero)).rejects.toThrow('página aislada de la copia')
      await cerrarSesion(page, origins.central, org)
    })
  }
  expect(ids.size).toBe(cases.length)

  const platform = await prepare(roles.plataforma)
  expect(platform).toMatchObject({
    status: 'preparada', natural: origins.platform + '/platform', vista: origins.platform + '/platform',
    scope: { kind: 'platform', origin: origins.platform, role: 'operator' },
  })
  expect(platform.scope).not.toHaveProperty('site')
  expect(platform.scope).not.toHaveProperty('org')
  for (const input of previous) expect((await prepare(input)).status).toBe('estado-previo')
  expect(page.url()).toBe(origins.platform + '/platform')
  expect(accessRequests).toEqual(Array(cases.length + 1).fill('/experience/api/access/v1/login'))
  await cerrarSesion(page, origins.central)
})
