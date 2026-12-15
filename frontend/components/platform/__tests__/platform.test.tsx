import { act, fireEvent, render as rtlRender, screen, waitFor, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { messages } from '@/lib/i18n/messages'

import { NewOrganizationWizard } from '@/components/platform/NewOrganizationWizard'
import { OrganizationSheet } from '@/components/platform/OrganizationSheet'
import { OrganizationsView } from '@/components/platform/OrganizationsView'
import { PlatformTeamView } from '@/components/platform/PlatformTeamView'
import { CoreError } from '@/lib/services/core/http'
import { changeOrganizationModules, createOrganization, getOrganization, invitePlatformUser, listOrganizations, listPlatformTeam, organizationModules, resendOwnerInvite, suspendOrganization, type Organization, type OrganizationDetail, type OrganizationModules } from '@/lib/services/core/platform'
import { usePlatformStore } from '@/lib/stores/platformStore'

// El modal del kit traduce su botón de cerrar: hace falta el proveedor de textos.
const render = (ui: React.ReactElement) => rtlRender(ui, {
  wrapper: ({ children }) => <NextIntlClientProvider locale="es" messages={messages}>{children}</NextIntlClientProvider>,
})
const push = jest.fn(), replace = jest.fn()
jest.mock('next/navigation', () => ({ useRouter: () => ({ push, replace }), usePathname: () => '/platform' }))
jest.mock('@/lib/services/core/platform', () => ({
  listOrganizations: jest.fn(), createOrganization: jest.fn(), getOrganization: jest.fn(), updateOrganization: jest.fn(), suspendOrganization: jest.fn().mockResolvedValue({}),
  reactivateOrganization: jest.fn().mockResolvedValue({}), resendOwnerInvite: jest.fn().mockResolvedValue({ ok: true, sent: true }),
  listPlatformTeam: jest.fn(), invitePlatformUser: jest.fn(), deactivatePlatformUser: jest.fn(), resendPlatformInvite: jest.fn(),
  platformLogin: jest.fn(), platformLogout: jest.fn(), platformMe: jest.fn(),
  priceBook: jest.fn(async () => ({ local_monthly: 150000, modules: {}, unit_prices: { 'asistente_whatsapp.pedido_asistente': 500 }, on_exhausted: 'cobrar',
    whatsapp_plans: [{ key: 'inicial', name: 'Inicial', monthly_price: 50000, included: { pedido_asistente: 100 } }], recharge_packs: [] })),
  organizationCredits: jest.fn(() => new Promise(() => undefined)), grantCredits: jest.fn(),
  organizationModules: jest.fn(() => new Promise(() => undefined)), organizationUsage: jest.fn(() => new Promise(() => undefined)), changeOrganizationModules: jest.fn(),
}))

// Plan Y4: el panel de soporte de la ficha tiene sus propias pruebas; aquí se queda leyendo.
jest.mock('@/lib/services/core/support', () => ({ ...jest.requireActual('@/lib/services/core/support'), organizationSupport: jest.fn(() => new Promise(() => undefined)) }))

const org = (over: Partial<Organization> = {}): Organization => ({
  id: 'o1', slug: 'burger-house', name: 'Burger House', legal_name: 'Burger House SAS', tax_id: '900.123.456-7', billing_email: 'pagos@burger.co', billing_contact: 'Gustavo',
  plan: 'pro', monthly_price: 599000, status: 'active', trial_ends: null, max_restaurants: 3, timezone: 'America/Bogota', suspended_at: null, suspended_reason: '', created_at: '2026-09-04T12:00:00Z',
  owner: { name: 'Gustavo Pérez', email: 'gustavo@burger.co', username: 'gustavo.perez', status: 'active' }, restaurants_count: 2, ...over,
})
beforeEach(() => { jest.clearAllMocks(); usePlatformStore.setState({ user: { id: 'u1', name: 'Ana', username: 'ana', email: 'ana@projectapp.co', role: 'admin' }, hydrated: true }) })

// Falla si la lista de clientes no muestra dueño, plan, precio, restaurantes usados frente al límite y estado, o si el
// filtro «Dueño sin activar» no aísla a quien no ha activado su cuenta (plan T0).
it('lista los clientes con su dueño, plan y estado, y filtra', async () => {
  jest.mocked(listOrganizations).mockResolvedValue([org(), org({ id: 'o2', slug: 'frisby', name: 'Frisby', status: 'trial', trial_ends: '2026-11-01', restaurants_count: 0, max_restaurants: 1, owner: { name: 'Dueña Frisby', email: 'd@frisby.co', username: 'duena.frisby', status: 'pending' } })])
  render(<OrganizationsView />)
  const bh = await screen.findByRole('row', { name: /Burger House/ })
  expect(bh).toHaveTextContent('Gustavo Pérez')
  expect(bh).toHaveTextContent('$ 599.000')
  expect(bh).toHaveTextContent('2 / 3')
  expect(bh).toHaveTextContent('Activa')
  const frisby = screen.getByRole('row', { name: /Frisby/ })
  expect(frisby).toHaveTextContent('En prueba')
  expect(frisby).toHaveTextContent('hasta 2026-11-01')
  expect(frisby).toHaveTextContent('sin activar')
  fireEvent.click(screen.getByRole('button', { name: /Dueño sin activar/ }))
  expect(screen.queryByRole('row', { name: /Burger House/ })).toBeNull()
  fireEvent.click(within(screen.getByRole('row', { name: /Frisby/ })).getByRole('button', { name: 'Más acciones de Frisby' }))
  fireEvent.click(screen.getByRole('menuitem', { name: 'Reenviar invitación al dueño' }))
  await waitFor(() => expect(resendOwnerInvite).toHaveBeenCalledWith('frisby'))
})

// Falla si el asistente deja pasar un slug inválido o reservado (el subdominio de la consola, `platform`, o su nombre
// viejo, `plataforma`), si no propone la dirección y el usuario del dueño, o si no manda al sistema propio exactamente lo
// del contrato.
it('da de alta un cliente en tres pasos', async () => {
  jest.mocked(createOrganization).mockResolvedValue(org({ slug: 'frisby' }))
  render(<NewOrganizationWizard />)
  fireEvent.change(screen.getByLabelText('Nombre de la organización'), { target: { value: 'Frisby Antioquia' } })
  expect(screen.getByLabelText('Dirección (slug)')).toHaveValue('frisby-antioquia')
  fireEvent.change(screen.getByLabelText('Razón social'), { target: { value: 'Frisby SA' } })
  fireEvent.change(screen.getByLabelText('NIT'), { target: { value: '860.000.000-1' } })
  fireEvent.change(screen.getByLabelText('Correo de facturación'), { target: { value: 'Pagos@Frisby.co' } })
  // Con el resto del paso completo, lo único que detiene el asistente es el slug reservado.
  fireEvent.change(screen.getByLabelText('Dirección (slug)'), { target: { value: 'platform' } })
  expect(screen.getByText('Ese nombre está reservado.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Siguiente' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Dirección (slug)'), { target: { value: 'plataforma' } })
  expect(screen.getByRole('button', { name: 'Siguiente' })).toBeDisabled()
  fireEvent.change(screen.getByLabelText('Dirección (slug)'), { target: { value: 'frisby' } })
  fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
  fireEvent.change(screen.getByLabelText('Nombre del dueño'), { target: { value: 'María López' } })
  expect(screen.getByLabelText('Usuario')).toHaveValue('maria.lopez')
  fireEvent.change(screen.getByLabelText('Correo del dueño'), { target: { value: 'maria@frisby.co' } })
  fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
  // Precios personalizados: 450.000 por local y el plan Inicial de WhatsApp.
  await waitFor(() => expect(screen.getByRole('option', { name: /Inicial/ })).toBeInTheDocument())
  fireEvent.click(screen.getByRole('radio', { name: /Personalizado/ }))
  fireEvent.change(screen.getByLabelText('Precio por local al mes (COP)'), { target: { value: '450000' } })
  fireEvent.change(screen.getByLabelText('Plan del asistente de WhatsApp'), { target: { value: 'inicial' } })
  fireEvent.change(screen.getByLabelText('Límite de restaurantes'), { target: { value: '2' } })
  fireEvent.change(screen.getByLabelText('En prueba hasta (opcional)'), { target: { value: '2026-11-01' } })
  fireEvent.click(screen.getByRole('button', { name: 'Crear cliente e invitar al dueño' }))
  await waitFor(() => expect(createOrganization).toHaveBeenCalledWith({
    name: 'Frisby Antioquia', slug: 'frisby', legal_name: 'Frisby SA', tax_id: '860.000.000-1', billing_email: 'pagos@frisby.co', billing_contact: '',
    plan: 'completo', monthly_price: 450000, max_restaurants: 2, trial_ends: '2026-11-01', timezone: 'America/Bogota', owner: { name: 'María López', email: 'maria@frisby.co', username: 'maria.lopez' },
    pricing: { mode: 'personalizado', local_monthly: 450000, whatsapp_plan: 'inicial', whatsapp: null },
  }))
  expect(replace).toHaveBeenCalledWith('/platform/clientes/frisby?nuevo=1')
})

// Falla si un slug ya usado no se explica, en vez de un error genérico.
it('explica cuando la dirección ya existe', async () => {
  jest.mocked(createOrganization).mockRejectedValue(new CoreError(409, 'slug_taken', 'Ya existe.'))
  render(<NewOrganizationWizard />)
  for (const [label, value] of [['Nombre de la organización', 'Frisby'], ['Razón social', 'Frisby SA'], ['NIT', '1'], ['Correo de facturación', 'a@b.co']]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
  fireEvent.change(screen.getByLabelText('Nombre del dueño'), { target: { value: 'Ana Ruiz' } })
  fireEvent.change(screen.getByLabelText('Correo del dueño'), { target: { value: 'ana@frisby.co' } })
  fireEvent.click(screen.getByRole('button', { name: 'Siguiente' }))
  await waitFor(() => expect(screen.getByRole('button', { name: 'Crear cliente e invitar al dueño' })).toBeEnabled())
  fireEvent.click(screen.getByRole('button', { name: 'Crear cliente e invitar al dueño' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('Ya existe un cliente con esa dirección')
})

// Falla si la ficha no muestra el estado del dueño, si suspender no pide confirmación, o si quien solo opera ve el botón
// de suspender.
it('la ficha suspende con confirmación y solo para quien administra', async () => {
  const detail: OrganizationDetail = { organization: org(), owner: org().owner!, restaurants: [{ id: 'r1', slug: 'poblado', name: 'Poblado' }], audit: [{ id: 'a1', action: 'organization.created', detail: {}, at: '2026-09-04T12:00:00Z', actor: { name: 'Ana' } }] }
  jest.mocked(getOrganization).mockResolvedValue(detail)
  const { unmount } = render(<OrganizationSheet slug="burger-house" />)
  expect(await screen.findByRole('heading', { name: 'Burger House' })).toBeInTheDocument()
  expect(screen.getByText('Poblado')).toBeInTheDocument()
  expect(screen.getByText('Cliente creado')).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: 'Suspender' }))
  expect(suspendOrganization).not.toHaveBeenCalled()
  fireEvent.click(within(screen.getByRole('dialog', { name: '¿Suspender a Burger House?' })).getByRole('button', { name: 'Suspender' }))
  await waitFor(() => expect(suspendOrganization).toHaveBeenCalledWith('burger-house', 'Suspendida desde la plataforma'))
  unmount()
  usePlatformStore.setState({ user: { id: 'u2', name: 'Op', username: 'op', email: 'op@projectapp.co', role: 'operator' } })
  render(<OrganizationSheet slug="burger-house" />)
  await screen.findByRole('heading', { name: 'Burger House' })
  expect(screen.queryByRole('button', { name: 'Suspender' })).toBeNull()
})

// Falla si la ficha sin dueño bloquea la lectura de los datos del cliente y su historial.
it('WT-122 conserva Módulos e Historial cuando falta el dueño', async () => {
  const slug = 'cliente-sin-dueno'
  jest.mocked(getOrganization).mockResolvedValueOnce({
    organization: org({ slug, name: 'Cliente sin dueño', owner: null }), owner: null, restaurants: [],
    audit: [{ id: 'a1', action: 'organization.updated', detail: {}, at: '2026-09-04T12:00:00Z', actor: null }],
  })

  render(<OrganizationSheet slug={slug} />)

  expect(await screen.findByRole('heading', { name: 'Cliente sin dueño' })).toBeVisible()
  expect(screen.getByText('Sin dueño activo', { exact: true })).toBeVisible()
  expect(screen.getByRole('region', { name: 'Módulos' })).toBeVisible()
  expect(organizationModules).toHaveBeenCalledWith(slug)
  expect(screen.getByRole('heading', { name: 'Historial' })).toBeVisible()
  expect(screen.getByText('Datos o plan actualizados', { exact: true })).toBeVisible()
  expect(screen.queryByRole('button', { name: /Reenviar invitación|Restablecer su contraseña/ })).toBeNull()
})

// Falla si la ficha pierde los datos del dueño o deja de enviar su acción al cliente abierto.
it.each([
  ['active', 'Activa', 'Restablecer su contraseña'],
  ['pending', 'Invitación pendiente', 'Reenviar invitación'],
] as const)('WT-122 conserva los datos y la acción del dueño %s', async (status, estado, accion) => {
  const owner = { name: 'Dueña de prueba', username: 'duena.prueba', email: 'duena@example.test', status }
  const cliente = org({ owner })
  jest.mocked(getOrganization).mockResolvedValue({ organization: cliente, owner, restaurants: [], audit: [] })

  render(<OrganizationSheet slug={cliente.slug} />)

  const panel = within((await screen.findByRole('heading', { name: 'Dueño' })).parentElement!)
  for (const dato of [owner.name, owner.username, owner.email, estado]) {
    expect(panel.getByText(dato, { exact: true })).toBeVisible()
  }
  fireEvent.click(panel.getByRole('button', { name: accion }))
  await waitFor(() => expect(resendOwnerInvite).toHaveBeenCalledWith(cliente.slug))
  expect(await screen.findByText('Correo enviado a duena@example.test.')).toBeVisible()
})

const inventoryModule = { key: 'inventario', active: true, source: 'plan', starts: null, ends: null, limits: null, price: null, notes: '' } as const
const inventoryModules: OrganizationModules = {
  plan: 'completo',
  plans: [{ key: 'completo', name: 'Completo' }],
  catalog: [{ key: 'inventario', name: 'Inventario', depends: [], units: [], required: false, available: true }],
  organization: [inventoryModule],
  restaurants: [{ id: 7, name: 'Poblado', modules: [inventoryModule] }],
}

const disabledInventory: OrganizationModules = {
  ...inventoryModules,
  restaurants: [{ id: 7, name: 'Poblado', modules: [{ ...inventoryModule, active: false, source: 'restaurant' }] }],
}

it('WT-126 actualiza Historial en la misma ficha tras guardar Módulos', async () => {
  const customer = org()
  const detail: OrganizationDetail = { organization: customer, owner: customer.owner ?? null, restaurants: [], audit: [] }
  const audit = [
    { id: '4', action: 'module_change', detail: { key: 'inventario', restaurant_id: 7, clear: true }, at: '2026-12-14T23:52:00Z', actor: null },
    { id: '3', action: 'module_change', detail: { key: 'asistente_menu', restaurant_id: null }, at: '2026-12-14T23:51:00Z', actor: null },
    { id: '2', action: 'module_change', detail: { key: 'inventario', restaurant_id: 7, active: false }, at: '2026-12-14T23:50:00Z', actor: null },
  ]
  const refreshed = Promise.withResolvers<OrganizationDetail>()
  jest.mocked(getOrganization).mockResolvedValueOnce(detail).mockReturnValueOnce(refreshed.promise)
  jest.mocked(organizationModules).mockResolvedValueOnce(inventoryModules)
  jest.mocked(changeOrganizationModules).mockResolvedValueOnce(disabledInventory)

  render(<OrganizationSheet slug={customer.slug} />)
  const toggle = await screen.findByRole('switch', { name: 'Inventario · Poblado' })
  expect(screen.getByText('Sin movimientos.')).toBeVisible()
  fireEvent.click(toggle)
  expect(await screen.findByText('Inventario: apagado en Poblado.')).toBeVisible()
  expect(changeOrganizationModules).toHaveBeenCalledWith(customer.slug, { key: 'inventario', active: false, restaurant_id: 7 })
  await waitFor(() => expect(getOrganization).toHaveBeenNthCalledWith(2, customer.slug))
  const history = within(screen.getByRole('region', { name: 'Historial' }))
  expect(history.getByRole('status')).toHaveTextContent('Actualizando historial…')
  await act(async () => { refreshed.resolve({ ...detail, audit }) })

  const dates = audit.map(({ at }) => new Date(at).toLocaleString('es-CO', { dateStyle: 'medium', timeStyle: 'short' }))
  expect(history.getAllByRole('listitem').map((row) => row.textContent)).toEqual(dates.map((date) => 'module_change' + date))
  expect(history.queryByText('Sin movimientos.')).toBeNull()
})

it('WT-126 acota una respuesta tardía de Historial al cliente que se guardó', async () => {
  const customer = org()
  const detail: OrganizationDetail = { organization: customer, owner: customer.owner ?? null, restaurants: [], audit: [] }
  const witness = org({ id: 'o2', slug: 'cliente-b', name: 'Cliente B', owner: null })
  const pending = Promise.withResolvers<OrganizationDetail>()
  jest.mocked(getOrganization)
    .mockResolvedValueOnce(detail)
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce({ organization: witness, owner: null, restaurants: [], audit: [] })
  jest.mocked(organizationModules).mockResolvedValueOnce(inventoryModules)
  jest.mocked(changeOrganizationModules).mockResolvedValueOnce(disabledInventory)

  const { rerender } = render(<OrganizationSheet slug={customer.slug} />)
  fireEvent.click(await screen.findByRole('switch', { name: 'Inventario · Poblado' }))
  await waitFor(() => expect(getOrganization).toHaveBeenNthCalledWith(2, customer.slug))
  rerender(<OrganizationSheet slug={witness.slug} />)
  expect(await screen.findByRole('heading', { name: witness.name })).toBeVisible()
  await act(async () => {
    pending.resolve({
      ...detail, audit: [{ id: 'a2', action: 'module_change', at: '2026-12-14T23:50:00Z', detail: {}, actor: null }],
    })
  })

  expect(screen.getByRole('heading', { name: witness.name })).toBeVisible()
  expect(screen.getByText('Sin dueño activo')).toBeVisible()
  const history = within(screen.getByRole('region', { name: 'Historial' }))
  expect(history.getByText('Sin movimientos.')).toBeVisible()
  expect(history.queryByText('module_change')).toBeNull()
})

it('WT-126 conserva Historial si falla el guardado y avisa si falla la lectura posterior', async () => {
  const customer = org()
  jest.mocked(getOrganization)
    .mockResolvedValueOnce({ organization: customer, owner: customer.owner ?? null, restaurants: [], audit: [] })
    .mockRejectedValueOnce(new Error('No se pudo actualizar el historial.'))
  jest.mocked(organizationModules).mockResolvedValueOnce(inventoryModules)
  jest.mocked(changeOrganizationModules)
    .mockRejectedValueOnce(new CoreError(409, 'module_dependency', 'Hay módulos activos que dependen de Inventario.'))
    .mockResolvedValueOnce(disabledInventory)

  render(<OrganizationSheet slug={customer.slug} />)
  const toggle = await screen.findByRole('switch', { name: 'Inventario · Poblado' })
  const modules = within(screen.getByRole('region', { name: 'Módulos' }))
  const history = within(screen.getByRole('region', { name: 'Historial' }))
  fireEvent.click(toggle)
  expect(await modules.findByRole('alert')).toHaveTextContent('Hay módulos activos que dependen de Inventario.')
  expect(toggle).toHaveAttribute('aria-checked', 'true')
  expect(getOrganization).toHaveBeenCalledTimes(1)
  expect(history.getByText('Sin movimientos.')).toBeVisible()

  fireEvent.click(toggle)
  expect(await history.findByRole('alert')).toHaveTextContent('No se pudo actualizar el historial.')
  expect(toggle).toHaveAttribute('aria-checked', 'false')
  expect(history.queryByText('Sin movimientos.')).toBeNull()
})

// Falla si el menú ofrece restablecer una cuenta ausente o pierde el acceso a la ficha desde la lista.
it('WT-122 conserva las acciones del cliente sin ofrecer acciones de dueño', async () => {
  const cliente = org({ slug: 'cliente-sin-dueno', name: 'Cliente sin dueño', owner: null })
  jest.mocked(listOrganizations).mockResolvedValueOnce([cliente])
  render(<OrganizationsView />)

  const fila = await screen.findByRole('row', { name: /Cliente sin dueño/ })
  fireEvent.click(within(fila).getByRole('button', { name: 'Más acciones de Cliente sin dueño' }))
  expect(screen.getByRole('menuitem', { name: 'Abrir su Waiter' })).toBeVisible()
  expect(screen.queryByRole('menuitem', { name: /invitación|contraseña/ })).toBeNull()
  fireEvent.click(within(fila).getByRole('button', { name: 'Ver' }))
  expect(push).toHaveBeenCalledWith('/platform/clientes/cliente-sin-dueno')
})

// Falla si invitar a alguien de ProjectApp no propone su usuario o no manda nombre, correo, usuario y rol.
it('invita a gente de ProjectApp', async () => {
  jest.mocked(listPlatformTeam).mockResolvedValue([{ id: 'u1', name: 'Ana', username: 'ana', email: 'ana@projectapp.co', role: 'admin', status: 'active' }])
  jest.mocked(invitePlatformUser).mockResolvedValue({ id: 'u3', name: 'Luis Gómez', username: 'luis.gomez', email: 'luis@projectapp.co', role: 'operator', status: 'pending' })
  render(<PlatformTeamView />)
  await screen.findByRole('row', { name: /Ana/ })
  fireEvent.click(screen.getByRole('button', { name: /Nueva persona/ }))
  const dialog = screen.getByRole('dialog', { name: 'Nueva persona de ProjectApp' })
  fireEvent.change(within(dialog).getByLabelText('Nombre'), { target: { value: 'Luis Gómez' } })
  expect(within(dialog).getByLabelText('Usuario')).toHaveValue('luis.gomez')
  fireEvent.change(within(dialog).getByLabelText('Correo'), { target: { value: 'luis@projectapp.co' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Invitar' }))
  await waitFor(() => expect(invitePlatformUser).toHaveBeenCalledWith({ name: 'Luis Gómez', email: 'luis@projectapp.co', username: 'luis.gomez', role: 'operator' }))
  expect(await screen.findByRole('status')).toHaveTextContent('Invitamos a Luis Gómez')
})
