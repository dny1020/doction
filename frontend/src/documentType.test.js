import { describe, expect, it } from 'vitest'
import { documentType, withDocumentType } from './documentType.js'
import { filterGraph } from './graphFilters.js'

describe('human edits preserve document data', () => {
  it('changes only type while preserving metadata and Markdown', () => {
    const original = '---\ntags: [ops]\nowner: ana\ntype: Service\n---\n\n# Body\ntext'
    const changed = withDocumentType(original, 'Project')
    expect(changed).toBe(original.replace('type: Service', 'type: Project'))
    expect(documentType(changed)).toBe('Project')
    expect(withDocumentType(changed, '')).toContain('owner: ana\n---\n\n# Body')
  })
  it('does not confuse horizontal rules with frontmatter', () => {
    const body = '# Body\n\n---\ntext'
    expect(withDocumentType(body, 'Runbook')).toBe('---\ntype: Runbook\n---\n\n' + body)
  })
})

describe('graph exploration', () => {
  it('filters and focuses without mutating the server graph', () => {
    const data = {
      nodes: ['a', 'b', 'c'].map((slug) => ({ slug })),
      edges: [
        { source: 'a', target: 'b' },
        { source: 'b', target: 'c', origin: 'typed' },
      ],
    }
    expect(filterGraph(data, 'typed', 'a').nodes.map((n) => n.slug)).toEqual(['a'])
    expect(filterGraph(data, 'all', 'b').edges).toHaveLength(2)
    expect(filterGraph(data, 'wikilink').edges).toHaveLength(1)
    expect(data.nodes).toHaveLength(3)
  })
})
