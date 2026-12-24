import { useId, useState, type KeyboardEvent, type PointerEvent } from "react";
import { axisTicks, type Bucket } from "../lib/buckets";
import { count, plural } from "../lib/format";

export interface BarRow { key: string; name: string; value: number; tone?: string }

/** Ranked bars in a real table, so every value can be read without the bars. */
export function BarTable({ caption, nameHeader, valueHeader, rows, total }: {
  caption: string; nameHeader: string; valueHeader: string; rows: BarRow[]; total: number;
}) {
  const max = Math.max(1, ...rows.map(r => r.value));
  return (
    <table className="bars">
      <caption>{caption}</caption>
      <thead className="sr"><tr><th scope="col">{nameHeader}</th><th scope="col">{valueHeader}</th></tr></thead>
      <tbody>{rows.map(r => (
        <tr key={r.key} title={`${r.name}: ${count(r.value)} of ${count(total)}`}>
          <th scope="row">{r.name}</th>
          <td><span className="track">
            {r.value > 0 && <span className={`bar ${r.tone ?? ""}`} style={{ width: `${(r.value / max) * 100}%` }} />}
            <span className="value">{count(r.value)}</span>
          </span></td>
        </tr>))}</tbody>
    </table>
  );
}

const PLOT = 150;

export function TimeChart({ title, unit, buckets, thing }: { title: string; unit: "hour" | "day"; buckets: Bucket[]; thing: string }) {
  const [active, setActive] = useState<number | null>(null);
  const [asTable, setAsTable] = useState(false);
  const id = useId();
  const n = buckets.length, ticks = axisTicks(Math.max(0, ...buckets.map(b => b.count))), top = ticks[ticks.length - 1] ?? 1;
  const name = (t: number, short = false) => {
    const d = new Date(t);
    if (unit === "day") return d.toLocaleDateString(undefined, { day: "numeric", month: "short" });
    return short ? d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })
      : `${d.toLocaleDateString(undefined, { day: "numeric", month: "short" })}, ${d.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" })}`;
  };
  const move = (e: PointerEvent<HTMLDivElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    setActive(Math.min(n - 1, Math.max(0, Math.floor(((e.clientX - box.left) / box.width) * n))));
  };
  const key = (e: KeyboardEvent) => {
    const at = active ?? n - 1;
    const to = e.key === "ArrowLeft" ? at - 1 : e.key === "ArrowRight" ? at + 1 : e.key === "Home" ? 0 : e.key === "End" ? n - 1 : null;
    if (to === null) return;
    e.preventDefault();
    setActive(Math.min(n - 1, Math.max(0, to)));
  };
  const chosen = active === null ? undefined : buckets[active];
  const labelled = [0, Math.floor((n - 1) / 2), n - 1].filter((v, i, all) => all.indexOf(v) === i);
  return (
    <figure className="time">
      <figcaption>
        <span id={id}>{title}</span>
        <button type="button" className="small" aria-pressed={asTable} onClick={() => setAsTable(!asTable)}>{asTable ? "Show chart" : "Show table"}</button>
      </figcaption>
      {asTable ? (
        <div className="scroll"><table className="data"><thead><tr><th scope="col">{unit === "day" ? "Day" : "Hour from"}</th><th scope="col">{thing}s</th></tr></thead>
          <tbody>{buckets.map(b => <tr key={b.start}><td>{name(b.start)}</td><td className="num">{count(b.count)}</td></tr>)}</tbody></table></div>
      ) : (
        <div className="plot">
          <div className="yaxis" style={{ height: PLOT }} aria-hidden="true">{ticks.map(t => <span key={t} style={{ bottom: `${(t / top) * 100}%` }}>{count(t)}</span>)}</div>
          <div className="columns" style={{ height: PLOT }} tabIndex={0} role="group" aria-labelledby={id} aria-description="Use the left and right arrow keys to read the values"
            onPointerMove={move} onPointerDown={move} onPointerLeave={() => setActive(null)} onKeyDown={key} onFocus={() => setActive(a => a ?? n - 1)} onBlur={() => setActive(null)}>
            {ticks.map(t => <i key={t} className={t ? "grid" : "grid base"} style={{ bottom: `${(t / top) * 100}%` }} />)}
            {buckets.map((b, i) => <div key={b.start} className={i === active ? "slot active" : "slot"}><b style={{ height: `${(b.count / top) * 100}%` }} /></div>)}
            {chosen && active !== null && (
              <div className="tip" role="status" style={active < n / 2 ? { left: `${((active + 1) / n) * 100}%` } : { right: `${(1 - active / n) * 100}%` }}>
                <strong>{plural(chosen.count, thing)}</strong><span>{unit === "hour" ? "Hour from " : ""}{name(chosen.start)}</span>
              </div>)}
          </div>
          <div className="xaxis" aria-hidden="true">{labelled.map(i => <span key={i}>{buckets[i] && name(buckets[i].start, true)}</span>)}</div>
        </div>
      )}
    </figure>
  );
}
