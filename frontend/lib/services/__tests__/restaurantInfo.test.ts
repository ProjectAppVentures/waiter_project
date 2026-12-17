import { coreFetch } from '@/lib/services/core/http'
import { getRestaurantInfo, saveRestaurantInfo } from '@/lib/services/restaurantInfo'

jest.mock('@/lib/services/core/http', () => ({ ...jest.requireActual('@/lib/services/core/http'), coreFetch: jest.fn() }))
const m = jest.mocked(coreFetch)
beforeEach(() => m.mockReset())

const restaurant = { id: '2', name: 'Laureles', street: '', city: '', phone: '', latitude: '', longitude: '', access_margin_minutes: 241 }
const info = { id: 2, name: 'Laureles', street: '', city: '', phone: '', latitude: '', longitude: '', accessMargin: 241 }

// Falla si se altera la lectura de un margen legado o se reenvía al guardar contacto.
it('lee el margen legado y lo omite al guardar contacto', async () => {
  m.mockResolvedValueOnce({ restaurants: [restaurant] })
  await expect(getRestaurantInfo(2)).resolves.toEqual(info)
  m.mockResolvedValueOnce({ restaurant: { ...restaurant, phone: '3001234567' } })
  await expect(saveRestaurantInfo({ ...info, phone: '3001234567' })).resolves.toEqual({
    ...info, phone: '3001234567',
  })
  expect(m).toHaveBeenLastCalledWith('restaurants/2', {
    method: 'PATCH',
    body: { name: 'Laureles', street: '', city: '', phone: '3001234567', latitude: '', longitude: '' },
  })
})

// Falla si el servicio redondea, recorta o envía valores inválidos.
it.each([241, -1, 12.5, NaN])('rechaza %j antes del PATCH', async (invalid) => {
  await expect(saveRestaurantInfo(info, invalid)).rejects.toThrow(RangeError)
  expect(m).not.toHaveBeenCalled()
})

// Falla si un margen explícito válido se pierde o no se devuelve el valor confirmado por la API.
it.each([0, 239, 240])('envía y devuelve %i minutos sin normalizarlo', async (minutes) => {
  m.mockResolvedValueOnce({ restaurant: { ...restaurant, access_margin_minutes: minutes } })
  await expect(saveRestaurantInfo(info, minutes)).resolves.toEqual({ ...info, accessMargin: minutes })
  expect(m).toHaveBeenLastCalledWith('restaurants/2', {
    method: 'PATCH', body: expect.objectContaining({ access_margin_minutes: minutes }),
  })
})
