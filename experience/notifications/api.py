"""Lectura de avisos limitada a los destinatarios de la sesión."""
from django.db import transaction
from rest_framework.response import Response

from accounts.authentication import pos_session
from accounts.models import Account
from tenancy.http import ContractView, model_dict, require
from .models import NotificationRead
from .services import notifications_for_account


class NotificationsView(ContractView):
    def get(self, request):
        rows = notifications_for_account(pos_session(request).account)
        try:
            limit = int(request.query_params.get('limit', '50'))
        except ValueError:
            limit = 0
        require(1 <= limit <= 500, 'El límite debe estar entre 1 y 500.', 'invalid_data', 400)
        fields = ('id', 'restaurant_id', 'recipient_id', 'kind', 'title', 'body', 'res_model', 'res_id',
                  'action', 'action_done', 'read', 'created_at')
        notifications = []
        for row in rows[:limit]:
            notice = model_dict(row, fields)
            notice['read'] = row.read or row.read_by_account
            if row.kind == 'kitchen' and row.res_model == 'sales.Order':
                notice['order_id'] = row.res_id
            notifications.append(notice)
        return Response({'notifications': notifications})

    @transaction.atomic
    def post(self, request, pk=None):
        account = pos_session(request).account
        # La marca individual y la masiva se serializan para la misma cuenta.
        Account.objects.select_for_update().only('pk').get(pk=account.pk)
        rows = notifications_for_account(account)
        if pk is not None:
            rows = rows.filter(pk=pk)
            require(rows.exists(), 'No encontramos este aviso.', 'not_found', 404)
        unread_ids = list(rows.filter(read=False, read_by_account=False).order_by().values_list('pk', flat=True))
        NotificationRead.objects.bulk_create(
            [NotificationRead(account=account, notification_id=notice_id) for notice_id in unread_ids],
            batch_size=500,
        )
        return Response({'ok': True})
