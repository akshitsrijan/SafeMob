import { useEffect, useRef, useState } from "react";
import { useCar } from "../live/useCar";
import { nextAlert, type CarAlert } from "../lib/alerts";
import { label } from "../lib/hazards";
import type { Speaker } from "../lib/speaker";

export function ahead(a: CarAlert): string {
  const x = a.observation.position_vehicle_m?.x;
  return typeof x === "number" ? `${Math.round(x)} m ahead` : "ahead";
}

const SHOW_MS = 3500;

/** The one alert to show now. It is spoken once and disappears by itself. */
export function useUrgentAlert(speaker: Speaker | null): CarAlert | null {
  const { alerts, connection } = useCar();
  const [shown, setShown] = useState<CarAlert | null>(null);
  const announced = useRef(new Map<string, number>());
  const speak = useRef(speaker);
  speak.current = speaker;
  useEffect(() => {
    const next = nextAlert(alerts, announced.current, Date.now());
    if (!next) return;
    setShown(next);
    speak.current?.say(`${label(next.observation.hazard_class)} ahead`);
  }, [alerts]);
  useEffect(() => {
    if (!shown) return;
    const timer = setTimeout(() => setShown(null), SHOW_MS);
    return () => clearTimeout(timer);
  }, [shown]);
  return connection === "live" ? shown : null;
}

export function AlertBanner({ alert }: { alert: CarAlert | null }) {
  // The region is always there, so screen readers notice what is put in it.
  return (
    <div role="alert" className="alert-region">
      {alert && <div className={`alert ${alert.alert.level}`}>
        <strong>{label(alert.observation.hazard_class)}</strong>
        <span>{ahead(alert)}, {alert.alert.level}{alert.observation.source === "mock" && " (simulated)"}</span>
      </div>}
    </div>
  );
}
