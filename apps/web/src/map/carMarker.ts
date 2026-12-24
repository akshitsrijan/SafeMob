// The live car: marker, accuracy circle and trail.
import type * as GeoJSON from "geojson";
import * as maplibregl from "maplibre-gl";
import type { GeoJSONSource, Map as MapLibre } from "maplibre-gl";
import type { Telemetry } from "../contract";
import { extendTrail, Glide, metresToPixels, type LonLat } from "./geo";

const TRAIL = "car-trail", STORED = "stored-trail";
const reducedMotion = () => matchMedia("(prefers-reduced-motion: reduce)").matches;
const lines = (coordinates: LonLat[][]): GeoJSON.Feature => ({
  type: "Feature", properties: {}, geometry: { type: "MultiLineString", coordinates: coordinates.filter(l => l.length > 1) },
});

export class CarMarker {
  following = true;
  private glide = new Glide();
  private trail: LonLat[][] = [];
  private stored: LonLat[][] = [];
  private accuracyM = 0;
  private frame = 0;
  private shown = false;
  private element = document.createElement("div");
  private circle = document.createElement("div");
  private marker: maplibregl.Marker;
  private circleMarker: maplibregl.Marker;

  constructor(private map: MapLibre) {
    this.element.className = "sm-car";
    this.circle.className = "sm-accuracy";
    this.circle.setAttribute("aria-hidden", "true");
    this.circleMarker = new maplibregl.Marker({ element: this.circle, subpixelPositioning: true });
    this.marker = new maplibregl.Marker({ element: this.element, rotationAlignment: "map", subpixelPositioning: true });
    map.on("zoom", this.sizeCircle);
  }

  addTo(map: MapLibre): void {
    const add = (id: string, data: LonLat[][], width: number, opacity: number) => {
      if (map.getSource(id)) return;
      map.addSource(id, { type: "geojson", data: lines(data) });
      map.addLayer({
        id, type: "line", source: id, layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#1677c5", "line-width": width, "line-opacity": opacity },
      });
    };
    add(STORED, this.stored, 3, 0.35);
    add(TRAIL, this.trail, 5, 0.75);
  }

  setStoredTrail(trail: LonLat[][]): void {
    this.stored = trail;
    this.map.getSource<GeoJSONSource>(STORED)?.setData(lines(trail));
  }

  update(t: Telemetry): void {
    if (!t.location) return this.hide();
    const at: LonLat = [t.location.lon, t.location.lat], now = performance.now();
    const jumped = this.glide.moveTo({ at, heading: t.heading_deg }, now, reducedMotion());
    this.accuracyM = t.location.accuracy_m;
    const trail = extendTrail(this.trail, at, jumped);
    if (trail !== this.trail) {
      this.trail = trail;
      this.map.getSource<GeoJSONSource>(TRAIL)?.setData(lines(trail));
    }
    const estimated = t.location.method === "dead_reckoning";
    this.element.classList.toggle("sm-test", t.source !== "live");
    this.element.classList.toggle("sm-no-heading", t.heading_deg === null);
    this.element.title = `${t.source === "mock" ? "Simulated car" : "Car"} ${t.device_id}, live${estimated ? ", position estimated without GPS" : ""}`;
    this.element.setAttribute("role", "img");
    this.element.setAttribute("aria-label", this.element.title);
    this.draw();
    if (!this.shown) {
      this.circleMarker.addTo(this.map);
      this.marker.addTo(this.map);
      this.shown = true;
      if (this.following) this.map.jumpTo({ center: at, zoom: Math.max(this.map.getZoom(), 16) });
    }
  }

  /** Not live, or without a position. The trail stays, because it is where the car has been. */
  hide(): void {
    cancelAnimationFrame(this.frame);
    this.frame = 0;
    this.glide.clear();
    this.marker.remove();
    this.circleMarker.remove();
    this.shown = false;
  }

  follow(on: boolean): void {
    this.following = on;
    const pose = this.glide.at(performance.now());
    if (on && pose) this.map.jumpTo({ center: pose.at, zoom: Math.max(this.map.getZoom(), 15) });
  }

  remove(): void {
    this.hide();
    this.map.off("zoom", this.sizeCircle);
  }

  private draw = (): void => {
    cancelAnimationFrame(this.frame);
    const now = performance.now(), pose = this.glide.at(now);
    if (!pose) return;
    this.marker.setLngLat(pose.at).setRotation(pose.heading ?? 0);
    this.circleMarker.setLngLat(pose.at);
    this.sizeCircle();
    // Setting the centre would cut off a zoom that is still running.
    if (this.following && this.shown && !this.map.isMoving()) this.map.setCenter(pose.at);
    this.frame = this.glide.done(now) ? 0 : requestAnimationFrame(this.draw);
  };

  private sizeCircle = (): void => {
    const lat = this.glide.at(performance.now())?.at[1];
    if (lat === undefined) return;
    this.circle.style.width = this.circle.style.height = `${2 * metresToPixels(this.accuracyM, lat, this.map.getZoom())}px`;
  };
}
