import { fireEvent, render, screen, within } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { BillInfo } from '@/components/history/BillInfo'
import type { HistoryOrder, KitLine } from '@/lib/domain/orderState'
import { messages } from '@/lib/i18n/messages'
import { printReceipt } from '@/lib/print/settings'

jest.mock('@/lib/print/settings', () => ({ ...jest.requireActual('@/lib/print/settings'), printReceipt: jest.fn() }))

const line = (over: Partial<KitLine>): KitLine => ({ id: 1, uuid: 'u1', productId: 9, name: 'Hamburguesa', qty: 2, unitPrice: 25000, subtotal: 50000, total: 50000, note: '', courseId: null, readyAt: null, servedAt: null, ...over })
const LINES = [line({}), line({ id: 2, uuid: 'u2', name: 'Limonada', qty: 1, unitPrice: 9520, subtotal: 9520, total: 9520 })]
const order = (over: Partial<HistoryOrder> = {}): HistoryOrder => ({ id: 7, number: 'DI-007', type: 'dine_in', state: 'paid', tableId: 3, tableNumber: 4, customer: 'Ana', startedAt: '2026-10-03 18:30:00', subtotal: 55000, total: 59520, tax: 4520, tip: 0, change: 0, payments: [], lines: LINES, courses: [], ...over })
const mount = (o: HistoryOrder | null, onRefund?: () => void) =>
  render(<NextIntlClientProvider locale="es" messages={messages}><BillInfo order={o} lines={o?.lines ?? []} company="Burger House" onRefund={onRefund} /></NextIntlClientProvider>)
const bill = () => screen.getAllByRole('complementary', { name: 'Información de la cuenta' })[0]

beforeEach(() => jest.clearAllMocks())

// Falla si sin pedido elegido no se invita a tocar uno de la lista.
it('sin pedido invita a elegir uno', () => {
  mount(null)
  expect(bill()).toHaveTextContent('Selecciona una cuenta')
  expect(screen.queryByRole('button', { name: /Imprimir/ })).not.toBeInTheDocument()
})

// Falla si la cuenta no muestra mesa, cliente, número y tipo, las líneas con unitario y cantidad, o si el subtotal no
// coincide con el subtotal persistido.
it('muestra cabecera, líneas y totales de la cuenta', () => {
  mount(order())
  const b = bill()
  expect(b).toHaveTextContent('Ana'); expect(b).toHaveTextContent('Pedido# DI-007 / En mesa')
  expect(within(b).getByText('4')).toBeInTheDocument()
  const items = within(b).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('Hamburguesa'); expect(items[0]).toHaveTextContent('$ 25.000'); expect(items[0]).toHaveTextContent('x 2'); expect(items[0]).toHaveTextContent('$ 50.000')
  expect(within(b).getByText('Subtotal').nextSibling).toHaveTextContent('$ 55.000')
  expect(within(b).getByText('Impuestos').nextSibling).toHaveTextContent('$ 4.520')
  expect(within(b).getByText('Total a pagar').nextSibling).toHaveTextContent('$ 59.520')
  expect(within(b).queryByText('Devuelto')).not.toBeInTheDocument()
})

// Falla si una cuenta pagada mezcla propina con subtotal o pierde los datos del mismo pago al componer el recibo.
it('WT-123 muestra los importes y la referencia de DI-001 en la cuenta y el comprobante', () => {
  const { container } = mount(order({
    number: 'DI-001', subtotal: 20000, tax: 2280, tip: 2000, total: 24280,
    payments: [{ id: 10, method: 'Datáfono QA', amount: 24280, reference: 'QA-WT022-C07-0001' }],
  }))
  const account = within(bill())
  expect(account.getByText('Subtotal').parentElement).toHaveTextContent('Subtotal$ 20.000')
  expect(account.getByText('Impuestos').parentElement).toHaveTextContent('Impuestos$ 2.280')
  expect(account.getByText('Propina', { selector: 'span:not(.receipt span)' }).parentElement).toHaveTextContent('Propina$ 2.000')
  expect(account.getByText('Total a pagar').parentElement).toHaveTextContent('Total a pagar$ 24.280')
  const payment = within(account.getByRole('list', { name: 'Pagos' })).getByRole('listitem')
  expect(payment).toHaveTextContent('Datáfono QA · QA-WT022-C07-0001$ 24.280')

  const receipt = within(container.querySelector<HTMLElement>('.receipt')!)
  expect(receipt.getByText('No. DI-001')).toBeInTheDocument()
  expect(receipt.getByText('Consumo').parentElement).toHaveTextContent('Consumo22.280')
  expect(receipt.getByText('Propina').parentElement).toHaveTextContent('Propina2.000')
  expect(receipt.getByText('Datáfono QA · QA-WT022-C07-0001').parentElement).toHaveTextContent('QA-WT022-C07-000124.280')
})

// Falla si se exige un voucher de efectivo, se inventa propina o se pierde el cambio registrado.
it('WT-123 muestra el pago en efectivo sin referencia y su cambio', () => {
  const { container } = mount(order({
    change: 480,
    payments: [{ id: 11, method: 'Efectivo', amount: 59520, reference: '' }],
  }))
  const account = within(bill())
  expect(account.queryByText('Propina')).not.toBeInTheDocument()
  const payment = within(account.getByRole('list', { name: 'Pagos' })).getByRole('listitem')
  expect(payment).toHaveTextContent('Efectivo$ 59.520')
  expect(account.getByText('Cambio', { selector: 'span:not(.receipt span)' }).parentElement).toHaveTextContent('Cambio$ 480')
  expect(within(container.querySelector<HTMLElement>('.receipt')!).getByText('Cambio').parentElement).toHaveTextContent('Cambio480')
})

// Falla si un pedido sin cliente ni mesa sale sin nombre o con una mesa vacía.
it('sin cliente ni mesa dice «Sin nombre» y no pinta la mesa', () => {
  mount(order({ customer: '', tableNumber: null, type: 'takeout' }))
  expect(bill()).toHaveTextContent('Sin nombre')
  expect(bill()).toHaveTextContent('Para llevar')
})

// Falla si «Imprimir» no imprime el recibo, o si el recibo imprimible no está en la página con las líneas del pedido.
it('imprime el recibo del pedido', () => {
  mount(order())
  fireEvent.click(screen.getByRole('button', { name: 'Imprimir' }))
  expect(printReceipt).toHaveBeenCalledTimes(1)
  expect(screen.getByText('1 × Limonada')).toBeInTheDocument()
  expect(screen.getByText('Burger House')).toBeInTheDocument()
})

// Falla si «Devolver» no aparece cuando se puede, si no avisa al tocarlo, o si lo devuelto no se resta a la vista.
it('ofrece devolver mientras quede algo y muestra lo devuelto', () => {
  const onRefund = jest.fn()
  const { unmount } = mount(order({ refunded: 10000 }), onRefund)
  expect(within(bill()).getByText('Devuelto').nextSibling).toHaveTextContent('− $ 10.000')
  fireEvent.click(screen.getByRole('button', { name: 'Devolver' }))
  expect(onRefund).toHaveBeenCalled()
  unmount()
  mount(order({ refunded: 59520 }), onRefund)
  expect(screen.queryByRole('button', { name: 'Devolver' })).not.toBeInTheDocument()
})

// Falla si se ofrece devolver cuando quien muestra la cuenta no permite devoluciones.
it('sin permiso de devolver no ofrece el botón', () => {
  mount(order())
  expect(bill()).toHaveTextContent('Pedido# DI-007')
  expect(screen.queryByRole('button', { name: 'Devolver' })).not.toBeInTheDocument()
})
