from django.db import models
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from django.utils import timezone
from services.models import Servicio
from django.utils.translation import gettext_lazy as _
from products.models import Imagen

class Cita(models.Model):
    usuario = models.ForeignKey(User, on_delete=models.CASCADE)
    servicio = models.ForeignKey(Servicio, on_delete=models.CASCADE)
    producto = models.ForeignKey(Imagen, on_delete=models.SET_NULL, blank=True, null=True)
    fecha = models.DateTimeField()
    hora = models.TimeField()
    comentario = models.TextField(blank=True, null=True)
    vista = models.BooleanField(default=False)
    horario_excepcional = models.BooleanField(default=False, editable=False)

    def __str__(self):
        return f'Cita para {self.usuario} el {self.fecha.date()} a las {self.hora}'

    def clean(self):
        super().clean()
        allow_schedule_override = self.__dict__.pop("_allow_schedule_override", False)
        self._exception_override_used = False
        if not self.fecha or not self.hora or not self.servicio_id:
            return

        from .services.availability import (
            minimum_booking_start,
            normalize_booking_datetime,
            validate_datetime_for_booking,
        )

        fecha, hora, fecha_hora = normalize_booking_datetime(
            fecha=self.fecha,
            hora=self.hora,
        )
        if self.pk and not self._state.adding:
            previous = (
                type(self).objects.using(self._state.db)
                .filter(pk=self.pk)
                .values("fecha", "hora", "servicio_id")
                .first()
            )
            if previous:
                previous_day = timezone.localtime(previous["fecha"]).date()
                if (
                    fecha == previous_day
                    and hora == previous["hora"]
                    and self.servicio_id == previous["servicio_id"]
                ):
                    self.fecha = previous["fecha"]
                    self.hora = previous["hora"]
                    return

        exceptional = validate_datetime_for_booking(
            fecha=fecha,
            hora=hora,
            fecha_hora=fecha_hora,
            service_minutes=int(getattr(self.servicio, "duracion", 30) or 30),
            exclude_cita_id=self.pk,
            allow_schedule_override=allow_schedule_override,
        )
        if fecha_hora < minimum_booking_start():
            raise ValidationError(
                {"hora": "Debes reservar con al menos 1 hora de antelación."}
            )
        self.fecha = fecha_hora
        self.hora = hora
        self.horario_excepcional = exceptional
        self._exception_override_used = exceptional

    def puede_cancelar(self):
        limite_cancelacion = self.fecha - timezone.timedelta(days=1)
        return timezone.now() < limite_cancelacion

    def some_method_using_report(self):
        from reports.utils import calcular_reporte

    @property
    def dias_restantes(self):
        cita_local = timezone.localtime(self.fecha)
        return (cita_local.date() - timezone.localdate()).days

    @property
    def texto_dias_restantes(self):
        if self.dias_restantes <= 0:
            return "Tu cita es hoy"
        if self.dias_restantes == 1:
            return "Tu cita es mañana"
        return f"Faltan {self.dias_restantes} días"


class FechaBloqueada(models.Model):
    fecha = models.DateField(unique=True, verbose_name=_("Fecha Bloqueada"))
    razon = models.CharField(max_length=255, blank=True, null=True, verbose_name=_("Razón"))

    def __str__(self):
        return f"{self.fecha} - {self.razon if self.razon else _('Sin razón especificada')}"
    
class BloqueoHora(models.Model):
    fecha = models.DateField(verbose_name=_("Fecha Bloqueada (Hora)"))
    hora_inicio = models.TimeField(verbose_name=_("Hora de inicio"))
    hora_fin = models.TimeField(verbose_name=_("Hora de fin"))
    razon = models.CharField(max_length=255, blank=True, null=True, verbose_name=_("Razón"))

    def __str__(self):
        return f"{self.fecha} from {self.hora_inicio.strftime('%H:%M')} to {self.hora_fin.strftime('%H:%M')}"


class BookingAvailabilityLock(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    version = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(id=1),
                name="appointments_availability_lock_singleton",
            ),
        ]


class HorarioEspecial(models.Model):
    fecha = models.DateField(unique=True, verbose_name=_("Fecha"))
    hora_apertura = models.TimeField(verbose_name=_("Hora de apertura"))
    hora_cierre = models.TimeField(verbose_name=_("Hora de cierre"))
    razon = models.CharField(
        max_length=255,
        blank=True,
        null=True,
        verbose_name=_("Razón"),
    )

    class Meta:
        ordering = ("fecha",)
        verbose_name = _("Horario especial")
        verbose_name_plural = _("Horarios especiales")
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hora_apertura__lt=models.F("hora_cierre")),
                name="appointments_horario_apertura_antes_cierre",
            ),
        ]

    def clean(self):
        super().clean()
        if not self.fecha or not self.hora_apertura or not self.hora_cierre:
            return

        if self.hora_apertura >= self.hora_cierre:
            raise ValidationError(
                {"hora_cierre": "La hora de cierre debe ser posterior a la apertura."}
            )

        for value, field in (
            (self.hora_apertura, "hora_apertura"),
            (self.hora_cierre, "hora_cierre"),
        ):
            if value.minute % 30 or value.second or value.microsecond:
                raise ValidationError(
                    {field: "El horario debe usar intervalos exactos de 30 minutos."}
                )

        from .services.availability import get_schedule_conflicts

        conflicts = get_schedule_conflicts(
            day=self.fecha,
            windows=((self.hora_apertura, self.hora_cierre),),
            use_special=False,
        )
        if conflicts:
            raise ValidationError(
                "Este horario no puede aplicarse porque deja fuera del horario "
                f"{len(conflicts)} reserva(s) existente(s)."
            )

        if self.pk:
            previous_date = (
                type(self).objects.filter(pk=self.pk)
                .values_list("fecha", flat=True)
                .first()
            )
            if previous_date and previous_date != self.fecha:
                old_date_conflicts = get_schedule_conflicts(
                    day=previous_date,
                    use_special=False,
                )
                if old_date_conflicts:
                    raise ValidationError(
                        "No se puede cambiar la fecha porque el día anterior "
                        "volvería al horario habitual y dejaría "
                        f"{len(old_date_conflicts)} reserva(s) fuera."
                    )

    def __str__(self):
        return f"{self.fecha}: {self.hora_apertura:%H:%M}-{self.hora_cierre:%H:%M}"

