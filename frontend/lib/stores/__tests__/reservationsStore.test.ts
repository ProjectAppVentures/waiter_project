import { createReservation, getAvailableTables, getTimeline, setReservationState, type AvailableTable, type ReservationDetail } from '@/lib/services/reservations'
import { useAuthStore } from '@/lib/stores/authStore'
import { useReservationsStore } from '@/lib/stores/reservationsStore'

jest.mock('@/lib/services/reservations', () => ({ ...jest.requireActual('@/lib/services/reservations'), getTimeline: jest.fn(), createReservation: jest.fn(), getAvailableTables: jest.fn(), setReservationState: jest.fn() }))
const m = getTimeline as jest.Mock

const table = (id: number, floorId: number) => ({ id, tableNumber: id, name: `Mesa ${id}`, seats: 4, floorId, reservations: [] })
const timeline = { date: '2030-10-15', slots: [], floors: [{ id: 1, name: 'Salón' }, { id: 2, name: 'Terraza' }], tables: [table(10, 1), table(20, 2)] }
const store = () => useReservationsStore.getState()

beforeEach(() => {
  m.mockReset(); m.mockResolvedValue(timeline)
  jest.mocked(createReservation).mockReset()
  jest.mocked(getAvailableTables).mockReset()
  jest.mocked(setReservationState).mockReset()
  useReservationsStore.setState({ ...useReservationsStore.getInitialState(), date: '2030-10-15' }, true)
})

// Falla si volver a pedir la grilla por el cambio de piso que hace la propia carga: al abrir Reservas se pedía sin piso,
// se fijaba el primero y ese cambio disparaba una segunda petición en serie (la página tardaba el doble).
it('shows the first floor from the first request without asking again', async () => {
  await store().load(7)
  expect(store().floorId).toBe(1)
  expect(store().timeline?.tables.map((t) => t.id)).toEqual([10]) // solo el primer piso, sin mezclar la terraza
  await store().load(7) // el efecto de la página se vuelve a disparar porque cambió el piso
  expect(m).toHaveBeenCalledTimes(1)
})

// Falla si dos cargas iguales a la vez (el modo desarrollo de React ejecuta cada efecto dos veces) hacen dos peticiones.
it('does not repeat a request that is already in flight', async () => {
  await Promise.all([store().load(7), store().load(7)])
  expect(m).toHaveBeenCalledTimes(1)
})

// Falla si una recarga a propósito (tras crear una reserva o cambiar su estado) se salta por creer que ya está, o si al
// volver a Reservas se muestra la grilla vieja: otro terminal pudo crear o cambiar reservas entre visitas.
it('reloads when forced and on the next visit', async () => {
  await store().load(7)
  await store().load(7, true)
  expect(m).toHaveBeenCalledTimes(2)
  store().forget() // se sale de Reservas
  await store().load(7)
  expect(m).toHaveBeenCalledTimes(3)
})

// Falla si cambiar de piso o de fecha no pide la grilla nueva.
it('asks again when the floor or the date changes', async () => {
  await store().load(7)
  store().setFloor(2); await store().load(7)
  store().setDate('2030-10-16'); await store().load(7)
  expect(m).toHaveBeenCalledTimes(3)
  expect(m).toHaveBeenLastCalledWith(7, '2030-10-16', 2)
})

// Hallazgos de la segunda revisión con Codex.
// Falla si volver a una fecha ya cargada mientras la otra aún llega deja la grilla de la otra fecha: la vuelta se
// saltaba por «ya cargada» y la respuesta lenta de la otra fecha se instalaba debajo de la fecha elegida.
it('never shows the timeline of a date that is no longer selected', async () => {
  const dayA = { ...timeline, date: '2030-10-15' }, dayB = { ...timeline, date: '2030-10-16', tables: [table(99, 1)] }
  m.mockResolvedValueOnce(dayA)
  await store().load(7)                                    // A cargada
  let answerB: (t: typeof dayB) => void = () => undefined
  m.mockReturnValueOnce(new Promise((resolve) => { answerB = resolve }))
  store().setDate('2030-10-16'); const pendingB = store().load(7)   // B, lenta
  m.mockResolvedValueOnce({ ...dayA, tables: [table(10, 1)] }) // con el piso ya elegido, el servidor devuelve solo el suyo
  store().setDate('2030-10-15'); await store().load(7)     // vuelta a A
  answerB(dayB); await pendingB                            // B llega tarde
  expect(store().date).toBe('2030-10-15')
  expect(store().timeline?.tables.map((t) => t.id)).toEqual([10]) // la de A, no la mesa 99 de B
})

// Falla si una respuesta que llega después de salir de Reservas restaura «ya cargado» y la visita siguiente no pide
// datos frescos (otro terminal pudo cambiar reservas entre medio).
it('asks again on the next visit even if the last request finished after leaving', async () => {
  let answer: (t: typeof timeline) => void = () => undefined
  m.mockReturnValueOnce(new Promise((resolve) => { answer = resolve }))
  const pending = store().load(7)
  store().forget()                                         // se sale con la petición en vuelo
  answer(timeline); await pending
  await store().load(7)                                    // se vuelve
  expect(m).toHaveBeenCalledTimes(2)
})

// Falla si una respuesta o una recarga tardía reinstala el piso de A1 después de abrir A2.
it('conserva la fecha y la grilla de A2 aunque la consulta o recarga de A1 llegue tarde', async () => {
  await store().load(7)
  store().setFloor(2)
  let answerA1: (result: typeof timeline) => void = () => undefined
  m.mockReturnValueOnce(new Promise((resolve) => { answerA1 = resolve }))
  const pendingA1 = store().load(7)

  const timelineA2 = { ...timeline, floors: [{ id: 30, name: 'Salón A2' }], tables: [table(50, 30)] }
  m.mockResolvedValueOnce(timelineA2)
  await store().load(8)
  await store().load(7, true)
  answerA1({ ...timeline, tables: [table(20, 2)] })
  await pendingA1

  expect(m).toHaveBeenCalledTimes(3)
  expect(m).toHaveBeenLastCalledWith(8, '2030-10-15', null)
  expect(store()).toMatchObject({ configId: 8, date: '2030-10-15', floorId: 30, timeline: timelineA2 })
})

// Falla si el guardado o el error de una reserva de A1 modifica los datos visibles de A2.
it('ignora los resultados tardíos de guardar y cambiar estado en A1', async () => {
  await store().load(7)
  store().openWizard()
  store().setDraft({ date: '2030-10-17', timeStart: 16, tableIds: [10] })
  const created = { id: 51 } as ReservationDetail
  let finishCreate: (value: ReservationDetail) => void = () => undefined
  let failState: (reason: Error) => void = () => undefined
  jest.mocked(createReservation).mockReturnValueOnce(new Promise((resolve) => { finishCreate = resolve }))
  jest.mocked(setReservationState).mockReturnValueOnce(new Promise((_resolve, reject) => { failState = reject }))
  const pendingCreate = store().create(7)
  const pendingState = store().changeState(51, 'seated', 7)

  const date = '2030-10-18'
  const timelineA2 = { ...timeline, date, floors: [{ id: 30, name: 'Salón A2' }], tables: [table(50, 30)] }
  store().setDate(date)
  m.mockResolvedValueOnce(timelineA2)
  await store().load(8)
  jest.mocked(setReservationState).mockRejectedValueOnce(new Error('Aviso de A2'))
  await store().changeState(61, 'seated', 8)

  finishCreate(created)
  failState(new Error('Error anterior de A1'))
  await expect(pendingCreate).resolves.toBeNull()
  await pendingState

  expect(m).toHaveBeenCalledTimes(2)
  expect(store()).toMatchObject({
    configId: 8, date, timeline: timelineA2, error: 'Aviso de A2', open: false, busy: false,
  })
})

// Falla si guardar o cambiar estado en la sede vigente deja de actualizar su fecha y su grilla.
it('actualiza las reservas y comunica los errores de la sede vigente', async () => {
  m.mockImplementation(async (_configId, date) => ({ ...timeline, date }))
  useAuthStore.setState({ restaurant: { id: 7, name: 'A1' }, session: { id: 71, configId: 7, state: 'opened' } })
  await store().load(7)
  const date = '2030-10-17'
  const created = { id: 51 } as ReservationDetail
  store().openWizard()
  store().setDraft({ date, timeStart: 16, tableIds: [10] })
  jest.mocked(createReservation).mockResolvedValueOnce(created)
  await expect(store().create(7)).resolves.toBe(created)
  expect(store()).toMatchObject({ configId: 7, date, open: false, busy: false })

  jest.mocked(setReservationState).mockResolvedValueOnce(true)
  await store().changeState(created.id, 'seated', 7)
  expect(m).toHaveBeenCalledTimes(3)
  expect(m).toHaveBeenLastCalledWith(7, date, 1)
  expect(store().timeline?.date).toBe(date)

  jest.mocked(setReservationState).mockRejectedValueOnce(new Error('No se pudo actualizar'))
  await store().changeState(created.id, 'cancelled', 7)
  expect(store().error).toBe('No se pudo actualizar')
  useAuthStore.setState({ restaurant: null, session: null })
})

// Falla si la consulta anterior quita el estado de carga de A2 o muestra el error de otra sede.
it('WT-112 conserva la carga de disponibilidad y comunica el error de la sede activa', async () => {
  await store().load(7)
  store().setDraft({ date: '2030-10-15', timeStart: 16 })
  let failA1!: (error: Error) => void
  let failA2!: (error: Error) => void
  jest.mocked(getAvailableTables)
    .mockReturnValueOnce(new Promise<AvailableTable[]>((_resolve, reject) => { failA1 = reject }))
    .mockReturnValueOnce(new Promise<AvailableTable[]>((_resolve, reject) => { failA2 = reject }))
  const pendingA1 = store().loadTables(7)
  await store().load(8)
  const pendingA2 = store().loadTables(8)

  failA1(new Error('Consulta anterior de A1'))
  await pendingA1
  expect(store()).toMatchObject({ configId: 8, busy: true, error: null })

  failA2(new Error('No se pudo consultar A2'))
  await pendingA2
  expect(store()).toMatchObject({ configId: 8, busy: false, error: 'No se pudo consultar A2' })
})
