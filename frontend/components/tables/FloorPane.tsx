'use client'

import { useEffect, useState, type ReactNode } from 'react'

import { FloorInfoChip } from '@/components/tables/FloorHeader'
import { FloorPlan } from '@/components/tables/FloorPlan'
import { FloorZones } from '@/components/tables/FloorZones'
import type { FloorDocument } from '@/lib/domain/floorPlan'
import type { TableView } from '@/lib/domain/tableState'
import { parseFloorName, remainingByTemplate } from '@/lib/domain/tablesKit'
import { readPlan, floorBackgroundUrl } from '@/lib/services/floorPlan'
import type { TableReservation } from '@/lib/services/tables'
import type { Floor } from '@/lib/types'
import { cn } from '@/lib/utils'

// Un piso del salón con todo lo suyo: carga su plano, su lateral de zonas e información y dibuja sus mesas.
// El salón monta uno (vista normal) o dos lado a lado (pantalla partida); cada panel es independiente salvo la mesa
// seleccionada, que es una sola en toda la pantalla. `refreshKey` cambia cuando el catálogo se recarga (p. ej. tras
// guardar el plano) y obliga a releerlo. `header` contiene el selector de piso de cada lateral.
// Último plano leído de cada piso. Vive fuera del componente: al volver a Mesas (o cambiar de piso) el plano completo
// —paredes, zonas, imágenes— se pinta al instante y se relee detrás. Antes solo las mesas salían enseguida y el resto
// «saltaba» un momento después. El plano casi no cambia: al guardarlo en el editor, la carta se recarga (`refreshKey`)
// y se relee.
const planCache = new Map<number, FloorDocument>()

export function FloorPane({ floor, configId, views, reserved, selectedId, onSelect, pickFree, codeFor, refreshKey, header, controls, onVisibleTables, onOpenTable, compact = false, children }: {
  floor: Floor; configId: number; views: TableView[]; reserved: Record<number, TableReservation | null>; selectedId: number | null
  onSelect: (id: number) => void; pickFree: boolean; codeFor: (view: TableView) => string | null; refreshKey: unknown
  onOpenTable?: (id: number, trigger: HTMLButtonElement) => void
  onVisibleTables?: (floorId: number, ids: number[] | null) => void
  header?: ReactNode; controls?: ReactNode; compact?: boolean; children?: ReactNode
}) {
  const [plan, setPlan] = useState<FloorDocument | null>(() => planCache.get(floor.id) ?? null)
  const [visibleIds, setVisibleIds] = useState<number[] | null>(null)
  const [zoneStaff, setZoneStaff] = useState<Record<string, string[]>>({})
  useEffect(() => {
    let alive = true
    void readPlan(floor.id).then((p) => { planCache.set(floor.id, p); if (alive) { setPlan(p); setVisibleIds(null) } }).catch(() => { if (alive) setPlan(null) })
    return () => { alive = false }
  }, [floor.id, refreshKey])
  useEffect(() => { onVisibleTables?.(floor.id, visibleIds) }, [floor.id, visibleIds, onVisibleTables])
  const current = plan?.id === floor.id ? plan : planCache.get(floor.id) ?? null
  return (
    <section aria-label={parseFloorName(floor.name).label} className="relative flex min-w-0 flex-col md:min-h-0 md:flex-1">
      <div className="flex min-w-0 flex-col md:min-h-0 md:flex-1 md:flex-row">
        <aside aria-label={parseFloorName(floor.name).label} className={cn(
          'mx-3 mt-3 flex shrink-0 flex-col gap-3 rounded-lg border border-border bg-surface/40 p-3 md:m-3 md:mr-0 md:gap-5 md:overflow-y-auto md:p-4',
          compact ? 'md:w-[200px]' : 'md:w-[248px]'
        )}>
          <div className="grid grid-cols-2 items-start gap-3 md:flex md:flex-col md:items-stretch md:gap-5">
            {header}
            <div className="md:border-t md:border-border md:pt-4">
              <FloorInfoChip type={parseFloorName(floor.name).type} remaining={remainingByTemplate(views.filter((v) => !reserved[v.table.id]))} />
            </div>
          </div>
          {current && <FloorZones key={floor.id} plan={current} floorName={parseFloorName(floor.name).label} configId={configId} onFilter={setVisibleIds} onStaff={setZoneStaff} />}
          {controls && <div className="mt-auto border-t border-border pt-4">{controls}</div>}
        </aside>
        <div className="relative flex h-60 min-w-0 flex-col md:h-auto md:min-h-0 md:flex-1">
          <FloorPlan plan={current} zoneStaff={zoneStaff} visibleIds={visibleIds} views={views} selectedId={selectedId} onSelect={onSelect} onOpenTable={onOpenTable} pickFree={pickFree} codeFor={codeFor} reserved={reserved}
            background={floor.hasBackground ? floorBackgroundUrl(floor.id, current?.revision ?? 0) : null} />
          {children}
        </div>
      </div>
    </section>
  )
}
