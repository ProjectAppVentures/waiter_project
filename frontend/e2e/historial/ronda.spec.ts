import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, test as browserTest, type Locator, type Page, type Response } from '@playwright/test'

import type { CoreOrder } from '@/lib/services/core/sales'

import { createPaidHistory, expectNoHorizontalDocumentOverflow, expectReachable, signInPosFixture } from '../helpers/ronda'
import { test } from '../helpers/rondaFixture'
import { RONDA_VIEWPORTS } from '../helpers/viewports'

for (const viewport of RONDA_VIEWPORTS) {
  // Falla si Historial vuelve a recortar la búsqueda, la cuenta o Devolver a ${viewport.width} px y deja inaccesible una devolución de $ 38.900.
  test(`historial deja abrir devolución de $ 38.900 en ${viewport.alias}`, {
    tag: ['@flow:pos-history-review', '@flow:pos-history-refund', '@outcome:display', `@viewport:${viewport.alias}`],
  }, async ({ page }) => {
    await page.goto('/dashboard')
    await expect(page).toHaveURL(/\/dashboard$/)
    const order = await createPaidHistory(page, viewport.alias)

    const historyLink = page.getByRole('link', { name: 'Historial', exact: true })
    await historyLink.click()
    await expect(page).toHaveURL(/\/historial$/)
    await page.setViewportSize(viewport)

    const search = page.getByRole('textbox', { name: 'Buscar por número o cliente', exact: true })
    await expectReachable(search, 'el buscador de Historial')
    await search.fill(order.customerName)
    const row = page.getByRole('button', { name: `Pedido# ${order.number}`, exact: true })
    await expect(row).toContainText('$ 38.900')
    await expectReachable(row, 'la fila del pedido pagado')
    await row.click()

    const bill = page.getByRole('complementary', { name: 'Información de la cuenta', exact: true })
    await expect(bill).toContainText(order.customerName)
    await expect(bill).toContainText('$ 38.900')
    await expectReachable(bill, 'la cuenta seleccionada')
    const refund = bill.getByRole('button', { name: 'Devolver', exact: true })
    await expectReachable(refund, 'Devolver')
    await refund.click()

    const dialog = page.getByRole('dialog', { name: `Devolver pedido ${order.number}`, exact: true })
    await expect(dialog).toContainText('Devolver todo')
    const refundAll = dialog.getByRole('button', { name: 'Devolver todo', exact: true })
    await expectReachable(refundAll, 'Devolver todo')
    await refundAll.click()
    const confirm = dialog.getByRole('button', { name: 'Devolver $ 38.900', exact: true })
    await expectReachable(confirm, 'el total de devolución seleccionado')
    await expect(confirm).toBeDisabled()
    await expectNoHorizontalDocumentOverflow(page)
  })
}

type ActorHistorial = { id: number; login: string; password: string }
type PedidoTestigo = { id: number; number: string; restaurant: number }
type FixtureHistorial = {
  org: string
  restaurant: number
  owner: ActorHistorial
  cashier: ActorHistorial
  order: number
  shift: number
  drafts: Pick<PedidoTestigo, 'id' | 'number'>[]
  witnesses: PedidoTestigo[]
}
type CorteHistorial = {
  order: CoreOrder
  shift: number
  restaurant: number
  paid_by: number
  orders: (Pick<PedidoTestigo, 'id' | 'number'> & { restaurant_id: number; state: string })[]
  effects: Record<string, number>
}

const runner = resolve(__dirname, '../../../scripts/calidad/historial_ronda.py')
const PREFIJO_POS = '/experience/api/pos/v1/'
const VOUCHER = 'QA-WT022-C07-0001'
const IMPORTES = { subtotal: 20000, tax: 2280, tip: 2000, total: 24280, paid: 24280, change: 0 }

function mysqlHistorial<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [runner, ...args], {
    encoding: 'utf8', timeout: 35_000,
  })) as T
}

function urlDeAPI(page: Page, path: string) {
  return new URL(PREFIJO_POS + path, page.url()).href
}

async function entrarCajero(page: Page, data: FixtureHistorial) {
  await signInPosFixture(page, data.org, data.cashier, '/pedidos')
  const sesion = await page.request.get(urlDeAPI(page, 'auth/me'), { headers: { 'X-Waiter-Org': data.org } })
  expect(sesion.status()).toBe(200)
  expect(await sesion.json()).toMatchObject({
    account: { id: data.cashier.id, role: 'cashier' }, restaurants: [{ id: data.restaurant }],
  })
}

async function delegarHistorial(page: Page, data: FixtureHistorial) {
  await signInPosFixture(page, data.org, data.owner, '/organizacion')
  const headers = { 'X-Waiter-Org': data.org }
  const configuracion = await page.request.get(urlDeAPI(page, 'settings?restaurant_id=' + data.restaurant), { headers })
  expect(configuracion.status()).toBe(200)
  const { role_policy: anterior } = await configuracion.json()
  expect(anterior.cashier).toEqual({ views: ['orders'], actions: ['create_orders', 'charge_orders'] })
  const cashier = { ...anterior.cashier, views: [...anterior.cashier.views, 'history'] }
  const delegada = await page.request.put(urlDeAPI(page, 'settings/roles'), { headers, data: { ...anterior, cashier } })
  expect(delegada.status()).toBe(200)
  expect(await delegada.json()).toMatchObject({ role_policy: { cashier } })
}

function comprobarPedido(order: CoreOrder, data: FixtureHistorial, mysql: CoreOrder) {
  expect(order).toMatchObject({ id: data.order, state: 'paid', number: 'DI-001', ...IMPORTES })
  expect(order.lines.map(({ id, name, qty, total }) => ({ id, name, qty: Number(qty), total }))).toEqual([
    { id: mysql.lines[0].id, name: 'Arepa Historial QA', qty: 1, total: 14280 },
    { id: mysql.lines[1].id, name: 'Bowl Historial QA', qty: 1, total: 8000 },
  ])
  expect(order.payments).toEqual([expect.objectContaining({
    id: mysql.payments[0].id, method_id: mysql.payments[0].method_id, method: 'Datáfono QA',
    amount: 24280, reference: VOUCHER, received: null,
  })])
}

function traficoDeLectura(response: Response, path: string) {
  return new URL(response.url()).pathname === PREFIJO_POS + path && response.request().method() === 'GET'
}

function filaDeImporte(superficie: Locator, label: string) {
  return superficie.getByText(label, { exact: true }).locator('..')
}

// Falla si Historial incorpora la propina al subtotal de DI-001 o pierde el pago al preparar la cuenta y el comprobante.
browserTest('WT-123 · muestra la cuenta y el comprobante del pago de DI-001', {
  tag: ['@flow:pos-history-review', '@flow:pos-history-print-receipt', '@outcome:display'],
}, async ({ page, browser, baseURL }, testInfo) => {
  browserTest.setTimeout(120_000)
  const data = mysqlHistorial<FixtureHistorial>('seed')
  const listado = 'sales/orders?restaurant_id=' + data.restaurant
  const headers = { 'X-Waiter-Org': data.org }
  await entrarCajero(page, data)
  await expect(page.getByRole('link', { name: 'Historial', exact: true })).toHaveCount(0)
  await page.goto(new URL('/historial', page.url()).href)
  await expect(page).toHaveURL(/\/pedidos$/)
  const base = await page.request.get(urlDeAPI(page, listado), { headers })
  expect(base.status()).toBe(403)

  const owner = await browser.newContext({ baseURL, serviceWorkers: 'block' })
  try {
    await delegarHistorial(await owner.newPage(), data)
  } finally {
    await owner.close()
  }

  const delegated = await browser.newContext({ baseURL, serviceWorkers: 'block', locale: 'es-CO', timezoneId: 'America/Bogota' })
  try {
    await delegated.addInitScript(() => {
      window.print = () => {
        const doc = document.documentElement
        doc.dataset.wt123Impresiones = String(Number(doc.dataset.wt123Impresiones ?? '0') + 1)
      }
    })
    const cashier = await delegated.newPage()
    await entrarCajero(cashier, data)
    const before = mysqlHistorial<CorteHistorial>('read', data.org, String(data.order))
    expect(before).toMatchObject({ shift: data.shift, restaurant: data.restaurant, paid_by: data.cashier.id })
    expect(before.effects).toEqual({ orders: 5, lines: 6, payments: 1, refunds: 0, documents: 0, cash_moves: 0, stock_moves: 0 })
    comprobarPedido(before.order, data, before.order)
    const testigos = []
    for (const witness of data.witnesses) {
      expect(before.orders).toContainEqual({ id: witness.id, number: witness.number, restaurant_id: witness.restaurant, state: 'draft' })
      const detail = await cashier.request.get(urlDeAPI(cashier, 'orders/' + witness.id), { headers })
      const list = await cashier.request.get(urlDeAPI(cashier, 'sales/orders?restaurant_id=' + witness.restaurant), { headers })
      expect(detail.status()).toBe(404)
      expect(list.status()).toBe(404)
      testigos.push({ pedido: witness.id, sede: witness.restaurant, detalle: detail.status(), listado: list.status() })
    }

    const [history] = await Promise.all([
      cashier.waitForResponse(r => traficoDeLectura(r, 'sales/orders') && new URL(r.url()).searchParams.get('restaurant_id') === String(data.restaurant)),
      cashier.getByRole('link', { name: 'Historial', exact: true }).click(),
    ])
    await expect(cashier).toHaveURL(/\/historial$/)
    expect(history.status()).toBe(200)
    const { orders } = await history.json() as { orders: CoreOrder[] }
    expect(orders.map(order => order.id)).toEqual([data.order])
    comprobarPedido(orders[0], data, before.order)

    const rows = cashier.getByRole('button', { name: /^Pedido# / })
    await expect(rows).toHaveCount(1)
    const search = cashier.getByRole('textbox', { name: 'Buscar por número o cliente', exact: true })
    for (const draft of data.drafts) {
      expect(before.orders).toContainEqual({ id: draft.id, number: draft.number, restaurant_id: data.restaurant, state: 'draft' })
      await search.fill(draft.number)
      await expect(rows).toHaveCount(0)
    }
    await search.fill('DI-001')
    for (const [filter, count] of [['Todos', 1], ['Para llevar', 0], ['Domicilio', 0], ['En mesa', 1]] as const) {
      await cashier.getByRole('button', { name: filter, exact: true }).click()
      await expect(rows).toHaveCount(count)
    }

    const [detalle] = await Promise.all([
      cashier.waitForResponse(r => traficoDeLectura(r, 'orders/' + data.order)),
      cashier.getByRole('button', { name: 'Pedido# DI-001', exact: true }).click(),
    ])
    expect(detalle.status()).toBe(200)
    const { order } = await detalle.json() as { order: CoreOrder }
    comprobarPedido(order, data, before.order)
    const bill = cashier.getByRole('complementary', { name: 'Información de la cuenta', exact: true })
    await expect(bill.getByText('Arepa Historial QA', { exact: true })).toBeVisible()
    await expect(bill.getByText('Bowl Historial QA', { exact: true })).toBeVisible()
    await expect(bill.getByRole('button', { name: 'Devolver', exact: true })).toHaveCount(0)
    const receipt = cashier.locator('.receipt')
    const subtotalRow = filaDeImporte(bill, 'Subtotal')
    const summary = subtotalRow.locator('..')
    const values = await bill.evaluate(element => {
      const account = element.cloneNode(true) as HTMLElement
      const receipt = account.querySelector('.receipt')
      const printed = receipt?.textContent
      receipt?.remove()
      return { cuenta: account.textContent, comprobante: printed }
    })
    const visibleSubtotal = await subtotalRow.innerText()
    await testInfo.attach('WT-123 · cuenta', { body: await cashier.screenshot(), contentType: 'image/png' })
    await bill.getByRole('button', { name: 'Imprimir', exact: true }).click()
    await expect(cashier.locator('html')).toHaveAttribute('data-wt123-impresiones', '1')
    await cashier.emulateMedia({ media: 'print' })
    await expect(receipt).toBeVisible()
    await testInfo.attach('WT-123 · impresión simulada', { body: await cashier.screenshot(), contentType: 'image/png' })
    await cashier.emulateMedia({ media: 'screen' })

    const after = mysqlHistorial<CorteHistorial>('read', data.org, String(data.order))
    expect(after).toEqual(before)
    await testInfo.attach('WT-123 · mismo pedido y pago', {
      contentType: 'application/json',
      body: JSON.stringify({
        actor: data.cashier.id, org: data.org, sede: data.restaurant, turno: data.shift,
        pedido: order.id, pago: order.payments[0].id, medio: order.payments[0],
        lineas: order.lines.map(({ id, name, qty, total }) => ({ id, name, qty, total })),
        importes: IMPORTES, visibleSubtotal, ...values, testigos, effects: after.effects,
        permisos: { base: base.status(), listaDelegada: history.status(), detalleDelegado: detalle.status() },
        filtros: { todos: 1, enMesa: 1, paraLlevar: 0, domicilio: 0 }, impresionesSimuladas: 1,
      }),
    })

    await expect.soft(subtotalRow).toHaveText('Subtotal$ 20.000', { timeout: 1300 })
    await expect.soft(filaDeImporte(bill, 'Impuestos')).toHaveText('Impuestos$ 2.280', { timeout: 1300 })
    await expect.soft(filaDeImporte(summary, 'Propina')).toHaveText('Propina$ 2.000', { timeout: 1300 })
    await expect.soft(filaDeImporte(bill, 'Total a pagar')).toHaveText('Total a pagar$ 24.280', { timeout: 1300 })
    const payment = bill.getByRole('list', { name: 'Pagos' }).getByRole('listitem')
    await expect.soft(payment).toHaveText('Datáfono QA · ' + VOUCHER + '$ 24.280', { timeout: 1300 })
    await expect.soft(receipt.getByText('No. DI-001', { exact: true })).toHaveCount(1)
    await expect.soft(filaDeImporte(receipt, 'Propina')).toHaveText('Propina2.000', { timeout: 1300 })
    await expect.soft(filaDeImporte(receipt, 'Consumo')).toHaveText('Consumo22.280', { timeout: 1300 })
    await expect.soft(filaDeImporte(receipt, 'Impuestos incluidos')).toHaveText('Impuestos incluidos2.280', { timeout: 1300 })
    await expect.soft(filaDeImporte(receipt, 'Total')).toHaveText('Total$ 24.280', { timeout: 1300 })
    await expect.soft(filaDeImporte(receipt, 'Datáfono QA · ' + VOUCHER)).toHaveText('Datáfono QA · ' + VOUCHER + '24.280', { timeout: 1300 })
  } finally {
    await delegated.close()
  }
})

type ActorWT138 = { id: number; login: string; password: string }
type SedeWT138 = {
  restaurant: number; order: number; number: string; shift: number
  payment: number; refund: number; reason: string; amount: number
}
type FixtureWT138 = {
  org: string; today: string; yesterday: string; blocked: ActorWT138; b1: SedeWT138
  a1: SedeWT138 & { actor: ActorWT138 }; a2: SedeWT138 & { actor: ActorWT138 }
}

async function leerHistorialWT138(page: Page, site: SedeWT138, day: string | null, navigate: () => Promise<void>) {
  const [response] = await Promise.all([
    page.waitForResponse((r) => {
      const { searchParams } = new URL(r.url())
      return traficoDeLectura(r, 'sales/orders') && searchParams.get('restaurant_id') === String(site.restaurant)
        && searchParams.get('from') === day && searchParams.get('to') === day
    }),
    navigate(),
  ])
  expect(response.status()).toBe(200)
  const { orders } = await response.json() as { orders: CoreOrder[] }
  const url = new URL(response.url())
  expect(url.searchParams.get('limit')).toBe('200')
  return { ids: orders.map(({ id }) => id), url: url.pathname + url.search, method: response.request().method() }
}

async function elegirDiaWT138(page: Page, day: string) {
  const period = page.getByRole('group', { name: 'Periodo', exact: true })
  await period.getByLabel('Desde', { exact: true }).fill(day)
  await period.getByLabel('Hasta', { exact: true }).fill(day)
}

async function comprobarCuentaWT138(page: Page, site: SedeWT138, label: string) {
  const [detail] = await Promise.all([
    page.waitForResponse((r) => traficoDeLectura(r, 'orders/' + site.order)),
    page.getByRole('button', { name: 'Pedido# ' + site.number, exact: true }).click(),
  ])
  expect(detail.status()).toBe(200)
  const { order } = await detail.json() as { order: CoreOrder }
  expect(order).toMatchObject({
    id: site.order, number: site.number, state: 'paid', paid: site.amount, refunded: site.amount,
    lines: [expect.objectContaining({ name: 'Plato histórico ' + label, total: site.amount })],
    payments: [expect.objectContaining({ id: site.payment, amount: site.amount, reference: site.number })],
  })
  const bill = page.getByRole('complementary', { name: 'Información de la cuenta', exact: true })
  await expect(bill.getByText('Plato histórico ' + label, { exact: true })).toBeVisible()
  const amount = new Intl.NumberFormat('es-CO').format(site.amount)
  await expect(filaDeImporte(bill, 'Devuelto')).toContainText(amount)
  await expect(bill.getByRole('button', { name: 'Devolver', exact: true })).toHaveCount(0)
  return { pedido: order.id, lineas: order.lines.map(({ id }) => id), pago: site.payment, metodo: detail.request().method(),
    ruta: new URL(detail.url()).pathname }
}

async function cotejarDevolucionWT138(page: Page, site: SedeWT138, day: string, headers: Record<string, string>) {
  const query = new URLSearchParams({ restaurant_id: String(site.restaurant), from: day, to: day })
  const refundUrl = 'refunds?' + query
  const closingUrl = 'shifts/' + site.shift + '/closing'
  const [refundResponse, closingResponse] = await Promise.all([
    page.request.get(urlDeAPI(page, refundUrl), { headers }),
    page.request.get(urlDeAPI(page, closingUrl), { headers }),
  ])
  expect(refundResponse.status()).toBe(200)
  expect(closingResponse.status()).toBe(200)
  expect(await refundResponse.json()).toMatchObject({ refunds: [{
    id: site.refund, order_id: site.order, order_number: site.number, restaurant_id: site.restaurant,
    shift_id: site.shift, reason: site.reason, total: site.amount,
    payments: [expect.objectContaining({ amount: site.amount, type: 'cash' })],
  }] })
  expect(await closingResponse.json()).toMatchObject({
    cash_payments: site.amount, refunds_cash: site.amount, expected_cash: 0, cash_moves: [],
  })
  return { devolucion: site.refund, motivo: site.reason, caja: site.shift, esperado: 0, importe: site.amount,
    consultas: [{ method: 'GET', url: refundUrl }, { method: 'GET', url: closingUrl }] }
}

// Falla si se pierde el pedido anterior de A2 en la interfaz, se mezclan sedes o una lectura modifica datos de negocio.
browserTest('WT-138 · Historial abre el pedido anterior de A2 y conserva Hoy y el aislamiento', {
  tag: ['@flow:pos-history-review', '@outcome:display'],
}, async ({ page, browser, baseURL }, testInfo) => {
  browserTest.setTimeout(120_000)
  const fixture = mysqlHistorial<FixtureWT138>('seed-wt138')
  const { a1, a2, b1, blocked, org, today, yesterday } = fixture
  const headers = { 'X-Waiter-Org': org }
  const before = mysqlHistorial<unknown>('read-wt138', org)
  const contextA1 = await browser.newContext({ baseURL, serviceWorkers: 'block', locale: 'es-CO', timezoneId: 'UTC' })
  const ahead = 'Pacific/Kiritimati'
  const clientZone = new Date().toLocaleDateString('en-CA', { timeZone: ahead }) === today ? 'Pacific/Pago_Pago' : ahead
  const contextA2 = await browser.newContext({ baseURL, serviceWorkers: 'block', locale: 'es-CO', timezoneId: clientZone })
  try {
    await signInPosFixture(page, org, blocked, '/pedidos')
    await expect(page.getByRole('link', { name: 'Historial', exact: true })).toHaveCount(0)
    await page.goto(new URL('/historial', page.url()).href)
    await expect(page).toHaveURL(/\/pedidos$/)
    const disallowed = await page.request.get(urlDeAPI(page, 'sales/orders?restaurant_id=' + a1.restaurant), { headers })
    expect(disallowed.status()).toBe(403)

    const current = await contextA1.newPage()
    const previous = await contextA2.newPage()
    await signInPosFixture(current, org, a1.actor, '/dashboard')
    await signInPosFixture(previous, org, a2.actor, '/dashboard')
    const deviceDay = await previous.evaluate(() => new Date().toLocaleDateString('en-CA'))
    expect(deviceDay).not.toBe(today)
    const mutations: string[] = []
    for (const [screen, site] of [[current, a1], [previous, a2]] as const) {
      screen.on('request', (request) => {
        const path = new URL(request.url()).pathname
        if (!['GET', 'HEAD', 'OPTIONS'].includes(request.method()) && path.startsWith(PREFIJO_POS)
          && /^(sales|orders|shifts|refunds|documents|billing|inventory)\b/.test(path.slice(PREFIJO_POS.length))) {
          mutations.push(request.method() + ' ' + path)
        }
      })
      const auth = await screen.request.get(urlDeAPI(screen, 'auth/me'), { headers })
      expect(auth.status()).toBe(200)
      expect(await auth.json()).toMatchObject({
        account: { id: site.actor.id, role: 'admin' }, restaurants: [{ id: site.restaurant }],
      })
    }

    const openHistory = (screen: Page) => screen.getByRole('link', { name: 'Historial', exact: true }).click()
    const todayA2 = await leerHistorialWT138(previous, a2, null, () => openHistory(previous))
    expect(todayA2.ids).toEqual([])
    const range = previous.getByRole('group', { name: 'Periodo', exact: true })
    await expect(range.getByLabel('Desde', { exact: true })).toHaveValue('')
    await expect(range.getByLabel('Hasta', { exact: true })).toHaveValue('')
    const datedA2 = await leerHistorialWT138(previous, a2, yesterday, () => elegirDiaWT138(previous, yesterday))
    expect(datedA2.ids).toEqual([a2.order])
    const accountA2 = await comprobarCuentaWT138(previous, a2, 'A2')
    const refundA2 = await cotejarDevolucionWT138(previous, a2, yesterday, headers)
    const resetA2 = await leerHistorialWT138(previous, a2, null, () => range.getByRole('button', { name: 'Hoy', exact: true }).click())
    expect(resetA2.ids).toEqual([])
    await expect(previous.getByText('Selecciona una cuenta', { exact: true })).toBeVisible()

    const todayA1 = await leerHistorialWT138(current, a1, null, () => openHistory(current))
    expect(todayA1.ids).toEqual([a1.order])
    const accountA1 = await comprobarCuentaWT138(current, a1, 'A1')
    const refundA1 = await cotejarDevolucionWT138(current, a1, today, headers)
    const datedA1 = await leerHistorialWT138(current, a1, yesterday, () => elegirDiaWT138(current, yesterday))
    expect(datedA1.ids).toEqual([])
    await expect(current.getByRole('button', { name: 'Pedido# ' + a2.number, exact: true })).toHaveCount(0)
    const denied: { sede: number; detalle: number; listado: number }[] = []
    for (const site of [a2, b1]) {
      const dated = 'sales/orders?restaurant_id=' + site.restaurant + '&from=' + yesterday + '&to=' + yesterday
      const [order, list] = await Promise.all([
        current.request.get(urlDeAPI(current, 'orders/' + site.order), { headers }),
        current.request.get(urlDeAPI(current, dated), { headers }),
      ])
      expect(order.status()).toBe(404)
      expect(list.status()).toBe(404)
      denied.push({ sede: site.restaurant, detalle: order.status(), listado: list.status() })
    }

    expect(mutations).toEqual([])
    expect(mysqlHistorial<unknown>('read-wt138', org)).toEqual(before)
    console.log('WT-138 · A2 Encargado #' + a2.actor.id + ' · pedido anterior #' + a2.order
      + ' devuelto por 8.000 COP · A1 Encargado #' + a1.actor.id + ' · Hoy y cajas conciliados · cuatro 404 · cero mutaciones')
    await testInfo.attach('WT-138 · Historial por fecha y lectura por sede', {
      contentType: 'application/json',
      body: JSON.stringify({
        a2: { actor: a2.actor.id, sede: a2.restaurant, deviceDay, organizationDay: today, todayA2, datedA2, accountA2, refundA2, resetA2 },
        a1: { actor: a1.actor.id, sede: a1.restaurant, todayA1, datedA1, accountA1, refundA1 },
        denied, forbiddenWithoutHistory: disallowed.status(), mutations, mysql: 'iguales antes y después',
      }),
    })
  } finally {
    await Promise.all([contextA1.close(), contextA2.close()])
  }
})
