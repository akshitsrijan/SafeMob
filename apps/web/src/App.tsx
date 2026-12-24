import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type MouseEvent } from "react";
import { AlertBanner, useUrgentAlert } from "./components/Alerts";
import { ErrorBoundary } from "./components/bits";
import { CarPanel, carMark } from "./components/CarPanel";
import { DrivingMode } from "./components/DrivingMode";
import { HazardDetail } from "./components/HazardDetail";
import { HazardList } from "./components/HazardList";
import { MAP_STYLES, Settings, type Preferences, type Theme } from "./components/Settings";
import type { DeviceSummary, HazardCollection, HazardFeature } from "./contract";
import { filterHazards, NO_FILTERS, rankHazards } from "./lib/hazards";
import { go, href, useRoute, type Screen } from "./lib/router";
import { createSpeaker, type Speaker } from "./lib/speaker";
import { store } from "./lib/store";
import { useNow } from "./lib/useNow";
import { usePolled } from "./lib/usePolled";
import { WAIT_MS, waitingForStorage } from "./lib/waiting";
import { CarProvider, useCar, useLiveHazards } from "./live/useCar";
import { Dashboard } from "./screens/Dashboard";
import { Devices } from "./screens/Devices";
import { Performance } from "./screens/Performance";
import { Reports } from "./screens/Reports";
import type { Period } from "./screens/window";

const LiveMap = lazy(() => import("./map/LiveMap"));
const DEFAULT_STYLE = "https://tiles.openfreemap.org/styles/positron";
const SCREENS: [Screen, string][] = [["map", "Live map"], ["dashboard", "Dashboard"], ["performance", "Model"], ["reports", "Reports"], ["devices", "Devices"]];
const NO_FEATURES: HazardFeature[] = [];
const NO_DEVICES: DeviceSummary[] = [];

interface Boot { token: string; streamUrl: string; order: string[] }

async function boot(): Promise<Boot> {
  const result: Boot = { token: store.get("token"), streamUrl: store.get("stream"), order: [] };
  await Promise.all([
    fetch("/app/config", { signal: AbortSignal.timeout(10_000) }).then(async r => {
      if (!r.ok) return;
      const config = await r.json() as { stream_url?: string; severity_order?: string[] };
      result.streamUrl = config.stream_url || result.streamUrl;
      result.order = Array.isArray(config.severity_order) ? config.severity_order : [];
    }).catch(() => {}),
    // Only the computer that runs SafeMob gets its access code this way. It is not saved.
    fetch("/app/local-session", { method: "POST", headers: { "X-SafeMob": "1" }, signal: AbortSignal.timeout(10_000) }).then(async r => {
      if (r.ok) result.token = (await r.json() as { token: string }).token;
    }).catch(() => {}),
  ]);
  return result;
}

const readTheme = (): Theme => { const t = store.get("theme"); return t === "light" || t === "dark" ? t : "system"; };
const readMapStyle = () => { const s = store.get("map-style"); return MAP_STYLES.some(([url]) => url === s) ? s : ""; };

export function App() {
  const [start, setStart] = useState<Boot | null>(null);
  const [prefs, setPrefs] = useState<Preferences>(() => ({ token: "", streamUrl: "", theme: readTheme(), mapStyle: readMapStyle() }));
  useEffect(() => {
    let wanted = true;
    void boot().then(b => { if (wanted) { setPrefs(p => ({ ...p, token: b.token, streamUrl: b.streamUrl })); setStart(b); } });
    return () => { wanted = false; };
  }, []);
  useLayoutEffect(() => {
    if (prefs.theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = prefs.theme;
  }, [prefs.theme]);
  const save = (p: Preferences) => {
    store.set("token", p.token);
    store.set("stream", p.streamUrl);
    store.set("theme", p.theme);
    store.set("map-style", p.mapStyle);
    setPrefs(p);
  };
  if (!start) return <p className="muted pad" role="status">Starting SafeMob</p>;
  return (
    <CarProvider streamUrl={prefs.streamUrl} token={prefs.token}>
      <Main prefs={prefs} save={save} order={start.order} />
    </CarProvider>
  );
}

function Main({ prefs, save, order }: { prefs: Preferences; save(p: Preferences): void; order: string[] }) {
  const { token, streamUrl } = prefs;
  const route = useRoute(), car = useCar();
  const [settings, setSettings] = useState<string | null>(token ? null : "");     // the text is the problem to show
  const [filters, setFilters] = useState(NO_FILTERS);
  const [panel, setPanel] = useState<"hazards" | "car">("hazards");
  const [period, setPeriod] = useState<Period>({ hours: 24, includeTest: false });
  const [speaker, setSpeaker] = useState<Speaker | null>(null);
  const [driving, setDriving] = useState(false);
  const minute = useNow(60_000);
  const alert = useUrgentAlert(speaker);

  // A new interval also asks at once, so a live hazard refreshes the stored ones, quickly until it is among them.
  const [hurry, setHurry] = useState(false);
  const hazards = usePolled<HazardCollection>(token ? "/v1/hazards?limit=1000" : null, token, hurry ? 1500 : 4000);
  const liveHazards = useLiveHazards(), storedNow = hazards.data?.features;
  useEffect(() => {
    const check = () => setHurry(waitingForStorage(liveHazards, storedNow ?? NO_FEATURES, Date.now()));
    check();
    const timer = setTimeout(check, WAIT_MS + 100);
    return () => clearTimeout(timer);
  }, [liveHazards, storedNow]);
  const devices = usePolled<{ devices: DeviceSummary[] }>(token ? "/v1/devices" : null, token, 10_000);
  const mapConfig = usePolled<{ style_url: string }>(token ? "/v1/maps/config" : null, token, 600_000);

  const refused = Boolean(hazards.error?.auth), asked = useRef("");
  useEffect(() => {         // ask once for each refused code, so that "Cancel" stays cancelled
    if (!refused || asked.current === token) return;
    asked.current = token;
    setSettings("That access code was not accepted.");
  }, [refused, token]);

  const all = useMemo(() => rankHazards(hazards.data?.features ?? [], order), [hazards.data, order]);
  const shown = useMemo(() => filterHazards(all, filters, Math.max(minute, Date.now())), [all, filters, minute]);
  const selectedId = route.screen === "map" ? route.id : null;
  const selected = selectedId ? all.find(h => h.feature.id === selectedId) ?? null : null;
  // A hazard opened from a report is on the map even when the filters hide it.
  const onMap = useMemo(() => {
    const list = shown.map(h => h.feature);
    if (selected && !list.includes(selected.feature)) list.push(selected.feature);
    return list.length ? list : NO_FEATURES;
  }, [shown, selected]);

  const stored = useMemo(() => all.map(h => h.feature), [all]);

  const select = useCallback((id: string | null) => {
    if (id) setPanel("hazards");
    go("map", id);
  }, []);
  const closeDetail = () => {
    const id = selectedId;
    select(null);
    requestAnimationFrame(() => {
      const item = id && document.querySelector<HTMLElement>(`.list [data-id="${CSS.escape(id)}"]`);
      (item || document.querySelector<HTMLElement>("#hazards input"))?.focus();
    });
  };

  const title = SCREENS.find(([s]) => s === route.screen)![1];
  useEffect(() => { document.title = `${title} - SafeMob`; }, [title]);

  const turnSound = (on: boolean) => {        // runs inside a tap, as browsers require
    if (on === Boolean(speaker)) return;
    speaker?.close();
    const next = on ? createSpeaker() : null;
    next?.say("Sound on");
    setSpeaker(next);
  };
  const startDriving = () => {
    turnSound(true);
    setDriving(true);
    void document.documentElement.requestFullscreen?.().catch(() => {});
  };
  const endDriving = () => {
    setDriving(false);
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => {});
  };

  // The map keeps running in the background once it was opened, so coming back is instant.
  const mapOpened = useRef(false);
  if (route.screen === "map") mapOpened.current = true;
  const styleKnown = Boolean(mapConfig.data || mapConfig.error);
  const styleUrl = prefs.mapStyle || mapConfig.data?.style_url || DEFAULT_STYLE;

  const live = car.connection === "live";
  const carText = live ? "Car: live" : !streamUrl ? "Car: address needed" : !token ? "Car: access code needed"
    : car.connection === "off" ? "Car: address not valid" : car.connection === "connecting" ? "Car: connecting" : "Car: live disconnected";
  const dataOk = Boolean(hazards.data) && !hazards.error;
  const dataText = !token || refused ? "Map data: access code needed" : dataOk ? "Map data: connected" : hazards.error ? "Map data: disconnected" : "Map data: loading";
  const mark = live ? carMark(car.telemetry?.source) : "";
  const follow = (e: MouseEvent, screen: Screen) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    go(screen);
  };

  return (
    <div className="app">
      <header>
        <p className="brand">SafeMob</p>
        <nav aria-label="Screens" className="tabs">{SCREENS.map(([screen, name]) => (
          <a key={screen} href={href(screen)} aria-current={route.screen === screen ? "page" : undefined} onClick={e => follow(e, screen)}>{name}</a>))}</nav>
        <div className="status">
          {mark && <span className="chip warn">{mark}</span>}
          <span className={`chip ${live ? "on" : "off"}`} role="status">{carText}</span>
          <span className={`chip ${dataOk ? "on" : "off"}`} role="status">{dataText}</span>
        </div>
        <div className="actions">
          <button type="button" aria-pressed={Boolean(speaker)} onClick={() => turnSound(!speaker)}>Sound {speaker ? "on" : "off"}</button>
          <button type="button" onClick={startDriving}>Driving mode</button>
          <button type="button" onClick={() => setSettings("")}>Settings</button>
        </div>
      </header>
      {!driving && <AlertBanner alert={alert} />}
      {mapOpened.current && (
        <main className={`live show-${panel}`} hidden={route.screen !== "map"}>
          <h1 className="sr">Live map</h1>
          <section className="map-area" aria-label="Map">
            {token && !styleKnown ? <p className="muted pad">Loading the map</p> : (
              <ErrorBoundary fallback={<p className="muted pad">The map could not load. The hazard list and live alerts still work.</p>}>
                <Suspense fallback={<p className="muted pad">Loading the map</p>}>
                  <LiveMap hazards={onMap} allHazards={stored} selectedId={selectedId} onSelect={select} styleUrl={styleUrl} devices={devices.data?.devices ?? NO_DEVICES} token={token} />
                </Suspense>
              </ErrorBoundary>)}
          </section>
          <div className="switch" role="group" aria-label="Show">
            <button type="button" aria-pressed={panel === "hazards"} onClick={() => setPanel("hazards")}>Hazards</button>
            <button type="button" aria-pressed={panel === "car"} onClick={() => setPanel("car")}>Car</button>
          </div>
          <section id="hazards" className="hazards" aria-label="Hazards">
            {hazards.error && hazards.data && <p className="notice pad" role="status">Not up to date: {hazards.error.message}.</p>}
            {hazards.error && !hazards.data && !refused && <p className="notice pad" role="status">Hazards could not be loaded: {hazards.error.message}. Trying again by itself.</p>}
            <div className="list-box" hidden={Boolean(selectedId)}>
              <HazardList all={all} shown={shown} filters={filters} setFilters={setFilters} selectedId={selectedId} onSelect={select}
                loaded={Boolean(hazards.data)} truncated={Boolean(hazards.data?.truncated)} />
            </div>
            {selectedId && token && <HazardDetail key={selectedId} id={selectedId} listed={selected?.feature ?? null} rank={selected?.rank ?? null} token={token} onClose={closeDetail} />}
          </section>
          <section className="car" aria-label="Live from the car"><CarPanel hasAddress={Boolean(streamUrl)} openSettings={() => setSettings("")} /></section>
        </main>)}
      {route.screen !== "map" && <main className="screen">
        {!token ? <div className="empty"><h2>Access code needed</h2><p><button type="button" onClick={() => setSettings("")}>Open Settings</button></p></div>
          : <ErrorBoundary key={route.screen} fallback={<div className="empty"><h2>This screen could not be shown</h2><p>The server sent something unexpected. The other screens still work.</p></div>}>
            {route.screen === "dashboard" && <Dashboard token={token} period={period} setPeriod={setPeriod} />}
            {route.screen === "performance" && <Performance token={token} period={period} setPeriod={setPeriod} devices={devices.data?.devices ?? NO_DEVICES} />}
            {route.screen === "reports" && <Reports token={token} id={route.id} />}
            {route.screen === "devices" && <Devices polled={devices} />}
          </ErrorBoundary>}
      </main>}
      {settings !== null && <Settings now={prefs} problem={settings} onClose={() => setSettings(null)} onSave={p => { asked.current = ""; save(p); setSettings(null); }} />}
      {driving && <DrivingMode alert={alert} sound={Boolean(speaker)} onExit={endDriving} />}
    </div>
  );
}
