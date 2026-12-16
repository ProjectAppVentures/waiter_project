import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, type APIResponse, type Page } from '@playwright/test'

import { expectNoHorizontalDocumentOverflow, QA_ORG, qaApi, signInPosFixture } from '../helpers/ronda'
import { test } from '../helpers/rondaFixture'

type Site = { id: number; slug: string; tableId: number; number: number; token: string }
type Fixture = {
  site: Site; neighbor: Site; other: Site;
  products: { id: number; name: string }[];
  waiter: { login: string; password: string };
}
type Order = {
  id: number; number: string; state: string; total: number; service: string;
  lines: { id: number; served_at: string | null }[];
  courses: { id: number }[];
  payments: { amount: number }[];
}

const pos = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117')
const menu = 'http://menu.localhost:' + pos.port
const fixturePath = resolve(__dirname, '../../../scripts/calidad/servicio_ronda.py')

function fixture<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [fixturePath, ...args], { encoding: 'utf8' })) as T
}

async function body<T>(response: APIResponse): Promise<T> {
  expect(response.ok(), String(response.status()) + ' ' + response.url()).toBe(true)
  return await response.json() as T
}

async function orderAt(page: Page, site: Site, product: number, fire: boolean, note: string) {
  const { order } = await qaApi<{ order: Order }>(page, 'orders', {
    method: 'POST',
    data: {
      restaurant_id: site.id, uuid: crypto.randomUUID(), service: 'dine_in', table_id: site.tableId, fire,
      lines: [{ uuid: crypto.randomUUID(), product_id: product, qty: 1, note }],
    },
  })
  return order
}

async function ready(page: Page, order: Order) {
  await qaApi(page, 'courses/' + order.courses[0].id + '/start', { method: 'POST' })
  await qaApi(page, 'lines/ready', { method: 'POST', data: { line_ids: order.lines.map((line) => line.id) } })
}

async function orderById(page: Page, id: number) {
  return (await qaApi<{ order: Order }>(page, 'orders/' + id)).order
}


async function signInWaiter(page: Page, actor: Fixture['waiter']) {
  await page.goto('/login')
  const signIn = page.getByRole('button', { name: 'Entrar', exact: true })
  await expect(async () => {
    await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.login, { timeout: 2_000 })
    await page.getByLabel('Contraseña', { exact: true }).fill(actor.password, { timeout: 2_000 })
    await expect(signIn).toBeEnabled({ timeout: 1_000 })
  }).toPass({ timeout: 15_000 })
  await signIn.click()
  await expect(page).toHaveURL(/\/salon$/, { timeout: 30_000 })
}

async function guestCart(guest: Page, data: Fixture) {
  const api = menu + '/api/v1'
  const entry = menu + '/' + QA_ORG + '/' + data.site.slug + '/t/' + data.site.token
  const headers = { Origin: menu }
  const visit = await body<{ sesion: { id: string } }>(await guest.request.post(api + '/sesiones/', {
    headers, data: { restaurante: QA_ORG, sede: data.site.slug, token: data.site.token },
  }))
  const session = api + '/sesiones/' + visit.sesion.id
  for (const product of data.products) {
    await body(await guest.request.post(session + '/lineas/', {
      headers, data: { producto_id: product.id, cantidad: 1, nota: 'Nota del comensal WT115' },
    }))
  }
  return { entry, headers, session }
}

async function confirmPrepaid(owner: Page, guest: Page, cart: Awaited<ReturnType<typeof guestCart>>, restaurantId: number) {
  const { headers, session } = cart
  const { pedido: uid } = await body<{ pedido: string }>(await guest.request.post(session + '/confirmar/', {
    headers, data: { para_llevar: false },
  }))
  expect(uid).toMatch(/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i)
  await body(await guest.request.post(session + '/pago/simulado/', { headers, data: { metodo: 'tarjeta' } }))
  const { orders } = await qaApi<{ orders: Order[] }>(owner, 'orders?state=paid&restaurant_id=' + restaurantId)
  expect(orders).toHaveLength(1)
  return { uid, prepaid: await orderById(owner, orders[0].id) }
}

// Falla si Mesas abre el borrador en vez del prepago listo o el mismo visitante pierde el paso Entregado.
test('WT-115 · entrega las tres líneas del pedido QR prepagado aunque la mesa tenga un borrador', {
  tag: ['@flow:diner-delivery', '@outcome:success'],
}, async ({ page, browser }) => {
  test.setTimeout(100_000)
  const data = fixture<Fixture>('seed')
  const anonymous = { cookies: [], origins: [] }
  const guestContext = await browser.newContext({ serviceWorkers: 'block', storageState: anonymous })
  const waiterContext = await browser.newContext({ baseURL: pos.origin, storageState: anonymous })
  try {
    await page.goto('/dashboard')
    const guest = await guestContext.newPage()
    const waiter = await waiterContext.newPage()
    const qrCart = await guestCart(guest, data)
    const { entry, headers, session } = qrCart
    const cart = await body<{ total: number; lineas: unknown[] }>(await guest.request.get(session + '/carrito/'))
    expect(cart.total).toBe(43_000)
    expect(cart.lineas).toHaveLength(3)
    const closed = await guest.request.post(session + '/confirmar/', { headers, data: { para_llevar: false } })
    expect(closed.status()).toBe(409)
    expect(await closed.json()).toHaveProperty('error', 'restaurant_closed')
    expect(await body(await guest.request.get(session + '/carrito/'))).toMatchObject(cart)

    for (const venue of [data.site, data.other]) {
      await qaApi(page, 'shifts', { method: 'POST', data: { restaurant_id: venue.id, opening_cash: 0, notes: 'QA WT115' } })
    }
    const { uid, prepaid } = await confirmPrepaid(page, guest, qrCart, data.site.id)
    expect(prepaid).toMatchObject({ total: 43_000, state: 'paid', service: 'dine_in' })
    expect(prepaid.courses).toHaveLength(1)
    expect(prepaid.payments).toHaveLength(1)
    const lineIds = prepaid.lines.map((line) => line.id)
    expect(lineIds).toHaveLength(3)
    const draft = await orderAt(page, data.site, data.products[0].id, true, 'Borrador testigo')
    const neighbor = await orderAt(page, data.neighbor, data.products[0].id, true, 'Otra mesa')
    const other = await orderAt(page, data.other, data.products[0].id, true, 'Otra sede')
    await ready(page, draft)
    await ready(page, prepaid)
    expect((await orderById(page, draft.id)).state).toBe('draft')
    await ready(page, neighbor)
    await ready(page, other)

    await guest.goto(entry + '/estado/' + uid)
    await expect(guest.getByRole('status')).toContainText('Tu pedido está listo')

    await signInWaiter(waiter, data.waiter)
    const panel = waiter.locator('#salon-service')
    await panel.getByRole('combobox').selectOption('all')
    const choice = panel.getByRole('group', { name: 'Mesa 1', exact: true })
    await expect(choice.getByRole('button', { name: 'Pedido ' + draft.number, exact: true })).toBeVisible()
    await choice.getByRole('button', { name: 'Pedido ' + prepaid.number + ' · Prepagado', exact: true }).click()
    const dialog = waiter.getByRole('dialog').filter({ hasText: data.products[2].name })
    await expect(dialog).toBeVisible()
    for (const product of data.products) await expect(dialog.getByText(product.name, { exact: true })).toBeVisible()
    await expect(dialog.getByRole('button', { name: 'Cambiar de mesa' })).toHaveCount(0)
    await waiter.keyboard.press('Escape')
    await expect(dialog).toBeHidden()

    await waiter.getByRole('button', { name: /Notificaciones/ }).click()
    const notice = waiter.locator('a[href="/salon?pedido=' + prepaid.id + '"]').first()
    await expect(notice).toHaveText('Ir a entregarlo')
    await notice.click()
    await expect(dialog).toBeVisible()
    await dialog.getByRole('button', { name: 'Entregar', exact: true }).first().click()
    await expect.poll(async () => (await orderById(page, prepaid.id)).lines.filter((line) => line.served_at).length).toBe(1)
    await dialog.getByRole('button', { name: 'Entregar todo', exact: true }).click()
    await expect(guest.locator('li[aria-current="step"]').getByText('Entregado', { exact: true })).toBeVisible()
    await expect(guest).toHaveURL(entry + '/estado/' + uid)
    await expect(guest.getByRole('button', { name: 'Volver al menú' })).toBeVisible()
    expect(fixture('receipt', uid)).toEqual({
      uid, posId: prepaid.id, orders: 1, courses: 1, payments: 1, served: [...lineIds].sort((a, b) => a - b),
    })
    const unchangedDraft = await orderById(page, draft.id)
    expect(unchangedDraft.state).toBe('draft')
    expect(unchangedDraft.lines.map((line) => line.served_at)).toEqual([null])
    for (const witness of [neighbor, other]) {
      expect((await orderById(page, witness.id)).lines.map((line) => line.served_at)).toEqual([null])
    }
  } finally {
    await waiterContext.close()
    await guestContext.close()
  }
})

function activeFocus() {
  const element = document.activeElement
  if (!element || element === document.body) {
    return { tag: element?.tagName ?? null, name: null, inDialog: false, outlined: false }
  }
  const style = getComputedStyle(element)
  return {
    tag: element.tagName,
    name: element.getAttribute('aria-label') ?? element.textContent?.trim(),
    inDialog: element.closest('[role="dialog"]') !== null,
    outlined: style.outlineStyle !== 'none' && parseFloat(style.outlineWidth) > 0,
  }
}

// Falla si el detalle deja el foco detrás al abrirse o si al cerrarse pierde el selector del prepago.
test('WT-120 · ubica y devuelve el foco del detalle de Mesas con mouse', {
  tag: ['@flow:pos-tables-detail-focus', '@outcome:success'],
}, async ({ page, browser }, testInfo) => {
  test.setTimeout(100_000)
  const data = fixture<Fixture>('seed')
  const anonymous = { cookies: [], origins: [] }
  const guestContext = await browser.newContext({ serviceWorkers: 'block', storageState: anonymous })
  const waiterContext = await browser.newContext({ baseURL: pos.origin, serviceWorkers: 'block', storageState: anonymous })
  try {
    await page.goto('/dashboard')
    await qaApi(page, 'shifts', {
      method: 'POST', data: { restaurant_id: data.site.id, opening_cash: 0, notes: 'QA WT-120' },
    })
    const guest = await guestContext.newPage()
    const qrCart = await guestCart(guest, data)
    const { uid, prepaid } = await confirmPrepaid(page, guest, qrCart, data.site.id)
    const draft = await orderAt(page, data.site, data.products[0].id, true, 'Borrador testigo WT-120')
    await ready(page, draft)
    await ready(page, prepaid)
    const receiptBefore = fixture('receipt', uid)
    const orderBefore = await orderById(page, prepaid.id)

    const waiter = await waiterContext.newPage()
    await signInWaiter(waiter, data.waiter)
    const service = waiter.getByRole('complementary', { name: 'Servicio', exact: true })
    await service.getByRole('button', { name: /^Listos para entregar: [1-9]/ }).click()
    const group = service.getByRole('group', { name: 'Mesa ' + data.site.number, exact: true })
    const triggerName = 'Pedido ' + prepaid.number + ' · Prepagado'
    const trigger = group.getByRole('button', { name: triggerName, exact: true })
    const draftTrigger = group.getByRole('button', { name: 'Pedido ' + draft.number, exact: true })
    await expect(draftTrigger).toBeVisible()
    const originalTrigger = await trigger.elementHandle()
    await trigger.click()

    const dialog = waiter.getByRole('dialog', { name: 'Detalle de mesa · ' + data.site.number, exact: true })
    const close = dialog.getByRole('button', { name: 'Cerrar', exact: true })
    await expect(close).toBeVisible()
    const opening = await waiter.evaluate(activeFocus)
    const openingImage = testInfo.outputPath('wt120-apertura.png')
    await waiter.screenshot({ path: openingImage })
    await testInfo.attach('WT-120 · apertura con mouse', { path: openingImage, contentType: 'image/png' })

    for (const product of data.products) await expect(dialog.getByText(product.name, { exact: true })).toBeVisible()
    await close.click()
    await expect(dialog).toBeHidden()
    const closing = await waiter.evaluate(activeFocus)
    const sameTrigger = await originalTrigger.evaluate((element) => document.activeElement === element)
    const closingImage = testInfo.outputPath('wt120-cierre.png')
    await waiter.screenshot({ path: closingImage })
    await testInfo.attach('WT-120 · cierre con mouse', { path: closingImage, contentType: 'image/png' })
    await testInfo.attach('WT-120 · foco y pedido', {
      contentType: 'application/json',
      body: JSON.stringify({
        opening, closing, sameTrigger, triggerName,
        restaurant: data.site.id, table: data.site.tableId, uid, order: prepaid.id, draft: draft.id,
        lines: orderBefore.lines.map((line) => line.id),
      }, null, 2),
    })

    expect.soft(opening, 'foco al abrir con mouse').toEqual({ tag: 'BUTTON', name: 'Cerrar', inDialog: true, outlined: true })
    expect.soft({ ...closing, sameTrigger }, 'foco al cerrar con mouse').toEqual({
      tag: 'BUTTON', name: triggerName, inDialog: false, outlined: true, sameTrigger: true,
    })

    await trigger.click()
    await expect(dialog).toBeVisible()
    await waiter.keyboard.press('Escape')
    await expect(dialog).toBeHidden()
    expect.soft(await originalTrigger.evaluate((element) => document.activeElement === element), 'retorno con Escape').toBe(true)
    await expect(draftTrigger).toBeVisible()
    expect(fixture('receipt', uid)).toEqual(receiptBefore)
    const orderAfter = await orderById(page, prepaid.id)
    expect(orderAfter).toMatchObject({ id: orderBefore.id, state: 'paid', lines: orderBefore.lines })
  } finally {
    await waiterContext.close()
    await guestContext.close()
  }
})

type LayoutFixture = {
  organization: string; shift: number;
  draft: { id: number; lineIds: number[] }; ready: { id: number; course: number }
  floors: [{ id: number; name: string }, { id: number; name: string }]
  free: Site; occupied: Site; plated: Site; billing: Site
  arepa: { id: number; name: string }; bowl: { id: number; name: string }
  waiter: Fixture['waiter'] & { id: number }
}

const layoutViewports = [
  { width: 390, height: 844 }, { width: 768, height: 1024 }, { width: 1280, height: 800 },
]

function viewportTarget(element: Element) {
  const { left, right, top, bottom, width, height } = element.getBoundingClientRect()
  const hit = document.elementFromPoint(left + width / 2, top + height / 2)
  return { left, right, top, bottom, receivesPointer: hit === element || element.contains(hit) }
}

for (const viewport of layoutViewports) {
  // Falla si Servicio se superpone al selector o el plano deja la mesa fuera del alcance antes de cualquier scroll.
  test('WT-119 · cambia de piso y abre la mesa ocupada con Servicio visible · ' + viewport.width + ' px', {
    tag: ['@flow:pos-tables-service-layout', '@outcome:success'],
  }, async ({ browser }, testInfo) => {
    test.setTimeout(100_000)
    const data = fixture<LayoutFixture>('seed-layout')
    const restaurantId = data.occupied.id
    const context = await browser.newContext({
      baseURL: pos.origin, viewport, serviceWorkers: 'block', storageState: { cookies: [], origins: [] },
    })
    try {
      const waiter = await context.newPage()
      const response = waiter.waitForResponse((result) => {
        const url = new URL(result.url())
        return url.hostname === data.organization + '.localhost' && url.pathname === '/experience/api/pos/v1/orders'
          && url.searchParams.get('state') === 'service' && url.searchParams.get('restaurant_id') === String(restaurantId)
      })
      await signInPosFixture(waiter, data.organization, data.waiter, '/salon')
      const scoped = await response
      expect(scoped.status()).toBe(200)
      const { orders }: { orders: { id: number; table_id: number; state: string }[] } = await scoped.json()
      await testInfo.attach('WT-119 · pedidos del local ' + viewport.width, {
        contentType: 'application/json',
        body: JSON.stringify({ organization: data.organization, restaurant: restaurantId, actor: data.waiter.id, orders }),
      })
      expect(orders.map(({ id, table_id, state }) => ({ id, table_id, state }))).toEqual(expect.arrayContaining([
        { id: data.draft.id, table_id: data.occupied.tableId, state: 'draft' },
        { id: data.ready.id, table_id: data.plated.tableId, state: 'draft' },
      ]))
      expect(orders).toHaveLength(2)

      const service = waiter.getByRole('complementary', { name: 'Servicio', exact: true })
      const first = waiter.getByRole('region', { name: data.floors[0].name, exact: true })
      const second = waiter.getByRole('region', { name: data.floors[1].name, exact: true })
      const switcher = waiter.getByRole('combobox', { name: 'Cambiar de piso', exact: true })
      const occupiedTable = first.getByRole('button', { name: /^Mesa 2:/ })
      await expect(waiter.getByRole('button', { name: /^Sofía WT-119 \/ Mesero/ })).toBeVisible()
      await expect(first.getByRole('button', { name: 'Mesa 1: Disponible', exact: true })).toBeVisible()
      await expect(occupiedTable).toHaveAccessibleName('Mesa 2: Sin enviar a cocina')
      const width = await waiter.evaluate(() => window.innerWidth)
      const [floorBox, serviceBox, tableBox] = await Promise.all([
        switcher.evaluate(viewportTarget), service.evaluate(viewportTarget), occupiedTable.evaluate(viewportTarget),
      ])
      const verticallyOverlapping = Math.min(floorBox.bottom, serviceBox.bottom) > Math.max(floorBox.top, serviceBox.top)
      const selectorOverlap = verticallyOverlapping
        ? Math.max(0, Math.round(Math.min(floorBox.right, serviceBox.right) - Math.max(floorBox.left, serviceBox.left)))
        : 0
      const initial = {
        width, selectorOverlap, selectorReceivesPointer: floorBox.receivesPointer,
        tableInsideViewport: tableBox.left >= 0 && tableBox.right <= width && tableBox.top >= 0 && tableBox.bottom <= viewport.height,
        tableReceivesPointer: tableBox.receivesPointer,
        serviceInViewport: serviceBox.top < viewport.height && serviceBox.bottom > 0,
      }
      await testInfo.attach('WT-119 · geometría y testigos ' + width, {
        contentType: 'application/json',
        body: JSON.stringify({
          initial, floorBox, serviceBox, tableBox,
          shift: data.shift, actor: data.waiter.id, floors: data.floors,
          table: data.occupied.tableId, order: data.draft.id, lines: data.draft.lineIds,
          readyCourse: data.ready.course, call: data.billing.tableId,
        }, null, 2),
      })
      const initialImage = testInfo.outputPath('wt119-plano-' + width + '.png')
      await waiter.screenshot({ path: initialImage })
      await testInfo.attach('WT-119 · plano inicial ' + width, { path: initialImage, contentType: 'image/png' })
      expect(initial).toEqual({
        width: viewport.width, selectorOverlap: 0, selectorReceivesPointer: true,
        tableInsideViewport: true, tableReceivesPointer: true, serviceInViewport: true,
      })
      await expectNoHorizontalDocumentOverflow(waiter)
      await expect(service.getByRole('heading', { name: 'Servicio', exact: true })).toBeInViewport()
      await service.getByRole('combobox', { name: 'Mesas del panel de servicio' }).selectOption('all')
      await expect(service.getByRole('button', { name: 'Listos para entregar: 1', exact: true })).toBeInViewport()
      await expect(service.getByRole('button', { name: 'Sin enviar a cocina: 1', exact: true })).toBeInViewport()
      await expect(service.getByRole('button', { name: 'Llamadas de mesas: 1', exact: true })).toBeInViewport()
      await expect(service.getByRole('button', { name: /^Mesa 3 / })).toContainText(data.bowl.name)
      await expect(service.getByRole('button', { name: /^Mesa 2 / })).toContainText(data.arepa.name)
      await expect(service.getByRole('button', { name: /^Mesa 4 / })).toContainText('Solicita la cuenta')

      await switcher.click({ trial: true })
      await switcher.selectOption(String(data.floors[1].id))
      await expect(second.getByRole('button', { name: 'Mesa 3: Listo para servir', exact: true })).toBeVisible()
      await switcher.selectOption(String(data.floors[0].id))
      await occupiedTable.click()
      await waiter.getByRole('button', { name: 'Detalle de mesa', exact: true }).click()
      const detail = waiter.getByRole('dialog', { name: 'Detalle de mesa · 2', exact: true })
      await expect(detail.getByText(data.arepa.name, { exact: true })).toBeVisible()
      const detailImage = testInfo.outputPath('wt119-detalle-' + width + '.png')
      await waiter.screenshot({ path: detailImage })
      await testInfo.attach('WT-119 · pedido propio ' + width, { path: detailImage, contentType: 'image/png' })
      await detail.getByRole('button', { name: 'Cerrar', exact: true }).click()

      if (viewport.width >= 768) {
        await waiter.getByRole('button', { name: 'Dividir la pantalla', exact: true }).click()
        await expect(first).toBeVisible()
        await expect(second).toBeVisible()
        await expect(service).toBeVisible()
        await waiter.getByRole('button', { name: 'Volver a una sola vista', exact: true }).click()
        await expect(second).toHaveCount(0)
      }
    } finally {
      await context.close()
    }
  })
}
