import type { Dispatch, SetStateAction } from "react";
import type { Level } from "../contract";
import { download, hazardsCsv } from "../lib/csv";
import { plural } from "../lib/format";
import { label, LEVELS, NO_FILTERS, origin, STATUSES, type Filters, type RankedHazard } from "../lib/hazards";
import { SeverityTag } from "./bits";

const TIMES: [number, string][] = [[0, "Any time"], [1, "Last hour"], [24, "Last 24 hours"], [168, "Last 7 days"], [720, "Last 30 days"]];

export function HazardList({ all, shown, filters, setFilters, selectedId, onSelect, loaded, truncated }: {
  all: RankedHazard[]; shown: RankedHazard[]; filters: Filters; setFilters: Dispatch<SetStateAction<Filters>>;
  selectedId: string | null; onSelect(id: string): void; loaded: boolean; truncated: boolean;
}) {
  const types = [...new Set(all.map(h => h.feature.properties.hazard_class))].sort();
  if (filters.type && !types.includes(filters.type)) types.push(filters.type);
  const set = (change: Partial<Filters>) => setFilters(f => ({ ...f, ...change }));
  const filtered = JSON.stringify(filters) !== JSON.stringify(NO_FILTERS);
  return (
    <>
      <div className="filters">
        <label className="wide">Search <input type="search" value={filters.search} placeholder="Road, type or reason" onChange={e => set({ search: e.target.value })} /></label>
        <label>Severity <select value={filters.severity} onChange={e => set({ severity: e.target.value as Level | "" })}>
          <option value="">All</option>{LEVELS.map(l => <option key={l} value={l}>{label(l)}</option>)}</select></label>
        <label>Status <select value={filters.status} onChange={e => set({ status: e.target.value as Filters["status"] })}>
          <option value="open">Open</option>{STATUSES.map(s => <option key={s} value={s}>{label(s)}</option>)}<option value="">All</option></select></label>
        <label>Type <select value={filters.type} onChange={e => set({ type: e.target.value })}>
          <option value="">All</option>{types.map(t => <option key={t} value={t}>{label(t)}</option>)}</select></label>
        <label>Last seen <select value={filters.hours} onChange={e => set({ hours: Number(e.target.value) })}>
          {TIMES.map(([hours, text]) => <option key={hours} value={hours}>{text}</option>)}</select></label>
      </div>
      <div className="list-head">
        <p role="status">{!loaded ? "No map data yet" : all.length ? `${shown.length} of ${plural(all.length, "hazard")}, most severe first` : "No hazards yet"}</p>
        {filtered && <button type="button" className="small" onClick={() => setFilters(NO_FILTERS)}>Clear</button>}
        <button type="button" className="small" disabled={!shown.length}
          onClick={() => download(`safemob-hazards-${new Date().toISOString().slice(0, 10)}.csv`, hazardsCsv(shown))}>Export CSV</button>
      </div>
      {truncated && <p className="notice">There are more hazards than can be shown here at once.</p>}
      {loaded && !all.length && <p className="muted pad">They appear here after the car has passed them.</p>}
      {all.length > 0 && !shown.length && <p className="muted pad">No hazard matches these filters.</p>}
      <ol className="list">{shown.map(({ rank, feature }) => {
        const p = feature.properties;
        return (
          <li key={feature.id}>
            <button type="button" data-id={feature.id} aria-current={feature.id === selectedId} onClick={() => onSelect(feature.id)}>
              <span className={`rank ${p.severity.level}`} aria-label={`Rank ${rank}`}>{rank}</span>
              <span className="what">{label(p.hazard_class)}<small>{[p.place_name, p.status, origin(p.sources)].filter(Boolean).join(", ")}</small></span>
              <SeverityTag level={p.severity.level} />
            </button>
          </li>);
      })}</ol>
    </>
  );
}
