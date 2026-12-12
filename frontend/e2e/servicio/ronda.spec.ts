import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, type APIResponse, type Page } from '@playwright/test'

import { QA_ORG, qaApi } from '../helpers/ronda'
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
    const { pedido: uid } = await body<{ pedido: string }>(await guest.request.post(session + '/confirmar/', {
      headers, data: { para_llevar: false },
    }))
    expect(uid).toMatch(/^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i)
    await body(await guest.request.post(session + '/pago/simulado/', { headers, data: { metodo: 'tarjeta' } }))
    const { orders } = await qaApi<{ orders: Order[] }>(page, 'orders?state=paid&restaurant_id=' + data.site.id)
    expect(orders).toHaveLength(1)
    const prepaid = await orderById(page, orders[0].id)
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

    await waiter.goto('/login')
    const signIn = waiter.getByRole('button', { name: 'Entrar', exact: true })
    await expect(async () => {
      await waiter.getByLabel('Usuario o correo', { exact: true }).fill(data.waiter.login, { timeout: 2_000 })
      await waiter.getByLabel('Contraseña', { exact: true }).fill(data.waiter.password, { timeout: 2_000 })
      await expect(signIn).toBeEnabled({ timeout: 1_000 })
    }).toPass({ timeout: 15_000 })
    await signIn.click()
    await expect(waiter).toHaveURL(/\/salon$/, { timeout: 30_000 })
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
