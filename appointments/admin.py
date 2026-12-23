"""
Custom Admin for the *appointments* app.

Includes:
    • Appointment changelist with quick actions and admin-only extras.
    • 12-month stats chart (Matplotlib) moved to service layer,
      and a JSON endpoint suitable for Chart.js.

© 2024-2025  José Félix Gordo Castaño — Educational, non-commercial use only.
"""

from datetime import timedelta

from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected
from django.core.exceptions import PermissionDenied
from django.db.models.functions import ExtractYear
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from .forms import BloqueoHoraAdminForm, CitaAdminForm, FechaBloqueadaAdminForm
from .models import BloqueoHora, Cita, FechaBloqueada, HorarioEspecial
from .services.admin_stats import (
    count_appointments_by_month,
    render_monthly_chart_png_base64,
)
from .services.locking import AvailabilityAdminMixin


# ────────────────────────────────────────────────────────────────────────────────
# SIMPLE LIST FILTER: "Today / Tomorrow"
# Shows a visible filter chip and can be triggered via querystring (?hoy=1)
# ────────────────────────────────────────────────────────────────────────────────
class TodayFilter(admin.SimpleListFilter):
    title = "Hoy"
    parameter_name = "hoy"

    def lookups(self, request, model_admin):
        return (("1", "Hoy"),)

    def queryset(self, request, queryset):
        if self.value() == "1":
            now = timezone.localtime()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=1)
            return queryset.filter(fecha__gte=start, fecha__lt=end)
        return queryset


class TomorrowFilter(admin.SimpleListFilter):
    title = "Mañana"
    parameter_name = "manana"

    def lookups(self, request, model_admin):
        return (("1", "Mañana"),)

    def queryset(self, request, queryset):
        if self.value() == "1":
            now = timezone.localtime()
            start = (now + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            end = start + timedelta(days=1)
            return queryset.filter(fecha__gte=start, fecha__lt=end)
        return queryset


# ────────────────────────────────────────────────────────────────────────────────
# FILTER: "YEAR" (dynamic list of years with appointments, no hardcoding)
# Uses the admin queryset (respects permissions/search if you later add them).
# ────────────────────────────────────────────────────────────────────────────────
class YearFilter(admin.SimpleListFilter):
    title = "Año"
    parameter_name = "year"

    ALL = "all"

    def lookups(self, request, model_admin):
        qs = model_admin.get_queryset(request)
        years = (
            qs.annotate(y=ExtractYear("fecha"))
            .values_list("y", flat=True)
            .distinct()
            .order_by("-y")
        )
        return [(self.ALL, "Todos")] + [(str(y), str(y)) for y in years if y is not None]

    def choices(self, changelist):
        # "Todos" es explícito: sin parámetro, CitaAdmin.changelist_view fuerza el año actual,
        # así que la opción nativa "All" nunca podría mostrar todas las citas.
        for lookup, title in self.lookup_choices:
            yield {
                "selected": self.value() == str(lookup),
                "query_string": changelist.get_query_string({self.parameter_name: lookup}),
                "display": title,
            }

    def queryset(self, request, queryset):
        value = self.value()
        if value and value.isdecimal() and value.isascii() and 1 <= int(value) <= 9999:
            return queryset.filter(fecha__year=int(value))
        # "all" y cualquier valor no válido no filtran, sin provocar errores 500.
        return queryset


# ────────────────────────────────────────────────────────────────────────────────
# CITA ADMIN
# ────────────────────────────────────────────────────────────────────────────────
@admin.register(Cita)
class CitaAdmin(AvailabilityAdminMixin, admin.ModelAdmin):
    """Appointment management + stats chart (clean admin)."""

    form = CitaAdminForm
    list_display = (
        "usuario",
        "servicio",
        "fecha",
        "hora",
        "comentario_corto",
        "vista_icono",
        "ver_grafico_link",
    )
    search_fields = ("usuario__username", "servicio__nombre", "fecha")
    list_filter = (YearFilter, "servicio", TodayFilter, TomorrowFilter)
    ordering = ("-fecha",)
    list_per_page = 20

    actions = ["marcar_como_vistas"]

    def get_form(self, request, obj=None, change=False, **kwargs):
        form_class = super().get_form(request, obj, change=change, **kwargs)
        can_override = (
            request.user.is_active
            and request.user.is_staff
            and (
                self.has_change_permission(request, obj)
                if obj is not None
                else self.has_add_permission(request)
            )
        )

        class RequestCitaForm(form_class):
            def __init__(self, *args, **form_kwargs):
                form_kwargs["can_override_schedule"] = can_override
                super().__init__(*args, **form_kwargs)

        return RequestCitaForm

    def construct_change_message(self, request, form, formsets, add=False):
        message = super().construct_change_message(request, form, formsets, add)
        if getattr(form.instance, "_exception_override_used", False):
            message.append({"changed": {"fields": ["Reserva fuera del horario autorizada"]}})
        return message

    # Default: show current year only (unless user already filtered)
    def changelist_view(self, request, extra_context=None):
        if "year" not in request.GET and not request.GET.get("_changelist_filters"):
            params = request.GET.copy()
            params["year"] = str(timezone.localtime().year)
            request.GET = params
            request.META["QUERY_STRING"] = params.urlencode()
        return super().changelist_view(request, extra_context=extra_context)

    def marcar_como_vistas(self, request, queryset):
        updated = queryset.update(vista=True)
        self.message_user(request, f"{updated} appointment(s) marked as viewed.")
    marcar_como_vistas.short_description = "Marcar como vistas"

    # -------- HELPERS (list_display) --------
    def comentario_corto(self, obj):
        """Truncate long comments with a tooltip."""
        text = obj.comentario or ""
        if len(text) > 50:
            return format_html('<span title="{}">{}…</span>', text, text[:50])
        return text
    comentario_corto.short_description = "Comentario"

    def vista_icono(self, obj):
        """Visual boolean for 'vista'."""
        return "✔️" if obj.vista else "❌"
    vista_icono.short_description = "Vista"

    def ver_grafico_link(self, obj):
        """Per-row link to the chart page (convenience)."""
        url = reverse("admin:cita_dashboard")
        return format_html('<a class="btn-admin-action" href="{}">📊 Dashboard</a>', url)
    ver_grafico_link.short_description = "Gráfico"

    # -------- SHORTCUTS: "Today / Tomorrow" redirect --------
    def _require_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied

    def citas_hoy_redirect(self, request):
        self._require_view(request)
        changelist_url = reverse("admin:appointments_cita_changelist")
        return redirect(f"{changelist_url}?hoy=1")

    def citas_manana_redirect(self, request):
        self._require_view(request)
        changelist_url = reverse("admin:appointments_cita_changelist")
        return redirect(f"{changelist_url}?manana=1")

    def dashboard_citas(self, request):
        self._require_view(request)
        return render(request, "admin/dashboard_citas.html", self._page_context(request, "Dashboard de citas"))

    def _page_context(self, request, title, **extra):
        # Sin each_context() la plantilla no recibe has_permission y la cabecera
        # (selector de tema, hoja adminDashboard.css) no se renderiza.
        return {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": title,
            **extra,
        }

    # -------- EXTRA ADMIN URLs --------
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "dashboard/",
                self.admin_site.admin_view(self.dashboard_citas),
                name="cita_dashboard",
            ),
            path(
                "graficar/",
                self.admin_site.admin_view(self.graficar_citas),
                name="cita_graph",
            ),
            path(
                "graficar/data/",
                self.admin_site.admin_view(self.graficar_citas_data),
                name="cita_graph_data",
            ),
            path(
                "hoy/",
                self.admin_site.admin_view(self.citas_hoy_redirect),
                name="appointments_cita_changelist_hoy",
            ),
            path(
                "mañana/",
                self.admin_site.admin_view(self.citas_manana_redirect),
                name="appointments_cita_changelist_manana",
            ),
        ]
        return custom + urls

    # -------- Admin views (HTML + JSON) --------
    def graficar_citas(self, request):
        """Render a template with the base64-embedded chart."""
        self._require_view(request)
        context = self._page_context(
            request,
            "Citas del último año",
            grafico=render_monthly_chart_png_base64(months_back=12),
        )
        return render(request, "admin/grafico_citas.html", context)

    def graficar_citas_data(self, request):
        """Return JSON with labels/counts for Chart.js."""
        self._require_view(request)
        labels, counts = count_appointments_by_month(months_back=12)
        return JsonResponse({"labels": labels, "counts": counts})

# ────────────────────────────────────────────────────────────────────────────────
# DATE BLOCKED - ADMIN
# ────────────────────────────────────────────────────────────────────────────────
@admin.register(FechaBloqueada)
class FechaBloqueadaAdmin(AvailabilityAdminMixin, admin.ModelAdmin):
    """Block whole dates (no appointments allowed)."""

    form = FechaBloqueadaAdminForm
    list_display = ("fecha", "razon", "tiene_bloqueos", "ver_bloqueos_link")
    search_fields = ("fecha", "razon")
    list_filter = ("fecha",)

    def tiene_bloqueos(self, obj):
        """True if the date has hour-range blocks registered."""
        return BloqueoHora.objects.filter(fecha=obj.fecha).exists()
    tiene_bloqueos.boolean = True
    tiene_bloqueos.short_description = "Tiene bloqueos"

    def ver_bloqueos_link(self, obj):
        """Link to the hour blocks filtered by the same date."""
        url = (
            reverse("admin:appointments_bloqueohora_changelist")
            + f"?fecha__exact={obj.fecha.isoformat()}"
        )
        return format_html(
            '<a class="btn-admin-action" href="{}">Ver franjas horarias</a>',
            url,
        )
    ver_bloqueos_link.short_description = "Franjas horarias"

# ────────────────────────────────────────────────────────────────────────────────
# BLOCK HRS - ADMIN
# ────────────────────────────────────────────────────────────────────────────────
@admin.register(BloqueoHora)
class BloqueoHoraAdmin(AvailabilityAdminMixin, admin.ModelAdmin):
    """Block hour ranges within a specific date."""

    form = BloqueoHoraAdminForm
    list_display = ("fecha", "hora_inicio", "hora_fin", "razon")
    list_filter = ("fecha",)
    search_fields = ("fecha", "razon")


@admin.register(HorarioEspecial)
class HorarioEspecialAdmin(AvailabilityAdminMixin, admin.ModelAdmin):
    list_display = ("fecha", "hora_apertura", "hora_cierre", "razon")
    list_filter = ("fecha",)
    search_fields = ("fecha", "razon")
    ordering = ("fecha",)

    def get_actions(self, request):
        actions = super().get_actions(request)
        if "delete_selected" in actions:
            _, name, description = actions["delete_selected"]
            actions[name] = (type(self).delete_selected_checked, name, description)
        return actions

    def delete_selected_checked(self, request, queryset):
        if request.POST.get("post"):
            protected = [
                obj.fecha.isoformat()
                for obj in queryset
                if self._conflicts_after_delete(obj)
            ]
            if protected:
                self.message_user(
                    request,
                    "No se eliminaron horarios porque las siguientes fechas tienen "
                    f"reservas en conflicto: {', '.join(protected)}.",
                    level=messages.ERROR,
                )
                return None
        return delete_selected(self, request, queryset)

    def _conflicts_after_delete(self, obj):
        from .services.availability import get_schedule_conflicts

        return get_schedule_conflicts(day=obj.fecha, use_special=False)

    def delete_model(self, request, obj):
        conflicts = self._conflicts_after_delete(obj)
        if conflicts:
            self.message_user(
                request,
                "No se puede eliminar el horario especial: "
                f"{len(conflicts)} reserva(s) quedarían fuera del horario habitual.",
                level=messages.ERROR,
            )
            return
        super().delete_model(request, obj)

    def _delete_view(self, request, object_id, extra_context=None):
        obj = self.get_object(request, object_id)
        if obj and request.method == "POST" and not self.has_delete_permission(request, obj):
            raise PermissionDenied
        if obj and request.method == "POST" and self._conflicts_after_delete(obj):
            conflicts = self._conflicts_after_delete(obj)
            self.message_user(
                request,
                "No se puede eliminar el horario especial: "
                f"{len(conflicts)} reserva(s) quedarían fuera del horario habitual.",
                level=messages.ERROR,
            )
            return redirect("admin:appointments_horarioespecial_changelist")
        return super()._delete_view(request, object_id, extra_context)

    def delete_queryset(self, request, queryset):
        protected = []
        for obj in queryset:
            if self._conflicts_after_delete(obj):
                protected.append(obj.fecha.isoformat())
        if protected:
            self.message_user(
                request,
                "No se eliminaron horarios porque las siguientes fechas tienen "
                f"reservas en conflicto: {', '.join(protected)}.",
                level=messages.ERROR,
            )
            return
        super().delete_queryset(request, queryset)
