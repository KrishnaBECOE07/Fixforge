import { CheckCircle2, Circle, LoaderCircle, XCircle } from 'lucide-react'
import type { Readiness } from './types'

const checks = [
  {id: 'repository', label: 'Repository'},
  {id: 'model', label: 'Model access'},
  {id: 'docker', label: 'Linux Docker'},
  {id: 'image', label: 'Local test image'},
] as const

export function isReady(readiness: Readiness | null) {
  return !!readiness && checks.every(({id}) => readiness.checks[id].status === 'ready')
}

export function RepairReadiness({readiness, checking, disabled, onCheck}: {
  readiness: Readiness | null; checking: boolean; disabled: boolean; onCheck: () => void
}) {
  return <section className="repair-readiness" aria-labelledby="readiness-title">
    <div className="readiness-heading"><div><h3 id="readiness-title">Preflight checks</h3>
      <p>Checks your setup without sending source or starting inference.</p></div>
      <button type="button" className="button secondary" disabled={disabled} onClick={onCheck}>
        {checking && <LoaderCircle size={14} className="spin" />}
        {checking ? 'Checking…' : readiness ? 'Check again' : 'Check readiness'}
      </button>
    </div>
    <ul className="readiness-list" aria-live="polite" aria-busy={checking}>{checks.map(({id, label}) => {
      const result = !checking ? readiness?.checks[id] : undefined
      const status = checking ? 'Checking' : result?.status === 'ready' ? 'Ready'
        : result?.status === 'blocked' ? 'Blocked' : 'Not checked'
      const Icon = result?.status === 'ready' ? CheckCircle2 : result?.status === 'blocked' ? XCircle : Circle
      return <li key={id} className={result?.status}>
        <Icon size={15} aria-hidden="true" />
        <div><strong>{label}</strong>{result && <p>{result.detail}</p>}</div>
        <span>{status}</span>
      </li>
    })}</ul>
  </section>
}
