import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, test as browserTest, type Locator, type Page, type Response } from '@playwright/test'

import type { CoreOrder } from '@/lib/services/core/sales'

import { createPaidHistory, expectNoHorizontalDocumentOverflow, expectReachable } from '../helpers/ronda'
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

// La fixture obtiene una sesión real en el ámbito de la organización sintética de esta ejecución.
async function autenticar(page: Page, org: string, actor: ActorHistorial, destino: string) {
  const origin = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117')
  origin.hostname = org + '.localhost'
  const session = await page.request.post(new URL(PREFIJO_POS + 'auth/login', origin).href, {
    headers: { 'X-Waiter-Org': org },
    data: { login: actor.login, password: actor.password },
  })
  expect(session.status()).toBe(200)
  expect(await session.json()).toMatchObject({ account: { id: actor.id } })
  await page.goto(new URL('/login', origin).href)
  await expect(page).toHaveURL(new URL(destino, origin).href, { timeout: 30_000 })
}

async function entrarCajero(page: Page, data: FixtureHistorial) {
  await autenticar(page, data.org, data.cashier, '/pedidos')
  const sesion = await page.request.get(urlDeAPI(page, 'auth/me'), { headers: { 'X-Waiter-Org': data.org } })
  expect(sesion.status()).toBe(200)
  expect(await sesion.json()).toMatchObject({
    account: { id: data.cashier.id, role: 'cashier' }, restaurants: [{ id: data.restaurant }],
  })
}

async function delegarHistorial(page: Page, data: FixtureHistorial) {
  await autenticar(page, data.org, data.owner, '/organizacion')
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
