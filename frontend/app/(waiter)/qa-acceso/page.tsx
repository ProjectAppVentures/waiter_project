import { headers } from 'next/headers'
import { notFound } from 'next/navigation'

import { admiteAccesoQa, origenesDeAccesoQa } from '@/lib/server/qaRuntime'

import { FormularioAccesoQa } from './FormularioAccesoQa'

export default async function AccesoQa() {
  if (!admiteAccesoQa((await headers()).get('host') ?? '')) notFound()
  return <FormularioAccesoQa origenes={origenesDeAccesoQa()} />
}
