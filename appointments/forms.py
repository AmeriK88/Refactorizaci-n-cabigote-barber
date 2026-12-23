from django import forms 
from datetime import datetime, time
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from .models import BloqueoHora, Cita, FechaBloqueada, HorarioEspecial
from services.models import Servicio
from products.models import Imagen
from .services.availability import (
    VALID_HOURS_CHOICES,
    minimum_booking_start,
    overlaps_block,
    validate_service_duration_change,
)


# ------------------------------------------------------------------
# PERSONALIZED CHOICE FIELDS
# ------------------------------------------------------------------
class ServicioChoiceField(forms.ModelChoiceField):
    """Display service name + price in the dropdown."""
    def label_from_instance(self, obj):
        precio = "€N/A" if obj.precio is None else f"€{obj.precio:.2f}" # type: ignore[arg-type]
        return f"{obj.nombre} - {precio}" # type: ignore[arg-type]


class ImagenChoiceField(forms.ModelChoiceField):
    """Display product title + price in the dropdown."""
    def label_from_instance(self, obj):
        precio = "€N/A" if obj.precio is None else f"€{obj.precio:.2f}" # type: ignore[arg-type]
        return f"{obj.titulo} - {precio}" # type: ignore[arg-type]


# ------------------------------------------------------------------
# APPOINTMENT FORM
# ------------------------------------------------------------------

class CitaForm(forms.ModelForm):
    HORA_CHOICES = [("", "Seleccione una hora")] + VALID_HOURS_CHOICES
    hora = forms.ChoiceField(choices=HORA_CHOICES, label="Hora")


    servicio = ServicioChoiceField(
        queryset=Servicio.objects.all(),
        label="Servicio",
        empty_label="Seleccione un servicio",
        widget=forms.Select,
    )

    producto = ImagenChoiceField(
        queryset=Imagen.objects.all(),
        label="Producto (Opcional)",
        required=False,
        widget=forms.Select,
    )

    class Meta:
        model = Cita
        fields = ["servicio", "producto", "fecha", "hora", "comentario"]
        widgets = {
            "fecha": forms.DateInput(
                format="%Y-%m-%d",
                attrs={"type": "date", "class": "form-control"}
            ),
            "comentario": forms.Textarea(
                attrs={
                    "rows": 3,
                    "class": "form-control",
                    "placeholder": "Comentarios adicionales…",
                }
            ),
        }

    # --------------------------
    # INIT: apply Bootstrap classes
    # --------------------------
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for field in self.fields.values():
            widget = field.widget
            base = "form-select" if isinstance(widget, forms.Select) else "form-control"
            widget.attrs["class"] = f"{widget.attrs.get('class', '')} {base}".strip()
            if not isinstance(widget, forms.Select):
                widget.attrs.setdefault("placeholder", field.label)
        self.fields["fecha"].widget.attrs["data-availability-url"] = reverse(
            "appointments:availability_for_date"
        )
        self.fields["fecha"].widget.attrs["data-availability-alerts"] = "true"
        if not self.instance.pk:
            self.fields["fecha"].widget.attrs["min"] = timezone.localdate().isoformat()
        self.fields["hora"].widget.attrs["data-unavailable-label"] = _(
            "(No disponible)"
        )
        self.fields["hora"].widget.attrs["data-availability-error"] = _(
            "No se pudo consultar la disponibilidad. Cambia la fecha para volver a intentarlo."
        )
        if not self.is_bound and isinstance(self.instance.hora, time):
            self.initial["hora"] = self.instance.hora.strftime("%H:%M")

    # --------------------------
    # CUSTOM VALIDATIONS
    # --------------------------
    def clean_fecha(self):
        """Return an *aware* datetime (00:00) instead of a naive date."""
        raw = self.cleaned_data["fecha"]  
        dia = raw.date() if isinstance(raw, datetime) else raw

        if (
            dia.weekday() >= 5
            and not HorarioEspecial.objects.filter(fecha=dia).exists()
        ):
            raise forms.ValidationError("¡El finde no curro mi niño!")
        if dia < timezone.localdate():
            raise forms.ValidationError("La fecha ya pasó puntal.")

        # Build aware datetime at midnight in current TZ
        dt_midnight = datetime.combine(dia, time.min)
        return timezone.make_aware(dt_midnight, timezone.get_current_timezone())

    def clean_hora(self):
        hora_raw = self.cleaned_data["hora"] 
        hora = (
            hora_raw
            if isinstance(hora_raw, time)
            else datetime.strptime(hora_raw, "%H:%M").time()
        )

        opciones_str = [h for h, _ in self.HORA_CHOICES if h]  # sin el placeholder ""
        opciones_time = [datetime.strptime(h, "%H:%M").time() for h in opciones_str]

        if hora not in opciones_time:
            raise forms.ValidationError("Hora fuera de rango.")

        return hora

    def clean(self):
        cleaned = super().clean()
        fecha = cleaned.get("fecha")
        hora = cleaned.get("hora")

        if not fecha or not hora:
            return cleaned 

        dia = fecha.date() if isinstance(fecha, datetime) else fecha
        if isinstance(hora, str):
            try:
                hora = datetime.strptime(hora, "%H:%M").time()
            except ValueError:
                self.add_error("hora", "Formato de hora inválido.")
                return cleaned

        # Combining datetime aware
        tz = timezone.get_current_timezone()
        seleccion = timezone.make_aware(datetime.combine(dia, hora), tz)

        # Regla: mínimo 1 hora de antelación
        if seleccion < minimum_booking_start():
            self.add_error("hora", "Debes reservar con al menos 1 hora de antelación.")

        return cleaned


class CitaAdminForm(forms.ModelForm):
    hora = forms.ChoiceField(
        choices=CitaForm.HORA_CHOICES,
        label="Hora",
    )
    permitir_fuera_horario = forms.BooleanField(
        label="Permitir reserva fuera del horario establecido",
        required=False,
        help_text="Las demás restricciones se comprobarán al guardar.",
    )

    class Meta:
        model = Cita
        fields = "__all__"

    class Media:
        js = ("js/availability.js",)

    def __init__(self, *args, **kwargs):
        self.can_override_schedule = kwargs.pop("can_override_schedule", False)
        super().__init__(*args, **kwargs)
        if not self.can_override_schedule:
            self.fields.pop("permitir_fuera_horario", None)
        date_widget = self.fields["fecha"].widget
        if isinstance(date_widget, forms.SplitDateTimeWidget):
            date_widget.widgets[0].input_type = "date"
            date_widget.widgets[0].format = "%Y-%m-%d"
        self.fields["hora"].widget.attrs["data-availability-url"] = reverse(
            "appointments:availability_for_date"
        )
        self.fields["hora"].widget.attrs["data-unavailable-label"] = _(
            "(No disponible)"
        )
        self.fields["hora"].widget.attrs["data-availability-error"] = _(
            "No se pudo consultar la disponibilidad. Cambia la fecha para volver a intentarlo."
        )
        if self.instance.pk:
            self.fields["hora"].required = False
            self.fields["hora"].widget.attrs["data-exclude-cita-id"] = (
                self.instance.pk
            )
            if self.instance.horario_excepcional:
                self.fields["hora"].widget.attrs["data-exceptional-hour"] = (
                    self.instance.hora.strftime("%H:%M")
                )
        if not self.is_bound and isinstance(self.instance.hora, time):
            self.initial["hora"] = self.instance.hora.strftime("%H:%M")

    def clean(self):
        cleaned = super().clean()
        if not self.can_override_schedule and "permitir_fuera_horario" in self.data:
            raise forms.ValidationError(_("No tienes permiso para esta excepción."))
        self.instance._allow_schedule_override = bool(
            self.can_override_schedule and cleaned.get("permitir_fuera_horario")
        )
        if self.instance.pk and not cleaned.get("hora"):
            fecha = cleaned.get("fecha")
            servicio = cleaned.get("servicio")
            if (
                fecha
                and servicio
                and timezone.localtime(fecha).date()
                == timezone.localtime(self.instance.fecha).date()
                and servicio.pk == self.instance.servicio_id
            ):
                cleaned["hora"] = self.instance.hora
            else:
                self.add_error("hora", _("Este campo es obligatorio."))
        return cleaned


class FechaBloqueadaAdminForm(forms.ModelForm):
    class Meta:
        model = FechaBloqueada
        fields = "__all__"

    def clean_fecha(self):
        day = self.cleaned_data["fecha"]
        previous = FechaBloqueada.objects.filter(pk=self.instance.pk).values_list(
            "fecha", flat=True
        ).first()
        if day != previous and Cita.objects.filter(fecha__date=day).exists():
            raise forms.ValidationError(_("Esta fecha tiene reservas existentes."))
        return day


class BloqueoHoraAdminForm(forms.ModelForm):
    class Meta:
        model = BloqueoHora
        fields = "__all__"

    def clean(self):
        cleaned = super().clean()
        fields = ("fecha", "hora_inicio", "hora_fin")
        if not all(cleaned.get(field) for field in fields):
            return cleaned
        values = tuple(cleaned[field] for field in fields)
        previous = BloqueoHora.objects.filter(pk=self.instance.pk).values_list(
            *fields
        ).first()
        if values != previous:
            block = BloqueoHora(**dict(zip(fields, values)))
            citas = Cita.objects.filter(fecha__date=block.fecha).select_related("servicio")
            if any(
                overlaps_block(cita.fecha, int(cita.servicio.duracion or 30), block)
                for cita in citas
            ):
                raise forms.ValidationError(_("Este bloqueo afecta a reservas existentes."))
        return cleaned


class ServicioAvailabilityAdminForm(forms.ModelForm):
    class Meta:
        model = Servicio
        fields = "__all__"

    def clean_duracion(self):
        minutes = self.cleaned_data["duracion"]
        if self.instance.pk:
            previous = Servicio.objects.filter(pk=self.instance.pk).values_list(
                "duracion", flat=True
            ).get()
            if minutes != previous:
                try:
                    validate_service_duration_change(self.instance, minutes or 30)
                except forms.ValidationError as error:
                    raise forms.ValidationError(
                        _("La duración propuesta entra en conflicto con reservas existentes.")
                    ) from error
        return minutes


# Autor / Licencia: José Félix Gordo Castaño — Uso educativo, no comercial
