'use client'

import Link from 'next/link'
import { effectiveRole } from '@/lib/domain/roles'
import { useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { useEffect, useRef, useState } from 'react'

import { AmountInput, popDigit, pushDigit } from '@/components/cash/AmountInput'
import { AuroraBackground } from '@/components/kit/Aurora'
import { Icon } from '@/components/kit/Icon'
import { LogoutConfirmation } from '@/components/kit/LogoutConfirmation'
import { NumericKeypad } from '@/components/kit/NumericKeypad'
import { Button } from '@/components/ui/Button'
import { Select, TextInput } from '@/components/ui/Field'
import { listConfigs, type RegisterConfig } from '@/lib/services/cashRegister'
import { useAuthStore } from '@/lib/stores/authStore'

// Inicio del turno: cuenta el efectivo, abre la caja. Vive fuera del gate porque es justo lo que el gate exige.
// Estructura del pago en efectivo del kit (Payment / Cash / Pay.png): datos a la izquierda, importe y teclado a la derecha.
export default function CajaPage() {
  const t = useTranslations('cash.open')
  const tr = useTranslations('account.restaurant')
  const settings = useTranslations('account.settings')
  const router = useRouter()
  const { user, employee, session, restaurant, restaurants, hydrated, hydrate, openRegister, chooseRestaurant, logout } = useAuthStore()
  const [configs, setConfigs] = useState<RegisterConfig[]>([])
  const [configId, setConfigId] = useState<number | null>(null)
  const [cash, setCash] = useState('')
  const [notes, setNotes] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [logoutStep, setLogoutStep] = useState<'closed' | 'confirming' | 'pending'>('closed')
  const logoutButton = useRef<HTMLButtonElement>(null)
  const logoutStarted = useRef(false)

  useEffect(() => { void hydrate() }, [hydrate])
  useEffect(() => {
    // El cierre limpia la identidad local antes de que el servidor responda.
    if (!hydrated || logoutStarted.current) return
    if (!user) { router.replace('/login'); return }
    if (!employee) { router.replace('/login'); return }
    if (session) { router.replace('/salon'); return }
    // Plan O: la caja se abre en el restaurante del dispositivo; sin restaurante elegido, como antes, en cualquiera visible.
    if (restaurant) return
    void listConfigs().then((c) => { setConfigs(c); setConfigId((id) => id ?? c[0]?.id ?? null) })
  }, [hydrated, user, employee, session, restaurant, router])

  const chosenId = restaurant?.id ?? configId
  async function open() {
    if (chosenId === null) return
    setBusy(true)
    setError('')
    // El servidor decide quién puede abrir caja (dueño, encargado, cajero); si la rechaza, mostramos su mensaje en vez
    // de dejar una promesa rechazada sin manejar y un formulario que parece no responder.
    try { await openRegister(chosenId, Number(cash || '0'), notes); router.replace('/salon') }
    catch (e) { setError(e instanceof Error ? e.message : String(e)) }
    finally { setBusy(false) }
  }
  function cancelLogout() {
    setLogoutStep('closed')
    logoutButton.current?.focus()
  }
  async function confirmLogout() {
    if (logoutStarted.current) return
    logoutStarted.current = true
    setLogoutStep('pending')
    await logout()
    router.replace('/login')
  }

  const registerScreen = hydrated && user && employee && !session && (
    <main className="pos-ambient min-h-screen grid place-items-center text-ink p-6">
      <AuroraBackground />
      <form onSubmit={(e) => { e.preventDefault(); void open() }} className="w-[900px] max-w-full rounded-xl bg-surface border border-border shadow-xl overflow-hidden flex flex-col">
        <header className="h-[72px] px-6 flex items-center gap-3 border-b border-border">
          <span className="w-9 h-9 rounded-md bg-primary text-primary-ink grid place-items-center font-semibold">W</span>
          <span className="text-[20px] font-semibold">{t('title')}</span>
          <span className="ml-auto text-[14px] text-soft">{t('user', { name: user.name })}</span>
          <button ref={logoutButton} type="button" onClick={() => setLogoutStep('confirming')}
            className="inline-flex shrink-0 items-center gap-2 rounded-md px-3 py-2 text-sm font-semibold text-danger-ink hover:bg-danger-soft focus-visible:outline-2 focus-visible:outline-brand-500">
            <Icon name="logout" size={18} />{settings('logout')}
          </button>
        </header>
        <div className="flex">
          <section className="w-[400px] shrink-0 p-6 border-r border-border flex flex-col gap-4">
            <p className="text-[15px] text-soft leading-relaxed">{t('body')}</p>
            {effectiveRole(user.role, employee.role) === 'admin' && <Link href="/dashboard" className="rounded-md border border-primary p-3 text-primary font-semibold">Entrar a administración sin abrir caja</Link>}
            {restaurant
              ? <div className="flex items-center justify-between gap-3 rounded-md border border-border p-3"><span><span className="block text-[13px] text-soft">{t('config')}</span><strong className="text-ink">{restaurant.name}</strong></span>
                  {(restaurants?.length ?? 0) > 1 && <button type="button" className="text-[14px] font-semibold text-primary" onClick={() => { void chooseRestaurant(null).then(() => router.replace('/login')) }}>{tr('change')}</button>}</div>
              : <Select label={t('config')} value={configId ?? ''} onChange={(e) => setConfigId(Number(e.target.value))}>{configs.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</Select>}
            <TextInput label={t('notes')} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </section>
          <section className="flex-1 p-6 flex flex-col items-center gap-3">
            <p className="text-[18px] font-semibold">{t('inputTitle')}</p>
            <p className="text-[13px] text-soft">{t('inputBody')}</p>
            <AmountInput label={t('openingCash')} value={cash} onChange={setCash} />
            <NumericKeypad onDigit={(d) => setCash((v) => pushDigit(v, d))} onBackspace={() => setCash(popDigit)} />
            <Button type="submit" variant="primary" size="money" className="w-full max-w-[420px] mt-2" disabled={busy || chosenId === null}><Icon name="cash" size={20} />{busy ? t('opening') : t('submit')}</Button>
            {error && <p role="alert" className="text-danger-ink text-[14px] text-center max-w-[420px]">{error}</p>}
          </section>
        </div>
      </form>
    </main>
  )

  return <>
    {registerScreen}
    <LogoutConfirmation open={logoutStep !== 'closed'} pending={logoutStep === 'pending'}
      onCancel={cancelLogout} onConfirm={() => { void confirmLogout() }} />
  </>
}
