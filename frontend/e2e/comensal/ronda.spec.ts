import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { join, resolve } from 'node:path'

import { devices, expect, test, type BrowserContext, type Page } from '@playwright/test'

import type { Cart, CartLine, Entry } from '@diner/lib/types'
import type { CoreTickets } from '@/lib/services/core/kitchen'

const RAIZ = resolve(__dirname, '../../..')
const MENU = 'http://menu.localhost:3117'
const ORG = 'wt094-comensal'
const POS = 'http://' + ORG + '.localhost:3117'
const NOMBRES = { arepa: 'Arepa QA 094', salsa: 'Salsa QA 094', bowl: 'Bowl QA 094' }
const NOTA = 'WT-094-C01 · nota ficticia de A'
const TOTAL = 43000

type ClaveMesa = 'poblado-1' | 'poblado-2' | 'laureles-7'
type Sede = 'poblado' | 'laureles'
type Semilla = {
  organizacion: string
  sedes: Record<Sede, number>
  mesas: Record<ClaveMesa, { id: number; numero: number; sede: Sede; qr_sha256: string }>
  productos: Record<keyof typeof NOMBRES, number>
  cajas: Record<Sede, number>
  actor_cocina: number
}
type Privado = { qr: Record<ClaveMesa, string>; cocina: { login: string; password: string } }
type Visita = { page: Page; id: string; autor: string; sede: Sede; mesa: number | null }
type Inventario = {
  pedidos_comensal: { uid: string; visita: string; pedido_pos: number; total: number }[]
  pedidos_pos: {
    id: number; uid: string; sede: number; mesa: number; tipo: string; numero: string
    origen: string; estado: string; total: number
    lineas: { id: number; product_id: number; note: string; course_id: number }[]
  }[]
  comandas: { id: number; order_id: number }[]
  pagos: { id: number; pedido_pos: number; monto: number; referencia: string }[]
  intentos_pasarela: number
  movimientos_caja: number
  movimientos_stock: number
}

test.use({ trace: 'off' })

function leerRunner<T>(accion: 'contexto' | 'inventario'): T {
  return JSON.parse(execFileSync('python', [join(RAIZ, 'scripts/calidad/carrito_comensal_ronda.py'), accion], {
    env: { ...process.env, DJANGO_DB_NAME: process.env.DJANGO_TEST_DB_NAME },
    encoding: 'utf-8', timeout: 15_000,
  }))
}

function observar(context: BrowserContext, conteos: { confirmar: number; demo: number; pasarela: number }) {
  context.on('request', (request) => {
    const { origin, pathname } = new URL(request.url())
    if (origin !== MENU || request.method() !== 'POST') return
    const accion = pathname.match(/^\/api\/v1\/sesiones\/[^/]+\/(.+)\/$/)?.[1]
    if (accion === 'confirmar') conteos.confirmar += 1
    if (accion === 'pago/simulado') conteos.demo += 1
    if (accion === 'pagos' || accion?.startsWith('pagos/')) conteos.pasarela += 1
  })
}

async function abrirVisita(page: Page, sede: Sede, mesa?: Semilla['mesas'][ClaveMesa], qr?: string): Promise<Visita> {
  const ruta = '/' + ORG + '/' + sede + (qr ? '/t/' + qr : '')
  expect(await page.context().cookies()).toHaveLength(0)
  const [documento, entrada, alta] = await Promise.all([
    page.goto(MENU + ruta + '/').catch(() => null),
    page.waitForResponse(response => response.url() === MENU + '/api/v1' + ruta + '/'),
    page.waitForResponse(response => response.url() === MENU + '/api/v1/sesiones/' && response.request().method() === 'POST'),
  ])
  expect(documento?.status()).toBe(200)
  expect(entrada.status()).toBe(200)
  expect(alta.status()).toBe(201)
  const carta = await entrada.json() as Entry
  expect(carta.contexto.restaurante.slug).toBe(ORG)
  expect(carta.contexto.sede.slug).toBe(sede)
  expect(carta.contexto.mesa?.numero ?? null).toBe(mesa?.numero ?? null)
  expect(carta.horario?.abierto).toBe(true)
  expect(carta.pedidos).toBe(true)
  if (mesa) {
    expect(createHash('sha256').update(carta.contexto.mesa?.token ?? '').digest('hex')).toBe(mesa.qr_sha256)
  } else {
    expect(carta.contexto.mesa).toBeNull()
    expect(carta.domicilio?.enabled).toBe(true)
  }
  const recibo = await alta.json() as { sesion: { id: string; mesa: number | null }; comensal: { id: string } }
  expect(recibo.sesion.mesa).toBe(mesa?.numero ?? null)
  expect(recibo.comensal.id).toMatch(/^[0-9a-f-]{36}$/)
  const intro = page.getByRole('button', { name: 'Omitir introducción', exact: true })
  const plato = page.getByRole('link', { name: new RegExp(NOMBRES.arepa) }).first()
  await expect(intro.or(plato).first()).toBeVisible()
  if (await intro.isVisible()) await intro.click()
  await expect(plato).toBeVisible()
  return { page, sede, mesa: recibo.sesion.mesa, id: recibo.sesion.id, autor: recibo.comensal.id }
}

function urlVisita(visita: Visita, accion: string) {
  return MENU + '/api/v1/sesiones/' + visita.id + '/' + accion + '/'
}

async function carritoDe(visita: Visita) {
  const response = await visita.page.request.get(urlVisita(visita, 'carrito'))
  expect(response.status()).toBe(200)
  const cart = await response.json() as Cart
  expect(cart.sesion).toBe(visita.id)
  return cart
}

function atribucion(cart: Cart) {
  return {
    visita: cart.sesion, total: cart.total, mio: cart.mio,
    por_comensal: [...cart.por_comensal].sort((a, b) => a.comensal.localeCompare(b.comensal)),
    lineas: cart.lineas.map(({ id, producto_id, nombre, comensal, mio, cantidad, precio, subtotal, nota }) =>
      ({ id, producto_id, nombre, comensal, mio, cantidad, precio, subtotal, nota })).sort((a, b) => a.id - b.id),
  }
}

async function agregar(visita: Visita, nombre: string, extra?: string) {
  const { page } = visita
  await page.getByRole('link', { name: new RegExp(nombre) }).first().click()
  await expect(page.getByRole('heading', { name: nombre, exact: true })).toBeVisible()
  if (extra) await page.getByRole('checkbox', { name: new RegExp('^' + extra) }).check()
  const [respuesta] = await Promise.all([
    page.waitForResponse(response => response.url() === urlVisita(visita, extra ? 'platos' : 'lineas')
      && response.request().method() === 'POST'),
    page.getByRole('button', { name: /^Agregar(?: a mi pedido)?\s/ }).click(),
  ])
  expect(respuesta.status()).toBe(201)
  return await respuesta.json() as Cart
}

async function verAtribucion(visita: Visita, lineas: CartLine[]) {
  const { page } = visita
  await page.getByRole('link', { name: /Mi pedido/ }).click()
  for (const linea of lineas) {
    const tarjeta = page.locator('.sm-cart-line').filter({ has: page.getByRole('heading', { name: new RegExp(linea.nombre) }) })
    await expect(tarjeta.getByText(linea.mio ? 'Para ti' : 'Comensal ' + linea.comensal.slice(0, 6))).toBeVisible()
    const editar = tarjeta.getByRole('button', { name: 'Más ' + linea.nombre, exact: true })
    if (linea.mio) await expect(editar).toBeEnabled()
    else await expect(editar).toHaveCount(0)
  }
}

async function modalidad(page: Page, opciones: string[]) {
  await page.locator('.sm-cart-submit').getByRole('button', { name: 'Continuar al pago', exact: true }).click()
  const dialogo = page.getByRole('dialog').filter({
    has: page.getByRole('button', { name: 'Cerrar modalidad del pedido', exact: true }),
  })
  await expect(dialogo.locator('.sm-fulfillment-option')).toHaveCount(opciones.length)
  for (const nombre of opciones) await expect(dialogo.getByRole('button', { name: nombre, exact: true })).toBeEnabled()
  return dialogo
}

async function modalidadesSinMesa(visita: Visita, producto: number) {
  const opciones = ['Recoger en el local', 'A domicilio']
  const retiros: number[] = []
  try {
    const borrador = await agregar(visita, NOMBRES.arepa)
    expect(borrador.lineas).toMatchObject([{ producto_id: producto, mio: true, cantidad: 1 }])
    await visita.page.getByRole('link', { name: /Mi pedido/ }).click()
    const dialogo = await modalidad(visita.page, opciones)
    await dialogo.getByRole('button', { name: 'Cerrar modalidad del pedido', exact: true }).click()
  } finally {
    const borrador = await carritoDe(visita)
    for (const linea of borrador.lineas) {
      expect(linea).toMatchObject({ producto_id: producto, mio: true })
      const borrado = await visita.page.request.delete(urlVisita(visita, 'lineas/' + linea.id))
      retiros.push(borrado.status())
      expect(borrado.status()).toBe(200)
    }
    expect(await carritoDe(visita)).toMatchObject({ lineas: [], total: 0 })
  }
  expect(retiros).toEqual([200])
  return { visita: visita.id, sede: visita.sede, mesa: visita.mesa, opciones, retiros, total: 0 }
}

async function autenticarCocina(page: Page, fixture: Semilla, credenciales: Privado['cocina']) {
  const headers = { 'X-Waiter-Org': ORG }
  const auth = await page.request.post(POS + '/experience/api/pos/v1/auth/login', {
    headers, data: { ...credenciales, restaurant_id: fixture.sedes.poblado },
  })
  expect(auth.status()).toBe(200)
  const identidad = await page.request.get(POS + '/experience/api/pos/v1/auth/me', { headers })
  expect(identidad.status()).toBe(200)
  expect(await identidad.json()).toMatchObject({
    account: { id: fixture.actor_cocina, role: 'cashier', restaurant_ids: [fixture.sedes.poblado] },
    restaurants: [{ id: fixture.sedes.poblado, name: 'Poblado' }],
  })
  const settings = await page.request.get(POS + '/experience/api/pos/v1/settings?restaurant_id=' + fixture.sedes.poblado,
    { headers })
  expect(settings.status()).toBe(200)
  const reglas = { views: ['kitchen'], actions: [] }
  expect(await settings.json()).toMatchObject({ role_policy: { cashier: reglas } })
  return { actor: fixture.actor_cocina, rol: 'cashier', sede: fixture.sedes.poblado, ...reglas }
}

async function comandaEnCocina(page: Page, sede: number, pedido: Inventario['pedidos_pos'][number], id: number,
  productos: Semilla['productos']) {
  const [respuesta] = await Promise.all([
    page.waitForResponse(response => {
      const url = new URL(response.url())
      return url.origin === POS && url.pathname === '/experience/api/pos/v1/kitchen/tickets'
        && url.searchParams.get('restaurant_id') === String(sede)
    }),
    page.goto(POS + '/kds'),
  ])
  expect(respuesta.status()).toBe(200)
  const { tickets } = await respuesta.json() as CoreTickets
  expect(tickets).toMatchObject([{ id, order_id: pedido.id, number: pedido.numero, table_number: 1, service: 'dine_in' }])
  const [comanda] = tickets
  expect(comanda.lines).toHaveLength(3)
  expect(pedido.lineas).toHaveLength(3)
  const vista = page.getByRole('article', { name: 'Mesa 1', exact: true })
  await expect(vista.getByText(pedido.numero, { exact: true })).toBeVisible()
  await expect(vista.getByRole('button', { name: 'Iniciar preparación', exact: true })).toBeEnabled()
  for (const clave of ['arepa', 'salsa', 'bowl'] as const) {
    const linea = pedido.lineas.find(linea => linea.product_id === productos[clave])
    expect(linea).toBeDefined()
    if (!linea) throw new Error('No se encontró la línea de la comanda para ' + clave)
    const fila = vista.getByRole('listitem').filter({ has: page.getByText(NOMBRES[clave], { exact: true }) })
    await expect(fila.getByText(NOMBRES[clave], { exact: true })).toBeVisible()
    expect(linea.course_id).toBe(id)
    expect(comanda.lines.find(item => item.id === linea.id)).toMatchObject({ name: NOMBRES[clave], note: linea.note })
    if (clave === 'bowl') {
      expect(linea.note).toBe('')
      await expect(fila.getByText(NOTA)).toHaveCount(0)
    } else {
      expect(linea.note).toContain(NOTA)
      await expect(fila.getByText('Nota: ' + linea.note, { exact: true })).toBeVisible()
    }
  }
  return { id: comanda.id, pedido_pos: comanda.order_id, numero: comanda.number, mesa: comanda.table_number,
    lineas: comanda.lines.map(({ id, name, note }) => ({ id, nombre: name, nota: note })) }
}

// Falla si la mesa mezcla autores, carritos de otras entradas o pierde la nota al pasar del comensal a Cocina.
test('WT-094-C01 · dos comensales comparten el carrito y su nota llega a Cocina', async ({ browser }, testInfo) => {
  test.setTimeout(150_000)
  expect(process.env.DJANGO_TEST_DB_NAME).toBe('test_waiter_qa_ui')
  const fixture = (JSON.parse(readFileSync(join(RAIZ, 'test-results/fixture.json'), 'utf-8')) as
    { carrito_comensal: Semilla }).carrito_comensal
  expect(fixture.organizacion).toBe(ORG)
  const privado = leerRunner<Privado>('contexto')
  const baseline = leerRunner<Inventario>('inventario')
  expect(baseline).toEqual({
    pedidos_comensal: [], pedidos_pos: [], comandas: [], pagos: [],
    intentos_pasarela: 0, movimientos_caja: 0, movimientos_stock: 0,
  })
  const contexts: BrowserContext[] = []
  const conteos = { confirmar: 0, demo: 0, pasarela: 0 }
  const evidencia: Record<string, unknown> = { caso: 'WT-094-C01', fixture, baseline, conteos }
  const telefono = async () => {
    const context = await browser.newContext({
      ...devices['Pixel 7'], viewport: { width: 390, height: 844 }, locale: 'es-CO', timezoneId: 'America/Bogota',
      storageState: { cookies: [], origins: [] },
    })
    contexts.push(context)
    observar(context, conteos)
    const page = await context.newPage()
    page.setDefaultTimeout(12_000)
    return page
  }
  try {
    const a = await abrirVisita(await telefono(), 'poblado', fixture.mesas['poblado-1'], privado.qr['poblado-1'])
    const b = await abrirVisita(await telefono(), 'poblado', fixture.mesas['poblado-1'], privado.qr['poblado-1'])
    expect(a.id).toBe(b.id)
    expect(a.autor).not.toBe(b.autor)
    expect(await carritoDe(a)).toMatchObject({ lineas: [], total: 0 })

    const altaA = await agregar(a, NOMBRES.arepa, NOMBRES.salsa)
    expect(altaA).toMatchObject({ sesion: a.id, total: 21000, mio: 21000 })
    expect(altaA.lineas).toEqual(expect.arrayContaining([
      expect.objectContaining({ producto_id: fixture.productos.arepa, comensal: a.autor, cantidad: 1, subtotal: 18000, mio: true }),
      expect.objectContaining({ producto_id: fixture.productos.salsa, comensal: a.autor, cantidad: 1, subtotal: 3000, mio: true,
        nota: 'Acompaña: ' + NOMBRES.arepa }),
    ]))
    expect(altaA.lineas).toHaveLength(2)
    const altaB = await agregar(b, NOMBRES.bowl)
    expect(altaB).toMatchObject({ sesion: a.id, total: TOTAL, mio: 22000 })
    expect(altaB.lineas.filter(linea => linea.mio)).toMatchObject([
      { producto_id: fixture.productos.bowl, comensal: b.autor, cantidad: 1, subtotal: 22000 },
    ])
    const [cestaA, cestaB] = await Promise.all([carritoDe(a), carritoDe(b)])
    for (const [visita, cesta, subtotal] of [[a, cestaA, 21000], [b, cestaB, 22000]] as const) {
      expect(cesta.total).toBe(TOTAL)
      expect(cesta.mio).toBe(subtotal)
      expect(cesta.por_comensal).toHaveLength(2)
      expect(cesta.por_comensal).toEqual(expect.arrayContaining([
        { comensal: a.autor, total: 21000 }, { comensal: b.autor, total: 22000 },
      ]))
      expect(cesta.lineas).toHaveLength(3)
      for (const linea of cesta.lineas) expect(linea.mio).toBe(linea.comensal === visita.autor)
      await verAtribucion(visita, cesta.lineas)
    }
    expect(atribucion(cestaA).lineas.map(({ mio, ...linea }) => linea)).toEqual(
      atribucion(cestaB).lineas.map(({ mio, ...linea }) => linea))
    evidencia.carritos = { a: { autor: a.autor, ...atribucion(cestaA) }, b: { autor: b.autor, ...atribucion(cestaB) } }

    const controles = []
    const visitas = new Set([a.id])
    for (const clave of ['poblado-2', 'laureles-7'] as const) {
      const mesa = fixture.mesas[clave]
      const control = await abrirVisita(await telefono(), mesa.sede, mesa, privado.qr[clave])
      expect(visitas.has(control.id)).toBe(false)
      visitas.add(control.id)
      expect(await carritoDe(control)).toMatchObject({ lineas: [], total: 0 })
      controles.push({ sede: control.sede, mesa: control.mesa, visita: control.id, total: 0 })
    }
    const sinMesa = await abrirVisita(await telefono(), 'poblado')
    expect(visitas.has(sinMesa.id)).toBe(false)
    expect(await carritoDe(sinMesa)).toMatchObject({ lineas: [], total: 0 })
    evidencia.controles = { mesas: controles, sin_mesa: await modalidadesSinMesa(sinMesa, fixture.productos.arepa) }
    expect(atribucion(await carritoDe(a))).toEqual(atribucion(cestaA))
    expect(atribucion(await carritoDe(b))).toEqual(atribucion(cestaB))

    await a.page.getByRole('textbox', { name: 'Notas para tus platos (opcional)', exact: true }).fill(NOTA)
    const opciones = ['Comer aquí', 'Para llevar']
    const dialogo = await modalidad(a.page, opciones)
    await dialogo.getByRole('button', { name: 'Para llevar', exact: true }).click()
    await expect(dialogo.getByRole('button', { name: 'Para llevar', exact: true })).toHaveAttribute('aria-pressed', 'true')
    await dialogo.getByRole('button', { name: 'Comer aquí', exact: true }).click()
    await expect(dialogo.getByRole('button', { name: 'Comer aquí', exact: true })).toHaveAttribute('aria-pressed', 'true')
    expect(leerRunner<Inventario>('inventario')).toEqual(baseline)
    evidencia.previo = { visita: a.id, autor: a.autor, opciones, modalidad: 'Comer aquí', nota: NOTA, total: TOTAL }

    const [confirmar] = await Promise.all([
      a.page.waitForResponse(response => response.url() === urlVisita(a, 'confirmar') && response.request().method() === 'POST'),
      dialogo.getByRole('button', { name: 'Continuar al pago', exact: true }).click(),
    ])
    expect(confirmar.status()).toBe(201)
    expect(confirmar.request().postDataJSON()).toMatchObject({ para_llevar: false, notas: NOTA })
    const respuesta = await confirmar.json() as { pedido: string; total: number; estado: string }
    expect(respuesta).toMatchObject({ total: TOTAL, estado: 'pendiente_pago' })
    const preparado = leerRunner<Inventario>('inventario')
    expect(preparado.pedidos_comensal).toMatchObject([{ uid: respuesta.pedido, visita: a.id, total: TOTAL }])
    expect(preparado.pedidos_pos).toMatchObject([{ estado: 'draft', total: TOTAL }])
    expect(preparado.comandas).toEqual([])
    expect(preparado.pagos).toEqual([])

    const demo = await a.page.evaluate(async id => {
      const respuesta = await fetch('/api/v1/sesiones/' + id + '/pago/simulado/', {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ metodo: 'tarjeta', reparto: 'all' }),
      })
      return { http: respuesta.status, datos: await respuesta.json() as
        { demo: boolean; estado: string; monto: number; referencia: string; reparto: string } }
    }, a.id)
    const referencia = 'DEMO-' + respuesta.pedido
    expect(demo).toMatchObject({ http: 200, datos: { demo: true, estado: 'aprobado', monto: TOTAL, referencia, reparto: 'all' } })
    evidencia.confirmacion = { http: confirmar.status(), visita: a.id, uid: respuesta.pedido, total: respuesta.total }
    evidencia.pago_demo = { ...demo.datos, http: demo.http }
    expect(conteos).toEqual({ confirmar: 1, demo: 1, pasarela: 0 })

    const cierre = leerRunner<Inventario>('inventario')
    expect(cierre.pedidos_comensal).toEqual(preparado.pedidos_comensal)
    const pedidoId = cierre.pedidos_comensal[0].pedido_pos
    expect(cierre.pedidos_pos).toMatchObject([{ id: pedidoId, uid: respuesta.pedido,
      sede: fixture.sedes.poblado, mesa: fixture.mesas['poblado-1'].id, tipo: 'dine_in',
      origen: 'diner', estado: 'paid', total: TOTAL }])
    expect(cierre.comandas).toMatchObject([{ order_id: pedidoId }])
    expect(cierre.pagos).toMatchObject([{ pedido_pos: pedidoId, monto: TOTAL, referencia }])
    expect(cierre).toMatchObject({ intentos_pasarela: 0, movimientos_caja: 0, movimientos_stock: 0 })
    const cocinaContext = await browser.newContext({ locale: 'es-CO', timezoneId: 'America/Bogota' })
    contexts.push(cocinaContext)
    const cocina = await cocinaContext.newPage()
    evidencia.actor_cocina = await autenticarCocina(cocina, fixture, privado.cocina)
    cocina.setDefaultTimeout(12_000)
    evidencia.cierre = cierre
    evidencia.cocina = await comandaEnCocina(cocina, fixture.sedes.poblado, cierre.pedidos_pos[0],
      cierre.comandas[0].id, fixture.productos)
  } finally {
    await Promise.allSettled(contexts.map(context => context.close()))
    await testInfo.attach('wt-094-c01-carrito-comanda.json', {
      body: JSON.stringify(evidencia, null, 2), contentType: 'application/json',
    })
  }
})
