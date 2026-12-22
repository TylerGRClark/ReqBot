import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import StatusDot from './StatusDot'
import * as client from '../api/client'

vi.mock('../api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, status: vi.fn() }
})

const status = vi.mocked(client.status)
const base = { ollama: { reachable: false, models: [] }, qdrant: { reachable: true, collections: [] } }
const show = () => render(<MemoryRouter><StatusDot /></MemoryRouter>)

beforeEach(() => vi.clearAllMocks())
afterEach(cleanup)

describe('the health dot', () => {
  it('is down when Ollama is down and nothing was moved, as before', async () => {
    status.mockResolvedValue(base as never)
    show()
    await waitFor(() => expect(screen.getByText('Ollama ✗')).toBeTruthy())
  })
  it('ignores Ollama when no job needs it, and names the server that is in use', async () => {
    status.mockResolvedValue({ ...base, ollama_needed: false, connections: [{ name: 'gate', host: 'h', reachable: true, message: '', jobs: [] }] } as never)
    show()
    await waitFor(() => expect(screen.getByText(/gate ✓\s+Qdrant ✓/)).toBeTruthy())
  })
  it('is down when the model server in use does not answer', async () => {
    status.mockResolvedValue({ ...base, ollama_needed: false, connections: [{ name: 'gate', host: 'h', reachable: false, message: '', jobs: [] }] } as never)
    show()
    await waitFor(() => expect(screen.getByText('gate ✗')).toBeTruthy())
  })
})
