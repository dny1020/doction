export const DOCUMENT_TYPES = [
  'Project',
  'Service',
  'Runbook',
  'Incident',
  'Decision',
  'Conversation',
  'Person',
  'Event',
  'Task',
  'Concept',
  'Research',
]
export function documentType(content) {
  return (
    content
      .match(/^---\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)/)?.[0]
      .match(/^type:\s*([^\r\n]*)/m)?.[1]
      ?.trim()
      .replace(/^['"]|['"]$/g, '') || ''
  )
}
export function withDocumentType(content, type) {
  const front = content.match(/^---\r?\n[\s\S]*?\r?\n---(?:\r?\n|$)/)?.[0]
  if (!front) return type ? `---\ntype: ${type}\n---\n\n${content}` : content
  const changed = /^type:/m.test(front)
    ? front.replace(/^type:[^\r\n]*\r?\n/m, type ? `type: ${type}\n` : '')
    : front.replace(/^---\r?\n/, `---\ntype: ${type}\n`)
  return changed + content.slice(front.length)
}

// Eleven types share five colours, grouped by what the page is for; the label tells them apart.
const TONES = {
  service: 'blue',
  project: 'teal',
  person: 'teal',
  conversation: 'teal',
  runbook: 'amber',
  task: 'amber',
  decision: 'violet',
  concept: 'violet',
  research: 'violet',
  incident: 'red',
  event: 'red',
}
export function tone(type) {
  return TONES[(type || '').toLowerCase()] || 'none'
}
