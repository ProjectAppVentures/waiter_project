import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, test as base, type Browser, type Page } from '@playwright/test'

type Actor = { id: number; email: string; password: string }
type Notice = { id: number; title: string; read: boolean }
type Fixture = {
  cohort: string
  org: string
  venues: number[]
  actor: Actor
  witness: Actor
  other: Actor
  notices: Pick<Notice, 'id' | 'title'>[]
}

const test = base.extend({ trace: 'off' })
const origin = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117').origin
const api = origin + '/experience/api/pos/v1'
const script = resolve(__dirname, '../../../scripts/calidad/avisos_ronda.py')

function fixture<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [script, ...args], {
    encoding: 'utf8',
    env: { ...process.env, DJANGO_DB_NAME: process.env.DJANGO_TEST_DB_NAME },
    timeout: 15000,
  })) as T
}

async function newPage(browser: Browser) {
  return (await browser.newContext({ viewport: { width: 1440, height: 900 }, locale: 'es-CO' })).newPage()
}

async function signIn(page: Page, actor: Actor, venue: number) {
  await page.goto(origin + '/login')
  await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.email)
  await page.getByLabel('Contraseña', { exact: true }).fill(actor.password)
  const [auth] = await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname.endsWith('/auth/pass') && r.request().method() === 'POST'),
    page.getByRole('button', { name: 'Entrar', exact: true }).click(),
  ])
  expect(auth.status()).toBe(200)
  expect(await auth.json()).toMatchObject({ account: { id: actor.id, role: 'admin', restaurant_ids: [venue] } })
  await expect(page).toHaveURL(origin + '/dashboard')
}

async function signOut(page: Page, org: string) {
  await page.request.post(api + '/auth/logout', { headers: { 'X-Waiter-Org': org } })
}

async function openBell(page: Page, unread: number) {
  await page.getByRole('button', { name: `Notificaciones, ${unread} sin leer`, exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Notificaciones', exact: true })
  await expect(dialog).toBeVisible()
  return dialog
}

async function statuses(page: Page, org: string) {
  const response = await page.request.get(api + '/notifications', { headers: { 'X-Waiter-Org': org } })
  expect(response.status()).toBe(200)
  const { notifications } = await response.json() as { notifications: Notice[] }
  return notifications.map(({ id, read }) => ({ id, read }))
}

test.skip(!process.env.DJANGO_TEST_DB_NAME && !process.env.CI, 'El recorrido exige la fixture MySQL de la ronda.')

// Falla si la campana carece de lectura individual o si al refrescar cambia más de un aviso.
test('WT-135 · la lectura individual desde la campana persiste en el mismo aviso', {
  tag: ['@flow:pos-notifications', '@outcome:success'],
}, async ({ browser }, testInfo) => {
  const data = fixture<Fixture>('seed')
  const [direct, general] = data.notices
  const titular = await newPage(browser)
  try {
    await signIn(titular, data.actor, data.venues[0])
    expect(await statuses(titular, data.org)).toEqual([{ id: general.id, read: false }, { id: direct.id, read: false }])
    const bell = await openBell(titular, 2)
    const [response] = await Promise.all([
      titular.waitForResponse(r => r.url() === api + '/notifications/' + direct.id + '/read' && r.request().method() === 'POST'),
      bell.getByRole('button', { name: 'Marcar como leído ' + direct.title, exact: true }).click(),
    ])
    expect(response.status()).toBe(200)
    expect(await response.json()).toEqual({ ok: true })
    await expect(bell.getByRole('listitem').filter({ hasText: direct.title })).toHaveAttribute('data-read', 'true')
    await expect(bell.getByRole('button', { name: 'Marcar como leído ' + general.title, exact: true })).toBeVisible()
    await titular.reload()
    await openBell(titular, 1)
    expect(await statuses(titular, data.org)).toEqual([{ id: general.id, read: false }, { id: direct.id, read: true }])
    await signOut(titular, data.org)
    const end = fixture('state', data.cohort)
    expect(end).toMatchObject({
      reads: [[data.actor.id, direct.id]],
      sessions: 0, attendances_open: 0, balance: { orders: 0, payments: 0, cash_moves: 0 },
    })
    await testInfo.attach('wt-135-individual.json', { body: JSON.stringify(end), contentType: 'application/json' })
  } finally {
    await signOut(titular, data.org).catch(() => undefined)
    await titular.context().close()
  }
})

// Falla si Leer todos sobre un aviso compartido cambia la bandeja de otro encargado o de A2.
test('WT-135 · Leer todos conserva el pendiente del mismo aviso para el otro encargado', {
  tag: ['@flow:pos-notifications', '@outcome:success'],
}, async ({ browser }, testInfo) => {
  const data = fixture<Fixture>('seed')
  const [direct, general, a2] = data.notices
  const [titular, witness, other] = await Promise.all([newPage(browser), newPage(browser), newPage(browser)])
  try {
    await signIn(titular, data.actor, data.venues[0])
    await signIn(witness, data.witness, data.venues[0])
    await signIn(other, data.other, data.venues[1])
    expect(await statuses(witness, data.org)).toEqual([{ id: general.id, read: false }])
    expect(await statuses(other, data.org)).toEqual([{ id: a2.id, read: false }])

    const bell = await openBell(titular, 2)
    await bell.getByRole('tab', { name: 'Cocina' }).click()
    const [response] = await Promise.all([
      titular.waitForResponse(r => r.url() === api + '/notifications/read_all' && r.request().method() === 'POST'),
      bell.getByRole('button', { name: 'Marcar todas como leídas', exact: true }).click(),
    ])
    expect(response.status()).toBe(200)
    await expect(titular.getByRole('button', { name: 'Notificaciones, 0 sin leer', exact: true })).toBeVisible()
    expect(await statuses(titular, data.org)).toEqual([{ id: general.id, read: true }, { id: direct.id, read: true }])

    await signOut(witness, data.org)
    await signIn(witness, data.witness, data.venues[0])
    const witnessBell = await openBell(witness, 1)
    await expect(witnessBell.getByRole('button', { name: 'Marcar como leído ' + general.title, exact: true })).toBeVisible()
    expect(await statuses(witness, data.org)).toEqual([{ id: general.id, read: false }])
    const [ownRead] = await Promise.all([
      witness.waitForResponse(r => r.url() === api + '/notifications/' + general.id + '/read' && r.request().method() === 'POST'),
      witnessBell.getByRole('button', { name: 'Marcar como leído ' + general.title, exact: true }).click(),
    ])
    expect(ownRead.status()).toBe(200)
    await expect(witnessBell.getByRole('listitem').filter({ hasText: general.title })).toHaveAttribute('data-read', 'true')
    await witness.reload()
    await openBell(witness, 0)
    expect(await statuses(witness, data.org)).toEqual([{ id: general.id, read: true }])
    expect(await statuses(other, data.org)).toEqual([{ id: a2.id, read: false }])
    await Promise.all([titular, witness, other].map(page => signOut(page, data.org)))
    const end = fixture('state', data.cohort)
    expect(end).toMatchObject({
      reads: [[data.actor.id, direct.id], [data.actor.id, general.id], [data.witness.id, general.id]],
      legacy: [[direct.id, false], [general.id, false], [a2.id, false]],
      sessions: 0, attendances_open: 0, balance: { orders: 0, payments: 0, cash_moves: 0 },
    })
    await testInfo.attach('wt-135-masiva.json', { body: JSON.stringify(end), contentType: 'application/json' })
  } finally {
    await Promise.all([titular, witness, other].map(async page => {
      await signOut(page, data.org).catch(() => undefined)
      await page.context().close()
    }))
  }
})
