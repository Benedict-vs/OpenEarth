/**
 * Parse a numeric text input strictly: blank or non-numeric is NaN, never 0
 * (`Number("")` is 0 — a blank "east" used to save a site at 0°).
 */
export function parseNumberInput(text: string): number {
  return text.trim() === "" ? Number.NaN : Number(text);
}

/** An integer within [min, max] (inclusive), for run-parameter validation. */
export function isIntInRange(value: number, min: number, max = Number.POSITIVE_INFINITY): boolean {
  return Number.isInteger(value) && value >= min && value <= max;
}
