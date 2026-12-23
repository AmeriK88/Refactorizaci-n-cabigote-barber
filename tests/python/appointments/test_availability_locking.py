from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, time, timedelta
import os
from threading import Event, current_thread
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import Client, RequestFactory, TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from appointments.forms import CitaForm
from appointments.models import (
    BloqueoHora,
    BookingAvailabilityLock,
    Cita,
    FechaBloqueada,
    HorarioEspecial,
)
from appointments.services.locking import availability_post, availability_write, notify_after_commit
from appointments.services.availability import validate_service_duration_change
from services.models import Servicio


class AvailabilityLockTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.user = get_user_model().objects.create_user("client")
        self.service = Servicio.objects.create(
            nombre="Corte", descripcion="Corte", precio=15, duracion=30
        )
        self.day = timezone.localdate() + timedelta(days=14)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.client.force_login(self.admin)

    def booking(self, hour):
        return Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, hour)),
            hora=hour,
        )

    def version(self):
        return BookingAvailabilityLock.objects.get(pk=1).version

    def service_payload(self, minutes):
        return {
            "nombre": self.service.nombre,
            "descripcion": self.service.descripcion,
            "precio": "15.00",
            "duracion": str(minutes),
        }

    def test_missing_lock_fails_without_writing(self):
        BookingAvailabilityLock.objects.filter(pk=1).delete()
        with self.assertRaises(BookingAvailabilityLock.DoesNotExist):
            with availability_write():
                self.booking(time(10))
        self.assertFalse(Cita.objects.exists())

    def test_lock_version_and_write_roll_back_together(self):
        before = self.version()
        with self.assertRaisesMessage(ValueError, "rollback"):
            with availability_write():
                self.booking(time(10))
                raise ValueError("rollback")
        self.assertEqual(self.version(), before)
        self.assertFalse(Cita.objects.exists())

    def test_date_and_time_blocks_reject_existing_appointments(self):
        self.booking(time(10))
        before = self.version()
        response = self.client.post(
            reverse("admin:appointments_fechabloqueada_add"),
            {"fecha": self.day.isoformat(), "razon": ""},
        )
        self.assertContains(response, "reservas existentes")
        self.assertFalse(FechaBloqueada.objects.exists())
        response = self.client.post(
            reverse("admin:appointments_bloqueohora_add"),
            {"fecha": self.day.isoformat(), "hora_inicio": "10:15", "hora_fin": "11:00"},
        )
        self.assertContains(response, "reservas existentes")
        self.assertFalse(BloqueoHora.objects.exists())
        self.assertEqual(self.version(), before + 2)

    def test_blocks_can_be_created_without_conflicts(self):
        self.booking(time(10))
        response = self.client.post(
            reverse("admin:appointments_bloqueohora_add"),
            {"fecha": self.day.isoformat(), "hora_inicio": "10:30", "hora_fin": "11:00"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(BloqueoHora.objects.exists())
        response = self.client.post(
            reverse("admin:appointments_fechabloqueada_add"),
            {"fecha": (self.day + timedelta(days=1)).isoformat(), "razon": ""},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(FechaBloqueada.objects.exists())

    def test_existing_blocks_cannot_be_moved_to_conflicting_period(self):
        self.booking(time(10))
        date_block = FechaBloqueada.objects.create(fecha=self.day + timedelta(days=1))
        response = self.client.post(
            reverse("admin:appointments_fechabloqueada_change", args=[date_block.pk]),
            {"fecha": self.day.isoformat(), "razon": ""},
        )
        self.assertContains(response, "reservas existentes")
        date_block.refresh_from_db()
        self.assertNotEqual(date_block.fecha, self.day)
        hour_block = BloqueoHora.objects.create(
            fecha=self.day, hora_inicio=time(11), hora_fin=time(12)
        )
        response = self.client.post(
            reverse("admin:appointments_bloqueohora_change", args=[hour_block.pk]),
            {"fecha": self.day.isoformat(), "hora_inicio": "10:00", "hora_fin": "11:00"},
        )
        self.assertContains(response, "reservas existentes")
        hour_block.refresh_from_db()
        self.assertEqual(hour_block.hora_inicio, time(11))

    def test_service_duration_rejects_overlap(self):
        self.booking(time(10))
        self.booking(time(10, 30))
        response = self.client.post(
            reverse("admin:services_servicio_change", args=[self.service.pk]),
            self.service_payload(60),
        )
        self.assertContains(response, "conflicto con reservas existentes")
        self.service.refresh_from_db()
        self.assertEqual(self.service.duracion, 30)

    def test_service_duration_rejects_schedule_and_block_conflicts(self):
        self.booking(time(12, 30))
        response = self.client.post(
            reverse("admin:services_servicio_change", args=[self.service.pk]),
            self.service_payload(60),
        )
        self.assertContains(response, "conflicto con reservas existentes")
        Cita.objects.all().delete()
        self.booking(time(10))
        BloqueoHora.objects.create(
            fecha=self.day, hora_inicio=time(10, 30), hora_fin=time(11)
        )
        response = self.client.post(
            reverse("admin:services_servicio_change", args=[self.service.pk]),
            self.service_payload(60),
        )
        self.assertContains(response, "conflicto con reservas existentes")
        self.service.refresh_from_db()
        self.assertEqual(self.service.duracion, 30)

    def test_shorter_service_checks_other_bookings_using_new_duration(self):
        self.service.duracion = 90
        self.service.save()
        self.booking(time(10))
        self.booking(time(11))
        response = self.client.post(
            reverse("admin:services_servicio_change", args=[self.service.pk]),
            self.service_payload(30),
        )
        self.assertEqual(response.status_code, 302)
        self.service.refresh_from_db()
        self.assertEqual(self.service.duracion, 30)

    def test_duration_validation_reuses_daily_availability(self):
        self.booking(time(10))
        self.booking(time(11))
        with self.assertNumQueries(5):
            validate_service_duration_change(self.service, 30)

    def test_bulk_user_and_service_deletions_lock_before_cascade(self):
        self.booking(time(10))
        before = self.version()
        response = self.client.post(
            reverse("admin:auth_user_changelist"),
            {"action": "delete_selected", "_selected_action": [self.user.pk], "post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Cita.objects.exists())
        self.assertEqual(self.version(), before + 1)

        self.user = get_user_model().objects.create_user("another")
        self.booking(time(10))
        before = self.version()
        response = self.client.post(
            reverse("admin:services_servicio_delete", args=[self.service.pk]), {"post": "yes"}
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Cita.objects.exists())
        self.assertEqual(self.version(), before + 1)

    def test_ajax_retries_changes_and_never_takes_write_lock(self):
        self.client.force_login(self.user)
        url = reverse("appointments:availability_for_date")
        with patch("appointments.views.BookingAvailabilityLock.objects") as locks:
            locks.values_list.return_value.get.side_effect = [0, 1, 1, 1]
            response = self.client.get(
                url, {"date": self.day.isoformat(), "service_id": self.service.pk}
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(locks.values_list.return_value.get.call_count, 4)
        locks.select_for_update.assert_not_called()

        with patch("appointments.views.BookingAvailabilityLock.objects") as locks:
            locks.values_list.return_value.get.side_effect = [0, 1, 2, 3, 4, 5]
            response = self.client.get(
                url, {"date": self.day.isoformat(), "service_id": self.service.pk}
            )
        self.assertEqual(response.status_code, 503)
        self.assertIn("error", response.json())

    def test_unauthorized_cannot_delete_conflicting_schedule(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        self.booking(time(8))
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        self.client.force_login(staff)
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_delete", args=[special.pk]),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 403)
        self.assertTrue(HorarioEspecial.objects.filter(pk=special.pk).exists())


class NotificationTransactionTests(TransactionTestCase):
    def setUp(self):
        BookingAvailabilityLock.objects.get_or_create(pk=1)
        self.user = get_user_model().objects.create_user("client", email="test@example.com")
        self.service = Servicio.objects.create(
            nombre="Corte", descripcion="Corte", precio=15, duracion=30
        )
        self.day = timezone.localdate() + timedelta(days=14)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.client.force_login(self.user)

    def test_notification_runs_after_commit_and_failure_is_not_booking_failure(self):
        states = []

        def fail(*args):
            states.append(connection.in_atomic_block)
            raise OSError("mail unavailable")

        with patch("appointments.views.notify_booking_created", side_effect=fail):
            with self.assertLogs("appointments.services.locking", level="ERROR"):
                response = self.client.post(
                    reverse("appointments:reservar_cita"),
                    {"servicio": self.service.pk, "fecha": self.day.isoformat(), "hora": "10:00"},
                )
        self.assertEqual(states, [False])
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Cita.objects.exists())
        texts = [str(message) for message in get_messages(response.wsgi_request)]
        self.assertTrue(any("no se pudo enviar" in text for text in texts))
        self.assertTrue(any("cita confirmada" in text for text in texts))

    def test_rollback_discards_notification(self):
        with patch("appointments.views.notify_booking_created") as notify:
            with self.assertRaisesMessage(ValueError, "rollback"):
                with transaction.atomic():
                    notify_after_commit(None, notify, "client@example.com", object())
                    raise ValueError("rollback")
        notify.assert_not_called()

    def test_mysql_manual_transaction_without_atomic_fails_explicitly(self):
        with patch.object(connection, "vendor", "mysql"):
            with patch.object(connection, "get_autocommit", return_value=False):
                with self.assertRaises(ImproperlyConfigured):
                    with availability_write():
                        self.fail("An unowned transaction must not proceed")

    def test_update_and_cancellation_notify_after_commit(self):
        cita = Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(10))),
            hora=time(10),
        )
        states = []
        with patch("appointments.views.notify_booking_updated", side_effect=lambda *a: states.append(connection.in_atomic_block)):
            response = self.client.post(
                reverse("appointments:editar_cita", args=[cita.pk]),
                {"servicio": self.service.pk, "fecha": self.day.isoformat(), "hora": "10:30"},
            )
        self.assertEqual(response.status_code, 302)
        with patch("appointments.views.notify_booking_deleted", side_effect=lambda *a: states.append(connection.in_atomic_block)):
            response = self.client.post(reverse("appointments:eliminar_cita", args=[cita.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(states, [False, False])

    def test_recognized_deadlock_reports_error_only_after_rollback(self):
        @contextmanager
        def fake_write():
            with transaction.atomic():
                yield

        for code in (1205, 1213):
            with self.subTest(code=code):
                request = RequestFactory().post("/booking/")
                request.session = self.client.session
                request._messages = FallbackStorage(request)

                @availability_post
                def view(request):
                    BookingAvailabilityLock.objects.filter(pk=1).update(version=99)
                    raise OperationalError(code, "lock conflict")

                with patch("appointments.services.locking.availability_write", fake_write):
                    with patch.object(connection, "vendor", "mysql"):
                        response = view(request)
                self.assertEqual(response.status_code, 302)
                self.assertNotEqual(BookingAvailabilityLock.objects.get(pk=1).version, 99)
                self.assertTrue(any("Inténtalo de nuevo" in str(m) for m in get_messages(request)))


class AvailabilityMigrationTests(TransactionTestCase):
    def test_lock_migration_is_reversible_and_reseeds_single_row(self):
        table = BookingAvailabilityLock._meta.db_table
        try:
            MigrationExecutor(connection).migrate([("appointments", "0002_horarioespecial")])
            self.assertNotIn(table, connection.introspection.table_names())
        finally:
            MigrationExecutor(connection).migrate([("appointments", "0004_cita_horario_excepcional")])
        self.assertEqual(list(BookingAvailabilityLock.objects.values_list("pk", "version")), [(1, 0)])


@skipUnless(connection.vendor == "mysql", "Requires isolated MySQL/InnoDB")
class MySQLAvailabilityConcurrencyTests(TransactionTestCase):
    @classmethod
    def setUpClass(cls):
        expected = os.environ.get("CABIGOTE_MYSQL_CONCURRENCY_TEST_DB")
        actual = connection.settings_dict["NAME"]
        if not expected or expected != actual or not actual.startswith("test_"):
            raise RuntimeError("Se requiere una base MySQL aislada y autorizada explícitamente.")
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT TABLE_NAME, ENGINE FROM information_schema.TABLES "
                "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME IN "
                "('appointments_bookingavailabilitylock', 'appointments_cita', "
                "'appointments_horarioespecial', 'appointments_fechabloqueada', "
                "'appointments_bloqueohora', 'services_servicio', 'auth_user')"
            )
            engines = dict(cursor.fetchall())
        if len(engines) != 7 or any(engine.upper() != "INNODB" for engine in engines.values()):
            raise RuntimeError("Todas las tablas implicadas deben usar InnoDB.")
        super().setUpClass()

    def setUp(self):
        BookingAvailabilityLock.objects.get_or_create(pk=1)
        self.user = get_user_model().objects.create_user("client", email="test@example.com")
        self.admin = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.service = Servicio.objects.create(
            nombre="Corte", descripcion="Corte", precio=15, duracion=30
        )
        self.day = timezone.localdate() + timedelta(days=14)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.customer_client = Client()
        self.customer_client.force_login(self.user)
        self.admin_client = Client()
        self.admin_client.force_login(self.admin)

    def run_competing_posts(self, second_client, second_url, second_data, hour="10:00"):
        first_inside = Event()
        allow_first = Event()
        second_attempt = Event()
        second_inside = Event()
        original_is_valid = CitaForm.is_valid
        original_write = availability_write

        @contextmanager
        def observed_write():
            with original_write():
                if current_thread().name.startswith("booking-second"):
                    second_inside.set()
                yield

        def paused_validation(form):
            if current_thread().name.startswith("booking-first"):
                first_inside.set()
                if not allow_first.wait(10):
                    raise AssertionError("First transaction was not released")
            return original_is_valid(form)

        def post(client, url, data, mark_attempt=False):
            def mark_sql(execute, sql, params, many, context):
                if mark_attempt and "FOR UPDATE" in sql.upper():
                    second_attempt.set()
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(mark_sql):
                    response = client.post(url, data)
                    return response.status_code, response.content
            finally:
                connections.close_all()

        first_url = reverse("appointments:reservar_cita")
        first_data = {"servicio": self.service.pk, "fecha": self.day.isoformat(), "hora": hour}
        with patch.object(CitaForm, "is_valid", paused_validation):
            with patch("appointments.services.locking.availability_write", observed_write), patch("appointments.views.notify_booking_created"):
                with ThreadPoolExecutor(max_workers=1, thread_name_prefix="booking-first") as first_pool:
                    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="booking-second") as second_pool:
                        first = first_pool.submit(post, self.customer_client, first_url, first_data)
                        try:
                            self.assertTrue(first_inside.wait(10), "First writer did not reach validation")
                            second = second_pool.submit(post, second_client, second_url, second_data, True)
                            self.assertTrue(second_attempt.wait(10), "Second writer did not request the lock")
                            self.assertFalse(second_inside.wait(0.5), "Second writer bypassed the global lock")
                        finally:
                            allow_first.set()
                        return first.result(timeout=20), second.result(timeout=20)

    def test_simultaneous_bookings_only_one_succeeds(self):
        second_client = Client()
        second_client.force_login(self.user)
        first, second = self.run_competing_posts(
            second_client,
            reverse("appointments:reservar_cita"),
            {"servicio": self.service.pk, "fecha": self.day.isoformat(), "hora": "10:00"},
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.assertEqual(Cita.objects.count(), 1)

    def test_public_booking_blocks_competing_exceptional_admin_booking(self):
        long_service = Servicio.objects.create(
            nombre="Largo", descripcion="Corte", precio=20, duracion=45
        )
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:appointments_cita_add"),
            {
                "usuario": self.user.pk,
                "servicio": long_service.pk,
                "fecha_0": self.day.isoformat(),
                "fecha_1": "12:30",
                "hora": "12:30",
                "permitir_fuera_horario": "on",
            },
            hour="12:30",
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.assertEqual(Cita.objects.count(), 1)

    def test_special_schedule_change_waits_and_rejects_conflict(self):
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:appointments_horarioespecial_add"),
            {"fecha": self.day.isoformat(), "hora_apertura": "08:30", "hora_cierre": "10:00"},
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.assertFalse(HorarioEspecial.objects.exists())
        self.assertEqual(Cita.objects.count(), 1)

    def test_hour_block_waits_and_rejects_conflict(self):
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:appointments_bloqueohora_add"),
            {"fecha": self.day.isoformat(), "hora_inicio": "10:00", "hora_fin": "10:30"},
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.assertFalse(BloqueoHora.objects.exists())

    def test_date_block_waits_and_rejects_conflict(self):
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:appointments_fechabloqueada_add"),
            {"fecha": self.day.isoformat(), "razon": ""},
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.assertFalse(FechaBloqueada.objects.exists())

    def test_special_schedule_deletion_waits_and_rejects_conflict(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:appointments_horarioespecial_delete", args=[special.pk]),
            {"post": "yes"},
            hour="08:00",
        )
        self.assertEqual((first[0], second[0]), (302, 302))
        self.assertTrue(HorarioEspecial.objects.filter(pk=special.pk).exists())

    def test_duration_change_waits_and_rejects_conflict(self):
        first, second = self.run_competing_posts(
            self.admin_client,
            reverse("admin:services_servicio_change", args=[self.service.pk]),
            {"nombre": "Corte", "descripcion": "Corte", "precio": "15.00", "duracion": "60"},
            hour="12:30",
        )
        self.assertEqual((first[0], second[0]), (302, 200))
        self.service.refresh_from_db()
        self.assertEqual(self.service.duracion, 30)

    def test_cancellation_waits_for_booking(self):
        existing = Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(11))),
            hora=time(11),
        )
        second_client = Client()
        second_client.force_login(self.user)
        with patch("appointments.views.notify_booking_deleted"):
            first, second = self.run_competing_posts(
                second_client, reverse("appointments:eliminar_cita", args=[existing.pk]), {}
            )
        self.assertEqual((first[0], second[0]), (302, 302))
        self.assertFalse(Cita.objects.filter(pk=existing.pk).exists())
        self.assertEqual(Cita.objects.count(), 1)
