document.addEventListener("DOMContentLoaded", () => {
  const dateInput = document.querySelector(
    'input[name="fecha"], input[name="fecha_0"]'
  );
  const hourInput = document.querySelector('select[name="hora"]');
  const serviceInput = document.querySelector('select[name="servicio"]');
  if (!dateInput || !hourInput || !serviceInput) return;

  const availabilityUrl =
    window.AVAILABILITY_URL ||
    dateInput.dataset.availabilityUrl ||
    hourInput.dataset.availabilityUrl;
  const excludeId =
    window.EXCLUDE_CITA_ID || hourInput.dataset.excludeCitaId;
  const placeholder = new Option("Seleccione una hora", "");
  const unavailableLabel = hourInput.dataset.unavailableLabel;
  const availabilityError = hourInput.dataset.availabilityError;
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
    if (!availabilityUrl || !serviceId || !day) return null;
    const params = new URLSearchParams({ service_id: serviceId, date: day });
    if (excludeId) params.set("exclude_cita_id", String(excludeId));

    const response = await fetch(`${availabilityUrl}?${params}`, {
      headers: { "X-Requested-With": "XMLHttpRequest" },
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (!Array.isArray(data.available) || !Array.isArray(data.unavailable)) {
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
  const updateHours = async (preserveUnavailableSelection = false) => {
    const serial = ++requestSerial;
    if (refreshTimer !== null) {
      clearTimeout(refreshTimer);
      refreshTimer = null;
    }
    const day = normalizeDate(dateInput.value);
    const serviceId = serviceInput.value;
    if (!day || !serviceId) {
      renderHours({ available: [], unavailable: [] }, "");
      return;
    }

    const selected = hourInput.value;
    try {
      const availability = await fetchAvailability(serviceId, day);
      if (serial !== requestSerial || availability === null) return;
      hourInput.setCustomValidity("");
      renderHours(availability, selected, preserveUnavailableSelection);
      if (Number.isFinite(availability.refresh_in_ms) && availability.refresh_in_ms > 0) {
        refreshTimer = setTimeout(
          () => updateHours(true),
          Math.min(availability.refresh_in_ms, 2147483647)
        );
      }
    } catch (error) {
      if (serial !== requestSerial) return;
      console.error("No se pudo cargar la disponibilidad", error);
      renderHours({ available: [], unavailable: [] }, "");
      hourInput.setCustomValidity(availabilityError);
      hourInput.reportValidity();
    }
  };

  dateInput.addEventListener("change", () => updateHours());
  serviceInput.addEventListener("change", () => updateHours());
  updateHours(true);
});
