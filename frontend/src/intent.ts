export function isDirectScheduleRequest(
  message: string,
): boolean {
  const normalized = message
    .trim()
    .toLowerCase()
    .replace(/\s+/g, ' ')
    .replace(
      /^(?:(?:please|(?:can|could|would) you) )+/,
      '',
    )

  const hasCalendarEvent =
    /\b(?:meeting|interview|appointment|event|call)\b/
      .test(normalized)

  if (!hasCalendarEvent) {
    return false
  }

  if (
    /^(?:schedule|book|arrange|set up) /
      .test(normalized)
  ) {
    return true
  }

  if (
    /^add /.test(normalized) &&
    /\b(?:to|on) (?:my|the) calendar\b/
      .test(normalized)
  ) {
    return true
  }

  return /^create (?:a |an |the )?calendar event\b/
    .test(normalized)
}
