// The model role map: a bee names a `model_role`, and the role names one of the two
// endpoint slots Biflok already keeps. Pure helpers, so the rendering test can read them.
import type { ModelEndpoints, ModelRoleMap } from "../lib/types";

export const DEFAULT_ROLE_ENDPOINTS: ModelRoleMap = { primary: "primary", fallback: "fallback" };

export const ROLE_ENDPOINT_OPTIONS = [
  { value: "primary", label: "Primary endpoint" },
  { value: "fallback", label: "Fallback endpoint" },
];

/** The saved map, with any member missing from an older server filled from the defaults. */
export function roleEntries(saved?: ModelRoleMap | null): ModelRoleMap {
  return { ...DEFAULT_ROLE_ENDPOINTS, ...(saved ?? {}) };
}

/** A role name as it is stored: trimmed, so two spellings are one key. */
export function roleKey(name: string): string {
  return name.trim();
}

/**
 * The `PUT /settings/models` body for a role edit: the household's saved settings with one
 * new role map. The route rebuilds the whole record from the body, so every field the
 * console leaves out would be reset. `primary`/`fallback` are restated only where the
 * household set one; no key is sent, so the server keeps the stored key when the URL is
 * the same.
 */
export function roleEndpointsPayload(models: ModelEndpoints, roles: ModelRoleMap) {
  const endpoint = (backend: ModelEndpoints["primary"]) => ({
    url: backend.url, model: backend.model, max_streams: backend.stream_override,
    disable_thinking: backend.disable_thinking, thinking_effort: backend.thinking_effort ?? null, api_key: "", remove_key: false,
  });
  return {
    primary: models.primary_overridden ? endpoint(models.primary) : null,
    fallback_mode: models.fallback_mode,
    fallback: models.fallback_mode === "custom" && models.fallback ? endpoint(models.fallback) : null,
    attempt_timeout: models.timeout_override,
    tools_enabled: models.tools_override,
    tool_selection: models.tool_selection_override,
    role_endpoints: roles,
  };
}
