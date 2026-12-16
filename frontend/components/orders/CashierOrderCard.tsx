'use client'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { OrderHeadline, CustomerRow } from '@/components/orders/OrderCard'
import { OrderLocationRow } from '@/components/orders/OrderLocationRow'
import type { OrderLocation } from '@/lib/domain/orderLocation'
import { canCharge, lineGroup, progressPercent, type KitOrder, type KitStatus, type LineGroup } from '@/lib/domain/orderState'
import { formatCop } from '@/lib/domain/money'
import { DeliveryBadge } from '@/components/orders/DeliveryPanel'
import { cn } from '@/lib/utils'

const GROUPS: LineGroup[] = ['waiting', 'in_progress', 'ready', 'served']

export function CashierOrderCard({ order, location, status, mayCharge }: { order: KitOrder; location?: OrderLocation; status: KitStatus; mayCharge: boolean }) {
  const t = useTranslations('orders')
  // Plan D: el domicilio se reconoce de lejos en caja por su color, su insignia y la dirección.
  const delivery = order.type === 'delivery'
  const serviceStarted = order.courses.length > 0 || order.lines.some((line) => line.courseId !== null)
  // En emergencia se cobra en caja con el pedido local y la comanda aún en la cola de sincronización.
  const chargeable = order.state === 'draft' && order.lines.length > 0
    && (order.id < 0 || order.type !== 'dine_in' || !serviceStarted || canCharge(order))
  const groups = GROUPS.map((key) => ({
    key, lines: order.lines.filter((line) => lineGroup(order, line) === key),
  })).filter(({ lines }) => lines.length > 0)

  return <article aria-label={`${delivery ? 'Domicilio' : 'Cuenta'} ${order.number}`} data-delivery={delivery || undefined}
    className={cn('rounded-lg border p-4 flex flex-col gap-3', delivery ? 'border-delivery border-2 bg-delivery-soft' : 'border-border bg-surface/80')}>
    <OrderHeadline order={order} /><CustomerRow order={order} /><DeliveryBadge order={order} />
    {delivery && order.delivery?.address && <p className="text-sm text-ink line-clamp-2">{order.delivery.address}</p>}
    {location && <OrderLocationRow location={location} />}
    <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-sm">
      <span className="text-soft">{t(`status.${status}`)}</span>
      {order.id >= 0 && serviceStarted && (
        <span className="font-semibold text-ink tabular">{t('card.serviceProgress', { percent: progressPercent(order) })}</span>
      )}
    </div>
    <details className="text-sm text-soft">
      <summary className="cursor-pointer min-h-11 flex items-center text-primary font-semibold">
        Ver consumo · {t('card.items', { count: order.lines.reduce((sum, line) => sum + line.qty, 0) })}
      </summary>
      <div className="space-y-3 max-h-48 overflow-y-auto">
        {groups.map(({ key, lines }) => (
          <section key={key} aria-label={t(`detail.groups.${key}`)}>
            <h3 className="mb-1 font-semibold text-ink">{t(`detail.groups.${key}`)}</h3>
            <ul className="space-y-1">
              {lines.map((line) => (
                <li key={line.id} className="flex justify-between gap-3">
                  <span>{line.qty} × {line.name}</span>
                  <span className="shrink-0">$ {formatCop(line.total)}</span>
                </li>
              ))}
            </ul>
          </section>
        ))}
      </div>
    </details>
    <div className="mt-auto border-t border-border pt-3 flex justify-between items-center"><span className="text-sm text-soft">Total</span><strong className="text-xl">$ {formatCop(order.total)}</strong></div>
    {mayCharge && chargeable
      ? <Link href={`/pago/${order.id}`} className="h-tap-min rounded-md bg-primary text-white font-semibold flex items-center justify-center">Cobrar</Link>
      : <p className="text-center text-sm text-soft">{mayCharge ? t('card.chargeUnavailable') : 'Sin permiso de cobro'}</p>}
  </article>
}
