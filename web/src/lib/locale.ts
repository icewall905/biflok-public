// The household's locale: every date, time and number the console shows goes through here,
// so one setting changes them all. Denmark is the default.
import { STORAGE_KEYS } from "./storage";

export type Locale = {
  region: string;
  timezone: string;
  clock: "24h" | "12h";
  units: "metric" | "imperial";
  temperature: "celsius" | "fahrenheit";
  week_start: "monday" | "sunday";
};

export const defaultLocale: Locale = {
  region: "en-DK", timezone: "Europe/Copenhagen", clock: "24h",
  units: "metric", temperature: "celsius", week_start: "monday",
};

const keys = Object.keys(defaultLocale) as (keyof Locale)[];

function pick(value: Partial<Locale> | null | undefined): Locale {
  const next = { ...defaultLocale };
  for (const key of keys) {
    const field = value?.[key];
    if (typeof field === "string" && field) (next as Record<string, string>)[key] = field;
  }
  return next;
}

function stored(): Locale {
  try {
    const raw = globalThis.localStorage?.getItem(STORAGE_KEYS.locale);
    return pick(raw ? JSON.parse(raw) as Partial<Locale> : null);
  } catch {
    return { ...defaultLocale };
  }
}

let current: Locale = stored();
let version = 0;

export const locale = (): Locale => current;

/** Use these formats from now on, and remember them for the next page load. */
export function setLocale(value: Partial<Locale>): boolean {
  const next = pick(value);
  if (keys.every(key => next[key] === current[key])) return false;
  current = next;
  version += 1;
  try {
    globalThis.localStorage?.setItem(STORAGE_KEYS.locale, JSON.stringify(next));
  } catch {
    // A browser without storage still formats with the setting for this visit.
  }
  return true;
}

const hasTime = (options: Intl.DateTimeFormatOptions) =>
  options.timeStyle !== undefined || options.hour !== undefined;

/** The options a formatter gets: the household's zone and clock unless the caller set them. */
export function dateOptions(options: Intl.DateTimeFormatOptions = {}): Intl.DateTimeFormatOptions {
  const merged: Intl.DateTimeFormatOptions = { timeZone: current.timezone, ...options };
  if (hasTime(options) && options.hour12 === undefined && options.hourCycle === undefined) {
    merged.hourCycle = current.clock === "24h" ? "h23" : "h12";
  }
  return merged;
}

type Formatter<T> = { format: (value: T) => string };

const clockParts = new Set(["hour", "minute", "second"]);

/** Format a moment with a colon between hours, minutes and seconds, whatever the region
 * writes there (Danish uses a period: 13.44). */
export function colonTime(formatter: Intl.DateTimeFormat, value: Date | number): string {
  const parts = formatter.formatToParts(value);
  return parts.map((part, index) => part.type === "literal" && clockParts.has(parts[index - 1]?.type)
    && clockParts.has(parts[index + 1]?.type) ? ":" : part.value).join("");
}

function lazy<F extends { format: (value: never) => string }, T>(make: () => F): Formatter<T> {
  let built: F | undefined;
  let at = -1;
  return {
    format: (value: T) => {
      if (!built || at !== version) {
        built = make();
        at = version;
      }
      return (built.format as (value: T) => string)(value);
    },
  };
}

/** A date formatter that follows the household's locale, even after it changes. */
export const dateFormat = (options: Intl.DateTimeFormatOptions = {}): Formatter<Date | number> =>
  lazy(() => {
    const formatter = new Intl.DateTimeFormat(current.region, dateOptions(options));
    return { format: (value: Date | number) => colonTime(formatter, value) };
  });

/** A number formatter in the household's region. */
export const numberFormat = (options: Intl.NumberFormatOptions = {}): Formatter<number | bigint> =>
  lazy(() => new Intl.NumberFormat(current.region, options));

const asDate = (value: string | number | Date) => value instanceof Date ? value : new Date(value);

/** A moment as date and time, the way most of the console shows one. */
export const dateTime = (value: string | number | Date, options: Intl.DateTimeFormatOptions = {
  dateStyle: "medium", timeStyle: "short",
}) => colonTime(new Intl.DateTimeFormat(current.region, dateOptions(options)), asDate(value));

/** A day without its time. */
export const dateOnly = (value: string | number | Date, options: Intl.DateTimeFormatOptions = {
  dateStyle: "medium",
}) => new Intl.DateTimeFormat(current.region, dateOptions(options)).format(asDate(value));

/** A count, grouped the household's way. */
export const count = (value: number) => new Intl.NumberFormat(current.region).format(value);

/** A temperature read in Celsius, shown in the household's scale. */
export function temperature(celsius: number): string {
  const fahrenheit = current.temperature === "fahrenheit";
  return new Intl.NumberFormat(current.region, {
    style: "unit", unit: fahrenheit ? "fahrenheit" : "celsius", maximumFractionDigits: 0,
  }).format(fahrenheit ? celsius * 9 / 5 + 32 : celsius);
}

