import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import ChecklistsView from './ChecklistsView'
import * as client from '../api/client'
import * as setup from '../api/setup'

vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, docs: vi.fn(), profiles: vi.fn(), status: vi.fn() }
})

vi.mock('../api/setup', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/setup')>()
  return { ...actual, getSetupState: vi.fn() }
})

const docs = vi.mocked(client.docs)
const status = vi.mocked(client.status)
const getSetupState = vi.mocked(setup.getSetupState)
const profiles = vi.mocked(client.profiles)

function entry(key: string) {
  return { doc_key: key, source_pdf: `${key}.pdf`, path: `/p/${key}`, count: 5, mode: 'docling', run_date: '2026-10-12', profile: 'cybersecurity', skip_sections_applied: null }
}

function show() {
  return render(
    <MemoryRouter initialEntries={['/checklists']}>
      <Routes>
        <Route path="/checklists" element={<ChecklistsView />} />
        <Route path="/checklists/:docKey" element={<p>preview page</p>} />
      </Routes>
    </MemoryRouter>,
  )
}

beforeEach(() => {
  vi.clearAllMocks()
  docs.mockResolvedValue({ docs: [entry('afi17-203'), entry('dafi36-2903')], total_reqs: 10, total_docs: 2 } as never)
  profiles.mockResolvedValue({ profiles: ['cybersecurity', 'test-domain'] } as never)
  status.mockResolvedValue({ ollama: { reachable: true, models: [] }, qdrant: { reachable: true, collections: [] } } as never)
  getSetupState.mockResolvedValue({ config_file: true, needs_setup: false, questions_model: 'qwen2.5:14b' })
})
afterEach(cleanup)

describe('Generate Checklist page', () => {
  it('asks only for a document: the profile is an internal setting, not a choice', async () => {
    show()
    expect(await screen.findByText('Document')).toBeTruthy()
    expect(screen.queryByText('Profile')).toBeNull()
    expect(screen.queryByText('cybersecurity')).toBeNull()
    expect(screen.queryByText('test-domain')).toBeNull()
    expect(profiles).not.toHaveBeenCalled()
  })

  it('opens the checklist for the chosen document', async () => {
    show()
    const generate = await screen.findByRole('button', { name: 'Generate' })
    expect((generate as HTMLButtonElement).disabled).toBe(true) // nothing chosen yet
    const select = await screen.findByLabelText('Document')
    await screen.findByText(/afi17-203/)
    fireEvent.change(select, { target: { value: 'afi17-203' } })
    expect((generate as HTMLButtonElement).disabled).toBe(false)
    fireEvent.click(generate)
    expect(await screen.findByText('preview page')).toBeTruthy()
  })
})
