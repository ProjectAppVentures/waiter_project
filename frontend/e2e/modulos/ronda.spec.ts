import { execFileSync } from 'node:child_process'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { devices, expect, test, type Browser, type Page, type Response, type TestInfo } from '@playwright/test'

const CASO = 'WT-093-C04'
const MODULOS = ['asistente_menu', 'pagos_en_linea', 'fidelizacion'] as const
const CUENTA = ['Mi perfil', 'Favoritos', 'Recompensas', 'Mis pedidos'] as const
const RUTAS_CUENTA = ['cuenta', 'favoritos', 'recompensas', 'historial'] as const
const IMPORTE = 22000
const API = '/api/v1'
const RUNNER = join(__dirname, '..', '..', '..', 'scripts', 'calidad', 'modulos_ronda.py')

type Modulo = (typeof MODULOS)[number]
type Mesa = { venue: string; venue_id: number; table: number; qr: string; visit: string; cookie: string }
type Datos = {
  case: string
  organization: string
  platform: { id: number; cookie: string }
  tables: Mesa[]
  order: string
  pos_order: number
  product: { id: number; name: string }
}
type Regla = { key: Modulo; restaurant_id: number; active: boolean; actor_id: number }
type Corte = {
  case: string
  organization: string
  modules: Record<string, Record<Modulo, boolean>>
  overrides: Regla[]
  audit: (Regla & { id: number })[]
  order: {
    id: string
    visit: string
    visit_state: string
    total: string
    state: string
    requires_payment: boolean
    lines: { id: number; product_id: number; qty: number; final_unit_price: string; status: string }[]
    pos: {
      id: number; uuid: string; venue_id: number; state: string; total: string; paid: string
      lines: { id: number; product_id: number; qty: string; unit_price: string; cancelled: boolean }[]
    }
  }
  counts: { diner_orders: number; pos_orders: number; payment_attempts: number; payments: number }
  provider: { environment: string; transactions: number; creation_posts: number }
}
type Carta = { mesa: Mesa; page: Page; url: string; api: string }
type ModulosPlataforma = {
  organization: { key: string; active: boolean; source: string }[]
  restaurants: { id: number; modules: { key: string; active: boolean; source: string }[] }[]
}

test.use({ trace: 'off' })

function fixtureRonda(): Datos {
  const directorio = process.env.WAITER_C04_DIR
  if (!directorio) throw new Error('WT-093-C04 requiere el montaje aislado de la ronda.')
  const datos: Datos = JSON.parse(readFileSync(join(directorio, 'fixture.json'), 'utf8'))
  expect(datos.case).toBe(CASO)
  expect(datos.organization).toMatch(/^qa-c04-[0-9a-f]{16}$/)
  expect(datos.tables.map(({ venue, table }) => [venue, table])).toEqual([
    ['poblado', 1], ['poblado', 2], ['laureles', 7],
  ])
  return datos
}

function mysql(): Corte {
  return JSON.parse(execFileSync('python', [RUNNER, 'leer'], { encoding: 'utf8', timeout: 15_000 }))
}

async function abrirCarta(browser: Browser, menu: URL, datos: Datos, mesa: Mesa) {
  const context = await browser.newContext({ ...devices['Pixel 7'], locale: 'es-CO', timezoneId: 'America/Bogota' })
  await context.addCookies([{
    name: 'waiter_diner', value: mesa.cookie, domain: menu.hostname, path: '/api/v1/', httpOnly: true, sameSite: 'Lax',
  }])
  const path = [datos.organization, mesa.venue, 't', mesa.qr].map(encodeURIComponent).join('/')
  return { mesa, page: await context.newPage(), url: new URL('/' + path, menu).href, api: API + '/' + path + '/' }
}

function estadoDeModulos(apagados: Modulo[]) {
  return Object.fromEntries(MODULOS.map(key => [key, !apagados.includes(key)]))
}

async function abrirQR(carta: Carta, datos: Datos, apagados: Modulo[]) {
  const { page, mesa } = carta
  const entrada = page.waitForResponse(response => new URL(response.url()).pathname === carta.api)
  await page.goto(carta.url)
  const respuesta = await entrada
  expect(respuesta.status(), 'La carta de la mesa sigue abriendo').toBe(200)
  const body = await respuesta.json()
  expect(body.contexto).toMatchObject({
    restaurante: { slug: datos.organization }, sede: { slug: mesa.venue }, mesa: { numero: mesa.table },
  })
  const efectivos = mesa.venue === 'poblado' ? apagados : []
  expect(body.modulos).toContain('menu_comensal')
  expect(MODULOS.filter(key => body.modulos.includes(key))).toEqual(MODULOS.filter(key => !efectivos.includes(key)))
  const omitir = page.getByRole('button', { name: 'Omitir introducción', exact: true })
  const plato = page.getByRole('link', { name: new RegExp(datos.product.name) })
  await expect(omitir.or(plato).first()).toBeVisible()
  if (await omitir.isVisible()) {
    await omitir.click()
  }
  await expect(plato).toBeVisible()
  const manual = page.getByRole('button', { name: '¿Necesitas algo? Llama al mesero', exact: true })
  await expect(manual).toBeVisible()
  await expect(manual).toBeEnabled()
  const chat = page.getByRole('button', { name: 'Mi mesero', exact: true })
  if (efectivos.includes('asistente_menu')) {
    await expect(chat).toHaveCount(0)
  } else {
    await expect(chat).toBeVisible()
  }
  return { sede: mesa.venue, mesa: mesa.table, http: respuesta.status(), modulos: body.modulos }
}

async function verificarAccesos(carta: Carta, habilitados: boolean) {
  const { page } = carta
  await page.getByRole('button', { name: 'Abrir navegación', exact: true }).click()
  const menu = page.getByRole('dialog').filter({ has: page.getByRole('button', { name: 'Cerrar navegación' }) })
  await expect(menu.getByText('Pedido actual', { exact: true })).toBeVisible()
  for (const etiqueta of CUENTA) {
    const acceso = menu.getByText(etiqueta, { exact: true })
    if (habilitados) {
      await expect(acceso).toBeVisible()
    } else {
      await expect(acceso).toHaveCount(0)
    }
  }
  await menu.getByRole('button', { name: 'Cerrar navegación' }).click()
}

async function denegada(carta: Carta, path: string, modulo: Modulo) {
  const respuesta = await carta.page.request.get(new URL(path, carta.url).href)
  expect(respuesta.status()).toBe(403)
  const { error, module } = await respuesta.json()
  expect({ error, module }).toEqual({ error: 'module_inactive', module: modulo })
  return { http: respuesta.status(), error, module }
}

function comprobarMatriz(body: ModulosPlataforma, datos: Datos, apagados: Modulo[]) {
  for (const modulo of MODULOS) {
    expect(body.organization.find(row => row.key === modulo)).toMatchObject({ active: true, source: 'plan' })
    for (const mesa of [datos.tables[0], datos.tables[2]]) {
      const sede = body.restaurants.find(row => row.id === mesa.venue_id)
      const apagado = mesa.venue === 'poblado' && apagados.includes(modulo)
      expect(sede?.modules.find(row => row.key === modulo)).toMatchObject({
        active: !apagado, source: apagado ? 'restaurant' : 'plan',
      })
    }
  }
}

async function cuerpoDePedido(carta: Carta, datos: Datos) {
  const respuesta = await carta.page.request.get(new URL(API + '/pedidos/' + datos.order + '/', carta.url).href)
  expect(respuesta.status()).toBe(200)
  const { id, sesion, total, estado, lineas } = await respuesta.json()
  const pedido = { id, sesion, total, estado, lineas }
  expect(pedido).toEqual({
    id: datos.order, sesion: carta.mesa.visit, total: IMPORTE, estado: 'pendiente_pago',
    lineas: [{ producto_id: datos.product.id, nombre: datos.product.name, cantidad: 1, precio: IMPORTE }],
  })
  return pedido
}

function comprobarCorte(corte: Corte, datos: Datos, apagados: Modulo[], posts: number) {
  expect(corte.case).toBe(CASO)
  expect(corte.organization).toBe(datos.organization)
  expect(corte.modules).toEqual({ poblado: estadoDeModulos(apagados), laureles: estadoDeModulos([]) })
  const esperadas = apagados.map(key => ({
    key, restaurant_id: datos.tables[0].venue_id, active: false, actor_id: datos.platform.id,
  }))
  expect(corte.overrides).toEqual(esperadas)
  expect(corte.audit.map(({ key, restaurant_id, active, actor_id }) => ({ key, restaurant_id, active, actor_id }))).toEqual(esperadas)
  expect(corte.counts).toEqual({ diner_orders: 1, pos_orders: 1, payment_attempts: 0, payments: 0 })
  expect(corte.provider).toEqual({ environment: 'test', transactions: 0, creation_posts: 0 })
  expect(posts).toBe(0)
}

async function adjuntarCorte(testInfo: TestInfo, etiqueta: string, corte: Corte, pantalla: object) {
  await testInfo.attach(etiqueta, {
    body: JSON.stringify({ ...corte, ...pantalla }, null, 2),
    contentType: 'application/json',
  })
}

async function verificarSaldo(respuesta: Response) {
  expect(respuesta.status()).toBe(200)
  const { amount_in_cents, environment, attempt, methods } = await respuesta.json()
  const saldo = { http: respuesta.status(), amount_in_cents, environment, attempt }
  expect(saldo).toEqual({ http: 200, amount_in_cents: 2200000, environment: 'test', attempt: null })
  expect(methods).toContain('BANCOLOMBIA_QR')
  return saldo
}

// Falla si una excepción de Poblado se filtra a Laureles, permite el módulo apagado o cambia el pedido pendiente.
test('WT-093-C04 aplica los tres módulos en Poblado y conserva el pedido y el saldo en lectura', {
  tag: ['@flow:diner-module-scope', '@outcome:success'],
}, async ({ browser, baseURL }, testInfo) => {
  test.setTimeout(120_000)
  const datos = fixtureRonda()
  if (!baseURL) throw new Error('La ronda requiere su origen de navegador.')
  const origen = new URL(baseURL)
  if (origen.hostname !== '127.0.0.1') throw new Error('WT-093-C04 requiere Next de loopback.')
  const menu = new URL('http://menu.localhost:' + origen.port)
  const plataforma = await browser.newContext()
  const cartas: Carta[] = []
  let postsPago = 0
  const apagados: Modulo[] = []
  try {
    await plataforma.addCookies([{
      name: 'waiter_platform_sid', value: datos.platform.cookie, domain: origen.hostname, path: '/', httpOnly: true, sameSite: 'Lax',
    }])
    for (const mesa of datos.tables) {
      const carta = await abrirCarta(browser, menu, datos, mesa)
      carta.page.context().on('request', request => {
        const url = new URL(request.url())
        if (url.origin === menu.origin && request.method() === 'POST' && /^\/api\/v1\/sesiones\/[^/]+\/pagos\/$/.test(url.pathname)) {
          postsPago += 1
        }
      })
      cartas.push(carta)
    }
    const principal = cartas[0]
    const laureles = cartas[2]
    const endpoint = new URL('/experience/api/platform/v1/organizations/' + datos.organization + '/modules', origen).href
    const pagos = API + '/sesiones/' + principal.mesa.visit + '/pagos/'
    const moduloCuenta = [API + '/cuenta/', API + '/' + datos.organization + '/poblado/favoritos/', API + '/' + datos.organization + '/poblado/recompensas/']

    async function cambiar(modulo: Modulo) {
      const response = await plataforma.request.patch(endpoint, {
        data: { key: modulo, active: false, restaurant_id: principal.mesa.venue_id },
      })
      expect(response.status()).toBe(200)
      apagados.push(modulo)
      comprobarMatriz(await response.json(), datos, apagados)
      const qr = await Promise.all(cartas.map(carta => abrirQR(carta, datos, apagados)))
      return { patch: { http: response.status(), key: modulo, venue_id: principal.mesa.venue_id }, qr }
    }

    const qrBase = await Promise.all(cartas.map(carta => abrirQR(carta, datos, apagados)))
    const matriz = await plataforma.request.get(endpoint)
    expect(matriz.status()).toBe(200)
    comprobarMatriz(await matriz.json(), datos, apagados)
    await verificarAccesos(principal, true)
    await verificarAccesos(laureles, true)
    const lectura = principal.page.waitForResponse(response => response.request().method() === 'GET' && new URL(response.url()).pathname === pagos)
    await principal.page.goto(principal.url + '/pago')
    const saldo = await verificarSaldo(await lectura)
    await expect(principal.page.getByText(/Modo de prueba/)).toBeVisible()
    const codigoQR = principal.page.getByRole('button', { name: /^Código QR/ })
    await expect(codigoQR).toBeVisible()
    await expect(codigoQR).toBeEnabled()

    const inicial = mysql()
    comprobarCorte(inicial, datos, apagados, postsPago)
    expect(inicial.order).toMatchObject({
      id: datos.order, visit: principal.mesa.visit, visit_state: 'confirmed',
      state: 'checkout', requires_payment: true, total: '22000.00',
      lines: [{ product_id: datos.product.id, qty: 1, final_unit_price: '22000.00', status: 'confirmed' }],
      pos: { id: datos.pos_order, uuid: datos.order, venue_id: principal.mesa.venue_id, state: 'draft',
        total: '22000.00', paid: '0.00', lines: [{ product_id: datos.product.id, cancelled: false }] },
    })
    await adjuntarCorte(testInfo, 'WT-093-C04-inicial', inicial, {
      qr: qrBase, saldo, pedido_api: await cuerpoDePedido(principal, datos),
      pantalla_pago: { modo_de_prueba_visible: true, codigo_qr_habilitado: true }, browser_creation_posts: postsPago,
    })

    async function registrar(etiqueta: string, pantalla: object) {
      const corte = mysql()
      comprobarCorte(corte, datos, apagados, postsPago)
      expect(corte.order).toEqual(inicial.order)
      await adjuntarCorte(testInfo, etiqueta, corte, {
        ...pantalla, pedido_api: await cuerpoDePedido(principal, datos), browser_creation_posts: postsPago,
      })
    }

    const asistente = await cambiar('asistente_menu')
    const asistenteGuardado = await denegada(principal, API + '/sesiones/' + principal.mesa.visit + '/asistente/', 'asistente_menu')
    await registrar('WT-093-C04-asistente', { ...asistente, guardia: asistenteGuardado })

    const pago = await cambiar('pagos_en_linea')
    await principal.page.goto(principal.url + '/pago')
    await expect(principal.page.getByText(
      'El restaurante aún no ha habilitado los pagos en línea. Puedes pagar con el mesero.', { exact: true },
    )).toBeVisible()
    const presencial = principal.page.getByRole('button', { name: 'Pagar con el mesero', exact: true })
    await expect(presencial).toBeVisible()
    await expect(presencial).toBeEnabled()
    await expect(principal.page.getByRole('group', { name: 'Medio de pago' })).toHaveCount(0)
    const pagoGuardado = await denegada(principal, pagos, 'pagos_en_linea')
    await registrar('WT-093-C04-pagos', { ...pago, guardia: pagoGuardado, pago_presencial_habilitado: true })

    const fidelizacion = await cambiar('fidelizacion')
    await verificarAccesos(principal, false)
    await verificarAccesos(laureles, true)
    for (const ruta of RUTAS_CUENTA) {
      await principal.page.goto(principal.url + '/' + ruta)
      await expect(principal.page.getByText('Esta función no está disponible en este restaurante', { exact: true })).toBeVisible()
    }
    await principal.page.getByRole('button', { name: 'Ver el menú', exact: true }).click()
    await expect(principal.page.getByRole('link', { name: new RegExp(datos.product.name) })).toBeVisible()
    const cuentaGuardada = []
    for (const path of moduloCuenta) {
      cuentaGuardada.push(await denegada(principal, path, 'fidelizacion'))
    }

    await principal.page.goto(principal.url + '/estado/' + datos.order)
    await expect(principal.page.getByRole('heading', { name: 'Sigue tu pedido', exact: true })).toBeVisible()
    await expect(principal.page.getByText('Pendiente de pago', { exact: true })).toBeVisible()
    const detalle = principal.page.locator('.sm-status-details')
    await detalle.locator('summary').filter({ hasText: 'Tu pedido y sus precios' }).click({ timeout: 10_000 })
    await expect(detalle.getByText('Pedido #' + datos.order.slice(0, 8), { exact: true })).toBeVisible()
    const linea = detalle.locator('.sm-receipt-lines > div')
    await expect(linea).toHaveCount(1)
    const nombre = linea.locator('strong').filter({ hasText: datos.product.name })
    await expect(nombre).toHaveText(datos.product.name)
    await expect(nombre).toBeVisible()
    const total = detalle.locator('.sm-receipt-total').filter({ hasText: 'Total del pedido' }).locator('strong')
    await expect(total).toHaveText(/^\$\s*22\.000$/)
    await registrar('WT-093-C04-fidelizacion', {
      ...fidelizacion, guardias: cuentaGuardada, rutas_de_cuenta: RUTAS_CUENTA,
      pantalla_pedido: { estado: 'Pendiente de pago', plato: datos.product.name, total_cop: IMPORTE },
    })
  } finally {
    await Promise.all([...cartas.map(carta => carta.page.context().close()), plataforma.close()])
  }
})
