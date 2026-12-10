"""Entrega por navegador de una referencia privada del lanzador QA."""

import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from rest_framework.response import Response

from tenancy.http import ContractView, Problem, payload, require
from tenancy.models import Organization, PlatformSession, PlatformUser
from tenancy.two_factor import create_session

from .authentication import set_cookie
from .models import Account, Session
from .services import digest, open_pos_session
from .universal import login_everywhere, redeem_pass, throttled

ROOT = Path(__file__).resolve().parents[2]
COOKIES = ('waiter_sid', 'waiter_platform_sid')


def resolver(config, data):
    try:
        result = subprocess.run(
            [sys.executable, str(ROOT / 'scripts/calidad/sesion_qa.py'), 'resolver',
             '--config', config, '--caso', data['caso'], '--intento', data['intento']],
            cwd=ROOT, input=data['referencia'], capture_output=True, text=True, check=True, timeout=100,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError):
        raise Problem('referencia_no_admitida', 'La referencia no es vigente en esta copia.', 403) from None


def credencial(path, section, actor):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise ValueError()
            password = json.load(stream)[section][actor]
            if not isinstance(password, str) or len(password) < 8:
                raise ValueError()
            return password
    except (OSError, ValueError, KeyError, TypeError):
        raise Problem('acceso_no_disponible', 'Falta el acceso ficticio protegido.', 409) from None


def vigente(record):
    require(record['expires_at'] > time.time(), 'La referencia venció.', 'referencia_no_admitida', 403)


@transaction.atomic
def abrir_sesion(request, record, receipt, key):
    scope = record['scope']
    actor = record['selection']['actor']
    pos = scope['kind'] == 'organization'
    if pos:
        organization = Organization.objects.select_for_update().filter(pk=scope['org_id'], slug=scope['org']).first()
        require(organization, 'La organización asignada no está disponible.', 'actor_ajeno', 403)
        accounts = Account.objects.select_related('organization').filter(
            pk=scope['id'], organization=organization, username=actor, role=scope['role'], active=True, activated=True,
        )
        platforms = PlatformUser.objects.none()
        user = accounts.select_for_update().first()
    else:
        accounts = Account.objects.none()
        platforms = PlatformUser.objects.filter(
            pk=scope['id'], username=actor, role=scope['role'], active=True, activated=True, two_factor=False,
        )
        user = platforms.select_for_update().first()
    require(user, 'El actor asignado no está disponible.', 'actor_ajeno', 403)
    require(not user.sessions.filter(expires__gt=timezone.now()).exists(),
            'El actor conserva una sesión vigente.', 'contexto_ocupado', 409)

    data = {'login': actor, 'password': credencial(record['credentials_ref'], 'accounts' if pos else 'platform', actor)}
    vigente(record)
    destinations = throttled(request, data, lambda: login_everywhere(data, [accounts, platforms]))
    destination = destinations[0]
    require(destination.get('pass'), 'El ingreso ordinario no admite la sesión.', 'acceso_no_disponible', 409)
    vigente(record)
    if pos:
        item = redeem_pass(destination['pass'], account_id=user.pk)
        _, session, token, _ = open_pos_session(organization, item.account, scope['site']['id'])
    else:
        item = redeem_pass(destination['pass'], platform_user_id=user.pk)
        _, session, token = create_session(item.platform_user)
    # Registra la entrega sólo al confirmar la sesión. El recibo privado no guarda la cookie.
    timeout = max(1, int(record['expires_at'] - time.time()))
    transaction.on_commit(lambda: cache.set(key, session.pk, timeout))
    return set_cookie(Response(receipt), COOKIES[0 if pos else 1], token, session.expires)


def retomar_sesion(request, scope, receipt, key):
    session_id = cache.get(key)
    require(session_id is not None, 'No se pudo confirmar el intento. Devuelve la entrega a DEV.',
            'entrega_sin_confirmar', 409)
    if scope['kind'] == 'organization':
        token = request.COOKIES.get(COOKIES[0], '')
        valid = Session.objects.filter(
            pk=session_id, token_hash=digest(token), expires__gt=timezone.now(), support_grant__isnull=True,
            account_id=scope['id'], account__active=True, account__activated=True, account__organization_id=scope['org_id'],
            restaurant_id=scope['site']['id'],
        ).exists()
    else:
        token = request.COOKIES.get(COOKIES[1], '')
        valid = PlatformSession.objects.filter(
            pk=session_id, token_hash=digest(token), expires__gt=timezone.now(),
            user_id=scope['id'], user__active=True, user__activated=True,
        ).exists()
    require(valid, 'DEV debe conciliar la sesión emitida antes de renovar el acceso.',
            'sesion_emitida_sin_cookie', 409)
    return Response({**receipt, 'estado': 'recuperada'})


class QaAccessView(ContractView):
    fetch_sites = ('same-origin',)

    def dispatch(self, request, *args, **kwargs):
        self.config = os.environ.get('WAITER_QA_MOUNT_CONFIG')
        if settings.DJANGO_ENV != 'development' or not settings.WAITER_QA_IDENTITY or not self.config:
            return JsonResponse({'error': 'not_found'}, status=404, headers={'Cache-Control': 'no-store'})
        return super().dispatch(request, *args, **kwargs)

    def finalize_response(self, *args, **kwargs):
        response = super().finalize_response(*args, **kwargs)
        response['Cache-Control'] = 'no-store'
        return response

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        origin = request.headers.get('Origin')
        require(request.META.get('REMOTE_ADDR') in ('127.0.0.1', '::1')
                and origin in settings.CORS_ALLOWED_ORIGINS and origin != settings.DINER_PUBLIC_URL
                and request.headers.get('Sec-Fetch-Site') in self.fetch_sites,
                'La ruta no existe.', 'not_found', 404)


class QaContextView(QaAccessView):
    fetch_sites = ('same-origin', 'same-site')

    def post(self, request):
        return Response({'ocupado': any(cookie in request.COOKIES for cookie in COOKIES)})


class QaSessionView(QaAccessView):
    def post(self, request):
        identity = settings.WAITER_QA_IDENTITY
        origin = request.headers.get('Origin')
        fields = ('referencia', 'caso', 'intento', 'actor', 'sede')
        data = payload(request.data, (*fields, 'retomar'), fields)
        retomar = data.get('retomar', False)
        require(isinstance(data['referencia'], str) and re.fullmatch(r'[a-f0-9]{48}', data['referencia'])
                and all(isinstance(data[key], str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', data[key])
                        for key in ('caso', 'intento'))
                and (data['actor'] is None or isinstance(data['actor'], str))
                and (data['sede'] is None or type(data['sede']) is int) and type(retomar) is bool,
                'Revisa el caso y sus datos de acceso.', 'invalid_data')
        if not retomar:
            require(not any(cookie in request.COOKIES for cookie in COOKIES),
                    'Se requiere un contexto limpio.', 'contexto_ocupado', 409)

        record = resolver(self.config, data)
        context, selection, scope = (record[key] for key in ('context', 'selection', 'scope'))
        prepara = selection['purpose'] == 'preparacion'
        require(identity == context['identity']['api'] and data['actor'] == selection['actor']
                and data['sede'] == scope.get('site', {}).get('id')
                and origin == (scope['origin'] if prepara else context['central'])
                and (not prepara or scope['kind'] in ('organization', 'platform')),
                'La referencia es ajena al actor, la sede o el origen.', 'referencia_no_admitida', 403)
        vigente(record)
        receipt = {
            'version': 1, 'receta': record['version'], 'estado': 'preparada' if prepara else 'estado-previo',
            'caso': record['case'], 'intento': record['attempt'], 'copia': context['mount_id'], 'sha': context['sha'],
            'actor': selection['actor'], 'alcance': scope, 'proposito': selection['purpose'], 'vista': selection['view'],
        }
        if not prepara:
            return Response(receipt)
        key = 'waiter-qa-entrega:' + digest(identity['boot_id'] + ':' + data['referencia'])
        if retomar:
            return retomar_sesion(request, scope, receipt, key)
        return abrir_sesion(request, record, receipt, key)
