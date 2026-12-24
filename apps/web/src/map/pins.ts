// Hazard pins. MapLibre groups them; the visible groups and pins become real buttons, so that they work with a
// keyboard and a screen reader. Only what is in view exists in the page, however many hazards there are.
import type * as GeoJSON from "geojson";
import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, Map as MapLibre } from "maplibre-gl";
import type { HazardFeature, Level } from "../contract";
import type { LiveHazard } from "../live/carLink";
import { LEVELS, type LonLat } from "./geo";
import { className, SIGN } from "./text";

const SOURCE = "hazards";
export const CLUSTER_MAX_ZOOM = 15;

interface Pin { marker: maplibregl.Marker; button: HTMLButtonElement; key: string }

export class HazardPins {
  private stored = new Map<string, Pin>();
  private live = new Map<string, Pin>();
  private hazards = new Map<string, HazardFeature>();
  private selected: string | null = null;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private data = "";

  constructor(private map: MapLibre, private onStored: (id: string) => void, private onLive: (id: string) => void) {
    map.on("render", this.later);
  }

  /** Again after every style change, because a new style starts without sources. */
  addTo(map: MapLibre): void {
    if (map.getSource(SOURCE)) return;
    map.addSource(SOURCE, {
      type: "geojson", data: this.collection(), cluster: true, clusterRadius: 44, clusterMaxZoom: CLUSTER_MAX_ZOOM,
      clusterProperties: { worst: ["max", ["get", "rank"]] },
    });
    // Tiles of a source are only loaded for a layer. The buttons are what is seen.
    map.addLayer({ id: SOURCE, type: "circle", source: SOURCE, paint: { "circle-radius": 1, "circle-opacity": 0 } });
  }

  setStored(hazards: HazardFeature[]): void {
    this.hazards = new Map(hazards.map(f => [f.id, f]));
    const collection = this.collection(), data = JSON.stringify(collection);
    if (data !== this.data) {
      this.data = data;
      this.map.getSource<GeoJSONSource>(SOURCE)?.setData(collection);
    }
    this.later();
  }

  setLive(hazards: LiveHazard[], selected: string | null): void {
    const wanted = new Set<string>();
    for (const { observation: o } of hazards) {
      const id = o.observation_id, at: LonLat = [o.location!.lon, o.location!.lat];
      wanted.add(id);
      this.put(this.live, id, at, `${o.severity.level} live`, o.severity.level, SIGN[o.severity.level],
        `Live: ${className(o.hazard_class)}, ${o.severity.level} severity`, () => this.onLive(id), id === selected);
    }
    this.removeOthers(this.live, wanted);
  }

  select(id: string | null): void {
    this.selected = id;
    for (const [key, { button }] of this.stored) button.setAttribute("aria-pressed", String(key === id));
  }

  /** Where the keyboard goes when a popup closes. */
  focus(id: string): void { (this.stored.get(id) ?? this.live.get(id))?.button.focus({ preventScroll: true }); }

  remove(): void {
    clearTimeout(this.timer);
    this.map.off("render", this.later);
    for (const pins of [this.stored, this.live]) this.removeOthers(pins, new Set());
  }

  private collection(): GeoJSON.FeatureCollection<GeoJSON.Point> {
    return {
      type: "FeatureCollection",
      features: [...this.hazards.values()].map(f => ({
        type: "Feature", geometry: f.geometry, properties: { id: f.id, rank: LEVELS.indexOf(f.properties.severity.level) },
      })),
    };
  }

  private later = (): void => { this.timer ??= setTimeout(() => { this.timer = undefined; this.draw(); }, 120); };

  private draw(): void {
    if (!this.map.getSource(SOURCE) || !this.map.isSourceLoaded(SOURCE)) return;
    const wanted = new Set<string>(), bounds = this.map.getBounds();
    for (const feature of this.map.querySourceFeatures(SOURCE)) {
      const at = (feature.geometry as GeoJSON.Point).coordinates as LonLat;
      if (!bounds.contains(at)) continue;
      const p = feature.properties;
      if (p.cluster) {
        const key = `group-${p.cluster_id}`, level = LEVELS[p.worst] ?? "low";
        if (wanted.has(key)) continue;
        wanted.add(key);
        this.put(this.stored, key, at, `${level} group`, level, `${p.point_count} ${SIGN[level]}`,
          `${p.point_count} hazards, worst ${level}. Zoom in`, () => this.open(p.cluster_id, at), false);
      } else {
        const hazard = this.hazards.get(p.id);
        if (!hazard || wanted.has(hazard.id)) continue;
        const { severity: { level }, hazard_class, status } = hazard.properties;
        wanted.add(hazard.id);
        this.put(this.stored, hazard.id, hazard.geometry.coordinates, `${level} ${status}`, level, SIGN[level],
          `${className(hazard_class)}, ${level} severity, ${status}`, () => this.onStored(hazard.id), hazard.id === this.selected);
      }
    }
    this.removeOthers(this.stored, wanted);
  }

  private async open(cluster: number, center: LonLat): Promise<void> {
    try {
      const zoom = await this.map.getSource<GeoJSONSource>(SOURCE)!.getClusterExpansionZoom(cluster);
      // The button disappears, so the keyboard continues on the map.
      this.map.getCanvas().focus({ preventScroll: true });
      this.map.easeTo({ center, zoom });
    } catch { /* the group changed in the meantime */ }
  }

  private put(pins: Map<string, Pin>, id: string, at: LonLat, look: string, level: Level, text: string, label: string, onClick: () => void, pressed: boolean): void {
    const key = `${look}|${text}|${label}`;
    let pin = pins.get(id);
    if (!pin) {
      const button = document.createElement("button");
      button.type = "button";
      pin = { button, key: "", marker: new maplibregl.Marker({ element: button }).setLngLat(at).addTo(this.map) };
      pins.set(id, pin);
    }
    const { button, marker } = pin;
    marker.setLngLat(at);
    button.onclick = event => { event.stopPropagation(); onClick(); };
    button.setAttribute("aria-pressed", String(pressed));
    if (pin.key === key) return;
    pin.key = key;
    button.classList.remove(...[...button.classList].filter(c => c.startsWith("sm-")));
    button.classList.add("sm-pin", ...look.split(" ").map(c => `sm-${c}`));
    button.textContent = text;
    button.setAttribute("aria-label", label);
    button.title = label;
    button.style.zIndex = String(LEVELS.indexOf(level) + (look.includes("live") ? 5 : 1));
  }

  private removeOthers(pins: Map<string, Pin>, wanted: Set<string>): void {
    for (const [id, pin] of pins) if (!wanted.has(id)) { pin.marker.remove(); pins.delete(id); }
  }
}
