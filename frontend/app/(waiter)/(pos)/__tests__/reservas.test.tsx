import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import ReservasPage from '../reservas/page'
import { messages } from '@/lib/i18n/messages'
import { useIdentity } from '@/lib/hooks/useIdentity'
import { createReservation, type ReservationDetail } from '@/lib/services/reservations'
import { getOpenSession } from '@/lib/services/session'
import { useAuthStore } from '@/lib/stores/authStore'
import { useReservationsStore } from '@/lib/stores/reservationsStore'

jest.mock('@/lib/hooks/useIdentity', () => ({ useIdentity: jest.fn() }))
jest.mock('@/lib/services/reservations', () => ({
  ...jest.requireActual('@/lib/services/reservations'),
  createReservation: jest.fn(),
}))
jest.mock('@/lib/services/session', () => ({ getOpenSession: jest.fn(), logout: jest.fn() }))
jest.mock('@/lib/stores/catalogStore', () => ({ useCatalogStore: (select: (s: unknown) => unknown) => select({ catalog: { floors: [], settings: { configId: 1 } } }) }))
jest.mock('@/components/reservations/ReservationDetailModal', () => ({ ReservationDetailModal: () => null }))
jest.mock('@/components/reservations/ReservationWizard', () => ({ ReservationWizard: () => null }))
jest.mock('@/components/settings/ReservationHoursForm', () => ({ ReservationHoursForm: ({ configId }: { configId: number }) => <p>Formulario del horario {configId}</p> }))

const day = '2026-10-02'
const a1 = { id: 1, name: 'A1' }
const a2 = { id: 2, name: 'A2' }
const previousFloor = 11
const a2Floor = 21
const timelinePath = '/experience/api/pos/v1/reservations/timeline'
const floorError = { error: 'not_found', message: 'No encontramos el piso.' }
const reply = (status: number, body: unknown) => ({ ok: status < 400, status, text: async () => JSON.stringify(body) })
const fetchMock = jest.fn()
const originalFetch = global.fetch
const page = () => render(<NextIntlClientProvider locale="es" messages={messages}><ReservasPage /></NextIntlClientProvider>)

beforeEach(() => {
  localStorage.clear()
  jest.clearAllMocks()
  useAuthStore.setState({
    user: { uid: 1, name: 'Laura', companyId: 1, role: 'owner' },
    restaurant: a1,
    session: { id: 101, configId: a1.id, state: 'opened' },
  })
  useReservationsStore.setState({ ...useReservationsStore.getInitialState(), date: day }, true)
  fetchMock.mockReset().mockResolvedValue(reply(200, { date: day, slots: [], floors: [], tables: [] }))
  global.fetch = fetchMock as unknown as typeof fetch
})

afterEach(() => {
  global.fetch = originalFetch
  localStorage.clear()
})

// Falla si el horario de reservas deja de configurarse desde Reservas (se movió desde Configuración) o si alguien que no
// es administrador puede abrirlo.
it('el administrador configura el horario desde Reservas; el resto no lo ve', async () => {
  jest.mocked(useIdentity).mockReturnValue({ name: 'Laura', firstName: 'Laura', role: 'admin', owner: false })
  const { unmount } = page()
  await waitFor(() => expect(useReservationsStore.getState().loadedKey).toBe(`1|${day}|`))
  fireEvent.click(screen.getByRole('button', { name: 'Horario' }))
  expect(screen.getByRole('dialog', { name: 'Horario de reservas' })).toHaveTextContent('Formulario del horario 1')
  unmount()
  jest.mocked(useIdentity).mockReturnValue({ name: 'Sofía', firstName: 'Sofía', role: 'waiter', owner: false })
  page()
  await waitFor(() => expect(useReservationsStore.getState().loadedKey).toBe(`1|${day}|`))
  expect(screen.queryByRole('button', { name: 'Horario' })).not.toBeInTheDocument()
})

function timelineFor(restaurantId: number, date: string, floorId: number | null) {
  const floors = restaurantId === a1.id
    ? [{ id: 10, name: 'Salón A1' }, { id: previousFloor, name: 'Terraza A1' }]
    : [{ id: a2Floor, name: 'Salón A2' }]
  const slots = [{ time: 15, label: '15:00', past: false }, { time: 15.5, label: '15:30', past: false }]
  const tables = floors.filter((floor) => floorId === null || floor.id === floorId).map((floor) => {
    const id = floor.id * 10
    const site = restaurantId === a1.id ? a1 : a2
    return {
      id, table_number: 1, name: 'Mesa 1', seats: 4, floor_id: floor.id, floor_name: floor.name, shape: 'round',
      reservations: [{
        id, name: 'RV' + id, customer_name: 'Testigo ' + site.name, people: 2, baby_chair: false, state: 'confirmed',
        date, time_start: 15, time_end: 16, label: '15:00', time_label: '15:00 – 16:00',
        table_id: id, table_number: 1, floor_id: floor.id, floor_name: floor.name,
      }],
    }
  })
  return { date, floors, slots, tables }
}

// Falla si volver a Reservas en A2 pierde la fecha elegida o solicita el piso que quedó seleccionado en A1.
it('consulta A2 en la misma fecha al cambiar de sede con un piso de A1 elegido', async () => {
  jest.mocked(useIdentity).mockReturnValue({ name: 'Laura', firstName: 'Laura', role: 'admin', owner: true })
  jest.mocked(getOpenSession).mockResolvedValue({ id: 202, configId: a2.id, state: 'opened' })
  const exchanges: { url: string; restaurantId: number; status: number; error: typeof floorError | null }[] = []
  fetchMock.mockImplementation(async (url: string) => {
    const request = new URL(url, 'https://waiter.ejemplo.co')
    if (request.pathname !== timelinePath) throw new Error(`Solicitud inesperada: ${url}`)
    const restaurantId = Number(request.searchParams.get('restaurant_id'))
    const date = request.searchParams.get('date') ?? ''
    const floor = request.searchParams.get('floor_id')
    const floorId = floor === null ? null : Number(floor)
    const data = timelineFor(restaurantId, date, floorId)
    const error = floorId !== null && !data.floors.some((item) => item.id === floorId) ? floorError : null
    const status = error ? 404 : 200
    exchanges.push({ url, restaurantId, status, error })
    return reply(status, error ?? data)
  })

  const visitA1 = page()
  const picker = await screen.findByRole('combobox', { name: 'Cambiar de piso' })
  fireEvent.change(picker, { target: { value: String(previousFloor) } })
  await waitFor(() => expect(useReservationsStore.getState().loadedKey).toBe(`1|${day}|${previousFloor}`))
  const selectedDate = (screen.getByLabelText(messages.reservations.day) as HTMLInputElement).value
  visitA1.unmount()

  await useAuthStore.getState().chooseRestaurant(null)
  await useAuthStore.getState().chooseRestaurant(a2)
  expect(getOpenSession).toHaveBeenLastCalledWith(a2.id)
  const visitA2 = page()
  await waitFor(() => expect(exchanges.find((item) => item.restaurantId === a2.id)).toBeDefined())
  await waitFor(() => expect(useReservationsStore.getState().loading).toBe(false))

  const visible = {
    date: (screen.getByLabelText(messages.reservations.day) as HTMLInputElement).value,
    alert: screen.queryByRole('alert')?.textContent ?? null,
    witness: screen.queryByRole('button', { name: /Testigo A2/ }) !== null,
  }
  fireEvent.click(screen.getByRole('button', { name: 'Horario' }))
  expect(screen.getByRole('dialog', { name: 'Horario de reservas' })).toHaveTextContent('Formulario del horario 2')
  expect({ firstA2: exchanges.find((item) => item.restaurantId === a2.id), visible }).toEqual({
    firstA2: {
      url: expect.stringMatching(new RegExp(`^${timelinePath}\\?restaurant_id=2&date=${selectedDate}(?:&floor_id=${a2Floor})?$`)),
      restaurantId: a2.id,
      status: 200,
      error: null,
    },
    visible: { date: selectedDate, alert: null, witness: true },
  })

  visitA2.unmount()
  jest.mocked(getOpenSession).mockResolvedValue({ id: 101, configId: a1.id, state: 'opened' })
  await useAuthStore.getState().chooseRestaurant(null)
  await useAuthStore.getState().chooseRestaurant(a1)
  page()
  expect(await screen.findByRole('button', { name: /Testigo A1/ })).toBeVisible()
  expect(screen.queryByRole('button', { name: /Testigo A2/ })).not.toBeInTheDocument()
  expect(screen.getByLabelText(messages.reservations.day)).toHaveValue(selectedDate)
})


// Falla si el guardado de A1 reescribe la fecha mientras el POS está en A2 con Reservas todavía desmontada.
it('conserva la primera consulta de A2 si el guardado de A1 termina entre las dos visitas', async () => {
  const selectedDate = '2026-10-04'
  const draftDate = '2026-10-08'
  jest.mocked(useIdentity).mockReturnValue({ name: 'Laura', firstName: 'Laura', role: 'admin', owner: true })
  jest.mocked(getOpenSession).mockResolvedValue({ id: 202, configId: a2.id, state: 'opened' })
  const requests: URLSearchParams[] = []
  fetchMock.mockImplementation(async (url: string) => {
    const request = new URL(url, 'https://waiter.ejemplo.co')
    if (request.pathname !== timelinePath) throw new Error('Solicitud inesperada: ' + url)
    const args = request.searchParams
    requests.push(args)
    const floor = args.get('floor_id')
    return reply(200, timelineFor(Number(args.get('restaurant_id')), args.get('date')!, floor === null ? null : Number(floor)))
  })
  const visitA1 = page()
  await screen.findByRole('button', { name: /Testigo A1/ })
  fireEvent.change(screen.getByLabelText(messages.reservations.day), { target: { value: selectedDate } })
  fireEvent.change(screen.getByRole('combobox', { name: 'Cambiar de piso' }), { target: { value: String(previousFloor) } })
  await waitFor(() => expect(useReservationsStore.getState().loadedKey).toBe('1|' + selectedDate + '|' + previousFloor))

  let finish!: (value: ReservationDetail) => void
  jest.mocked(createReservation).mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
  let pending!: Promise<ReservationDetail | null>
  act(() => {
    const store = useReservationsStore.getState()
    store.openWizard()
    store.setDraft({ date: draftDate, timeStart: 16, tableIds: [previousFloor * 10] })
    pending = store.create(a1.id)
  })
  expect(createReservation).toHaveBeenCalledWith(expect.objectContaining({ configId: a1.id, date: draftDate }), [])
  visitA1.unmount()
  await useAuthStore.getState().chooseRestaurant(null)
  await useAuthStore.getState().chooseRestaurant(a2)
  finish({ id: 401 } as ReservationDetail)
  await expect(pending).resolves.toBeNull()

  page()
  expect(await screen.findByRole('button', { name: /Testigo A2/ })).toBeVisible()
  const firstA2 = requests.find((params) => params.get('restaurant_id') === String(a2.id))
  expect(firstA2?.toString()).toBe('restaurant_id=2&date=' + selectedDate)
  expect(screen.getByLabelText(messages.reservations.day)).toHaveValue(selectedDate)
  expect(useReservationsStore.getState().floorId).toBe(a2Floor)
})
