import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'

import { expect, test as base, type BrowserContext, type Page, type Response } from '@playwright/test'
import type { OrganizationMetrics, OrganizationModules, OrganizationOwner, PlatformUser, PriceBook, RestaurantMetrics } from '@/lib/services/core/platform'

import { expectNoHorizontalDocumentOverflow, expectReachable, qaApi, signInAsQaOperator } from '../helpers/ronda'
import { test as ownerTest } from '../helpers/rondaFixture'
import { RONDA_VIEWPORTS, type RondaViewport } from '../helpers/viewports'

type StorageState = Awaited<ReturnType<BrowserContext['storageState']>>

// Sólo usa la cuenta sintética preparada por seed_ronda en la base aislada. El acceso real ocurre por la UI,
// a ancho de escritorio antes de crear los contextos de cada viewport; no modifica cuentas ni sesiones de producción.
const test = base.extend<{ storageState: StorageState }, { consolePlatformState: StorageState }>({
  consolePlatformState: [async ({ browser }, provide, workerInfo) => {
    const context = await browser.newContext({ baseURL: workerInfo.project.use.baseURL, viewport: { width: 1440, height: 900 } })
    let state: StorageState
    try {
      const page = await context.newPage()
      await page.goto('/login')
      const submit = page.getByRole('button', { name: 'Entrar', exact: true })
      await expect(async () => {
        await page.getByLabel('Usuario o correo', { exact: true }).fill('plataforma.r2.qa')
        await page.getByLabel('Contraseña', { exact: true }).fill('Waiter-R2-QA-2026!')
        await expect(submit).toBeEnabled({ timeout: 1_000 })
      }).toPass({ timeout: 60_000 })
      await submit.click()
      await expect(page).toHaveURL(/\/platform$/, { timeout: 60_000 })
      await expect(page.getByRole('heading', { name: 'Clientes', exact: true })).toHaveText('Clientes')
      state = await context.storageState()
    } finally { await context.close() }
    await provide(state)
  }, { scope: 'worker' }],
  storageState: async ({ consolePlatformState }, provide) => { await provide(consolePlatformState) },
})

async function openNavigation(page: Page, viewport: RondaViewport, name: string) {
  const trigger = page.getByRole('button', { name: 'Abrir menú', exact: true })
  if (viewport.width < 1024) {
    const geometry = await expectReachable(trigger, 'Abrir menú')
    expect(geometry.width).toBeGreaterThanOrEqual(44)
    expect(geometry.height).toBeGreaterThanOrEqual(44)
    await trigger.click()
    await expect(trigger).toHaveAttribute('aria-expanded', 'true')
    const drawer = page.getByRole('dialog', { name, exact: true })
    await expect(drawer).toBeVisible()
    const close = drawer.getByRole('button', { name: 'Cerrar menú', exact: true })
    await expect(close).toBeFocused()
    // El menú retiene el foco al recorrer sus extremos en ambos sentidos, sin saltar a la barra del navegador.
    await close.press('Shift+Tab')
    const logout = drawer.getByRole('button', { name: 'Cerrar sesión', exact: true })
    await expect(logout).toBeFocused()
    await logout.press('Tab')
    await expect(close).toBeFocused()
    expect(await page.evaluate(() => document.hasFocus())).toBe(true)
    return drawer.getByRole('navigation', { name, exact: true })
  }
  await expect(trigger).toBeHidden()
  await expect(page.getByRole('dialog', { name, exact: true })).toBeHidden()
  return page.getByRole('navigation', { name, exact: true })
}

async function checkMobileClosing(page: Page, viewport: RondaViewport, name: string) {
  if (viewport.width >= 1024) return
  const trigger = page.getByRole('button', { name: 'Abrir menú', exact: true })
  const drawer = page.getByRole('dialog', { name, exact: true })
  await drawer.getByRole('button', { name: 'Cerrar menú', exact: true }).click()
  await expect(drawer).toBeHidden()
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await expect(trigger).toBeFocused()
  await trigger.click()
  await drawer.getByRole('button', { name: 'Cerrar menú', exact: true }).press('Escape')
  await expect(drawer).toBeHidden()
  await expect(trigger).toBeFocused()
  await trigger.click()
  // Coordenada derivada del viewport y fuera del drawer (320 px): el tap cae en su backdrop nativo.
  await page.mouse.click(viewport.width - 16, viewport.height / 2)
  await expect(drawer).toBeHidden()
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await expect(trigger).toBeFocused()
  await trigger.click()
}

for (const viewport of RONDA_VIEWPORTS) {
  ownerTest.describe(`Consola del dueño @viewport:${viewport.alias}`, () => {
    ownerTest.use({ viewport: { width: viewport.width, height: viewport.height }, hasTouch: viewport.width < 1440 })

    // Falla si el sidebar de 260 px vuelve a ocupar compact/portrait, si el drawer pierde sus salidas o si deja la navegación inaccesible (I-R-6ef846671bd6).
    ownerTest('el dueño navega hasta su restaurante y puede entrar al POS', {
      tag: ['@flow:organization-console-navigation', '@outcome:success', '@outcome:display'],
    }, async ({ page }) => {
      // quality: allow-duplicate (per-viewport contract: organization-console-navigation @ 412/835/1195/1440/2560)
      await page.goto('/organizacion')
      const name = 'Consola de la organización'
      const navigation = await openNavigation(page, viewport, name)
      await expect(navigation.getByRole('link', { name: 'Resumen', exact: true })).toHaveAttribute('aria-current', 'page')
      await expect(navigation.getByRole('link', { name: 'Equipo', exact: true })).toHaveAttribute('href', '/organizacion/equipo')
      await checkMobileClosing(page, viewport, name)
      const restaurants = navigation.getByRole('link', { name: 'Restaurantes', exact: true })
      await expectReachable(restaurants, 'Restaurantes')
      await restaurants.click()
      await expect(page).toHaveURL(/\/organizacion\/restaurantes$/)
      await expect(page.getByRole('heading', { name: 'Tus restaurantes', exact: true })).toHaveText('Tus restaurantes')
      if (viewport.width < 1024) await expect(page.getByRole('button', { name: 'Abrir menú', exact: true })).toHaveAttribute('aria-expanded', 'false')
      const contentWidth = await page.getByTestId('organization-console-content').evaluate((element) => element.clientWidth)
      expect(contentWidth, 'el contenido recupera el espacio reservado por el sidebar').toBeGreaterThanOrEqual(viewport.alias === 'compact' ? 300 : 600)
      const local = page.getByRole('list', { name: 'Restaurantes', exact: true }).getByRole('listitem').filter({ hasText: 'Local QA' })
      await expect(local.getByRole('heading', { name: 'Local QA', exact: true })).toHaveText('Local QA')
      const enter = local.getByRole('button', { name: 'Entrar al POS', exact: true })
      await expectReachable(enter, 'Entrar al POS')
      await expectNoHorizontalDocumentOverflow(page)
      await enter.click()
      await expect(page).toHaveURL(/\/dashboard$/)
      await expect(page.getByRole('button', { name: /^Operador QA \/ / })).toContainText('Operador QA')
    })
  })
}

for (const viewport of RONDA_VIEWPORTS) {
  test.describe(`Consola de ProjectApp @viewport:${viewport.alias}`, () => {
    test.use({ viewport: { width: viewport.width, height: viewport.height }, hasTouch: viewport.width < 1440 })

    // Falla si ProjectApp pierde las secciones, el foco o los modos de cierre al navegar a Métricas en cualquiera de los cinco anchos (I-R-6ef846671bd6).
    test('la persona de ProjectApp abre Métricas y conserva los datos del cliente', {
      tag: ['@flow:platform-console-navigation', '@outcome:success', '@outcome:display'],
    }, async ({ page }) => {
      // quality: allow-duplicate (per-viewport contract: platform-console-navigation @ 412/835/1195/1440/2560)
      await page.goto('/platform')
      const name = 'Consola de ProjectApp'
      const navigation = await openNavigation(page, viewport, name)
      await expect(navigation.getByRole('link', { name: 'Clientes', exact: true })).toHaveAttribute('aria-current', 'page')
      await expect(navigation.getByRole('link', { name: 'Cobros', exact: true })).toHaveAttribute('href', '/platform/cobros')
      await expect(navigation.getByRole('link', { name: 'Seguridad', exact: true })).toHaveAttribute('href', '/platform/seguridad')
      await checkMobileClosing(page, viewport, name)
      const metrics = navigation.getByRole('link', { name: 'Métricas', exact: true })
      await expectReachable(metrics, 'Métricas')
      await metrics.click()
      await expect(page).toHaveURL(/\/platform\/metricas$/)
      await expect(page.getByRole('heading', { name: 'Métricas', exact: true })).toHaveText('Métricas')
      if (viewport.width < 1024) await expect(page.getByRole('button', { name: 'Abrir menú', exact: true })).toHaveAttribute('aria-expanded', 'false')
      const contentWidth = await page.getByTestId('platform-console-content').evaluate((element) => element.clientWidth)
      expect(contentWidth, 'el contenido recupera el espacio reservado por el sidebar').toBeGreaterThanOrEqual(viewport.alias === 'compact' ? 300 : 600)
      await expect(page.getByRole('table', { name: 'Métricas por cliente', exact: true })).toContainText('Waiter QA x0')
      const currentPeriod = page.getByRole('group', { name: 'Periodo', exact: true }).getByRole('button', { name: 'Este mes', exact: true })
      await expectReachable(currentPeriod, 'Periodo Este mes')
      await expect(currentPeriod).toHaveAttribute('aria-pressed', 'true')
      await expectNoHorizontalDocumentOverflow(page)
    })
  })
}


type ShiftActor = { id: number; login: string; password: string }
type EqualShiftFixture = { org: string; ownerId: number; venueId: number; mateo: ShiftActor; admin: ShiftActor }
type EqualShiftState = {
  shift: [number, number]; restaurants: number[]; sessions: number[]
  attendance: { id: number; check_out: string | null }[]; recipients: number[]
}

const shiftFixturePath = resolve(__dirname, '../../../scripts/calidad/turno_igual_ronda.py')

function shiftFixture<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [shiftFixturePath, ...args], { encoding: 'utf8' })) as T
}

async function submitLogin(page: Page, actor: Pick<ShiftActor, 'login' | 'password'>) {
  const submit = page.getByRole('button', { name: 'Entrar', exact: true })
  await expect(async () => {
    await page.getByLabel('Usuario o correo', { exact: true }).fill(actor.login, { timeout: 2_000 })
    await page.getByLabel('Contraseña', { exact: true }).fill(actor.password, { timeout: 2_000 })
    await expect(submit).toBeEnabled({ timeout: 1_000 })
  }).toPass({ timeout: 15_000 })
  await submit.click()
}

// Falla si Guardar rechaza dos horas iguales o si, a la misma hora de la negativa inicial, Mateo sigue fuera de turno.
ownerTest('WT-118 · guarda las dos horas iguales en Equipo y Mateo entra desde Laureles', {
  tag: ['@flow:team-equal-shift-access', '@outcome:success'],
}, async ({ page, browser }) => {
  ownerTest.setTimeout(110_000)
  const data = shiftFixture<EqualShiftFixture>('seed')
  const baseURL = process.env.POS_URL ?? 'http://127.0.0.1:3117'
  const empty = { cookies: [], origins: [] }
  const mateoContext = await browser.newContext({ baseURL, storageState: empty })
  const adminContext = await browser.newContext({ baseURL, storageState: empty })
  const readState = () => shiftFixture<EqualShiftState>('state', String(data.mateo.id))
  const recipients = [data.ownerId, data.admin.id].sort((a, b) => a - b)
  const denied = 'Estás fuera de tu horario de acceso. Tu turno es 06:00–08:00.'
  const notice = 'Mateo WT-118 intentó entrar a las 13:19, fuera de su turno (06:00–08:00)'
  const name = 'Mateo WT-118'
  try {
    const mateo = await mateoContext.newPage()
    await mateo.goto('/login')
    await submitLogin(mateo, data.mateo)
    await expect(mateo.getByText(denied, { exact: true })).toBeVisible()
    await expect(mateo).toHaveURL(/\/login$/)
    expect(readState()).toEqual({
      shift: [6, 8], restaurants: [data.venueId], sessions: [], attendance: [], recipients,
    })

    await page.goto('/dashboard')
    await page.getByRole('button', { name: /Notificaciones/ }).click()
    await expect(page.getByRole('dialog', { name: 'Notificaciones' }).getByText(notice, { exact: true })).toBeVisible()

    const admin = await adminContext.newPage()
    await admin.goto('/login')
    await submitLogin(admin, data.admin)
    await expect(admin).toHaveURL(/\/dashboard$/)
    await expect(admin.getByRole('region', { name: 'Para atender ahora' }).getByText(notice, { exact: true })).toBeVisible()

    await page.goto('/organizacion')
    await page.getByRole('navigation', { name: 'Consola de la organización' }).getByRole('link', { name: 'Equipo' }).click()
    await expect(page).toHaveURL(/\/organizacion\/equipo$/)
    const row = page.getByRole('row', { name: new RegExp('^' + name) })
    const editor = page.getByRole('dialog', { name: 'Editar a ' + name })
    await row.getByRole('button', { name: 'Editar', exact: true }).click()
    await expect(editor.getByLabel('Entra')).toHaveValue('06:00')
    await expect(editor.getByLabel('Sale')).toHaveValue('08:00')
    await editor.getByLabel('Sale').fill('06:00')
    const saving = page.waitForResponse((response) => response.request().method() === 'PATCH'
      && new URL(response.url()).pathname.endsWith('/team/' + data.mateo.id))
    await editor.getByRole('button', { name: 'Guardar', exact: true }).click()
    const saved = await saving
    expect(saved.status()).toBe(200)
    expect(await saved.json()).toMatchObject({ person: { id: data.mateo.id, shift: { from: 6, to: 6 } } })
    await expect(page.getByText('Guardamos los cambios de ' + name + '.', { exact: true })).toBeVisible()
    await page.reload()
    await row.getByRole('button', { name: 'Editar', exact: true }).click()
    await expect(editor.getByLabel('Entra')).toHaveValue('06:00')
    await expect(editor.getByLabel('Sale')).toHaveValue('06:00')
    await expect(editor.getByRole('radio', { name: 'Laureles WT-118' })).toBeChecked()
    expect(readState()).toMatchObject({ shift: [6, 6], restaurants: [data.venueId], sessions: [], attendance: [] })

    await submitLogin(mateo, data.mateo)
    await expect(mateo).toHaveURL(/\/caja$/)
    await expect(mateo.getByText('Laureles WT-118', { exact: true })).toBeVisible()
    const me = await qaApi<{ attendance_id: number }>(mateo, 'auth/me')
    const final = readState()
    expect(final).toEqual({
      shift: [6, 6], restaurants: [data.venueId], sessions: [data.venueId],
      attendance: [{ id: me.attendance_id, check_out: null }], recipients,
    })
  } finally {
    await adminContext.close()
    await mateoContext.close()
  }
})


type FichaWT122 = {
  organization: { id: string; slug: string; name: string; owner: OrganizationOwner | null }
  owner: OrganizationOwner | null
  restaurants: { id: number; name: string }[]
  audit: { id: number; action: string; organization: string; at: string }[]
}

// Falla si el detalle 200 sin dueño cae antes de mostrar los módulos y el historial del cliente elegido de la lista.
base('WT-122 · abre Módulos e Historial para una organización sin dueño', {
  tag: ['@flow:platform-organization-detail', '@outcome:success', '@outcome:display'],
}, async ({ browser, baseURL, page }, testInfo) => {
  const plataforma = '/experience/api/platform/v1'
  const clientes = plataforma + '/organizations'
  const testigo = { slug: 'qa-wt122-sin-dueno', name: 'Cliente WT-122 sin dueño', local: 'Local testigo WT-122' }
  const rutaTestigo = clientes + '/' + testigo.slug
  const errores: string[] = []
  const escrituras: string[] = []
  const respuestasModulos: Response[] = []

  page.on('pageerror', error => errores.push(error.message))
  page.on('response', response => {
    if (response.request().method() === 'GET' && new URL(response.url()).pathname === rutaTestigo + '/modules') {
      respuestasModulos.push(response)
    }
  })
  page.on('request', request => {
    const path = new URL(request.url()).pathname
    if ((path === rutaTestigo || path.startsWith(rutaTestigo + '/')) && !['GET', 'HEAD'].includes(request.method())) {
      escrituras.push(request.method() + ' ' + path)
    }
  })

  const abrirFicha = async (slug: string, name: string): Promise<FichaWT122> => {
    const lectura = page.waitForResponse(r => new URL(r.url()).pathname === clientes + '/' + slug && r.request().method() === 'GET')
    await page.getByRole('link', { name, exact: true }).click()
    const response = await lectura
    expect(response.status()).toBe(200)
    const ficha: FichaWT122 = await response.json()
    expect(ficha.organization).toMatchObject({ slug, name })
    await expect(page).toHaveURL(new RegExp('/platform/clientes/' + slug + '$'))
    return ficha
  }
  const lista = page.getByRole('navigation', { name: 'Consola de ProjectApp' }).getByRole('link', { name: 'Clientes', exact: true })
  const seccionDueno = page.getByRole('heading', { name: 'Dueño', exact: true }).locator('..')
  const comprobarDueno = async (
    ficha: FichaWT122, estado: OrganizationOwner['status'], texto: string, accion: string,
  ) => {
    expect(ficha.owner?.status).toBe(estado)
    if (!ficha.owner) throw new Error('La ficha de control requiere una cuenta de dueño.')
    for (const dato of [ficha.owner.name, ficha.owner.username, ficha.owner.email, texto]) {
      await expect(seccionDueno.getByText(dato, { exact: true })).toBeVisible()
    }
    await expect(seccionDueno.getByRole('button', { name: accion, exact: true })).toBeEnabled()
  }

  await page.goto('/login')
  await submitLogin(page, { login: 'administra.wt122.qa', password: 'Waiter-WT122-QA-2026!' })
  await page.getByLabel('Código de verificación', { exact: true }).fill('a122f4c6e8')
  await page.getByRole('button', { name: 'Verificar y entrar', exact: true }).click()
  await expect(page).toHaveURL(/\/platform$/)
  const sesion = await page.request.get(plataforma + '/auth/me')
  expect(sesion.status()).toBe(200)
  const { user: actor } = await sesion.json()
  expect(actor.role).toBe('admin')
  const activa = await abrirFicha('qa-x0', 'Waiter QA x0')
  await comprobarDueno(activa, 'active', 'Activa', 'Restablecer su contraseña')

  await lista.click()
  const ficha = await abrirFicha(testigo.slug, testigo.name)
  expect(ficha.owner).toBeNull()
  expect(ficha.organization.owner).toBeNull()
  expect(ficha.organization.id).not.toBe(activa.organization.id)
  try {
    await expect(page.getByRole('heading', { name: testigo.name, exact: true })).toBeVisible({ timeout: 8000 })
  } finally {
    await testInfo.attach('detalle WT-122', {
      body: JSON.stringify({
        http: 200, actor: { id: actor.id, role: actor.role }, id: ficha.organization.id,
        slug: ficha.organization.slug, owner: ficha.owner, errores,
      }),
      contentType: 'application/json',
    })
    await testInfo.attach('ficha testigo WT-122', { body: await page.screenshot(), contentType: 'image/png' })
  }
  await expect(seccionDueno.getByText('Sin dueño activo', { exact: true })).toBeVisible()
  await expect(seccionDueno.getByRole('button')).toHaveCount(0)

  await expect.poll(() => respuestasModulos.map(response => response.status())).toContain(200)
  const respuestaModulos = respuestasModulos.find(response => response.status() === 200)
  if (!respuestaModulos) throw new Error('No llegó la lectura de módulos del cliente testigo.')
  const modulos: OrganizationModules = await respuestaModulos.json()
  expect(ficha.restaurants).toEqual([expect.objectContaining({ name: testigo.local })])
  expect(modulos.restaurants).toEqual([expect.objectContaining({ id: ficha.restaurants[0].id, name: testigo.local })])
  expect(modulos.organization.find(row => row.key === 'inventario')).toMatchObject({ active: true, source: 'plan' })
  expect(modulos.restaurants[0].modules.find(row => row.key === 'inventario')).toMatchObject({ active: true, source: 'plan' })
  const tabla = page.getByRole('table', { name: 'Módulos por local', exact: true })
  await expect(tabla.getByRole('columnheader', { name: testigo.local, exact: true })).toBeVisible()
  const inventario = tabla.getByRole('row', { name: /^Inventario\b/ })
  await expect(inventario.getByText('Del plan', { exact: true })).toHaveCount(2)

  const historial = page.getByRole('heading', { name: 'Historial', exact: true }).locator('..')
  expect(ficha.audit).toEqual([expect.objectContaining({ action: 'organization.updated', organization: ficha.organization.id })])
  const evento = ficha.audit[0]
  const fecha = await page.evaluate(iso => new Date(iso).toLocaleString('es-CO', { dateStyle: 'medium', timeStyle: 'short' }), evento.at)
  const registro = historial.getByRole('listitem').filter({ hasText: 'Datos o plan actualizados' })
  await expect(registro.getByText(fecha, { exact: true })).toBeVisible()
  expect(errores).toEqual([])
  await testInfo.attach('módulos e historial WT-122', {
    body: JSON.stringify({
      local: modulos.restaurants[0].id, inventario: 'plan', evento: { ...evento, fecha },
      errores, accionesDeEscritura: escrituras,
    }),
    contentType: 'application/json',
  })

  await lista.click()
  await page.getByRole('button', { name: 'Más acciones de ' + testigo.name, exact: true }).click()
  await expect(page.getByRole('menuitem', { name: 'Abrir su Waiter', exact: true })).toBeVisible()
  await expect(page.getByRole('menuitem', { name: /invitación|contraseña/ })).toHaveCount(0)
  await page.keyboard.press('Escape')
  const pendiente = await abrirFicha('qa-wt122-pendiente', 'Cliente WT-122 invitación pendiente')
  await comprobarDueno(pendiente, 'pending', 'Invitación pendiente', 'Reenviar invitación')
  expect(escrituras).toEqual([])

  const sinSesion = await browser.newContext({ baseURL })
  try {
    expect((await sinSesion.request.get(rutaTestigo)).status()).toBe(401)
    expect((await sinSesion.request.get(rutaTestigo + '/modules')).status()).toBe(401)
  } finally {
    await sinSesion.close()
  }
})

type MetricsFixture = {
  org: string
  name: string
  other: string
  otherName: string
  sites: Pick<RestaurantMetrics, 'id' | 'name'>[]
  admin: ShiftActor & { backup: string }
}

type MetricsInventory = { periods: Record<'last' | 'month', RestaurantMetrics[]>; pos_sessions: number }

const metricsFixturePath = resolve(__dirname, '../../../scripts/calidad/metricas_ronda.py')

function metricsFixture<T>(...args: string[]): T {
  return JSON.parse(execFileSync(process.env.PYTHON ?? 'python', [metricsFixturePath, ...args], { encoding: 'utf8' })) as T
}

// Falla si Opera o Administra pierde el periodo al abrir el cliente, mezcla sedes o deja entrar con la sesión del POS.
test('WT-131 · concilia sede y periodo con Plataforma y MySQL', {
  tag: ['@flow:platform-metrics-location-period', '@outcome:success', '@outcome:display'],
}, async ({ page, browser, baseURL }, testInfo) => {
  test.setTimeout(100_000)
  const fixture = metricsFixture<MetricsFixture>('seed')
  const before = metricsFixture<MetricsInventory>('receipt', fixture.org, fixture.other)
  const mysql = before.periods
  expect(before.pos_sessions).toBe(0)
  const [centro, norte, externa] = fixture.sites
  expect(mysql).toEqual({
    last: [
      { ...centro, sales: 10000, orders: 1, ticket: 10000 },
      { ...norte, sales: 16000, orders: 1, ticket: 16000 },
      { ...externa, sales: 14000, orders: 1, ticket: 14000 },
    ],
    month: [
      { ...centro, sales: 60000, orders: 2, ticket: 30000 },
      { ...norte, sales: 30000, orders: 1, ticket: 30000 },
      { ...externa, sales: 50000, orders: 1, ticket: 50000 },
    ],
  })
  const platform = '/experience/api/platform/v1'
  const detail = platform + '/organizations/' + fixture.org + '/metrics'
  const href = '/platform/clientes/' + fixture.org + '?period=last&from=2026-11-01&to=2026-11-30'
  const posMe = '/experience/api/pos/v1/auth/me'
  const formatter = new Intl.NumberFormat('es-CO', { maximumFractionDigits: 2, useGrouping: true })
  const receipts = []
  const isolated = { baseURL, viewport: { width: 1440, height: 900 }, storageState: { cookies: [], origins: [] } }
  const adminContext = await browser.newContext(isolated)
  const posContext = await browser.newContext(isolated)
  try {
    const adminPage = await adminContext.newPage()
    await adminPage.goto('/login')
    await submitLogin(adminPage, fixture.admin)
    await adminPage.getByLabel('Código de verificación', { exact: true }).fill(fixture.admin.backup)
    await adminPage.getByRole('button', { name: 'Verificar y entrar', exact: true }).click()
    await expect(adminPage).toHaveURL(/\/platform$/)

    for (const [actorPage, role] of [[page, 'operator'], [adminPage, 'admin']] as const) {
      const auth = await actorPage.request.get(platform + '/auth/me')
      expect(auth.status()).toBe(200)
      const { user }: { user: PlatformUser } = await auth.json()
      expect(user.role).toBe(role)
      if (role === 'admin') expect(String(user.id)).toBe(String(fixture.admin.id))

      await actorPage.clock.setFixedTime(new Date('2026-12-15T16:00:00Z'))
      await actorPage.goto('/platform')
      await actorPage.getByRole('link', { name: 'Métricas', exact: true }).click()
      await actorPage.getByRole('button', { name: 'Mes pasado', exact: true }).click()
      const client = actorPage.getByRole('link', { name: fixture.name, exact: true })
      await expect(client).toHaveAttribute('href', href)
      const panel = actorPage.getByRole('region', { name: 'Métricas del cliente', exact: true })
      const values = panel.locator('dd')
      const period = panel.getByLabel('Periodo', { exact: true })
      const site = panel.getByLabel('Sede', { exact: true })
      const assertVisibleMetrics = async ({ sales, orders, ticket }: Pick<RestaurantMetrics, 'sales' | 'orders' | 'ticket'>) => {
        await expect(values).toHaveText(['$ ' + formatter.format(sales), formatter.format(orders), '$ ' + formatter.format(ticket)])
      }
      const receivePeriod = async (from: string, to: string): Promise<OrganizationMetrics> => {
        const response = await actorPage.waitForResponse((res) => {
          const url = new URL(res.url())
          return url.pathname === detail && url.searchParams.get('from') === from && url.searchParams.get('to') === to
        })
        expect(response.status()).toBe(200)
        return response.json()
      }
      const november = receivePeriod('2026-11-01', '2026-11-30')
      await client.click()
      await expect(actorPage).toHaveURL((url) => url.pathname + url.search === href)
      const novemberApi = await november
      expect(novemberApi.by_restaurant).toEqual(mysql.last.slice(0, 2))
      await expect(period).toHaveValue('last')
      await expect(site).toHaveValue('')
      await expect(site.locator('option')).toHaveText(['Todas las sedes', centro.name, norte.name])
      await assertVisibleMetrics({ sales: 26000, orders: 2, ticket: 13000 })
      await site.selectOption(String(centro.id))
      await assertVisibleMetrics(mysql.last[0])
      await site.selectOption(String(norte.id))
      await assertVisibleMetrics(mysql.last[1])

      const december = receivePeriod('2026-12-01', '2026-12-15')
      await period.selectOption('month')
      const decemberApi = await december
      expect(decemberApi.by_restaurant).toEqual(mysql.month.slice(0, 2))
      await expect(site).toHaveValue(String(norte.id))
      await assertVisibleMetrics(mysql.month[1])
      await site.selectOption(String(centro.id))
      await assertVisibleMetrics(mysql.month[0])
      await site.selectOption('')
      await assertVisibleMetrics({ sales: 90000, orders: 3, ticket: 30000 })

      const posStatus = await Promise.all([fixture.org, fixture.other].map(async (organization) => {
        const origin = new URL(actorPage.url())
        origin.hostname = organization + '.localhost'
        return (await actorPage.request.get(new URL(posMe, origin).href, { headers: { 'X-Waiter-Org': organization } })).status()
      }))
      expect(posStatus).toEqual([401, 401])
      expect((await actorPage.context().cookies()).map(({ name }) => name)).toContain('waiter_platform_sid')
      expect((await actorPage.context().cookies()).map(({ name }) => name)).not.toContain('waiter_sid')
      receipts.push({ role, actor: user.id, posStatus, november: novemberApi.by_restaurant, december: decemberApi.by_restaurant })
      await testInfo.attach('WT-131 ' + role, { body: await panel.screenshot(), contentType: 'image/png' })
    }
    expect(receipts[0].actor).not.toBe(receipts[1].actor)

    await page.getByRole('link', { name: 'Métricas', exact: true }).click()
    const search = page.getByPlaceholder('Buscar cliente', { exact: true })
    const otherClient = page.getByRole('link', { name: fixture.otherName, exact: true })
    await search.fill('Cliente inexistente WT131')
    await expect(otherClient).toHaveCount(0)
    await search.fill(fixture.otherName)
    await otherClient.click()
    const otherPanel = page.getByRole('region', { name: 'Métricas del cliente', exact: true })
    await expect(otherPanel.getByLabel('Sede').locator('option')).toHaveText(['Todas las sedes', externa.name])
    await expect(otherPanel.locator('dd')).toHaveText(['$ 50.000', '1', '$ 50.000'])
    const invalidPeriod = new URL(page.url())
    invalidPeriod.searchParams.set('period', 'last')
    invalidPeriod.searchParams.set('from', '2026-02-30')
    invalidPeriod.searchParams.set('to', '2026-02-30')
    await page.goto(invalidPeriod.href)
    await expect(otherPanel.getByLabel('Periodo')).toHaveValue('month')
    await expect(otherPanel.locator('dd')).toHaveText(['$ 50.000', '1', '$ 50.000'])

    const posPage = await posContext.newPage()
    await signInAsQaOperator(posPage)
    const posMeStatus = (await posPage.request.get(posMe, { headers: { 'X-Waiter-Org': 'qa-x0' } })).status()
    const posToPlatformStatus = (await posPage.request.get(detail + '?from=2026-11-01&to=2026-11-30')).status()
    expect(posMeStatus).toBe(200)
    expect(posToPlatformStatus).toBe(401)
    const after = metricsFixture<MetricsInventory>('receipt', fixture.org, fixture.other)
    expect(after).toEqual(before)
    await testInfo.attach('WT-131 · interfaz, API y MySQL', {
      body: JSON.stringify({ org: fixture.org, other: fixture.other, before, after, receipts, posMeStatus, posToPlatformStatus }),
      contentType: 'application/json',
    })
  } finally {
    await Promise.all([adminContext.close(), posContext.close()])
  }
})

// Falla si Opera o Administra no pueden filtrar Precios, o si guardar con el filtro activo pierde tarifas ocultas.
test('WT-137 · Opera y Administra filtran Precios y Administra guarda con el filtro activo', {
  tag: ['@outcome:success'],
}, async ({ page, browser, baseURL }, testInfo) => {
  test.setTimeout(120_000)
  const api = '/experience/api/platform/v1'
  const pricing = api + '/settings/pricing'
  const readPrices = async (actorPage: Page): Promise<PriceBook> => {
    const response = await actorPage.request.get(pricing)
    expect(response.status()).toBe(200)
    return response.json()
  }
  const catalog = await readPrices(page)
  const { admin } = metricsFixture<MetricsFixture>('seed')
  const identities: { id: PlatformUser['id']; role: PlatformUser['role']; name: string }[] = []
  const adminContext = await browser.newContext({
    baseURL, viewport: { width: 1440, height: 900 }, storageState: { cookies: [], origins: [] },
  })
  try {
    const adminPage = await adminContext.newPage()
    await adminPage.goto('/login')
    await submitLogin(adminPage, admin)
    await adminPage.getByLabel('Código de verificación', { exact: true }).fill(admin.backup)
    await adminPage.getByRole('button', { name: 'Verificar y entrar', exact: true }).click()
    await expect(adminPage).toHaveURL(/\/platform$/)

    for (const [actorPage, role] of [[page, 'operator'], [adminPage, 'admin']] as const) {
      const auth = await actorPage.request.get(api + '/auth/me')
      expect(auth.status()).toBe(200)
      const { user }: { user: PlatformUser } = await auth.json()
      expect(user.role).toBe(role)
      if (role === 'admin') expect(String(user.id)).toBe(String(admin.id))
      const identity = role === 'admin' ? 'Administra' : 'Opera'
      identities.push({ id: user.id, role, name: user.name })
      const writes: string[] = []
      actorPage.on('request', (request) => {
        if (request.method() === 'PATCH' && new URL(request.url()).pathname === pricing) writes.push(request.url())
      })
      await actorPage.goto('/platform')
      await actorPage.getByRole('link', { name: 'Precios', exact: true }).click()

      const search = actorPage.getByRole('searchbox', { name: 'Buscar tarifa' })
      const monthly = actorPage.getByLabel('Precio por local al mes ($)', { exact: true })
      const unit = actorPage.getByLabel('Asistente de WhatsApp · por pedido ($)', { exact: true })
      await expect(search).toBeEnabled()
      await search.fill('  PRECIO POR LOCAL  ')
      await expect(monthly).toHaveValue(String(catalog.local_monthly))
      await expect(unit).toHaveCount(0)
      const save = actorPage.getByRole('button', { name: 'Guardar precios', exact: true })
      if (role === 'operator') {
        await expect(monthly).toBeDisabled()
        await expect(save).toHaveCount(0)
      } else {
        await expect(monthly).toBeEnabled()
        await expect(save).toBeEnabled()
      }

      await search.fill('Tarifa QA inexistente')
      await expect(actorPage.getByRole('status')).toHaveText('No se encontraron tarifas.')
      await expect(monthly).toHaveCount(0)
      await search.clear()
      await expect(unit).toBeVisible()
      await actorPage.reload()
      await expect(monthly).toHaveValue(String(catalog.local_monthly))
      expect(await readPrices(actorPage)).toEqual(catalog)
      expect(writes).toEqual([])
      console.info(`WT-137 · ${identity} · actor ${user.id} · filtro verificado con cero PATCH`)
    }
    expect(identities[0].id).not.toBe(identities[1].id)

    const search = adminPage.getByRole('searchbox', { name: 'Buscar tarifa' })
    const monthly = adminPage.getByLabel('Precio por local al mes ($)', { exact: true })
    const unit = adminPage.getByLabel('Asistente de WhatsApp · por pedido ($)', { exact: true })
    const filter = 'Precio por local'
    const edited = { ...catalog, local_monthly: catalog.local_monthly + 1000 }
    await search.fill(filter)
    await expect(unit).toHaveCount(0)
    await monthly.fill(String(edited.local_monthly))
    let savedStatus: number
    try {
      const savedResponse = adminPage.waitForResponse((response) =>
        response.request().method() === 'PATCH' && new URL(response.url()).pathname === pricing)
      await adminPage.getByRole('button', { name: 'Guardar precios', exact: true }).click()
      const saved = await savedResponse
      savedStatus = saved.status()
      expect(savedStatus).toBe(200)
      expect(saved.request().postDataJSON()).toEqual(edited)
      await expect(adminPage.getByRole('status')).toHaveText('Lista de precios guardada. Los clientes «Estándar» la toman desde el próximo periodo.')
      await expect(search).toHaveValue(filter)
      await expect(unit).toHaveCount(0)
      expect(await readPrices(adminPage)).toEqual(edited)
      console.info(`WT-137 · Administra · actor ${identities[1].id} · guardado con «${filter}» activo · HTTP ${savedStatus}`)
    } finally {
      const restored = await adminPage.request.patch(pricing, { data: { local_monthly: catalog.local_monthly } })
      expect(restored.status()).toBe(200)
      expect(await readPrices(adminPage)).toEqual(catalog)
    }
    await testInfo.attach('WT-137 · identidades, filtro, guardado y restitución', {
      body: JSON.stringify({
        identities, filter, http: savedStatus,
        originalPrice: catalog.local_monthly, persistedPrice: edited.local_monthly,
        hiddenTariffsPreserved: true, restored: true,
      }),
      contentType: 'application/json',
    })
  } finally {
    await adminContext.close()
  }
})
