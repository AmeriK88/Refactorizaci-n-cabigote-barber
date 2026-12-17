const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = readFileSync(
  path.join(__dirname, "static", "appointments", "js", "availability.js"),
  "utf8",
);

function setup({ responses, date, service = "1", selected = "", excludeId = "" }) {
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
  const serviceInput = input(service);
  const hourInput = input(selected);
  hourInput.dataset.unavailableLabel = "(No disponible)";
  hourInput.dataset.availabilityError = "No se pudo consultar la disponibilidad.";
  hourInput.dataset.excludeCitaId = excludeId;
  hourInput.setCustomValidity = function (message) { this.validationMessage = message; };
  hourInput.reportValidity = function () { this.validityReported = true; };
  hourInput.options = [];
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
  let onReady;
  const document = {
    querySelector(selector) {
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
    const key = `${params.get("service_id")}|${params.get("date")}`;
    assert.ok(responses[key], `Respuesta no configurada: ${key}`);
    if (responses[key].status) return { ok: false, status: responses[key].status };
    return { ok: true, json: async () => responses[key] };
  };

  vm.runInNewContext(script, {
    document,
    window: { AVAILABILITY_URL: "/availability/" },
    Option,
    URLSearchParams,
    fetch,
    console,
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
  return { dateInput, serviceInput, hourInput, requests, timers };
}

const settle = () => new Promise((resolve) => setImmediate(resolve));
const option = (select, value) => select.options.find((item) => item.value === value);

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
