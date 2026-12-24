import { useEffect, useRef } from "react";
import { useCar } from "../live/useCar";
import type { CarAlert } from "../lib/alerts";
import { label } from "../lib/hazards";
import { ahead } from "./Alerts";
import { carMark } from "./CarPanel";

/** Large text, nothing to tap. The screen stays on where the browser allows it. */
export function DrivingMode({ alert, sound, onExit }: { alert: CarAlert | null; sound: boolean; onExit(): void }) {
  const { connection, telemetry, health } = useCar();
  const box = useRef<HTMLDialogElement>(null);
  const live = connection === "live", t = live ? telemetry : null;
  useEffect(() => {
    box.current?.showModal();
    let lock: WakeLockSentinel | null = null, ended = false;
    const keepOn = async () => {
      if (document.hidden || !("wakeLock" in navigator)) return;      // only on https or localhost
      try {
        const got = await navigator.wakeLock.request("screen");
        if (ended) void got.release(); else lock = got;
      } catch { /* the phone decides */ }
    };
    void keepOn();
    document.addEventListener("visibilitychange", keepOn);
    return () => { ended = true; document.removeEventListener("visibilitychange", keepOn); void lock?.release(); };
  }, []);
  const camera = health?.sensors.camera?.status;
  const mark = carMark(t?.source);
  return (
    <dialog ref={box} className={`driving ${alert ? alert.alert.level : ""}`} aria-label="Driving mode" onCancel={e => { e.preventDefault(); onExit(); }}>
      {mark && <p className="chip warn">{mark}</p>}
      <div className="driving-main" role="alert">
        {alert ? <><strong>{label(alert.observation.hazard_class)}</strong><span>{ahead(alert)}</span><span className="level">{alert.alert.level}</span></>
          : live ? <span className="quiet">Watching the road</span>
          : <><strong>No live warnings</strong><span>{connection === "off" ? "The car is not connected" : "Connection to the car lost. Trying again."}</span></>}
      </div>
      {live && !alert && (camera === "dead" || camera === "degraded") && <p className="driving-warn">The camera is {camera === "dead" ? "not working" : "weak"}. Hazards may be missed.</p>}
      <p className="driving-speed"><strong>{t?.speed_mps == null ? "--" : Math.round(t.speed_mps * 3.6)}</strong> km/h</p>
      <footer><span>{sound ? "Spoken warnings on" : "Sound is not available"}. A driver aid only: keep watching the road.</span><button type="button" onClick={onExit}>End driving mode</button></footer>
    </dialog>
  );
}
