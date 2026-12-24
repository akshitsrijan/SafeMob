// null always reads as words. It is never shown as 0.
export const NOT_MEASURED = "not measured";

type Reading = number | null | undefined;
const show = (v: Reading, text: (v: number) => string, missing = NOT_MEASURED) =>
  typeof v === "number" && Number.isFinite(v) ? text(v) : missing;

export const metres = (v: Reading, missing?: string) => show(v, x => `${x.toFixed(2)} m`, missing);
export const gForce = (v: Reading, missing?: string) => show(v, x => `${x.toFixed(2)} g`, missing);
export const percent = (v: Reading) => show(v, x => `${Math.round(x * 100)}%`);
export const kmh = (v: Reading) => show(v, x => `${Math.round(x * 3.6)} km/h`);
export const milliseconds = (v: Reading) => show(v, x => `${x.toFixed(x < 10 ? 1 : 0)} ms`);
export const decimal = (v: Reading, digits = 1) => show(v, x => x.toFixed(digits));
export const count = (v: number) => v.toLocaleString();
export const plural = (n: number, one: string, many = `${one}s`) => `${count(n)} ${n === 1 ? one : many}`;
export const coordinates = (lat: number, lon: number, digits = 6) => `${lat.toFixed(digits)}, ${lon.toFixed(digits)}`;

const COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"];
export const heading = (v: Reading) => show(v, x => `${Math.round(x)}° ${COMPASS[((Math.round(x / 45) % 8) + 8) % 8]}`, "not known");

export function dateTime(iso: string | null | undefined): string {
  const t = iso ? Date.parse(iso) : NaN;
  return Number.isNaN(t) ? "not known" : new Date(t).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
}

export function ago(iso: string | null | undefined, now: number): string {
  const t = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(t)) return "not known";
  const s = Math.max(0, Math.round((now - t) / 1000));
  if (s < 60) return "less than a minute ago";
  if (s < 3600) return `${plural(Math.floor(s / 60), "minute")} ago`;
  if (s < 172_800) return `${plural(Math.floor(s / 3600), "hour")} ago`;
  return `${plural(Math.floor(s / 86_400), "day")} ago`;
}
