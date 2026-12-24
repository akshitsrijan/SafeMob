import { useEffect, useState } from "react";

export type Screen = "map" | "dashboard" | "performance" | "reports" | "devices";
export interface Route { screen: Screen; id: string | null }

export function readRoute(path: string): Route {
  const [first = "", second = ""] = path.split("/").filter(Boolean);
  let id: string | null = null;
  try { id = second ? decodeURIComponent(second) : null; } catch { /* a broken link opens the screen */ }
  if (first === "reports") return { screen: "reports", id };
  if (first === "dashboard" || first === "performance" || first === "devices") return { screen: first, id: null };
  return { screen: "map", id: first === "hazards" ? id : null };
}

export function href(screen: Screen, id: string | null = null): string {
  if (screen === "map") return id ? `/hazards/${encodeURIComponent(id)}` : "/";
  return `/${screen}${id ? `/${encodeURIComponent(id)}` : ""}`;
}

export function go(screen: Screen, id: string | null = null): void {
  const to = href(screen, id);
  if (to === location.pathname) return;
  history.pushState(null, "", to);
  dispatchEvent(new PopStateEvent("popstate"));
}

export function useRoute(): Route {
  const [path, setPath] = useState(() => location.pathname);
  useEffect(() => {
    const read = () => setPath(location.pathname);
    addEventListener("popstate", read);
    return () => removeEventListener("popstate", read);
  }, []);
  return readRoute(path);
}
