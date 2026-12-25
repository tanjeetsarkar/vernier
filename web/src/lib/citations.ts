const TOKEN_RE =
  /(```[\s\S]*?```|~~~[\s\S]*?~~~|(?<!`)(`+)(?!`)[^\n]*?(?<!`)\2(?!`)|\[[^\]]*]\([^)]*\)|https?:\/\/[^\s<>()|]+|\[((?:doc|ds|viz|dec)_[0-9a-f]{32})\](?!\()|\b((?:doc|ds|viz|dec)_[0-9a-f]{32})\b)/g

/** Replace raw evidence IDs (optionally bracketed) with `#cite-<id>` links rendered as badges. */
export function linkCitations(markdown: string): string {
  return markdown.replace(TOKEN_RE, (match, _token, _ticks, bracketedId?: string, bareId?: string) => {
    const id = bracketedId ?? bareId
    return id ? `[${id}](#cite-${id})` : match
  })
}
