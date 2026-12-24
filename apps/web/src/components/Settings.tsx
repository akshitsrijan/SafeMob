import { useEffect, useRef, useState, type FormEvent } from "react";
import { readAddress } from "../lib/address";

export type Theme = "system" | "light" | "dark";
export const MAP_STYLES: [string, string][] = [
  ["", "Standard"],
  ["https://tiles.openfreemap.org/styles/positron", "Light and plain"],
  ["https://tiles.openfreemap.org/styles/bright", "Bright"],
  ["https://tiles.openfreemap.org/styles/dark", "Dark"],
];
export interface Preferences { token: string; streamUrl: string; theme: Theme; mapStyle: string }

export function Settings({ now, problem, onSave, onClose }: { now: Preferences; problem: string; onSave(p: Preferences): void; onClose(): void }) {
  const box = useRef<HTMLDialogElement>(null);
  const [draft, setDraft] = useState(now);
  const [error, setError] = useState(problem);
  useEffect(() => { box.current?.showModal(); }, []);
  const save = (e: FormEvent) => {
    e.preventDefault();
    let streamUrl: string;
    try { streamUrl = readAddress(draft.streamUrl); }
    catch { setError("The car address should look like ws://192.168.1.50:8766"); return; }
    onSave({ ...draft, token: draft.token.trim(), streamUrl });
  };
  return (
    <dialog ref={box} className="settings" aria-labelledby="settings-title" onClose={onClose}>
      <form onSubmit={save}>
        <h2 id="settings-title">Settings</h2>
        <label>Access code <input type="password" autoComplete="off" spellCheck={false} value={draft.token} onChange={e => setDraft({ ...draft, token: e.target.value })} aria-describedby="token-help" /></label>
        <p id="token-help">It is APP_TOKEN in the .env file on the computer that runs SafeMob. That computer signs in by itself.</p>
        <label>Car address <input placeholder="ws://192.168.1.50:8766" autoComplete="off" spellCheck={false} inputMode="url" value={draft.streamUrl} onChange={e => setDraft({ ...draft, streamUrl: e.target.value })} aria-describedby="stream-help" /></label>
        <p id="stream-help">The Jetson's address on the same Wi-Fi or hotspot.</p>
        <p className="problem" role="alert">{error}</p>
        <div className="pair">
          <label>Colours <select value={draft.theme} onChange={e => setDraft({ ...draft, theme: e.target.value as Theme })}>
            <option value="system">Same as the device</option><option value="light">Light</option><option value="dark">Dark</option></select></label>
          <label>Map <select value={draft.mapStyle} onChange={e => setDraft({ ...draft, mapStyle: e.target.value })}>
            {MAP_STYLES.map(([url, name]) => <option key={url} value={url}>{name}</option>)}</select></label>
        </div>
        <div className="buttons"><button type="button" onClick={() => box.current?.close()}>Cancel</button><button type="submit" className="primary">Save</button></div>
      </form>
    </dialog>
  );
}
