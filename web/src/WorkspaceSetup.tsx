import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import { ArrowRight, CheckCircle2, Copy, FlaskConical, Layers3, LoaderCircle, Play, Plus, RefreshCw, ShieldCheck, Terminal } from 'lucide-react'
import { api } from './api'
import { RepairReadiness, ReadinessList } from './RepairReadiness'
import { providerNames } from './RunAnalytics'
import type { Config, Diagnostics, InferenceProvider, Readiness, RepositoryStatus, Run } from './types'

function Setting({label, children}: {label: string; children: ReactNode}) {
  return <div className="setting-row"><dt>{label}</dt><dd>{children}</dd></div>
}

function CommandExample({command}: {command: string}) {
  const [message, setMessage] = useState('')
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(command)
      setMessage('Copied')
    } catch {
      setMessage('Clipboard unavailable. Select the command to copy it manually.')
    }
  }
  return <div className="setup-command">
    <div><pre tabIndex={0}><code>{command}</code></pre>
      <button type="button" className="icon-button" aria-label={`Copy ${command.startsWith('docker') ? 'Docker command' : 'repository configuration'}`}
        title="Copy command" onClick={() => {void copy()}}><Copy size={15} /></button></div>
    <span role="status">{message}</span>
  </div>
}

function RepositoryCard({repository, runs, provider, onNewRepair}: {
  repository: RepositoryStatus; runs: Run[]; provider: InferenceProvider; onNewRepair: () => void
}) {
  const [inspection, setInspection] = useState(false)
  const [readiness, setReadiness] = useState<Readiness | null>(null)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const {source, github} = repository
  const checkout = readiness?.checks.repository ?? repository.readiness
  const history = runs.filter(run => run.provider !== 'demo' && run.repository_id === repository.id)
  const runInspection = async () => {
    setInspection(true)
    setChecking(true)
    setReadiness(null)
    setError('')
    try {
      setReadiness(await api<Readiness>('/repair-preflight', {repository_id: repository.id, provider}))
    } catch (exc) {
      setError((exc as Error).message)
    } finally {
      setChecking(false)
    }
  }

  return <article className="panel repository-card">
    <header className="repository-card-heading">
      <span className="issue-icon"><Layers3 size={19} /></span>
      <div><h3>{repository.id}</h3><p>Python · Docker</p></div>
      <span className="status">Registered</span>
    </header>
    <dl className="repository-facts">
      <Setting label="Branch">{source?.kind === 'git' ? source.branch ? <code>{source.branch}</code> : 'Detached HEAD' : '—'}</Setting>
      <Setting label="Source revision">{source?.commit ? <code title={source.commit}>{source.commit.slice(0, 12)}</code>
        : source?.kind === 'directory' ? 'Directory snapshot' : source ? 'No commit yet' : 'Unavailable'}</Setting>
      <Setting label="GitHub mapping">{github ? <><code>{github.repo}</code><small>Base {github.base}</small></> : 'Setup required'}</Setting>
      <Setting label="Python files">{repository.python_files ?? '—'}</Setting>
      <Setting label="Checkout readiness"><span className={`status ${checkout.status === 'ready' ? 'approved' : 'failed'}`}>
        {checkout.status === 'ready' ? 'Ready' : 'Blocked'}</span></Setting>
      <Setting label="Repair history">{history.length} {history.length === 1 ? 'run' : 'runs'}</Setting>
      <Setting label="Working tree">{source?.dirty == null ? '—' : source.dirty ? 'Modified' : 'Clean'}</Setting>
    </dl>
    <div className="repository-actions">
      {!inspection && <button className="button secondary" type="button" onClick={() => {void runInspection()}}>
        <ShieldCheck size={15} />Check readiness
      </button>}
      <button className="button primary" type="button" onClick={onNewRepair}><Plus size={16} />New repair</button>
    </div>
    {inspection && <div className="repository-inspection">
      <RepairReadiness readiness={readiness} checking={checking} disabled={checking} onCheck={() => {void runInspection()}}
        providerLabel={providerNames[provider]} />
      {error && <p className="form-warning" role="alert">Readiness check unavailable. {error}</p>}
    </div>}
    <details className="repository-history">
      <summary>View details and repair history</summary>
      <p>{checkout.detail}</p>
      {history.length > 0 ? <ul>{history.slice(0, 5).map(run => <li key={run.id}>
        <a href={`#repair/${run.id}`}>{run.title}<ArrowRight size={13} aria-hidden="true" /></a>
        <span>{run.evidence ? 'Evidence sealed' : run.status === 'failed' ? 'Stopped' : 'In progress'}</span>
      </li>)}</ul> : <p>No recorded AI repairs for this checkout.</p>}
    </details>
  </article>
}

export function RepositoryWorkspace({runs, provider, onNewRepair}: {
  runs: Run[]; provider: InferenceProvider; onNewRepair: (id: string) => void
}) {
  const [rows, setRows] = useState<RepositoryStatus[]>([])
  const [refresh, setRefresh] = useState(0)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  useEffect(() => {
    let current = true
    api<RepositoryStatus[]>('/repositories').then(next => {if (current) setRows(next)})
      .catch(exc => {if (current) setError((exc as Error).message)})
      .finally(() => {if (current) setLoading(false)})
    return () => {current = false}
  }, [refresh])

  return <>
    <section aria-labelledby="registered-title">
      <div className="section-heading repository-section-heading"><div><h2 id="registered-title">Registered repositories{rows.length > 0 && <span className="count-chip">{rows.length}</span>}</h2>
        <p>Inspect the checkout and its recorded AI repairs.</p></div>
        <button className="button secondary" type="button" disabled={loading} onClick={() => {setLoading(true); setError(''); setRefresh(value => value + 1)}}>
          <RefreshCw size={15} className={loading ? 'spin' : undefined} />{loading ? 'Refreshing…' : 'Refresh metadata'}
        </button>
      </div>
      {error && <p className="form-warning" role="alert">Could not read repository metadata. {error}</p>}
      {rows.length > 0 ? <div className="repository-grid">{rows.map(repo => <RepositoryCard key={`${repo.id}-${provider}`} repository={repo}
        runs={runs} provider={provider} onNewRepair={() => onNewRepair(repo.id)} />)}</div>
        : !error && <div className="panel">{loading ? <p className="loading-row" role="status">Reading registered checkouts…</p>
          : <div className="empty"><h3>No registered repositories</h3><p>Add a checkout using the setup below, then restart FixForge.</p></div>}</div>}
    </section>
    <section className="repository-setup" aria-labelledby="setup-title">
      <div className="section-heading"><h2 id="setup-title">Repository setup</h2></div>
      <div className="setup-panel"><Layers3 size={19} /><div><h3>Register a checkout</h3>
        <p>Put this example in .env, replace the ID and path, then restart FixForge.</p>
        <CommandExample command={'FIXFORGE_REPOSITORIES={"my-api":"C:/dev/my-api"}'} /></div></div>
      <div className="setup-panel"><Terminal size={19} /><div><h3>Prepare Linux Docker</h3>
        <p>Start Docker Desktop with Linux containers and pull the configured test image. This is the default image.</p>
        <CommandExample command="docker pull python:3.11-slim" /></div></div>
      <div className="setup-panel"><FlaskConical size={19} /><div><h3>Set up inference</h3>
        <p>Use Ollama for local inference without paid API credits. Start Ollama with cloud features disabled and pull the configured model.</p>
        <a href="https://github.com/KrishnaBECOE07/Fixforge#run-ollama-locally" target="_blank" rel="noreferrer">Ollama setup guide</a>
      </div></div>
    </section>
  </>
}

const diagnosticLabels = [
  ['engine', 'Backend engine', 'Connected'], ['repository', 'Registered repository'], ['docker', 'Linux Docker'],
  ['image', 'Docker test image'], ['openai', 'OpenAI model access'], ['ollama', 'Ollama model access'],
  ['publishing', 'GitHub publishing', 'Read access'],
] as const

export function WorkspaceSettings({config, connected}: {config: Config | null; connected: boolean | null}) {
  const [selection, setSelection] = useState<string>()
  const [checking, setChecking] = useState(false)
  const [report, setReport] = useState<Diagnostics | null>(null)
  const [error, setError] = useState('')
  const repository = selection ?? config?.repositories[0] ?? ''
  const diagnose = async () => {
    setChecking(true)
    setReport(null)
    setError('')
    try {
      setReport(await api<Diagnostics>('/system-diagnostics', {repository_id: repository || null}))
    } catch (exc) {
      setError((exc as Error).message)
    } finally {
      setChecking(false)
    }
  }
  return <>
    <section className="panel system-diagnostics" aria-labelledby="diagnostics-title">
      <div className="panel-heading"><h2 id="diagnostics-title"><Terminal size={18} />System diagnostics</h2></div>
      <div className="diagnostics-content">
        <p>Check the selected checkout, both model providers, Docker, and read access to the GitHub target.</p>
        <div className="diagnostics-actions">
          {!!config?.repositories.length && <label>Repository <select value={repository} disabled={checking} onChange={event => {
            setSelection(event.target.value); setReport(null); setError('')
          }}>{config.repositories.map(id => <option key={id} value={id}>{id}</option>)}</select></label>}
          <button className="button primary" type="button" disabled={checking} onClick={() => {void diagnose()}}>
            {checking ? <LoaderCircle size={15} className="spin" /> : <Play size={15} />}{checking ? 'Running checks…' : 'Run system diagnostics'}
          </button>
        </div>
        <ReadinessList checking={checking} items={diagnosticLabels.map(([id, label, successLabel]) => ({label, successLabel,
          result: id === 'engine' && connected === false ? {status: 'blocked', detail: 'The local engine is disconnected.'}
            : report?.checks[id] ?? (id === 'engine' && connected ? {status: 'ready', detail: 'The local engine is responding.'} : undefined),
        }))} />
        {error && <p className="form-warning" role="alert">Diagnostics unavailable. {error}</p>}
      </div>
    </section>
    <div className="settings-grid">
      <section className="panel"><div className="panel-heading"><h2>Engine configuration</h2><Terminal size={18} /></div><dl>
        <Setting label="Edition">Local-first · v{config?.version ?? '0.2.0'}</Setting>
        <Setting label="Default provider">{config ? providerNames[config.ai_provider] : 'Loading…'}</Setting>
        <Setting label="Default model">{config?.model ?? '—'}</Setting>
        <Setting label="AI output ceiling">{config?.limits ? `${config.limits.output_tokens.toLocaleString()} tokens` : '—'}</Setting>
        <Setting label="Provider request timeout">{config?.limits ? `${config.limits.provider_timeout_seconds} seconds` : '—'}</Setting>
        <Setting label="GitHub issue access">{config?.github_app_install_url
          ? <a href={config.github_app_install_url} target="_blank" rel="noreferrer">Install GitHub App</a>
          : config?.github_configured ? 'Token configured' : 'Public issues only'}</Setting>
        <Setting label="Registered repositories">{config?.repositories.length ?? '—'}</Setting>
      </dl></section>
      <section className="panel"><div className="panel-heading"><h2>Repair policy</h2><ShieldCheck size={18} /></div>
        {['Human approval is required for the exact patch.', 'Existing tests are preserved.', 'Each patch may edit up to five production files.',
          'Repository tests run in Docker with networking disabled.', 'Publishing a draft PR requires explicit confirmation. Maintainers merge on GitHub.']
          .map(rule => <div className="policy-row" key={rule}><CheckCircle2 size={15} />{rule}</div>)}
      </section>
    </div>
  </>
}
