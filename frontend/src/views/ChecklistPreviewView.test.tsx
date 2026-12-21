import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import ChecklistPreviewView from './ChecklistPreviewView'
import * as client from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, checklist: vi.fn() }
})
vi.mock('../components/AppShell', () => ({ default: ({ children }: { children: React.ReactNode }) => <div>{children}</div> }))
vi.mock('../components/ExportButtonGroup', () => ({ default: () => null }))
vi.mock('../components/JobAction', () => ({ default: () => null }))

const checklist = vi.mocked(client.checklist)

function item(id: string, quote: string, kind?: 'requirement' | 'context') {
  return {
    checklist_item_id: id, requirement_ids: [id], source_quote: quote, source_ref: '2.4', section_title_path: [], page_refs: [56], domain_tags: [], confidence: null,
    audit_question: '', status: 'not-started', assessor_notes: '', requires_human_review: false, review_reasons: [], ...(kind ? { row_kind: kind } : {}),
  }
}

function envelope(items: ReturnType<typeof item>[]) {
  return { format: 'reqbot-checklist', format_version: '1.4', generated_at: '', generator: { tool: 'reqbot', command: '' }, document: { document_id: 'd', source_pdf: 'd.pdf' }, profile: 'cybersecurity', summary: { total_items: items.length, items_requiring_review: 0 }, items }
}

function show() {
  return render(
    <MemoryRouter initialEntries={['/checklists/dafi90-302/preview']}>
      <Routes><Route path="/checklists/:docId/preview" element={<ChecklistPreviewView />} /></Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => vi.clearAllMocks())
afterEach(cleanup)

describe('context rows in the checklist preview', () => {
  it('hides headings and examples by default, says how many, and shows them on request', async () => {
    checklist.mockResolvedValue(envelope([
      item('A', 'The IG will consolidate inspections.', 'requirement'),
      item('B', 'Agreements.', 'context'),
      item('C', 'Examples include: Climate surveys.', 'context'),
    ]) as never)
    show()
    await waitFor(() => expect(screen.getByText('The IG will consolidate inspections.')).toBeTruthy())
    expect(screen.queryByText('Agreements.')).toBeNull()
    expect(screen.getByText(/1 item/)).toBeTruthy()
    expect(screen.getByText(/2 headings and examples hidden/)).toBeTruthy()

    fireEvent.click(screen.getByLabelText('Show headings and examples'))
    expect(screen.getByText('Agreements.')).toBeTruthy()
    expect(screen.getByText('Examples include: Climate surveys.')).toBeTruthy()
    expect(screen.getByText(/3 items/)).toBeTruthy()
  })

  it('keeps the heads-up switch while it is on, even when hiding context rows removes its last match', async () => {
    const noted = { ...item('B', 'Agreements.', 'context'), heads_up: ['Check this'] }
    checklist.mockResolvedValue(envelope([item('A', 'The IG will inspect.', 'requirement'), noted]) as never)
    show()
    await waitFor(() => expect(screen.getByText('The IG will inspect.')).toBeTruthy())
    fireEvent.click(screen.getByLabelText('Show headings and examples'))
    fireEvent.click(screen.getByLabelText('Heads-up only'))
    fireEvent.click(screen.getByLabelText('Show headings and examples'))   // hide them again: nothing flagged is left
    expect(screen.getByLabelText('Heads-up only')).toBeTruthy()            // and the switch is still there to turn the filter off
    fireEvent.click(screen.getByLabelText('Heads-up only'))
    expect(screen.getByText('The IG will inspect.')).toBeTruthy()
  })

  it('shows every row, with no toggle, for an older checklist that has no row kinds', async () => {
    checklist.mockResolvedValue(envelope([item('A', 'Agreements.'), item('B', 'The IG will inspect.')]) as never)
    show()
    await waitFor(() => expect(screen.getByText('Agreements.')).toBeTruthy())
    expect(screen.getByText('The IG will inspect.')).toBeTruthy()
    expect(screen.queryByLabelText('Show headings and examples')).toBeNull()
  })
})
