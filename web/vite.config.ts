import { defineConfig } from "vite";

// Dev only: `BIFLOK_DEV_API=http://host:5992 npm run dev` proxies the API.
const target = process.env.BIFLOK_DEV_API ?? "http://127.0.0.1:5992";
export default defineConfig({
  build: {
    // The console is served with `default-src 'self'`, which blocks `data:` images, so SVG art
    // (the mascots) is always emitted as a file instead of being inlined (UP-67).
    assetsInlineLimit: (file: string) => (file.endsWith(".svg") ? false : undefined),
  },
  server: {
    port: 5173,
    proxy: { "/admin": target, "/v1": target, "/healthz": target },
  },
});
