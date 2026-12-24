// The car uploads only hazards, so stored data is quiet between them.
import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { DeviceSummary, HazardFeature, HazardObservation } from "../contract";
import { waitingForStorage } from "../lib/waiting";
import { Devices } from "../screens/Devices";

afterEach(cleanup);
const NOW = Date.parse("2026-12-23T12:00:00Z");
const observation = (more: Partial<HazardObservation> = {}) => ({
  observation_id: "o", hazard_class: "pothole", kind: "static", detected_at: "2026-12-23T12:00:00Z",
  location: { lat: 28.622, lon: 77.2205, accuracy_m: 4, method: "gps" }, ...more,
} as HazardObservation);
const stored = (last_seen_at: string) => ({
  type: "Feature", id: "h", geometry: { type: "Point", coordinates: [77.2205, 28.622] },
  properties: { hazard_class: "pothole", status: "confirmed", accuracy_m: 4, last_seen_at },
} as HazardFeature);

describe("waiting for a live hazard to be stored", () => {
  const live = [{ observation: observation(), at: NOW }];
  it("waits until the stored hazard includes this sighting", () => {
    expect(waitingForStorage(live, [], NOW + 1000)).toBe(true);
    expect(waitingForStorage(live, [stored("2026-12-20T12:00:00Z")], NOW + 1000)).toBe(true);
    expect(waitingForStorage(live, [stored("2026-12-23T11:59:58Z")], NOW + 1000)).toBe(false);
  });
  it("gives up after a while, and never waits for what is not stored", () => {
    expect(waitingForStorage(live, [], NOW + 61_000)).toBe(false);
    expect(waitingForStorage([{ observation: observation({ kind: "dynamic" }), at: NOW }], [], NOW)).toBe(false);
    expect(waitingForStorage([{ observation: observation({ location: null }), at: NOW }], [], NOW)).toBe(false);
  });
});

describe("devices", () => {
  it("does not call a quiet car offline or faulty", () => {
    const quiet: DeviceSummary = { device_id: "car-01", online: false, last_seen_at: "2026-12-20T12:00:00Z", reported_at: null,
      cache_backlog: null, sensors: null, last_position: null, model: null };
    const { container } = render(<Devices polled={{ data: { devices: [quiet] }, error: null, changing: false, updatedAt: NOW, reload: vi.fn() }} />);
    expect(container.textContent).toContain("Last upload");
    expect(container.textContent).toContain("Last stored positionnone");
    expect(container.textContent).not.toMatch(/offline|online|not working|dead/i);
  });
});
