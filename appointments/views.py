from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.conf import settings
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET
from datetime import timedelta, timezone as dt_timezone
from math import ceil
from uuid import uuid4

from core.decorators import handle_exceptions
from services.models import Servicio

from .forms import CitaForm
from .models import BookingAvailabilityLock, Cita
from .services.forms import apply_validation_error_to_form
from .services.availability import (
    build_calendar_constraints,
    get_booking_availability_details_for_date,
    minimum_booking_start,
    normalize_booking_datetime,
    validate_datetime_for_booking,
)
from .services.notifications import (
    notify_booking_created,
    notify_booking_deleted,
    notify_booking_updated,
)
from .services.locking import availability_post, notify_after_commit


def _escape_ics_text(value):
    text = (value or "").replace("\\", "\\\\")
    text = text.replace(";", "\\;").replace(",", "\\,")
    return text.replace("\r\n", "\\n").replace("\n", "\\n")


def _format_ics_local_datetime(value):
    dt = timezone.localtime(value)
    return dt.strftime("%Y%m%dT%H%M%S")


def _build_cita_ics(cita):
    start = timezone.localtime(cita.fecha)
    duration_minutes = int(getattr(cita.servicio, "duracion", 30) or 30)
    end = start + timedelta(minutes=duration_minutes)

    uid = f"cita-{cita.id}-{uuid4().hex}@cabigotebarbershop"
    dtstamp = timezone.now().astimezone(dt_timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tz_name = settings.TIME_ZONE

    summary = _escape_ics_text(cita.servicio.nombre or "Cita en Cabigote Barbershop")

    description_lines = [
        f"Servicio: {cita.servicio.nombre}",
    ]
    if cita.comentario:
        description_lines.append(f"Comentario: {cita.comentario}")

    location = getattr(settings, "BUSINESS_LOCATION", "")

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Cabigote Barbershop//Citas//ES",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;TZID={tz_name}:{_format_ics_local_datetime(start)}",
        f"DTEND;TZID={tz_name}:{_format_ics_local_datetime(end)}",
        f"SUMMARY:{summary}",
        f"DESCRIPTION:{_escape_ics_text(chr(10).join(description_lines))}",
    ]

    if location:
        lines.append(f"LOCATION:{_escape_ics_text(location)}")

    lines.extend([
        "END:VEVENT",
        "END:VCALENDAR",
        "",
    ])

    return "\r\n".join(lines)



# APPOINTMENT RESERVATION
@login_required
@handle_exceptions
def reservar_cita(request, servicio_id=None):
    if request.method == "POST":
        result = _reservar_cita_post(request)
        if isinstance(result, HttpResponse):
            return result
        form = result
    else:
        servicio = Servicio.objects.filter(id=servicio_id).first() if servicio_id else None
        form = CitaForm(initial={"servicio": servicio} if servicio else {})
    fechas, bloqueadas, horas, bloqueos = build_calendar_constraints()
    return render(request, "appointments/reservar_cita.html", {
        "form": form,
        "fechas_ocupadas": fechas,
        "fechas_bloqueadas": bloqueadas,
        "horas_ocupadas_por_fecha": horas,
        "bloqueos_por_fecha": bloqueos,
    })


@availability_post
def _reservar_cita_post(request):
    form = CitaForm(request.POST)
    if form.is_valid():
        fecha, hora, fecha_hora = normalize_booking_datetime(
            fecha=form.cleaned_data["fecha"], hora=form.cleaned_data["hora"]
        )
        try:
            validate_datetime_for_booking(
                fecha=fecha,
                hora=hora,
                fecha_hora=fecha_hora,
                service_minutes=int(form.cleaned_data["servicio"].duracion or 30),
            )
        except ValidationError as error:
            apply_validation_error_to_form(form, error)
        if not form.errors:
            cita = form.save(commit=False)
            cita.usuario = request.user
            cita.fecha = fecha_hora
            cita.hora = hora
            cita.save()
            transaction.on_commit(
                lambda: messages.success(
                    request, "¡Viejito! Ya tienes tu cita confirmada. ¡Esa es niñote!"
                )
            )
            notify_after_commit(request, notify_booking_created, request.user.email, cita)
            return redirect("users:perfil_usuario")
    return form



# APPOINTMENT HISTORY
@login_required
@handle_exceptions
def ver_citas(request):
    current_year = timezone.localdate().year

    years = [
        d.year
        for d in Cita.objects.filter(usuario=request.user).dates(
            "fecha", "year", order="DESC"
        )
    ]

    if current_year not in years:
        years = [current_year] + years

    try:
        selected_year = int(request.GET.get("year", current_year))
    except (TypeError, ValueError):
        selected_year = current_year

    if years and selected_year not in years:
        selected_year = years[0]

    citas_activas = (
        Cita.objects.filter(usuario=request.user, fecha__gte=timezone.now())
        .select_related("servicio")
        .order_by("fecha", "hora")
    )

    citas_pasadas_qs = (
        Cita.objects.filter(
            usuario=request.user,
            fecha__lt=timezone.now(),
            fecha__year=selected_year,
        )
        .select_related("servicio")
        .order_by("-fecha", "-hora")
    )

    total_gastado_year = (
        citas_pasadas_qs.aggregate(total=Sum("servicio__precio"))["total"] or 0
    )

    paginator = Paginator(citas_pasadas_qs, 18)
    page_number = request.GET.get("page")
    citas_pasadas = paginator.get_page(page_number)

    return render(
        request,
        "appointments/ver_citas.html",
        {
            "citas_activas": citas_activas,
            "citas_pasadas": citas_pasadas,
            "years": years,
            "selected_year": selected_year,
            "total_gastado_year": total_gastado_year,
        },
    )


# APPOINTMENT EDITING
@login_required
@handle_exceptions
def editar_cita(request, cita_id):
    if request.method == "POST":
        result = _editar_cita_post(request, cita_id)
        if isinstance(result, HttpResponse):
            return result
        form, cita = result
    else:
        cita = get_object_or_404(Cita, id=cita_id, usuario=request.user)
        if cita.fecha < timezone.now():
            messages.error(request, "¡Ñooosss! ¡Se te fue el baifo! La fecha ya pasó.")
            return redirect("appointments:ver_citas")
        form = CitaForm(instance=cita)

    fechas_ocupadas, fechas_bloqueadas, horas_ocupadas_por_fecha, bloqueos_por_fecha = (
        build_calendar_constraints(exclude_cita_id=cita_id)
    )
    return render(
        request,
        "appointments/editar_cita.html",
        {
            "form": form,
            "cita": cita, 
            "fechas_ocupadas": fechas_ocupadas,
            "fechas_bloqueadas": fechas_bloqueadas,
            "horas_ocupadas_por_fecha": horas_ocupadas_por_fecha,
            "bloqueos_por_fecha": bloqueos_por_fecha,
        },
    )


@availability_post
def _editar_cita_post(request, cita_id):
    cita = get_object_or_404(Cita, id=cita_id, usuario=request.user)
    if cita.fecha < timezone.now():
        messages.error(request, "¡Ñooosss! ¡Se te fue el baifo! La fecha ya pasó.")
        return redirect("appointments:ver_citas")
    form = CitaForm(request.POST, instance=cita)
    if form.is_valid():
        fecha, hora, fecha_hora = normalize_booking_datetime(
            fecha=form.cleaned_data["fecha"], hora=form.cleaned_data["hora"]
        )
        try:
            validate_datetime_for_booking(
                fecha=fecha,
                hora=hora,
                fecha_hora=fecha_hora,
                service_minutes=int(form.cleaned_data["servicio"].duracion or 30),
                exclude_cita_id=cita_id,
            )
        except ValidationError as error:
            apply_validation_error_to_form(form, error)
        if not form.errors:
            cita = form.save(commit=False)
            cita.fecha = fecha_hora
            cita.hora = hora
            cita.save()
            transaction.on_commit(
                lambda: messages.success(request, "¡Eres un puntal! Actualizaste tu cita.")
            )
            notify_after_commit(request, notify_booking_updated, request.user.email, cita)
            return redirect("appointments:ver_citas")
    return form, cita



# DELETE APPOINTMENT
@login_required
@handle_exceptions
def eliminar_cita(request, cita_id):
    if request.method == "POST":
        result = _eliminar_cita_post(request, cita_id)
        if isinstance(result, HttpResponse):
            return result
        cita = result
    else:
        cita = get_object_or_404(Cita, id=cita_id, usuario=request.user)

    if not cita.puede_cancelar():
        return render(
            request,
            "appointments/eliminar_cita.html",
            {
                "cita": cita,
                "error_message": "¡Mi niño! No puedes cancelar citas con 24hrs de antelación.",
            },
        )
    return render(request, "appointments/eliminar_cita.html", {"cita": cita})


@availability_post
def _eliminar_cita_post(request, cita_id):
    cita = get_object_or_404(Cita, id=cita_id, usuario=request.user)
    if not cita.puede_cancelar():
        return cita
    cita_detalle = {
        "usuario": request.user.get_full_name() or request.user.username,
        "email": request.user.email,
        "servicio": cita.servicio.nombre,
        "fecha": cita.fecha,
        "hora": cita.hora,
    }
    cita.delete()
    transaction.on_commit(
        lambda: messages.success(request, "¡Fuerte loco! Has cancelado tu cita.")
    )
    notify_after_commit(request, notify_booking_deleted, cita_detalle["email"], cita_detalle)
    return redirect("appointments:ver_citas")



@login_required
@require_GET
def availability_for_date(request):
    service_id = request.GET.get("service_id")
    date_str = request.GET.get("date")

    if not date_str:
        return JsonResponse({"unavailable": []}, status=400)

    day = parse_date(date_str)
    if not day:
        return JsonResponse({"unavailable": []}, status=400)

    exclude_cita_id = request.GET.get("exclude_cita_id")
    exclude_cita_id = int(exclude_cita_id) if exclude_cita_id and exclude_cita_id.isdigit() else None
    for _ in range(3):
        version = BookingAvailabilityLock.objects.values_list("version", flat=True).get(pk=1)
        if exclude_cita_id:
            citas = Cita.objects.all()
            if not (
                request.user.is_staff
                and request.user.has_perm("appointments.change_cita")
            ):
                citas = citas.filter(usuario=request.user)
            get_object_or_404(citas, pk=exclude_cita_id)
        service_minutes = None
        if service_id:
            servicio = get_object_or_404(
                Servicio.objects.only("id", "duracion"), id=service_id
            )
            service_minutes = int(getattr(servicio, "duracion", 30) or 30)
        earliest_start = minimum_booking_start()
        availability = get_booking_availability_details_for_date(
            day=day,
            service_minutes=service_minutes,
            exclude_cita_id=exclude_cita_id,
            earliest_start=earliest_start,
        )
        if BookingAvailabilityLock.objects.values_list("version", flat=True).get(pk=1) == version:
            break
    else:
        return JsonResponse(
            {"error": "La disponibilidad está cambiando. Inténtalo de nuevo."},
            status=503,
        )
    refresh_in_ms = None
    if availability["available"]:
        _, _, next_start = normalize_booking_datetime(
            fecha=day, hora=availability["available"][0]
        )
        refresh_in_ms = max(
            1, ceil((next_start - earliest_start).total_seconds() * 1000) + 1
        )
    return JsonResponse({**availability, "refresh_in_ms": refresh_in_ms})


@login_required
@require_GET
def descargar_cita_ics(request, cita_id):
    cita = get_object_or_404(
        Cita.objects.select_related("servicio"),
        id=cita_id,
        usuario=request.user,
    )

    ics_content = _build_cita_ics(cita)
    response = HttpResponse(ics_content, content_type="text/calendar; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="cita-{cita.id}.ics"'
    return response


# Autor: José Félix Gordo Castaño
# Copyright (C) 2024 José Félix Gordo Castaño
# Este archivo está licenciado para uso exclusivo con fines educativos y de aprendizaje. 
# No se permite la venta ni el uso comercial sin autorización expresa del autor.