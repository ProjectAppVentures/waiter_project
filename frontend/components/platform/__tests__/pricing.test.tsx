import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'
import { useState } from 'react'

import { ClientPricingForm, effectiveLocal, pricingSummary } from '@/components/platform/ClientPricingForm'
import { OrganizationCreditsPanel } from '@/components/platform/OrganizationCredits'
import { PriceBookView } from '@/components/platform/PriceBookView'
import { grantCredits, organizationCredits, priceBook, savePriceBook, type ClientPricing, type PriceBook } from '@/lib/services/core/platform'
import { messages } from '@/lib/i18n/messages'
import { usePlatformStore } from '@/lib/stores/platformStore'

jest.mock('@/lib/services/core/platform', () => ({ priceBook: jest.fn(), savePriceBook: jest.fn(), organizationCredits: jest.fn(), grantCredits: jest.fn() }))

const book: PriceBook = {
  local_monthly: 150000, modules: { reservas: 0 }, on_exhausted: 'cobrar',
  unit_prices: { 'asistente_menu.mensaje_ia': 0, 'asistente_whatsapp.pedido_asistente': 500 },
  whatsapp_plans: [{ key: 'inicial', name: 'Inicial', monthly_price: 50000, included: { pedido_asistente: 100 } }],
  recharge_packs: [{ key: 'pedidos_100', name: '100 pedidos', module: 'asistente_whatsapp', unit: 'pedido_asistente', quantity: 100, price: 50000 }],
}
beforeEach(() => { jest.mocked(priceBook).mockResolvedValue(book); usePlatformStore.setState({ user: { id: '1', name: 'Ana', username: 'ana', email: '', role: 'admin' } }) })

// Falla si la lista estándar no guarda el precio por local, un plan de WhatsApp nuevo o un paquete de recarga, o si
// quien solo opera la plataforma puede cambiarla.
it('edita la lista de precios estándar', async () => {
  jest.mocked(savePriceBook).mockImplementation(async (b) => b as PriceBook)
  render(<PriceBookView />)
  fireEvent.change(await screen.findByLabelText('Precio por local al mes ($)'), { target: { value: '160000' } })
  fireEvent.click(screen.getByRole('button', { name: 'Agregar plan' }))
  const plans = screen.getByRole('region', { name: 'Planes del asistente de WhatsApp' })
  fireEvent.change(within(plans).getAllByLabelText('Nombre del plan')[1], { target: { value: 'Pro WhatsApp' } })
  fireEvent.change(within(plans).getAllByLabelText('Pedidos incluidos')[1], { target: { value: '500' } })
  fireEvent.click(screen.getByRole('button', { name: 'Guardar precios' }))
  await waitFor(() => expect(savePriceBook).toHaveBeenCalled())
  const saved = jest.mocked(savePriceBook).mock.calls[0][0] as PriceBook
  expect(saved.local_monthly).toBe(160000)
  expect(saved.whatsapp_plans[1]).toEqual({ key: 'pro_whatsapp', name: 'Pro WhatsApp', monthly_price: 0, included: { pedido_asistente: 500 } })
  expect(saved.recharge_packs).toEqual(book.recharge_packs)
})
// Falla si un operador de la plataforma puede editar o guardar la lista de precios.
it('solo lectura para quien opera', async () => {
  usePlatformStore.setState({ user: { id: '1', name: 'Ana', username: 'ana', email: '', role: 'operator' } })
  render(<PriceBookView />)
  expect(await screen.findByLabelText('Precio por local al mes ($)')).toBeDisabled()
  expect(screen.queryByRole('button', { name: 'Guardar precios' })).toBeNull()
})

function Harness({ initial }: { initial: ClientPricing }) {
  const [value, setValue] = useState(initial)
  return <><ClientPricingForm value={value} onChange={setValue} book={book} /><output data-testid="value">{JSON.stringify(value)}</output></>
}
const value = () => JSON.parse(screen.getByTestId('value').textContent!) as ClientPricing

// Falla si un cliente Estándar guarda valores propios (dejaría de seguir la lista), si Personalizado no deja cambiar el
// precio por local o los pedidos incluidos de su plan, o si lo vacío no vuelve al estándar.
it('precios estándar o personalizados del cliente', () => {
  render(<Harness initial={{ mode: 'estandar', whatsapp_plan: null }} />)
  expect(screen.queryByLabelText('Precio por local al mes (COP)')).toBeNull()
  fireEvent.change(screen.getByLabelText('Plan del asistente de WhatsApp'), { target: { value: 'inicial' } })
  expect(value()).toEqual({ mode: 'estandar', whatsapp_plan: 'inicial', whatsapp: null })
  fireEvent.click(screen.getByRole('radio', { name: /Personalizado/ }))
  fireEvent.change(screen.getByLabelText('Precio por local al mes (COP)'), { target: { value: '120000' } })
  fireEvent.change(screen.getByLabelText('Pedidos incluidos al mes'), { target: { value: '300' } })
  fireEvent.change(screen.getByLabelText('Pedido de WhatsApp extra ($)'), { target: { value: '400' } })
  expect(value()).toMatchObject({ mode: 'personalizado', local_monthly: 120000, whatsapp: { monthly_price: 50000, included: { pedido_asistente: 300 } }, unit_prices: { 'asistente_whatsapp.pedido_asistente': 400 } })
  fireEvent.change(screen.getByLabelText('Pedido de WhatsApp extra ($)'), { target: { value: '' } })
  expect(value().unit_prices).toEqual({})
  fireEvent.click(screen.getByRole('radio', { name: /Estándar/ }))
  expect(value()).toEqual({ mode: 'estandar', whatsapp_plan: 'inicial' })
})

// Falla si el precio que se cobra no es el personalizado cuando lo hay, o el estándar cuando no.
it('precio por local que se aplica y resumen', () => {
  expect(effectiveLocal({ mode: 'estandar', local_monthly: 1 }, book)).toBe(150000)
  expect(effectiveLocal({ mode: 'personalizado', local_monthly: 90000 }, book)).toBe(90000)
  expect(effectiveLocal({ mode: 'personalizado' }, book)).toBe(150000)
  expect(pricingSummary({ mode: 'personalizado', local_monthly: 90000, whatsapp_plan: 'inicial' }, book)).toBe('Precios personalizados · $ 90.000 por local al mes · WhatsApp Inicial')
})

// Falla si el saldo de recargas no se ve por unidad con sus movimientos, si una cortesía se da sin motivo, o si quien
// opera puede darla.
it('saldo de recargas y cortesías', async () => {
  const credits = { balances: [{ module: 'asistente_whatsapp', unit: 'pedido_asistente', unit_name: 'Pedidos del asistente', balance: 150 }],
    movements: [{ id: 1, at: '2026-10-03T15:00:00Z', kind: 'recarga' as const, module: 'asistente_whatsapp', unit: 'pedido_asistente', quantity: 100, amount: 50000, reference: 'Cuenta 12', actor: null }] }
  jest.mocked(organizationCredits).mockResolvedValue(credits)
  jest.mocked(grantCredits).mockResolvedValue({ ...credits, balances: [{ ...credits.balances[0], balance: 200 }] })
  const { unmount } = render(<NextIntlClientProvider locale="es" messages={messages}><OrganizationCreditsPanel slug="frisby" canEdit /></NextIntlClientProvider>)
  expect(await screen.findByRole('list', { name: 'Saldo de recargas' })).toHaveTextContent('Pedidos del asistente: 150')
  expect(screen.getByRole('table', { name: 'Movimientos de recargas' })).toHaveTextContent('Recarga pagada')
  fireEvent.click(screen.getByRole('button', { name: 'Dar saldo de cortesía' }))
  const dialog = screen.getByRole('dialog', { name: 'Saldo de cortesía' })
  fireEvent.change(within(dialog).getByLabelText('Cantidad'), { target: { value: '50' } })
  expect(within(dialog).getByRole('button', { name: 'Dar saldo' })).toBeDisabled()
  fireEvent.change(within(dialog).getByLabelText('Motivo'), { target: { value: 'Compensación por caída' } })
  fireEvent.click(within(dialog).getByRole('button', { name: 'Dar saldo' }))
  await waitFor(() => expect(grantCredits).toHaveBeenCalledWith('frisby', { module: 'asistente_whatsapp', unit: 'pedido_asistente', quantity: 50, reason: 'Compensación por caída' }))
  expect(await screen.findByRole('list', { name: 'Saldo de recargas' })).toHaveTextContent('200')
  unmount()
  render(<OrganizationCreditsPanel slug="frisby" canEdit={false} />)
  await screen.findByRole('list', { name: 'Saldo de recargas' })
  expect(screen.queryByRole('button', { name: 'Dar saldo de cortesía' })).toBeNull()
})

// Falla si Precios carece de búsqueda en algún rol, filtrar permite una escritura o limpiar pierde la tarifa vigente.
it.each(['operator', 'admin'] as const)('WT-137 filtra una tarifa presente y otra ausente con rol %s', async (role) => {
  usePlatformStore.setState({ user: { id: '1', name: 'Ana', username: 'ana', email: '', role } })
  jest.mocked(priceBook).mockClear()
  jest.mocked(savePriceBook).mockClear()
  render(<PriceBookView />)

  const search = await screen.findByRole('searchbox', { name: 'Buscar tarifa' })
  const monthly = () => screen.getByLabelText('Precio por local al mes ($)')
  const unit = 'Asistente de WhatsApp · por pedido ($)'
  expect(search).toBeEnabled()
  expect(monthly()).toHaveValue(150000)
  expect(screen.getByLabelText(unit)).toBeInTheDocument()

  fireEvent.change(search, { target: { value: '  PRECIO POR LOCAL  ' } })
  expect(monthly()).toHaveValue(150000)
  expect(screen.queryByLabelText(unit)).not.toBeInTheDocument()
  if (role === 'operator') {
    expect(monthly()).toBeDisabled()
    expect(screen.queryByRole('button', { name: 'Guardar precios' })).not.toBeInTheDocument()
  } else {
    expect(monthly()).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Guardar precios' })).toBeEnabled()
  }

  fireEvent.change(search, { target: { value: 'Tarifa QA inexistente' } })
  expect(screen.getByRole('status')).toHaveTextContent('No se encontraron tarifas.')
  expect(screen.queryByLabelText('Precio por local al mes ($)')).not.toBeInTheDocument()

  fireEvent.change(search, { target: { value: '' } })
  expect(monthly()).toHaveValue(150000)
  expect(screen.getByLabelText(unit)).toBeInTheDocument()
  expect(priceBook).toHaveBeenCalledTimes(1)
  expect(savePriceBook).not.toHaveBeenCalled()
})

// Falla si Guardar desde un filtro edita otro índice o pierde tarifas de planes y paquetes que quedaron ocultos.
it('WT-137 guarda las tarifas elegidas y conserva el catálogo oculto', async () => {
  const secondPlan = { key: 'pro', name: 'WhatsApp Pro', monthly_price: 70000, included: { pedido_asistente: 300 } }
  const secondPack = { ...book.recharge_packs[0], key: 'pedidos_500', name: 'Paquete Quinientos', quantity: 500, price: 220000 }
  const catalog = { ...book, whatsapp_plans: [...book.whatsapp_plans, secondPlan], recharge_packs: [...book.recharge_packs, secondPack] }
  jest.mocked(priceBook).mockResolvedValueOnce(catalog)
  jest.mocked(savePriceBook).mockClear().mockImplementation(async (body) => body as PriceBook)
  render(<PriceBookView />)
  const search = await screen.findByRole('searchbox', { name: 'Buscar tarifa' })

  fireEvent.change(search, { target: { value: 'WhatsApp Pro' } })
  const plans = screen.getByRole('region', { name: 'Planes del asistente de WhatsApp' })
  expect(within(plans).getByLabelText('Nombre del plan')).toHaveValue(secondPlan.name)
  fireEvent.change(within(plans).getByLabelText('Precio mensual ($)'), { target: { value: '71000' } })

  fireEvent.change(search, { target: { value: 'Paquete Quinientos' } })
  const packs = screen.getByRole('region', { name: 'Paquetes de recarga' })
  expect(within(packs).getByLabelText('Nombre del paquete')).toHaveValue(secondPack.name)
  fireEvent.change(within(packs).getByLabelText('Precio ($)'), { target: { value: '230000' } })
  fireEvent.click(screen.getByRole('button', { name: 'Guardar precios' }))

  expect(await screen.findByRole('status')).toHaveTextContent('Lista de precios guardada.')
  expect(savePriceBook).toHaveBeenCalledWith({
    ...catalog,
    whatsapp_plans: [book.whatsapp_plans[0], { ...secondPlan, monthly_price: 71000 }],
    recharge_packs: [book.recharge_packs[0], { ...secondPack, price: 230000 }],
  })
})

// Falla si renombrar una tarifa filtrada elimina el campo activo o si limpiar pierde el borrador.
it('WT-137 mantiene visible el plan mientras se renombra y conserva el borrador al limpiar', async () => {
  render(<PriceBookView />)
  const search = await screen.findByRole('searchbox', { name: 'Buscar tarifa' })
  fireEvent.change(search, { target: { value: 'Inicial' } })
  const name = screen.getByLabelText('Nombre del plan')
  fireEvent.focus(name)
  fireEvent.change(name, { target: { value: 'Esencial' } })
  expect(screen.getByLabelText('Nombre del plan')).toHaveValue('Esencial')
  fireEvent.blur(name)
  expect(screen.getByRole('status')).toHaveTextContent('No se encontraron tarifas.')

  fireEvent.change(search, { target: { value: '' } })
  expect(screen.getByLabelText('Nombre del plan')).toHaveValue('Esencial')
})

// Falla si agregar bajo un filtro esconde la fila nueva o si quitar una fila filtrada toca otro plan.
it('WT-137 permite agregar y quitar planes sin alterar el índice de la fila filtrada', async () => {
  render(<PriceBookView />)
  const search = await screen.findByRole('searchbox', { name: 'Buscar tarifa' })
  fireEvent.change(search, { target: { value: 'Inicial' } })
  fireEvent.click(screen.getByRole('button', { name: 'Agregar plan' }))
  expect(search).toHaveValue('')
  const [, added] = screen.getAllByLabelText('Nombre del plan')
  fireEvent.change(added, { target: { value: 'Pro WhatsApp' } })

  fireEvent.change(search, { target: { value: 'Pro WhatsApp' } })
  fireEvent.click(screen.getByRole('button', { name: 'Quitar el plan Pro WhatsApp' }))
  fireEvent.change(search, { target: { value: '' } })
  expect(screen.getByLabelText('Nombre del plan')).toHaveValue('Inicial')
})
