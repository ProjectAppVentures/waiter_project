import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { ReservationTimeline, TimelineSkeleton } from '@/components/reservations/ReservationTimeline'
import { FloorSwitcher } from '@/components/tables/FloorHeader'
import type { ReservationCard } from '@/lib/domain/reservations'
import { messages } from '@/lib/i18n/messages'

// Falla si el selector de piso desaparece o deja de responder mientras carga, sin mesas o tras un error.
it.each(['loading', 'empty', 'error'] as const)('keeps floor navigation available in the %s state', (state) => {
  const change = jest.fn()
  const floorSelector = <FloorSwitcher stacked floors={[{ id: 1, name: 'Interior' }, { id: 2, name: 'Terraza' }]} activeId={1} onChange={change} />
  render(<NextIntlClientProvider locale="es" messages={messages}>
    {state === 'loading' ? <TimelineSkeleton floorSelector={floorSelector} />
      : <ReservationTimeline floorSelector={floorSelector} slots={[]} tables={[]} onOpen={jest.fn()} error={state === 'error' ? 'No se pudo cargar' : null} />}
  </NextIntlClientProvider>)
  fireEvent.change(screen.getByRole('combobox', { name: 'Cambiar de piso' }), { target: { value: '2' } })
  expect(change).toHaveBeenCalledWith(2)
  if (state === 'error') expect(screen.getByRole('alert')).toHaveTextContent('No se pudo cargar')
})

// Falla si una reserva en su mesa desaparece de la grilla o al pulsarla abre otra ficha.
it('shows a reservation in the grid and opens the same card', () => {
  const reservation: ReservationCard = {
    id: 38,
    name: 'RV038',
    customerName: 'Ana Pérez',
    people: 2,
    babyChair: false,
    state: 'confirmed',
    date: '2026-10-02',
    timeStart: 15,
    timeEnd: 16,
    label: '15:00',
    timeLabel: '15:00 – 16:00',
    tableId: 1,
    tableNumber: 1,
    tableNumbers: [1],
    tableIds: [1],
    floorId: 1,
    floorName: 'Salón',
    depositState: 'pending',
    prepMinutes: '30',
  }
  const onOpen = jest.fn()
  render(
    <NextIntlClientProvider locale="es" messages={messages}>
      <ReservationTimeline
        slots={[{ time: 15, label: '15:00', past: false }, { time: 15.5, label: '15:30', past: false }]}
        tables={[{ id: 1, tableNumber: 1, name: 'Mesa 1', seats: 4, floorId: 1, reservations: [reservation] }]}
        onOpen={onOpen}
      />
    </NextIntlClientProvider>,
  )

  const card = screen.getByRole('button', { name: /Ana Pérez/ })
  expect(card).toHaveTextContent('ID# RV038')
  fireEvent.click(card)
  expect(onOpen).toHaveBeenCalledTimes(1)
  expect(onOpen).toHaveBeenCalledWith(reservation)
})
