import { useId } from 'react'
import { CheckCircle2, Circle, LoaderCircle, XCircle } from 'lucide-react'
import type { Readiness, ReadinessCheck } from './types'

const checks = [
  {id: 'repository', label: 'Repository'},
  {id: 'model', label: 'Model access'},
  {id: 'docker', label: 'Linux Docker'},
  {id: 'image', label: 'Local test image'},
] as const

export function isReady(readiness: Readiness | null) {
  return !!readiness && checks.every(({id}) => readiness.checks[id].status === 'ready')
}

export function ReadinessList({items, checking}: {
  items: {label: string; result?: ReadinessCheck; successLabel?: string}[]; checking: boolean
}) {
  return <ul className="readiness-list" aria-live="polite" aria-busy={checking}>{items.map(({label, result: latest, successLabel}) => {
    const result = checking ? undefined : latest
    const status = checking ? 'Checking' : result?.status === 'ready' ? successLabel ?? 'Ready'
      : result?.status === 'blocked' ? 'Blocked' : 'Not checked'
    const Icon = result?.status === 'ready' ? CheckCircle2 : result?.status === 'blocked' ? XCircle : Circle
    return <li key={label} className={result?.status}>
      <Icon size={15} aria-hidden="true" />
      <div><strong>{label}</strong>{result && <p>{result.detail}</p>}{result?.hint && <p>{result.hint}</p>}</div>
      <span>{status}</span>
    </li>
  })}</ul>
}

export function RepairReadiness({readiness, checking, disabled, onCheck, providerLabel}: {
  readiness: Readiness | null; checking: boolean; disabled: boolean; onCheck: () => void; providerLabel?: string
}) {
  const heading = useId()
  return <section className="repair-readiness" aria-labelledby={heading}>
    <div className="readiness-heading"><div><h3 id={heading}>{providerLabel ? `${providerLabel} preflight checks` : 'Preflight checks'}</h3>
      <p>Checks your setup without sending source or starting inference.</p></div>
      <button type="button" className="button secondary" disabled={disabled} onClick={onCheck}>
        {checking && <LoaderCircle size={14} className="spin" />}
        {checking ? 'Checking…' : readiness ? 'Check again' : 'Check readiness'}
      </button>
    </div>
    <ReadinessList checking={checking} items={checks.map(({id, label}) => ({label, result: readiness?.checks[id]}))} />
  </section>
}
