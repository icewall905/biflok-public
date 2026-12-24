// Theme definitions: every colour palette Biflok offers, all keeping the golden bee identity.
// The id matches the `data-theme` attribute value on :root and the localStorage value.
import { STORAGE_KEYS, readStorageValue, writeStorageValue } from "./storage";

export type ThemeId =
  | "dark"
  | "dark-amber"
  | "dark-bronze"
  | "dark-midnight"
  | "light"
  | "light-honey"
  | "light-beeswax"
  | "light-morning";

export type ThemeDef = {
  id: ThemeId;
  name: string;
  description: string;
  mode: "dark" | "light";
  /** Preview colours for the settings picker: [bg, surface, accent, text]. */
  preview: { bg: string; surface: string; accent: string; text: string };
};

export const THEMES: readonly ThemeDef[] = [
  {
    id: "dark",
    name: "Hive Noir",
    description: "Warm near-black comb with honey-gold accents. The original Biflok dark.",
    mode: "dark",
    preview: { bg: "#0E0C09", surface: "#17140E", accent: "#F2B53A", text: "#FFF1D2" },
  },
  {
    id: "dark-amber",
    name: "Ember",
    description: "Pure neutral black with a vivid orange-amber glow. Maximum contrast, like coals in the hive.",
    mode: "dark",
    preview: { bg: "#060606", surface: "#101010", accent: "#FF8C1A", text: "#F5F0E8" },
  },
  {
    id: "dark-bronze",
    name: "Dusk",
    description: "Deep aubergine-purple base with muted antique gold. Cool and soft, the garden at dusk.",
    mode: "dark",
    preview: { bg: "#17101F", surface: "#211830", accent: "#C9A05A", text: "#EDE6F5" },
  },
  {
    id: "dark-midnight",
    name: "Deep Forest",
    description: "Green-black base with bright honey. The meadow at night, fresh and organic.",
    mode: "dark",
    preview: { bg: "#0A140E", surface: "#101E14", accent: "#E8C860", text: "#E8F0E0" },
  },
  {
    id: "light",
    name: "Hive Light",
    description: "Warm cream and paper with deep honey-brown accents. The original light.",
    mode: "light",
    preview: { bg: "#faf8f2", surface: "#fffcf5", accent: "#81500e", text: "#153034" },
  },
  {
    id: "light-honey",
    name: "Solar",
    description: "Pure white with strong amber. Crisp, high-contrast daylight.",
    mode: "light",
    preview: { bg: "#FFFFFF", surface: "#FAFAFA", accent: "#B87800", text: "#1A1A1A" },
  },
  {
    id: "light-beeswax",
    name: "Meadow",
    description: "Soft sage-green tint with muted olive-honey. Gentle and natural.",
    mode: "light",
    preview: { bg: "#EDF2E6", surface: "#F5F8F0", accent: "#6B5A1E", text: "#2A3520" },
  },
  {
    id: "light-morning",
    name: "Sunrise",
    description: "Warm peach base with rich bronze. The hive at dawn.",
    mode: "light",
    preview: { bg: "#FFEFE6", surface: "#FFF7F0", accent: "#A55A1E", text: "#3A2018" },
  },
];

export const DEFAULT_THEME: ThemeId = "dark";

export function isThemeId(value: string | null): value is ThemeId {
  return value !== null && THEMES.some(t => t.id === value);
}

/** The stored theme, or the system preference, or the default. */
export function storedTheme(): ThemeId {
  const stored = readStorageValue(localStorage, STORAGE_KEYS.theme);
  if (isThemeId(stored)) return stored;
  return matchMedia("(prefers-color-scheme: light)").matches ? "light" : DEFAULT_THEME;
}

/** Apply a theme: persist it, set the data attribute, and notify listeners. */
export function applyTheme(id: ThemeId): void {
  writeStorageValue(localStorage, STORAGE_KEYS.theme, id);
  document.documentElement.dataset.theme = id;
  const bg = getComputedStyle(document.documentElement).getPropertyValue("--bg").trim();
  if (bg) document.querySelector('meta[name="theme-color"]')?.setAttribute("content", bg);
  window.dispatchEvent(new CustomEvent("biflok:theme", { detail: id }));
}

/** Subscribe to theme changes from any part of the app. Returns an unsubscribe function. */
export function onThemeChange(callback: (id: ThemeId) => void): () => void {
  const handler = (event: Event) => {
    const id = (event as CustomEvent<ThemeId>).detail;
    if (isThemeId(id)) callback(id);
  };
  window.addEventListener("biflok:theme", handler);
  return () => window.removeEventListener("biflok:theme", handler);
}
