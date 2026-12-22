import { useState, useEffect } from 'react'
import { Link } from 'react-router-dom'
import { status } from '../api/client'

/**
 * Polls /api/status on mount and every 30 s.
 * Green dot = Qdrant and every model server in use are reachable; red = something is down.
 * Renders nothing until the first check completes.
 * Links to /system for the full health detail page.
 */
export default function StatusDot() {
  const [healthy, setHealthy] = useState<boolean | null>(null)
  const [label, setLabel] = useState('')

  useEffect(() => {
    function check() {
      status()
        .then(s => {
          const needed = s.ollama_needed !== false
          const others = s.connections ?? []
          const services = [
            ...(needed ? [{ name: 'Ollama', ok: s.ollama.reachable }] : []),
            ...others.map(c => ({ name: c.name, ok: c.reachable })),
            { name: 'Qdrant', ok: s.qdrant.reachable },
          ]
          const ok = services.every(x => x.ok) && !s.settings_error
          setHealthy(ok)
          const parts = services.filter(x => ok || !x.ok).map(x => `${x.name} ${x.ok ? '✓' : '✗'}`)
          if (s.settings_error) parts.push('Model settings ✗')
          setLabel(parts.join('  '))
        })
        .catch(() => {
          setHealthy(false)
          setLabel('Backend unreachable')
        })
    }
    check()
    const id = setInterval(check, 30_000)
    return () => clearInterval(id)
  }, [])

  if (healthy === null) return null

  return (
    <Link
      to="/system"
      className="flex items-center gap-2 text-sm text-gray-500 hover:text-gray-700 transition-colors"
      title={label}
    >
      <span
        className={`w-2.5 h-2.5 rounded-full shrink-0 ${healthy ? 'bg-green-500' : 'bg-red-500'}`}
      />
      <span className="hidden sm:inline">{label}</span>
    </Link>
  )
}
