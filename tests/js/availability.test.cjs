const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(
  path.join(__dirname, "..", "..", "static", "js", "availability.js"),
  "utf8",
);

function setup({
  responses, date, service = "1", selected = "", excludeId = "",
  publicForm = false, override = false, exceptionalHour = "", adminSplit = false,
  adminTime = "",
}) {
  class Option {
    constructor(text, value) {
      this.textContent = text;
      this.value = value;
      this.disabled = false;
      this.selected = false;
    }

    cloneNode() {
      return new Option(this.textContent, this.value);
    }
  }

  function input(value) {
    return {
      value,
      dataset: {},
      events: {},
      addEventListener(name, handler) {
        this.events[name] = handler;
      },
    };
  }

  const dateInput = input(date);
  const dateTimeInput = adminSplit ? input(adminTime) : null;
  if (publicForm) dateInput.dataset.availabilityAlerts = "true";
  const serviceInput = input(service);
  const hourInput = input(selected);
  const overrideInput = override ? input("") : null;
  if (overrideInput) overrideInput.checked = false;
  hourInput.dataset.unavailableLabel = "(No disponible)";
  hourInput.dataset.availabilityError = "No se pudo consultar la disponibilidad.";
  hourInput.dataset.excludeCitaId = excludeId;
  hourInput.dataset.exceptionalHour = exceptionalHour;
  hourInput.setCustomValidity = function (message) { this.validationMessage = message; };
  hourInput.reportValidity = function () { this.validityReported = true; };
  hourInput.options = Array.from({ length: 48 }, (_, index) => {
    const hour = String(Math.floor(index / 2)).padStart(2, "0");
    return new Option(`${hour}:${index % 2 ? "30" : "00"}`, `${hour}:${index % 2 ? "30" : "00"}`);
  });
  hourInput.replaceChildren = function (...options) {
    this.options = options;
    this.value = "";
  };
  hourInput.add = function (option) {
    this.options.push(option);
    if (option.selected) this.value = option.value;
  };

  const requests = [];
  const timers = [];
  const alerts = [];
  let onReady;
  const document = {
    querySelector(selector) {
      if (selector.includes("permitir_fuera_horario")) return overrideInput;
      if (selector === 'input[name="fecha_1"]') return dateTimeInput;
      if (selector.startsWith("input")) return dateInput;
      if (selector.includes("hora")) return hourInput;
      if (selector.includes("servicio")) return serviceInput;
      return null;
    },
    getElementById() {
      return null;
    },
    addEventListener(name, handler) {
      if (name === "DOMContentLoaded") onReady = handler;
    },
  };
  const fetch = async (url) => {
    const params = new URL(url, "http://localhost").searchParams;
    requests.push(params);
    const key = `${params.get("service_id") || ""}|${params.get("date")}`;
    assert.ok(responses[key], `Respuesta no configurada: ${key}`);
    const response = await responses[key];
    if (typeof response.status === "number") return { ok: false, status: response.status };
    return {
      ok: true,
      json: async () => ({
        status: response.available.length ? "available" : "unavailable",
        causes: [],
        ...response,
      }),
    };
  };

  vm.runInNewContext(script, {
    document,
    window: { AVAILABILITY_URL: "/availability/" },
    Option,
    URLSearchParams,
    fetch,
    console,
    alert(message) { alerts.push(message); },
    setTimeout(handler, delay) {
      const timer = { handler, delay, cancelled: false };
      timers.push(timer);
      return timer;
    },
    clearTimeout(timer) {
      timer.cancelled = true;
    },
  });
  onReady();
  return { dateInput, dateTimeInput, serviceInput, hourInput, overrideInput, requests, timers, alerts };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const option = (select, value) => select.options.find((item) => item.value === value);

test("al seleccionar fecha y hora en admin consulta ISO y sincroniza fecha_1", async () => {
  const state = setup({
    date: "", service: "1", adminSplit: true,
    responses: { "1|2027-01-04": { available: ["10:00"], unavailable: ["10:30"] } },
  });
  assert.equal(state.requests.length, 0);
  state.dateInput.value = "2027-01-04";
  state.dateInput.events.input();
  await state.dateInput.events.change();
  assert.equal(state.requests[0].get("date"), "2027-01-04");
  assert.equal(state.requests[0].get("service_id"), "1");
  assert.equal(option(state.hourInput, "10:00").disabled, false);
  state.hourInput.value = "10:00";
  state.hourInput.events.change();
  assert.equal(state.dateTimeInput.value, "10:00");
});

test("al seleccionar primero la fecha y después el servicio consulta disponibilidad", async () => {
  const state = setup({
    date: "", service: "", adminSplit: true,
    responses: { "1|2027-01-04": { available: ["10:00"], unavailable: ["10:30"] } },
  });
  state.dateInput.value = "2027-01-04";
  await state.dateInput.events.change();
  assert.equal(state.requests.length, 0);
  state.serviceInput.value = "1";
  await state.serviceInput.events.change();
  assert.equal(state.requests[0].get("date"), "2027-01-04");
  assert.equal(option(state.hourInput, "10:30").disabled, true);
});

test("en edición conserva la hora histórica hasta cambiar el desplegable", async () => {
  const state = setup({
    date: "04/01/2027", selected: "10:30", excludeId: "42", adminSplit: true,
    adminTime: "10:00",
    responses: { "1|2027-01-04": { available: ["10:30", "11:00"], unavailable: [] } },
  });
  await settle();
  assert.equal(state.requests[0].get("date"), "2027-01-04");
  assert.equal(state.requests[0].get("exclude_cita_id"), "42");
  assert.equal(state.dateTimeInput.value, "10:00");
  state.hourInput.value = "11:00";
  state.hourInput.events.change();
  assert.equal(state.dateTimeInput.value, "11:00");
});

test("la excepción administrativa muestra horas adicionales sin alterar el modo normal", async () => {
  const state = setup({
    date: "2027-01-04", override: true, adminSplit: true,
    responses: { "1|2027-01-04": { available: ["10:00"], unavailable: ["10:30"] } },
  });
  await settle();
  assert.equal(option(state.hourInput, "22:00"), undefined);
  state.overrideInput.checked = true;
  await state.overrideInput.events.change();
  assert.equal(state.requests.length, 1);
  assert.equal(option(state.hourInput, "22:00").disabled, false);
  state.hourInput.value = "22:00";
  state.hourInput.events.change();
  assert.equal(state.dateTimeInput.value, "22:00");
  state.overrideInput.checked = false;
  await state.overrideInput.events.change();
  assert.equal(option(state.hourInput, "22:00"), undefined);
  assert.equal(option(state.hourInput, "10:30").disabled, true);
});

test("la edición conserva la hora excepcional solo para la fecha y servicio originales", async () => {
  const state = setup({
    date: "2027-01-04", selected: "22:00", excludeId: "42", exceptionalHour: "22:00",
    responses: {
      "1|2027-01-04": { available: ["10:00"], unavailable: [] },
      "2|2027-01-04": { available: ["10:00"], unavailable: [] },
    },
  });
  await settle();
  assert.equal(state.hourInput.value, "22:00");
  assert.equal(option(state.hourInput, "22:00").disabled, false);
  state.serviceInput.value = "2";
  await state.serviceInput.events.change();
  assert.equal(option(state.hourInput, "22:00"), undefined);
});

test("informa de errores de disponibilidad y permite reintentar", async () => {
  const state = setup({
    date: "2027-01-04",
    responses: {
      "1|2027-01-04": { status: 503 },
      "1|2027-01-05": { available: ["10:00"], unavailable: [] },
    },
  });
  await settle();
  assert.equal(state.hourInput.validationMessage, "No se pudo consultar la disponibilidad.");
  assert.equal(state.hourInput.validityReported, true);
  state.dateInput.value = "2027-01-05";
  await state.dateInput.events.change();
  assert.equal(state.hourInput.validationMessage, "");
  assert.equal(option(state.hourInput, "10:00").disabled, false);
});

test("horario habitual mantiene horas ocupadas y bloqueadas visibles", async () => {
  const { hourInput } = setup({
    date: "2027-01-04",
    responses: {
      "1|2027-01-04": {
        available: ["08:30", "10:00"],
        unavailable: ["09:00", "09:30"],
      },
    },
  });
  await settle();
  assert.deepEqual(
    hourInput.options.map((item) => item.value),
    ["", "08:30", "09:00", "09:30", "10:00"],
  );
  assert.equal(option(hourInput, "09:00").disabled, true);
  assert.equal(option(hourInput, "09:00").textContent, "09:00 (No disponible)");
  assert.equal(option(hourInput, "09:30").disabled, true);
  assert.equal(option(hourInput, "10:00").disabled, false);
});

test("edición actualiza fecha y servicio conservando solo horas del horario", async () => {
  const state = setup({
    date: "2027-01-05",
    selected: "09:00",
    excludeId: "42",
    responses: {
      "1|2027-01-05": {
        available: ["08:00", "09:00"],
        unavailable: ["08:30"],
      },
      "2|2027-01-05": {
        available: ["08:00"],
        unavailable: ["08:30", "09:00"],
      },
      "2|2027-01-06": {
        available: ["14:00"],
        unavailable: ["14:30"],
      },
    },
  });
  await settle();
  assert.equal(state.requests[0].get("exclude_cita_id"), "42");
  assert.equal(option(state.hourInput, "09:00").disabled, false);
  assert.equal(state.hourInput.value, "09:00");

  state.serviceInput.value = "2";
  await state.serviceInput.events.change();
  assert.equal(option(state.hourInput, "09:00").disabled, true);
  assert.notEqual(state.hourInput.value, "09:00");

  state.dateInput.value = "2027-01-06";
  await state.dateInput.events.change();
  assert.deepEqual(
    state.hourInput.options.map((item) => item.value),
    ["", "14:00", "14:30"],
  );
  assert.equal(option(state.hourInput, "14:30").disabled, true);
  assert.equal(option(state.hourInput, "15:00"), undefined);
});

test("una fecha bloqueada muestra sus horas deshabilitadas", async () => {
  const { hourInput } = setup({
    date: "2027-01-07",
    responses: {
      "1|2027-01-07": {
        available: [],
        unavailable: ["08:30", "09:00"],
      },
    },
  });
  await settle();
  assert.equal(option(hourInput, "08:30").disabled, true);
  assert.equal(option(hourInput, "09:00").textContent, "09:00 (No disponible)");
});

test("mantiene visible la hora inicial deshabilitada y consulta de nuevo al cambiar", async () => {
  const state = setup({
    date: "2027-01-07",
    selected: "09:00",
    excludeId: "42",
    responses: {
      "1|2027-01-07": {
        available: ["10:00"],
        unavailable: ["09:00", "09:30"],
      },
    },
  });
  await settle();
  assert.equal(option(state.hourInput, "09:00").disabled, true);
  assert.equal(option(state.hourInput, "09:00").textContent, "09:00 (No disponible)");
  assert.equal(state.hourInput.value, "09:00");
  await state.dateInput.events.change();
  assert.equal(state.requests.length, 2);
  assert.equal(state.hourInput.value, "");
});

test("actualiza la disponibilidad al alcanzar el límite indicado por el servidor", async () => {
  const response = {
    available: ["10:00", "10:30"],
    unavailable: ["09:30"],
    refresh_in_ms: 1500,
  };
  const state = setup({
    date: "2027-01-07",
    responses: { "1|2027-01-07": response },
  });
  await settle();
  assert.equal(state.timers[0].delay, 1500);
  response.available = ["10:30"];
  response.unavailable = ["09:30", "10:00"];
  response.refresh_in_ms = null;
  await state.timers[0].handler();
  assert.equal(state.requests.length, 2);
  assert.equal(option(state.hourInput, "10:00").disabled, true);
  assert.equal(option(state.hourInput, "10:00").textContent, "10:00 (No disponible)");
});

test("avisa y limpia solo tras selección pública explícita para cada estado", async () => {
  const messages = {
    blocked: "Ese día no curro, máquina. Está bloqueado.",
    closed: "Ese día no curro, máquina.",
    fully_booked: "Ese día está completo completo, niñote.",
    unavailable: "Mi niño, este día ya no tiene hueco ni pa’ colar un café ☕. Elige otro.",
  };
  for (const [status, message] of Object.entries(messages)) {
    const state = setup({
      date: "",
      publicForm: true,
      responses: {
        "1|2027-01-07": { status, causes: [status], available: [], unavailable: ["09:00"] },
      },
    });
    state.dateInput.value = "2027-01-07";
    await state.dateInput.events.change();
    assert.deepEqual(state.alerts, [message]);
    assert.equal(state.dateInput.value, "");
    assert.equal(state.hourInput.value, "");
    assert.deepEqual(state.hourInput.options.map((item) => item.value), [""]);
  }
});

test("consulta fecha sin servicio y avisa solo por bloqueo o cierre", async () => {
  const state = setup({
    date: "", service: "", publicForm: true,
    responses: {
      "|2027-01-07": { status: "blocked", causes: ["blocked_date"], available: [], unavailable: [] },
      "|2027-01-08": { status: "unchecked", causes: [], available: [], unavailable: [] },
    },
  });
  state.dateInput.value = "2027-01-07";
  await state.dateInput.events.change();
  assert.equal(state.requests[0].has("service_id"), false);
  assert.equal(state.alerts.length, 1);
  assert.equal(state.dateInput.value, "");
  state.dateInput.value = "2027-01-08";
  await state.dateInput.events.change();
  assert.equal(state.dateInput.value, "2027-01-08");
  assert.equal(state.alerts.length, 1);
});

test("al cambiar el servicio avisa si ese servicio no cabe", async () => {
  const state = setup({
    date: "2027-01-07", service: "", publicForm: true,
    responses: {
      "|2027-01-07": { status: "unchecked", causes: [], available: [], unavailable: [] },
      "2|2027-01-07": { status: "unavailable", causes: ["service_duration"], available: [], unavailable: [] },
    },
  });
  await settle();
  state.serviceInput.value = "2";
  await state.serviceInput.events.change();
  assert.equal(state.alerts.length, 1);
  assert.match(state.alerts[0], /ya no tiene hueco/);
  assert.equal(state.dateInput.value, "");
});

test("carga, administrador y temporizador no limpian ni muestran alertas", async () => {
  const blocked = { status: "blocked", causes: ["blocked_date"], available: [], unavailable: ["09:00"] };
  const initial = setup({ date: "2027-01-07", selected: "09:00", publicForm: true,
    responses: { "1|2027-01-07": blocked } });
  await settle();
  assert.equal(initial.dateInput.value, "2027-01-07");
  assert.equal(initial.hourInput.value, "09:00");
  assert.equal(initial.alerts.length, 0);

  const admin = setup({ date: "", responses: { "1|2027-01-07": blocked } });
  admin.dateInput.value = "2027-01-07";
  await admin.dateInput.events.change();
  assert.equal(admin.dateInput.value, "2027-01-07");
  assert.equal(option(admin.hourInput, "09:00").disabled, true);
  assert.equal(admin.alerts.length, 0);

  const response = { status: "available", causes: [], available: ["09:00"], unavailable: [], refresh_in_ms: 10 };
  const timed = setup({ date: "2027-01-07", selected: "09:00", publicForm: true,
    responses: { "1|2027-01-07": response } });
  await settle();
  Object.assign(response, { status: "unavailable", causes: ["minimum_notice"], available: [], unavailable: ["09:00"], refresh_in_ms: null });
  await timed.timers[0].handler();
  assert.equal(timed.dateInput.value, "2027-01-07");
  assert.equal(timed.hourInput.value, "09:00");
  assert.equal(timed.alerts.length, 0);
});

test("descarta respuestas antiguas y no confunde errores con falta de huecos", async () => {
  let resolveOld;
  const old = new Promise((resolve) => { resolveOld = resolve; });
  const state = setup({
    date: "", publicForm: true,
    responses: {
      "1|2027-01-07": old,
      "1|2027-01-08": { status: "available", causes: [], available: ["10:00"], unavailable: [] },
      "1|2027-01-09": { status: 503 },
    },
  });
  state.dateInput.value = "2027-01-07";
  const oldRequest = state.dateInput.events.change();
  state.dateInput.value = "2027-01-08";
  await state.dateInput.events.change();
  resolveOld({ status: "blocked", causes: ["blocked_date"], available: [], unavailable: [] });
  await oldRequest;
  assert.equal(state.dateInput.value, "2027-01-08");
  assert.equal(option(state.hourInput, "10:00").disabled, false);
  assert.deepEqual(state.alerts, []);
  state.dateInput.value = "2027-01-09";
  await state.dateInput.events.change();
  assert.equal(state.dateInput.value, "2027-01-09");
  assert.deepEqual(state.alerts, []);
  assert.equal(state.hourInput.validityReported, true);
});

test("descarta respuestas si cambia la fecha antes del evento change", async () => {
  let resolveOld;
  const old = new Promise((resolve) => { resolveOld = resolve; });
  const state = setup({
    date: "", publicForm: true, responses: { "1|2027-01-07": old },
  });
  state.dateInput.value = "2027-01-07";
  const pending = state.dateInput.events.change();
  state.dateInput.value = "2027-01-08";
  state.dateInput.events.input();
  resolveOld({ status: "blocked", causes: ["blocked_date"], available: [], unavailable: [] });
  await pending;
  assert.equal(state.dateInput.value, "2027-01-08");
  assert.deepEqual(state.alerts, []);
});
