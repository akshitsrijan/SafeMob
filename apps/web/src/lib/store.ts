// localStorage throws in some private windows. The app then works, but forgets.
export const store = {
  get(key: string): string { try { return localStorage.getItem(`safemob-${key}`) ?? ""; } catch { return ""; } },
  set(key: string, value: string): void { try { localStorage.setItem(`safemob-${key}`, value); } catch { /* forgets */ } },
};
