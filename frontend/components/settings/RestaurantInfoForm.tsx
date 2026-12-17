'use client'

import { useTranslations } from 'next-intl'
import { useId, useState } from 'react'

import { MapsLinkField, type MapsStatus } from '@/components/settings/MapsLinkField'
import { SaveBar, useSaveState } from '@/components/settings/SettingsForms'
import { TextInput } from '@/components/ui/Field'
import type { Coordinates } from '@/lib/domain/mapsLink'
import { isValidAccessMargin, MAX_ACCESS_MARGIN_MINUTES, saveRestaurantInfo, type RestaurantInfo } from '@/lib/services/restaurantInfo'

// El servidor guarda la ubicación como número y rechaza el texto con 400; sin ubicación manda null. RestaurantInfo
// todavía declara latitud y longitud como texto, aunque el servidor las entrega y las recibe como números.
const located = (point: Coordinates | null) =>
  ({ latitude: point ? point.lat : null, longitude: point ? point.lng : null }) as unknown as Pick<RestaurantInfo, 'latitude' | 'longitude'>

// Plan O: el «Restaurante» de Configuración edita el local (nombre, dirección, teléfono, ubicación) y no la empresa: la
// razón social y el NIT son de la organización y se editan en su consola.
export function RestaurantInfoForm({ initial, onSaved }: { initial: RestaurantInfo; onSaved: (info: RestaurantInfo) => void }) {
  const t = useTranslations('pos.settings.restaurant')
  const [r, setR] = useState(initial)
  const [marginDraft, setMarginDraft] = useState<string | null>(null)
  const marginErrorId = useId()
  const [state, save] = useSaveState()
  const [maps, setMaps] = useState<MapsStatus>('empty')
  const [start] = useState(() => { const lat = Number(initial.latitude), lng = Number(initial.longitude); return initial.latitude && initial.longitude && Number.isFinite(lat) && Number.isFinite(lng) ? { lat, lng } : null })
  const [point, setPoint] = useState<Coordinates | null>(start)
  const field = (key: 'name' | 'phone' | 'street' | 'city', label: string) => <TextInput key={key} label={label} value={r[key]} onChange={(e) => setR((v) => ({ ...v, [key]: e.target.value }))} />
  const mapsBlocks = maps === 'resolving' || maps === 'invalid' || maps === 'noPoint' || maps === 'unreachable'
  const margin = marginDraft !== null && /^\d+$/.test(marginDraft) ? Number(marginDraft) : NaN
  const invalidMargin = marginDraft !== null && !isValidAccessMargin(margin)
  const disabled = !r.name.trim() || mapsBlocks || invalidMargin

  const saveInfo = () => {
    if (disabled) return
    const accessMargin = marginDraft !== null && margin !== r.accessMargin ? margin : undefined
    void save(async () => {
      const saved = await saveRestaurantInfo({ ...r, ...located(point) }, accessMargin)
      setR((current) => ({ ...current, accessMargin: saved.accessMargin }))
      setMarginDraft((current) => current === marginDraft ? null : current)
      onSaved(saved)
    })
  }
  return (
    <div className="flex flex-col gap-4 max-w-3xl">
      <p className="text-sm text-soft">Los datos de este local. La razón social, el NIT y los impuestos son de la organización y los edita el dueño en su consola.</p>
      <div className="grid grid-cols-2 gap-4">{field('name', t('name'))}{field('phone', t('phone'))}{field('street', t('street'))}{field('city', t('city'))}</div>
      <p className="text-sm text-soft">{t('addressHint')}</p>
      <MapsLinkField initial={start} onChange={(found, status) => { setMaps(status); if (status === 'found' || status === 'empty') setPoint(found) }} />
      <TextInput label={t('accessMargin')} type="number" min={0} max={MAX_ACCESS_MARGIN_MINUTES} step={1}
        value={marginDraft ?? String(r.accessMargin)}
        onChange={(e) => setMarginDraft(e.target.value === String(r.accessMargin) ? null : e.target.value)}
        hint={t('accessMarginHint')} aria-invalid={invalidMargin || undefined}
        aria-describedby={invalidMargin ? marginErrorId : undefined} />
      {invalidMargin && <p id={marginErrorId} role="alert" className="text-sm text-busy-ink">{t('accessMarginRange')}</p>}
      <SaveBar state={invalidMargin && state === 'saved' ? 'idle' : state} onSave={saveInfo} disabled={disabled} />
    </div>
  )
}
