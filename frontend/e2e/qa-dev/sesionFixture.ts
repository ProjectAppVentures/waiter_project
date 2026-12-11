import { execFile } from 'node:child_process'
import { closeSync, constants, fstatSync, openSync, readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { promisify } from 'node:util'

import type { Page, TestInfo } from '@playwright/test'

const resolver = resolve(__dirname, '../../../scripts/calidad/sesion_qa.py')
const ejecutar = promisify(execFile)
const API = '/experience/api'
const COOKIES = ['waiter_sid', 'waiter_platform_sid']
const ESPERA = { timeout: 60_000 }

export type SolicitudSesionQa = { config: string; referencia: string; caso: string; intento: string }

type Identity = Record<string, string>
type PermisosPos = { modules: string[]; views: string[]; actions: string[] }
type Scope =
  | { kind: 'public'; origin: string }
  | { kind: 'platform'; origin: string; landing: string; id: number; role: string; permissions: { reads: string[] } }
  | { kind: 'organization'; origin: string; landing: string; id: number; role: string; org: string; org_id: string;
      site: { id: number; name: string }; assigned: number[]; eligible: number[]; permissions: PermisosPos; open_shift_id?: number }
type Contexto = { mount_id: string; sha: string; owner: string; central: string; identity: { frontend: Identity; api: Identity } }
type Seleccion = { actor: string | null; purpose: string; view: string }
type Vinculo = { context: Contexto; selection: Seleccion; scope: Scope; case: string; attempt: string; expires_at: number }
type Resolucion = Vinculo & { credentials_ref: string | null }

function exigir(value: unknown, message: string): asserts value {
  if (!value) throw new Error(message)
}

async function resolverReferencia(input: SolicitudSesionQa): Promise<Resolucion> {
  try {
    const resolution = ejecutar('python3', [
      resolver, 'resolver', '--config', input.config, '--caso', input.caso, '--intento', input.intento,
    ], { timeout: 150_000 })
    resolution.child.stdin?.on('error', () => {}).end(input.referencia)
    return JSON.parse((await resolution).stdout) as Resolucion
  } catch (error) {
    const stderr = (error as { stderr?: string }).stderr ?? ''
    throw new Error(stderr.split('\n').find((line) => line.startsWith('Sesión QA: '))
      ?? 'Sesión QA: no se pudo acreditar la referencia privada.')
  }
}

function credencial(file: string, section: 'accounts' | 'platform', actor: string): string {
  const fd = openSync(file, constants.O_RDONLY | constants.O_NOFOLLOW | constants.O_NONBLOCK)
  try {
    const info = fstatSync(fd)
    exigir(info.isFile() && info.uid === process.getuid?.() && !(info.mode & 0o077),
      'El acceso del actor requiere un archivo privado del operador.')
    const data = JSON.parse(readFileSync(fd, 'utf8')) as Record<string, Record<string, string>>
    const password = data[section]?.[actor]
    exigir(typeof password === 'string' && password.length >= 8, 'Falta el acceso ficticio protegido.')
    return password
  } finally {
    closeSync(fd)
  }
}

function mismasEntradas<T extends string | number>(actual: T[], expected: T[]) {
  return JSON.stringify([...actual].sort()) === JSON.stringify([...expected].sort())
}

async function leer<T>(page: Page, path: string, org?: string) {
  return page.evaluate(async ({ path, org }) => {
    const response = await fetch(path, {
      cache: 'no-store', redirect: 'error', headers: org ? { 'X-Waiter-Org': org } : {},
    })
    if (!response.ok) throw new Error('La lectura autenticada no está disponible.')
    return { data: await response.json() as T, cache: response.headers.get('cache-control') ?? '' }
  }, { path, org })
}

async function acreditarOrigen(page: Page, origin: string, context: Contexto) {
  exigir(new URL(page.url()).origin === origin, 'La página está en un origen ajeno a la referencia.')
  const [frontend, api] = await Promise.all([
    leer<Identity>(page, '/__waiter_qa/identity'), leer<{ qa: Identity }>(page, API + '/health/'),
  ])
  for (const [served, expected, cache] of [
    [frontend.data, context.identity.frontend, frontend.cache],
    [api.data.qa, context.identity.api, api.cache],
  ] as const) {
    exigir(served && cache.includes('no-store') && mismasEntradas(Object.keys(served), Object.keys(expected))
      && Object.entries(expected).every(([key, value]) => served[key] === value),
    'El navegador no acredita el frontend y API del arranque asignado.')
  }
}

async function acreditarSesion(page: Page, scope: Exclude<Scope, { kind: 'public' }>, actor: string) {
  const cookies = (await page.context().cookies()).filter(({ name }) => COOKIES.includes(name))
  const cookie = cookies[0]
  const pos = scope.kind === 'organization'
  exigir(cookies.length === 1 && cookie.httpOnly && cookie.domain === new URL(scope.origin).hostname
    && cookie.path === '/' && cookie.sameSite === 'Lax' && cookie.name === (pos ? 'waiter_sid' : 'waiter_platform_sid'),
  'La cookie ordinaria pertenece a otro ámbito o contexto.')

  type Usuario = { id: number; username: string; role: string }
  if (scope.kind === 'platform') {
    const { data } = await leer<{ user: Usuario; two_factor_required: boolean }>(page, API + '/platform/v1/auth/me')
    exigir(data.user.id === scope.id && data.user.username === actor && data.user.role === scope.role
      && !data.two_factor_required, 'La sesión no corresponde al operador ficticio de plataforma.')
    await Promise.all(scope.permissions.reads.map((path) => leer(page, API + '/platform/v1/' + path)))
    return
  }

  const posApi = API + '/pos/v1/'
  const site = 'restaurant_id=' + scope.site.id
  const [identity, organization, settings, cash] = await Promise.all([
    leer<{ account: Usuario & { restaurant_ids: number[] }; restaurants: { id: number }[]; support: unknown }>(
      page, posApi + 'auth/me', scope.org),
    leer<{ organization: { slug: string } }>(page, posApi + 'org', scope.org),
    leer<{ modules: string[]; can_charge: boolean; can_edit_inventory: boolean }>(
      page, posApi + 'settings?' + site, scope.org),
    leer<{ shift: { id: number } | null }>(page, posApi + 'shifts/open?' + site, scope.org),
  ])
  const { account, restaurants, support } = identity.data
  exigir(account.id === scope.id && account.username === actor && account.role === scope.role && !support
    && organization.data.organization.slug === scope.org
    && mismasEntradas(account.restaurant_ids, scope.assigned)
    && mismasEntradas(restaurants.map(({ id }) => id), scope.eligible),
  'La sesión no acredita al actor, la organización y sus sedes elegibles.')
  const permissions = scope.permissions
  exigir(mismasEntradas(settings.data.modules, permissions.modules)
    && settings.data.can_charge === permissions.actions.includes('charge_orders')
    && settings.data.can_edit_inventory === permissions.actions.includes('edit_inventory'),
  'Los permisos efectivos de la sede difieren del perfil.')
  return cash.data.shift
}

async function abrirVista(page: Page, scope: Exclude<Scope, { kind: 'public' }>, view: string) {
  if (view === scope.landing) return
  if (scope.kind === 'organization' && scope.role === 'owner' && !/^\/organizacion(?:\/|$)/.test(view)) {
    await page.goto(scope.origin + '/organizacion/restaurantes')
    const lista = page.getByRole('list', { name: 'Restaurantes', exact: true })
    const sede = lista.getByRole('listitem').filter({
      has: page.getByRole('heading', { name: scope.site.name, exact: true }),
    })
    await Promise.all([
      page.waitForResponse((r) => r.ok() && r.url() ===
        scope.origin + API + '/pos/v1/shifts/open?restaurant_id=' + scope.site.id, ESPERA),
      sede.getByRole('button', { name: 'Entrar al POS', exact: true }).click(ESPERA),
    ])
    await page.waitForURL(scope.origin + '/dashboard', ESPERA)
  }
  const response = await page.goto(scope.origin + view)
  exigir(response?.ok(), 'La pantalla solicitada no está disponible en este origen.')
  await page.waitForURL(scope.origin + view, ESPERA)
}

// La página se queda en el contexto de la QA. El recibo excluye referencias, claves, pases y cookies.
export async function prepararSesionQa(page: Page, testInfo: TestInfo, input: SolicitudSesionQa) {
  const { context, selection, scope, case: caso, attempt, expires_at, credentials_ref } = await resolverReferencia(input)
  const vinculo: Vinculo = { context, selection, scope, case: caso, attempt, expires_at }
  if (selection.purpose !== 'preparacion') return { ...vinculo, status: 'estado-previo' as const }
  const actor = selection.actor
  exigir(credentials_ref && actor && scope.kind !== 'public', 'Falta el alcance de la sesión ficticia.')
  const { trace, video, screenshot } = testInfo.project.use
  exigir(trace === 'off' && video === 'off' && screenshot === 'off', 'La sesión QA requiere un runner sin grabación.')
  exigir(page.context().pages().length === 1
    && !(await page.context().cookies()).some(({ name }) => COOKIES.includes(name))
    && (page.url() === 'about:blank' || [context.central, scope.origin].includes(new URL(page.url()).origin)),
  'La sesión requiere la página aislada de la copia, sin otra sesión.')

  const login = new URL('/login', context.central)
  if (scope.kind === 'organization') login.searchParams.set('org', scope.org)
  const natural = scope.origin + scope.landing
  let fase = 'la apertura del inicio universal'
  try {
    await page.goto(login.href)
    await acreditarOrigen(page, context.central, context)
    exigir(page.url() === login.href, 'El inicio universal salió del contexto de la referencia.')
    const submit = page.getByRole('button', { name: 'Entrar', exact: true })
    await page.getByLabel('Usuario o correo', { exact: true }).fill(actor, ESPERA)
    exigir(Date.now() < expires_at * 1000, 'Referencia de sesión vencida.')
    fase = 'el ingreso ordinario y su destino'
    await page.getByLabel('Contraseña', { exact: true }).fill(
      credencial(credentials_ref, scope.kind === 'organization' ? 'accounts' : 'platform', actor), ESPERA)
    exigir(Date.now() < expires_at * 1000, 'Referencia de sesión vencida.')
    const endpoint = (origin: string, route: string) => page.waitForResponse(
      (r) => r.url() === origin + API + route && r.request().method() === 'POST', ESPERA)
    const [autenticacion, canje] = await Promise.all([
      endpoint(context.central, '/access/v1/login'),
      endpoint(scope.origin, scope.kind === 'organization' ? '/pos/v1/auth/pass' : '/platform/v1/auth/pass'),
      submit.click(ESPERA),
    ])
    exigir(autenticacion.ok() && canje.ok(), 'El servidor rechazó el ingreso ordinario.')
    await page.waitForURL(natural, ESPERA)
    fase = 'la vista y el alcance autenticado'
    await abrirVista(page, scope, selection.view)
    await acreditarOrigen(page, scope.origin, context)
    const shift = await acreditarSesion(page, scope, actor)
    exigir(page.url() === scope.origin + selection.view, 'La sesión salió de la vista del caso.')
    if (scope.kind === 'organization' && scope.open_shift_id !== undefined) {
      fase = 'la verificación del turno restaurado'
      exigir(shift?.id === scope.open_shift_id, 'El turno abierto difiere del turno acreditado para la retoma.')
    } else if (scope.kind === 'organization') {
      fase = 'la verificación de caja cerrada'
      exigir(shift === null, 'La sede de la fixture debe conservar la caja cerrada.')
    }
  } catch {
    await page.context().close().catch(() => {})
    throw new Error('Sesión QA: falló ' + fase + '. Revisa el estado privado de la copia.')
  }

  try {
    // Repite el inventario del lanzador para detectar cambios de arranque, caja o negocio durante el ingreso.
    await resolverReferencia(input)
    exigir(page.url() === scope.origin + selection.view, 'La sesión salió de la vista del caso.')
  } catch (error) {
    await page.context().close().catch(() => {})
    throw error
  }
  return { ...vinculo, status: 'preparada' as const, natural, vista: page.url() }
}
