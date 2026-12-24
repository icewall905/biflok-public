// The Mail window: the console served at /mail-app/ with its own web app manifest
// ("Biflok Mail"), showing only the Mail pages without the sidebar, so it can sit in its own
// window or be installed as a separate app.

/** The path the server serves the Mail window at (with the mail-app manifest). */
export const MAIL_APP_PATH = "/mail-app/";

/** The window name Pop out reuses, so a second click focuses the open Mail window. */
const MAIL_WINDOW_NAME = "biflok-mail";

/** True when this page is the Mail window (or the installed Mail app). */
export function isMailWindow(pathname: string = globalThis.location?.pathname ?? "/"): boolean {
  return pathname === "/mail-app" || pathname.startsWith(MAIL_APP_PATH);
}

/** True for the console routes the Mail window shows; anything else opens in the main console. */
export function isMailRoute(path: string): boolean {
  return path === "/mail" || path.startsWith("/mail/");
}

/** The Mail window's address for one Mail route. */
export function mailWindowUrl(path = "/mail"): string {
  return `${MAIL_APP_PATH}#${isMailRoute(path) ? path : "/mail"}`;
}

/** The main console's address for a route the Mail window does not show. */
export function consoleUrl(path: string): string {
  return `/#${path}`;
}

/** Open (or focus) the Mail window. An installed Biflok Mail app may take the link over. */
export function popOutMail(path = "/mail"): void {
  const width = Math.min(1320, Math.max(900, Math.round((window.screen?.availWidth ?? 1400) * 0.8)));
  const height = Math.min(900, Math.max(640, Math.round((window.screen?.availHeight ?? 900) * 0.85)));
  const opened = window.open(mailWindowUrl(path), MAIL_WINDOW_NAME, `popup=yes,width=${width},height=${height}`);
  opened?.focus();
}

/** The browser's install prompt (Chromium's beforeinstallprompt event), when one is offered. */
export type InstallPrompt = Event & { prompt: () => Promise<void>; userChoice: Promise<{ outcome: string }> };

let pending: InstallPrompt | null = null;
const listeners = new Set<(prompt: InstallPrompt | null) => void>();

/** Keep the install prompt for the Install button; call once at start-up. */
export function watchInstallPrompt(): void {
  if (typeof window === "undefined") return;
  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    pending = event as InstallPrompt;
    listeners.forEach(listener => listener(pending));
  });
  window.addEventListener("appinstalled", () => {
    pending = null;
    listeners.forEach(listener => listener(null));
  });
}

/** Subscribe to the install prompt; answers the current one at once. Returns the unsubscribe. */
export function onInstallPrompt(listener: (prompt: InstallPrompt | null) => void): () => void {
  listeners.add(listener);
  listener(pending);
  return () => { listeners.delete(listener); };
}

/** Show the browser's install dialog; true when the person installed the app. */
export async function installMailApp(): Promise<boolean> {
  const prompt = pending;
  if (!prompt) return false;
  pending = null;
  listeners.forEach(listener => listener(null));
  await prompt.prompt();
  return (await prompt.userChoice).outcome === "accepted";
}

/** True when running as an installed app window rather than a browser tab. */
export function runningInstalled(): boolean {
  return typeof window !== "undefined" && typeof window.matchMedia === "function"
    && (window.matchMedia("(display-mode: standalone)").matches
      || window.matchMedia("(display-mode: window-controls-overlay)").matches);
}
