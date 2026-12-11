import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

import { devices, expect, type Browser, type Page } from '@playwright/test'

import type { Entry, OrganizationEntry } from '@diner/lib/types'

import { QA_ORG, qaApi } from '../helpers/ronda'
import { test } from '../helpers/rondaFixture'

// Waiter es una sola app de Next: el comensal vive en el host menu.*, la landing en el dominio central y la consola en
// platform.* (proxy.ts y next.config.ts). Chromium resuelve *.localhost a esta máquina, así que menu.localhost:<puerto>
// es el menú del mismo servidor; el dominio central, la consola y un Host ajeno se mapean a él con --host-resolver-rules.
const RONDA = new URL(process.env.POS_URL ?? 'http://127.0.0.1:3117')
const MENU = `http://menu.localhost:${RONDA.port}`
const CENTRAL = 'http://waiter.projectapp.co'
const AJENO = 'http://intruso.example'
const SEDE = { slug: 'local-qa', nombre: 'Local QA' }
// La mesa del comensal que siembra scripts/calidad/seed_ronda.py; la 931 es de los pedidos del POS.
const MESA = 932
const PLATO = 'Plato gravado QA r3'
const CABECERA = `Waiter QA x0 · ${SEDE.nombre} · Mesa ${MESA}`
const PUBLICO = join(__dirname, '..', '..', 'public')

test.use({
  launchOptions: {
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined,
    args: [`--host-resolver-rules=MAP waiter.projectapp.co ${RONDA.host}, MAP platform.waiter.projectapp.co ${RONDA.host}, MAP intruso.example ${RONDA.host}`],
  },
})

// El token se lee del contrato real de la organización aislada, como el resto de las fixtures de la ronda.
async function tokenDeLaMesa(page: Page): Promise<string> {
  await page.goto('/dashboard')
  const { restaurants } = await qaApi<{ restaurants: { id: string; name: string }[] }>(page, 'auth/me')
  const local = restaurants.find((restaurant) => restaurant.name === SEDE.nombre)
  if (!local) throw new Error(`${QA_ORG} no expone la sede fixture ${SEDE.nombre}.`)
  const { floors } = await qaApi<{ floors: { tables: { number: number; token: string }[] }[] }>(page, `floors?restaurant_id=${local.id}`)
  const mesa = floors.flatMap((floor) => floor.tables).find((table) => table.number === MESA)
  if (!mesa) throw new Error(`La sede fixture ${SEDE.nombre} no tiene la mesa ${MESA}.`)
  return mesa.token
}

// El teléfono del comensal: un contexto propio, sin la sesión del POS.
async function telefono(browser: Browser): Promise<Page> {
  return (await browser.newContext({
    ...devices['Pixel 7'], locale: 'es-CO', timezoneId: 'America/Bogota', storageState: { cookies: [], origins: [] },
  })).newPage()
}

for (const barra of ['', '/']) {
  // Falla si el QR o el NFC impreso de una mesa deja de abrir su carta, con o sin la barra final: el comensal pasó de
  // trailingSlash: true a la app única sin redirecciones (skipTrailingSlashRedirect), y los enlaces impresos no cambian.
  test(`el QR de la mesa ${barra ? 'con' : 'sin'} barra final abre la carta de esa mesa`, {
    tag: ['@flow:diner-table-entry', '@outcome:success'],
  }, async ({ page, browser }) => {
    const token = await tokenDeLaMesa(page)
    // La forma exacta del enlace de mesa que arma el backend: experience/experience_app/services/online_payments.py:134-136.
    const enlace = `${MENU}/${QA_ORG}/${SEDE.slug}/t/${token}${barra}`
    const comensal = await telefono(browser)
    const contexto = comensal.waitForResponse(`${MENU}/api/v1/${QA_ORG}/${SEDE.slug}/t/${token}/`)
    const respuesta = await comensal.goto(enlace)
    expect(respuesta?.request().redirectedFrom()?.url() ?? null, 'el enlace impreso no se redirige').toBeNull()
    expect((await contexto).status(), 'la carta pide el contexto de esa mesa').toBe(200)
    await comensal.getByRole('button', { name: 'Omitir introducción', exact: true }).click()
    await expect(comensal.getByText(CABECERA, { exact: true })).toBeVisible()
    await expect(comensal).toHaveURL(enlace)
    // Navegar dentro de la carta sigue en el mismo host: el plato abre su ficha en la ruta del comensal.
    await comensal.getByRole('link', { name: new RegExp(PLATO) }).click()
    await expect(comensal).toHaveURL(new RegExp(`^${MENU}/${QA_ORG}/${SEDE.slug}/t/${token}/plato/\\d+$`))
    await expect(comensal.getByRole('heading', { name: PLATO, exact: true })).toBeVisible()
    await comensal.context().close()
  })
}

// Falla si el /sw.js del host del menú cambia de ruta, de scope o de contenido: el service worker que ya está instalado en
// los teléfonos (registrado en /sw.js con scope /) quedaría huérfano, o el menú registraría otro junto a él.
test('el service worker ya instalado en el teléfono sigue en /sw.js con scope / al volver a la carta', {
  tag: ['@flow:diner-installed-app', '@outcome:success'],
}, async ({ page, browser }) => {
  const token = await tokenDeLaMesa(page)
  const comensal = await telefono(browser)
  const instalado = { scope: `${MENU}/`, script: `${MENU}/sw.js`, registros: 1 }
  const registro = () => comensal.evaluate(async () => {
    const activo = await navigator.serviceWorker.ready
    return { scope: activo.scope, script: activo.active?.scriptURL, registros: (await navigator.serviceWorker.getRegistrations()).length }
  })
  await comensal.goto(`${MENU}/${QA_ORG}/${SEDE.slug}/t/${token}`)
  expect(await registro()).toEqual(instalado)
  // El teléfono vuelve a la carta con el service worker ya instalado: la controla el mismo y no aparece otro registro.
  await comensal.reload()
  await comensal.getByRole('button', { name: 'Omitir introducción', exact: true }).click()
  await expect(comensal.getByText(CABECERA, { exact: true })).toBeVisible()
  expect(await comensal.evaluate(() => navigator.serviceWorker.controller?.scriptURL)).toBe(instalado.script)
  expect(await registro()).toEqual(instalado)
  // El archivo es el del comensal (public/diner/sw.js), no el del POS (public/sw.js), y el manifiesto es el de la carta.
  expect(await (await comensal.request.get(instalado.script)).text()).toBe(readFileSync(join(PUBLICO, 'diner', 'sw.js'), 'utf8'))
  expect(await (await comensal.request.get(`${MENU}/manifest.webmanifest`)).json()).toMatchObject({ name: 'Carta del restaurante', start_url: '/' })
  await comensal.context().close()
})

// Falla si el dominio central deja de mostrar la landing, si su navegación interna (Condiciones → Privacidad) se sale de
// ella o si /login deja de ser el inicio de sesión del POS en esa misma dirección.
test('el dominio central muestra la landing con su navegación y deja el inicio de sesión al POS', {
  tag: ['@flow:app-host-routing', '@outcome:success'],
}, async ({ browser }) => {
  const visitante = await (await browser.newContext({ locale: 'es-CO' })).newPage()
  await visitante.goto(`${CENTRAL}/terms`)
  await expect(visitante).toHaveTitle('Condiciones del servicio de Waiter')
  await visitante.getByRole('link', { name: 'política de privacidad', exact: true }).click()
  await expect(visitante).toHaveURL(`${CENTRAL}/privacy`)
  await expect(visitante).toHaveTitle('Política de privacidad de Waiter')
  await visitante.goto(`${CENTRAL}/login`)
  await expect(visitante.getByRole('button', { name: 'Entrar', exact: true })).toBeVisible()
  await visitante.context().close()
})

const BURGER = 'burger-house'
const SEDES = [{ slug: 'poblado', nombre: 'Poblado' }, { slug: 'laureles', nombre: 'Laureles' }]
const UNA_SEDE = 'wt093-una-sede'
const huella = (referencia: string) => createHash('sha256').update(referencia).digest('hex')

function respuestaPublica(page: Page, ruta: string) {
  return page.waitForResponse((r) => r.request().method() === 'GET' && r.url() === MENU + ruta)
}

async function verCarta(page: Page, cabecera: string, plato: RegExp) {
  const contexto = page.getByText(cabecera, { exact: true })
  const introduccion = page.getByRole('button', { name: 'Omitir introducción', exact: true })
  await expect(contexto.or(introduccion).first()).toBeVisible()
  if (await introduccion.isVisible()) await introduccion.click()
  await expect(contexto).toBeVisible()
  await expect(page.getByRole('link', { name: plato }).first()).toBeVisible()
}

// El QR de esta prueba permanece en el contexto y en la base privada del runner.
const testPortada = test.extend({ trace: 'off' })

testPortada.describe('carta y portada públicas de WT-093-C01', () => {
  const test = testPortada
  test.skip(!process.env.DJANGO_TEST_DB_NAME && !process.env.CI, 'La cobertura usa la fixture MySQL de la ronda.')

  // Falla si el QR legado se cambia, resuelve otra mesa o se acepta en una sede ajena.
  test('WT-093-C01 · el QR migrado abre la mesa original de Poblado', async ({ browser }, testInfo) => {
    const raiz = resolve(__dirname, '../../..')
    const { qr_portada: procedencia } = JSON.parse(readFileSync(join(raiz, 'test-results/fixture.json'), 'utf-8'))
    const { principal, contraste, laureles } = JSON.parse(execFileSync('python', [
      join(raiz, 'scripts/calidad/qr_portada_ronda.py'),
    ], {
      env: { ...process.env, DJANGO_DB_NAME: process.env.DJANGO_TEST_DB_NAME }, encoding: 'utf-8', timeout: 10_000,
    }))
    expect(procedencia.origen).toMatchObject({ id: 62, sede: 'poblado', numero: 1, qr_sha256: huella(principal) })
    expect(procedencia.destino).toMatchObject({ numero: 1, id: expect.any(Number), mapa_id: expect.any(Number) })
    expect(procedencia.contraste).toMatchObject({ numero: 2, qr_sha256: huella(contraste) })
    expect(huella(contraste)).not.toBe(huella(principal))
    const recibos = []

    for (const barra of ['', '/']) {
      const visitante = await telefono(browser)
      try {
        expect((await visitante.context().cookies()).map(({ name }) => name)).toHaveLength(0)
        const ruta = `/${BURGER}/poblado/t/${principal}`
        const [respuesta, documento] = await Promise.all([
          respuestaPublica(visitante, `/api/v1${ruta}/`),
          visitante.goto(MENU + ruta + barra).catch(() => null),
        ])
        expect(documento?.status(), 'ruta compatible del QR').toBe(200)
        expect(Boolean(documento?.request().redirectedFrom())).toBe(false)
        expect(visitante.url() === MENU + ruta + barra).toBe(true)
        expect(respuesta.status()).toBe(200)
        const { contexto } = await respuesta.json() as Entry
        expect(contexto.restaurante.slug).toBe(BURGER)
        expect(contexto.sede.slug).toBe('poblado')
        expect(contexto.mesa?.numero).toBe(procedencia.destino.numero)
        expect(huella(contexto.mesa?.token ?? '')).toBe(procedencia.origen.qr_sha256)
        await verCarta(visitante, 'Burger House QA · Poblado · Mesa 1', /Arepa QA/)
        recibos.push({ barraFinal: barra === '/', estado: respuesta.status(), sede: contexto.sede.slug,
          numero: contexto.mesa?.numero, qr_sha256: huella(contexto.mesa?.token ?? '') })
      } finally {
        await visitante.context().close()
      }
    }

    const contrasteSinSesion = await telefono(browser)
    try {
      const otraMesa = await contrasteSinSesion.request.get(`${MENU}/api/v1/${BURGER}/poblado/t/${contraste}/`)
      const otraSede = await contrasteSinSesion.request.get(`${MENU}/api/v1/${BURGER}/laureles/t/${laureles}/`)
      const qrAjeno = await contrasteSinSesion.request.get(`${MENU}/api/v1/${BURGER}/laureles/t/${principal}/`)
      expect(otraMesa.status()).toBe(200)
      expect(otraSede.status()).toBe(200)
      const entradaMesa = await otraMesa.json() as Entry
      const entradaSede = await otraSede.json() as Entry
      expect(entradaMesa.contexto.sede.slug).toBe('poblado')
      expect(entradaMesa.contexto.mesa?.numero).toBe(2)
      expect(huella(entradaMesa.contexto.mesa?.token ?? '')).toBe(procedencia.contraste.qr_sha256)
      expect(entradaSede.contexto.sede.slug).toBe('laureles')
      expect(entradaSede.contexto.mesa?.numero).toBe(7)
      expect(qrAjeno.status()).toBe(404)
      await testInfo.attach('wt-093-c01-qr.json', {
        body: JSON.stringify({ procedencia, aperturas: recibos, controles: {
          otraMesa: entradaMesa.contexto.mesa?.numero, otraSede: entradaSede.contexto.sede.slug,
          mesaOtraSede: entradaSede.contexto.mesa?.numero, qrAjeno: qrAjeno.status(),
        } }, null, 2), contentType: 'application/json',
      })
    } finally {
      await contrasteSinSesion.context().close()
    }
  })

  // Falla si la portada omite una sede, hereda una mesa o lleva a una carta distinta de la elegida.
  test('WT-093-C01 · la portada abre Poblado y Laureles sin mesa', async ({ browser }, testInfo) => {
    const recibos = []
    for (const sede of SEDES) {
      const visitante = await telefono(browser)
      try {
        expect((await visitante.context().cookies()).map(({ name }) => name)).toHaveLength(0)
        const respuestaIndice = respuestaPublica(visitante, `/api/v1/${BURGER}/`)
        const respuestaSede = respuestaPublica(visitante, `/api/v1/${BURGER}/${sede.slug}/`)
        await visitante.goto(`${MENU}/${BURGER}`)
        const indice = await respuestaIndice
        expect(indice.status()).toBe(200)
        const datos = await indice.json() as OrganizationEntry
        expect(datos.organizacion.slug).toBe(BURGER)
        expect(datos.restaurantes.map(({ slug, nombre }) => ({ slug, nombre }))).toEqual(SEDES)
        await expect(visitante.getByRole('heading', { name: 'Elige tu restaurante' })).toBeVisible()
        const opciones = visitante.getByRole('navigation', { name: 'Restaurantes' })
        await expect(opciones.getByRole('link')).toHaveCount(2)
        for (const opcion of SEDES) {
          await expect(opciones.getByRole('link', { name: opcion.nombre, exact: true }))
            .toHaveAttribute('href', `/${BURGER}/${opcion.slug}/`)
        }
        await opciones.getByRole('link', { name: sede.nombre, exact: true }).click()
        await expect(visitante).toHaveURL(`${MENU}/${BURGER}/${sede.slug}/`)
        const respuesta = await respuestaSede
        expect(respuesta.status()).toBe(200)
        const { contexto } = await respuesta.json() as Entry
        expect(contexto).toMatchObject({ restaurante: { slug: BURGER }, sede, mesa: null })
        await verCarta(visitante, `Burger House QA · ${sede.nombre}`, /Arepa QA/)
        recibos.push({ sede: contexto.sede.slug, mesa: contexto.mesa, estado: respuesta.status() })
      } finally {
        await visitante.context().close()
      }
    }
    await testInfo.attach('wt-093-c01-dos-sedes.json', {
      body: JSON.stringify(recibos, null, 2), contentType: 'application/json',
    })
  })

  // Falla si la organización con una sola sede exige elegir un local o conserva una mesa al llegar a la carta.
  test('WT-093-C01 · la sede única abre Centro QA sin mesa', async ({ browser }, testInfo) => {
    const visitante = await telefono(browser)
    try {
      expect((await visitante.context().cookies()).map(({ name }) => name)).toHaveLength(0)
      const respuestaIndice = respuestaPublica(visitante, `/api/v1/${UNA_SEDE}/`)
      const respuestaSede = respuestaPublica(visitante, `/api/v1/${UNA_SEDE}/centro/`)
      await visitante.goto(`${MENU}/${UNA_SEDE}`)
      const indice = await respuestaIndice
      expect(indice.status()).toBe(200)
      const datos = await indice.json() as OrganizationEntry
      expect(datos.organizacion.slug).toBe(UNA_SEDE)
      expect(datos.restaurantes.map(({ slug, nombre }) => ({ slug, nombre }))).toEqual([{ slug: 'centro', nombre: 'Centro QA' }])
      await expect(visitante).toHaveURL(`${MENU}/${UNA_SEDE}/centro/`)
      await expect(visitante.getByRole('heading', { name: 'Elige tu restaurante' })).toHaveCount(0)
      const respuesta = await respuestaSede
      expect(respuesta.status()).toBe(200)
      const { contexto } = await respuesta.json() as Entry
      expect(contexto).toMatchObject({ restaurante: { slug: UNA_SEDE }, sede: { slug: 'centro', nombre: 'Centro QA' }, mesa: null })
      await verCarta(visitante, 'Una Sede QA · Centro QA', /Sanduche Centro QA/)
      await testInfo.attach('wt-093-c01-sede-unica.json', {
        body: JSON.stringify({ sede: contexto.sede.slug, mesa: contexto.mesa, estado: respuesta.status() }),
        contentType: 'application/json',
      })
    } finally {
      await visitante.context().close()
    }
  })
})

// Falla si un Host que nginx no deja pasar recibe algo más que el POS con la lógica de tenant de siempre: la landing, el
// comensal, los prefijos internos o un sitio elegido por el cliente con el encabezado x-waiter-sitio.
test('un Host ajeno sólo llega al POS, sin landing, sin comensal y sin prefijos internos', {
  tag: ['@flow:app-host-routing', '@outcome:failure'],
}, async ({ page, browser }) => {
  // quality: allow-no-interaction (el reparto por Host ocurre en el servidor antes de cualquier pantalla; lo que se prueba es qué responde a cada dirección)
  const token = await tokenDeLaMesa(page)
  const intruso = await (await browser.newContext({ locale: 'es-CO', extraHTTPHeaders: { 'x-waiter-sitio': 'diner' } })).newPage()
  await intruso.goto(`${AJENO}/`)
  await expect(intruso).toHaveTitle('Waiter · POS')
  expect((await intruso.goto(`${AJENO}/privacy`))?.status(), 'sin landing').toBe(404)
  expect((await intruso.goto(`${AJENO}/${QA_ORG}/${SEDE.slug}/t/${token}`))?.status(), 'sin comensal').toBe(404)
  expect((await intruso.goto(`${AJENO}/diner/${QA_ORG}/${SEDE.slug}/t/${token}`))?.status(), 'sin prefijo interno').toBe(404)
  expect(await (await intruso.goto(`${AJENO}/sw.js`))?.text()).toBe(readFileSync(join(PUBLICO, 'sw.js'), 'utf8'))
  await intruso.context().close()
})

// Falla si un enlace viejo a /plataforma deja de llegar a la misma pantalla en /platform con una redirección permanente
// y relativa, o si el host de la consola (platform.) deja de ser la consola: tomado por una organización llamada
// «platform», por el dominio central o quedándose en su propio inicio de sesión. Sin sesión, la consola termina en el
// inicio universal del dominio central.
test('la consola vive en platform. y sin sesión manda al inicio universal del dominio central', {
  tag: ['@flow:app-host-routing', '@outcome:success'],
}, async ({ browser }) => {
  // quality: allow-no-interaction (el reparto por Host y la redirección de la ruta vieja ocurren antes de cualquier pantalla; lo que se prueba es a dónde lleva cada dirección)
  const consola = 'http://platform.waiter.projectapp.co'
  const visitante = await (await browser.newContext({ locale: 'es-CO' })).newPage()
  // Solo hasta la respuesta: la consola sin sesión se va sola al inicio universal apenas arranca.
  const respuesta = await visitante.goto(`${consola}/plataforma/metricas`, { waitUntil: 'commit' })
  expect(respuesta?.request().redirectedFrom()?.url(), 'el enlace viejo se redirige').toBe(`${consola}/plataforma/metricas`)
  expect(respuesta?.url(), 'a la misma pantalla en la ruta nueva, en el mismo host').toBe(`${consola}/platform/metricas`)
  // Relativa: detrás de nginx, una dirección absoluta podría salir con el host o el esquema internos del servidor.
  const salto = await respuesta?.request().redirectedFrom()?.response()
  expect(salto?.status(), 'redirección permanente').toBe(308)
  expect(salto?.headers().location, 'dirección relativa').toBe('/platform/metricas')
  await expect(visitante).toHaveURL(`${CENTRAL}/login`)
  await expect(visitante.getByRole('button', { name: 'Entrar', exact: true })).toBeVisible()
  await visitante.context().close()
})
