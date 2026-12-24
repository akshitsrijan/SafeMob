import type { Level } from "../contract";

const NOT_MEASURED = "not measured";
export const className = (name: string) => name.replace(/^animal_(.+)$/, "$1 animal").replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
export const metres = (v: number | null | undefined) => v == null ? NOT_MEASURED : `${v.toFixed(2)} m`;
export const percent = (v: number | null | undefined) => v == null ? NOT_MEASURED : `${Math.round(v * 100)}%`;
export const gForce = (v: number | null | undefined) => v == null ? NOT_MEASURED : `${v.toFixed(2)} g`;
export const bump = (v: boolean | null | undefined) => v == null ? "not checked" : v ? "confirmed it" : "checked, did not confirm it";
export const time = (iso: string) => {
  const t = new Date(iso);
  return Number.isNaN(t.getTime()) ? "unknown time" : t.toLocaleString();
};
/** Shown inside pins, so that colour is never the only sign. */
export const SIGN: Record<Level, string> = { low: "L", medium: "M", high: "H", critical: "!" };
