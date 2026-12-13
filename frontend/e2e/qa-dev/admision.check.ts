import { constants, closeSync, fstatSync, openSync, readFileSync } from 'node:fs'
import { expect, test, type Page } from '@playwright/test'

import { qaHost } from '../../lib/domain/tenant'

import { prepararSesionQa, type SolicitudSesionQa } from './sesionFixture'

const roles = ['principal', 'otra_mesa', 'otra_sede', 'otra_organizacion'] as const
type Mesa = { organization: string; site: string; site_id: number; table_id: number; number: number }
type Acceso = { qr: string; visit: string; diner: string; cookie: string }
type Recibo = {
  admision: { reparto: string; intento: string; copia: string; sha: string }
  entorno: { identity: { frontend: unknown; api: unknown }; origins: { central: string; menu: string } }
  escenario: { order: string; tables: Record<typeof roles[number], Mesa> }
  contextos: {
    mesero: { actor: number; organizacion: string; sede: number; origen: string; turno: number;
      mesa: number; pos_id: number; pedido: string }
    comensal: { visita: string; sede: number; mesa: number; pedido: string; estado: string }
  }
  efectos: Record<string, number>
}

function leerAccesos(path: string, receipt: Recibo) {
  const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW)
  try {
    const info = fstatSync(fd)
    if (!info.isFile() || info.uid !== process.getuid?.() || (info.mode & 0o077) !== 0) {
      throw new Error('Los accesos del comensal deben pertenecer al operador y ser privados.')
    }
    const data = JSON.parse(readFileSync(fd, 'utf8'))
    expect(data.copia).toBe(receipt.admision.copia)
    expect(data.sha).toBe(receipt.admision.sha)
    expect(data.identity).toEqual(receipt.entorno.identity)
    expect(data.expires_at).toBeGreaterThan(Date.now() / 1000)
    return data.entries as Record<typeof roles[number], Acceso>
  } finally {
    closeSync(fd)
  }
}

async function leer(page: Page, path: string, organization?: string) {
  return page.evaluate(async ({ path, organization }) => {
    const headers = new Headers()
    if (organization) headers.set('X-Waiter-Org', organization)
    const response = await fetch(path, { headers, cache: 'no-store' })
    return { status: response.status, data: await response.json() }
  }, { path, organization })
}

async function identidad(page: Page, origin: string, health: string, expected: Recibo['entorno']['identity']) {
  expect(new URL(page.url()).origin).toBe(origin)
  const [front, api] = await Promise.all([leer(page, '/__waiter_qa/identity'), leer(page, health)])
  expect(front).toEqual({ status: 200, data: expected.frontend })
  expect(api).toMatchObject({ status: 200, data: { qa: expected.api } })
}

// Falla si Salón y el QR divergen en SHA, actor, turno, mesa o visita, o si un contexto ajeno ve el pedido.
test('WT-124 acredita las dos cargas de la admisión técnica y sus testigos', async ({ page, browser }, testInfo) => {
  const { recibo, accesos, mesero, handoff } = JSON.parse(process.env.WAITER_QA_SESION_CI ?? '{}') as {
    recibo: Recibo; accesos: string; mesero: SolicitudSesionQa; handoff: string
  }
  const acceso = leerAccesos(accesos, recibo)
  const accesoTitular = JSON.parse(readFileSync(handoff, 'utf8')) as {
    mesero: { salon: string }; comensal: { entrada: string; estado: string; visita: string }
  }
  const { entorno, escenario, contextos } = recibo

  await prepararSesionQa(page, testInfo, mesero)
  const waiter = contextos.mesero
  expect(accesoTitular.mesero.salon).toBe(waiter.origen + '/salon')
  await expect(page).toHaveURL(accesoTitular.mesero.salon)
  await identidad(page, waiter.origen, '/experience/api/health/', entorno.identity)
  const prefix = '/experience/api/pos/v1/'
  const central = new URL(entorno.origins.central)
  const salon = new URL(page.url())
  expect(central.port).toMatch(/^[1-9][0-9]{0,4}$/)
  expect(salon.port).toBe(central.port)
  expect(qaHost(salon.host, central.hostname)).toEqual({ kind: 'org', slug: waiter.organizacion })
  expect(await leer(page, prefix + 'org', waiter.organizacion)).toMatchObject({
    status: 200, data: { organization: { slug: waiter.organizacion } },
  })
  expect(await leer(page, prefix + 'auth/me', waiter.organizacion)).toMatchObject({
    status: 200, data: { account: { id: waiter.actor, role: 'waiter', restaurant_ids: [waiter.sede] } },
  })
  expect(await leer(page, prefix + 'shifts/open?restaurant_id=' + waiter.sede, waiter.organizacion)).toMatchObject({
    status: 200, data: { shift: { id: waiter.turno } },
  })
  const posOrder = await leer(page, prefix + 'orders/' + waiter.pos_id, waiter.organizacion)
  expect(posOrder).toMatchObject({
    status: 200, data: { order: { id: waiter.pos_id, uuid: waiter.pedido, table_id: waiter.mesa, state: 'draft' } },
  })
  const posAt = new Date().toISOString()

  const alias = await browser.newContext()
  try {
    const unknown = 'wt124-ajeno'
    const origin = central.protocol + '//' + unknown + '.' + central.host
    const tab = await alias.newPage()
    await tab.goto(origin + '/__waiter_qa/identity')
    expect(new URL(tab.url()).origin).toBe(origin)
    expect(await leer(tab, prefix + 'org', unknown)).toMatchObject({
      status: 404, data: { error: 'unknown_organization' },
    })
  } finally {
    await alias.close()
  }

  const menu = new URL(entorno.origins.menu)
  const visits = new Set(roles.map((role) => acceso[role].visit))
  expect(visits.size).toBe(roles.length)
  const testigos: Record<string, number> = {}
  let qrAt = ''
  for (const role of roles) {
    const context = await browser.newContext()
    try {
      expect(await context.cookies()).toHaveLength(0)
      const { visit, qr, cookie } = acceso[role]
      if (role !== 'principal') {
        await context.addCookies([{ name: 'waiter_diner', value: cookie, domain: menu.hostname,
          path: '/api/v1/', httpOnly: true, sameSite: 'Lax' }])
      }
      const tab = await context.newPage()
      const table = escenario.tables[role]
      const route = '/' + [table.organization, table.site, 't', qr].map(encodeURIComponent).join('/')
      const metadata = await tab.goto(menu.origin + '/api/v1' + route + '/')
      expect(metadata?.status()).toBe(200)
      expect((await metadata?.json()).contexto).toMatchObject({
        restaurante: { slug: table.organization }, sede: { slug: table.site }, mesa: { numero: table.number },
      })
      if (role === 'principal') {
        const opened = tab.waitForResponse(response => new URL(response.url()).pathname === '/api/v1/sesiones/'
          && response.request().method() === 'POST')
        expect(accesoTitular.comensal.entrada === menu.origin + route + '/carta', 'Carta del QR asignado').toBe(true)
        await tab.goto(accesoTitular.comensal.entrada)
        const session = await opened
        expect(session.status()).toBe(201)
        expect(await session.json()).toMatchObject({ sesion: { id: visit, mesa: table.number } })
      }
      expect((await leer(tab, '/api/v1/sesiones/' + visit + '/carrito/')).status).toBe(200)
      const result = await leer(tab, '/api/v1/pedidos/' + escenario.order + '/')
      if (role !== 'principal') {
        expect(result.status).toBe(404)
        testigos[role] = result.status
        continue
      }
      expect(visit).toBe(contextos.comensal.visita)
      expect(table.table_id).toBe(waiter.mesa)
      expect(contextos.comensal.pedido).toBe(waiter.pedido)
      expect(result).toMatchObject({
        status: 200, data: { id: posOrder.data.order.uuid, sesion: visit, estado: 'pendiente_pago' },
      })
      expect(accesoTitular.comensal.visita).toBe(visit)
      expect(accesoTitular.comensal.estado === menu.origin + route + '/estado/' + escenario.order, 'Estado del pedido de la visita').toBe(true)
      await tab.goto(accesoTitular.comensal.estado)
      await expect(tab.getByRole('heading', { name: 'Sigue tu pedido', exact: true })).toBeVisible()
      await expect(tab.getByText('Pendiente de pago', { exact: true })).toBeVisible()
      await identidad(tab, menu.origin, '/api/health/', entorno.identity)
      qrAt = new Date().toISOString()
    } finally {
      await context.close()
    }
  }
  expect(qrAt).toMatch(/^\d{4}-/)
  await testInfo.attach('wt-124-navegador.json', {
    contentType: 'application/json',
    body: JSON.stringify({
      admision: recibo.admision, navegador: 'chromium-ci', identity: entorno.identity, testigos,
      contextos: {
        mesero: { contexto: contextos.mesero, carga_utc: posAt },
        comensal: { contexto: contextos.comensal, carga_utc: qrAt },
      },
    }),
  })
})
