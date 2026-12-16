'use client'
import { useParams, useSearchParams } from 'next/navigation'

import { OrganizationMetricsPanel } from '@/components/platform/OrganizationMetricsPanel'
import { OrganizationSheet } from '@/components/platform/OrganizationSheet'
import { readMetricsRange } from '@/lib/domain/platformMetricsPeriod'

export default function ClientSheet() {
  const { slug } = useParams<{ slug: string }>()
  const search = useSearchParams()
  const range = readMetricsRange(search)
  const rangeKey = range ? [range.period, range.from, range.to].join('/') : 'default'
  return <OrganizationSheet slug={slug} justCreated={search.get('nuevo') === '1'}
    metrics={<OrganizationMetricsPanel key={rangeKey} slug={slug} initialRange={range} />} />
}
