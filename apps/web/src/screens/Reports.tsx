import { useState } from "react";
import { api, ApiError } from "../api";
import type { SummaryReport } from "../contract";
import { Empty, Loading, SeverityTag } from "../components/bits";
import { coordinates, count, dateTime, percent, plural } from "../lib/format";
import { label } from "../lib/hazards";
import { go, href } from "../lib/router";
import { usePolled } from "../lib/usePolled";
import { PerformanceFigures } from "./Performance";

interface Page { reports: SummaryReport[]; truncated: boolean }

export function Reports({ token, id }: { token: string; id: string | null }) {
  const polled = usePolled<Page>("/v1/reports?limit=20", token, 30_000);
  const [older, setOlder] = useState<Page | null>(null);
  const [problem, setProblem] = useState("");
  const seen = new Set<string>();
  const reports = [...(polled.data?.reports ?? []), ...(older?.reports ?? [])].filter(r => !seen.has(r.report_id) && seen.add(r.report_id));
  const last = reports[reports.length - 1], more = older ? older.truncated : polled.data?.truncated;
  const loadOlder = async () => {
    if (!last) return;
    setProblem("");
    try {
      const page = await api<Page>(`/v1/reports?limit=20&before=${encodeURIComponent(last.created_at)}`, token);
      setOlder(old => ({ reports: [...(old?.reports ?? []), ...page.reports], truncated: page.truncated }));
    } catch (e) { setProblem(e instanceof ApiError ? e.message : "Older reports could not be loaded"); }
  };
  return (
    <section className={`page reports ${id ? "has-choice" : ""}`} aria-labelledby="reports-title">
      <h1 id="reports-title">Hermes reports</h1>
      <Loading of={polled} what="Reports" />
      {polled.data && !reports.length && <Empty title="No reports yet">Hermes writes them when it is asked for a summary.</Empty>}
      <div className="split">
        {reports.length > 0 && <nav aria-label="Reports, newest first">
          <ol className="list">{reports.map(r => (
            <li key={r.report_id}><button type="button" aria-current={r.report_id === id} onClick={() => go("reports", r.report_id)}>
              <span className="what">{dateTime(r.created_at)}<small>{plural(r.facts.confirmed_total, "confirmed hazard")}{r.facts.is_mock && ", simulated"}</small></span>
            </button></li>))}</ol>
          {more && <button type="button" onClick={() => void loadOlder()}>Load older reports</button>}
          {problem && <p className="notice" role="alert">{problem}</p>}
        </nav>}
        {id ? <OneReport key={id} id={id} token={token} listed={reports.find(r => r.report_id === id) ?? null} />
          : reports.length > 0 && <Empty title="Choose a report" />}
      </div>
    </section>
  );
}

function OneReport({ id, token, listed }: { id: string; token: string; listed: SummaryReport | null }) {
  const polled = usePolled<SummaryReport>(listed ? null : `/v1/reports/${encodeURIComponent(id)}`, token, 60_000);
  const r = listed ?? polled.data;
  const back = <button type="button" className="back only-small" onClick={() => go("reports")}>All reports</button>;
  if (!r) return <div>{back}{polled.error?.status === 404 ? <Empty title="This report is not stored here" /> : <Loading of={polled} what="This report" />}</div>;
  const f = r.facts;
  return (
    <article className="report">
      {back}
      <div className="report-head"><h2>Report of {dateTime(r.created_at)}</h2><button type="button" className="small no-print" onClick={() => print()}>Print</button></div>
      {f.is_mock && <p className="chip warn">Contains simulated or test data</p>}
      <p className="muted">Covers {dateTime(r.period_since)} to {dateTime(r.period_until)}. Text by {r.summary_source === "llm" ? r.llm_model ?? "a language model" : "a fixed template, without a language model"}.</p>
      <p className="prose summary">{r.summary}</p>
      <h2>Confirmed hazards ({count(f.confirmed_total)})</h2>
      {f.confirmed_hazards.length ? <div className="scroll"><table className="data">
        <thead><tr><th scope="col">Type</th><th scope="col">Severity</th><th scope="col">Reason</th><th scope="col">Confidence</th><th scope="col">Place</th><th scope="col">Last seen</th></tr></thead>
        <tbody>{f.confirmed_hazards.map(h => (
          <tr key={h.hazard_id}>
            <th scope="row"><a href={href("map", h.hazard_id)} onClick={e => { if (e.ctrlKey || e.metaKey || e.shiftKey) return; e.preventDefault(); go("map", h.hazard_id); }}>{label(h.hazard_class)}</a></th>
            <td><SeverityTag level={h.severity.level} /></td><td>{h.severity.reason}</td><td className="num">{percent(h.confidence.fused)}</td>
            <td>{h.place_name}<small>{coordinates(h.lat, h.lon, 5)}</small></td><td>{dateTime(h.last_seen_at)}</td>
          </tr>))}</tbody>
      </table></div> : <p className="muted">None in this period.</p>}
      {f.confirmed_truncated && <p className="muted">Only the first {f.confirmed_hazards.length} are listed.</p>}
      <p>{plural(f.unconfirmed_total, "hazard was", "hazards were")} seen but not confirmed.</p>
      <h2>Model performance at that time</h2>
      <PerformanceFigures p={f.model_performance} />
    </article>
  );
}
