from datetime import date, datetime, time, timedelta, timezone as dt_timezone
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.messages import get_messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.test import RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override as override_language

from services.models import Servicio

from appointments.models import Cita, BloqueoHora, FechaBloqueada, HorarioEspecial
from appointments.forms import CitaAdminForm, CitaForm
from appointments.services.availability import (
    STANDARD_WINDOWS,
    get_available_start_hours_for_date,
    get_booking_availability_for_date,
    get_start_hours_for_date,
    validate_datetime_for_booking,
)
from appointments.views import availability_for_date


class SpecialScheduleTests(TestCase):
    def setUp(self):
        self.special_day = date(2026, 12, 24)
        self.service = Servicio.objects.create(
            nombre="Corte",
            descripcion="Corte",
            precio=15,
            duracion=30,
        )

    def test_regular_schedule_is_unchanged_without_special_hours(self):
        self.assertEqual(
            get_start_hours_for_date(self.special_day, 30),
            [
                "08:30",
                "09:00",
                "09:30",
                "10:00",
                "10:30",
                "11:00",
                "11:30",
                "12:00",
                "12:30",
                "16:00",
                "16:30",
                "17:00",
                "17:30",
                "18:00",
                "18:30",
                "19:00",
                "19:30",
                "20:00",
            ],
        )

    def test_christmas_eve_and_new_year_eve_have_continuous_special_schedule(self):
        for day in (date(2026, 12, 24), date(2026, 12, 31)):
            with self.subTest(day=day):
                HorarioEspecial.objects.create(
                    fecha=day,
                    hora_apertura=time(8),
                    hora_cierre=time(16),
                )
                hours = get_start_hours_for_date(day, 30)
                self.assertEqual(hours[0], "08:00")
                self.assertEqual(hours[-1], "15:30")
                self.assertNotIn("12:45", hours)
                self.assertNotIn("16:00", hours)
                self.assertEqual(hours[hours.index("12:30") + 1], "13:00")

    def test_service_duration_controls_last_start_time(self):
        HorarioEspecial.objects.create(
            fecha=self.special_day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        self.assertEqual(
            get_start_hours_for_date(self.special_day, 60)[-1],
            "15:00",
        )
        self.assertEqual(
            get_start_hours_for_date(self.special_day, 45)[-1],
            "15:00",
        )

    def test_booking_outside_special_schedule_is_rejected(self):
        HorarioEspecial.objects.create(
            fecha=self.special_day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        start = timezone.make_aware(datetime.combine(self.special_day, time(16)))
        with self.assertRaises(ValidationError):
            validate_datetime_for_booking(
                fecha=self.special_day,
                hora=time(16),
                fecha_hora=start,
                service_minutes=30,
            )

    def test_regular_schedule_windows_still_split_the_day(self):
        self.assertEqual(
            STANDARD_WINDOWS,
            ((time(8, 30), time(13)), (time(16), time(20, 30))),
        )


class SpecialModelValidationTests(TestCase):
    def test_invalid_opening_and_non_half_hour_times_are_rejected(self):
        invalid = HorarioEspecial(
            fecha=date(2027, 1, 4),
            hora_apertura=time(16),
            hora_cierre=time(8),
        )
        with self.assertRaises(ValidationError):
            invalid.full_clean()

        non_slot = HorarioEspecial(
            fecha=date(2027, 1, 5),
            hora_apertura=time(8, 15),
            hora_cierre=time(16),
        )
        with self.assertRaises(ValidationError):
            non_slot.full_clean()

    def test_duplicate_dates_are_rejected_by_database(self):
        HorarioEspecial.objects.create(
            fecha=date(2027, 1, 4),
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        with self.assertRaises(IntegrityError), transaction.atomic():
            HorarioEspecial.objects.create(
                fecha=date(2027, 1, 4),
                hora_apertura=time(9),
                hora_cierre=time(17),
            )

    def test_database_check_constraint_rejects_reversed_hours(self):
        with self.assertRaises(IntegrityError), transaction.atomic():
            HorarioEspecial.objects.create(
                fecha=date(2027, 1, 5),
                hora_apertura=time(16),
                hora_cierre=time(8),
            )


class AvailabilityPriorityTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate() + timedelta(days=5)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.service = Servicio.objects.create(
            nombre="Corte largo",
            descripcion="Corte",
            precio=20,
            duracion=60,
        )
        self.user = get_user_model().objects.create_user("availability")

    def test_blocked_date_has_no_availability_even_with_special_schedule(self):
        HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        FechaBloqueada.objects.create(fecha=self.day)
        self.assertEqual(
            get_available_start_hours_for_date(day=self.day, service_minutes=60),
            [],
        )

    def test_hour_blocks_and_overlaps_are_respected(self):
        HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        BloqueoHora.objects.create(
            fecha=self.day,
            hora_inicio=time(9),
            hora_fin=time(10),
        )
        Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(11))),
            hora=time(11),
        )
        hours = get_available_start_hours_for_date(day=self.day, service_minutes=60)
        self.assertNotIn("09:00", hours)
        self.assertNotIn("09:30", hours)
        self.assertNotIn("10:30", hours)
        self.assertNotIn("11:00", hours)
        self.assertNotIn("11:30", hours)

    def test_endpoint_includes_blocked_and_overlapping_hours_in_both_schedules(self):
        special_day = self.day + timedelta(days=7)
        HorarioEspecial.objects.create(
            fecha=special_day,
            hora_apertura=time(8),
            hora_cierre=time(12),
        )
        for day in (self.day, special_day):
            BloqueoHora.objects.create(
                fecha=day,
                hora_inicio=time(9),
                hora_fin=time(10),
            )
            Cita.objects.create(
                usuario=self.user,
                servicio=self.service,
                fecha=timezone.make_aware(datetime.combine(day, time(10, 30))),
                hora=time(10, 30),
            )
            request = RequestFactory().get(
                "/availability/",
                {"service_id": self.service.pk, "date": day.isoformat()},
            )
            request.user = self.user
            data = json.loads(availability_for_date(request).content)
            with self.subTest(day=day):
                self.assertIn("09:00", data["unavailable"])
                self.assertIn("10:00", data["unavailable"])
                self.assertIn("10:30", data["unavailable"])
                if day == special_day:
                    self.assertIn("08:00", data["available"])
                    self.assertNotIn("11:30", data["available"])
                    self.assertNotIn("11:30", data["unavailable"])
                    self.assertNotIn("12:00", data["available"])
                    self.assertNotIn("12:00", data["unavailable"])
                else:
                    self.assertIn("11:30", data["available"])

        short_service = Servicio.objects.create(
            nombre="Corte corto", descripcion="Corte", precio=15, duracion=30
        )
        request = RequestFactory().get(
            "/availability/",
            {"service_id": short_service.pk, "date": special_day.isoformat()},
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertIn("11:30", data["available"])
        self.assertNotIn("12:00", data["available"])
        self.assertNotIn("12:00", data["unavailable"])

    def test_endpoint_keeps_blocked_date_hours_unavailable(self):
        FechaBloqueada.objects.create(fecha=self.day)
        request = RequestFactory().get(
            "/availability/",
            {"service_id": self.service.pk, "date": self.day.isoformat()},
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["available"], [])
        self.assertIn("08:30", data["unavailable"])

    def test_endpoint_excludes_edited_booking_but_not_other_conflicts(self):
        own = Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(10))),
            hora=time(10),
        )
        BloqueoHora.objects.create(
            fecha=self.day,
            hora_inicio=time(11),
            hora_fin=time(12),
        )
        request = RequestFactory().get(
            "/availability/",
            {
                "service_id": self.service.pk,
                "date": self.day.isoformat(),
                "exclude_cita_id": own.pk,
            },
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertIn("10:00", data["available"])
        self.assertIn("10:30", data["unavailable"])
        self.assertIn("11:00", data["unavailable"])

    def test_endpoint_rejects_excluding_another_users_booking(self):
        other = get_user_model().objects.create_user("other")
        cita = Cita.objects.create(
            usuario=other,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(10))),
            hora=time(10),
        )
        self.client.force_login(self.user)
        url = reverse("appointments:availability_for_date")
        params = {
            "service_id": self.service.pk,
            "date": self.day.isoformat(),
            "exclude_cita_id": cita.pk,
        }
        self.assertEqual(self.client.get(url, params).status_code, 404)
        self.user.user_permissions.add(Permission.objects.get(codename="change_cita"))
        self.assertEqual(self.client.get(url, params).status_code, 404)
        self.user.is_staff = True
        self.user.save()
        response = self.client.get(url, params)
        self.assertEqual(response.status_code, 200)
        self.assertIn("10:00", response.json()["available"])

    def test_endpoint_disables_past_and_short_notice_in_canary_timezone(self):
        day = date(2027, 7, 5)
        with timezone.override("Atlantic/Canary"):
            now = timezone.make_aware(datetime.combine(day, time(9, 0)))
            request = RequestFactory().get(
                "/availability/",
                {"service_id": self.service.pk, "date": day.isoformat()},
            )
            request.user = self.user
            with patch("appointments.services.availability.timezone.now", return_value=now):
                data = json.loads(availability_for_date(request).content)
            self.assertIn("09:00", data["unavailable"])
            self.assertIn("09:30", data["unavailable"])
            self.assertIn("10:00", data["available"])
            self.assertEqual(data["refresh_in_ms"], 1)
            with patch(
                "appointments.services.availability.timezone.now",
                return_value=now + timedelta(seconds=1),
            ):
                data = json.loads(availability_for_date(request).content)
            self.assertIn("10:00", data["unavailable"])
            self.assertIn("10:30", data["available"])

    def test_endpoint_uses_one_schedule_snapshot(self):
        request = RequestFactory().get(
            "/availability/",
            {"service_id": self.service.pk, "date": self.day.isoformat()},
        )
        request.user = self.user
        with self.assertNumQueries(7):
            response = availability_for_date(request)
        self.assertEqual(response.status_code, 200)

    def test_date_only_classifies_blocked_closed_and_special_without_hours(self):
        saturday = self.day + timedelta(days=(5 - self.day.weekday()) % 7)
        request = RequestFactory().get("/availability/", {"date": saturday.isoformat()})
        request.user = self.user
        with self.assertNumQueries(4):
            data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "closed")
        self.assertEqual(data["causes"], ["regular_closure"])
        self.assertEqual(data["available"], [])
        self.assertEqual(data["unavailable"], [])
        self.assertIsNone(data["refresh_in_ms"])

        HorarioEspecial.objects.create(
            fecha=saturday, hora_apertura=time(8), hora_cierre=time(10)
        )
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "unchecked")
        self.assertTrue(data["special_schedule"])
        FechaBloqueada.objects.create(fecha=saturday)
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "blocked")
        self.assertEqual(data["causes"], ["blocked_date"])
        self.assertTrue(data["special_schedule"])

    def test_endpoint_distinguishes_full_coverage_from_gaps_and_mixed_causes(self):
        HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(10)
        )
        starts = []
        for hour in (8, 9):
            starts.append(Cita.objects.create(
                usuario=self.user, servicio=self.service,
                fecha=timezone.make_aware(datetime.combine(self.day, time(hour))),
                hora=time(hour),
            ))
        request = RequestFactory().get(
            "/availability/", {"date": self.day.isoformat(), "service_id": self.service.pk}
        )
        request.user = self.user
        with self.assertNumQueries(7):
            data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "fully_booked")
        self.assertEqual(data["causes"], ["bookings"])
        self.assertTrue(data["special_schedule"])

        BloqueoHora.objects.create(
            fecha=self.day, hora_inicio=time(8), hora_fin=time(8, 30)
        )
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["causes"], ["bookings", "hour_block"])
        BloqueoHora.objects.all().delete()

        starts[0].servicio = Servicio.objects.create(
            nombre="Corto", descripcion="", precio=10, duracion=45
        )
        starts[0].save()
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["available"], [])
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["causes"], ["bookings"])

        request = RequestFactory().get(
            "/availability/",
            {"date": self.day.isoformat(), "service_id": self.service.pk,
             "exclude_cita_id": starts[1].pk},
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "available")
        self.assertIn("09:00", data["available"])

    def test_bookings_cover_both_regular_windows_without_covering_lunch(self):
        long_service = Servicio.objects.create(
            nombre="Jornada", descripcion="", precio=10, duracion=270
        )
        for start in (time(8, 30), time(16)):
            Cita.objects.create(
                usuario=self.user, servicio=long_service,
                fecha=timezone.make_aware(datetime.combine(self.day, start)),
                hora=start,
            )
        request = RequestFactory().get(
            "/availability/", {"date": self.day.isoformat(), "service_id": self.service.pk}
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "fully_booked")
        self.assertFalse(data["special_schedule"])

    def test_date_only_retries_the_version_snapshot(self):
        request = RequestFactory().get("/availability/", {"date": self.day.isoformat()})
        request.user = self.user
        with patch("appointments.views.BookingAvailabilityLock.objects") as locks:
            locks.values_list.return_value.get.side_effect = [0, 1, 1, 1]
            data = json.loads(availability_for_date(request).content)
        self.assertEqual(locks.values_list.return_value.get.call_count, 4)
        self.assertEqual(data["status"], "unchecked")

    def test_no_candidates_and_minimum_notice_have_explicit_causes(self):
        HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(8, 30)
        )
        request = RequestFactory().get(
            "/availability/", {"date": self.day.isoformat(), "service_id": self.service.pk}
        )
        request.user = self.user
        data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["causes"], ["service_duration"])

        self.service.duracion = 30
        self.service.save()
        with patch(
            "appointments.services.availability.timezone.now",
            return_value=timezone.make_aware(datetime.combine(self.day, time(8))),
        ):
            data = json.loads(availability_for_date(request).content)
        self.assertEqual(data["status"], "unavailable")
        self.assertEqual(data["causes"], ["minimum_notice"])

    def test_public_new_date_min_uses_canary_local_date_only_for_creation(self):
        instant = datetime(2027, 7, 5, 23, 30, tzinfo=dt_timezone.utc)
        with timezone.override("Atlantic/Canary"), patch(
            "django.utils.timezone.now", return_value=instant
        ):
            new_form = CitaForm()
            edit_form = CitaForm(instance=Cita(pk=1))
        self.assertEqual(new_form.fields["fecha"].widget.attrs["min"], "2027-07-06")
        self.assertNotIn("min", edit_form.fields["fecha"].widget.attrs)

    def test_availability_query_count_for_single_existing_booking(self):
        self.service.duracion = 30
        self.service.save()
        Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(10))),
            hora=time(10),
        )
        with self.assertNumQueries(4):
            available, unavailable = get_booking_availability_for_date(
                day=self.day, service_minutes=30
            )
        self.assertIn("10:00", unavailable)
        self.assertIn("10:30", available)

    def test_two_competing_public_posts_leave_only_one_booking(self):
        self.client.force_login(self.user)
        HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        url = reverse("appointments:reservar_cita")
        payload = {
            "servicio": self.service.pk,
            "fecha": self.day.isoformat(),
            "hora": "10:00",
            "comentario": "",
        }
        with patch("appointments.views.notify_booking_created"):
            first = self.client.post(url, payload)
            second = self.client.post(url, payload)
        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(Cita.objects.filter(fecha__date=self.day).count(), 1)


class BookingFlowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("booking")
        self.service = Servicio.objects.create(
            nombre="Corte especial",
            descripcion="Corte",
            precio=20,
            duracion=45,
        )
        self.day = timezone.localdate() + timedelta(days=10)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        self.client.force_login(self.user)

    def test_public_create_and_edit_use_special_schedule(self):
        payload = {
            "servicio": self.service.pk,
            "fecha": self.day.isoformat(),
            "hora": "15:00",
            "comentario": "",
        }
        with patch("appointments.views.notify_booking_created"):
            response = self.client.post(reverse("appointments:reservar_cita"), payload)
        self.assertEqual(response.status_code, 302)
        cita = Cita.objects.get()
        self.assertEqual(cita.hora, time(15))

        with patch("appointments.views.notify_booking_updated"):
            edit_response = self.client.post(
                reverse("appointments:editar_cita", args=[cita.pk]),
                {**payload, "hora": "15:30"},
            )
        self.assertEqual(edit_response.status_code, 200)
        cita.refresh_from_db()
        self.assertEqual(cita.hora, time(15))

        with patch("appointments.views.notify_booking_updated"):
            edit_response = self.client.post(
                reverse("appointments:editar_cita", args=[cita.pk]),
                {**payload, "hora": "14:30"},
            )
        self.assertEqual(edit_response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.hora, time(14, 30))

    def test_manipulated_post_outside_special_schedule_is_rejected(self):
        response = self.client.post(
            reverse("appointments:reservar_cita"),
            {
                "servicio": self.service.pk,
                "fecha": self.day.isoformat(),
                "hora": "16:00",
                "comentario": "",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Cita.objects.exists())
        self.assertContains(response, "no está dentro del horario aplicable")

    def test_availability_endpoint_returns_duration_aware_special_hours(self):
        response = self.client.get(
            reverse("appointments:availability_for_date"),
            {"service_id": self.service.pk, "date": self.day.isoformat()},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["available"][-1], "15:00")

    def test_edit_forms_render_iso_date_and_selected_initial_hour(self):
        cita = Cita.objects.create(
            usuario=self.user,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, time(10))),
            hora=time(10),
        )
        with override_language("es"):
            public = CitaForm(instance=cita)
            admin = CitaAdminForm(instance=cita)
            self.assertIn(f'value="{self.day.isoformat()}"', str(public["fecha"]))
            for form in (public, admin):
                self.assertIn('value="10:00" selected', str(form["hora"]))
            response = self.client.get(
                reverse("appointments:editar_cita", args=[cita.pk])
            )
            self.assertContains(response, f'value="{self.day.isoformat()}"')
            self.assertContains(response, 'value="10:00" selected')

    def test_public_model_form_preserves_datetime_for_unrelated_edit(self):
        start = timezone.make_aware(datetime.combine(self.day, time(10)))
        cita = Cita.objects.create(
            usuario=self.user, servicio=self.service, fecha=start, hora=time(10)
        )
        form = CitaForm(
            {
                "servicio": self.service.pk,
                "fecha": self.day.isoformat(),
                "hora": "10:00",
                "comentario": "Actualizado",
            },
            instance=cita,
        )
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        cita.refresh_from_db()
        self.assertEqual(cita.fecha, start)


class ExistingAppointmentValidationTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("existing")
        self.service = Servicio.objects.create(
            nombre="Corte", descripcion="", precio=15, duracion=30
        )
        self.day = date(2020, 1, 6)
        self.start = timezone.make_aware(datetime.combine(self.day, time(10)))
        self.cita = Cita.objects.create(
            usuario=self.user, servicio=self.service, fecha=self.start, hora=time(10)
        )

    def test_unrelated_edit_preserves_past_datetime_but_changes_are_validated(self):
        self.cita.comentario = "Actualizado"
        self.cita.full_clean()
        self.cita.save()
        self.cita.refresh_from_db()
        self.assertEqual(self.cita.fecha, self.start)
        self.cita.hora = time(10, 30)
        with self.assertRaises(ValidationError):
            self.cita.full_clean()
        self.cita.hora = time(10)
        self.cita.servicio = Servicio.objects.create(
            nombre="Otro", descripcion="", precio=20, duracion=30
        )
        with self.assertRaises(ValidationError):
            self.cita.full_clean()

    def test_unrelated_edit_with_less_than_one_hour_is_allowed(self):
        now = self.start - timedelta(minutes=30)
        self.cita.comentario = "Actualizado"
        with patch("appointments.services.availability.timezone.now", return_value=now):
            self.cita.full_clean()
            self.cita.hora = time(9, 30)
            with self.assertRaises(ValidationError):
                self.cita.full_clean()

    def test_missing_disabled_hour_is_preserved_only_for_unchanged_admin_schedule(self):
        payload = {
            "usuario": self.user.pk,
            "servicio": self.service.pk,
            "fecha": self.start.strftime("%Y-%m-%d %H:%M"),
            "comentario": "Actualizado",
        }
        form = CitaAdminForm(payload, instance=self.cita)
        self.assertTrue(form.is_valid(), form.errors)
        form.save()
        self.cita.refresh_from_db()
        self.assertEqual(self.cita.fecha, self.start)
        self.assertEqual(self.cita.comentario, "Actualizado")
        payload["fecha"] = "2020-01-07 10:00"
        form = CitaAdminForm(payload, instance=self.cita)
        self.assertFalse(form.is_valid())
        self.assertIn("hora", form.errors)

    def test_public_form_still_rejects_past_unchanged_booking(self):
        form = CitaForm(
            {
                "servicio": self.service.pk,
                "fecha": self.day.isoformat(),
                "hora": "10:00",
                "comentario": "Actualizado",
            },
            instance=self.cita,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("fecha", form.errors)


class AdminSpecialScheduleTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            "root",
            "root@example.com",
            "password",
        )
        self.customer = get_user_model().objects.create_user("customer")
        self.service = Servicio.objects.create(
            nombre="Corte",
            descripcion="Corte",
            precio=15,
            duracion=30,
        )
        self.day = timezone.localdate() + timedelta(days=15)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.client.force_login(self.admin)

    def create_appointment(self, start):
        return Cita.objects.create(
            usuario=self.customer,
            servicio=self.service,
            fecha=timezone.make_aware(datetime.combine(self.day, start)),
            hora=start,
        )

    def admin_cita_payload(self, hour):
        return {
            "usuario": self.customer.pk,
            "servicio": self.service.pk,
            "producto": "",
            "fecha_0": self.day.isoformat(),
            "fecha_1": hour,
            "hora": hour,
            "comentario": "",
            "vista": "",
        }

    def test_admin_creates_and_edits_bookings_with_special_schedule(self):
        HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        add_url = reverse("admin:appointments_cita_add")
        response = self.client.post(add_url, self.admin_cita_payload("15:30"))
        self.assertEqual(response.status_code, 302)
        cita = Cita.objects.get()

        response = self.client.post(
            reverse("admin:appointments_cita_change", args=[cita.pk]),
            self.admin_cita_payload("16:00"),
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "no está dentro del horario aplicable")
        cita.refresh_from_db()
        self.assertEqual(cita.hora, time(15, 30))

    def test_admin_can_edit_comment_on_past_booking_with_disabled_hour(self):
        self.day = date(2020, 1, 6)
        cita = self.create_appointment(time(10))
        original_fecha = cita.fecha
        url = reverse("admin:appointments_cita_change", args=[cita.pk])
        response = self.client.get(url)
        self.assertContains(response, 'value="10:00" selected')
        payload = self.admin_cita_payload("10:00")
        payload.pop("hora")
        payload["comentario"] = "Actualizado"
        response = self.client.post(url, payload)
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.fecha, original_fecha)
        self.assertEqual(cita.comentario, "Actualizado")

    def test_admin_rejects_creating_a_conflicting_special_schedule(self):
        self.create_appointment(time(8))
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_add"),
            {
                "fecha": self.day.isoformat(),
                "hora_apertura": "09:00",
                "hora_cierre": "16:00",
                "razon": "Evento",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "reserva(s) existente(s)")
        self.assertFalse(HorarioEspecial.objects.exists())

    def test_admin_can_create_edit_and_delete_unconflicted_special_schedule(self):
        add_url = reverse("admin:appointments_horarioespecial_add")
        response = self.client.post(
            add_url,
            {
                "fecha": self.day.isoformat(),
                "hora_apertura": "08:00",
                "hora_cierre": "16:00",
                "razon": "Navidad",
            },
        )
        self.assertEqual(response.status_code, 302)
        special = HorarioEspecial.objects.get()

        response = self.client.post(
            reverse(
                "admin:appointments_horarioespecial_change",
                args=[special.pk],
            ),
            {
                "fecha": self.day.isoformat(),
                "hora_apertura": "08:30",
                "hora_cierre": "16:00",
                "razon": "Actualizado",
            },
        )
        self.assertEqual(response.status_code, 302)
        special.refresh_from_db()
        self.assertEqual(special.hora_apertura, time(8, 30))

        response = self.client.post(
            reverse(
                "admin:appointments_horarioespecial_delete",
                args=[special.pk],
            ),
            {"post": "yes"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(HorarioEspecial.objects.exists())

    def test_admin_rejects_editing_special_schedule_that_excludes_booking(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        self.create_appointment(time(8))
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_change", args=[special.pk]),
            {
                "fecha": self.day.isoformat(),
                "hora_apertura": "09:00",
                "hora_cierre": "16:00",
                "razon": "Evento",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "reserva(s) existente(s)")
        special.refresh_from_db()
        self.assertEqual(special.hora_apertura, time(8))

    def test_admin_rejects_deleting_special_schedule_if_regular_hours_conflict(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day,
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        self.create_appointment(time(8))
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_delete", args=[special.pk]),
            {"post": "yes"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "quedarían fuera del horario habitual")
        self.assertTrue(HorarioEspecial.objects.filter(pk=special.pk).exists())

    def test_weekend_schedule_with_booking_cannot_be_deleted_or_moved(self):
        self.day += timedelta(days=(5 - self.day.weekday()) % 7)
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        self.create_appointment(time(10))
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_delete", args=[special.pk]),
            {"post": "yes"},
            follow=True,
        )
        self.assertContains(response, "quedarían fuera del horario habitual")
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_change", args=[special.pk]),
            {
                "fecha": (self.day + timedelta(days=2)).isoformat(),
                "hora_apertura": "08:00",
                "hora_cierre": "16:00",
                "razon": "",
            },
        )
        self.assertContains(response, "No se puede cambiar la fecha")
        special.refresh_from_db()
        self.assertEqual(special.fecha, self.day)

    def test_removal_checks_blocked_day_and_hour(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        self.create_appointment(time(10))
        block = BloqueoHora.objects.create(
            fecha=self.day, hora_inicio=time(10), hora_fin=time(10, 30)
        )
        url = reverse("admin:appointments_horarioespecial_delete", args=[special.pk])
        response = self.client.post(url, {"post": "yes"}, follow=True)
        self.assertContains(response, "quedarían fuera del horario habitual")
        block.delete()
        FechaBloqueada.objects.create(fecha=self.day)
        response = self.client.post(url, {"post": "yes"}, follow=True)
        self.assertContains(response, "quedarían fuera del horario habitual")
        self.assertTrue(HorarioEspecial.objects.filter(pk=special.pk).exists())

    def test_bulk_delete_rejection_has_no_success_message(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        self.create_appointment(time(8))
        other = HorarioEspecial.objects.create(
            fecha=self.day + timedelta(days=1),
            hora_apertura=time(8),
            hora_cierre=time(16),
        )
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_changelist"),
            {
                "action": "delete_selected",
                "_selected_action": [special.pk, other.pk],
                "post": "yes",
            },
            follow=True,
        )
        self.assertTrue(HorarioEspecial.objects.filter(pk=special.pk).exists())
        self.assertTrue(HorarioEspecial.objects.filter(pk=other.pk).exists())
        messages = list(get_messages(response.wsgi_request))
        self.assertTrue(any("No se eliminaron" in str(message) for message in messages))
        self.assertFalse(any(message.level_tag == "success" for message in messages))

    def test_bulk_delete_without_conflicts_reports_success(self):
        special = HorarioEspecial.objects.create(
            fecha=self.day, hora_apertura=time(8), hora_cierre=time(16)
        )
        response = self.client.post(
            reverse("admin:appointments_horarioespecial_changelist"),
            {"action": "delete_selected", "_selected_action": [special.pk], "post": "yes"},
            follow=True,
        )
        self.assertFalse(HorarioEspecial.objects.filter(pk=special.pk).exists())
        self.assertTrue(
            any(message.level_tag == "success" for message in get_messages(response.wsgi_request))
        )
