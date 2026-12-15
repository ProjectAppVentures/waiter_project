import { randomUUID } from 'node:crypto'
import { constants, closeSync, fstatSync, openSync, readFileSync } from 'node:fs'

import { expect, test, type Page } from '@playwright/test'

import { codeAt } from '../helpers/totp'

type Identity = Record<string, string>
type Breakdown = { subtotal: number; tax: number; tip: number; total: number }
type Selection = {
  usuario: string; rol: string; organizacion: string; origen: string; vista: string; ingreso: string
  actor_id: number; org_id: string; sede_id?: number; pedido_id?: number; pedido_uuid?: string; caja_id?: number
  numero?: string; total?: string; pago_id?: number; sede_testigo_id?: number; segundo_factor?: boolean; desglose?: Breakdown
  testigos?: { pedido_id: number }[]
}
type Control = {
  handoff: string
  recibo: {
    admision: Record<string, string>
    reparto_sha256: string
    entorno: { identity: { frontend: Identity; api: Identity } }
    contextos: Record<string, Selection>
  }
}
type Handoff = {
  admision: Record<string, string>; reparto_sha256: string; vence_utc: string; titular: string
  referencia_privada: string
}
type Actor = { id: number; username: string; role: string }
const API = '/experience/api'

function readPrivate<T>(path: string): T {
  const fd = openSync(path, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  try {
    const info = fstatSync(fd)
    if (!info.isFile() || info.uid !== process.getuid?.() || info.mode & 0o077) {
      throw new Error('El acceso del ensayo requiere un archivo privado del operador.')
    }
    return JSON.parse(readFileSync(fd, 'utf8')) as T
  } finally {
    closeSync(fd)
  }
}

async function getJson<T>(page: Page, route: string, organization?: string): Promise<T> {
  return page.evaluate(async ({ route, organization }) => {
    const response = await fetch(route, { redirect: 'error', cache: 'no-store',
      headers: organization ? { 'X-Waiter-Org': organization } : {} })
    if (!response.ok) throw new Error('La lectura del caso no respondió.')
    return response.json() as Promise<T>
  }, { route, organization })
}

async function history(page: Page, selected: Selection) {
  const org = selected.organizacion
  const site = selected.sede_id
  const base = API + '/pos/v1'
  const query = '?restaurant_id=' + site
  const [me, scoped, shift, detail] = await Promise.all([
    getJson<{ account: Actor; restaurants: { id: number }[] }>(page, base + '/auth/me', org),
    getJson<{ organization: { slug: string } }>(page, base + '/org', org),
    getJson<{ shift: { id: number } }>(page, base + '/shifts/open' + query, org),
    getJson<{ order: Breakdown & { uuid: string; number: string; state: string;
      payments: { id: number; amount: string }[] } }>(page, base + '/orders/' + selected.pedido_id, org),
  ])
  expect(me.restaurants.map(site => site.id)).toEqual([selected.sede_id])
  expect(detail.order.number).toBe(selected.numero)
  expect(Number(detail.order.total)).toBe(Number(selected.total))
  expect(detail.order.payments.map(payment => [payment.id, Number(payment.amount)])).toEqual([
    [selected.pago_id, Number(selected.total)],
  ])
  const witnessStatus = await page.evaluate(async ({ base, org, ids }) => Promise.all(ids.map(async id => (
    await fetch(base + '/orders/' + id, { cache: 'no-store', headers: { 'X-Waiter-Org': org } })
  ).status)), { base, org, ids: (selected.testigos ?? []).map(row => row.pedido_id) })
  expect(witnessStatus).toHaveLength(2)
  expect(witnessStatus.every(status => status === 403 || status === 404)).toBe(true)
  const search = page.getByRole('textbox', { name: 'Buscar por número o cliente' })
  await search.fill(detail.order.number)
  await page.getByRole('button', { name: 'Pedido# ' + detail.order.number, exact: true }).click()
  const bill = page.getByRole('complementary', { name: 'Información de la cuenta', exact: true })
  const { subtotal, tax, tip, total } = detail.order
  const desglose = { subtotal: Number(subtotal), tax: Number(tax), tip: Number(tip), total: Number(total) }
  expect(desglose).toEqual(selected.desglose)
  const summary = bill.getByText('Subtotal', { exact: true }).locator('..').locator('..')
  for (const [label, amount] of [
    ['Subtotal', '20.000'], ['Impuestos', '2.280'], ['Propina', '2.000'], ['Total a pagar', '24.280'],
  ]) {
    await expect(summary.getByText(label, { exact: true }).locator('..')).toHaveText(label + '$ ' + amount)
  }
  return { usuario: me.account.username, rol: me.account.role, actor_id: me.account.id,
    sede_id: me.restaurants[0].id, organizacion: scoped.organization.slug,
    caja_id: shift.shift.id, pedido_uuid: detail.order.uuid, estado: detail.order.state, desglose }
}

async function modules(page: Page, selected: Selection) {
  const base = API + '/platform/v1'
  const organization = base + '/organizations/' + selected.organizacion
  type Module = { key: string; active: boolean; source: string }
  const [me, org, scope] = await Promise.all([
    getJson<{ user: Actor; two_factor: boolean; two_factor_required: boolean }>(page, base + '/auth/me'),
    getJson<{ organization: { id: string } }>(page, organization),
    getJson<{ organization: Module[]; restaurants: { id: number; modules: Module[] }[] }>(page, organization + '/modules'),
  ])
  expect(me.two_factor_required).toBe(selected.segundo_factor)
  expect(me.two_factor).toBe(selected.segundo_factor)
  const a2 = scope.restaurants.find(site => site.id === selected.sede_testigo_id)
  const inventory = scope.organization.find(module => module.key === 'inventario')
  const exception = a2?.modules.find(module => module.key === 'reservas')
  expect(inventory).toMatchObject({ active: true, source: 'plan' })
  expect(a2?.modules.find(module => module.key === 'inventario')).toMatchObject({ active: true, source: 'plan' })
  expect(scope.organization.find(module => module.key === 'reservas')).toMatchObject({ active: true, source: 'plan' })
  expect(exception).toMatchObject({ active: false, source: 'restaurant' })
  const table = page.getByRole('table', { name: 'Módulos por local' })
  await expect(table).toBeVisible()
  await expect(table.getByRole('columnheader', { name: 'Sede QA A2' })).toBeVisible()
  await expect(table.getByRole('row', { name: /^Inventario\b/ }).getByText('Del plan', { exact: true })).toHaveCount(3)
  const reservations = table.getByRole('row', { name: /^Reservas\b/ })
  await expect(reservations.getByText('Del plan', { exact: true })).toHaveCount(2)
  await expect(reservations.getByText('Excepción del local', { exact: true })).toHaveCount(1)
  const remove = reservations.getByRole('button', { name: /Quitar excepción/ })
  const plan = page.getByRole('region', { name: 'Módulos' }).getByRole('combobox', { name: 'Plan' })
  if (selected.rol === 'operator') {
    await expect(plan).toBeDisabled()
    await expect(remove).toHaveCount(0)
  } else {
    await expect(plan).toBeEnabled()
    await expect(remove).toBeVisible()
  }
  return { usuario: me.user.username, rol: me.user.role, actor_id: me.user.id, org_id: org.organization.id,
    sede_testigo_id: a2?.id, inventario: inventory?.active, inventario_origen: inventory?.source,
    excepcion_a2: exception?.active, excepcion_a2_modulo: exception?.key, segundo_factor: me.two_factor }
}

// Falla si el ingreso ordinario, el pedido pagado o los dos contextos de Plataforma cambian de copia, actor o ámbito.
test('WT-127 acredita las cargas independientes del caso de producto', async ({ browser }, testInfo) => {
  const control = JSON.parse(process.env.WAITER_QA_SESION_CI ?? 'null') as Control | null
  test.skip(!control, 'Requiere una copia técnica privada y los recibos de WT-127.')
  if (!control) return

  const handoff = readPrivate<Handoff>(control.handoff)
  const access = readPrivate<Record<string, Record<string, string>>>(handoff.referencia_privada)
  expect(handoff.admision).toEqual(control.recibo.admision)
  expect(handoff.reparto_sha256).toBe(control.recibo.reparto_sha256)
  const contexts: Record<string, unknown> = {}
  for (const [name, selected] of Object.entries(control.recibo.contextos)) {
    const context = await browser.newContext()
    try {
      const page = await context.newPage()
      const pos = name === 'cajero'
      const login = new URL(selected.ingreso)
      if (pos) login.searchParams.set('org', selected.organizacion)
      let requestAt: string | undefined
      let firstAt: string | undefined
      page.on('request', request => {
        if (request.url() === login.href && request.isNavigationRequest() && !requestAt) requestAt = new Date().toISOString()
      })
      page.on('response', response => {
        if (response.url() === login.href && response.ok() && !firstAt) firstAt = new Date().toISOString()
      })
      await page.goto(login.href)
      await page.getByLabel('Usuario o correo', { exact: true }).fill(selected.usuario)
      const password = access[pos ? 'accounts' : 'platform']?.[selected.usuario]
      if (!password || Date.now() >= Date.parse(handoff.vence_utc)) throw new Error('Falta el acceso privado vigente.')
      try {
        await page.getByLabel('Contraseña', { exact: true }).fill(password)
      } catch {
        throw new Error('No se pudo introducir el acceso privado en el formulario.')
      }
      const pass = pos ? '/pos/v1/auth/pass' : '/platform/v1/auth/pass'
      const [arrived] = await Promise.all([
        page.waitForResponse(response => response.url() === selected.origen + API + pass
          && response.request().method() === 'POST'),
        (async () => {
          const [authenticated] = await Promise.all([
            page.waitForResponse(response => response.url() === login.origin + API + '/access/v1/login'
              && response.request().method() === 'POST'),
            page.getByRole('button', { name: 'Entrar', exact: true }).click(),
          ])
          expect(authenticated.ok()).toBe(true)
          if (!selected.segundo_factor) return
          const challenge = await authenticated.json() as {
            destinations: { kind: string; role: string; two_factor?: boolean; challenge?: string }[]
          }
          expect(challenge.destinations.map(destination => ({
            kind: destination.kind, role: destination.role, factor: destination.two_factor === true,
            challenge: Boolean(destination.challenge),
          }))).toEqual([{ kind: 'platform', role: selected.rol, factor: true, challenge: true }])
          const seed = access.totp?.[selected.usuario]
          if (!seed || Date.now() >= Date.parse(handoff.vence_utc)) throw new Error('Falta el factor ficticio vigente.')
          const input = page.getByLabel('Código de verificación', { exact: true })
          await expect(input).toBeVisible()
          try {
            await input.fill(codeAt(seed, Math.floor(Date.now() / 30_000)))
          } catch {
            throw new Error('No se pudo introducir el factor ficticio en el formulario.')
          }
          const [verified] = await Promise.all([
            page.waitForResponse(response => response.url() === login.origin + API + '/access/v1/2fa'
              && response.request().method() === 'POST'),
            page.getByRole('button', { name: 'Verificar y entrar', exact: true }).click(),
          ])
          expect(verified.ok()).toBe(true)
        })(),
      ])
      expect(arrived.ok()).toBe(true)
      await page.waitForURL(url => url.origin === selected.origen && !url.pathname.includes('login'))
      await page.goto(selected.origen + selected.vista)
      await page.waitForURL(selected.origen + selected.vista)

      const cookies = (await context.cookies()).filter(cookie => ['waiter_sid', 'waiter_platform_sid'].includes(cookie.name))
      expect(cookies.map(cookie => ({ name: cookie.name, domain: cookie.domain, httpOnly: cookie.httpOnly }))).toEqual([
        { name: pos ? 'waiter_sid' : 'waiter_platform_sid', domain: new URL(selected.origen).hostname, httpOnly: true },
      ])
      const [front, api, details] = await Promise.all([
        getJson<Identity>(page, '/__waiter_qa/identity'),
        getJson<{ qa: Identity }>(page, API + '/health/'),
        pos ? history(page, selected) : modules(page, selected),
      ])
      const observedIdentity = { frontend: front, api: api.qa }
      expect(observedIdentity).toEqual(control.recibo.entorno.identity)
      expect(details).toMatchObject({ usuario: selected.usuario, rol: selected.rol, actor_id: selected.actor_id })
      const url = new URL(page.url())
      contexts[name] = { contexto: { ...details, origen: url.origin, vista: url.pathname },
        identity: observedIdentity, sesion_navegador: randomUUID(), solicitud_utc: requestAt,
        primera_respuesta_utc: firstAt, carga_utc: new Date().toISOString(), fuente: 'Chromium CI · carga y API del caso' }
    } finally {
      await context.close()
    }
  }
  await testInfo.attach('wt-127-navegador.json', { contentType: 'application/json', body: JSON.stringify({
    version: 2, admision: handoff.admision, reparto_sha256: handoff.reparto_sha256, titular: handoff.titular,
    navegador: 'chromium-ci', fuente: 'Validación de la ronda · Chromium CI', contextos: contexts,
  }) })
})
