// Browser preference storage keys. Biflok reads and writes only its canonical keys.
export type StorageLike = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export const STORAGE_KEYS = {
  theme: "biflok.theme",
  speakReplies: "biflok.speakReplies",
  speechVoice: "biflok.speechVoice",
  turnsFilters: "biflok.turns.filters",
  locale: "biflok.locale",
} as const satisfies Record<string, string>;

export function readStorageValue(storage: StorageLike, key: string): string | null {
  return storage.getItem(key);
}

export function writeStorageValue(storage: StorageLike, key: string, value: string): void {
  storage.setItem(key, value);
}

export function removeStorageValue(storage: StorageLike, key: string): void {
  storage.removeItem(key);
}
