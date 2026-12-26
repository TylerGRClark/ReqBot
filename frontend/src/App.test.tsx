import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from './App'
import * as client from './api/client'
import * as admin from './api/admin'
import * as setup from './api/setup'

vi.mock('./api/client', async importOriginal => {
  const actual = await importOriginal<typeof import('./api/client')>()
  return { ...actual, docs: vi.fn(), status: vi.fn() }
})
vi.mock('./api/admin', async importOriginal => {
  const actual = await importOriginal<typeof import('./api/admin')>()
  return { ...actual, getAccess: vi.fn(), listJobs: vi.fn() }
})
vi.mock('./api/setup', async importOriginal => {
  const actual = await importOriginal<typeof import('./api/setup')>()
  return { ...actual, getSetupState: vi.fn() }
})

beforeEach(() => {
  vi.mocked(client.docs).mockResolvedValue({ docs: [], total_reqs: 0, total_docs: 0 } as never)
  vi.mocked(client.status).mockResolvedValue({ ollama: { reachable: true, models: [] }, qdrant: { reachable: true, collections: [] } } as never)
  vi.mocked(admin.getAccess).mockResolvedValue('unconfigured')
  vi.mocked(admin.listJobs).mockResolvedValue({ jobs: [], running: null, queued: 0 })
  vi.mocked(setup.getSetupState).mockResolvedValue({ config_file: true, needs_setup: false, questions_model: 'q' })
})
afterEach(() => {
  cleanup()
  window.history.pushState({}, '', '/')
})

describe('the Library used to be the Corpus', () => {
  it('sends an old /corpus address to /library', async () => {
    window.history.pushState({}, '', '/corpus')
    render(<App />)
    await waitFor(() => expect(window.location.pathname).toBe('/library'))
  })

  it('sends an old document address to the same document under /library', async () => {
    window.history.pushState({}, '', '/corpus/test-policy-99-1')
    render(<App />)
    await waitFor(() => expect(window.location.pathname).toBe('/library/test-policy-99-1'))
  })

  it('sends the older /docs bookmark to /library', async () => {
    window.history.pushState({}, '', '/docs')
    render(<App />)
    await waitFor(() => expect(window.location.pathname).toBe('/library'))
  })
})

describe('getting around the page', () => {
  it('sends the front address to Search', async () => {
    window.history.pushState({}, '', '/')
    render(<App />)
    await waitFor(() => expect(window.location.pathname).toBe('/search'))
  })

  it('follows the menu links and the browser Back button', async () => {
    window.history.pushState({}, '', '/search')
    render(<App />)
    const user = userEvent.setup()
    for (const [name, path] of [['Compare', '/compare'], ['Library', '/library'], ['Checklists', '/checklists'], ['Search', '/search']]) {
      await user.click(screen.getAllByRole('link', { name })[0])
      expect(window.location.pathname).toBe(path)
    }
    window.history.back()
    await waitFor(() => expect(window.location.pathname).toBe('/checklists'))
  })

  it('shows the not-found page for an unknown address', async () => {
    window.history.pushState({}, '', '/no-such-page')
    render(<App />)
    expect(await screen.findByText(/not found/i)).toBeTruthy()
  })
})
