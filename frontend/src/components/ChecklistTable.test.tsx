import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import ChecklistTable, { needsAttention } from './ChecklistTable'
import type { ChecklistItem } from '../api/types'

afterEach(cleanup)

const base: ChecklistItem = {
  checklist_item_id: 'CHK-1',
  requirement_ids: ['REQ-1'],
  source_quote: 'Provide a representative to the working group when requested.',
  source_ref: '2.9.2',
  section_title_path: ['ROLES AND RESPONSIBILITIES', '2.9. AF/A4'],
  page_refs: [11],
  domain_tags: [],
  confidence: 0.6,
  audit_question: '',
  status: 'not-started',
  assessor_notes: '',
  requires_human_review: true,
  review_reasons: ['low-confidence'],
}

describe('needsAttention', () => {
  it('ignores low confidence alone', () => {
    expect(needsAttention(base)).toBe(false)
  })
  it('is true for a specific hint or a reason other than low confidence', () => {
    expect(needsAttention({ ...base, item_flags: ['table_fragment'] })).toBe(true)
    expect(needsAttention({ ...base, review_reasons: ['low-confidence', 'missing-source-ref'] })).toBe(true)
  })
  it('trusts the heads-up notes the server wrote when there are any, even an empty list', () => {
    expect(needsAttention({ ...base, heads_up: [], item_flags: ['table_fragment'] })).toBe(false)
    expect(needsAttention({ ...base, heads_up: ["Doesn't say who must do this"] })).toBe(true)
  })
})

describe('ChecklistTable heads-up and trace columns', () => {
  it('shows the plain-English heads-up notes, one per line', () => {
    render(<ChecklistTable items={[{ ...base, heads_up: ["Doesn't say who must do this", 'From a table; check the full row'] }]} />)
    expect(screen.getByText('Heads-up')).toBeTruthy()
    expect(screen.getByText("Doesn't say who must do this")).toBeTruthy()
    expect(screen.getByText('From a table; check the full row')).toBeTruthy()
  })

  it('leaves out the trace, check and confidence columns', () => {
    render(<ChecklistTable items={[{ ...base, domain_tags: ['x'], confidence: 0.9, item_flags: ['table_fragment'], heads_up: ['From a table; check the full row'] }]} />)
    for (const header of ['Item ID', 'Req IDs', 'Conf.', 'Tags', 'Check', 'Reasons', 'Trace', 'Verify']) {
      expect(screen.queryByText(header)).toBeNull()
    }
    expect(screen.queryByText('CHK-1')).toBeNull()
    expect(screen.queryByText('REQ-1')).toBeNull()
  })
})

describe('ChecklistTable audit layout', () => {
  it('shows the applies-to heading, the passage and the hints, with no Flag column', () => {
    render(
      <ChecklistTable
        items={[{ ...base, applies_to: 'AF/A4', parent_ref: '2.9', parent_text: 'Chief, Logistics (AF/A4).', passage: 'Lead-in:\n>> Provide a representative <<', item_flags: ['no_stated_actor'] }]}
      />,
    )
    expect(screen.getAllByText('AF/A4').length).toBeGreaterThan(0)
    expect(screen.getByText('2.9 Chief, Logistics (AF/A4).')).toBeTruthy()
    expect(screen.getByText('Show passage')).toBeTruthy()
    expect(screen.getByText('no_stated_actor')).toBeTruthy()
    expect(screen.queryByText('Flag')).toBeNull()
    expect(screen.queryByText('low-confidence')).toBeNull()
  })

  it('shows text ahead of the first numbered paragraph as "Opening pages"', () => {
    render(<ChecklistTable items={[{ ...base, source_ref: '', citation: 'Front matter' }]} />)
    expect(screen.getByText('Opening pages')).toBeTruthy()
    expect(screen.queryByText('Front matter')).toBeNull()
  })

  it('renders an item with a null confidence and without the new fields', () => {
    render(<ChecklistTable items={[{ ...base, confidence: null }]} />)
    expect(screen.getByText('2.9.2')).toBeTruthy()
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })
})
