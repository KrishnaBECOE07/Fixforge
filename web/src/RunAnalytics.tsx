import { useId, useState } from 'react'
import type { ReactNode } from 'react'
import { Clock3, GitCompareArrows, GitPullRequest, ShieldCheck, Workflow } from 'lucide-react'
import type { InferenceProvider, ModelOutcome, OperationalMetrics, Run } from './types'

export type RunSource = 'all' | 'demo' | 'ai'

export const active = (run: Run) => ['queued', 'running', 'cancelling'].includes(run.status)
export const providerNames: Record<InferenceProvider, string> = {openai: 'OpenAI', ollama: 'Ollama'}
export const duration = (ms?: number | null) => ms == null ? '—' : ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)} s`

const count = new Intl.NumberFormat()
const percent = new Intl.NumberFormat(undefined, {style: 'percent', maximumFractionDigits: 1})

export function matchesSource(run: Run, source: RunSource) {
  return source === 'all' || (source === 'demo' ? run.provider === 'demo' : run.provider !== 'demo')
}

function Stat({label, value, detail, icon}: {label: string; value: string; detail: string; icon: ReactNode}) {
  return <article className="stat-card"><div><h3>{label}</h3>{icon}</div><strong>{value}</strong><p>{detail}</p></article>
}

export function WorkspaceOverview({runs, source, onSource, available}: {
  runs: Run[]; source: RunSource; onSource: (source: RunSource) => void; available: boolean
}) {
  const selected = runs.filter(run => matchesSource(run, source))
  const completed = selected.filter(run => !active(run))
  const verified = completed.filter(run => !!run.evidence).length
  const awaiting = completed.filter(run => run.status === 'review').length
  const timed = completed.flatMap(run => run.duration_ms == null ? [] : [run.duration_ms])
  const mean = timed.length ? timed.reduce((sum, ms) => sum + ms, 0) / timed.length : null
  const done = completed.length
  const display = (value: number) => available ? count.format(value) : '—'
  const outcomes = [
    {label: 'Verified', value: verified, tone: 'verified'},
    {label: 'Ended without evidence', value: done - verified, tone: 'unverified'},
    {label: 'In progress', value: selected.length - done, tone: 'pending'},
  ]

  return <section className="workspace-overview" aria-labelledby="overview-title">
    <div className="section-heading overview-heading">
      <div><h2 id="overview-title">Workspace overview</h2><p>Recorded runs in this local workspace.</p></div>
      <div className="source-filter filter-tabs" role="group" aria-label="Run source">
        {([['all', 'All sources'], ['demo', 'Curated demos'], ['ai', 'AI repairs']] as const).map(([value, label]) => <button key={value}
          type="button" className={source === value ? 'selected' : ''} aria-pressed={source === value} onClick={() => onSource(value)}>{label}</button>)}
      </div>
    </div>
    <div className="stats-grid" role="group" aria-label="Workspace metrics">
      <Stat label="Repair runs" value={display(selected.length)} detail={available && source === 'all'
        ? `${count.format(runs.filter(run => run.provider === 'demo').length)} curated demos · ${count.format(runs.filter(run => run.provider !== 'demo').length)} AI repairs`
        : source === 'demo' ? 'Built-in fixtures' : source === 'ai' ? 'AI repository repairs' : 'Across all sources'} icon={<Workflow size={18} />} />
      <Stat label="Verified patches" value={display(verified)} detail="Runs with sealed evidence" icon={<ShieldCheck size={18} />} />
      <Stat label="Awaiting approval" value={display(awaiting)} detail="Ready for a human decision" icon={<GitPullRequest size={18} />} />
      <Stat label="Verified run rate" value={available && done ? percent.format(verified / done) : '—'}
        detail={available && done ? `${count.format(verified)} of ${count.format(done)} finished runs verified` : 'Calculated from finished runs'} icon={<GitCompareArrows size={18} />} />
    </div>
    {available && selected.length > 0 && <div className="overview-insights panel">
      <div className="outcome-distribution">
        <h3>Run outcomes</h3>
        <div className="outcome-track" aria-hidden="true">{outcomes.filter(entry => entry.value > 0).map(entry =>
          <span key={entry.tone} className={entry.tone} style={{flexGrow: entry.value}} />)}</div>
        <ul className="outcome-legend">{outcomes.map(entry => <li key={entry.tone}>
          <span className={`outcome-dot ${entry.tone}`} aria-hidden="true" /><strong>{count.format(entry.value)}</strong> {entry.label}
        </li>)}</ul>
      </div>
      <div className="run-timing"><Clock3 size={17} aria-hidden="true" /><div><h3>Average run time</h3><strong>{duration(mean)}</strong>
        <small>{timed.length ? `${count.format(timed.length)} timed of ${count.format(done)} finished` : 'Timing unavailable'}</small></div></div>
    </div>}
  </section>
}

const failureLabels: Record<string, string> = {
  setup: 'Source or Docker setup', baseline: 'Baseline', proposal: 'Proposal', reproduction: 'Reproduction',
  verification: 'Verification', evidence: 'Evidence', interrupted: 'Interrupted', unknown: 'Unclassified',
  provider_timeout: 'Provider timeout', test_timeout: 'Test timeout',
}

export function Operations({metrics}: {metrics: OperationalMetrics}) {
  const rate = (value: number | null) => value === null ? '—' : percent.format(value / 100)
  const rows = [
    ['Repair success', rate(metrics.repair_success_rate), `${metrics.verified} of ${metrics.completed} completed repairs verified`],
    ['Repair duration', duration(metrics.mean_repair_ms), `p50 ${duration(metrics.p50_repair_ms)} · p95 ${duration(metrics.p95_repair_ms)}`],
    ['Queue wait', duration(metrics.mean_queue_wait_ms), `${metrics.queued_runs_measured} measured runs`],
    ['Model timeouts', rate(metrics.model_timeout_rate), `${metrics.model_timeouts} of ${metrics.model_requests} requests`],
    ['Verification failures', rate(metrics.verification_failure_rate), `${metrics.verification_failures} of ${metrics.verification_checks} checks`],
    ['Job retries', rate(metrics.retry_rate), `${metrics.retried_runs} of ${metrics.started_runs} started runs · ${metrics.candidate_retries} candidate retries`],
    ['Docker time', duration(metrics.docker_execution_ms), `${metrics.docker_checks} isolated checks`],
    ['Tokens', count.format(metrics.total_tokens), `${metrics.token_usage_samples} usage records`],
    ['GitHub publication failures', count.format(metrics.github_publication_failures), `${metrics.github_publication_attempts} attempts`],
  ]
  return <section className="workspace-overview" aria-labelledby="operations-title">
    <div className="section-heading"><div><h2 id="operations-title">Operational metrics</h2><p>Across the local workspace</p></div></div>
    <dl className="panel repository-facts">{rows.map(([label, value, detail]) => <div key={label} className="setting-row">
      <dt>{label}</dt><dd>{value}<small>{detail}</small></dd>
    </div>)}</dl>
  </section>
}

const modelKey = (provider: Run['provider'], model: string | null, author: ModelOutcome['regression_origin']) => JSON.stringify([provider, model, author])

export function ModelOutcomes({outcomes, runs, loading}: {outcomes: ModelOutcome[] | undefined; runs: Run[]; loading: boolean}) {
  const providerId = useId()
  const authorId = useId()
  const [provider, setProvider] = useState('all')
  const [author, setAuthor] = useState('all')
  const rows = outcomes?.filter(row => (provider === 'all' || row.provider === provider) && (author === 'all' || row.regression_origin === author))
  const usageByModel = new Map<string, {tokens: number; recorded: number}>()
  for (const run of runs) {
    const usage = run.provider_record?.usage
    if (run.provider === 'demo' || usage == null) continue
    const key = modelKey(run.provider, run.provider_record?.model || run.reviewed_model || null, 'supplied_regression' in run ? 'operator' : 'model')
    const total = usageByModel.get(key) ?? {tokens: 0, recorded: 0}
    total.tokens += usage.total_tokens
    total.recorded += 1
    usageByModel.set(key, total)
  }

  return <section className="model-outcomes" aria-labelledby="model-outcomes-title">
    <div className="section-heading"><div><h2 id="model-outcomes-title">Local model outcomes</h2>
      <p>Compare recorded AI runs by model and regression author. A run reaches review after all verification gates pass.</p></div></div>
    <div className="table-panel">
      {!!outcomes?.length && <div className="table-toolbar model-filters">
        <label htmlFor={providerId}>Provider<select id={providerId} value={provider} onChange={e => setProvider(e.target.value)}>
          <option value="all">All providers</option>{Object.entries(providerNames).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select></label>
        <label htmlFor={authorId}>Regression author<select id={authorId} value={author} onChange={e => setAuthor(e.target.value)}>
          <option value="all">Any author</option><option value="model">Model</option><option value="operator">Operator</option>
        </select></label>
      </div>}
      {loading ? <p className="loading-row" role="status">Loading local model runs…</p>
        : outcomes === undefined ? <div className="empty"><h3>Model outcomes unavailable</h3><p>Waiting for metrics from the local engine.</p></div>
        : outcomes.length === 0 ? <div className="empty"><h3>No AI runs yet</h3><p>Start an AI repository repair to record model outcomes.</p></div>
        : !rows?.length ? <div className="empty"><h3>No matching model runs</h3><p>Choose another provider or regression author.</p></div>
        : <div className="table-scroll" tabIndex={0} role="region" aria-label="Model outcomes table">
          <table className="model-outcomes-table" aria-labelledby="model-outcomes-title">
            <thead><tr><th scope="col">Provider and model</th><th scope="col">Regression author</th>
              <th scope="col">Reached review</th><th scope="col">In progress</th><th scope="col">Stopped</th>
              <th scope="col">Run time</th><th scope="col">Recorded tokens</th></tr></thead>
            <tbody>{rows.map(row => {
              const key = modelKey(row.provider, row.model, row.regression_origin)
              const usage = usageByModel.get(key)
              return <tr key={key}>
                <th scope="row">{providerNames[row.provider] || row.provider}<small>{row.model ?? 'Model unrecorded'}</small></th>
                <td>{row.regression_origin === 'operator' ? 'Operator' : 'Model'}</td>
                <td>{row.completed ? <><strong>{row.reached_review} of {row.completed}</strong><span className="model-progress" aria-hidden="true">
                  <span style={{width: `${100 * row.reached_review / row.completed}%`}} /></span></> : '—'}</td>
                <td>{row.in_progress}</td>
                <td>{Object.keys(row.failures).length ? <ul>{Object.entries(row.failures).map(([category, n]) =>
                  <li key={category}>{n} {failureLabels[category] ?? 'Unclassified'}</li>)}</ul> : '—'}</td>
                <td>{row.timed_runs ? <><span>p50 {duration(row.p50_duration_ms)}</span>
                  <small>p95 {duration(row.p95_duration_ms)} · {row.timed_runs} timed</small></> : '—'}</td>
                <td>{usage ? <><strong>{count.format(usage.tokens)}</strong><small>{usage.recorded} of {row.completed + row.in_progress} runs</small></> : '—'}</td>
              </tr>
            })}</tbody>
          </table>
        </div>}
    </div>
  </section>
}
