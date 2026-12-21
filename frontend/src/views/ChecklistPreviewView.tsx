import { useState, useEffect } from 'react'
import { useParams, useSearchParams, Link } from 'react-router-dom'
import * as api from '../api/client'
import { startQuestions } from '../api/admin'
import type { ChecklistEnvelope, ChecklistItem } from '../api/types'
import AppShell from '../components/AppShell'
import LoadingSpinner from '../components/LoadingSpinner'
import ErrorBanner from '../components/ErrorBanner'
import ChecklistTable, { isContext, needsAttention } from '../components/ChecklistTable'
import ExportButtonGroup from '../components/ExportButtonGroup'
import JobAction from '../components/JobAction'

export default function ChecklistPreviewView() {
  const { docId } = useParams<{ docId: string }>()
  const [searchParams] = useSearchParams()
  const profile = searchParams.get('profile') ?? 'cybersecurity'

  const [data, setData] = useState<ChecklistEnvelope | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [flaggedOnly, setFlaggedOnly] = useState(false)
  const [showContext, setShowContext] = useState(false) // headings and example lines stay out of the table until asked for
  const [reloadTick, setReloadTick] = useState(0) // bumped when draft questions finish, so the table shows them

  useEffect(() => {
    if (!docId) return
    setFlaggedOnly(false)
    setLoading(true)
    setError(null)
    setData(null)
    api
      .checklist({ doc_key: docId, profile })
      .then(setData)
      .catch((err: unknown) => {
        setError(err instanceof Error ? err.message : 'Failed to load checklist')
      })
      .finally(() => setLoading(false))
  }, [docId, profile, reloadTick])

  const items: ChecklistItem[] = data?.items ?? []
  const contextCount = items.filter(isContext).length
  const shownItems = showContext ? items : items.filter(i => !isContext(i))
  const displayItems = flaggedOnly ? shownItems.filter(needsAttention) : shownItems
  const flaggedCount = shownItems.filter(needsAttention).length

  return (
    <AppShell>
      <main className="max-w-full px-6 py-8 space-y-4">
        <div>
          <Link to="/checklists" className="text-sm text-blue-600 hover:underline">
            ← Back to generate
          </Link>
        </div>

        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <h1 className="text-xl font-bold text-gray-900">Checklist</h1>
            <p className="mt-1 text-xs text-gray-400 font-mono">
              {docId}
            </p>
          </div>

          {data && docId && (
            <div className="flex flex-wrap items-start gap-3">
              <JobAction
                label="Write draft audit questions"
                confirm="This asks the model to write a draft question for each row that has none yet. It can take several minutes for a long document, and rows that have not changed are reused. The questions are drafts to check before use."
                pick={jobs => jobs.find(j => j.kind === 'questions' && j.params?.doc_key === docId && (j.params?.profile ?? 'cybersecurity') === profile)}
                start={() => startQuestions(docId, profile)}
                onSucceeded={() => setReloadTick(t => t + 1)}
              />
              <ExportButtonGroup docKey={docId} profile={profile} />
            </div>
          )}
        </div>

        {loading && <LoadingSpinner />}

        {!loading && error && <ErrorBanner message={error} />}

        {!loading && !error && data && (
          <>
            <div className="flex flex-wrap items-center justify-between gap-3">
              <p className="text-sm text-gray-500">
                {shownItems.length} item{shownItems.length !== 1 ? 's' : ''}
                {contextCount > 0 && !showContext && (
                  <span className="ml-2 text-gray-400">
                    · {contextCount} heading{contextCount !== 1 ? 's' : ''} and example{contextCount !== 1 ? 's' : ''} hidden
                  </span>
                )}
                {flaggedCount > 0 && (
                  <span className="ml-2 text-amber-700">
                    · {flaggedCount} with a heads-up
                  </span>
                )}
              </p>

              {contextCount > 0 && (
                <label className="flex items-center gap-2 text-sm text-gray-600 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={showContext}
                    onChange={e => setShowContext(e.target.checked)}
                    className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                  />
                  Show headings and examples
                </label>
              )}

              {(flaggedCount > 0 || flaggedOnly) && (   // stays while the filter is on, so it can always be switched off
                <label className="flex items-center gap-2 text-sm text-gray-600 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={flaggedOnly}
                    onChange={e => setFlaggedOnly(e.target.checked)}
                    className="rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                  />
                  Heads-up only
                </label>
              )}
            </div>

            {items.length === 0 ? (
              <p className="text-sm text-gray-500 py-8 text-center">
                No requirements had sufficient provenance to generate checklist items.
              </p>
            ) : displayItems.length === 0 ? (
              <p className="text-sm text-gray-500 py-8 text-center">
                No flagged items in this checklist.
              </p>
            ) : (
              <ChecklistTable items={displayItems} />
            )}

          </>
        )}
      </main>
    </AppShell>
  )
}
