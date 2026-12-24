import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import * as maplibregl from "maplibre-gl";
import workerUrl from "maplibre-gl/dist/maplibre-gl-worker.mjs?worker&url";
import "maplibre-gl/dist/maplibre-gl.css";
import { api } from "../api";
import type { DeviceSummary, HazardFeature, TrackPoint } from "../contract";
import { useCar, useLiveHazards } from "../live/useCar";
import { CarMarker } from "./carMarker";
import { lastKnown, livePins, storedMatch, storedTrail, type LonLat } from "./geo";
import { LivePopup, StoredPopup } from "./HazardPopup";
import { CLUSTER_MAX_ZOOM, HazardPins } from "./pins";
import { time } from "./text";
import "./map.css";

maplibregl.setWorkerUrl(workerUrl);

export interface LiveMapProps {
  hazards: HazardFeature[];
  /** Every stored hazard, also those that filters hide. Without it a hidden one would come back as a live pin. */
  allHazards?: HazardFeature[];
  selectedId: string | null;
  onSelect(id: string | null): void;
  styleUrl: string;
  devices: DeviceSummary[];
  token: string;
}

const START: LonLat = [77.2205, 28.622];
const STYLE_WAIT_MS = 15_000;
const EMPTY_STYLE: maplibregl.StyleSpecification = {
  version: 8, sources: {}, layers: [{ id: "background", type: "background", paint: { "background-color": "#e8ecee" } }],
};

interface Parts { map: maplibregl.Map; car: CarMarker; pins: HazardPins }
type Trouble = "webgl" | "style" | "tiles" | null;

export default function LiveMap({ hazards, allHazards = hazards, selectedId, onSelect, styleUrl, devices, token }: LiveMapProps) {
  const { connection, telemetry } = useCar();
  const live = useLiveHazards();
  const box = useRef<HTMLDivElement>(null);
  const [parts, setParts] = useState<Parts | null>(null);
  const [trouble, setTrouble] = useState<Trouble>(null);
  const [attempt, setAttempt] = useState(0);
  const [follow, setFollow] = useState(true);
  const [liveId, setLiveId] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const view = useRef<{ center: LonLat; zoom: number } | null>(null);     // kept when the style changes
  const select = useRef(onSelect);
  useEffect(() => { select.current = onSelect; });

  // ----- the map itself -----
  useEffect(() => {
    let map: maplibregl.Map;
    try {
      map = new maplibregl.Map({
        container: box.current!, style: styleUrl, center: view.current?.center ?? START, zoom: view.current?.zoom ?? 12,
        attributionControl: false, dragRotate: false, pitchWithRotate: false, maxPitch: 0,
      });
    } catch {
      setTrouble("webgl");
      return;
    }
    setTrouble(null);
    map.touchZoomRotate.disableRotation();
    map.keyboard.disableRotation();
    map.addControl(new maplibregl.AttributionControl({ compact: false }));
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), "top-right");
    const car = new CarMarker(map);
    const pins = new HazardPins(map, id => { setLiveId(null); select.current(id); }, id => { select.current(null); setLiveId(id); });

    let styled = false, failed = false;
    const noStyle = () => {
      if (styled || failed) return;
      failed = true;
      setTrouble("style");
      map.setStyle(EMPTY_STYLE);        // car and hazards still work without a background
    };
    const wait = setTimeout(noStyle, STYLE_WAIT_MS);
    map.on("style.load", () => {
      styled = true;
      clearTimeout(wait);
      car.addTo(map);
      pins.addTo(map);
    });
    map.on("error", event => {
      if (!styled) noStyle();
      else if (!failed && "sourceId" in event) setTrouble(t => t ?? "tiles");
    });
    map.on("sourcedata", event => { if (event.tile && event.source.type === "vector") setTrouble(t => (t === "tiles" ? null : t)); });
    map.on("dragstart", () => setFollow(false));
    map.on("moveend", () => { const c = map.getCenter(); view.current = { center: [c.lng, c.lat], zoom: map.getZoom() }; });
    map.getCanvas().addEventListener("keydown", event => { if (event.key.startsWith("Arrow")) setFollow(false); });
    setParts({ map, car, pins });
    return () => {
      clearTimeout(wait);
      setParts(null);
      car.remove();
      pins.remove();
      map.remove();
    };
  }, [styleUrl, attempt]);

  // ----- the car -----
  const isLive = connection === "live";
  useEffect(() => { if (parts) { if (isLive && telemetry) parts.car.update(telemetry); else parts.car.hide(); } }, [parts, isLive, telemetry]);
  useEffect(() => { parts?.car.follow(follow); }, [parts, follow]);

  const parked = useMemo(() => lastKnown(devices, telemetry, connection), [devices, telemetry, connection]);
  const parkedKey = JSON.stringify(parked);
  useEffect(() => {
    if (!parts) return;
    const markers = (JSON.parse(parkedKey) as typeof parked).map(({ device_id, at, time: t, test }) => {
      const element = document.createElement("div"), label = document.createElement("span");
      element.className = "sm-parked";
      label.textContent = `${device_id}${test ? " (test data)" : ""}: last known, ${time(t)}`;
      element.append(label);
      return new maplibregl.Marker({ element }).setLngLat(at).addTo(parts.map);
    });
    return () => markers.forEach(m => m.remove());
  }, [parts, parkedKey]);

  // The way so far, from the server. Without it (offline, older backend) there is only the live trail.
  const trailDevice = telemetry?.device_id ?? parked[0]?.device_id ?? null;
  const trailTime = isLive ? "live" : parked.find(d => d.device_id === trailDevice)?.time;
  useEffect(() => {
    if (!parts || !trailDevice || !token) return;
    const stop = new AbortController();
    api<{ points: TrackPoint[] }>(`/v1/devices/${encodeURIComponent(trailDevice)}/track?limit=1000`, token, stop.signal)
      .then(answer => { if (!stop.signal.aborted) parts.car.setStoredTrail(storedTrail(answer.points)); }, () => {});
    return () => stop.abort();
  }, [parts, trailDevice, trailTime, token]);

  // ----- hazards -----
  useEffect(() => { parts?.pins.setStored(hazards); }, [parts, hazards]);
  const shownLive = useMemo(() => livePins(live, allHazards, now), [live, allHazards, now]);
  useEffect(() => { parts?.pins.setLive(shownLive, liveId); }, [parts, shownLive, liveId]);
  const moving = shownLive.some(h => h.observation.kind === "dynamic");
  useEffect(() => { setNow(Date.now()); }, [live]);
  useEffect(() => {
    if (!moving) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [moving]);

  // A selected live hazard that has been stored meanwhile stays selected, under its new id.
  useEffect(() => {
    if (!liveId || shownLive.some(h => h.observation.observation_id === liveId)) return;
    const gone = live.find(h => h.observation.observation_id === liveId);
    const stored = gone && gone.observation.kind === "static" ? storedMatch(gone.observation, allHazards) : null;
    setLiveId(null);
    if (stored) select.current(stored.id);
  }, [liveId, shownLive, live, allHazards]);

  // Once, when nothing else has decided where to look.
  const placed = useRef(false);
  useEffect(() => {
    if (!parts || placed.current) return;
    if (isLive && telemetry?.location) { placed.current = true; return; }
    const points = [...hazards.map(f => f.geometry.coordinates), ...parked.map(d => d.at)];
    if (!points.length) return;
    placed.current = true;
    const bounds = new maplibregl.LngLatBounds();
    points.forEach(p => bounds.extend(p));
    parts.map.fitBounds(bounds, { padding: 60, maxZoom: 16, animate: false });
  }, [parts, hazards, parked, isLive, telemetry]);

  // ----- selection -----
  const storedHazard = selectedId ? hazards.find(f => f.id === selectedId) ?? null : null;
  const liveHazard = !storedHazard && liveId ? shownLive.find(h => h.observation.observation_id === liveId)?.observation ?? null : null;
  const popupId = storedHazard?.id ?? liveHazard?.observation_id ?? null;
  const [lon, lat] = storedHazard?.geometry.coordinates ?? (liveHazard ? [liveHazard.location!.lon, liveHazard.location!.lat] : [0, 0]);
  const [popupBox] = useState(() => document.createElement("div"));
  const popup = useRef<maplibregl.Popup | null>(null);

  useEffect(() => { parts?.pins.select(selectedId); }, [parts, selectedId]);
  useEffect(() => {
    if (!parts || !popupId) return;
    const { pins } = parts;
    setFollow(false);
    const shown = popup.current = new maplibregl.Popup({ maxWidth: "320px", anchor: "bottom", offset: 18, focusAfterOpen: false }).setDOMContent(popupBox);
    let ours = false;           // removed by this effect, not closed by the user
    shown.on("close", () => {
      if (ours) return;
      setLiveId(null);
      select.current(null);
      pins.focus(popupId);
    });
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") shown.remove(); };
    document.addEventListener("keydown", escape);
    return () => {
      ours = true;
      document.removeEventListener("keydown", escape);
      shown.remove();
      popup.current = null;
    };
  }, [parts, popupId, popupBox]);
  useEffect(() => {
    if (!parts || !popupId || !popup.current) return;
    popup.current.setLngLat([lon, lat]);
    if (!popup.current.isOpen()) popup.current.addTo(parts.map);
    // Above this zoom nothing is grouped, so the pin itself is visible. It goes below the middle, to leave room for the popup.
    parts.map.easeTo({ center: [lon, lat], offset: [0, parts.map.getContainer().clientHeight * 0.3], zoom: Math.max(parts.map.getZoom(), CLUSTER_MAX_ZOOM + 1) });
  }, [parts, popupId, lon, lat]);

  const noFix = isLive && telemetry !== null && !telemetry.location;
  return <div className="sm-map">
    <div ref={box} className="sm-map-canvas" role="region" aria-label="Map of road hazards" />
    {trouble === "webgl" && <p className="sm-map-error" role="alert">This browser cannot show the map, because WebGL is not available. Turn on hardware acceleration or try another browser. The hazard list still works.</p>}
    <div className="sm-map-top">
      {isLive && !noFix && <button type="button" className="sm-follow" aria-pressed={follow} onClick={() => setFollow(f => !f)}>{follow ? "Following car" : "Follow car"}</button>}
      {isLive && telemetry?.source === "mock" && <p className="sm-note">Simulated car</p>}
      {noFix && <p className="sm-note" role="status">The car is live but has no GPS position.</p>}
      {connection === "stale" && <p className="sm-note" role="status">Live connection lost. The map shows the last known position.</p>}
      {trouble === "style" && <p className="sm-note" role="status">The background map could not be loaded. Positions are still correct. <button type="button" onClick={() => setAttempt(n => n + 1)}>Try again</button></p>}
      {trouble === "tiles" && <p className="sm-note" role="status">Parts of the background map could not be loaded.</p>}
    </div>
    {popupId && createPortal(storedHazard ? <StoredPopup key={popupId} hazard={storedHazard} token={token} /> : <LivePopup observation={liveHazard!} />, popupBox)}
  </div>;
}
