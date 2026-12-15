import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, type Locator, type Page } from '@playwright/test'

import { createPendingCheckout, expectNoHorizontalDocumentOverflow, expectReachable, qaApi } from '../helpers/ronda'
import { test } from '../helpers/rondaFixture'
import { RONDA_VIEWPORTS } from '../helpers/viewports'

for (const viewport of RONDA_VIEWPORTS) {
  // Falla si Pedidos recorta la búsqueda o Crear pedido a este ancho, pierde la cuenta de $ 38.900 o no recupera la lista al limpiar.
  test(`pedidos permite buscar, filtrar y crear con $ 38.900 en ${viewport.alias}`, {
    tag: ['@flow:pos-orders-review', '@flow:pos-order-create', '@outcome:display', '@outcome:success', `@viewport:${viewport.alias}`],
  }, async ({ page }) => {
    await page.goto('/dashboard')
    await expect(page).toHaveURL(/\/dashboard$/)
    const order = await createPendingCheckout(page, viewport.alias)

    await page.getByRole('link', { name: 'Pedidos', exact: true }).click()
    await expect(page).toHaveURL(/\/pedidos$/)
    const orderCard = page.getByRole('article', { name: `Cuenta ${order.number}`, exact: true })
    await expect(orderCard).toContainText(order.customerName)
    await expect(orderCard).toContainText('$ 38.900')
    const cards = page.getByRole('article', { name: /^Cuenta / })
    const initialCount = await cards.count()

    await page.setViewportSize(viewport)
    await expectNoHorizontalDocumentOverflow(page)
    const search = page.getByRole('textbox', { name: 'Buscar por número o cliente', exact: true })
    const searchGeometry = await expectReachable<HTMLInputElement>(search, 'el buscador de Pedidos')
    expect(searchGeometry.width).toBeGreaterThanOrEqual(44)
    expect(searchGeometry.height).toBeGreaterThanOrEqual(44)
    if (viewport.alias === 'compact') expect(searchGeometry.fontSize).toBeGreaterThanOrEqual(16)

    await search.fill(order.number)
    await expect(cards).toHaveCount(1)
    await expect(orderCard).toContainText(order.customerName)
    await expect(orderCard).toContainText('$ 38.900')
    await search.fill(order.customerName)
    await expect(cards).toHaveCount(1)
    await expect(orderCard).toContainText(order.number)
    await expect(orderCard).toContainText('$ 38.900')

    const pending = page.getByRole('button', { name: 'Sin enviar 1', exact: true })
    const pendingGeometry = await expectReachable(pending, 'el filtro Sin enviar')
    expect(pendingGeometry.width).toBeGreaterThanOrEqual(44)
    expect(pendingGeometry.height).toBeGreaterThanOrEqual(44)
    await pending.click()
    await expect(pending).toHaveAttribute('aria-pressed', 'true')
    await expect(cards).toHaveCount(1)
    await expect(orderCard).toContainText('$ 38.900')
    await expect(page.getByText(`1 de ${initialCount} pedidos`, { exact: true })).toBeVisible()

    const clear = page.getByRole('button', { name: 'Limpiar filtros', exact: true })
    const clearGeometry = await expectReachable(clear, 'Limpiar filtros')
    expect(clearGeometry.width).toBeGreaterThanOrEqual(44)
    expect(clearGeometry.height).toBeGreaterThanOrEqual(44)
    await clear.click()
    await expect(search).toHaveValue('')
    await expect(cards).toHaveCount(initialCount)
    await expect(orderCard).toContainText(order.customerName)
    await expect(page.getByRole('button', { name: `Todos ${initialCount}`, exact: true })).toHaveAttribute('aria-pressed', 'true')
    await expect(page.getByText(`${initialCount} de ${initialCount} pedidos`, { exact: true })).toBeVisible()
    await expectNoHorizontalDocumentOverflow(page)

    const create = page.getByRole('link', { name: 'Crear pedido', exact: true })
    const createGeometry = await expectReachable(create, 'Crear pedido')
    expect(createGeometry.width).toBeGreaterThanOrEqual(44)
    expect(createGeometry.height).toBeGreaterThanOrEqual(44)
    await create.click()
    await expect(page).toHaveURL(/\/pedidos\/nuevo$/)
    const destination = page.getByRole('dialog', { name: 'Crear pedido', exact: true })
    await expect(destination).toContainText('¿Dónde se atenderá este pedido?')
    await expect(destination.getByRole('button', { name: 'Seleccionar una mesa', exact: true })).toBeEnabled()
    await expect(destination.getByRole('button', { name: 'Para llevar o domicilio', exact: true })).toBeEnabled()
  })
}

const TAXED_PRODUCT = 'Plato gravado QA r3'
type TaxedOrder = { id: number; number: string; customer_name: string; subtotal: number; tax: number; total: number; state: string; paid: number; change: number }

async function expectTaxedAmounts(scope: Page | Locator) {
  await expect(scope.getByText('Subtotal', { exact: true }).locator('..')).toContainText('$ 10.000')
  await expect(scope.getByText('$ 1.900', { exact: true })).toBeVisible()
  await expect(scope.getByText('Total a pagar', { exact: true }).locator('..')).toContainText('$ 11.900')
}

async function prepareTaxedCart(page: Page, customer: string, inTable = false) {
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/dashboard')
  await page.getByRole('link', { name: 'Pedidos', exact: true }).click()
  await page.getByRole('link', { name: 'Crear pedido', exact: true }).click()
  const destination = page.getByRole('dialog', { name: 'Crear pedido', exact: true })
  if (inTable) {
    await destination.getByRole('button', { name: 'Seleccionar una mesa', exact: true }).click()
    await page.getByRole('tab', { name: 'Salón QA r3', exact: true }).click()
    await page.getByRole('button', { name: /^Mesa 931\b/ }).click()
    await page.getByRole('button', { name: 'Continuar', exact: true }).click()
  } else {
    await destination.getByRole('button', { name: 'Para llevar o domicilio', exact: true }).click()
    await page.getByRole('radio', { name: 'Para llevar', exact: true }).click()
  }
  await page.getByRole('textbox', { name: 'Nombre del cliente', exact: true }).fill(customer)
  await page.getByRole('button', { name: 'Continuar', exact: true }).click()
  const menu = page.getByRole('region', { name: 'Lista del menú', exact: true })
  await menu.getByRole('textbox', { name: 'Buscar plato', exact: true }).fill(TAXED_PRODUCT)
  await menu.getByRole('listitem').filter({ hasText: TAXED_PRODUCT }).getByRole('button', { name: 'Agregar', exact: true }).click()
  await page.getByRole('dialog', { name: 'Agregar plato', exact: true }).getByRole('button', { name: 'Agregar al carrito', exact: true }).click()
  await expectTaxedAmounts(page.getByRole('region', { name: 'Detalle del pedido', exact: true }))
  await page.getByRole('button', { name: 'Continuar', exact: true }).click()
  await expectTaxedAmounts(page)
}

// Falla si el asistente confirma 14.161 por un plato de 11.900, o si una ronda vuelve a añadir el IVA al precio final.
test('el asistente y la ronda conservan el precio final de $ 11.900', {
  tag: ['@flow:pos-order-create', '@flow:pos-order-add-round', '@outcome:success', '@outcome:display'],
}, async ({ page }) => {
  const customer = `Importes QA r3 ${crypto.randomUUID()}`
  await prepareTaxedCart(page, customer, true)
  const [response] = await Promise.all([
    page.waitForResponse((response) => response.request().method() === 'POST' && response.url().endsWith('/api/pos/v1/orders')),
    page.getByRole('button', { name: 'Crear pedido y enviar a cocina', exact: true }).click(),
  ])
  expect(response.status()).toBe(201)
  const { order } = await response.json() as { order: TaxedOrder }
  expect({ subtotal: order.subtotal, tax: order.tax, total: order.total }).toEqual({ subtotal: 10000, tax: 1900, total: 11900 })
  await expect(page).toHaveURL(/\/pedidos$/)
  const account = page.getByRole('article', { name: `Cuenta ${order.number}`, exact: true })
  await expect(account).toContainText(customer)
  await expect(account).toContainText('$ 11.900')
  await page.getByRole('link', { name: 'Mesas', exact: true }).click()
  await page.getByRole('combobox', { name: 'Cambiar de piso', exact: true }).selectOption({ label: 'Salón QA r3' })
  await page.getByRole('button', { name: /^Mesa 931:/ }).click()
  await page.getByRole('toolbar', { name: 'Mesa seleccionada:', exact: true }).getByRole('button', { name: 'Detalle de mesa', exact: true }).click()
  await page.getByRole('dialog', { name: 'Detalle de mesa · 931', exact: true }).getByRole('button', { name: 'Nuevo pedido', exact: true }).click()
  const round = page.getByRole('dialog', { name: 'Agregar del menú', exact: true })
  await round.getByRole('textbox', { name: 'Buscar plato', exact: true }).fill(TAXED_PRODUCT)
  await round.getByRole('article', { name: TAXED_PRODUCT, exact: true }).getByRole('button', { name: 'Agregar', exact: true }).click()
  await expectTaxedAmounts(round.getByRole('complementary', { name: 'Nueva ronda', exact: true }))
  await round.getByRole('button', { name: 'Guardar y enviar a cocina', exact: true }).click()
  await expect(page).toHaveURL(/\/salon$/)
  const after = await qaApi<{ order: TaxedOrder }>(page, `orders/${order.id}`)
  expect({ subtotal: after.order.subtotal, tax: after.order.tax, total: after.order.total }).toEqual({ subtotal: 20000, tax: 3800, total: 23800 })
})

// Falla si al cortar la red se registra o cobra el plato por 14.161, cambia el vuelto de 8.100 o se sincroniza otro importe.
test('el cobro en emergencia conserva $ 11.900 y cambio de $ 8.100', {
  tag: ['@flow:pos-emergency-order', '@outcome:success', '@outcome:display'],
}, async ({ page, context }) => {
  const customer = `Emergencia gravada QA r3 ${crypto.randomUUID()}`
  await prepareTaxedCart(page, customer)
  await context.setOffline(true)
  try {
    await page.getByRole('button', { name: 'Continuar al pago', exact: true }).click()
    const payment = page.getByRole('dialog', { name: 'Cobrar sin conexión', exact: true })
    await expect(payment).toContainText('$ 11.900')
    await payment.getByRole('textbox', { name: 'Efectivo recibido', exact: true }).fill('20000')
    await expect(payment.getByText('Cambio: $ 8.100', { exact: true })).toBeVisible()
    await payment.getByRole('button', { name: 'Registrar pago', exact: true }).click()
    await expect(payment).toHaveCount(0)
    await expect(page.getByText('Pedido guardado sin conexión', { exact: true })).toBeVisible()
    const [response] = await Promise.all([
      page.waitForResponse((response) => response.request().method() === 'POST'
        && response.url().endsWith('/api/pos/v1/orders') && response.request().postDataJSON().customer_name === customer),
      context.setOffline(false),
    ])
    const { order: synced } = await response.json() as { order: TaxedOrder }
    await expect.poll(async () => {
      const { order } = await qaApi<{ order: TaxedOrder }>(page, `orders/${synced.id}`)
      return { total: order.total, tax: order.tax, state: order.state, paid: order.paid, change: order.change }
    }).toEqual({ total: 11900, tax: 1900, state: 'paid', paid: 11900, change: 8100 })
  } finally {
    await context.setOffline(false)
  }
})


type OrderCustomer = { id: number; name: string }
type CustomerCase = {
  site: { id: number; tableId: number; number: number }
  neighbor: { tableId: number; number: number }
  waiter: { id: number; login: string; password: string }
  products: { name: string }[]
  query: string
  ownCustomer: OrderCustomer
  foreignCustomer: OrderCustomer
}
type LinkedOrder = {
  id: number
  table_id: number
  customer_id: number | null
  customer_name: string
  waiter: { id: number }
  payments: unknown[]
}

async function openOrderFromTable(page: Page, table: number) {
  await page.getByRole('button', { name: 'Mesa ' + table + ': Disponible', exact: true }).click()
  await page.getByRole('toolbar', { name: 'Mesa seleccionada:', exact: true })
    .getByRole('button', { name: 'Crear pedido', exact: true }).click()
  await expect(page).toHaveURL(/\/salon\/nuevo\?mesa=/)
}

async function submitTableOrder(page: Page, product: string) {
  await page.getByRole('button', { name: 'Continuar', exact: true }).click()
  const menu = page.getByRole('region', { name: 'Lista del menú', exact: true })
  await menu.getByRole('textbox', { name: 'Buscar plato', exact: true }).fill(product)
  await menu.getByRole('listitem').filter({ hasText: product }).getByRole('button', { name: 'Agregar', exact: true }).click()
  await page.getByRole('dialog', { name: 'Agregar plato', exact: true }).getByRole('button', { name: 'Agregar al carrito', exact: true }).click()
  await page.getByRole('button', { name: 'Continuar', exact: true }).click()
  const [response] = await Promise.all([
    page.waitForResponse((reply) => reply.request().method() === 'POST' && reply.url().endsWith('/api/pos/v1/orders')),
    page.getByRole('button', { name: 'Crear pedido y enviar a cocina', exact: true }).click(),
  ])
  expect(response.status()).toBe(201)
  const { order } = await response.json() as { order: LinkedOrder }
  await expect(page).toHaveURL(/\/salon$/)
  return (await qaApi<{ order: LinkedOrder }>(page, 'orders/' + order.id)).order
}

// Falla si desde Mesas sólo se puede escribir el nombre, si la selección pierde el ID o si el cliente se vuelve obligatorio.
test('WT-121 · selecciona cliente propio y guarda sin cliente', {
  tag: ['@flow:pos-order-customer', '@outcome:success'],
}, async ({ page, browser }, testInfo) => {
  test.setTimeout(100_000)
  const seed = resolve(__dirname, '../../../scripts/calidad/servicio_ronda.py')
  const data = JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [seed, 'seed-wt121'], { encoding: 'utf8' })) as CustomerCase
  await page.goto('/dashboard')
  await qaApi(page, 'shifts', { method: 'POST', data: { restaurant_id: data.site.id, opening_cash: 0, notes: 'QA WT-121' } })
  await qaApi(page, 'settings?restaurant_id=' + data.site.id, { method: 'PATCH', data: { kitchen_prepay_roles: [] } })

  const context = await browser.newContext({
    baseURL: process.env.POS_URL ?? 'http://127.0.0.1:3117', serviceWorkers: 'block',
    storageState: { cookies: [], origins: [] }, viewport: { width: 1440, height: 900 },
  })
  try {
    const waiter = await context.newPage()
    await waiter.goto('/login')
    const signIn = waiter.getByRole('button', { name: 'Entrar', exact: true })
    await expect(async () => {
      await waiter.getByLabel('Usuario o correo', { exact: true }).fill(data.waiter.login, { timeout: 2_000 })
      await waiter.getByLabel('Contraseña', { exact: true }).fill(data.waiter.password, { timeout: 2_000 })
      await expect(signIn).toBeEnabled({ timeout: 1_000 })
    }).toPass({ timeout: 15_000 })
    await signIn.click()
    await expect(waiter).toHaveURL(/\/salon$/, { timeout: 30_000 })

    const lookup = await qaApi<{ customers: OrderCustomer[] }>(waiter, 'customers?q=' + encodeURIComponent(data.query))
    const visibleIds = lookup.customers.map((customer) => customer.id)
    expect(visibleIds).toEqual([data.ownCustomer.id])
    const initial = await qaApi<{ orders: LinkedOrder[] }>(waiter, 'orders?restaurant_id=' + data.site.id)
    expect(initial.orders).toHaveLength(0)
    await openOrderFromTable(waiter, data.site.number)
    await expect(waiter.getByRole('textbox', { name: 'Nombre del cliente', exact: true })).toBeVisible()

    const entry = testInfo.outputPath('wt121-asistente.png')
    await waiter.screenshot({ path: entry })
    await testInfo.attach('WT-121 · asistente', { path: entry, contentType: 'image/png' })
    await testInfo.attach('WT-121 · contexto inicial', {
      contentType: 'application/json',
      body: JSON.stringify({
        restaurant: data.site.id, actor: data.waiter.id, own: data.ownCustomer.id,
        foreign: data.foreignCustomer.id, visibleIds, initialOrders: initial.orders.length,
      }),
    })

    const search = waiter.getByRole('textbox', { name: 'Buscar cliente registrado', exact: true })
    await expect(search).toBeVisible({ timeout: 5_000 })
    await search.fill(data.query)
    const ownChoice = waiter.getByRole('button', { name: data.ownCustomer.name, exact: true })
    await expect(ownChoice).toBeVisible()
    await expect(waiter.getByRole('button', { name: data.foreignCustomer.name, exact: true })).toHaveCount(0)
    await ownChoice.click()
    await expect(waiter.getByRole('textbox', { name: 'Nombre del cliente', exact: true })).toHaveValue(data.ownCustomer.name)
    const selected = testInfo.outputPath('wt121-cliente-elegido.png')
    await waiter.screenshot({ path: selected })
    await testInfo.attach('WT-121 · cliente elegido', { path: selected, contentType: 'image/png' })
    const linked = await submitTableOrder(waiter, data.products[0].name)
    expect(linked).toMatchObject({
      table_id: data.site.tableId, customer_id: data.ownCustomer.id, customer_name: data.ownCustomer.name,
      waiter: { id: data.waiter.id }, payments: [],
    })

    await openOrderFromTable(waiter, data.neighbor.number)
    await expect(waiter.getByRole('textbox', { name: 'Nombre del cliente', exact: true })).toHaveValue('')
    const unlinked = await submitTableOrder(waiter, data.products[0].name)
    expect(unlinked).toMatchObject({
      table_id: data.neighbor.tableId, customer_id: null, customer_name: '',
      waiter: { id: data.waiter.id }, payments: [],
    })
    const orders = await qaApi<{ orders: LinkedOrder[] }>(waiter, 'orders?restaurant_id=' + data.site.id)
    expect(orders.orders.map((order) => order.id).sort((a, b) => a - b)).toEqual([linked.id, unlinked.id].sort((a, b) => a - b))
    await waiter.goto('/organizacion/clientes')
    await expect(waiter).not.toHaveURL(/\/organizacion\/clientes\/?$/)
    await testInfo.attach('WT-121 · pedidos y ámbito', {
      contentType: 'application/json',
      body: JSON.stringify({
        restaurant: data.site.id, actor: data.waiter.id,
        orders: [linked, unlinked].map((order) => ({ id: order.id, table: order.table_id, customer: order.customer_id, payments: order.payments.length })),
      }),
    })
  } finally {
    await context.close()
  }
})

type Wt130Order = { id: number; number: string }
type Wt130Actor = { id: number; login: string; password: string }
type Wt130Fixture = {
  organization: string; restaurant: number; cashier: Wt130Actor; reader: Wt130Actor
  mixed: Wt130Order; served: Wt130Order; prepay: Wt130Order; partial: Wt130Order; takeout: Wt130Order
}

async function enterOrders(page: Page, data: Wt130Fixture, actor: Wt130Actor, home: '/pedidos' | '/salon') {
  const organization = data.organization
  const base = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117')
  const login = new URL('/login', base)
  login.searchParams.set('org', organization)
  await page.goto(login.href)
  const submit = page.getByRole('button', { name: 'Entrar', exact: true })
  await expect(async () => {
    await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.login, { timeout: 2_000 })
    await page.getByLabel('Contraseña', { exact: true }).fill(actor.password, { timeout: 2_000 })
    await expect(submit).toBeEnabled({ timeout: 1_000 })
  }).toPass({ timeout: 15_000 })
  const tenant = new URL(base)
  tenant.hostname = organization + '.localhost'
  const [sessionPass] = await Promise.all([
    page.waitForResponse((response) => response.url() === new URL('/experience/api/pos/v1/auth/pass', tenant).href
      && response.request().method() === 'POST'),
    submit.click(),
  ])
  expect(sessionPass.status()).toBe(200)
  await expect(page).toHaveURL(new URL(home, tenant).href, { timeout: 30_000 })
  const session = await page.request.get(new URL('/experience/api/pos/v1/auth/me', tenant).href, {
    headers: { 'X-Waiter-Org': organization },
  })
  expect(session.status()).toBe(200)
  expect(await session.json()).toMatchObject({ account: { id: actor.id }, restaurants: [{ id: data.restaurant }] })
  if (home !== '/pedidos') await page.goto(new URL('/pedidos', tenant).href)
  await expect(page.getByRole('textbox', { name: 'Buscar por número o cliente', exact: true })).toBeVisible()
}

async function searchOrder(page: Page, order: Wt130Order) {
  const reset = page.getByRole('button', { name: 'Limpiar filtros', exact: true })
  if (await reset.isVisible()) await reset.click()
  await page.getByRole('textbox', { name: 'Buscar por número o cliente', exact: true }).fill(order.number)
  const card = page.getByRole('article', { name: 'Cuenta ' + order.number, exact: true })
  await expect(card).toBeVisible()
  return card
}

// Falla si Caja pierde los grupos o el 33 % de DI-003, ofrece cobro durante el servicio o bloquea el prepago permitido.
test('WT-130 · Caja conserva el estado de cocina y habilita sólo el cobro aplicable', {
  tag: ['@flow:pos-orders-review', '@outcome:display'],
}, async ({ browser }, testInfo) => {
  test.setTimeout(110_000)
  const seed = resolve(__dirname, '../../../scripts/calidad/servicio_ronda.py')
  const python = process.env.PYTHON ?? 'python'
  const data = JSON.parse(execFileSync(python, [seed, 'seed-wt130'], { encoding: 'utf8' })) as Wt130Fixture
  const isolated = { viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' as const,
    storageState: { cookies: [], origins: [] } }
  const cashierContext = await browser.newContext(isolated)
  const readerContext = await browser.newContext(isolated)

  try {
    const cashier = await cashierContext.newPage()
    await enterOrders(cashier, data, data.cashier, '/pedidos')
    const mixed = await searchOrder(cashier, data.mixed)
    const ready = cashier.getByRole('button', { name: 'Listos para servir 1', exact: true })
    await ready.click()
    await expect(ready).toHaveAttribute('aria-pressed', 'true')
    await expect(mixed.getByText('Listo para servir', { exact: true })).toBeVisible()
    await expect(mixed.getByText('Avance del servicio 33 %', { exact: true })).toBeVisible()
    await expect(mixed.getByText('$ 36.000', { exact: true })).toBeVisible()

    await mixed.getByText('Ver consumo · 3 ítems', { exact: true }).click()
    for (const [group, plate, value] of [
      ['Servido', '1 × Arepa servida', '$ 16.000'],
      ['Listos para servir', '1 × Sopa lista', '$ 12.000'],
      ['En progreso', '1 × Postre en cocina', '$ 8.000'],
    ]) {
      const section = mixed.getByRole('region', { name: group, exact: true })
      await expect(section.getByRole('listitem')).toHaveCount(1)
      await expect(section.getByText(plate, { exact: true })).toBeVisible()
      await expect(section.getByText(value, { exact: true })).toBeVisible()
    }
    await expect(mixed.getByRole('link', { name: 'Cobrar', exact: true })).toHaveCount(0)
    const capture = testInfo.outputPath('wt130-di003.png')
    await mixed.screenshot({ path: capture })
    await testInfo.attach('WT-130 · DI-003 en Listos', { path: capture, contentType: 'image/png' })

    const served = await searchOrder(cashier, data.served)
    await expect(served.getByText('Esperando pago', { exact: true })).toBeVisible()
    await expect(served.getByRole('link', { name: 'Cobrar', exact: true })).toHaveAttribute('href', '/pago/' + data.served.id)
    for (const order of [data.takeout, data.prepay]) {
      const beforeService = await searchOrder(cashier, order)
      await expect(beforeService.getByText('Sin enviar', { exact: true })).toBeVisible()
      await expect(beforeService.getByRole('link', { name: 'Cobrar', exact: true })).toHaveAttribute('href', '/pago/' + order.id)
    }
    const partial = await searchOrder(cashier, data.partial)
    await expect(partial.getByText('Esperando pago', { exact: true })).toBeVisible()
    await expect(partial.getByRole('link', { name: 'Cobrar', exact: true })).toHaveCount(0)

    const reader = await readerContext.newPage()
    await enterOrders(reader, data, data.reader, '/salon')
    for (const order of [data.served, data.prepay]) {
      const restricted = await searchOrder(reader, order)
      await expect(restricted.getByText('Sin permiso de cobro', { exact: true })).toBeVisible()
      await expect(restricted.getByRole('link', { name: 'Cobrar', exact: true })).toHaveCount(0)
    }

    const saldo = JSON.parse(execFileSync(python, [seed, 'receipt-wt130', String(data.restaurant)], { encoding: 'utf8' }))
    expect(saldo).toEqual({ payments: 0, cash_moves: 0 })
    await testInfo.attach('WT-130 · testigos de Pedidos y saldo', {
      contentType: 'application/json',
      body: JSON.stringify({ organization: data.organization, restaurant: data.restaurant, mixed: data.mixed,
        served: data.served, prepay: data.prepay, takeout: data.takeout, partial: data.partial,
        cashier: data.cashier.id, reader: data.reader.id, saldo }),
    })
  } finally {
    await Promise.all([cashierContext.close(), readerContext.close()])
  }
})
