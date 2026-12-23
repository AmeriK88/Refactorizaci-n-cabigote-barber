from datetime import date, datetime, time, timedelta
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from appointments.forms import CitaAdminForm
from appointments.models import BloqueoHora, Cita, FechaBloqueada, HorarioEspecial
from services.models import Servicio


class ExceptionalBookingTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("admin", "admin@example.com", "x")
        self.customer = get_user_model().objects.create_user("customer")
        self.service = Servicio.objects.create(
            nombre="Corte", descripcion="", precio=15, duracion=30
        )
        self.day = timezone.localdate() + timedelta(days=14)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        self.client.force_login(self.admin)
        self.add_url = reverse("admin:appointments_cita_add")

    def payload(self, hour="13:00", day=None, override=True):
        day = day or self.day
        data = {
            "usuario": self.customer.pk,
            "servicio": self.service.pk,
            "fecha_0": day.isoformat(),
            "fecha_1": hour,
            "hora": hour,
            "comentario": "",
        }
        if override:
            data["permitir_fuera_horario"] = "on"
        return data

    def create_exception(self, hour="13:00", day=None):
        response = self.client.post(self.add_url, self.payload(hour, day))
        self.assertEqual(response.status_code, 302, getattr(response, "context", None))
        return Cita.objects.latest("pk")

    def test_admin_form_displays_unchecked_override(self):
        response = self.client.get(self.add_url)
        self.assertContains(response, "Permitir reserva fuera del horario establecido")
        self.assertContains(response, 'type="date" name="fecha_0"')
        form = response.context["adminform"].form
        self.assertFalse(form["permitir_fuera_horario"].value())

    def test_selected_hour_controls_local_datetime_when_creating_and_editing(self):
        self.day = date(timezone.localdate().year + 1, 7, 1)
        while self.day.weekday() >= 5:
            self.day += timedelta(days=1)
        data = self.payload("10:00", override=False)
        data["fecha_1"] = "11:00"
        with timezone.override("Atlantic/Canary"):
            self.assertEqual(self.client.post(self.add_url, data).status_code, 302)
            cita = Cita.objects.get()
            self.assertEqual(timezone.localtime(cita.fecha).date(), self.day)
            self.assertEqual(timezone.localtime(cita.fecha).time(), time(10))
            self.assertEqual(timezone.localtime(cita.fecha).utcoffset(), timedelta(hours=1))
            self.assertEqual(cita.hora, time(10))

            data.update(hora="11:00", fecha_1="12:00")
            url = reverse("admin:appointments_cita_change", args=[cita.pk])
            self.assertContains(self.client.get(url), f'value="{self.day.isoformat()}"')
            self.assertEqual(self.client.post(url, data).status_code, 302)
            cita.refresh_from_db()
            self.assertEqual(timezone.localtime(cita.fecha).time(), time(11))
            self.assertEqual(cita.hora, time(11))

    def test_unrelated_edit_preserves_historical_datetime(self):
        start = timezone.make_aware(datetime.combine(self.day, time(10)))
        cita = Cita.objects.create(
            usuario=self.customer, servicio=self.service, fecha=start, hora=time(10, 30)
        )
        data = self.payload("10:30", override=False)
        data.update(fecha_1="10:00", comentario="Actualizado")
        response = self.client.post(
            reverse("admin:appointments_cita_change", args=[cita.pk]), data
        )
        self.assertEqual(response.status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.fecha, start)
        self.assertEqual(cita.hora, time(10, 30))

    def test_explicit_exception_for_regular_special_and_weekend_schedules(self):
        self.assertEqual(self.client.post(self.add_url, self.payload(override=False)).status_code, 200)
        self.assertFalse(Cita.objects.exists())
        first = self.create_exception()
        self.assertTrue(first.horario_excepcional)
        self.assertIn("fuera del horario", LogEntry.objects.get(object_id=str(first.pk)).get_change_message())

        special_day = self.day + timedelta(days=1)
        HorarioEspecial.objects.create(
            fecha=special_day, hora_apertura=time(8), hora_cierre=time(12)
        )
        self.assertTrue(self.create_exception("12:00", special_day).horario_excepcional)
        saturday = self.day + timedelta(days=(5 - self.day.weekday()) % 7)
        self.assertTrue(self.create_exception("10:00", saturday).horario_excepcional)

        normal = self.create_exception("10:00", self.day)
        self.assertFalse(normal.horario_excepcional)
        self.assertNotIn("fuera del horario", LogEntry.objects.get(object_id=str(normal.pk)).get_change_message())

    def test_staff_requires_active_add_and_change_permissions(self):
        staff = get_user_model().objects.create_user("staff", is_staff=True)
        staff.user_permissions.add(Permission.objects.get(codename="add_cita"))
        self.client.force_login(staff)
        cita = self.create_exception()
        change_url = reverse("admin:appointments_cita_change", args=[cita.pk])
        self.assertEqual(self.client.post(change_url, self.payload("14:00")).status_code, 403)

        staff.user_permissions.add(Permission.objects.get(codename="change_cita"))
        staff = get_user_model().objects.get(pk=staff.pk)
        self.client.force_login(staff)
        self.assertEqual(self.client.post(change_url, self.payload("14:00")).status_code, 302)
        staff.is_active = False
        staff.save()
        self.client.force_login(staff)
        response = self.client.post(self.add_url, self.payload("15:00"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)
        self.assertEqual(Cita.objects.count(), 1)

    def test_untrusted_form_cannot_accept_forged_override(self):
        form = CitaAdminForm({
            "usuario": self.customer.pk, "servicio": self.service.pk,
            "fecha": f"{self.day} 13:00", "hora": "13:00",
            "permitir_fuera_horario": "on",
        })
        self.assertNotIn("permitir_fuera_horario", form.fields)
        self.assertFalse(form.is_valid())
        self.assertIn("permiso", str(form.non_field_errors()))

    def test_blocks_conflicts_intervals_and_midnight_remain_enforced(self):
        date_block = FechaBloqueada.objects.create(fecha=self.day)
        self.assertEqual(self.client.post(self.add_url, self.payload()).status_code, 200)
        date_block.delete()
        block = BloqueoHora.objects.create(
            fecha=self.day, hora_inicio=time(13, 15), hora_fin=time(14)
        )
        self.assertEqual(self.client.post(self.add_url, self.payload()).status_code, 200)
        block.delete()
        self.create_exception()
        self.assertEqual(self.client.post(self.add_url, self.payload()).status_code, 200)
        self.assertEqual(self.client.post(self.add_url, self.payload("13:15")).status_code, 200)
        self.service.duracion = 60
        self.service.save()
        self.assertEqual(self.client.post(self.add_url, self.payload("23:30")).status_code, 200)
        self.assertEqual(Cita.objects.count(), 1)

    def test_past_and_short_notice_still_rejected(self):
        yesterday = timezone.localdate() - timedelta(days=1)
        self.assertEqual(self.client.post(self.add_url, self.payload("13:00", yesterday)).status_code, 200)
        now = timezone.make_aware(datetime.combine(self.day, time(12, 30)))
        with patch("appointments.services.availability.timezone.now", return_value=now):
            self.client.force_login(self.admin)
            self.assertEqual(self.client.post(self.add_url, self.payload()).status_code, 200)
        self.assertFalse(Cita.objects.exists())

    def test_duration_overlap_and_midnight_boundary(self):
        self.service.duracion = 45
        self.service.save()
        self.create_exception("13:00")
        self.assertEqual(self.client.post(self.add_url, self.payload("13:30")).status_code, 200)
        self.assertEqual(self.client.post(self.add_url, self.payload("14:00")).status_code, 302)
        self.assertEqual(self.client.post(self.add_url, self.payload("23:30")).status_code, 200)
        self.service.duracion = 30
        self.service.save()
        self.assertEqual(self.client.post(self.add_url, self.payload("23:30")).status_code, 302)

    def test_new_blocks_cannot_invalidate_exceptional_booking(self):
        self.create_exception()
        response = self.client.post(reverse("admin:appointments_fechabloqueada_add"), {
            "fecha": self.day.isoformat(), "razon": "",
        })
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse("admin:appointments_bloqueohora_add"), {
            "fecha": self.day.isoformat(), "hora_inicio": "13:15", "hora_fin": "14:00",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(FechaBloqueada.objects.exists())
        self.assertFalse(BloqueoHora.objects.exists())

    def test_edit_preserves_exception_but_new_schedule_requires_authorization(self):
        cita = self.create_exception()
        url = reverse("admin:appointments_cita_change", args=[cita.pk])
        response = self.client.get(url)
        self.assertContains(response, 'data-exceptional-hour="13:00"')
        data = self.payload(override=False)
        data["comentario"] = "Actualizado"
        self.assertEqual(self.client.post(url, data).status_code, 302)
        cita.refresh_from_db()
        self.assertTrue(cita.horario_excepcional)
        self.assertEqual(cita.comentario, "Actualizado")
        self.assertEqual(self.client.post(url, self.payload("14:00", override=False)).status_code, 200)
        self.assertEqual(self.client.post(url, self.payload("14:00")).status_code, 302)
        cita.refresh_from_db()
        self.assertEqual(cita.hora, time(14))
        self.assertIn("fuera del horario", LogEntry.objects.filter(object_id=str(cita.pk)).latest("pk").get_change_message())

    def test_public_forgery_and_existing_exception_never_authorize_new_schedule(self):
        cita = self.create_exception()
        self.client.force_login(self.customer)
        public_payload = {
            "servicio": self.service.pk, "fecha": self.day.isoformat(), "hora": "14:00",
            "permitir_fuera_horario": "on", "horario_excepcional": "on",
        }
        self.assertEqual(self.client.post(reverse("appointments:reservar_cita"), public_payload).status_code, 200)
        self.assertEqual(self.client.post(reverse("appointments:editar_cita", args=[cita.pk]), public_payload).status_code, 200)
        cita.refresh_from_db()
        self.assertEqual(cita.hora, time(13))
        endpoint = reverse("appointments:availability_for_date")
        params = {"date": self.day.isoformat(), "service_id": self.service.pk}
        normal = self.client.get(endpoint, params).json()
        forged = self.client.get(endpoint, {**params, "permitir_fuera_horario": "on"}).json()
        normal.pop("refresh_in_ms")
        forged.pop("refresh_in_ms")
        self.assertEqual(normal, forged)
        self.assertNotIn("13:00", normal["available"])

        public_payload["hora"] = "10:00"
        self.assertEqual(self.client.post(reverse("appointments:editar_cita", args=[cita.pk]), public_payload).status_code, 302)
        cita.refresh_from_db()
        self.assertFalse(cita.horario_excepcional)

    def test_exception_does_not_prevent_safe_schedule_and_duration_changes(self):
        self.create_exception()
        special_url = reverse("admin:appointments_horarioespecial_add")
        self.assertEqual(self.client.post(special_url, {
            "fecha": self.day.isoformat(), "hora_apertura": "08:00", "hora_cierre": "12:00",
        }).status_code, 302)
        special = HorarioEspecial.objects.get(fecha=self.day)
        self.assertEqual(self.client.post(
            reverse("admin:appointments_horarioespecial_delete", args=[special.pk]), {"post": "yes"}
        ).status_code, 302)
        self.assertFalse(HorarioEspecial.objects.filter(pk=special.pk).exists())
        service_url = reverse("admin:services_servicio_change", args=[self.service.pk])
        data = {"nombre": "Corte", "descripcion": "Corte", "precio": "15.00", "duracion": "60"}
        self.assertEqual(self.client.post(service_url, data).status_code, 302)
        BloqueoHora.objects.create(fecha=self.day, hora_inicio=time(14), hora_fin=time(15))
        self.assertEqual(self.client.post(service_url, {**data, "duracion": "90"}).status_code, 200)
        self.service.refresh_from_db()
        self.assertEqual(self.service.duracion, 60)

    def test_exception_does_not_weaken_ordinary_schedule_protection(self):
        self.create_exception()
        self.client.post(self.add_url, self.payload("10:00", override=False))
        response = self.client.post(reverse("admin:appointments_horarioespecial_add"), {
            "fecha": self.day.isoformat(), "hora_apertura": "11:00", "hora_cierre": "12:00",
        })
        self.assertEqual(response.status_code, 200)
        self.assertFalse(HorarioEspecial.objects.exists())
