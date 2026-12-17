from django import forms 
from datetime import datetime, time
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from .models import Cita, HorarioEspecial
from services.models import Servicio
from products.models import Imagen
from .services.availability import VALID_HOURS_CHOICES, minimum_booking_start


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
        self.fields["hora"].widget.attrs["data-unavailable-label"] = _(
            "(No disponible)"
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

    class Meta:
        model = Cita
        fields = "__all__"

    class Media:
        js = ("appointments/js/availability.js",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["hora"].widget.attrs["data-availability-url"] = reverse(
            "appointments:availability_for_date"
        )
        self.fields["hora"].widget.attrs["data-unavailable-label"] = _(
            "(No disponible)"
        )
        if self.instance.pk:
            self.fields["hora"].required = False
            self.fields["hora"].widget.attrs["data-exclude-cita-id"] = (
                self.instance.pk
            )
        if not self.is_bound and isinstance(self.instance.hora, time):
            self.initial["hora"] = self.instance.hora.strftime("%H:%M")

    def clean(self):
        cleaned = super().clean()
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


# Autor / Licencia: José Félix Gordo Castaño — Uso educativo, no comercial
