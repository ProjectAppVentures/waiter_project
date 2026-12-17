import { fireEvent, render, screen } from '@testing-library/react'
import { NextIntlClientProvider } from 'next-intl'

import { RestaurantInfoForm } from '@/components/settings/RestaurantInfoForm'
import { messages } from '@/lib/i18n/messages'
import { coreFetch } from '@/lib/services/core/http'

jest.mock('@/lib/services/core/http', () => ({ ...jest.requireActual('@/lib/services/core/http'), coreFetch: jest.fn() }))
const server = jest.mocked(coreFetch)
const local = { id: 2, name: 'Laureles', street: 'Calle 10', city: 'Medellín', phone: '3001234567', latitude: '', longitude: '', accessMargin: 30 }
const asServer = (minutes = 30) => ({
  restaurant: { ...local, id: '2', access_margin_minutes: minutes },
})
beforeEach(() => { server.mockReset(); server.mockResolvedValue(asServer()) })

const show = (initial = local, onSaved = jest.fn()) =>
  render(<NextIntlClientProvider locale="es" messages={messages}><RestaurantInfoForm initial={initial} onSaved={onSaved} /></NextIntlClientProvider>)
const paste = (value: string) => fireEvent.change(screen.getByLabelText('Enlace de Google Maps'), { target: { value } })
const margin = () => screen.getByRole('spinbutton', { name: 'Margen de acceso al turno (minutos)' })
const save = () => screen.getByRole('button', { name: 'Guardar' })

// Falla si la ubicación sacada del enlace de Maps viaja como texto: el servidor exige números y respondería 400.
it('guarda la ubicación del enlace de Maps como números', async () => {
  show()
  paste('https://www.google.com/maps/place/Laureles/@6.21,-75.57,17z/data=!3d6.2088!4d-75.5675')
  fireEvent.click(screen.getByRole('button', { name: 'Guardar' }))
  expect(await screen.findByRole('status')).toHaveTextContent('Guardado.')
  expect(server).toHaveBeenCalledWith('restaurants/2', {
    method: 'PATCH', body: expect.objectContaining({ name: 'Laureles', latitude: 6.2088, longitude: -75.5675 }),
  })
  expect(server.mock.calls[0][1]?.body).not.toHaveProperty('access_margin_minutes')
})

// Falla si vaciar el enlace manda texto vacío (el servidor responde 400) en vez de borrar la ubicación con null.
it('borra la ubicación con null al vaciar el enlace', async () => {
  show({ ...local, latitude: '6.2088', longitude: '-75.5675' })
  paste('')
  fireEvent.click(screen.getByRole('button', { name: 'Guardar' }))
  expect(await screen.findByRole('status')).toHaveTextContent('Guardado.')
  expect(server).toHaveBeenCalledWith('restaurants/2', { method: 'PATCH', body: expect.objectContaining({ latitude: null, longitude: null }) })
})

// Falla si un margen inválido habilita Guardar o el error queda desligado del campo.
it.each(['241', '', '12.5', '-1'])('rechaza el margen editado %j', (invalid) => {
  show()
  fireEvent.change(margin(), { target: { value: invalid } })
  expect(save()).toBeDisabled()
  expect(margin()).toHaveAttribute('aria-invalid', 'true')
  expect(margin()).toHaveAccessibleDescription(expect.stringContaining('Ingresa un entero entre 0 y 240 minutos.'))
  fireEvent.click(save())
  expect(server).not.toHaveBeenCalled()
})

// Falla si la interfaz redondea un entero válido o mezcla el margen confirmado con el borrador.
it.each([0, 239, 240])('envía y confirma %i minutos exactos', async (minutes) => {
  server.mockResolvedValue(asServer(minutes))
  const onSaved = jest.fn()
  show(local, onSaved)
  fireEvent.change(margin(), { target: { value: String(minutes) } })
  fireEvent.click(save())
  expect(await screen.findByRole('status')).toHaveTextContent('Guardado.')
  expect(server.mock.calls[0][1]?.body).toHaveProperty('access_margin_minutes', minutes)
  expect(margin()).toHaveValue(minutes)
  expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ id: 2, accessMargin: minutes }))
})

// Falla si el margen legado impide editar contacto o impide confirmar una corrección explícita.
it('permite guardar contacto con margen legado y corregirlo después', async () => {
  server.mockResolvedValueOnce(asServer(241)).mockResolvedValueOnce(asServer(240))
  show({ ...local, accessMargin: 241 })
  fireEvent.change(screen.getByLabelText('Teléfono'), { target: { value: '3001234568' } })
  expect(margin()).toHaveValue(241)
  fireEvent.click(save())
  expect(await screen.findByRole('status')).toHaveTextContent('Guardado.')
  expect(server.mock.calls[0][1]?.body).toHaveProperty('phone', '3001234568')
  expect(server.mock.calls[0][1]?.body).not.toHaveProperty('access_margin_minutes')
  expect(margin()).toHaveValue(241)

  fireEvent.change(margin(), { target: { value: '240' } })
  fireEvent.click(save())
  expect(await screen.findByRole('status')).toHaveTextContent('Guardado.')
  expect(server.mock.calls[1][1]?.body).toHaveProperty('access_margin_minutes', 240)
})

// Falla si un rechazo de la API se propaga a Configuración como un valor guardado.
it('conserva el valor confirmado al reabrir después de un rechazo', async () => {
  const onSaved = jest.fn()
  server.mockRejectedValueOnce(new Error('invalid_data'))
  const { unmount } = show(local, onSaved)
  fireEvent.change(margin(), { target: { value: '240' } })
  fireEvent.click(save())
  expect(await screen.findByRole('alert')).toBeVisible()
  expect(onSaved).not.toHaveBeenCalled()

  unmount()
  show(local, onSaved)
  expect(margin()).toHaveValue(30)
})
