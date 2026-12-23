"use strict";
const $ = id => document.getElementById(id);
const LEVELS = ["low", "medium", "high", "critical"], STATUSES = ["confirmed", "unconfirmed", "resolved"];
const STALE_MS = 3000;
const label = name => name.replace(/^animal_(.+)$/, "$1 animal").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
};
const store = {
  get: key => { try { return localStorage.getItem(key) || ""; } catch (e) { return ""; } },
  set: (key, value) => { try { localStorage.setItem(key, value); } catch (e) { /* private window */ } },
};

let token = store.get("safemob-token"), streamUrl = store.get("safemob-stream");
let config = { severity_order: [], stream_url: "" };
let hazards = [], pins = new Map(), selected = null, opener = null, map = null, fitted = false;

// ---------- backend ----------

async function api(path) {
  const r = await fetch(path, { headers: { Authorization: `Bearer ${token}` }, signal: AbortSignal.timeout(10000) });
  if (r.status === 401 || r.status === 403) throw Object.assign(new Error("Access code not accepted"), { auth: true });
  if (!r.ok) throw new Error(`Error ${r.status}`);
  return r.json();
}

function chip(id, on, text) {
  $(id).className = `chip ${on ? "on" : "off"}`;
  if ($(id).textContent !== text) $(id).textContent = text;
}

function rankKey({ properties: p }) {
  const type = config.severity_order.indexOf(p.hazard_class);
  return [p.status === "resolved" ? 1 : 0, -LEVELS.indexOf(p.severity.level),
    type < 0 ? 999 : type, STATUSES.indexOf(p.status), -p.confidence.fused];
}

function byRank(a, b) {
  const x = rankKey(a), y = rankKey(b);
  for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return x[i] - y[i];
  return a.id < b.id ? -1 : 1;
}

let lastAnswer = "";
async function loadHazards() {
  try {
    const data = await api("/v1/hazards?limit=1000");
    chip("map-link", true, "Map data: connected");
    const answer = JSON.stringify(data.features);
    if (answer === lastAnswer) return;
    lastAnswer = answer;
    hazards = data.features.sort(byRank);
    hazards.forEach((f, i) => { f.rank = i + 1; });
    const chosen = $("type").value, types = [...new Set(hazards.map(f => f.properties.hazard_class))].sort();
    $("type").replaceChildren(new Option("All", ""), ...types.map(t => new Option(label(t), t)));
    $("type").value = types.includes(chosen) ? chosen : "";
    drawPins();
    render();
  } catch (e) {
    chip("map-link", false, e.auth ? "Map data: access code needed" : "Map data: disconnected");
    if (e.auth && !$("settings").open) openSettings(token ? "That access code was not accepted." : "");
    if (!hazards.length) $("count").textContent = "No map data yet";
  }
}

async function pollHazards() {
  await loadHazards();
  setTimeout(pollHazards, 4000);
}

// ---------- list and map ----------

function visible() {
  const sev = $("severity").value, status = $("status").value, type = $("type").value;
  return hazards.filter(({ properties: p }) => (!sev || p.severity.level === sev) &&
    (!type || p.hazard_class === type) &&
    (!status || (status === "open" ? p.status !== "resolved" : p.status === status)));
}

const origin = p => p.sources.includes("mock") ? "simulated" : p.sources.includes("replay") ? "test data" : "";

function render() {
  const shown = visible(), focused = document.activeElement?.dataset?.id;
  $("count").textContent = hazards.length ? `${shown.length} of ${hazards.length} hazards, most severe first`
    : "No hazards yet. They appear here after the car has passed them.";
  $("list").replaceChildren(...shown.map(f => {
    const p = f.properties, li = make("li"), b = make("button");
    b.type = "button";
    b.dataset.id = f.id;
    b.setAttribute("aria-current", String(f.id === selected));
    const text = make("span", "", label(p.hazard_class));
    text.append(make("small", "", [p.place_name, p.status, origin(p)].filter(Boolean).join(", ")));
    b.append(make("span", `rank ${p.severity.level}`, f.rank), text, make("span", `tag ${p.severity.level}`, p.severity.level));
    b.onclick = () => show(f.id, null);
    li.append(b);
    return li;
  }));
  if (focused) document.querySelector(`#list [data-id="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
  const ids = new Set(shown.map(f => f.id));
  for (const [id, pin] of pins) pin.getElement().hidden = !ids.has(id);
}

async function startMap() {
  let style = "https://tiles.openfreemap.org/styles/positron";
  try { ({ style_url: style } = await api("/v1/maps/config")); } catch (e) { /* defaults */ }
  try {
    map = new maplibregl.Map({ container: "map", style, center: [77.2205, 28.622], zoom: 13, attributionControl: false });
    map.addControl(new maplibregl.AttributionControl({ compact: false }));
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
    map.on("dragstart", () => setFollow(false));
    drawPins();
    render();
  } catch (e) { map = null; $("map-error").hidden = false; }
}

function drawPins() {
  if (!map) return;
  for (const pin of pins.values()) pin.remove();
  pins = new Map();
  for (const f of [...hazards].reverse()) {       // most severe last, so it is on top
    const p = f.properties, el = make("button", `pin rank ${p.severity.level} ${p.status}`, f.rank);
    el.type = "button";
    el.onclick = () => show(f.id, el);
    pins.set(f.id, new maplibregl.Marker({ element: el }).setLngLat(f.geometry.coordinates).addTo(map));
    el.setAttribute("aria-label", `Rank ${f.rank}: ${label(p.hazard_class)}, ${p.severity.level}`);
  }
  if (!fitted && hazards.length && !car) {
    fitted = true;
    const box = new maplibregl.LngLatBounds();
    hazards.forEach(f => box.extend(f.geometry.coordinates));
    map.fitBounds(box, { padding: 70, maxZoom: 16, animate: false });
  }
}

async function show(id, pin) {
  const f = hazards.find(h => h.id === id);
  if (!f) return;
  const p = f.properties, box = $("detail"), [lon, lat] = f.geometry.coordinates;
  selected = id;
  opener = pin;
  render();
  setFollow(false);
  if (map) map.easeTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), 15.5) });
  const close = make("button", "close", "Close");
  close.type = "button";
  close.onclick = closeDetail;
  const facts = make("dl"), add = (k, v) => facts.append(make("dt", "", k), make("dd", "", v));
  add("Severity", `${p.severity.level} (rank ${f.rank})`);
  add("Reason", p.severity.reason);
  add("Status", p.status);
  add("Confidence", `${Math.round(p.confidence.fused * 100)}%`);
  add("Bump sensor", p.imu_confirmed ? "confirmed it" : "has not confirmed it");
  if (p.place_name) add("Place", p.place_name);
  add("Coordinates", `${lat.toFixed(6)}, ${lon.toFixed(6)}`);
  add("Accuracy", `about ${p.accuracy_m.toFixed(1)} m`);
  add("Seen", `${p.observation_count} times by ${p.device_count} ${p.device_count === 1 ? "car" : "cars"}`);
  add("Last seen", new Date(p.last_seen_at).toLocaleString());
  if (origin(p)) add("Data", origin(p));
  const more = make("div", "", "Loading report");
  box.replaceChildren(close, make("h2", "", label(p.hazard_class)), facts, more);
  box.hidden = false;
  box.focus({ preventScroll: true });
  try {
    const d = await api(`/v1/hazards/${encodeURIComponent(id)}`);
    if (selected !== id) return;
    const xyz = d.observations.find(o => o.position_vehicle_m)?.position_vehicle_m;
    if (xyz) add("From the car (X, Y, Z)", [xyz.x, xyz.y, xyz.z].map(v => v === null ? "not measured" : `${v.toFixed(2)} m`).join(", "));
    more.replaceChildren(make("h3", "", "Hermes report"));
    if (d.report) more.append(make("p", "", d.report.summary), make("p", "", `Suggested action: ${d.report.suggested_action}`));
    else more.append(make("p", "", "Not written yet. It usually takes less than a minute."));
  } catch (e) { more.textContent = "The report could not be loaded."; }
}

function closeDetail() {
  const id = selected;
  $("detail").hidden = true;
  selected = null;
  render();
  (opener?.isConnected ? opener : document.querySelector(`#list [data-id="${CSS.escape(id || "")}"]`) || $("severity")).focus();
}

// ---------- live from the car ----------

let ws = null, preview = null, retry = 1000, retryTimer = null, lastTelemetry = 0, carOld = true;
let car = null, follow = true, pictureUrl = null, alertTimer = null, sound = false, audio = null;
const recent = new Map();

function setFollow(on) {
  follow = on;
  $("follow").setAttribute("aria-pressed", String(on));
  $("follow").textContent = on ? "Following car" : "Follow car";
}

function open(path) {
  // Browsers cannot send a token header here, so it goes in the subprotocol, never in the address.
  return new WebSocket(new URL(path, streamUrl).href, ["bearer", token]);
}

function connectCar() {
  clearTimeout(retryTimer);
  for (const s of [ws, preview]) if (s) { s.onclose = s.onmessage = null; s.close(); }
  ws = preview = null;
  if (!streamUrl) { chip("car-link", false, "Car: address needed"); $("live-state").textContent = "Add the car's address under Connection."; return; }
  if (!token) return;
  try { ws = open("/v1/stream"); }
  catch (e) { chip("car-link", false, "Car: address not valid"); return; }
  ws.onopen = () => { retry = 1000; openPreview(); };
  ws.onmessage = e => { try { onMessage(JSON.parse(e.data)); } catch (err) { console.warn("Message ignored", err); } };
  ws.onclose = () => {
    lastTelemetry = 0;
    checkFresh();
    retryTimer = setTimeout(connectCar, retry);
    retry = Math.min(retry * 1.7, 10000);
  };
}

function openPreview() {
  preview = open("/v1/preview");
  preview.binaryType = "blob";
  preview.onmessage = e => {
    if (pictureUrl) URL.revokeObjectURL(pictureUrl);
    pictureUrl = URL.createObjectURL(e.data);
    $("camera").src = pictureUrl;
    $("camera").hidden = false;
  };
}

function onMessage(m) {
  if (m.type === "telemetry") onTelemetry(m.data);
  else if (m.type === "health") onHealth(m.data);
  else if (m.type === "hazard" && m.alert) onAlert(m.data, m.alert);
}

const metres = v => v === null ? "no reading" : `${v.toFixed(2)} m`;

function onTelemetry(d) {
  lastTelemetry = Date.now();
  checkFresh();
  $("mode").hidden = d.source === "live";
  $("mode").textContent = d.source === "mock" ? "Simulated car" : "Test data: calibration not measured";
  $("speed").firstElementChild.textContent = d.speed_mps === null ? "--" : Math.round(d.speed_mps * 3.6);
  const rows = [["Position", d.location ? `${d.location.lat.toFixed(5)}, ${d.location.lon.toFixed(5)}` : "no GPS position"],
    ["Position from", d.location ? (d.location.method === "gps" ? "GPS" : "dead reckoning") : "nothing"],
    ["Heading", d.heading_deg === null ? "not known" : `${Math.round(d.heading_deg)}°`],
    ["LiDAR far", metres(d.lidar_far_m)], ["LiDAR near", metres(d.lidar_near_m)],
    ["Bump sensor", d.imu_z_g === null ? "no reading" : `${d.imu_z_g.toFixed(2)} g`]];
  $("readings").replaceChildren(...rows.flatMap(([k, v]) => [make("dt", "", k), make("dd", "", v)]));
  if (map && d.location) {
    const at = [d.location.lon, d.location.lat];
    if (!car) {
      car = new maplibregl.Marker({ element: make("div", "car") }).setLngLat(at).addTo(map);
      $("follow").hidden = false;
      if (follow) map.jumpTo({ center: at, zoom: 16 });
    }
    car.setLngLat(at);
    if (follow) map.setCenter(at);
  }
}

function checkFresh() {
  const age = Date.now() - lastTelemetry, old = !lastTelemetry || age > STALE_MS;
  if (old !== carOld || old) {
    carOld = old;
    car?.getElement().classList.toggle("old", old);
    if (old) {
      if (streamUrl) chip("car-link", false, "Car: live disconnected");
      $("live-state").textContent = streamUrl ? "Live disconnected. Trying again. The map shows stored hazards." : $("live-state").textContent;
      $("speed").firstElementChild.textContent = "--";
      $("readings").replaceChildren();
      $("sensors").replaceChildren(make("li", "", "Not connected"));
      $("camera").hidden = true;
    } else {
      chip("car-link", true, "Car: live");
      $("live-state").textContent = "Straight from the car, without the internet.";
    }
  }
}

const SENSOR_NAMES = { lidar_far: "LiDAR far", lidar_near: "LiDAR near", imu: "Bump sensor", gps: "GPS", camera: "Camera" };
const SENSOR_STATES = { ok: "OK", degraded: "Weak", dead: "Not working", unknown: "Unknown" };
function onHealth(d) {
  $("sensors").replaceChildren(...Object.entries(d.sensors).map(([name, s]) => {
    const li = make("li", "", SENSOR_NAMES[name] || label(name)), state = make("span", s.status, SENSOR_STATES[s.status]);
    if (s.detail) li.title = s.detail;
    li.append(state);
    return li;
  }), ...(d.cache_backlog ? [make("li", "", `${d.cache_backlog} hazards waiting to upload`)] : []));
}

function onAlert(o, alert) {
  const box = $("alert"), ahead = o.position_vehicle_m ? `${Math.round(o.position_vehicle_m.x)} m ahead` : "ahead";
  recent.delete(o.observation_id);
  recent.set(o.observation_id, [label(o.hazard_class), alert.level, new Date()]);
  $("recent").replaceChildren(...[...recent.values()].reverse().slice(0, 6).map(([name, level, at]) => {
    const li = make("li", "", `${at.toLocaleTimeString()} ${name} `);
    li.append(make("span", `tag ${level}`, level));
    return li;
  }));
  if (recent.size > 30) recent.delete(recent.keys().next().value);
  if (alert.level !== "high" && alert.level !== "critical") return;
  box.className = alert.level;
  box.replaceChildren(make("strong", "", label(o.hazard_class)), make("span", "", `${ahead}, ${alert.level}`));
  box.hidden = false;
  clearTimeout(alertTimer);
  alertTimer = setTimeout(() => { box.hidden = true; }, 3500);
  if (sound) speak(`${label(o.hazard_class)} ahead`);
}

function speak(text) {
  audio.resume();
  const osc = audio.createOscillator(), gain = audio.createGain();
  gain.gain.value = 0.2;
  osc.frequency.value = 880;
  osc.connect(gain).connect(audio.destination);
  osc.start();
  osc.stop(audio.currentTime + 0.18);
  if (window.speechSynthesis) {
    speechSynthesis.cancel();           // the newest warning matters most
    speechSynthesis.speak(new SpeechSynthesisUtterance(text));
  }
}

// ---------- settings ----------

function openSettings(problem) {
  $("token").value = token;
  $("stream").value = streamUrl;
  $("settings-error").textContent = problem || "";
  if (!$("settings").open) $("settings").showModal();
}

function readAddress(text) {
  text = text.trim();
  if (!text) return "";
  if (!/^[a-z]+:\/\//i.test(text)) text = `ws://${text}`;
  const url = new URL(text);
  if (!["ws:", "wss:"].includes(url.protocol)) throw new Error("scheme");
  if (!url.port && url.protocol === "ws:") url.port = "8766";
  return url.origin === "null" ? `${url.protocol}//${url.host}` : url.origin;
}

$("save").onclick = e => {
  try { streamUrl = readAddress($("stream").value); }
  catch (err) {
    e.preventDefault();
    $("settings-error").textContent = "The car address should look like ws://192.168.1.50:8766";
    return;
  }
  token = $("token").value.trim();
  store.set("safemob-token", token);
  store.set("safemob-stream", streamUrl);
  lastAnswer = "";
  loadHazards();
  retry = 1000;
  connectCar();
};

async function main() {
  $("connection").onclick = () => openSettings("");
  $("follow").onclick = () => setFollow(!follow);
  $("sound").onclick = () => {            // browsers only allow sound after a tap
    sound = !sound;
    audio ||= new AudioContext();
    $("sound").setAttribute("aria-pressed", String(sound));
    $("sound").textContent = sound ? "Turn sound off" : "Turn sound on";
    if (sound) speak("Sound on");
  };
  for (const id of ["severity", "status", "type"]) $(id).onchange = render;
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("detail").hidden && !$("settings").open) closeDetail(); });
  try { config = await (await fetch("/app/config")).json(); } catch (e) { /* keep defaults */ }
  try {
    const r = await fetch("/app/local-session", { method: "POST", headers: { "X-SafeMob": "1" } });
    if (r.ok) token = (await r.json()).token;
  } catch (e) { /* another computer */ }
  streamUrl = config.stream_url || streamUrl;
  setInterval(checkFresh, 1000);
  connectCar();
  pollHazards();
  startMap();
}
main();
