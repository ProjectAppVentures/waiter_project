import { execFileSync } from 'node:child_process'
import { dirname, resolve } from 'node:path'
import { constants, closeSync, fstatSync, openSync, readFileSync } from 'node:fs'
import { expect, test, type Browser, type Page, type TestInfo } from '@playwright/test'

import { prepararSesionQa, type SolicitudSesionQa } from './sesionFixture'

const ROLES = ['principal', 'otra_mesa', 'otra_sede', 'otra_organizacion'] as const
type Rol = typeof ROLES[number]
type Mesa = { table_id: number; number: number; site_id: number; site: string; organization: string }
type Acceso = { qr: string; visit: string; diner: string; cookie: string }
type Precondicion = {
  estado: string
  caso: string
  origen: { sha: string }
  entorno: { copia: string; sha: string; identity: unknown; origins: { menu: string; organizations: Record<string, string> } }
  escenario: { actor: string; actor_id: number; shift: number; order: string; number: string; amount_cop: number
    principal_visit: string; tables: Record<Rol, Mesa> }
  efectos: Record<string, number>
}
type Entrada = { recibo: Precondicion; accesos: string; mesero: SolicitudSesionQa
  meseroTurnoDistinto: SolicitudSesionQa; python: string }

function accesoPrivado(file: string, recibo: Precondicion) {
  const fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW)
  try {
    const stat = fstatSync(fd)
    if (!stat.isFile() || stat.uid !== process.getuid?.() || (stat.mode & 0o077) !== 0) throw new Error('Los accesos requieren archivo privado.')
    const { version, copia, sha, identity, expires_at, entries } = JSON.parse(readFileSync(fd, 'utf8'))
    const now = Date.now() / 1000
    expect({ version, copia, sha, identity }).toEqual({
      version: 1, copia: recibo.entorno.copia, sha: recibo.entorno.sha, identity: recibo.entorno.identity,
    })
    expect(typeof expires_at === 'number' && now < expires_at && expires_at <= now + 900).toBe(true)
    return entries as Record<Rol, Acceso>
  } finally {
    closeSync(fd)
  }
}

async function leer(page: Page, path: string, organization?: string) {
  return page.evaluate(async ({ path, organization }) => {
    const headers = new Headers()
    if (organization) headers.set('X-Waiter-Org', organization)
    const response = await fetch(path, { headers, cache: 'no-store' })
    return { status: response.status, body: await response.json() }
  }, { path, organization })
}

async function leerMesero(page: Page, data: Precondicion, solicitud: SolicitudSesionQa, testInfo: TestInfo) {
  await prepararSesionQa(page, testInfo, solicitud)
  const { escenario, entorno } = data
  const sede = escenario.tables.principal
  await expect(page).toHaveURL(entorno.origins.organizations[sede.organization] + '/salon')
  const pos = '/experience/api/pos/v1/'
  const [actor, permisos, caja, llamadas, ...controles] = await Promise.all([
    leer(page, pos + 'auth/me', sede.organization),
    leer(page, pos + 'settings?restaurant_id=' + sede.site_id, sede.organization),
    leer(page, pos + 'shifts/open?restaurant_id=' + sede.site_id, sede.organization),
    leer(page, pos + 'tables/calls?restaurant_id=' + sede.site_id, sede.organization),
    ...[escenario.tables.otra_sede, escenario.tables.otra_organizacion].map(
      otra => leer(page, pos + 'shifts/open?restaurant_id=' + otra.site_id, sede.organization)),
  ])
  expect(actor).toMatchObject({ status: 200, body: { account: {
    id: escenario.actor_id, username: escenario.actor, role: 'waiter', restaurant_ids: [sede.site_id],
  } } })
  expect(permisos).toMatchObject({ status: 200, body: { role_policy: { waiter: { actions: expect.arrayContaining(['serve_orders']) } } } })
  expect(caja).toMatchObject({ status: 200, body: { shift: { id: escenario.shift } } })
  expect(llamadas).toEqual({ status: 200, body: { calls: [] } })
  expect(controles.map(control => control.status)).toEqual([404, 404])
  return { id: escenario.actor_id, rol: 'waiter', sede: sede.site_id, turno: escenario.shift, llamadas: 0 }
}

async function rechazarTurnoDistinto(browser: Browser, data: Precondicion, solicitud: SolicitudSesionQa, testInfo: TestInfo) {
  const { escenario, entorno } = data
  const sede = escenario.tables.principal
  const esperado = escenario.shift
  const observado = esperado + 1
  const origin = entorno.origins.organizations[sede.organization]
  const endpoint = origin + '/experience/api/pos/v1/shifts/open?restaurant_id=' + sede.site_id
  const context = await browser.newContext({ locale: 'es-CO', timezoneId: 'America/Bogota' })
  try {
    const page = await context.newPage()
    let sustituido = false
    await page.exposeFunction('registrarTurnoDistintoQa', () => { sustituido = true })
    await page.addInitScript(({ endpoint, vista, esperado, observado }) => {
      const fetchReal = window.fetch.bind(window)
      window.fetch = async (input, init) => {
        const response = await fetchReal(input, init)
        // El navegador hace la petición real. Sólo cambia la lectura explícita de la fixture en /salon.
        if (!response.ok || response.url !== endpoint || window.location.href !== vista || init?.redirect !== 'error') return response
        const body = await response.clone().json() as { shift: { id: number } | null }
        if (body.shift?.id !== esperado) return response
        const headers = new Headers(response.headers)
        headers.delete('content-length')
        headers.delete('content-encoding')
        const registro = window as typeof window & { registrarTurnoDistintoQa?: () => Promise<void> }
        if (!registro.registrarTurnoDistintoQa) throw new Error('Falta el registro privado del contraste de turno.')
        await registro.registrarTurnoDistintoQa()
        return new Response(JSON.stringify({ ...body, shift: { ...body.shift, id: observado } }),
          { status: response.status, headers })
      }
    }, { endpoint, vista: origin + '/salon', esperado, observado })
    await expect(prepararSesionQa(page, testInfo, solicitud)).rejects.toThrow('falló la verificación del turno restaurado')
    expect(sustituido).toBe(true)
    expect(context.pages()).toHaveLength(0)
    return { esperado, observado, rechazado: true }
  } finally {
    await context.close()
  }
}

// Falla si la primera lectura cambia el pedido, mezcla los ámbitos o ejecuta una acción del guion.
test('WT-117 acredita la retoma técnica con cuatro visitas aisladas', async ({ browser, page }, testInfo) => {
  const { recibo, accesos, mesero, meseroTurnoDistinto, python } = JSON.parse(process.env.WAITER_QA_SESION_CI ?? '{}') as Entrada
  expect(recibo.estado).toBe('pendiente_de_lectura_en_cliente')
  const { escenario, entorno } = recibo
  const privado = accesoPrivado(accesos, recibo)
  expect(Object.values(recibo.efectos).every(count => count === 0)).toBe(true)
  expect(new Set(ROLES.map(rol => privado[rol].visit)).size).toBe(ROLES.length)
  expect(new Set(ROLES.map(rol => privado[rol].diner)).size).toBe(ROLES.length)
  const meseroReal = await leerMesero(page, recibo, mesero, testInfo)
  const lecturas = []
  const cookies: Partial<Record<Rol, string>> = {}
  const aperturas: Record<Rol, number> = { principal: 0, otra_mesa: 0, otra_sede: 0, otra_organizacion: 0 }
  let escrituras = 0
  for (const rol of ROLES) {
    const ctx = await browser.newContext({ locale: 'es-CO', timezoneId: 'America/Bogota' })
    try {
      expect(await ctx.cookies()).toHaveLength(0)
      const acceso = privado[rol]
      const menu = new URL(entorno.origins.menu)
      await ctx.addCookies([{ name: 'waiter_diner', value: acceso.cookie, domain: menu.hostname,
        path: '/api/v1/', httpOnly: true, sameSite: 'Lax' }])
      ctx.on('request', request => {
        const path = new URL(request.url()).pathname
        if (request.method() === 'POST' && path === '/api/v1/sesiones/') aperturas[rol]++
        if (request.method() !== 'GET' && /\/(?:llamar|cuenta|confirmar|pago|pagos)\//.test(path)) escrituras++
      })
      const tab = await ctx.newPage()
      const mesa = escenario.tables[rol]
      const ruta = '/' + [mesa.organization, mesa.site, 't', acceso.qr].map(encodeURIComponent).join('/')
      const qr = await tab.goto(menu.origin + '/api/v1' + ruta + '/')
      expect(qr?.status(), 'El QR responde desde el origen canónico').toBe(200)
      expect((await qr?.json()).contexto).toMatchObject({
        restaurante: { slug: mesa.organization }, sede: { slug: mesa.site }, mesa: { numero: mesa.number },
      })
      expect((await leer(tab, '/api/v1/sesiones/' + acceso.visit + '/carrito/')).status).toBe(200)
      const pedido = await leer(tab, '/api/v1/pedidos/' + escenario.order + '/')
      if (rol === 'principal') {
        expect(acceso.visit).toBe(escenario.principal_visit)
        expect(pedido).toMatchObject({ status: 200, body: { id: escenario.order, sesion: acceso.visit,
          estado: 'pendiente_pago', total: escenario.amount_cop } })
        await tab.goto(menu.origin + ruta + '/estado/' + escenario.order)
        await expect(tab.getByRole('heading', { name: 'Sigue tu pedido', exact: true })).toBeVisible()
        await expect(tab.getByText('Pendiente de pago', { exact: true })).toBeVisible()
      } else {
        expect(pedido.status).toBe(404)
      }
      const effective = (await ctx.cookies(menu.origin + '/api/v1/sesiones/')).find(cookie => cookie.name === 'waiter_diner')
      if (!effective) throw new Error('El navegador perdió su identidad efectiva de comensal.')
      cookies[rol] = effective.value
      lecturas.push({ rol, organizacion: mesa.organization, sede: mesa.site_id, mesa: mesa.table_id,
        pedido_http: pedido.status })
    } finally {
      await ctx.close()
    }
  }
  expect(escrituras).toBe(0)
  for (const rol of ROLES.slice(1)) expect(aperturas[rol]).toBe(0)
  const verifier = resolve(__dirname, '../../../scripts/calidad/restaurar_qa.py')
  const config = resolve(dirname(accesos), 'perfil-config.json')
  const actual = JSON.parse(execFileSync(python, [verifier, '--config', config, '--leer-sesiones'], {
    input: JSON.stringify(cookies), encoding: 'utf8', timeout: 120_000, stdio: ['pipe', 'pipe', 'pipe'],
  })) as Record<Rol, { comensal: string; visita: string; mesa: number }>
  for (const rol of ROLES) expect(actual[rol]).toEqual({
    comensal: privado[rol].diner, visita: privado[rol].visit, mesa: escenario.tables[rol].table_id,
  })
  await testInfo.attach('wt-117-lectura.json', {
    body: JSON.stringify({ caso: recibo.caso, estado: 'lectura_tecnica_acreditada', sha: entorno.sha,
      copia: entorno.copia, mesero: meseroReal, lecturas: lecturas.map(item => ({ ...item, ...actual[item.rol] })),
      aperturas, escrituras, pedido: escenario.number }),
    contentType: 'application/json',
  })
  const turnoDistinto = await rechazarTurnoDistinto(browser, recibo, meseroTurnoDistinto, testInfo)
  await testInfo.attach('wt-117-turno-distinto.json', {
    body: JSON.stringify({ caso: recibo.caso, sha: entorno.sha, copia: entorno.copia, ...turnoDistinto }),
    contentType: 'application/json',
  })
})
