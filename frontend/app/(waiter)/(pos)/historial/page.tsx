'use client'

import { useTranslations } from 'next-intl'
import { useCallback, useEffect, useMemo, useState } from 'react'

import { PeriodPicker } from '@/components/business/PeriodPicker'
import { BillInfo } from '@/components/history/BillInfo'
import { RefundModal } from '@/components/history/RefundModal'
import { toast } from '@/lib/stores/toastStore'
import { HistoryRow } from '@/components/history/HistoryRow'
import { Chip } from '@/components/kit/Chip'
import { PageTitle } from '@/components/ui/PageHeader'
import { Icon } from '@/components/kit/Icon'
import { KitEmptyState } from '@/components/kit/KitEmptyState'
import { ListSkeleton } from '@/components/kit/Skeleton'
import type { DateSpan } from '@/lib/domain/business'
import { filterHistory, matchesOrderSearch, type HistoryFilter, type HistoryOrder, type KitLine } from '@/lib/domain/orderState'
import { currentRestaurantId } from '@/lib/services/core/catalogBridge'
import { getKitOrderLines, listHistoryOrders } from '@/lib/services/ordersKit'
import { roleCan } from '@/lib/domain/permissions'
import { effectiveRole } from '@/lib/domain/roles'
import { formatCop } from '@/lib/domain/money'
import { useNetworkStore } from '@/lib/offline/network'
import { useAuthStore } from '@/lib/stores/authStore'
import { useCatalogStore } from '@/lib/stores/catalogStore'

const FILTERS: HistoryFilter[] = ['all', 'dine_in', 'takeout', 'delivery']
type HistoryScope = { restaurantId: number; period: DateSpan | null }
type HistorySelection = { scope: HistoryScope; orderId: number }

// Historial del kit (11 – Order History / Bill Selected*.png): buscador, chips por tipo, lista de pedidos pagados y panel de la cuenta.
export default function HistorialPage() {
  const t = useTranslations('history')
  const catalog = useCatalogStore((s) => s.catalog)
  const [period, setPeriod] = useState<DateSpan | null>(null)
  const [result, setResult] = useState<{ scope: HistoryScope; orders: HistoryOrder[] } | null>(null)
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState<HistoryFilter>('all')
  const [selection, setSelection] = useState<HistorySelection | null>(null)
  const [detail, setDetail] = useState<{ selection: HistorySelection; lines: KitLine[] } | null>(null)
  const [refunding, setRefunding] = useState<HistorySelection | null>(null)
  const [reloadVersion, setReloadVersion] = useState(0)
  const online = useNetworkStore((s) => s.online)
  const { user, employee } = useAuthStore()
  const restaurantId = currentRestaurantId()
  const catalogRestaurantId = catalog?.settings.configId
  const scope = useMemo<HistoryScope | null>(
    () => restaurantId !== null && catalogRestaurantId === restaurantId ? { restaurantId, period } : null,
    [catalogRestaurantId, restaurantId, period],
  )
  // Plan U1: devolver es del encargado y del dueño, o de quien tenga el permiso; necesita conexión.
  const mayRefund = !!user && roleCan(effectiveRole(user.role, employee?.role), 'refund_orders', catalog?.settings.rolePermissions) && online
  const tableNumberOf = useCallback((id: number) => catalog?.tables.find((x) => x.id === id)?.number ?? null, [catalog])

  useEffect(() => {
    if (!scope) return
    let alive = true
    void listHistoryOrders(tableNumberOf, undefined, scope.period ?? undefined, scope.restaurantId)
      .then((orders) => { if (alive) setResult({ scope, orders }) })
      .catch((error) => {
        if (!alive) return
        console.warn('No se pudo cargar el historial.', error)
        setResult((current) => current?.scope === scope ? current : { scope, orders: [] })
      })
    return () => { alive = false }
  }, [reloadVersion, scope, tableNumberOf])

  const orders = result && result.scope === scope ? result.orders : null
  const selected = selection && selection.scope === scope ? orders?.find((order) => order.id === selection.orderId) ?? null : null
  const currentSelection = selected ? selection : null
  useEffect(() => {
    if (!currentSelection) return
    let alive = true
    void getKitOrderLines(currentSelection.orderId)
      .then((lines) => { if (alive) setDetail({ selection: currentSelection, lines }) })
      .catch((error) => { if (alive) console.warn('No se pudieron cargar las líneas del pedido.', error) })
    return () => { alive = false }
  }, [currentSelection])

  const visible = useMemo(() => filterHistory((orders ?? []).filter((o) => matchesOrderSearch(o, query)), filter), [orders, query, filter])
  const choosePeriod = (span: DateSpan) => {
    setPeriod((current) => current?.from === span.from && current.to === span.to ? current : span)
  }

  return (
    <>
      <div className="flex-1 min-h-0 grid grid-cols-1 auto-rows-max gap-4 p-4 overflow-y-auto lg:grid-cols-[minmax(0,1fr)_400px] lg:auto-rows-auto lg:overflow-hidden max-lg:[&_.truncate]:whitespace-normal max-lg:[&_.truncate]:break-words">
        <div className="min-w-0 min-h-0 flex flex-col gap-4">
          <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:gap-4">
            <PageTitle>{t('title')}</PageTitle>
            <label className="w-full min-w-0 h-11 px-3 rounded-md border border-border bg-surface flex items-center gap-2 text-dim lg:ml-auto lg:w-[360px]">
              <Icon name="search" size={20} />
              <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('search')} aria-label={t('search')} className="flex-1 min-w-0 bg-transparent outline-none text-base text-ink placeholder:text-dim lg:text-[15px]" />
            </label>
          </div>
          <PeriodPicker initial="today" onChange={choosePeriod} onToday={() => setPeriod(null)} />
          <div className="flex-1 min-h-0 rounded-lg border border-border ambient-panel flex flex-col">
            <div className="p-2 flex flex-wrap items-center gap-2 border-b border-border shrink-0">
              {FILTERS.map((f) => <Chip key={f} label={t(`filters.${f}`)} active={f === filter} onClick={() => setFilter(f)} />)}
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto p-2 flex flex-col gap-2">
              {orders === null ? <ListSkeleton rows={7} />
                : visible.length === 0
                ? <KitEmptyState icon="history" title={t('noOrders')} />
                : visible.map((o) => <HistoryRow key={o.id} order={o} selected={o.id === selected?.id} onSelect={() => {
                  if (scope && o.id !== selected?.id) setSelection({ scope, orderId: o.id })
                }} />)}
            </div>
          </div>
        </div>
        <BillInfo order={selected} lines={detail && detail.selection === currentSelection ? detail.lines : selected?.lines ?? []} company={catalog?.company.name ?? ''} onRefund={mayRefund ? () => setRefunding(currentSelection) : undefined} />
      </div>
      {selected && currentSelection && refunding === currentSelection && (
        <RefundModal orderId={selected.id} number={selected.number} onClose={() => setRefunding(null)}
          onDone={(r) => {
            setRefunding((current) => current === currentSelection ? null : current)
            toast({ title: t('refund.doneTitle', { amount: formatCop(r.refund.total) }), body: r.credit_note ? t('refund.doneCreditNote', { number: r.credit_note.number }) : t('refund.doneBody') })
            setReloadVersion((version) => version + 1)
          }} />
      )}
    </>
  )
}
