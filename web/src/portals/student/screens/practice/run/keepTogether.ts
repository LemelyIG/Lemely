// Rendering-only: stops a line break between a number and its unit, and inside "best combo ×N".
const NBSP = "\u00A0"
const UNITS = "(?:mm|cm|km|m|ms|s|min|h|mg|g|kg|N|J|kJ|W|kW|V|A|mA|Hz|kHz|Pa|K|°C|°|%|m\\/s²?|m\\/s|cm³|m³|cm²|m²)"
const NUMBER_UNIT = new RegExp(`(\\d) (?=${UNITS}(?![\\p{L}\\d]))`, "gu")

export function keepTogether(text: string): string {
  return text.replace(NUMBER_UNIT, `$1${NBSP}`).replace(/best combo ×/g, `best${NBSP}combo${NBSP}×`)
}
