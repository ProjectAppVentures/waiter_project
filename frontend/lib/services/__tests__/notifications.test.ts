import { useAuthStore } from '@/lib/stores/authStore'
import { useNotificationStore } from '@/lib/stores/notificationStore'
import { coreFetch } from '@/lib/services/core/http'
jest.mock('@/lib/services/core/http', () => ({ ...jest.requireActual('@/lib/services/core/http'), coreFetch: jest.fn() }))
const m = jest.mocked(coreFetch)
beforeEach(() => m.mockReset())
import { listNotifications, markAllRead, markRead, requestIngredient } from '@/lib/services/notifications'
jest.mock('@/lib/services/core/catalogBridge', () => ({ currentRestaurantId: () => 1 }))
// Falla si los avisos pierden su acción, lectura o fecha.
it('lee los avisos de la sesión propia', async () => {
 m.mockResolvedValue({ notifications: [{ id: '4', kind: 'inventory', title: 'Stock bajo', body: 'Salmón', action: 'request_ingredient', action_done: false, read: false, created_at: '2026-10-02T12:00:00Z' }] })
 expect((await listNotifications(7))[0]).toMatchObject({ id: 4, action: 'request_ingredient', read: false, at: '2026-10-02T12:00:00Z' })
 expect(m).toHaveBeenCalledWith('notifications?limit=50')
})
// Falla si el aviso de un plato listo pierde el pedido que Mesas debe abrir.
it('traslada el ID del pedido del aviso de cocina al enlace de entrega', async () => {
 const ready = {
   id: 5, kind: 'kitchen', title: 'Plato listo para servir', body: 'Pollo · Mesa 1',
   action: 'serve', action_done: false, read: false, created_at: '2026-10-02T12:00:00Z',
 }
 m.mockResolvedValue({ notifications: [{ ...ready, order_id: 40 }, { ...ready, id: 6 }] })
 const notices = await listNotifications()
 expect(notices).toMatchObject([
   { id: 5, resModel: 'pos.order', resId: 40 },
   { id: 6, resModel: null, resId: null },
 ])
})
// Falla si marcar como leído solo cambia el dispositivo.
it('marca los avisos en el servidor', async () => {
 m.mockResolvedValue({ ok: true }); await markAllRead(); await markRead([4, 5])
 expect(m.mock.calls).toEqual([['notifications/read_all', { method: 'POST' }], ['notifications/4/read', { method: 'POST' }], ['notifications/5/read', { method: 'POST' }]])
})
// Falla si solicitar ingredientes usa otra sede o pierde la cantidad solicitada.
it('solicita el ingrediente en la sede activa', async () => {
 m.mockResolvedValue({ request: { id: 9, supplier_name: 'Proveedor', lines: [{ ingredient_id: 7, qty: 4 }] } })
 await expect(requestIngredient(7)).resolves.toMatchObject({ purchaseId: 9, partnerName: 'Proveedor', qty: 4 })
 expect(m).toHaveBeenCalledWith('inventory/requests', { method: 'POST', body: { restaurant_id: 1, ingredient_id: 7, qty: undefined } })
})


it('WT-135 concilia un error temprano después de que otro aviso se confirma', async () => {
  const first = { id: 4, kind: 'system', title: 'Primero', read: false }
  const second = { id: 5, kind: 'system', title: 'Segundo', read: false }
  const failure = new Error('El primer aviso no se pudo marcar')
  let confirmLater!: () => void
  m.mockImplementation((path) => {
    if (path === 'notifications/4/read') return Promise.reject(failure)
    if (path === 'notifications/5/read') {
      return new Promise(resolve => { confirmLater = () => resolve({ ok: true }) })
    }
    // Un listado atrasado todavía no refleja la escritura que sí se confirmó.
    return Promise.resolve({ notifications: [second, first] })
  })
  useAuthStore.setState({ user: { uid: 2, name: 'Ana', companyId: 1, role: 'admin' } })
  const store = useNotificationStore.getState()
  await store.refresh()
  m.mockClear()

  const completion = expect(store.markRead([4, 5])).rejects.toBe(failure)
  await new Promise(resolve => setTimeout(resolve, 0))
  const pathsBeforeConfirmation = m.mock.calls.map(([path]) => path)
  confirmLater()
  await completion

  expect(pathsBeforeConfirmation).toEqual(['notifications/4/read', 'notifications/5/read'])
  expect(m.mock.calls.map(([path]) => path)).toEqual([
    'notifications/4/read', 'notifications/5/read', 'notifications?limit=50',
  ])
  expect(useNotificationStore.getState().items).toMatchObject([{ id: 5, read: true }, { id: 4, read: false }])
  expect(useNotificationStore.getState().unread()).toBe(1)
})
