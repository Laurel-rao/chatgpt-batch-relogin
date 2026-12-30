const URL_PAREN = /\s*\(url=[^)]*\)/gi
const BARE_URL = /https?:\/\/\S+/gi

export function compactError(text: string): string {
  const compact = text
    .replace(URL_PAREN, "")
    .replace(BARE_URL, "…")
    .replace(/\s+/g, " ")
    .trim()
  return compact || text
}
