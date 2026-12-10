"""Pruebas de las guardas HTTP de la entrega de sesión de QA."""

from time import time
from unittest.mock import patch

from django.test import SimpleTestCase, override_settings


class QaSessionGateTests(SimpleTestCase):
    """Acredita el cierre del canje para entornos y asignaciones ajenos."""

    # Falla si una llamada directa llega al custodio en un proceso ajeno a un montaje QA DEV.
    def test_canje_directo_cerrado_fuera_de_qa_dev(self):
        """Rechaza acceso directo al canje antes de invocar el custodio."""
        scenarios = [
            ('production', {'component': 'api'}, '/config.json'),
            ('staging', {'component': 'api'}, '/config.json'),
            ('development', None, '/config.json'),
            ('development', {'component': 'api'}, ''),
        ]
        for environment, identity, config in scenarios:
            with self.subTest(environment=environment, identity=bool(identity), config=bool(config)):
                with override_settings(DJANGO_ENV=environment, WAITER_QA_IDENTITY=identity):
                    with patch.dict('os.environ', WAITER_QA_MOUNT_CONFIG=config), patch('accounts.qa_session.resolver') as resolve:
                        response = self.client.post('/api/qa/v1/sesion', {}, content_type='application/json')
                        self.assertEqual(response.status_code, 404)
                        self.assertEqual(response.headers['Cache-Control'], 'no-store')
                        resolve.assert_not_called()

    # Falla si un contexto ajeno, una referencia vencida o un guion de acceso llega a la autenticación.
    def test_valida_la_asignacion_antes_de_autenticar(self):
        """Conserva el estado previo y rechaza identidades y vigencias inválidas."""
        origin = 'http://qa-a.waiter.localhost:3117'
        identity = {'component': 'api', 'sha': 'a' * 40}
        base = {'referencia': 'f' * 48, 'caso': 'M-01', 'intento': 'ci-1', 'actor': 'mesero', 'sede': 1}
        org = {'kind': 'organization', 'origin': origin, 'site': {'id': 1}}
        with override_settings(DJANGO_ENV='development', WAITER_QA_IDENTITY=identity, CORS_ALLOWED_ORIGINS=[origin]):
            with patch.dict('os.environ', WAITER_QA_MOUNT_CONFIG='/config.json'):
                for actor, expiration, purpose, status in [
                    ('cajero', time() + 20, 'preparacion', 403),
                    ('mesero', time() - 1, 'preparacion', 403),
                    ('mesero', time() + 20, 'login', 200),
                    ('mesero', time() + 20, 'registro', 200),
                    ('mesero', time() + 20, 'recuperacion', 200),
                ]:
                    with self.subTest(actor=actor, purpose=purpose, status=status):
                        record = {
                            'version': 1, 'expires_at': expiration, 'case': 'M-01', 'attempt': 'ci-1',
                            'context': {'identity': {'api': identity}, 'central': origin, 'mount_id': 'copia-a', 'sha': 'a' * 40},
                            'selection': {'actor': 'mesero', 'purpose': purpose, 'view': '/login'}, 'scope': org,
                        }
                        with patch('accounts.qa_session.resolver', return_value=record), patch('accounts.qa_session.abrir_sesion') as login:
                            response = self.client.post('/api/qa/v1/sesion', {**base, 'actor': actor},
                                                        content_type='application/json', HTTP_ORIGIN=origin,
                                                        HTTP_SEC_FETCH_SITE='same-origin')
                            self.assertEqual(response.status_code, status)
                            if status == 200:
                                self.assertEqual(response.json()['estado'], 'estado-previo')
                                self.assertFalse(response.cookies)
                            login.assert_not_called()
