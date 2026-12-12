'use client'

import { emergencyKitOrder, useEmergencyOrders } from '@/lib/offline/emergency'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import { orderStatus, progressPercent, type KitOrder, type KitStatus } from '@/lib/domain/orderState'
import { openOrderFromKit, type OpenOrder } from '@/lib/services/orders'
import { listKitOrders, type OrderListMode } from '@/lib/services/ordersKit'
import { listTableCalls, type TableCall } from '@/lib/services/tables'
import { useAuthStore } from '@/lib/stores/authStore'
import { useCatalogStore } from '@/lib/stores/catalogStore'
import { useBusStore } from '@/lib/stores/busStore'
import { useNotificationStore } from '@/lib/stores/notificationStore'
import { useOrderStore } from '@/lib/stores/orderStore'

// Con el bus vivo el sondeo es solo red de seguridad (por si un aviso se pierde); sin él, es lo único
// que hay y vuelve al ritmo corto.
const POLL_MS = 10_000
const POLL_WITH_BUS_MS = 60_000

type Snapshot = { scope: string; orders: KitOrder[] }
const lastByMode: Partial<Record<OrderListMode, Snapshot>> = {}
const EMPTY_ORDERS: KitOrder[] = []

export function useKitOrders(mode: OrderListMode = 'open') {
  const session = useAuthStore((s) => s.session)
  const catalog = useCatalogStore((s) => s.catalog)
  const flags = useOrderStore((s) => s.flags)
  const calls = useOrderStore((s) => s.calls)
  const adoptOpenOrders = useOrderStore((s) => s.adoptOpenOrders)
  const scope = session ? [session.configId, session.id, mode].join('|') : null
  const cached = lastByMode[mode]?.scope === scope ? lastByMode[mode] : undefined
  const [snapshot, setSnapshot] = useState<Snapshot | undefined>(cached)
  const [loadedScope, setLoadedScope] = useState(cached?.scope ?? null)
  const activeScope = useRef(scope)
  const sequence = useRef(0)
  useEffect(() => {
    activeScope.current = scope
    return () => { activeScope.current = null; sequence.current++ }
  }, [scope])
  const orders = (snapshot?.scope === scope ? snapshot : cached)?.orders ?? EMPTY_ORDERS
  const loaded = scope !== null && (loadedScope === scope || cached !== undefined)
  const tableNumberOf = useCallback((id: number) => catalog?.tables.find((t) => t.id === id)?.number ?? null, [catalog])

  // Sin la carta cargada no se sabe el número de las mesas: pedir ahora dejaría las tarjetas sin su chip azul
  // hasta el siguiente sondeo. Al llegar la carta, `refresh` cambia y el efecto vuelve a pedir enseguida.
  const refresh = useCallback(async () => {
    if (!session || !catalog || scope === null || activeScope.current !== scope) return
    const request = ++sequence.current
    const current = () => activeScope.current === scope && request === sequence.current
    try {
      const [list, calls] = await Promise.all([
        listKitOrders(session.id, tableNumberOf, mode, session.configId),
        listTableCalls().catch(() => [] as TableCall[]),
      ])
      if (!current()) return
      const result = { scope, orders: list }
      lastByMode[mode] = result
      setSnapshot(result)
      adoptOpenOrders(list.map(openOrderFromKit).filter((o): o is OpenOrder => o !== null), calls)
    } catch (e) {
      if (current()) console.warn('No se pudieron refrescar los pedidos; se muestra lo último conocido.', e)
    } finally {
      if (current()) setLoadedScope(scope)
    }
  }, [session, catalog, scope, mode, tableNumberOf, adoptOpenOrders])

  const busUp = useBusStore((s) => s.up)
  useEffect(() => {
    // Primera carga fuera del cuerpo del efecto (sin setState síncrono) y sondeo periódico después.
    const first = setTimeout(() => { void refresh() }, 0)
    const id = setInterval(() => { void refresh() }, busUp ? POLL_WITH_BUS_MS : POLL_MS)
    return () => { clearTimeout(first); clearInterval(id) }
  }, [refresh, busUp])
  // Un plato listo no espera a ningún reloj: el bus avisa y se relee. El latido de avisos hace lo mismo
  // cuando el bus no está.
  const ordersTick = useBusStore((s) => s.ticks.orders)
  const kitchenPing = useNotificationStore((s) => s.kitchenPing)
  useEffect(() => {
    if (ordersTick === 0 && kitchenPing === 0) return
    // Fuera del cuerpo del efecto, como la primera carga: releer escribe estado y hacerlo aquí encadena renders.
    const id = setTimeout(() => { void refresh() }, 0)
    return () => clearTimeout(id)
  }, [ordersTick, kitchenPing, refresh])

  const billingOf = useCallback((o: KitOrder) => o.tableId !== null && (Boolean(flags[o.tableId]?.billing) || calls.some((c) => c.tableId === o.tableId && c.kind === 'bill')), [flags, calls])
  const statusOf = useCallback((o: KitOrder): KitStatus => orderStatus(o, billingOf(o)), [billingOf])
  const percentOf = useCallback((o: KitOrder) => progressPercent(o), [])
  // Plan V: los pedidos de emergencia sin cobrar que aún no llegan al servidor se ven con los demás.
  const emergency = useEmergencyOrders((s) => s.orders)
  useEffect(() => { useEmergencyOrders.getState().hydrate() }, [])
  const all = useMemo(() => [...orders, ...emergency.filter((o) => !o.serverId && !o.paid).map(emergencyKitOrder)], [orders, emergency])
  return useMemo(() => ({ orders: all, loaded, refresh, statusOf, percentOf }), [all, loaded, refresh, statusOf, percentOf])
}
