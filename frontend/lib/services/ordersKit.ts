import type { DateSpan } from '@/lib/domain/business'
import { cartAmounts, finalLineTotal, finalUnitPrice } from '@/lib/domain/cartAmounts'
import type { DraftLine } from '@/lib/domain/order'
import { type HistoryOrder, type KitLine, type KitOrder, type TaxRate } from '@/lib/domain/orderState'
import * as coreCatalog from '@/lib/services/core/catalog'
import { currentRestaurantId } from '@/lib/services/core/catalogBridge'
import * as coreKitchen from '@/lib/services/core/kitchen'
import * as sales from '@/lib/services/core/sales'
import { toKitOrder } from '@/lib/services/core/salesBridge'
import { withComboChildren } from '@/lib/services/productOptions'
import { printFiredCourse } from '@/lib/print/autoComanda'
import { printOfflineComanda, stationOf, tablePlace } from '@/lib/offline/comanda'
import { useEmergencyOrders } from '@/lib/offline/emergency'
import { useOutboxStore } from '@/lib/offline/outbox'
import { CoreError } from '@/lib/services/core/http'

export type OrderListMode = 'open' | 'service'

// La consulta de Mesas incluye además los prepagados que tienen platos listos por entregar.
export async function listKitOrders(
  sessionId: number, tableNumberOf: (id: number) => number | null,
  mode: OrderListMode = 'open', restaurantId = currentRestaurantId(),
): Promise<KitOrder[]> {
  void sessionId
  void tableNumberOf
  if (restaurantId === null) throw new Error('Elige un restaurante.')
  return (await sales.listOrders(restaurantId, mode)).map(toKitOrder)
}

// Historial: pedidos pagados del periodo, los últimos primero. El API resuelve «Hoy» si el periodo está ausente.
export async function listHistoryOrders(
  tableNumberOf: (id: number) => number | null, limit = 200,
  period?: DateSpan, restaurantId = currentRestaurantId(),
): Promise<HistoryOrder[]> {
  void tableNumberOf
  if (restaurantId === null) throw new Error('Elige un restaurante.')
  return (await sales.salesOrders(restaurantId, { ...period, limit })).map((order) => ({
    ...toKitOrder(order),
    subtotal: order.subtotal,
    tip: order.tip,
    change: order.change,
    payments: order.payments.map(({ id, method, amount, reference }) => ({ id, method, amount, reference })),
  }))
}

export async function getKitOrderLines(orderId: number): Promise<KitLine[]> {
  return toKitOrder(await sales.getOrder(orderId)).lines
}

// Servir plato a plato: el servidor marca la línea y cierra el curso cuando ya no
// queda ninguna sin servir. Antes la casilla solo vivía en la memoria de esta tablet.
export async function serveLines(lineIds: number[]): Promise<void> {
  if (lineIds.length) await coreKitchen.serveLines(lineIds)
  return
}

export async function serveCourse(courseId: number): Promise<void> {
  await coreKitchen.serveCourse(courseId)
  return
}

// El servidor cancela solo antes de preparar y recalcula el total en la misma transacción.
export async function cancelLines(orderId: number, lineIds: number[]): Promise<void> {
  if (lineIds.length) await sales.cancelLines(orderId, lineIds)
  return
}

// Plan U2: sin conexión la ronda queda en la cola de salida (las líneas llevan su uuid: reenviarla no la duplica) y, si
// este equipo imprime, la comanda sale impresa. Devuelve null porque el curso aún no existe en el servidor.
export async function addRound(orderId: number, lines: DraftLine[], place?: { number: string; tableId: number | null }): Promise<number | null> {
  if (!lines.length) return null
  const input = await withComboChildren(lines.map((l) => ({ uuid: l.uuid, product_id: l.productId, qty: l.qty, note: l.note })))
  // Plan V: un pedido de emergencia (id negativo) aún no existe en el servidor: la ronda va a la cola con su uuid.
  const emergency = orderId < 0 ? useEmergencyOrders.getState().byLocalId(orderId) : null
  let o: sales.CoreOrder
  try {
    if (orderId < 0) throw new CoreError(0, 'unreachable', 'Pedido de emergencia: se envía al volver la red.')
    o = await sales.addLines(orderId, input, true)
  } catch (e) {
    if (!(e instanceof CoreError && e.code === 'unreachable')) throw e
    if (orderId < 0 && !emergency) throw new CoreError(404, 'not_found', 'No encontramos este pedido de emergencia en el equipo.')
    useOutboxStore.getState().enqueue({ kind: 'add_lines', order: emergency ? { uuid: emergency.uuid } : { id: orderId }, lines: input, fire: true, label: place?.number ?? '' })
    if (emergency) {
      const extra = cartAmounts(lines, []).total
      useEmergencyOrders.getState().update(emergency.uuid, {
        lines: [...emergency.lines, ...lines.map((l) => ({ uuid: l.uuid, productId: l.productId, name: l.name, qty: l.qty,
          unitPrice: finalUnitPrice(l.unitPrice), total: finalLineTotal(l), note: l.note, options: [] }))],
        total: finalUnitPrice(emergency.total, [extra]),
      })
    }
    printOfflineComanda({ number: place?.number ?? '—', place: tablePlace(place?.tableId ?? null),
      lines: lines.map((l) => ({ qty: l.qty, name: l.name, options: [], note: l.note, station: stationOf(l.productId) })) })
    return null
  }
  const courseId = o.courses.at(-1)?.id ?? null
  void printFiredCourse(courseId)
  return courseId
}

// Tasas reales de los impuestos que usa la carta, para mostrar el subtotal, el impuesto y el total de la ronda.
export async function listTaxes(ids: number[]): Promise<TaxRate[]> {
  return (await coreCatalog.listTaxes()).taxes.filter((t) => ids.includes(t.id)).map((t) => ({ id: t.id, amount: t.amount, priceInclude: t.included }))
}
