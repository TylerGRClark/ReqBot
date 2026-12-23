import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import ResultCard from './ResultCard'

afterEach(cleanup)

const result = { requirement_id: 'REQ-1', score: 0.5, source_quote: 'Units will report.', source_ref: '1.1', source_pdf: 'pub.pdf', description: '', domain_tags: [] }
const show = (extra = {}) => render(<MemoryRouter><ResultCard result={{ ...result, ...extra } as never} index={1} /></MemoryRouter>)

describe('the memorandum note on a search result', () => {
  it('is shown when the result carries one', () => {
    show({ memo_note: 'May be superseded: the guidance memorandum (p. 3) rewrites paragraph 1.1.' })
    expect(screen.getByText(/May be superseded.*1\.1/)).toBeTruthy()
  })
  it('is absent otherwise', () => {
    show()
    expect(screen.queryByText(/superseded/)).toBeNull()
  })
})
