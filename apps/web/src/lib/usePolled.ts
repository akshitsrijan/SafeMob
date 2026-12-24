import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "../api";

export interface Polled<T> {
  data: T | null;
  /** Set when the newest try failed. `data` is then the last answer and may be old. */
  error: ApiError | null;
  /** The shown data belongs to an earlier choice of filters. */
  changing: boolean;
  updatedAt: number | null;
  reload(): void;
}

interface State<T> { key: string; token: string; data: T | null; text: string; error: ApiError | null; updatedAt: number | null }

/**
 * Asks again every `interval` ms, and not while the tab is hidden. `key` names what is asked: when it changes the old
 * answer stays visible (`changing`) until the new one is there. A null key asks nothing.
 * With `keep` false the old answer is dropped at once.
 */
export function usePolled<T>(key: string | null, token: string, interval: number, path?: () => string, keep = true): Polled<T> {
  const [state, setState] = useState<State<T> | null>(null);
  const makePath = useRef(path);
  makePath.current = path;
  const [round, setRound] = useState(0);
  const reload = useCallback(() => setRound(n => n + 1), []);

  useEffect(() => {
    if (key === null) return;
    const stop = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined, busy = false;
    const ask = async () => {
      clearTimeout(timer);
      if (busy || stop.signal.aborted || document.hidden) return;
      busy = true;
      let wait = interval;
      try {
        const data = await api<T>(makePath.current?.() ?? key, token, stop.signal);
        if (stop.signal.aborted) return;
        const text = JSON.stringify(data);
        setState(old => ({ key, token, text, error: null, updatedAt: Date.now(),
          data: old && old.text === text && old.data !== null ? old.data : data }));   // same answer, same object
      } catch (e) {
        if (stop.signal.aborted) return;
        const error = e instanceof ApiError ? e : new ApiError(0, "The answer could not be used");
        if (error.status === 404 || error.auth) wait = Math.max(interval, 30_000);
        setState(old => {
          const same = old && old.key === key && old.token === token;
          return { key, token, error, data: same ? old.data : null, text: same ? old.text : "", updatedAt: same ? old.updatedAt : null };
        });
      } finally { busy = false; }
      if (!stop.signal.aborted) timer = setTimeout(ask, wait);
    };
    const onVisible = () => { if (!document.hidden) void ask(); };
    document.addEventListener("visibilitychange", onVisible);
    void ask();
    return () => { stop.abort(); clearTimeout(timer); document.removeEventListener("visibilitychange", onVisible); };
  }, [key, token, interval, round]);

  const current = state && state.key === key && state.token === token;
  const usable = current || (keep && key !== null && state?.token === token);
  return {
    data: usable ? state!.data : null, error: current ? state.error : null, changing: Boolean(usable && !current),
    updatedAt: usable ? state!.updatedAt : null, reload,
  };
}
