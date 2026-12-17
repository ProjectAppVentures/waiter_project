import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'

import { TopBar } from '@/components/kit/TopBar'
import type { Notification } from '@/lib/domain/notifications'
import { messages } from '@/lib/i18n/messages'
import { listNotifications, markAllRead, markRead, requestIngredient } from '@/lib/services/notifications'
import { useAuthStore } from '@/lib/stores/authStore'
import { useNotificationStore } from '@/lib/stores/notificationStore'
import { useToastStore } from '@/lib/stores/toastStore'

jest.mock('@/lib/services/notifications', () => ({
  ...jest.requireActual('@/lib/services/notifications'),
  listNotifications: jest.fn(),
  markAllRead: jest.fn(async () => 2),
  markRead: jest.fn(),
  requestIngredient: jest.fn(),
}))
jest.mock('@/lib/services/employees', () => ({}))
jest.mock('@/lib/services/session', () => ({}))
jest.mock('@/lib/services/cashRegister', () => ({}))

const wrap = () => render(<NextIntlClientProvider locale="es" messages={messages}><TopBar active="dashboard" role="waiter" userName="Ana" onOpenSettings={() => undefined} /></NextIntlClientProvider>)
const stock: Notification = { id: 4, kind: 'inventory', title: 'Stock bajo', body: 'Salmón: quedan 1 kg', resModel: 'product.product', resId: 7, action: 'request_ingredient', actionDone: false, read: false, at: '2026-09-06 11:00:00' }
const dish: Notification = { id: 3, kind: 'kitchen', title: 'Plato listo para servir', body: 'Pollo · Mesa A8', resModel: 'pos.order', resId: 40, action: 'serve', actionDone: false, read: false, at: '2026-09-06 10:00:00' }

beforeEach(() => {
  // El sondeo vive en el armazón (useNotificationAlerts), no en el popover: aquí se siembra el centro
  // igual que lo dejaría una vuelta del sondeo, y se comprueba la campana y el popover.
  jest.clearAllMocks()
  useToastStore.setState({ toasts: [] })
  useAuthStore.setState({ user: { uid: 2, name: 'Ana', companyId: 1, role: 'waiter' }, session: { id: 16, configId: 1, state: 'opened' } })
  useNotificationStore.setState({ items: [stock, dish] })
  jest.mocked(listNotifications).mockResolvedValue([stock, dish])
})

// Falla si la campana pierde el punto de no leídas, el popover sus pestañas, o "Marcar todas como leídas" no lo apaga en el servidor.
it('bell shows unread count, the popover filters by tab and marks all as read', async () => {
  wrap()
  await waitFor(() => expect(screen.getByRole('button', { name: 'Notificaciones, 2 sin leer' })).toBeInTheDocument())
  await userEvent.click(screen.getByRole('button', { name: /Notificaciones/ }))
  const popover = screen.getByRole('dialog', { name: 'Notificaciones' })
  expect(popover).toHaveTextContent('Stock bajo')
  expect(popover).toHaveTextContent('Mesa A8')
  await userEvent.click(screen.getByRole('tab', { name: 'Cocina' }))
  expect(within(popover).getByRole('link', { name: 'Ir a entregarlo' })).toHaveAttribute('href', '/salon?pedido=40')
  expect(popover).not.toHaveTextContent('Stock bajo')
  await userEvent.click(screen.getByRole('button', { name: 'Marcar todas como leídas' }))
  expect(markAllRead).toHaveBeenCalled()
  expect(screen.getByRole('button', { name: 'Notificaciones, 0 sin leer' })).toBeInTheDocument()
})

// Falla si "Solicitar ingredientes" no crea la compra ni pasa a "Ya solicitado", o si un aviso ya atendido lo vuelve a ofrecer.
it('request ingredients creates the purchase and flips to already requested', async () => {
  ;(requestIngredient as jest.Mock).mockResolvedValueOnce({ purchaseId: 77, name: 'P00012', partnerName: 'Pesquera', qty: 19 })
  wrap()
  await userEvent.click(await screen.findByRole('button', { name: 'Notificaciones, 2 sin leer' }))
  await userEvent.click(screen.getByRole('button', { name: 'Solicitar ingredientes' }))
  expect(await screen.findByText('Ya solicitado')).toBeInTheDocument()
  expect(requestIngredient).toHaveBeenCalledWith(7)
  expect(useToastStore.getState().toasts[0].title).toBe('¡Solicitud enviada!')
})


// Falla si la campana no permite leer por teclado un aviso puntual y reducir sólo ese pendiente.
it('WT-135 marca un aviso individual desde la campana', async () => {
  jest.mocked(markRead).mockResolvedValueOnce(true)
  wrap()
  await userEvent.click(await screen.findByRole('button', { name: 'Notificaciones, 2 sin leer' }))
  await screen.findByRole('button', { name: 'Solicitar ingredientes' })
  jest.mocked(listNotifications).mockResolvedValue([{ ...stock, read: true }, dish])
  const read = screen.getByRole('button', { name: 'Marcar como leído Stock bajo' })
  read.focus()
  await userEvent.keyboard('{Enter}')
  await waitFor(() => expect(markRead).toHaveBeenCalledWith([stock.id]))
  expect(await screen.findByRole('button', { name: 'Notificaciones, 1 sin leer' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Marcar como leído Plato listo para servir' })).toBeInTheDocument()
})


// Falla si la campana descuenta una lectura que el servidor rechazó o si se pierde la opción de reintento.
it('conserva el aviso pendiente cuando falla la escritura', async () => {
  jest.mocked(markRead).mockRejectedValueOnce(new Error('Sin conexión'))
  wrap()
  await userEvent.click(await screen.findByRole('button', { name: 'Notificaciones, 2 sin leer' }))
  await userEvent.click(screen.getByRole('button', { name: 'Marcar como leído Stock bajo' }))
  await waitFor(() => expect(useToastStore.getState().toasts[0]?.title).toBe('No pudimos marcar el aviso como leído'))
  expect(screen.getByRole('button', { name: 'Notificaciones, 2 sin leer' })).toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Marcar como leído Stock bajo' })).toBeEnabled()
})

// Falla si un listado anterior puede deshacer una lectura confirmada de la misma cuenta.
it('conserva la lectura confirmada cuando llega una lista vieja', async () => {
  let respond!: (items: Notification[]) => void
  jest.mocked(listNotifications).mockImplementationOnce(() => new Promise(resolve => { respond = resolve }))
  const stale = useNotificationStore.getState().refresh()
  jest.mocked(markRead).mockResolvedValueOnce(true)
  await useNotificationStore.getState().markRead([stock.id])
  respond([stock, dish])
  await stale
  expect(useNotificationStore.getState().items).toEqual([{ ...stock, read: true }, dish])
  expect(useNotificationStore.getState().unread()).toBe(1)
})

// Falla si una lectura pendiente de la primera cuenta altera la lista o el conteo de la siguiente.
it('descarta una respuesta de la cuenta anterior después de cambiar de identidad', async () => {
  let respond!: (items: Notification[]) => void
  jest.mocked(listNotifications).mockImplementationOnce(() => new Promise(resolve => { respond = resolve }))
  const stale = useNotificationStore.getState().refresh()
  useAuthStore.setState({ user: { uid: 8, name: 'Otra cuenta', companyId: 1, role: 'waiter' } })
  expect(useNotificationStore.getState().items).toEqual([])
  const own = { ...dish, id: 12, title: 'Sólo de la cuenta nueva' }
  jest.mocked(listNotifications).mockResolvedValue([own])
  await useNotificationStore.getState().refresh()
  respond([stock, dish])
  await stale
  expect(useNotificationStore.getState().items).toEqual([own])
  expect(useNotificationStore.getState().headId).toBe(own.id)
})
