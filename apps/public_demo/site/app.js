"use strict";
const $ = id => document.getElementById(id);
const label = name => name.replace(/^animal_(.+)$/, "$1 animal").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
const make = (tag, cls, text) => {
  const el = document.createElement(tag);
  if (cls) el.className = cls;
  if (text !== undefined) el.textContent = text;
  return el;
};
const getJson = async url => {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: ${r.status}`);
  return r.json();
};

let hazards = [], map = null, drive = null, timer = null, car = null, selected = null, opener = null;
const pins = new Map();

function startMap() {
  if (!window.maplibregl) { $("map-error").hidden = false; return; }
  try {
    map = new maplibregl.Map({ container: "map", style: "https://tiles.openfreemap.org/styles/positron",
      center: [77.2205, 28.622], zoom: 14, attributionControl: false });
    map.addControl(new maplibregl.AttributionControl({ compact: false }));
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
  } catch (e) { map = null; $("map-error").hidden = false; }
}

function visible() {
  const sev = $("severity").value, status = $("status").value, type = $("type").value;
  return hazards.filter(({ properties: p }) => (!sev || p.severity.level === sev) &&
    (!type || p.hazard_class === type) &&
    (!status || (status === "open" ? p.status !== "resolved" : p.status === status)));
}

function render() {
  const shown = visible();
  $("count").textContent = `${shown.length} of ${hazards.length} mock hazards, most severe first`;
  $("list").replaceChildren(...shown.map(f => {
    const p = f.properties, li = make("li"), b = make("button");
    b.type = "button";
    b.dataset.id = f.id;
    b.setAttribute("aria-current", String(f.id === selected));
    const text = make("span", "", label(p.hazard_class));
    text.append(make("small", "", `${p.place_name}, ${p.status}`));
    b.append(make("span", `rank ${p.severity.level}`, p.severity_rank), text,
      make("span", `tag ${p.severity.level}`, p.severity.level));
    b.onclick = () => show(f, b);
    li.append(b);
    return li;
  }));
  const ids = new Set(shown.map(f => f.id));
  for (const [id, pin] of pins) pin.getElement().hidden = !ids.has(id);
}

function addPins() {
  if (!map) return;
  // Most severe last, so it is drawn on top.
  for (const f of [...hazards].reverse()) {
    const p = f.properties;
    const el = make("button", `pin rank ${p.severity.level} ${p.status}`, p.severity_rank);
    el.type = "button";
    el.onclick = () => show(f, el);
    pins.set(f.id, new maplibregl.Marker({ element: el }).setLngLat(f.geometry.coordinates).addTo(map));
    el.setAttribute("aria-label", `Rank ${p.severity_rank}: ${label(p.hazard_class)}, ${p.severity.level}`);
  }
}

async function show(f, from) {
  const p = f.properties, box = $("detail"), [lon, lat] = f.geometry.coordinates;
  selected = f.id;
  render();
  opener = from.classList.contains("pin") ? from : null;
  if (map && !timer) map.easeTo({ center: [lon, lat], zoom: Math.max(map.getZoom(), 15) });
  const close = make("button", "close", "Close");
  close.type = "button";
  close.onclick = closeDetail;
  const facts = make("dl");
  for (const [k, v] of [["Severity", `${p.severity.level} (rank ${p.severity_rank})`],
    ["Reason", p.severity.reason], ["Status", p.status],
    ["Confidence", `${Math.round(p.confidence.fused * 100)}%`], ["Road", p.place_name],
    ["Coordinates", `${lat.toFixed(6)}, ${lon.toFixed(6)}`], ["Accuracy", `about ${p.accuracy_m} m`],
    ["Seen by", `${p.device_count} mock ${p.device_count === 1 ? "car" : "cars"}`],
    ["Last seen", new Date(p.last_seen_at).toLocaleString()]]) facts.append(make("dt", "", k), make("dd", "", v));
  const report = make("p", "", "Loading report");
  box.replaceChildren(close, make("h2", "", label(p.hazard_class)), facts, report);
  box.hidden = false;
  box.focus({ preventScroll: true });
  try {
    const { report: r } = await getJson(`api/v1/hazards/${f.id}.json`);
    report.textContent = `${r.summary} Suggested action: ${r.suggested_action}`;
  } catch (e) { report.textContent = "The report could not be loaded."; }
}

function closeDetail() {
  $("detail").hidden = true;
  const id = selected;
  selected = null;
  render();
  // The list was redrawn, so find the row again.
  (opener || document.querySelector(`#list [data-id="${id}"]`) || $("severity")).focus();
}

function beep() {
  try {
    const ctx = beep.ctx ||= new AudioContext(), osc = ctx.createOscillator(), gain = ctx.createGain();
    gain.gain.value = 0.15;
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.2);
  } catch (e) { /* the alert is still on screen */ }
}

function stopDrive() {
  clearInterval(timer);
  timer = null;
  car?.remove();
  car = null;
  $("alert").hidden = true;
  $("drive").textContent = "Simulate a drive";
}

function startDrive() {
  if (!$("detail").hidden) closeDetail();
  $("drive").textContent = "Stop drive";
  const { route, alerts, length_m: end } = drive, SPEEDUP = 4, TICK = 50;
  let at = 0, next = 0, seg = 0, hideAt = 0;
  if (map) {
    car = new maplibregl.Marker({ element: make("div", "car") }).setLngLat([route[0].lon, route[0].lat]).addTo(map);
    map.jumpTo({ center: [route[0].lon, route[0].lat], zoom: 16 });
  }
  timer = setInterval(() => {
    while (seg < route.length - 2 && route[seg + 1].at_m <= at) seg++;
    const a = route[seg], b = route[seg + 1], k = Math.min(1, (at - a.at_m) / Math.max(b.at_m - a.at_m, 0.1));
    const pos = [a.lon + (b.lon - a.lon) * k, a.lat + (b.lat - a.lat) * k];
    if (map) { car.setLngLat(pos); map.setCenter(pos); }
    if (next < alerts.length && alerts[next].at_m <= at) {
      const e = alerts[next++], box = $("alert");
      box.className = e.alert.level;
      const onMap = e.map_level ? `On the map: ${e.map_level}.` : "Moving hazard, live alert only. It is not stored on the map.";
      box.replaceChildren(make("strong", "", `${label(e.hazard_class)} ahead`),
        make("span", "", `Live alert: ${e.alert.level}. ${onMap} Car speed ${Math.round(a.speed_mps * 3.6)} km/h.`));
      box.hidden = false;
      hideAt = Date.now() + 3500;
      if (e.alert.level === "high" || e.alert.level === "critical") beep();
    }
    if (hideAt && Date.now() > hideAt) { $("alert").hidden = true; hideAt = 0; }
    at += a.speed_mps * SPEEDUP * TICK / 1000;
    if (at >= end) stopDrive();
  }, TICK);
}

async function main() {
  $("example").textContent = `fetch("${new URL("api/v1/hazards.geojson", location.href)}")\n  .then(r => r.json())\n  .then(d => console.log(d.features))`;
  for (const id of ["severity", "status", "type"]) $(id).onchange = render;
  $("drive").onclick = () => timer ? stopDrive() : startDrive();
  document.addEventListener("keydown", e => { if (e.key === "Escape" && !$("detail").hidden) closeDetail(); });
  startMap();
  try { hazards = (await getJson("api/v1/hazards.geojson")).features; }
  catch (e) { $("count").textContent = "The hazards could not be loaded. Reload the page to try again."; return; }
  for (const c of [...new Set(hazards.map(f => f.properties.hazard_class))].sort()) $("type").append(new Option(label(c), c));
  addPins();
  render();
  getJson("api/v1/severity-ranking.json").then(d => $("ranking").replaceChildren(...d.classes.map(c => {
    const li = make("li", "", `${label(c.hazard_class)} `);
    li.append(make("span", `tag ${c.usual_level}`, c.usual_level));
    return li;
  }))).catch(() => { $("ranking").textContent = "The ranking could not be loaded."; });
  getJson("api/v1/drive.json").then(d => { drive = d; $("drive").disabled = false; }).catch(() => {});
}
main();
