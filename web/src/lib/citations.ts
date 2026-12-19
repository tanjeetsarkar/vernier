const ID_RE = /\[?\b((?:doc|ds|viz|dec)_[0-9a-f]{32})\b\]?/g

/** Replace raw evidence IDs (optionally bracketed) with `#cite-<id>` links rendered as badges. */
export function linkCitations(markdown: string): string {
  return markdown.replace(ID_RE, (_m, id: string) => `[${id}](#cite-${id})`)
}
