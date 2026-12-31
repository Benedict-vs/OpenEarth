import { ApiError } from "../api/client";

/**
 * One readable line from a failed API call. FastAPI 422s carry a JSON list of
 * pydantic errors; show "field: message" instead of the raw blob.
 */
export function describeApiError(err: unknown): string {
  if (err instanceof ApiError) {
    if (err.status === 422) {
      try {
        const items = JSON.parse(err.detail) as { loc?: unknown[]; msg?: string }[];
        if (Array.isArray(items) && items.length > 0) {
          return items
            .map((it) => {
              const field = (it.loc ?? []).filter((p) => p !== "body").join(".");
              return field ? `${field}: ${it.msg ?? "invalid"}` : (it.msg ?? "invalid");
            })
            .join("; ");
        }
      } catch {
        // detail was a plain string — fall through
      }
    }
    return err.detail || `Request failed (${err.status})`;
  }
  return err instanceof Error ? err.message : "Request failed";
}
