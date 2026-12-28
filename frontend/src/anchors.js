// Headings as link targets. The reader gives each heading its id from here and a
// `[[page#Section]]` link builds its fragment from here, so the two always agree.

export function headingId(text) {
  const plain = text.normalize('NFKD').replace(/\p{M}+/gu, '')
  return (
    plain
      .trim()
      .toLowerCase()
      .replace(/[^\p{L}\p{N}]+/gu, '-')
      .replace(/^-+|-+$/g, '') || 'heading'
  )
}

// The same rule as `split_section` in app/meta.py: a `#` between two characters that are
// not spaces opens a section, so "C# notes" and "Issue #12" are still whole titles.
export function splitSection(target) {
  const match = /^(|.*?\S)#(\S.*)$/.exec(target)
  return match ? { page: match[1], section: match[2] } : { page: target, section: '' }
}
