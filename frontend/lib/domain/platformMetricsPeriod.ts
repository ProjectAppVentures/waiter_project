export const METRICS_PERIODS = [
  { id: 'month', label: 'Este mes' },
  { id: '30', label: 'Últimos 30 días' },
  { id: 'last', label: 'Mes pasado' },
] as const

export type MetricsPeriod = typeof METRICS_PERIODS[number]['id']
export interface MetricsRange { period: MetricsPeriod; from: string; to: string }

export function isMetricsPeriod(period: string | null): period is MetricsPeriod {
  return METRICS_PERIODS.some((option) => option.id === period)
}

function dateString(date: Date) {
  return [date.getFullYear(), String(date.getMonth() + 1).padStart(2, '0'), String(date.getDate()).padStart(2, '0')].join('-')
}

export function metricsRange(period: MetricsPeriod, today = new Date()): MetricsRange {
  const year = today.getFullYear()
  const month = today.getMonth()
  const start = period === '30' ? new Date(year, month, today.getDate() - 29)
    : new Date(year, period === 'last' ? month - 1 : month, 1)
  const end = period === 'last' ? new Date(year, month, 0) : today
  return { period, from: dateString(start), to: dateString(end) }
}

function validDate(value: string | null): value is string {
  if (!value || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith('0000-')) return false
  const date = new Date(value + 'T00:00:00Z')
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value
}

export function readMetricsRange(params: Pick<URLSearchParams, 'get'>): MetricsRange | null {
  const period = params.get('period')
  const from = params.get('from')
  const to = params.get('to')
  return isMetricsPeriod(period) && validDate(from) && validDate(to) && from <= to && to < '9999-12-31'
    ? { period, from, to } : null
}
