import type { ChecklistItem } from '../api/types'
import { formatPath, refLabel } from '../utils/ui'

interface Props {
  items: ChecklistItem[]
}

// ── Cell formatters ───────────────────────────────────────────────────────────

function formatPageRefs(refs: number[]): string {
  if (refs.length === 0) return '—'
  if (refs.length === 1) return `p. ${refs[0]}`
  return `pp. ${refs[0]}–${refs[refs.length - 1]}`
}

/** The row's notes on what to double-check: the plain-English ones the server wrote (format 1.3), else the raw hints and reasons of an older saved checklist. */
function headsUp(item: ChecklistItem): string[] {
  if (item.heads_up) return item.heads_up
  return [...(item.item_flags ?? []), ...item.review_reasons.filter(r => r !== 'low-confidence')]
}

/** A heading, lead-in or example line the checklist keeps for completeness but does not count as a requirement (format 1.4). Older saved checklists have no row_kind: every row counts. */
export function isContext(item: ChecklistItem): boolean {
  return item.row_kind === 'context'
}

/** A row worth a second look: it has a heads-up note. Low confidence alone does not count (it is true of nearly every row and separates nothing). */
export function needsAttention(item: ChecklistItem): boolean {
  return headsUp(item).length > 0
}

// ── Column group headers ──────────────────────────────────────────────────────

const GROUP_HEADER_CLASS =
  'py-2 px-3 text-xs font-semibold text-gray-500 uppercase tracking-wider text-center border-b border-gray-200'

const COL_HEADER_CLASS =
  'py-2 px-3 text-xs font-medium text-gray-500 text-left bg-gray-50 border-b border-gray-200 whitespace-nowrap'

// ── Table ─────────────────────────────────────────────────────────────────────

export default function ChecklistTable({ items }: Props) {
  return (
    <div className="overflow-x-auto rounded border border-gray-200 [&::-webkit-scrollbar]:h-2 [&::-webkit-scrollbar-track]:bg-gray-100 [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-gray-300 hover:[&::-webkit-scrollbar-thumb]:bg-gray-400">
      <table className="min-w-full text-sm border-collapse">
        <thead>
          {/* Group header row */}
          <tr className="bg-gray-100 border-b border-gray-200">
            <th scope="colgroup" colSpan={5} className={`${GROUP_HEADER_CLASS} border-r border-gray-300`}>
              Locate
            </th>
            <th scope="colgroup" colSpan={3} className={`${GROUP_HEADER_CLASS} border-r border-gray-300`}>
              Ask
            </th>
            <th scope="colgroup" colSpan={2} className={`${GROUP_HEADER_CLASS} border-r border-gray-300`}>
              Record
            </th>
            <th scope="colgroup" colSpan={1} className={GROUP_HEADER_CLASS}>
              Review
            </th>
          </tr>
          {/* Column header row */}
          <tr>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[100px]`}>Ref</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[160px]`}>Section</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[72px]`}>Pages</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[150px]`}>Applies to</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[170px] border-r border-gray-200`}>Parent paragraph</th>

            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[220px]`}>Requirement</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[260px]`}>Passage</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[140px] border-r border-gray-200`}>Audit question (draft)</th>

            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[100px]`}>Status</th>
            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[140px] border-r border-gray-200`}>Notes</th>

            <th scope="col" className={`${COL_HEADER_CLASS} min-w-[200px]`}>Heads-up</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item, idx) => {
            const notes = headsUp(item)
            const flagged = notes.length > 0
            const rowBg = flagged ? 'bg-amber-50' : idx % 2 === 0 ? 'bg-white' : 'bg-gray-50/50'
            const cell = `py-3 px-3 text-gray-700 align-top ${rowBg}`
            const borderR = `${cell} border-r border-gray-200`

            return (
              <tr key={item.checklist_item_id} className="border-b border-gray-100 last:border-b-0">
                {/* Locate */}
                <td className={cell}>{refLabel(item) || '—'}</td>
                <td className={cell}>{item.section_heading || formatPath(item.section_title_path)}</td>
                <td className={`${cell} whitespace-nowrap`}>{formatPageRefs(item.page_refs)}</td>
                <td className={cell}>{item.applies_to || <span className="text-gray-400">—</span>}</td>
                <td className={borderR}>
                  {item.parent_text
                    ? <span className="break-words">{item.parent_ref ? `${item.parent_ref} ` : ''}{item.parent_text}</span>
                    : <span className="text-gray-400">—</span>}
                </td>

                {/* Ask */}
                <td className={cell}>
                  {item.source_quote
                    ? <span className="break-words">{item.source_quote}</span>
                    : <span className="break-words text-amber-700 font-medium">[MISSING SOURCE QUOTE]</span>}
                </td>
                <td className={cell}>
                  {item.passage
                    ? (
                      <details>
                        <summary className="cursor-pointer text-blue-700">Show passage</summary>
                        <pre className="mt-1 whitespace-pre-wrap break-words font-sans text-xs text-gray-600">{item.passage}</pre>
                      </details>
                    )
                    : <span className="text-gray-400">—</span>}
                </td>
                <td className={`${borderR}`}>
                  {item.audit_question || <span className="text-gray-400">—</span>}
                </td>

                {/* Record */}
                <td className={cell}>{item.status || '—'}</td>
                <td className={`${borderR}`}>
                  {item.assessor_notes || <span className="text-gray-400">—</span>}
                </td>

                {/* Review */}
                <td className={cell}>
                  {notes.length > 0
                    ? notes.map(note => <div key={note} className="text-amber-800">{note}</div>)
                    : <span className="text-gray-300">—</span>}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
