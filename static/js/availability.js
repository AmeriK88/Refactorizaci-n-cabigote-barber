document.addEventListener("DOMContentLoaded", () => {
  const dateInput = document.querySelector(
    'input[name="fecha"], input[name="fecha_0"]'
  );
  const hourInput = document.querySelector('select[name="hora"]');
  const serviceInput = document.querySelector('select[name="servicio"]');
  const dateTimeInput = document.querySelector('input[name="fecha_1"]');
  const overrideInput = document.querySelector('input[name="permitir_fuera_horario"]');
  if (!dateInput || !hourInput || !serviceInput) return;

  const allHours = Array.from(hourInput.options, (option) => option.value).filter(Boolean);
  const initialDate = dateInput.value;
  const initialService = serviceInput.value;
  const exceptionalHour = hourInput.dataset.exceptionalHour;
  const availabilityUrl =
    window.AVAILABILITY_URL ||
    dateInput.dataset.availabilityUrl ||
    hourInput.dataset.availabilityUrl;
  const excludeId =
    window.EXCLUDE_CITA_ID || hourInput.dataset.excludeCitaId;
  const placeholder = new Option("Seleccione una hora", "");
  const unavailableLabel = hourInput.dataset.unavailableLabel;
  const availabilityError = hourInput.dataset.availabilityError;
  const alertsEnabled = dateInput.dataset.availabilityAlerts === "true";
  const alerts = {
    blocked: "Ese día no curro, máquina. Está bloqueado.",
    closed: "Ese día no curro, máquina.",
    fully_booked: "Ese día está completo completo, niñote.",
    unavailable: "Mi niño, este día ya no tiene hueco ni pa’ colar un café ☕. Elige otro.",
  };
  if (!unavailableLabel) {
    console.error("Falta la etiqueta de horas no disponibles");
    return;
  }
  const normalizeDate = (value) => {
    const localized = /^(\d{2})\/(\d{2})\/(\d{4})$/.exec(value);
    return localized
      ? `${localized[3]}-${localized[2]}-${localized[1]}`
      : value;
  };

  const fetchAvailability = async (serviceId, day) => {
    if (!availabilityUrl || !day) return null;
    const params = new URLSearchParams({ date: day });
    if (serviceId) params.set("service_id", serviceId);
    if (excludeId) params.set("exclude_cita_id", String(excludeId));

    const response = await fetch(`${availabilityUrl}?${params}`, {
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (
      !Array.isArray(data.available) || !Array.isArray(data.unavailable) ||
      !Array.isArray(data.causes) ||
      !["unchecked", "available", "blocked", "closed", "fully_booked", "unavailable"].includes(data.status)
    ) {
      throw new Error("Respuesta de disponibilidad inválida");
    }
    return data;
  };

  const renderHours = (availability, selected, preserveUnavailableSelection = false) => {
    hourInput.replaceChildren(placeholder.cloneNode(true));
    const unavailable = new Set(availability.unavailable);
    const hours = [...new Set([...availability.available, ...unavailable])].sort();
    hours.forEach((value) => {
      const disabled = unavailable.has(value);
      const label = disabled ? `${value} ${unavailableLabel}` : value;
      const option = new Option(label, value);
      option.disabled = disabled;
      option.selected = value === selected && (!disabled || preserveUnavailableSelection);
      hourInput.add(option);
    });
  };

  let requestSerial = 0;
  let refreshTimer = null;
  const updateHours = async ({ preserveUnavailableSelection = false, explicit = false } = {}) => {
    const serial = ++requestSerial;
    if (refreshTimer !== null) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
    const day = normalizeDate(dateInput.value);
    const serviceId = serviceInput.value;
    if (!day || (!serviceId && !alertsEnabled)) {
      renderHours({ available: [], unavailable: [] }, "");
      hourInput.setCustomValidity("");
      return;
    }

    const selected = hourInput.value;
    if (overrideInput && overrideInput.checked) {
      hourInput.setCustomValidity("");
      renderHours({ available: allHours, unavailable: [] }, selected);
      return;
    }
    try {
      const availability = await fetchAvailability(serviceId, day);
      if (
        serial !== requestSerial || availability === null ||
        day !== normalizeDate(dateInput.value) || serviceId !== serviceInput.value
      ) return;
      hourInput.setCustomValidity("");
      if (alertsEnabled && explicit && alerts[availability.status]) {
        alert(alerts[availability.status]);
        dateInput.value = "";
        renderHours({ available: [], unavailable: [] }, "");
        return;
      }
      if (
        exceptionalHour && selected === exceptionalHour &&
        normalizeDate(initialDate) === day && initialService === serviceId &&
        !availability.available.includes(selected) &&
        !availability.unavailable.includes(selected)
      ) {
        availability.available.push(selected);
      }
      renderHours(availability, selected, preserveUnavailableSelection);
      if (Number.isFinite(availability.refresh_in_ms) && availability.refresh_in_ms > 0) {
        refreshTimer = setTimeout(
          () => updateHours({ preserveUnavailableSelection: true }),
          Math.min(availability.refresh_in_ms, 2147483647)
        );
      }
    } catch (error) {
      if (
        serial !== requestSerial || day !== normalizeDate(dateInput.value) ||
        serviceId !== serviceInput.value
      ) return;
      console.error("No se pudo cargar la disponibilidad", error);
      renderHours({ available: [], unavailable: [] }, "");
      hourInput.setCustomValidity(availabilityError);
      hourInput.reportValidity();
    }
  };

  dateInput.addEventListener("input", () => {
    requestSerial++;
    if (refreshTimer !== null) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
  });
  dateInput.addEventListener("change", () => updateHours({ explicit: true }));
  serviceInput.addEventListener("change", () => updateHours({ explicit: true }));
  if (dateTimeInput) {
    hourInput.addEventListener("change", () => {
      if (hourInput.value) dateTimeInput.value = hourInput.value;
    });
  }
  if (overrideInput) overrideInput.addEventListener("change", () => updateHours());
  updateHours({ preserveUnavailableSelection: true });
});
