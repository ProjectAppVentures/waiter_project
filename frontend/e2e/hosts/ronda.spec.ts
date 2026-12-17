import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

import { devices, expect, type Browser, type Page } from '@playwright/test'

import type { Cart, Entry, OrganizationEntry, Session } from '@diner/lib/types'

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
async function telefono(browser: Browser, serviceWorkers: 'allow' | 'block' = 'allow'): Promise<Page> {
  return (await browser.newContext({
    ...devices['Pixel 7'], locale: 'es-CO', timezoneId: 'America/Bogota', storageState: { cookies: [], origins: [] }, serviceWorkers,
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

// Falla si la carta suspendida muestra el error genérico o se pierde el reintento de una mesa inexistente.
test('WT-114 · la carta suspendida muestra el aviso y la mesa inexistente permite reintentar', {
  tag: ['@flow:diner-table-entry', '@outcome:success'],
}, async ({ page, browser }) => {
  const token = await tokenDeLaMesa(page)
  const enlace = MENU + '/' + QA_ORG + '/' + SEDE.slug + '/t/' + token
  const entrada = MENU + '/api/v1/' + QA_ORG + '/' + SEDE.slug + '/t/' + token + '/'
  const aviso = 'Este restaurante no está disponible'
  const comensal = await telefono(browser, 'block')
  const alerta = comensal.getByRole('main').getByRole('alert')
  let estado: 'activa' | 'suspendida' | 'sin-mesa' = 'activa'
  try {
    await comensal.route(entrada, async (route) => {
      if (estado === 'activa') {
        await route.continue()
        return
      }
      await route.fulfill({
        status: 404,
        json: estado === 'suspendida'
          ? { error: 'restaurant_unavailable', message: aviso }
          : { detail: 'Mesa no encontrada' },
      })
    })
    await comensal.goto(enlace)
    await comensal.getByRole('button', { name: 'Omitir introducción', exact: true }).click()
    await expect(comensal.getByText(CABECERA, { exact: true })).toBeVisible()

    estado = 'suspendida'
    const suspension = comensal.waitForResponse(entrada)
    await comensal.reload()
    const response = await suspension
    expect(response.status()).toBe(404)
    expect(await response.json()).toEqual({ error: 'restaurant_unavailable', message: aviso })
    await expect(alerta).toHaveText(aviso)

    estado = 'sin-mesa'
    const mesa = comensal.waitForResponse(entrada)
    await comensal.reload()
    const unknownTable = await mesa
    expect(unknownTable.status()).toBe(404)
    expect(await unknownTable.json()).toHaveProperty('detail')
    await expect(alerta).toHaveText('No pudimos cargar el menú del restaurante.')
    estado = 'activa'
    await comensal.getByRole('button', { name: 'Volver a intentar' }).click()
    await expect(comensal.getByText(CABECERA, { exact: true })).toBeVisible()
  } finally {
    await comensal.context().close()
  }
})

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
  try {
    const direccion = `${MENU}/${QA_ORG}/${SEDE.slug}/t/${token}`
    const cabecera = comensal.getByText(CABECERA, { exact: true })
    await comensal.goto(direccion)
    // Completa la primera visita antes de recargar. El regreso conserva tanto el service worker como la carta.
    await verCarta(comensal, CABECERA, new RegExp(PLATO))
    expect(await registro()).toEqual(instalado)

    await comensal.reload()
    await expect(comensal).toHaveURL(direccion)
    await expect(cabecera).toBeVisible()
    await expect(comensal.getByRole('button', { name: 'Omitir introducción', exact: true })).toBeHidden()
    await expect.poll(() => comensal.evaluate(() => navigator.serviceWorker.controller?.scriptURL)).toBe(instalado.script)
    expect(await registro()).toEqual(instalado)
    expect(await (await comensal.request.get(instalado.script)).text()).toBe(readFileSync(join(PUBLICO, 'diner', 'sw.js'), 'utf8'))
    expect(await (await comensal.request.get(`${MENU}/manifest.webmanifest`)).json()).toMatchObject({ name: 'Carta del restaurante', start_url: '/' })
  } finally {
    await comensal.context().close()
  }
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

async function estadoFocoMenu(page: Page) {
  return page.evaluate(() => {
    const foco = document.activeElement
    const contorno = foco && getComputedStyle(foco)
    const dialogo = document.getElementById('menu-movil')
    const abrir = document.querySelector('[aria-controls="menu-movil"]')
    return {
      ancho: innerWidth,
      alto: innerHeight,
      movimientoReducido: matchMedia('(prefers-reduced-motion: reduce)').matches,
      expandido: abrir?.getAttribute('aria-expanded'),
      dialogo: dialogo !== null,
      foco: foco?.getAttribute('aria-label') ?? foco?.tagName,
      focoDentro: !!(foco && dialogo?.contains(foco)),
      contorno: contorno && { estilo: contorno.outlineStyle, ancho: contorno.outlineWidth, color: contorno.outlineColor, separacion: contorno.outlineOffset },
      desbordamiento: document.documentElement.style.overflow,
    }
  })
}

for (const ancho of [390, 768]) {
  for (const movimiento of ['no-preference', 'reduce'] as const) {
    // Falla si el clic deja el foco fuera del diálogo, si el contorno queda oculto o si el cierre pierde el disparador.
    test(`WT-128 · foco del menú a ${ancho} px con ${movimiento === 'reduce' ? 'movimiento reducido' : 'transición'}`, async ({ browser }, testInfo) => {
      const contexto = await browser.newContext({ locale: 'es-CO', viewport: { width: ancho, height: 720 }, reducedMotion: movimiento })
      try {
        const visitante = await contexto.newPage()
        await visitante.goto(CENTRAL)
        const abrir = visitante.getByRole('button', { name: 'Abrir el menú', exact: true })
        const dialogo = visitante.getByRole('dialog', { name: 'Menú', exact: true })
        const cerrar = dialogo.getByRole('button', { name: 'Cerrar el menú', exact: true })
        const resultados = []
        for (const modo of ['botón', 'Escape'] as const) {
          await expect(abrir).toHaveAttribute('aria-expanded', 'false')
          await expect(visitante.locator('#menu-movil')).toHaveCount(0)
          const antes = await estadoFocoMenu(visitante)

          await abrir.click({ button: 'left' })
          await expect(abrir).toHaveAttribute('aria-expanded', 'true')
          await expect(dialogo).toBeVisible()
          await expect(dialogo).toHaveCSS('opacity', '1')
          await expect(cerrar).toBeVisible()
          await expect(cerrar).toBeFocused()
          const abierto = await estadoFocoMenu(visitante)
          expect(abierto).toMatchObject({
            ancho, alto: 720, movimientoReducido: movimiento === 'reduce', expandido: 'true',
            dialogo: true, foco: 'Cerrar el menú', focoDentro: true, desbordamiento: 'hidden',
            contorno: { estilo: 'solid', ancho: '2px', color: 'rgb(31, 79, 194)', separacion: '3px' },
          })

          const retorno = await abrir.evaluateHandle(disparador => {
            const desmontadoAlRecibirFoco: boolean[] = []
            const registrar = () => { desmontadoAlRecibirFoco.push(!document.getElementById('menu-movil')) }
            disparador.addEventListener('focus', registrar)
            return () => {
              disparador.removeEventListener('focus', registrar)
              return desmontadoAlRecibirFoco
            }
          })
          if (modo === 'botón') await cerrar.click({ button: 'left' })
          else await visitante.keyboard.press('Escape')
          await expect(visitante.locator('#menu-movil')).toHaveCount(0)
          await expect(abrir).toHaveAttribute('aria-expanded', 'false')
          await expect(abrir).toBeFocused()
          const retornos = await retorno.evaluate(leer => leer())
          await retorno.dispose()
          expect(retornos).toEqual([true])

          const cerrado = await estadoFocoMenu(visitante)
          expect(cerrado).toMatchObject({
            expandido: 'false', dialogo: false, foco: 'Abrir el menú', focoDentro: false,
            desbordamiento: antes.desbordamiento,
          })
          resultados.push({ cierre: modo, antes, abierto, cerrado, retornoTrasDesmontar: retornos })
        }
        await testInfo.attach('wt-128-foco.json', {
          body: JSON.stringify({ ancho, movimiento, resultados }),
          contentType: 'application/json',
        })
      } finally {
        await contexto.close()
      }
    })
  }
}

// Falla si el cierre del menú al seguir una sección interrumpe el desplazamiento en la página pública.
test('WT-128 · el enlace móvil a Módulos conserva el desplazamiento', async ({ browser }, testInfo) => {
  const contexto = await browser.newContext({ locale: 'es-CO', viewport: { width: 768, height: 720 }, reducedMotion: 'reduce' })
  try {
    const visitante = await contexto.newPage()
    await visitante.goto(CENTRAL)
    await visitante.getByRole('button', { name: 'Abrir el menú', exact: true }).click({ button: 'left' })
    await visitante.getByRole('dialog', { name: 'Menú', exact: true })
      .getByRole('link', { name: 'Módulos', exact: true }).click({ button: 'left' })
    await expect(visitante.locator('#menu-movil')).toHaveCount(0)
    await expect(visitante.locator('#modulos')).toBeInViewport()
    const seccion = await visitante.locator('#modulos').evaluate(el => ({ id: el.id, y: scrollY, ancho: innerWidth }))
    expect(seccion.y).toBeGreaterThan(0)
    await testInfo.attach('wt-128-seccion-movil.json', {
      body: JSON.stringify(seccion), contentType: 'application/json',
    })
  } finally {
    await contexto.close()
  }
})

// Falla si el cierre enfoca un botón móvil oculto o si la navegación de escritorio pierde su destino.
test('WT-128 · a 1280 px el escritorio conserva la navegación a Módulos', async ({ browser }, testInfo) => {
  const contexto = await browser.newContext({ locale: 'es-CO', viewport: { width: 768, height: 720 } })
  try {
    const visitante = await contexto.newPage()
    await visitante.goto(CENTRAL)
    const abrir = visitante.locator('[aria-controls="menu-movil"]')
    await abrir.click({ button: 'left' })
    await visitante.setViewportSize({ width: 1280, height: 720 })
    await expect(abrir).toBeHidden()
    await visitante.keyboard.press('Escape')
    await expect(visitante.locator('#menu-movil')).toHaveCount(0)
    await expect(abrir).not.toBeFocused()

    const navegacion = visitante.getByRole('navigation', { name: 'Navegación principal', exact: true })
    await expect(navegacion).toBeVisible()
    await navegacion.getByRole('link', { name: 'Módulos', exact: true }).click({ button: 'left' })
    await expect(visitante).toHaveURL(`${CENTRAL}/#modulos`)
    await expect(visitante.locator('#modulos')).toBeInViewport()
    const escritorio = await estadoFocoMenu(visitante)
    expect(escritorio).toMatchObject({ ancho: 1280, alto: 720, dialogo: false })
    await testInfo.attach('wt-128-escritorio.json', {
      body: JSON.stringify({ ...escritorio, url: visitante.url() }), contentType: 'application/json',
    })
  } finally {
    await contexto.close()
  }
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

type CierreC05 = {
  lectura: number | null
  retiros: { linea: number; http: number }[]
  lecturaFinal: number | null
  vacio: boolean | null
}

function observarC05(visitante: Page) {
  const conteos = { confirmacion: 0, pago: 0, pagoSimulado: 0, llamada: 0 }
  const altas: Promise<unknown>[] = []
  const cierre: CierreC05 = { lectura: null, retiros: [], lecturaFinal: null, vacio: null }
  const observacion = {
    visitante, conteos, altas, cierre, sesion: null as string | null, producto: null as number | null,
    inicioVacio: false, agregar: false, contraste: null as object | null,
  }
  visitante.context().on('request', (request) => {
    const url = new URL(request.url())
    if (url.origin !== MENU) return
    const ruta = url.pathname.match(/^\/api\/v1\/sesiones\/([^/]+)\/(.+)\/$/)
    if (!ruta) return
    const [, sesion, accion] = ruta
    if (accion === 'confirmar') conteos.confirmacion += 1
    else if (accion === 'pagos' || accion.startsWith('pagos/')) conteos.pago += 1
    else if (accion === 'pago/simulado') conteos.pagoSimulado += 1
    else if (accion === 'llamar') conteos.llamada += 1
    else if (accion === 'lineas' && sesion === observacion.sesion && request.method() === 'POST') {
      altas.push(request.response().then(response => response?.finished()).catch(() => null))
    }
  })
  return observacion
}

type ObservacionC05 = ReturnType<typeof observarC05>

async function comprobarC05(escenario: ObservacionC05, qr: string | null) {
  const { visitante } = escenario
  const sede = '/' + BURGER + '/poblado'
  const ruta = qr ? sede + '/t/' + qr : sede
  const cartaPendiente = respuestaPublica(visitante, '/api/v1' + ruta + '/')
  const carritoPendiente = visitante.waitForResponse((response) => {
    const { origin, pathname } = new URL(response.url())
    return origin === MENU && /^\/api\/v1\/sesiones\/[^/]+\/carrito\/$/.test(pathname)
      && response.request().method() === 'GET'
  }, { timeout: 15_000 })
  const [carta, carrito, documento] = await Promise.all([
    cartaPendiente, carritoPendiente, visitante.goto(MENU + ruta + '/').catch(() => null),
  ])
  expect(documento?.status()).toBe(200)
  expect(carta.status()).toBe(200)
  const entrada = await carta.json() as Entry
  expect(entrada.contexto.restaurante.slug).toBe(BURGER)
  expect(entrada.contexto.sede.slug).toBe('poblado')
  expect(entrada.horario?.abierto).toBe(true)
  expect(entrada.pedidos).toBe(true)
  if (qr) {
    expect(entrada.contexto.mesa?.numero).toBe(1)
    expect(huella(entrada.contexto.mesa?.token ?? '')).toBe(huella(qr))
  } else {
    expect(entrada.contexto.mesa).toBeNull()
  }
  const plato = entrada.carta.categorias.flatMap(categoria => categoria.productos).find(producto => producto.nombre === 'Arepa QA')
  expect(plato).toMatchObject({ id: expect.any(Number), nombre: 'Arepa QA', precio: 14000 })
  if (!plato) throw new Error('La fixture no publicó la Arepa QA de Poblado.')
  escenario.producto = plato.id
  expect(carrito.status()).toBe(200)
  const inicial = await carrito.json() as Cart
  expect(inicial.sesion).toMatch(/^[0-9a-f-]{36}$/)
  escenario.sesion = inicial.sesion
  expect(inicial.lineas).toEqual([])
  escenario.inicioVacio = true

  await verCarta(visitante, 'Burger House QA · Poblado' + (qr ? ' · Mesa 1' : ''), /Arepa QA/)
  const llamada = visitante.getByRole('button', { name: '¿Necesitas algo? Llama al mesero', exact: true })
  if (qr) {
    await expect(llamada).toBeVisible()
    await expect(llamada).toBeEnabled()
  } else {
    await expect(llamada).toHaveCount(0)
  }

  await visitante.getByRole('link', { name: /Arepa QA/ }).first().click()
  await expect(visitante.getByRole('heading', { name: 'Arepa QA', exact: true })).toBeVisible()
  const botonAgregar = visitante.getByRole('button', { name: /^Agregar(?: a mi pedido)?\s/ })
  await expect(botonAgregar).toBeEnabled()
  await expect(botonAgregar).toContainText(/\$\s*14\.000/)
  escenario.agregar = true
  const [alta] = await Promise.all([
    visitante.waitForResponse((response) => response.request().method() === 'POST'
      && response.url() === MENU + '/api/v1/sesiones/' + inicial.sesion + '/lineas/', { timeout: 12_000 }),
    botonAgregar.click(),
  ])
  expect(alta.status()).toBe(201)
  const borrador = await alta.json() as Cart & { linea: number }
  expect(borrador).toMatchObject({
    sesion: inicial.sesion, total: 14000, linea: expect.any(Number),
    lineas: [{ producto_id: plato.id, cantidad: 1, precio: 14000, subtotal: 14000, mio: true }],
  })
  expect(borrador.lineas[0].id).toBe(borrador.linea)

  await visitante.goto(MENU + ruta + '/pedido').catch(() => null)
  await visitante.locator('.sm-cart-submit').getByRole('button', { name: 'Continuar al pago', exact: true }).click()
  const dialogo = visitante.getByRole('dialog').filter({
    has: visitante.getByRole('button', { name: 'Cerrar modalidad del pedido', exact: true }),
  })
  await expect(dialogo.getByRole('heading', { name: qr ? '¿Dónde vas a disfrutarlo?' : '¿Cómo quieres recibirlo?', exact: true })).toBeVisible()
  const opciones = qr ? ['Comer aquí', 'Para llevar'] : ['Recoger en el local']
  await expect(dialogo.locator('.sm-fulfillment-option')).toHaveCount(opciones.length)
  for (const nombre of opciones) {
    const opcion = dialogo.getByRole('button', { name: nombre, exact: true })
    await expect(opcion).toBeVisible()
    await expect(opcion).toBeEnabled()
  }
  await dialogo.getByRole('button', { name: 'Cerrar modalidad del pedido', exact: true }).click()
  escenario.contraste = {
    ruta: qr ? sede + '/t/[referencia protegida]' : sede + '/', http: carta.status(),
    sede: entrada.contexto.sede.slug, mesa: entrada.contexto.mesa?.numero ?? null,
    plato: { id: plato.id, nombre: plato.nombre, cop: plato.precio }, opciones,
    llamadaHabilitada: Boolean(qr), total: borrador.total,
  }
}

async function limpiarC05(escenario: ObservacionC05) {
  if (!escenario.sesion || !escenario.inicioVacio) return
  await Promise.allSettled(escenario.altas)
  const api = escenario.visitante.request
  const ruta = MENU + '/api/v1/sesiones/' + escenario.sesion
  const antes = await api.get(ruta + '/carrito/', { timeout: 5000 })
  escenario.cierre.lectura = antes.status()
  expect(antes.status()).toBe(200)
  const { lineas } = await antes.json() as Cart
  for (const linea of lineas) {
    expect(escenario.agregar && linea.mio && linea.producto_id === escenario.producto).toBe(true)
    const retirada = await api.delete(ruta + '/lineas/' + linea.id + '/', { timeout: 5000 })
    escenario.cierre.retiros.push({ linea: linea.id, http: retirada.status() })
    expect(retirada.status()).toBe(200)
  }
  const despues = await api.get(ruta + '/carrito/', { timeout: 5000 })
  escenario.cierre.lecturaFinal = despues.status()
  expect(despues.status()).toBe(200)
  const vacio = await despues.json() as Cart
  escenario.cierre.vacio = vacio.lineas.length === 0 && vacio.total === 0
  expect(escenario.cierre.vacio).toBe(true)
}

// Falla si Poblado mezcla la recogida directa con acciones de mesa, cambia el plato o deja un borrador sin retirar.
testPortada('WT-093-C05 · la carta directa y el QR de Poblado comparten plato con modalidades propias', async ({ browser }, testInfo) => {
  testPortada.skip(!process.env.DJANGO_TEST_DB_NAME && !process.env.CI, 'La cobertura usa la fixture MySQL de la ronda.')
  testPortada.setTimeout(120_000)
  const raiz = resolve(__dirname, '../../..')
  const { qr_portada: procedencia } = JSON.parse(readFileSync(join(raiz, 'test-results/fixture.json'), 'utf-8'))
  const { principal } = JSON.parse(execFileSync('python', [join(raiz, 'scripts/calidad/qr_portada_ronda.py')], {
    env: { ...process.env, DJANGO_DB_NAME: process.env.DJANGO_TEST_DB_NAME }, encoding: 'utf-8', timeout: 10_000,
  }))
  expect(procedencia.origen).toMatchObject({ sede: 'poblado', numero: 1, qr_sha256: huella(principal) })
  expect(procedencia.caja_c05).toMatchObject({
    organizacion: BURGER, sede: 'poblado', rol: 'cashier', fondo: 0, estado: 'open', sedes_cajero: ['poblado'],
  })
  const escenarios: ObservacionC05[] = []
  const errores: unknown[] = []
  try {
    for (const _ of [null, principal]) {
      const visitante = await telefono(browser)
      visitante.setDefaultTimeout(12_000)
      const escenario = observarC05(visitante)
      escenarios.push(escenario)
      expect(await visitante.context().cookies()).toHaveLength(0)
    }
    const pruebas = await Promise.allSettled([
      comprobarC05(escenarios[0], null),
      comprobarC05(escenarios[1], principal),
    ])
    for (const prueba of pruebas) {
      if (prueba.status === 'rejected') errores.push(prueba.reason)
    }
    if (errores.length === 0) {
      expect(escenarios[0].sesion).not.toBe(escenarios[1].sesion)
      expect(escenarios[0].producto).toBe(escenarios[1].producto)
    }
  } catch (error) {
    errores.push(error)
  } finally {
    const limpiezas = await Promise.allSettled(escenarios.map(limpiarC05))
    for (const [indice, limpieza] of limpiezas.entries()) {
      const escenario = escenarios[indice]
      if (limpieza.status === 'rejected') errores.push(limpieza.reason)
      try {
        expect(escenario.conteos).toEqual({ confirmacion: 0, pago: 0, pagoSimulado: 0, llamada: 0 })
        if (escenario.contraste) expect(escenario.cierre.retiros).toEqual([{ linea: expect.any(Number), http: 200 }])
      } catch (error) {
        errores.push(error)
      }
    }
    const cierres = await Promise.allSettled(escenarios.map(({ visitante }) => visitante.context().close()))
    for (const cierre of cierres) {
      if (cierre.status === 'rejected') errores.push(cierre.reason)
    }
    await testInfo.attach('wt-093-c05-contraste-poblado.json', {
      body: JSON.stringify({
        caja: procedencia.caja_c05,
        entradas: escenarios.map(({ contraste, cierre, conteos }) => ({ contraste, cierre, conteos })),
      }, null, 2),
      contentType: 'application/json',
    })
  }
  if (errores.length) throw new AggregateError(errores, 'Falló la comparación C05 o una comprobación de su limpieza.')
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


type VisitaWT133 = { sesion: Session; comensal: { id: string } }

async function abrirVisitaWT133(page: Page, ruta: string) {
  const base = MENU + '/api/v1/sesiones/'
  const apertura = page.waitForResponse(r => r.request().method() === 'POST' && r.url() === base).then(async r => {
    expect(r.status()).toBe(201)
    return await r.json() as VisitaWT133
  })
  const lectura = page.waitForResponse(async r => {
    if (r.request().method() !== 'GET' || !r.url().startsWith(base) || !r.url().endsWith('/carrito/')) return false
    const { sesion } = await apertura
    return r.url() === base + sesion.id + '/carrito/'
  }).then(async r => {
    expect(r.status()).toBe(200)
    return await r.json() as Cart
  })
  const [visita, cart, documento] = await Promise.all([
    apertura, lectura, page.goto(MENU + ruta, { waitUntil: 'domcontentloaded' }),
  ])
  expect(documento?.status()).toBe(200)
  expect(cart.sesion).toBe(visita.sesion.id)
  return { visita, cart }
}

type SaldoWT133 = {
  saldo: Record<string, number>
  sesion?: string
  lineas?: { id: number; comensal: string; cantidad: number; subtotal: number; estado: string; pedido: number | null }[]
}

// Falla si volver a A1 deja la línea ajena, si una sede comparte el borrador o si retirarlo cambia el saldo comercial.
testPortada('WT-133 · recupera al dueño y permite retirar su borrador tras volver a la mesa', {
  tag: ['@flow:diner-table-entry', '@outcome:success'],
}, async ({ browser }, testInfo) => {
  testPortada.skip(!process.env.DJANGO_TEST_DB_NAME && !process.env.CI, 'La cobertura usa la fixture MySQL de la ronda.')
  testPortada.setTimeout(120_000)
  const script = resolve(__dirname, '../../../scripts/calidad/qr_portada_ronda.py')
  const datos = (args: string[]) => execFileSync('python', [script, ...args], {
    env: { ...process.env, DJANGO_DB_NAME: process.env.DJANGO_TEST_DB_NAME }, encoding: 'utf-8', timeout: 10_000,
  })
  const qr = JSON.parse(datos([])) as { principal: string; contraste: string; laureles: string }
  const saldo = (session?: string) => JSON.parse(datos(session ? ['--saldo-wt133', session] : ['--saldo-wt133'])) as SaldoWT133
  const inicial = saldo()
  const a1 = '/' + BURGER + '/poblado/t/' + qr.principal
  const a2 = '/' + BURGER + '/laureles/t/' + qr.laureles
  const testigo = '/' + BURGER + '/poblado/t/' + qr.contraste
  const comensal = await telefono(browser, 'block')
  const otro = await telefono(browser, 'block')
  const controlB = await telefono(browser, 'block')

  try {
    const original = await abrirVisitaWT133(comensal, a1 + '/')
    expect(original.visita.sesion.mesa).toBe(1)
    expect(original.cart.lineas).toEqual([])
    await verCarta(comensal, 'Burger House QA · Poblado · Mesa 1', /Arepa QA/)
    await comensal.getByRole('link', { name: /Arepa QA/ }).first().click()
    const agregar = comensal.getByRole('button', { name: /^Agregar(?: a mi pedido)?\s/ })
    const baseSesion = MENU + '/api/v1/sesiones/' + original.visita.sesion.id
    const [alta] = await Promise.all([
      comensal.waitForResponse(r => r.request().method() === 'POST' && r.url() === baseSesion + '/lineas/'),
      agregar.click(),
    ])
    expect(alta.status()).toBe(201)
    const borrador = await alta.json() as Cart & { linea: number }
    expect(borrador.mio).toBe(14000)
    expect(borrador.lineas).toMatchObject([{
      id: borrador.linea, comensal: original.visita.comensal.id, nombre: 'Arepa QA',
      cantidad: 1, precio: 14000, subtotal: 14000, mio: true,
    }])
    const antes = saldo(original.visita.sesion.id)
    expect(antes.lineas).toEqual([{
      id: borrador.linea, comensal: original.visita.comensal.id, cantidad: 1,
      subtotal: 14000, estado: 'open', pedido: null,
    }])

    const visitaA2 = await abrirVisitaWT133(comensal, a2 + '/')
    await verCarta(comensal, 'Burger House QA · Laureles · Mesa 7', /Arepa QA/)
    expect(visitaA2.visita.sesion.mesa).toBe(7)
    expect(visitaA2.visita.sesion.id).not.toBe(original.visita.sesion.id)
    expect(visitaA2.visita.comensal.id).not.toBe(original.visita.comensal.id)
    expect(visitaA2.cart).toMatchObject({ lineas: [], mio: 0 })

    const otraMesa = await abrirVisitaWT133(otro, testigo + '/')
    await verCarta(otro, 'Burger House QA · Poblado · Mesa 2', /Arepa QA/)
    expect(otraMesa.visita.sesion.mesa).toBe(2)
    expect(otraMesa.visita.sesion.id).not.toBe(original.visita.sesion.id)
    expect(otraMesa.cart).toMatchObject({ lineas: [], mio: 0 })
    const b1 = respuestaPublica(controlB, '/api/v1/' + UNA_SEDE + '/centro/')
    await controlB.goto(MENU + '/' + UNA_SEDE + '/centro/')
    const datosB1 = await (await b1).json() as Entry
    expect(datosB1.contexto.restaurante.slug).toBe(UNA_SEDE)
    await verCarta(controlB, 'Una Sede QA · Centro QA', /Sanduche Centro QA/)
    expect(datosB1.carta.categorias.flatMap(categoria => categoria.productos).map(x => x.nombre)).not.toContain('Arepa QA')

    const retorno = await abrirVisitaWT133(comensal, a1 + '/pedido')
    expect(retorno.visita).toEqual(original.visita)
    expect(retorno.cart.lineas).toEqual(borrador.lineas)
    expect(retorno.cart.mio).toBe(14000)
    const eliminar = comensal.getByRole('button', { name: 'Eliminar Arepa QA', exact: true })
    await expect(comensal.getByText('Para ti', { exact: true })).toBeVisible()
    await expect(comensal.getByText('Tu consumo', { exact: true }).locator('..')).toContainText(/14\.000/)
    await expect(eliminar).toBeEnabled()
    await expect(comensal.getByRole('button', { name: 'Más Arepa QA', exact: true })).toBeEnabled()

    const contraste = await abrirVisitaWT133(otro, a1 + '/pedido')
    expect(contraste.visita.sesion.id).toBe(original.visita.sesion.id)
    expect(contraste.visita.comensal.id).not.toBe(original.visita.comensal.id)
    expect(contraste.cart.lineas).toMatchObject([{ id: borrador.linea, mio: false }])
    expect(contraste.cart.mio).toBe(0)
    await expect(otro.getByText(/^Comensal /).first()).toBeVisible()
    await expect(otro.getByRole('button', { name: 'Eliminar Arepa QA', exact: true })).toHaveCount(0)

    const lineaUrl = baseSesion + '/lineas/' + borrador.linea + '/'
    await comensal.context().setOffline(true)
    try {
      const fallida = comensal.waitForEvent('requestfailed', r => r.method() === 'PATCH' && r.url() === lineaUrl)
      await comensal.getByRole('button', { name: 'Más Arepa QA', exact: true }).click()
      await fallida
      await expect(comensal.getByText('Sin conexión', { exact: true }).first()).toBeVisible()
      expect(saldo(original.visita.sesion.id).lineas).toEqual(antes.lineas)
    } finally {
      await comensal.context().setOffline(false)
    }
    const [recuperada] = await Promise.all([
      comensal.waitForResponse(r => r.request().method() === 'GET' && r.url() === baseSesion + '/carrito/').then(async r => ({
        estado: r.status(), cart: await r.json() as Cart,
      })),
      comensal.reload({ waitUntil: 'domcontentloaded' }),
    ])
    expect(recuperada.estado).toBe(200)
    expect(recuperada.cart).toMatchObject({ mio: 14000, lineas: borrador.lineas })
    await expect(eliminar).toBeEnabled()
    const [baja] = await Promise.all([
      comensal.waitForResponse(r => r.request().method() === 'DELETE' && r.url() === lineaUrl),
      eliminar.click(),
    ])
    expect(baja.status()).toBe(200)
    expect(await baja.json()).toMatchObject({ mio: 0, lineas: [] })
    await expect(eliminar).toHaveCount(0)
    const desp = saldo(original.visita.sesion.id)
    expect(desp.lineas).toEqual([])
    expect(desp.saldo).toEqual(inicial.saldo)
    expect((await abrirVisitaWT133(comensal, a2 + '/')).cart.lineas).toEqual([])
    expect((await abrirVisitaWT133(otro, testigo + '/')).cart.lineas).toEqual([])

    await testInfo.attach('wt-133-continuidad.json', {
      body: JSON.stringify({
        visita: original.visita, primeraVista: retorno.cart, controlA2: visitaA2.cart, otraMesa: otraMesa.cart,
        b1: datosB1.contexto.restaurante.slug, controlAjeno: contraste.cart, recuperada: recuperada.estado,
        retiro: baja.status(), antes, despues: desp,
      }), contentType: 'application/json',
    })
  } finally {
    await Promise.all([comensal.context().close(), otro.context().close(), controlB.context().close()])
  }
})
