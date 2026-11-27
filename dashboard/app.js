"use strict";

const el = (id) => document.getElementById(id);
const priceFormat = new Intl.NumberFormat("es-CL", {
  style: "currency", currency: "CLP", maximumFractionDigits: 0
});
const scoreFormat = new Intl.NumberFormat("es-CL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const session = { token: "", user: "", demo: false };
let catalog = new Map();
let context = "home";
let queryNumber = 0;
let sessionNumber = 0;
let latestClick = null;

function setConnection(state, text) {
  el("connection").dataset.state = state;
  el("connection").lastElementChild.textContent = text;
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json" };
  if (options.token) headers.Authorization = "Bearer " + options.token;
  if (options.body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch(path, {
      method: options.body ? "POST" : "GET", headers, signal: controller.signal,
      credentials: "same-origin", cache: "no-store",
      body: options.body ? JSON.stringify(options.body) : undefined
    });
    let payload = null;
    try { payload = await response.json(); } catch { /* Handle invalid responses below. */ }
    if (!response.ok) {
      const messages = {
        400: "La API rechazó los datos de la solicitud.",
        401: "El token es inválido o ha vencido.",
        403: "El token no tiene permiso para este recurso.",
        404: "El recurso solicitado no está disponible.",
        429: "Se alcanzó el límite de solicitudes. Espera antes de reintentar.",
        503: "El servicio requerido está temporalmente indisponible."
      };
      const err = new Error(messages[response.status] || "La API devolvió un error.");
      err.status = response.status;
      err.requestId = payload?.request_id;
      throw err;
    }
    if (!payload) throw new Error("El servicio devolvió una respuesta sin datos JSON.");
    return payload;
  } catch (err) {
    if (err.name === "AbortError") throw new Error("La solicitud superó los 20 segundos.");
    if (err instanceof TypeError) throw new Error("No se pudo establecer la conexión con la API.");
    throw err;
  } finally {
    clearTimeout(timer);
  }
}

function reportError(err) {
  return err.status ? err.message + " (HTTP " + err.status + ")" : err.message;
}

function resetResult(message, isError = false) {
  el("results-state").textContent = message;
  el("results-state").classList.toggle("error", isError);
  el("results-state").hidden = false;
  el("table-wrap").hidden = true;
  el("rows").replaceChildren();
  el("ranking-note").hidden = true;
  el("item-count").hidden = true;
  el("version").textContent = "—";
  el("request-id").textContent = "—";
  el("source").textContent = "—";
  el("source").className = "";
  el("query-user").textContent = session.user || "—";
}

function resetClick() {
  latestClick = null;
  el("event-status").textContent = "Al abrir una ficha desde el ranking, verás aquí la respuesta de la API.";
  el("event-id").hidden = true;
  el("retry-event").hidden = true;
}

function showContext() {
  const isProduct = context === "product";
  el("home-tab").setAttribute("aria-pressed", String(!isProduct));
  el("product-tab").setAttribute("aria-pressed", String(isProduct));
  el("product-tab").disabled = !catalog.size;
  el("product-field").hidden = !isProduct;
  el("product").disabled = !isProduct || !catalog.size;
  el("ranking-heading").textContent = isProduct ? "También te puede interesar" : "Recomendado para ti";
}

function fillProducts(items) {
  catalog = new Map(items.filter((item) => item.available !== false).map((item) => [item.id, item]));
  el("product").replaceChildren(...Array.from(catalog.values(), (item) => new Option(item.name, item.id)));
  if (!catalog.size) context = "home";
  showContext();
}

function displayRanking(result) {
  if (!Array.isArray(result.items)) throw new Error("La respuesta no contiene el ranking esperado.");
  const fragment = document.createDocumentFragment();
  for (const [index, item] of result.items.entries()) {
    const tr = document.createElement("tr");
    tr.insertCell().textContent = String(index + 1);
    const product = tr.insertCell();
    const name = document.createElement("span");
    name.className = "product-name";
    name.textContent = item.name;
    const category = document.createElement("span");
    category.className = "category";
    category.textContent = item.category;
    product.append(name, category);
    const price = tr.insertCell();
    price.className = "numeric";
    price.textContent = Number.isFinite(item.price_clp) ? priceFormat.format(item.price_clp) : "—";
    const score = tr.insertCell();
    score.className = "numeric score";
    score.textContent = !result.fallback && Number.isFinite(item.score) ? scoreFormat.format(item.score) : "—";
    const action = tr.insertCell();
    action.className = "row-action";
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = "Abrir ficha";
    button.setAttribute("aria-label", "Abrir ficha de " + item.name);
    button.disabled = !catalog.has(item.id);
    button.addEventListener("click", () => openProduct(item));
    action.append(button);
    fragment.append(tr);
  }
  el("rows").replaceChildren(fragment);
  el("source").textContent = result.fallback ? "Más vendidos" : "Modelo personalizado";
  el("source").className = result.fallback ? "origin popular" : "origin";
  el("version").textContent = result.model_version || "—";
  el("request-id").textContent = result.request_id || "—";
  el("item-count").hidden = false;
  el("item-count").textContent = result.items.length + (result.items.length === 1 ? " producto" : " productos");
  el("ranking-note").textContent = result.fallback
    ? "La API entregó la lista de respaldo por popularidad. Estos productos no tienen puntaje personalizado."
    : "Un puntaje estimado más alto indica mayor afinidad. El modelo aprendió de valoraciones de 1 a 5.";
  el("ranking-note").hidden = false;
  el("table-wrap").hidden = !result.items.length;
  el("results-state").hidden = Boolean(result.items.length);
  if (!result.items.length) el("results-state").textContent = "La API no devolvió productos disponibles para esta consulta.";
}

async function refreshRanking() {
  if (!session.token || !session.user) return;
  const revision = ++queryNumber;
  showContext();
  resetResult("Consultando el ranking…");
  el("refresh").disabled = true;
  const parameters = new URLSearchParams({ context });
  if (context === "product") parameters.set("product_id", el("product").value);
  try {
    const path = "/recommendations/" + encodeURIComponent(session.user) + "?" + parameters.toString();
    const data = await api(path, { token: session.token });
    if (revision !== queryNumber) return;
    displayRanking(data);
    setConnection("ok", "API conectada");
  } catch (err) {
    if (revision !== queryNumber) return;
    resetResult(reportError(err), true);
    el("request-id").textContent = err.requestId || "—";
    setConnection("error", "Error de consulta");
    if (err.status === 401) {
      session.token = "";
      if (!session.demo) el("access").hidden = false;
    }
  } finally {
    if (revision === queryNumber) el("refresh").disabled = false;
  }
}

function eventUuid() {
  if (typeof crypto.randomUUID === "function") return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (n) => n.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

async function registerClick(click) {
  el("retry-event").hidden = true;
  el("event-status").textContent = "Registrando clic en " + click.name + "…";
  el("event-id").textContent = click.body.event_id;
  el("event-id").hidden = false;
  try {
    const reply = await api("/track-interaction", { token: click.token, body: click.body });
    if (latestClick !== click) return;
    el("event-status").textContent = "Clic aceptado por la API para " + click.name + ".";
    el("event-id").textContent = reply.event_id || click.body.event_id;
  } catch (err) {
    if (latestClick !== click) return;
    el("event-status").textContent = "Registro sin confirmar. " + reportError(err);
    el("retry-event").hidden = false;
  }
}

function openProduct(item) {
  context = "product";
  el("product").value = item.id;
  latestClick = { name: item.name, token: session.token, body: {
    event_id: eventUuid(), product_id: item.id, type: "click",
    timestamp: new Date().toISOString(), schema_version: 1
  }};
  void registerClick(latestClick);
  void refreshRanking();
}

function prepareSession() {
  session.token = "";
  session.user = "";
  queryNumber++;
  context = "home";
  fillProducts([]);
  resetClick();
  resetResult("Conectando con el servicio de recomendaciones…");
  el("refresh").disabled = true;
  el("profile").disabled = true;
  document.querySelector(".context-field").disabled = true;
  setConnection("waiting", "Conectando");
}

async function startSession(profile, manual = null) {
  const revision = ++sessionNumber;
  prepareSession();
  try {
    const account = manual || await api("/api/session" + (profile ? "?profile=" + encodeURIComponent(profile) : ""));
    if (revision !== sessionNumber) return;
    const { token, user_id: user } = account;
    if (!token || !user) throw new Error("La sesión no incluye identidad y token.");
    const options = (account.profiles || [{ id: user, label: user }]).map((p) => new Option(p.label, p.id));
    el("profile").replaceChildren(...options);
    el("profile").value = user;
    session.user = user;
    session.token = token;
    session.demo = !manual;
    const data = await api("/api/catalog", { token });
    if (revision !== sessionNumber) return;
    fillProducts(data.items);
    el("access").hidden = true;
    el("manual-token").value = "";
    el("profile").disabled = Boolean(manual);
    document.querySelector(".context-field").disabled = false;
    await refreshRanking();
  } catch (err) {
    if (revision !== sessionNumber) return;
    if (manual || err.status === 403 || err.status === 404 || err.status === 401) {
      el("access").hidden = false;
      resetResult(manual ? reportError(err) : "Conecta tu cuenta para consultar las recomendaciones.", Boolean(manual));
      setConnection("waiting", "Sin sesión");
    } else {
      resetResult(reportError(err) + " Actualiza para volver a conectar.", true);
      setConnection("error", "Error de conexión");
    }
    session.token = "";
    session.user = "";
    el("query-user").textContent = "—";
    el("refresh").disabled = false;
  }
}

el("profile").addEventListener("change", () => void startSession(el("profile").value));
el("home-tab").addEventListener("click", () => { context = "home"; void refreshRanking(); });
el("product-tab").addEventListener("click", () => { context = "product"; void refreshRanking(); });
el("product").addEventListener("change", () => void refreshRanking());
el("refresh").addEventListener("click", () => {
  if (session.token) void refreshRanking();
  else if (session.demo && el("profile").value) void startSession(el("profile").value);
  else void startSession();
});
el("retry-event").addEventListener("click", () => {
  if (latestClick) void registerClick(latestClick);
});
el("access-form").addEventListener("submit", (ev) => {
  ev.preventDefault();
  void startSession(null, { token: el("manual-token").value.trim(), user_id: el("manual-user").value.trim() });
});

void startSession();
