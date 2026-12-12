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
  const origin = base.protocol + '//' + actor.org + '.localhost:' + base.port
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
