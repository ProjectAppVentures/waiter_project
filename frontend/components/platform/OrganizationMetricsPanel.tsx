'use client'

import { useEffect, useState } from 'react'

import { Select } from '@/components/ui/Field'
import { isMetricsPeriod, METRICS_PERIODS, metricsRange, type MetricsRange } from '@/lib/domain/platformMetricsPeriod'
import { organizationMetrics, type OrganizationMetrics } from '@/lib/services/core/platform'

const money = new Intl.NumberFormat('es-CO', { maximumFractionDigits: 2, useGrouping: true })

export function OrganizationMetricsPanel({ slug, initialRange }: { slug: string; initialRange: MetricsRange | null }) {
  const [range, setRange] = useState(() => initialRange ?? metricsRange('month'))
  const [siteId, setSiteId] = useState('')
  const [result, setResult] = useState<{ slug: string; range: MetricsRange; data?: OrganizationMetrics; error?: string } | null>(null)

  useEffect(() => {
    let alive = true
    organizationMetrics(slug, range.from, range.to).then((data) => {
      if (alive) setResult({ slug, range, data })
    }).catch((e: unknown) => {
      if (alive) setResult({ slug, range, error: e instanceof Error ? e.message : 'No se pudieron leer las métricas.' })
    })
    return () => { alive = false }
  }, [slug, range])

  const current = result?.slug === slug && result.range === range ? result : null
  const sites = current?.data?.by_restaurant ?? []
  const site = sites.find((row) => String(row.id) === siteId)
  const metrics = site ?? current?.data?.organizations.find((row) => row.slug === slug)

  return (
    <section aria-label="Métricas del cliente" className="rounded-lg border border-border p-5 flex flex-col gap-4">
      <h2 className="text-[17px] font-semibold">Métricas del cliente</h2>
      <div className="grid gap-3 sm:grid-cols-2">
        <Select label="Periodo" value={range.period} onChange={(event) => {
          const period = event.target.value
          if (isMetricsPeriod(period)) setRange(metricsRange(period))
        }}>
          {METRICS_PERIODS.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}
        </Select>
        <Select label="Sede" value={site ? String(site.id) : ''} disabled={!sites.length}
          onChange={(event) => setSiteId(event.target.value)}>
          <option value="">Todas las sedes</option>
          {sites.map((row) => <option key={row.id} value={String(row.id)}>{row.name}</option>)}
        </Select>
      </div>
      {!current && <p role="status" className="text-soft">Cargando métricas…</p>}
      {current?.error && <p role="alert" className="text-danger">{current.error}</p>}
      {metrics && (
        <dl className="grid gap-3 sm:grid-cols-3">
          {[
            ['Ventas netas', '$ ' + money.format(metrics.sales)],
            ['Pedidos', money.format(metrics.orders)],
            ['Ticket promedio', '$ ' + money.format(metrics.ticket)],
          ].map(([label, value]) => (
            <div key={label} className="rounded-md bg-muted p-3">
              <dt className="text-sm text-soft">{label}</dt>
              <dd className="text-[18px] font-semibold tabular">{value}</dd>
            </div>
          ))}
        </dl>
      )}
      {current?.data && !metrics && <p role="status" className="text-soft">Sin métricas para este periodo.</p>}
    </section>
  )
}
