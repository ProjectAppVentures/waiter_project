import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect } from '@playwright/test'

import { signInAsQaOperator } from '../helpers/ronda'
import { test } from '../helpers/rondaFixture'

// El estado del worker es propio: cada cierre consume su sesión real sin invalidar la de los otros recorridos.
test.use({ qaPosStorageState: { cookies: [], origins: [] } })

for (const serverDuringLogout of [true, false]) {
  // Falla si salir permite recuperar la identidad al recargar sin servidor, incluso cuando el cierre remoto falló.
  test(`cerrar sesión ${serverDuringLogout ? 'con servidor' : 'sin servidor'} impide recuperarla offline`, {
    tag: ['@flow:pos-login-logout', serverDuringLogout ? '@outcome:success' : '@outcome:failure'],
  }, async ({ page, context }) => {
    await signInAsQaOperator(page)
    const identity = page.getByRole('button', { name: /^Operador QA \/ / })
    await expect(identity).toBeVisible()
    await expect.poll(() => page.evaluate(() => Object.keys(localStorage).some((key) =>
      key.startsWith('waiter.cache:qa-x0:') && key.endsWith(':auth/me')))).toBe(true)

    const disconnectServer = () => context.route('**/experience/api/**', (route) => route.abort('failed'))
    if (!serverDuringLogout) {
      // El documento sigue servido por Next: sólo se corta Django, como durante una caída real del servidor.
      await disconnectServer()
      await page.reload()
      await expect(page).toHaveURL(/\/dashboard$/)
      await expect(identity).toBeVisible()
    }

    await identity.click()
    const settings = page.getByRole('dialog', { name: 'Ajustes', exact: true })
    await settings.getByRole('button', { name: 'Cerrar sesión', exact: true }).click()
    await page.getByRole('button', { name: 'Sí, salir', exact: true }).click()
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByLabel('Usuario o correo', { exact: true })).toBeVisible()

    if (serverDuringLogout) await disconnectServer()
    await page.reload()
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByLabel('Usuario o correo', { exact: true })).toBeVisible()
    await expect(identity).toHaveCount(0)
    await page.goto('/dashboard')
    await expect(page).toHaveURL(/\/login$/)
    await expect(page.getByRole('button', { name: 'Entrar', exact: true })).toBeVisible()
    await expect(identity).toHaveCount(0)
  })
}


type ClosedCashActor = { org: string; venueId: number; accountId: number; email: string; password: string }
type ClosedCashState = {
  sessions: number[]
  attendance: { id: number; check_in: string; check_out: string | null }[]
  shifts: { id: number; state: string }[]
  orders: number
  payments: number
}

const cashFixturePath = resolve(__dirname, '../../../scripts/calidad/cierre_caja_ronda.py')

function cashFixture<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [cashFixturePath, ...args], { encoding: 'utf8' })) as T
}

// Falla si la mesera no puede cancelar y salir desde caja cerrada o si salir altera la caja o su asistencia de forma indebida.
test('WT-003-C01 · cierra sesión desde caja cerrada tras cancelar una vez', {
  tag: ['@flow:pos-login-logout', '@outcome:success'],
}, async ({ page }) => {
  const actor = cashFixture<ClosedCashActor>('seed')
  const base = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117')
  const origin = base.origin
  const readMe = () => page.request.get(origin + '/experience/api/pos/v1/auth/me', {
    headers: { 'X-Waiter-Org': actor.org },
  })
  const readCashState = () => cashFixture<ClosedCashState>('state', String(actor.accountId))
  let posts = 0
  page.on('request', (request) => {
    if (new URL(request.url()).pathname.endsWith('/auth/logout') && request.method() === 'POST') posts += 1
  })

  await page.goto(origin + '/login')
  const identity = page.getByLabel('Usuario o correo', { exact: true })
  const password = page.getByLabel('Contraseña', { exact: true })
  const email = actor.email.toUpperCase()
  await identity.fill(email)
  await password.fill(actor.password)
  await page.getByRole('button', { name: 'Ver', exact: true }).click()
  await expect(password).toHaveAttribute('type', 'text')
  await page.getByRole('button', { name: 'Ocultar', exact: true }).click()
  await expect(password).toHaveAttribute('type', 'password')
  await expect(page.getByRole('switch', { name: 'Recordar mi usuario en este dispositivo' })).toBeChecked()
  await page.getByRole('button', { name: 'Entrar', exact: true }).click()
  await expect(page).toHaveURL(origin + '/caja')

  const trigger = page.getByRole('button', { name: 'Cerrar sesión', exact: true })
  const dialog = page.getByRole('dialog', { name: '¿Cerrar sesión?', exact: true })
  await expect(page.getByText('A1 caja cerrada', { exact: true })).toBeVisible()
  const before = readCashState()
  expect(before.sessions).toHaveLength(1)
  expect(before.attendance).toHaveLength(1)
  expect(before.attendance[0].check_out).toBeNull()
  expect(before).toMatchObject({ shifts: [{ state: 'closed' }], orders: 0, payments: 0 })

  await trigger.click()
  await dialog.getByRole('button', { name: 'No, volver', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(trigger).toBeFocused()
  await expect(page).toHaveURL(origin + '/caja')
  expect(posts).toBe(0)
  const stillActive = await readMe()
  expect(stillActive.status()).toBe(200)
  expect(await stillActive.json()).toMatchObject({
    account: { id: actor.accountId, role: 'waiter' },
    attendance_id: before.attendance[0].id,
    restaurants: [{ id: actor.venueId, name: 'A1 caja cerrada' }],
  })
  expect(readCashState()).toEqual(before)

  await trigger.click()
  const loggedOut = page.waitForResponse((response) =>
    new URL(response.url()).pathname.endsWith('/auth/logout') && response.request().method() === 'POST',
  )
  await dialog.getByRole('button', { name: 'Sí, salir', exact: true }).click()
  expect((await loggedOut).status()).toBe(200)
  await expect(page).toHaveURL(origin + '/login')
  await expect(identity).toHaveValue(email)
  expect(posts).toBe(1)
  expect((await readMe()).status()).toBe(401)
  const after = readCashState()
  expect(after).toEqual({
    sessions: [],
    attendance: [{ ...before.attendance[0], check_out: expect.any(String) }],
    shifts: before.shifts, orders: 0, payments: 0,
  })
  expect(Date.parse(after.attendance[0].check_out!)).toBeGreaterThanOrEqual(Date.parse(before.attendance[0].check_in))
})

type SelectorActor = { org: string; accountId: number; a1: number; a2: number; b1: number; shiftId: number; email: string; password: string }
type SelectorState = {
  sessions: number[]
  attendance: ClosedCashState['attendance']
  cash: {
    shifts: { id: number; restaurant_id: number; state: string; opening_cash: string }[]
    orders: number
    payments: number
    moves: number
  }
}

// Falla si el selector ignora la caja real, expone B1 o pierde la sede al volver a entrar o usar Cambiar.
test('WT-132 · A-07 elige y recuerda sede con el estado de caja real', {
  tag: ['@flow:pos-login-logout', '@outcome:success'],
}, async ({ page }) => {
  const actor = cashFixture<SelectorActor>('seed-selector')
  const baseline = cashFixture<SelectorState>('state-selector', String(actor.accountId))
  const origin = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117').origin
  const readMe = async () => {
    const response = await page.request.get(origin + '/experience/api/pos/v1/auth/me', {
      headers: { 'X-Waiter-Org': actor.org },
    })
    expect(response.status()).toBe(200)
    return response.json()
  }
  const remembered = () => page.evaluate(() => JSON.parse(localStorage.getItem('waiter.device-restaurant') ?? 'null'))
  const picker = page.getByRole('list', { name: 'Restaurantes', exact: true })
  const a1 = picker.getByRole('button', { name: /A1 selector QA/ })
  const a2 = picker.getByRole('button', { name: /A2 selector QA/ })
  const showPicker = async () => {
    await expect(picker.getByRole('button')).toHaveCount(2)
    await expect(a1).toHaveText(/Caja cerrada/)
    await expect(a2).toHaveText(/Caja abierta/)
    await expect(picker.getByText('B1 selector QA', { exact: true })).toHaveCount(0)
  }
  const signIn = async () => {
    await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.email)
    await page.getByLabel('Contraseña', { exact: true }).fill(actor.password)
    const pass = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith('/auth/pass') &&
      response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Entrar', exact: true }).click()
    const response = await pass
    expect(response.ok()).toBe(true)
    const identity = await response.json()
    expect(identity.account).toMatchObject({ id: actor.accountId, role: 'admin', restaurant_ids: [actor.a1, actor.a2] })
    expect(identity.restaurants).toEqual([
      { id: actor.a1, name: 'A1 selector QA', cash_open: false },
      { id: actor.a2, name: 'A2 selector QA', cash_open: true },
    ])
  }
  const confirmLogout = async () => {
    const logout = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith('/auth/logout') &&
      response.request().method() === 'POST')
    await page.getByRole('button', { name: 'Sí, salir', exact: true }).click()
    expect((await logout).ok()).toBe(true)
    await expect(page.getByLabel('Usuario o correo', { exact: true })).toBeVisible()
  }

  expect(baseline).toMatchObject({
    sessions: [], attendance: [],
    cash: { shifts: [{ id: actor.shiftId, restaurant_id: actor.a2, state: 'open', opening_cash: '0.00' }],
      orders: 0, payments: 0, moves: 0 },
  })
  await page.goto(origin + '/login')
  await signIn()
  await showPicker()
  await a1.click()
  await expect(page).toHaveURL(origin + '/dashboard')
  expect(await remembered()).toEqual({ id: actor.a1, name: 'A1 selector QA' })

  await page.goto(origin + '/caja')
  await expect(page.getByText('A1 selector QA', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Cerrar sesión', exact: true }).click()
  await confirmLogout()
  await signIn()
  await expect(page).toHaveURL(origin + '/dashboard')
  expect(await remembered()).toEqual({ id: actor.a1, name: 'A1 selector QA' })
  const attendance = (await readMe()).attendance_id
  expect(attendance).not.toBeNull()

  await page.goto(origin + '/caja')
  await expect(page.getByText('A1 selector QA', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Cambiar de restaurante', exact: true }).click()
  await expect(page).toHaveURL(origin + '/login')
  await showPicker()
  expect(await remembered()).toBeNull()
  const identity = await readMe()
  expect(identity.attendance_id).toBe(attendance)
  expect(identity.restaurants.map((row: { id: number }) => row.id)).toEqual([actor.a1, actor.a2])

  const a2Cash = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return url.pathname.endsWith('/shifts/open') && url.searchParams.get('restaurant_id') === String(actor.a2)
  })
  await a2.click()
  expect(await (await a2Cash).json()).toMatchObject({ shift: { id: actor.shiftId, restaurant_id: actor.a2 } })
  await expect(page).toHaveURL(origin + '/dashboard')
  expect(await remembered()).toEqual({ id: actor.a2, name: 'A2 selector QA' })
  expect((await readMe()).attendance_id).toBe(attendance)
  await page.getByRole('button', { name: /^Encargada A-07 QA \/ / }).click()
  await page.getByRole('dialog', { name: 'Ajustes', exact: true }).getByRole('button', { name: 'Cerrar sesión', exact: true }).click()
  await confirmLogout()

  const after = cashFixture<SelectorState>('state-selector', String(actor.accountId))
  expect(after.sessions).toEqual([])
  expect(after.attendance).toHaveLength(2)
  expect(after.attendance.every((row) => row.check_out)).toBe(true)
  expect(after.cash).toEqual(baseline.cash)
})

// Falla si el encargado puede enviar un margen fuera de rango o pierde el valor de A1 al volver a Configuración.
test('WT-136 · E-09 impide guardar 241 minutos y conserva el margen de A1', {
  tag: ['@outcome:failure'],
}, async ({ page }) => {
  const actor = cashFixture<{ email: string; password: string; a1: number }>('seed-selector')
  const writes: string[] = []
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname
    if (request.method() === 'PATCH' && path.endsWith(`/restaurants/${actor.a1}`)) writes.push(path)
  })

  await page.goto('/login')
  await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.email)
  await page.getByLabel('Contraseña', { exact: true }).fill(actor.password)
  await page.getByRole('button', { name: 'Entrar', exact: true }).click()
  await page.getByRole('list', { name: 'Restaurantes', exact: true }).getByRole('button', { name: /A1 selector QA/ }).click()
  await expect(page).toHaveURL(/\/dashboard$/)
  await page.goto('/configuracion')

  await expect(page.getByLabel('Nombre', { exact: true })).toHaveValue('A1 selector QA')
  const margin = page.getByRole('spinbutton', { name: 'Margen de acceso al turno (minutos)' })
  await expect(margin).toHaveValue('30')
  await margin.fill('241')
  await expect(page.getByRole('button', { name: 'Guardar', exact: true })).toBeDisabled({ timeout: 5_000 })
  await expect(margin).toHaveAttribute('aria-invalid', 'true')
  await expect(page.getByRole('alert').filter({ hasText: /entero entre 0 y 240/ })).toBeVisible()

  await page.reload()
  await expect(margin).toHaveValue('30')
  expect(writes).toEqual([])
})
