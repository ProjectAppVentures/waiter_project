'use client'

import { useState, type FormEvent } from 'react'

const CANJE = '/experience/api/qa/v1/sesion'
const CONTEXTO = '/experience/api/qa/v1/contexto'
const ERROR = 'No se admitió el acceso. Verifica la asignación, el contexto limpio y la vigencia con DEV.'
const INCIERTO = 'El intento quedó sin respuesta. Comprueba la entrega en esta misma pestaña.'
const DEV = 'Devuelve el intento a DEV para conciliar la sesión antes de renovar el acceso.'

async function comprobarContexto(origenes: string[], retomar: boolean) {
  const otros = retomar ? origenes.filter((origin) => origin !== window.location.origin) : origenes
  const ocupados = await Promise.all(otros.map(async (origin) => {
    const response = await fetch(origin + CONTEXTO, {
      method: 'POST', credentials: 'include', cache: 'no-store', redirect: 'error',
    })
    if (!response.ok) throw new Error(ERROR)
    const { ocupado } = await response.json()
    if (typeof ocupado !== 'boolean') throw new Error(ERROR)
    return ocupado
  }))
  return ocupados.every((ocupado) => !ocupado)
}

export function FormularioAccesoQa({ origenes }: { origenes: string[] }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [previo, setPrevio] = useState('')
  const [retomar, setRetomar] = useState(false)

  async function enviar(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    const file = form.get('archivo')
    const sede = String(form.get('sede') ?? '').trim()
    setBusy(true)
    setError('')
    setPrevio('')
    try {
      if (!(file instanceof File) || file.size === 0 || file.size > 512) throw new Error(ERROR)
      const { referencia } = JSON.parse(await file.text())
      if (typeof referencia !== 'string' || !/^[a-f0-9]{48}$/.test(referencia)) throw new Error(ERROR)
      if (!(await comprobarContexto(origenes, retomar))) {
        setError('El contexto conserva una sesión en la copia. Usa un contexto aislado y limpio.')
        return
      }
      let response: Response
      let result: { estado?: string; vista?: string; error?: string }
      try {
        response = await fetch(CANJE, {
          method: 'POST', cache: 'no-store', redirect: 'error',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            referencia, caso: String(form.get('caso') ?? '').trim(), intento: String(form.get('intento') ?? '').trim(),
            actor: String(form.get('actor') ?? '').trim() || null, sede: sede ? Number(sede) : null, retomar,
          }),
        })
        if (response.status >= 500) throw new Error(INCIERTO)
        result = await response.json()
      } catch {
        setRetomar(true)
        setError(INCIERTO)
        return
      }
      if (!response.ok) {
        setError(result.error === 'sesion_emitida_sin_cookie' ? 'La sesión fue emitida y la cookie no llegó. ' + DEV : retomar ? DEV : ERROR)
        return
      }
      const { estado, vista } = result
      if (typeof vista !== 'string' || !/^\/(?:[a-z0-9-]+(?:\/[a-z0-9-]+)*)?$/.test(vista)) throw new Error(ERROR)
      if (estado === 'preparada' || estado === 'recuperada') {
        window.location.replace(vista)
        return
      }
      if (estado !== 'estado-previo') throw new Error(ERROR)
      setPrevio(vista)
    } catch {
      setError(ERROR)
    } finally {
      setBusy(false)
    }
  }

  return (
    <main className="mx-auto max-w-lg px-6 py-10">
      <h1 className="mb-6 text-2xl font-semibold">Acceso de QA por rol</h1>
      <form onSubmit={enviar} className="space-y-4">
        <fieldset disabled={busy} className="space-y-3">
          <label className="block">Caso <input name="caso" className="block w-full rounded border p-2" maxLength={80} required /></label>
          <label className="block">Intento <input name="intento" className="block w-full rounded border p-2" maxLength={80} required /></label>
          <label className="block">Actor ficticio <input name="actor" className="block w-full rounded border p-2" maxLength={150} /></label>
          <label className="block">ID de sede <input name="sede" className="block w-full rounded border p-2" type="number" min="1" step="1" /></label>
          <label className="block">Archivo privado de referencia <input name="archivo" className="block w-full" type="file" accept="application/json,.json" required /></label>
          <button type="submit" className="rounded border px-4 py-2 font-medium">
            {busy ? 'Verificando…' : retomar ? 'Comprobar entrega' : 'Preparar acceso'}
          </button>
        </fieldset>
      </form>
      {error && <p role="alert" className="mt-4">{error}</p>}
      {previo && <p role="status" className="mt-4">Estado previo listo. <a className="underline" href={previo}>Abrir el flujo ordinario</a></p>}
    </main>
  )
}
