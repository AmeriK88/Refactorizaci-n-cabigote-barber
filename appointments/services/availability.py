"""Central booking availability rules."""

from datetime import date, datetime, time, timedelta

from django.core.exceptions import ValidationError
from django.db.models import Count
from django.utils import timezone

from appointments.models import (
    BloqueoHora,
    Cita,
    FechaBloqueada,
    HorarioEspecial,
)
from services.models import Servicio


STANDARD_WINDOWS = (
    (time(8, 30), time(13, 0)),
    (time(16, 0), time(20, 30)),
)
VALID_HOURS_CHOICES = [
    (
        f"{hour:02d}:{minute:02d}",
        datetime.combine(date(2000, 1, 1), time(hour, minute)).strftime("%H:%M"),
    )
    for hour in range(24)
    for minute in (0, 30)
]
VALID_HOURS_VALUES = [value for value, _ in VALID_HOURS_CHOICES]


def _as_time(value):
    if isinstance(value, str):
        return datetime.strptime(value, "%H:%M").time()
    return value


def get_schedule_windows(day):
    special = HorarioEspecial.objects.filter(fecha=day).first()
    if special:
        return ((special.hora_apertura, special.hora_cierre),)
    return STANDARD_WINDOWS


def _candidate_times(windows):
    candidates = []
    day = date(2000, 1, 1)
    for opening, closing in windows:
        current = datetime.combine(day, opening)
        close = datetime.combine(day, closing)
        while current < close:
            candidates.append(current.time())
            current += timedelta(minutes=30)
    return candidates


def get_start_hours_for_date(day, service_minutes):
    return _get_start_hours_for_windows(get_schedule_windows(day), service_minutes)


def _get_start_hours_for_windows(windows, service_minutes):
    duration = timedelta(minutes=service_minutes)
    day_anchor = date(2000, 1, 1)
    result = []
    for candidate in _candidate_times(windows):
        start = datetime.combine(day_anchor, candidate)
        if any(
            datetime.combine(day_anchor, opening) <= start
            and start + duration <= datetime.combine(day_anchor, closing)
            for opening, closing in windows
        ):
            result.append(candidate.strftime("%H:%M"))
    return result


def build_calendar_constraints(*, exclude_cita_id=None):
    qs_citas = Cita.objects.all()
    if exclude_cita_id:
        qs_citas = qs_citas.exclude(id=exclude_cita_id)

    horas_por_dia = (
        qs_citas.values("fecha__date")
        .annotate(total_citas=Count("hora"))
        .filter(total_citas=len(VALID_HOURS_VALUES))
    )
    fechas_ocupadas = [item["fecha__date"].isoformat() for item in horas_por_dia]
    fechas_bloqueadas = list(
        FechaBloqueada.objects.values_list("fecha", flat=True)
    )

    horas_ocupadas_por_fecha = {}
    for cita in qs_citas:
        day = cita.fecha.date().isoformat()
        horas_ocupadas_por_fecha.setdefault(day, []).append(cita.hora.strftime("%H:%M"))

    bloqueos_por_fecha = {}
    for bloqueo in BloqueoHora.objects.all():
        day = bloqueo.fecha.isoformat()
        bloqueos_por_fecha.setdefault(day, [])
        for hour in VALID_HOURS_VALUES:
            if bloqueo.hora_inicio <= _as_time(hour) < bloqueo.hora_fin:
                bloqueos_por_fecha[day].append(hour)

    return (
        fechas_ocupadas,
        [day.isoformat() for day in fechas_bloqueadas],
        horas_ocupadas_por_fecha,
        bloqueos_por_fecha,
    )


def normalize_booking_datetime(*, fecha, hora):
    if isinstance(fecha, datetime):
        if timezone.is_aware(fecha):
            fecha = timezone.localtime(fecha).date()
        else:
            fecha = fecha.date()
    hora = _as_time(hora)
    fecha_hora = timezone.make_aware(
        datetime.combine(fecha, hora),
        timezone.get_current_timezone(),
    )
    return fecha, hora, fecha_hora


def overlaps(existing_start, existing_minutes, new_start, new_minutes):
    existing_end = existing_start + timedelta(minutes=existing_minutes)
    new_end = new_start + timedelta(minutes=new_minutes)
    return max(existing_start, new_start) < min(existing_end, new_end)


def overlaps_block(start_dt, minutes, bloqueo):
    end_dt = start_dt + timedelta(minutes=minutes)
    tz = timezone.get_current_timezone()
    block_start = timezone.make_aware(
        datetime.combine(bloqueo.fecha, bloqueo.hora_inicio),
        tz,
    )
    block_end = timezone.make_aware(
        datetime.combine(bloqueo.fecha, bloqueo.hora_fin),
        tz,
    )
    return max(start_dt, block_start) < min(end_dt, block_end)


def _is_in_schedule(day, start_time, service_minutes, windows=None):
    if start_time.minute % 30 or start_time.second or start_time.microsecond:
        return False
    if windows is None:
        windows = get_schedule_windows(day)
    anchor = date(2000, 1, 1)
    start = datetime.combine(anchor, start_time)
    end = start + timedelta(minutes=service_minutes)
    return any(
        datetime.combine(anchor, opening) <= start
        and end <= datetime.combine(anchor, closing)
        for opening, closing in windows
    )


def get_schedule_conflicts(*, day, windows=None, exclude_cita_id=None, use_special=True):
    check_blocks = windows is None and not use_special
    if windows is None:
        windows = (
            get_schedule_windows(day) if use_special
            else (() if day.weekday() >= 5 else STANDARD_WINDOWS)
        )
    citas = Cita.objects.filter(fecha__date=day).select_related("servicio")
    if exclude_cita_id:
        citas = citas.exclude(pk=exclude_cita_id)
    blocked_date = check_blocks and FechaBloqueada.objects.filter(fecha=day).exists()
    blocks = list(BloqueoHora.objects.filter(fecha=day)) if check_blocks else []
    return [
        cita
        for cita in citas
        if (
            blocked_date
            or (
                not cita.horario_excepcional
                and not _is_in_schedule(
                    day,
                    cita.hora,
                    int(getattr(cita.servicio, "duracion", 30) or 30),
                    windows,
                )
            )
            or any(
                overlaps_block(
                    cita.fecha,
                    int(getattr(cita.servicio, "duracion", 30) or 30),
                    block,
                )
                for block in blocks
            )
        )
    ]


def _has_duration_conflict(
    citas, *, fecha_hora_inicio, new_minutes, exclude_cita_id=None,
    duration_overrides=None,
):
    return any(
        overlaps(
            cita.fecha,
            (
                duration_overrides[cita.servicio_id]
                if duration_overrides and cita.servicio_id in duration_overrides
                else int(getattr(cita.servicio, "duracion", 30) or 30)
            ),
            fecha_hora_inicio,
            new_minutes,
        )
        for cita in citas
        if cita.pk != exclude_cita_id
    )


def has_duration_conflict(
    *, fecha_hora_inicio, new_minutes, exclude_cita_id=None, duration_overrides=None
):
    citas = Cita.objects.filter(
        fecha__date=fecha_hora_inicio.date()
    ).select_related("servicio")
    return _has_duration_conflict(
        citas,
        fecha_hora_inicio=fecha_hora_inicio,
        new_minutes=new_minutes,
        exclude_cita_id=exclude_cita_id,
        duration_overrides=duration_overrides,
    )


def _validation_context(day):
    return (
        HorarioEspecial.objects.filter(fecha=day).first(),
        FechaBloqueada.objects.filter(fecha=day).exists(),
        list(BloqueoHora.objects.filter(fecha=day)),
        list(Cita.objects.filter(fecha__date=day).select_related("servicio")),
    )


def validate_datetime_for_booking(
    *, fecha, hora, fecha_hora, service_minutes, exclude_cita_id=None,
    duration_overrides=None, allow_schedule_override=False, _context=None,
):
    special, blocked, blocks, citas = (
        _validation_context(fecha) if _context is None else _context
    )
    if blocked:
        raise ValidationError({"fecha": "Esta fecha está bloqueada. Selecciona otra."})

    if hora.minute % 30 or hora.second or hora.microsecond:
        raise ValidationError({"hora": "La hora debe usar intervalos de 30 minutos."})

    if hora.hour * 60 + hora.minute + service_minutes > 24 * 60:
        raise ValidationError({"hora": "El servicio no puede atravesar la medianoche."})

    closed_weekend = fecha.weekday() >= 5 and not special
    if closed_weekend and not allow_schedule_override:
        raise ValidationError({"fecha": "¡El finde no curro mi niño!"})

    windows = (
        ((special.hora_apertura, special.hora_cierre),)
        if special else STANDARD_WINDOWS
    )
    outside_schedule = closed_weekend or not _is_in_schedule(
        fecha, hora, service_minutes, windows
    )
    if outside_schedule and not allow_schedule_override:
        raise ValidationError(
            {
                "hora": (
                    "La hora seleccionada no está dentro del horario aplicable "
                    "para la duración del servicio."
                )
            }
        )

    for bloqueo in blocks:
        if overlaps_block(fecha_hora, service_minutes, bloqueo):
            raise ValidationError(
                {
                    "hora": (
                        "¡Chavalote! La duración del servicio pisa un bloqueo "
                        f"administrativo en esa fecha ({bloqueo.hora_inicio:%H:%M} - "
                        f"{bloqueo.hora_fin:%H:%M})."
                    )
                }
            )

    if _has_duration_conflict(
        citas,
        fecha_hora_inicio=fecha_hora,
        new_minutes=service_minutes,
        exclude_cita_id=exclude_cita_id,
        duration_overrides=duration_overrides,
    ):
        raise ValidationError({"hora": "Ya hay una cita que se solapa con ese horario."})
    return bool(outside_schedule)


def validate_service_duration_change(service, minutes):
    previous_day = None
    context = None
    for cita in Cita.objects.filter(servicio=service).order_by("fecha").iterator():
        day, hour, start = normalize_booking_datetime(fecha=cita.fecha, hora=cita.hora)
        if day != previous_day:
            context = _validation_context(day)
            previous_day = day
        validate_datetime_for_booking(
            fecha=day,
            hora=hour,
            fecha_hora=start,
            service_minutes=minutes,
            exclude_cita_id=cita.pk,
            duration_overrides={service.pk: minutes},
            allow_schedule_override=cita.horario_excepcional,
            _context=context,
        )


def get_available_start_hours_for_date(
    *, day, service_minutes, exclude_cita_id=None
):
    available, _ = get_booking_availability_for_date(
        day=day, service_minutes=service_minutes, exclude_cita_id=exclude_cita_id
    )
    return available


def minimum_booking_start():
    return timezone.now() + timedelta(hours=1)


def _bookings_cover_windows(day, windows, citas):
    tz = timezone.get_current_timezone()
    intervals = sorted(
        (
            cita.fecha,
            cita.fecha + timedelta(minutes=int(getattr(cita.servicio, "duracion", 30) or 30)),
        )
        for cita in citas
    )
    for opening, closing in windows:
        cursor = timezone.make_aware(datetime.combine(day, opening), tz)
        end = timezone.make_aware(datetime.combine(day, closing), tz)
        for start, finish in intervals:
            if finish <= cursor:
                continue
            if start > cursor:
                break
            cursor = max(cursor, finish)
            if cursor >= end:
                break
        if cursor < end:
            return False
    return bool(windows)


def get_booking_availability_details_for_date(
    *, day, service_minutes=None, exclude_cita_id=None, earliest_start=None
):
    """Return slot lists and day status; without a service, only check day closure."""
    special = HorarioEspecial.objects.filter(fecha=day).first()
    windows = (
        ((special.hora_apertura, special.hora_cierre),)
        if special else STANDARD_WINDOWS
    )
    candidates = (
        _get_start_hours_for_windows(windows, service_minutes)
        if service_minutes is not None else []
    )
    result = {
        "available": [],
        "unavailable": [],
        "status": "unchecked",
        "causes": [],
        "special_schedule": bool(special),
    }
    if FechaBloqueada.objects.filter(fecha=day).exists():
        result.update(status="blocked", causes=["blocked_date"], unavailable=candidates)
        return result
    if day.weekday() >= 5 and not special:
        result.update(status="closed", causes=["regular_closure"], unavailable=candidates)
        return result
    if service_minutes is None:
        return result

    citas = Cita.objects.filter(fecha__date=day).select_related("servicio")
    if exclude_cita_id:
        citas = citas.exclude(id=exclude_cita_id)
    citas = list(citas)
    bloqueos = list(BloqueoHora.objects.filter(fecha=day))
    available = []
    unavailable = []
    causes = set()
    if not candidates:
        causes.add("service_duration")

    for value in candidates:
        _, _, start = normalize_booking_datetime(fecha=day, hora=value)
        reasons = set()
        if earliest_start is not None and start < earliest_start:
            reasons.add("minimum_notice")
        if any(overlaps_block(start, service_minutes, block) for block in bloqueos):
            reasons.add("hour_block")
        if any(
            overlaps(
                cita.fecha,
                int(getattr(cita.servicio, "duracion", 30) or 30),
                start,
                service_minutes,
            )
            for cita in citas
        ):
            reasons.add("bookings")
        if reasons:
            causes.update(reasons)
            unavailable.append(value)
        else:
            available.append(value)
    status = "available" if available else "unavailable"
    if (
        not available
        and causes == {"bookings"}
        and _bookings_cover_windows(day, windows, citas)
    ):
        status = "fully_booked"
    result.update(
        available=available, unavailable=unavailable, status=status, causes=sorted(causes)
    )
    return result


def get_booking_availability_for_date(
    *, day, service_minutes, exclude_cita_id=None, earliest_start=None
):
    result = get_booking_availability_details_for_date(
        day=day, service_minutes=service_minutes, exclude_cita_id=exclude_cita_id,
        earliest_start=earliest_start,
    )
    return result["available"], result["unavailable"]


def get_unavailable_start_hours_for_date(
    *, day, service_minutes, exclude_cita_id=None
):
    _, unavailable = get_booking_availability_for_date(
        day=day, service_minutes=service_minutes, exclude_cita_id=exclude_cita_id
    )
    return unavailable


def build_unavailable_hours_by_date(
    *, service_minutes, exclude_cita_id=None, citas_qs=None
):
    days = {
        cita.fecha.date()
        for cita in (citas_qs if citas_qs is not None else Cita.objects.all())
    }
    days.update(BloqueoHora.objects.values_list("fecha", flat=True))
    return {
        day.isoformat(): get_unavailable_start_hours_for_date(
            day=day,
            service_minutes=service_minutes,
            exclude_cita_id=exclude_cita_id,
        )
        for day in days
    }


def build_unavailable_by_service(*, exclude_cita_id=None):
    citas_qs = Cita.objects.select_related("servicio")
    if exclude_cita_id:
        citas_qs = citas_qs.exclude(id=exclude_cita_id)
    return {
        str(servicio.id): build_unavailable_hours_by_date(
            service_minutes=int(getattr(servicio, "duracion", 30) or 30),
            exclude_cita_id=exclude_cita_id,
            citas_qs=citas_qs,
        )
        for servicio in Servicio.objects.only("id", "duracion")
    }
