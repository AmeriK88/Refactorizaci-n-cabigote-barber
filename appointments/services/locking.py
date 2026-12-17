"""Transaction protocol for writers of booking availability."""

from contextlib import contextmanager
from functools import wraps
import logging

from django.contrib import messages
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, connection, transaction
from django.db.models import F
from django.shortcuts import redirect
from django.utils.decorators import method_decorator

from appointments.models import BookingAvailabilityLock


logger = logging.getLogger(__name__)


@contextmanager
def availability_write():
    if connection.vendor == "mysql":
        if not connection.get_autocommit() and not connection.in_atomic_block:
            raise ImproperlyConfigured(
                "El bloqueo de disponibilidad requiere autocommit fuera de atomic()."
            )
        with connection.cursor() as cursor:
            variable = "tx_isolation" if connection.mysql_is_mariadb else "transaction_isolation"
            cursor.execute(f"SELECT @@{variable}")
            isolation = cursor.fetchone()[0].replace("-", " ").lower()
        if isolation != "read committed":
            raise ImproperlyConfigured(
                "El bloqueo de disponibilidad requiere MySQL READ COMMITTED."
            )
    with transaction.atomic(durable=True):
        lock = BookingAvailabilityLock.objects.select_for_update().get(pk=1)
        BookingAvailabilityLock.objects.filter(pk=lock.pk).update(version=F("version") + 1)
        yield


def availability_post(view):
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if request.method != "POST":
            return view(request, *args, **kwargs)
        try:
            with availability_write():
                return view(request, *args, **kwargs)
        except OperationalError as error:
            if connection.vendor != "mysql" or not error.args or error.args[0] not in (1205, 1213):
                raise
            logger.warning("Conflicto de bloqueo de disponibilidad: %s", error)
            messages.error(
                request,
                "Otra operación está modificando la disponibilidad. Inténtalo de nuevo.",
            )
            return redirect(request.get_full_path())

    return wrapped


def notify_after_commit(request, notify, *args):
    def send():
        try:
            notify(*args)
        except Exception:
            logger.exception("La reserva se guardó, pero falló la notificación.")
            messages.warning(
                request,
                "La operación se guardó, pero no se pudo enviar la notificación.",
            )

    transaction.on_commit(send)


class AvailabilityDeleteAdminMixin:
    @method_decorator(availability_post)
    def delete_view(self, request, object_id, extra_context=None):
        return super().delete_view(request, object_id, extra_context)

    def response_action(self, request, queryset):
        if request.POST.get("action") == "delete_selected" and request.POST.get("post"):
            return self._protected_delete_action(request, queryset)
        return super().response_action(request, queryset)

    @method_decorator(availability_post)
    def _protected_delete_action(self, request, queryset):
        return super().response_action(request, queryset)


class AvailabilityAdminMixin(AvailabilityDeleteAdminMixin):
    @method_decorator(availability_post)
    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        return super().changeform_view(request, object_id, form_url, extra_context)
