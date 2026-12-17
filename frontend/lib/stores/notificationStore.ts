'use client'

import { create } from 'zustand'

import { productOf, unreadCount, type Notification } from '@/lib/domain/notifications'
import { captureCacheContext, isCurrentCacheContext, type CacheContext } from '@/lib/offline/cache'
import { listNotifications, markAllRead as markAllReadRequest, markRead as markReadRequest, PartialNotificationReadError, peekNotification } from '@/lib/services/notifications'
import { useAuthStore } from '@/lib/stores/authStore'

interface NotificationState {
  items: Notification[]
  // Sube con un aviso nuevo de cocina para que el salón relea los pedidos.
  kitchenPing: number
  refresh: () => Promise<void>
  // El latido sólo consulta el último aviso para decidir si hay que releer.
  poll: () => Promise<void>
  markAllRead: () => Promise<void>
  markRead: (ids: number[]) => Promise<void>
  headId: number
  setActionDone: (productId: number) => void
  unread: () => number
}

interface NotificationContext {
  uid: number | null
  cache: CacheContext
}

const actorId = () => useAuthStore.getState().user?.uid ?? null
const isCurrent = (context: NotificationContext) =>
  context.uid === actorId() && isCurrentCacheContext(context.cache)

let activeContext: NotificationContext | undefined
let refreshSequence = 0

function resetNotifications() {
  activeContext = undefined
  refreshSequence++
  useNotificationStore.setState({ items: [], headId: 0 })
}

function notificationContext(): NotificationContext {
  if (activeContext && !isCurrent(activeContext)) resetNotifications()
  activeContext = { uid: actorId(), cache: captureCacheContext() }
  return activeContext
}

export const useNotificationStore = create<NotificationState>((set, get) => {
  async function confirmRead(request: () => Promise<unknown>, ids?: number[]) {
    const context = notificationContext()
    if (context.uid === null) return
    let confirmedIds = ids ?? get().items.map((notice) => notice.id)
    let failure: { reason: unknown } | undefined
    try {
      await request()
    } catch (error) {
      if (error instanceof PartialNotificationReadError) {
        confirmedIds = error.confirmedIds
        failure = { reason: error.failure }
      } else {
        confirmedIds = []
        failure = { reason: error }
      }
    }
    if (!isCurrent(context)) return
    if (confirmedIds.length) {
      const confirmed = new Set(confirmedIds)
      // Invalida listados iniciados antes de la confirmación del servidor.
      refreshSequence++
      set((state) => ({
        items: state.items.map((notice) => confirmed.has(notice.id) ? { ...notice, read: true } : notice),
      }))
    }
    await get().refresh()
    if (failure && isCurrent(context)) throw failure.reason
  }

  return {
    items: [],
    kitchenPing: 0,
    headId: 0,
    poll: async () => {
      const context = notificationContext()
      if (context.uid === null) return
      const head = await peekNotification(context.uid).catch(() => null)
      if (!isCurrent(context) || head === null || head.id === get().headId) return
      await get().refresh()
    },
    refresh: async () => {
      const context = notificationContext()
      if (context.uid === null) return
      const sequence = ++refreshSequence
      const items = await listNotifications(context.uid).catch(() => null)
      if (!items || sequence !== refreshSequence || !isCurrent(context)) return
      const previous = new Map(get().items.map((notice) => [notice.id, notice]))
      const freshKitchen = items.some((notice) => notice.kind === 'kitchen' && !notice.read && !previous.has(notice.id))
      // Una lectura confirmada es irreversible para esta cuenta, incluso si el listado viene de caché.
      const confirmed = items.map((notice) => previous.get(notice.id)?.read ? { ...notice, read: true } : notice)
      set({
        items: confirmed,
        headId: confirmed[0]?.id ?? 0,
        kitchenPing: get().kitchenPing + (freshKitchen ? 1 : 0),
      })
    },
    markAllRead: () => confirmRead(markAllReadRequest),
    markRead: (ids) => confirmRead(() => markReadRequest(ids), ids),
    // El servidor cierra todas las de inventario del producto: aquí se refleja lo mismo sin esperar al sondeo.
    setActionDone: (productId) => set({ items: get().items.map((notice) =>
      (productOf(notice) === productId ? { ...notice, actionDone: true } : notice)) }),
    unread: () => unreadCount(get().items),
  }
})

useAuthStore.subscribe((state, previous) => {
  if (state.user?.uid !== previous.user?.uid || (activeContext && !isCurrent(activeContext))) resetNotifications()
})
