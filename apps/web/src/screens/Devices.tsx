import type { DeviceSummary, Health, Telemetry } from "../contract";
import { Empty, Facts, Loading, SensorList } from "../components/bits";
import { carMark } from "../components/CarPanel";
import { ago, coordinates, count, dateTime, decimal, kmh, milliseconds, plural } from "../lib/format";
import { useNow } from "../lib/useNow";
import type { Polled } from "../lib/usePolled";
import { useCar } from "../live/useCar";

/** A car uploads only when it finds a hazard, so a quiet car is normal. Only the live stream says how a car is now. */
export function Devices({ polled }: { polled: Polled<{ devices: DeviceSummary[] }> }) {
  const now = useNow(10_000), car = useCar();
  const live = car.connection === "live" ? car.telemetry : null;
  const stored = polled.data?.devices ?? [];
  const isLive = (id: string) => live?.device_id === id;
  return (
    <section className="page" aria-labelledby="devices-title">
      <h1 id="devices-title">Devices</h1>
      <p className="muted">A car uploads only when it finds a hazard, so a quiet car is normal.</p>
      <Loading of={polled} what="Devices" />
      {polled.data && !stored.length && !live && <Empty title="Nothing stored yet">A car appears here after its first hazard, or as soon as it is connected live.</Empty>}
      <div className="cards">
        {live && <LiveCar t={live} health={car.health?.device_id === live.device_id ? car.health : null} stored={stored.some(d => isLive(d.device_id))} />}
        {stored.map(d => <StoredCar key={d.device_id} d={d} now={now} live={isLive(d.device_id)} />)}
      </div>
    </section>
  );
}

function LiveCar({ t, health, stored }: { t: Telemetry; health: Health | null; stored: boolean }) {
  const mark = carMark(t.source);
  return (
    <article className="card">
      <div className="card-head"><h2>{t.device_id}</h2><span className="chip on">Live now</span></div>
      {mark && <p className="chip warn">{mark}</p>}
      <Facts rows={[
        ["Position now", t.location ? coordinates(t.location.lat, t.location.lon, 5) : "no GPS position"],
        ["Speed now", kmh(t.speed_mps)],
        ["Waiting to upload", health?.cache_backlog == null ? "not known" : plural(health.cache_backlog, "hazard")],
        ...(stored ? [] : [["Stored data", "none yet"]] as [string, string][]),
      ]} />
      <h3>Sensors now</h3>
      <SensorList sensors={health?.sensors} />
    </article>
  );
}

function StoredCar({ d, now, live }: { d: DeviceSummary; now: number; live: boolean }) {
  const at = d.last_position, m = d.model;
  const then = d.cache_backlog !== null || d.sensors || m;
  return (
    <article className="card">
      <div className="card-head"><h2>{d.device_id}{live && ", stored data"}</h2></div>
      {at && at.source !== "live" && <p className="chip warn">{at.source === "mock" ? "Simulated car" : "Test data"}</p>}
      <Facts rows={[
        ["Last upload", <>{dateTime(d.last_seen_at)}<br />{ago(d.last_seen_at, now)}</>],
        ["Last stored position", at ? coordinates(at.lat, at.lon, 5) : "none"],
        ...(at ? [["Position time", dateTime(at.recorded_at)], ["Speed then", kmh(at.speed_mps)]] as [string, string][] : []),
      ]} />
      {then && <details>
        <summary>State at the last hazard upload{d.reported_at && `, ${dateTime(d.reported_at)}`}</summary>
        <Facts rows={[
          ["Was waiting to upload", d.cache_backlog === null ? "not known" : plural(d.cache_backlog, "hazard")],
          ...(m ? [["Model", m.model_version], ["Pictures per second", decimal(m.fps)], ["Time per picture", milliseconds(m.inference_ms_avg)],
            ["Detections", `${count(m.detections)} in ${count(m.frames)} pictures`], ["Model measured", dateTime(m.recorded_at)]] as [string, string][] : []),
        ]} />
        <SensorList sensors={d.sensors} />
      </details>}
    </article>
  );
}
