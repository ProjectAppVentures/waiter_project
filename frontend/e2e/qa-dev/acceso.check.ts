import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { expect, test, type APIResponse, type Page } from '@playwright/test'

import type { SolicitudSesionQa } from './sesionFixture'

type Control = {
  m01: SolicitudSesionQa
  site: number
  sedeA2: number
  sedeB: number
  copia: string
  sha: string
  origins: { central: string; platform: string; menu: string; organizations: Record<string, string> }
  python: string
  lectorNegocio: string
  perfil: string
  ajena?: SolicitudSesionQa
  cajero?: SolicitudSesionQa
  plataforma?: SolicitudSesionQa
  meseroB?: SolicitudSesionQa
  expired?: SolicitudSesionQa
  previous?: SolicitudSesionQa[]
}

const API = '/experience/api'
const CANJE = API + '/qa/v1/sesion'
const ORG = 'wt2-ci-a'
const cookiesQa = ['waiter_sid', 'waiter_platform_sid']
const ejecutar = promisify(execFile)
type CapturaCanje = { cuerpo: Awaited<ReturnType<APIResponse['json']>>; cache: string | null }
type Capturador = (perder: boolean) => Promise<CapturaCanje>
const capturadores = new WeakMap<Page, Capturador>()

declare global {
  interface Window {
    capturarCanjeCi: (dato: CapturaCanje) => Promise<boolean>
  }
}

async function instrumentarCanje(page: Page) {
  if (capturadores.has(page)) return
  let pendiente: { guardar: (dato: CapturaCanje) => void; perder: boolean } | undefined
  await page.exposeFunction('capturarCanjeCi', (dato: CapturaCanje) => {
    const captura = pendiente
    pendiente = undefined
    captura?.guardar(dato)
    return captura?.perder ?? false
  })
  await page.addInitScript((path) => {
    const fetchReal = window.fetch.bind(window)
    window.fetch = async (...args) => {
      const response = await fetchReal(...args)
      if (response.url && new URL(response.url).pathname === path) {
        // Lee una copia antes de entregar la respuesta que hace navegar el documento.
        const cuerpo = await response.clone().json().catch(() => null)
        const perder = await window.capturarCanjeCi({ cuerpo, cache: response.headers.get('cache-control') })
        if (perder) throw new TypeError('Respuesta interrumpida por el control de CI.')
      }
      return response
    }
  }, CANJE)
  capturadores.set(page, (perder) => new Promise((guardar) => { pendiente = { guardar, perder } }))
}

async function llenar(page: Page, origin: string, input: SolicitudSesionQa, actor = '', site?: number) {
  await instrumentarCanje(page)
  await page.goto(origin + '/qa-acceso')
  await page.getByLabel('Caso', { exact: true }).fill(input.caso)
  await page.getByLabel('Intento').fill(input.intento)
  await page.getByLabel('Actor ficticio').fill(actor)
  if (site !== undefined) await page.getByLabel('ID de sede').fill(String(site))
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'), page.getByLabel('Archivo privado de referencia').click(),
  ])
  await chooser.setFiles({
    name: 'referencia.json', mimeType: 'application/json', buffer: Buffer.from(JSON.stringify({ referencia: input.referencia })),
  })
}

async function canjear(page: Page, button: string, perderRespuesta = false) {
  const capturar = capturadores.get(page)
  if (!capturar) throw new Error('Falta el control del canje en la pestaña.')
  const api = capturar(perderRespuesta)
  const red = page.waitForResponse((r) => new URL(r.url()).pathname === CANJE && r.request().method() === 'POST')
  const [response, original] = await Promise.all([red, api, page.getByRole('button', { name: button }).click()])
  return {
    status: () => response.status(), ok: () => response.ok(),
    json: () => original.cuerpo, cache: original.cache,
  }
}

async function consumir(page: Page, origin: string, input: SolicitudSesionQa, actor = '', site?: number, perderRespuesta = false) {
  await llenar(page, origin, input, actor, site)
  return canjear(page, 'Preparar acceso', perderRespuesta)
}

function pedirDesdeApi(page: Page, origin: string, input: SolicitudSesionQa, actor: string, sede: number, retomar = false) {
  return page.request.post(origin + CANJE, {
    headers: { Origin: origin, 'Sec-Fetch-Site': 'same-origin' },
    data: { referencia: input.referencia, caso: input.caso, intento: input.intento, actor, sede, retomar },
  })
}

// Falla si la pestaña llega al canje al conservar una sesión de otra superficie.
async function exigirContextoOcupado(page: Page, origin: string, input: SolicitudSesionQa, actor: string, site?: number) {
  await llenar(page, origin, input, actor, site)
  const envios: boolean[] = []
  const registrar = (r: import('@playwright/test').Request) => {
    if (new URL(r.url()).pathname === CANJE && r.method() === 'POST') envios.push(true)
  }
  page.on('request', registrar)
  try {
    await page.getByRole('button', { name: 'Preparar acceso' }).click()
    await expect(page.getByRole('alert').filter({ hasText: 'El contexto conserva una sesión' })).toBeVisible()
    expect(envios).toHaveLength(0)
  } finally {
    page.off('request', registrar)
  }
}

async function leerM01(page: Page, site: number) {
  return page.evaluate(async ({ api, org, site }) => {
    const leer = async (path: string) => {
      const response = await fetch(api + '/pos/v1/' + path, { headers: { 'X-Waiter-Org': org }, cache: 'no-store' })
      if (!response.ok) throw new Error('La lectura autenticada del caso no respondió.')
      return response.json()
    }
    const [identity, organization, limits, shift] = await Promise.all([
      leer('auth/me'), leer('org'), leer('settings?restaurant_id=' + site), leer('shifts/open?restaurant_id=' + site),
    ])
    return {
      actor: identity.account.username, role: identity.account.role, sites: identity.account.restaurant_ids,
      asistencia: identity.attendance_id,
      org: organization.organization.slug, modules: limits.modules, charge: limits.can_charge,
      inventory: limits.can_edit_inventory, policy: limits.role_policy[identity.account.role], shift: shift.shift,
    }
  }, { api: API, org: ORG, site })
}

async function comprobarAlcanceDeCaja(page: Page, { site, sedeA2, sedeB }: Control) {
  const turnos = await page.evaluate(async ({ api, org, sedes }) => {
    return Promise.all(sedes.map(async (sede) => {
      const respuesta = await fetch(api + '/pos/v1/shifts/open?restaurant_id=' + sede, {
        headers: { 'X-Waiter-Org': org }, cache: 'no-store',
      })
      return { sede, estado: respuesta.status, cuerpo: await respuesta.json() }
    }))
  }, { api: API, org: ORG, sedes: [site, sedeA2, sedeB] })
  expect(turnos).toMatchObject([
    { sede: site, estado: 200, cuerpo: { shift: null } },
    { sede: sedeA2, estado: 404, cuerpo: { error: 'not_found' } },
    { sede: sedeB, estado: 404, cuerpo: { error: 'not_found' } },
  ])
}

async function leerNegocioM01({ python, lectorNegocio, perfil, copia, sha }: Control) {
  const { stdout } = await ejecutar(python, [lectorNegocio, '--perfil', perfil], { timeout: 180_000 })
  const lectura = JSON.parse(stdout) as {
    resultado: string
    copia: string
    sha: string
    pases: { cantidad: number; ids: number[] }
  }
  expect(lectura).toMatchObject({ resultado: 'verificado', copia, sha })
  expect(lectura.pases.ids).toHaveLength(lectura.pases.cantidad)
  return lectura.pases
}

// Falla si el consumidor abandona la pestaña de QA, mezcla copias o autentica antes de comprobar la asignación.
test('entrega M-01 y conserva el control de la pestaña', async ({ page, browser }) => {
  const config = process.env.WAITER_QA_SESION_CI
  if (!config) throw new Error('El control requiere un montaje desechable de CI.')
  const control = JSON.parse(config) as Control
  const { origins, m01, site } = control
  const origin = origins.organizations[ORG]
  const context = page.context()
  const autentica = async () => (await context.cookies()).filter(({ name }) => cookiesQa.includes(name)).map(({ name }) => name)

  expect((await page.request.get(origins.menu + '/qa-acceso')).status()).toBe(404)
  expect((await page.request.post(origins.menu + CANJE, { data: {} })).status()).toBe(404)
  expect((await page.request.post(origins.menu + API + '/qa/v1/contexto')).status()).toBe(404)
  const invalid = [control.ajena, control.expired, { ...m01, caso: 'otro-caso' }, { ...m01, intento: 'otro-intento' }]
  for (const ref of invalid) {
    if (!ref) continue
    expect((await consumir(page, origin, ref, 'mesero', site)).status()).toBe(403)
    expect(await autentica()).toEqual([])
  }
  expect((await consumir(page, origin, m01, 'cajero', site)).status()).toBe(403)
  expect((await consumir(page, origin, m01, 'mesero', site + 1000)).status()).toBe(403)
  expect((await consumir(page, origins.platform, m01, 'mesero', site)).status()).toBe(403)
  expect(await autentica()).toEqual([])

  for (const previo of control.previous?.filter(({ caso }) => ['login', 'registro', 'recuperacion'].includes(caso)) ?? []) {
    const response = await consumir(page, origins.central, previo)
    expect(response.ok()).toBe(true)
    expect((await response.json()).estado).toBe('estado-previo')
    expect(await autentica()).toEqual([])
    await page.getByRole('link', { name: 'Abrir el flujo ordinario' }).click()
    await expect(page.getByLabel('Usuario o correo', { exact: true })).toBeVisible()
    expect(await autentica()).toEqual([])
  }

  const response = await consumir(page, origin, m01, 'mesero', site)
  expect(response.ok()).toBe(true)
  const receipt = await response.json()
  expect(Object.keys(receipt).sort()).toEqual(
    ['version', 'receta', 'estado', 'caso', 'intento', 'copia', 'sha', 'actor', 'alcance', 'proposito', 'vista'].sort(),
  )
  expect(JSON.stringify(receipt).includes(m01.referencia)).toBe(false)
  expect(receipt).toMatchObject({
    estado: 'preparada', caso: 'M-01', copia: control.copia, actor: 'mesero', vista: '/caja',
    alcance: { org: ORG, role: 'waiter', site: { id: site, name: 'Sede QA A1' } },
  })
  expect(receipt.sha).toBe(control.sha)
  expect(response.cache).toBe('no-store')
  await page.waitForURL(origin + '/caja')
  expect(context.pages()).toStrictEqual([page])
  expect(await autentica()).toEqual(['waiter_sid'])
  const identity = await page.evaluate(async (api) => {
    const frontend = await fetch('/__waiter_qa/identity', { cache: 'no-store' }).then((r) => r.json())
    const backend = await fetch(api + '/health/', { cache: 'no-store' }).then((r) => r.json())
    return [frontend, backend.qa]
  }, API)
  for (const served of identity) expect(served).toMatchObject({ mount_id: control.copia, sha: control.sha })

  const lectura = await leerM01(page, site)
  expect(lectura).toMatchObject({ actor: 'mesero', role: 'waiter', sites: [site], org: ORG, charge: false, inventory: false, shift: null })
  expect([...lectura.modules].sort()).toEqual([...receipt.alcance.permissions.modules].sort())
  expect(lectura.modules).toEqual(expect.arrayContaining(['nucleo', 'salon']))
  expect(lectura.policy).toEqual({ views: ['tables'], actions: ['create_orders', 'serve_orders'] })
  expect(receipt.alcance.permissions).toMatchObject(lectura.policy)

  const pasesAntes = await test.step('M-01 · Inventario y pases posteriores al acceso', () => leerNegocioM01(control))

  await page.goto(origin + '/salon')
  await page.waitForURL(origin + '/caja')
  await expect(page.getByText('Sede QA A1', { exact: true })).toBeVisible()
  await expect(page.getByLabel('Notas', { exact: true })).toBeVisible()
  await expect(page.getByLabel('Efectivo inicial (COP)', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Abrir caja', exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Entrar a administración sin abrir caja', exact: true })).toHaveCount(0)

  await test.step('M-01 · Turno de A1 y denegaciones de A2 y B', () => comprobarAlcanceDeCaja(page, control))

  expect(await leerM01(page, site)).toEqual(lectura)

  await test.step('M-01 · Inventario y pases conservados tras la navegación', async () => {
    const pasesDespues = await leerNegocioM01(control)
    expect(pasesDespues).toEqual(pasesAntes)
  })

  // Falla si una referencia caducada puede recuperar el recibo de una sesión ordinaria que sigue abierta.
  if (control.expired) {
    const cookie = (await context.cookies()).find(({ name }) => name === 'waiter_sid')?.value
    const vencida = await pedirDesdeApi(page, origin, control.expired, 'mesero', site, true)
    expect(vencida.status()).toBe(403)
    expect((await vencida.json()).error).toBe('referencia_no_admitida')
    expect(Boolean(cookie) && (await context.cookies()).find(({ name }) => name === 'waiter_sid')?.value === cookie).toBe(true)
    expect(await leerM01(page, site)).toEqual(lectura)
  }

  if (!control.cajero || !control.plataforma || !control.meseroB) return
  expect((await pedirDesdeApi(page, origin, control.cajero, 'cajero', site)).status()).toBe(409)
  const otro = await browser.newContext()
  try {
    const pageB = await otro.newPage()
    expect((await otro.cookies()).filter(({ name }) => cookiesQa.includes(name))).toHaveLength(0)
    // Falla si una respuesta incompleta obliga a autenticar de nuevo o cambia la asistencia del primer canje.
    expect((await consumir(pageB, origin, control.cajero, 'cajero', site, true)).ok()).toBe(true)
    await expect(pageB.getByRole('alert').filter({ hasText: 'El intento quedó sin respuesta' })).toBeVisible()
    const primero = await leerM01(pageB, site)
    expect(primero.asistencia).toBeTruthy()
    const cookie = (await otro.cookies()).find(({ name }) => name === 'waiter_sid')?.value
    expect(Boolean(cookie)).toBe(true)
    const retoma = await canjear(pageB, 'Comprobar entrega')
    expect((await retoma.json()).estado).toBe('recuperada')
    await pageB.waitForURL(origin + '/caja')
    expect(await leerM01(pageB, site)).toEqual(primero)
    expect(primero).toMatchObject({ role: 'cashier', charge: true, shift: null })
    expect((await otro.cookies()).find(({ name }) => name === 'waiter_sid')?.value === cookie).toBe(true)
    expect(await leerM01(page, site)).toEqual(lectura)
    const sinCookie = await browser.newContext()
    try {
      const respuesta = await pedirDesdeApi(await sinCookie.newPage(), origin, control.cajero, 'cajero', site, true)
      expect(respuesta.status()).toBe(409)
      expect((await respuesta.json()).error).toBe('sesion_emitida_sin_cookie')
      expect((await sinCookie.cookies()).filter(({ name }) => cookiesQa.includes(name))).toHaveLength(0)
      expect(await leerM01(pageB, site)).toEqual(primero)
    } finally {
      await sinCookie.close()
    }
  } finally {
    await otro.close()
  }
  const plataforma = await browser.newContext()
  try {
    const platformPage = await plataforma.newPage()
    const platformResponse = await consumir(platformPage, origins.platform, control.plataforma, 'plataforma.r2.qa')
    expect(platformResponse.ok()).toBe(true)
    expect((await platformResponse.json()).alcance).toMatchObject({ kind: 'platform', role: 'operator' })
    await platformPage.waitForURL(origins.platform + '/platform')
    const names = (await plataforma.cookies()).filter(({ name }) => cookiesQa.includes(name)).map(({ name }) => name)
    expect(names).toEqual(['waiter_platform_sid'])
    await exigirContextoOcupado(platformPage, origin, m01, 'mesero', site)
  } finally {
    await plataforma.close()
  }
  const organizacionB = await browser.newContext()
  try {
    const orgPage = await organizacionB.newPage()
    const b = origins.organizations['wt2-ci-b']
    expect((await consumir(orgPage, b, control.meseroB, 'mesero.b1', control.sedeB)).ok()).toBe(true)
    await orgPage.waitForURL(b + '/caja')
    await exigirContextoOcupado(orgPage, origin, m01, 'mesero', site)
    expect(await leerM01(page, site)).toEqual(lectura)
  } finally {
    await organizacionB.close()
  }
})
