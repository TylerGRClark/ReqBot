import { useState, useEffect } from 'react'
import type { FormEvent } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { docValue } from '../utils/ui'
import * as api from '../api/client'
import type { DocsEntry } from '../api/types'
import AppShell from '../components/AppShell'
import ErrorBanner from '../components/ErrorBanner'

export default function ChecklistsView() {
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()

  const [docOptions, setDocOptions] = useState<DocsEntry[]>([])
  const [docKey, setDocKey] = useState(searchParams.get('doc') ?? '')
  const [docsError, setDocsError] = useState(false)

  useEffect(() => {
    api.docs()
      .then(d => setDocOptions(d.docs))
      .catch(() => setDocsError(true))
  }, [])

  function handleGenerate(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (!canSubmit) return
    navigate(`/checklists/${encodeURIComponent(docKey)}`)  // the profile is an internal setting (the preview falls back to the default), not something a reader picks
  }

  const canSubmit = docKey !== ''

  return (
    <AppShell>
      <main className="max-w-2xl mx-auto px-6 py-8">
        <h1 className="text-xl font-bold text-gray-900 mb-6">Generate Checklist</h1>

        {docsError && (
          <div className="mb-4">
            <ErrorBanner message="Could not load document list. Check that the API is reachable." />
          </div>
        )}

        <form onSubmit={handleGenerate} className="space-y-4">
          <div>
            <label
              className="block text-xs text-gray-500 mb-1"
              htmlFor="doc-select"
            >
              Document
            </label>
            <select
              id="doc-select"
              value={docKey}
              onChange={e => setDocKey(e.target.value)}
              className="w-full border border-gray-300 rounded px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-blue-500"
            >
              <option value="">Select document…</option>
              {docOptions.map(d => (
                <option key={d.doc_key} value={d.doc_key}>
                  {docValue(d)}
                </option>
              ))}
            </select>
          </div>

          <button
            type="submit"
            disabled={!canSubmit}
            className="bg-blue-600 hover:bg-blue-700 disabled:bg-gray-300 disabled:cursor-not-allowed text-white px-5 py-2 rounded text-sm font-medium transition-colors"
          >
            Generate
          </button>
        </form>
      </main>
    </AppShell>
  )
}
