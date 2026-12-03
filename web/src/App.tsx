import { useCallback, useEffect, useRef, useState } from 'react'
import type { FormEvent, ReactNode } from 'react'
import { ArrowDownToLine, ArrowLeft, ArrowRight, ArrowUpRight, BookOpen, Braces, Check,
  CheckCircle2, ChevronDown, ChevronRight, Circle, CircleDot, Clock3, Code2,
  Copy, FileCode2, Fingerprint, FlaskConical, GitBranch, GitCompareArrows,
  GitPullRequest, Layers3, LoaderCircle, LockKeyhole, Monitor, Moon, Play, Plus,
  Search, Settings2, ShieldCheck, Sparkles, Sun, Terminal, Workflow, X, XCircle } from 'lucide-react'
import { api } from './api'
import { active, duration, matchesSource, ModelOutcomes, Operations, providerNames, WorkspaceOverview } from './RunAnalytics'
import type { RunSource } from './RunAnalytics'
import { isReady, RepairReadiness } from './RepairReadiness'
import { PublishedEvaluation } from './PublishedEvaluation'
import { GitHubPublication, publicationBlock, publicationLabel } from './GitHubPublication'
import type { PublicationPhase } from './GitHubPublication'
import { RepositoryWorkspace, WorkspaceSettings } from './WorkspaceSetup'
import { applyTheme, colorSchemeQuery, readTheme, saveTheme } from './theme'
import type { Theme } from './theme'
import type { Change, Check as TestCheck, Config, Fixture, InferenceProvider, Metrics, Publication, Readiness,
  Run, SourcePreview } from './types'

type Page = 'runs' | 'benchmarks' | 'repositories' | 'settings' | 'guide'
const statusNames: Record<string, string> = {queued: 'Queued', running: 'In progress', cancelling: 'Cancelling', cancelled: 'Cancelled',
  review: 'Ready for review', approved: 'Approved', rejected: 'Rejected', failed: 'Stopped'}
const shortTime = (value: string) => new Date(value).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
const dateTime = new Intl.DateTimeFormat(undefined, {month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'})

function readRoute(): {page: Page; runId: string | null} {
  const hash = window.location.hash.slice(1)
  const repair = /^repair\/([a-f0-9]{12})$/.exec(hash)
  if (repair) return {page: 'runs', runId: repair[1]}
  return {page: ['runs', 'benchmarks', 'repositories', 'settings', 'guide'].includes(hash) ? hash as Page : 'runs', runId: null}
}

function Brand() {
  return <div className="brand"><span className="brand-mark"><Braces size={21} strokeWidth={2.4} /></span><span>FixForge</span></div>
}

const workspacePages = [
  {id: 'runs', label: 'Workbench', icon: Workflow},
  {id: 'repositories', label: 'Repositories', icon: Layers3},
  {id: 'benchmarks', label: 'Benchmark lab', icon: FlaskConical},
] as const

const resourcePages = [
  {id: 'guide', label: 'Field guide', icon: BookOpen},
  {id: 'settings', label: 'Settings', icon: Settings2},
] as const

const themes = [
  {id: 'light', label: 'Light theme', icon: Sun},
  {id: 'dark', label: 'Dark theme', icon: Moon},
  {id: 'system', label: 'System theme', icon: Monitor},
] as const

function ThemeControl({theme, onChange}: {theme: Theme; onChange: (theme: Theme) => void}) {
  return <div className="theme-control" role="group" aria-label="Appearance">
    {themes.map(({id, label, icon: Icon}) => <button key={id} type="button" title={label}
      aria-label={label} aria-pressed={theme === id} onClick={() => onChange(id)}>
      <Icon size={16} aria-hidden="true" />
    </button>)}
  </div>
}

function SampleRepair({disabled, onStart}: {disabled: boolean; onStart: () => void}) {
  return <section className="hero-panel" aria-labelledby="sample-title">
    <div className="hero-copy">
      <div className="hero-kicker"><FlaskConical size={15} /> Sample repair</div>
      <h2 id="sample-title">Verify a Python repair</h2>
      <p>Run a payment bug through four gates, then inspect the patch and test logs.</p>
      <button className="button hero-action" disabled={disabled} onClick={onStart}>
        <Play size={16} />Run sample repair<ArrowRight size={16} />
      </button>
      <span className="demo-caption">Runs locally without an API key.</span>
    </div>
    <div className="sample-preview">
      <div className="sample-header"><span><FileCode2 size={17} />payments.py</span><span className="sample-additions">+2 lines</span></div>
      <div className="sample-code" aria-label="Sample patch for a zero-value payment">
        <div className="sample-change"><span aria-hidden="true">+</span><code>if amount == 0:</code></div>
        <div className="sample-change"><span aria-hidden="true">+</span><code>{'    return 0.0'}</code></div>
        <div><span aria-hidden="true">&nbsp;</span><code>return fee / amount</code></div>
      </div>
      <div className="sample-result"><span className="sample-shield"><ShieldCheck size={19} /></span>
        <div><strong>Four verification gates</strong><small>Baseline · Regression · Patch · Replay</small></div>
      </div>
    </div>
  </section>
}
function Status({run}: {run: Run}) {
  const Icon = run.status === 'review' ? GitPullRequest : run.status === 'approved' ? CheckCircle2 : run.status === 'failed' || run.status === 'rejected' ? XCircle : active(run) ? LoaderCircle : Circle
  return <span className={`status ${run.status}`}><Icon size={13} className={active(run) ? 'spin' : ''} />{statusNames[run.status] || run.status}</span>
}
function Empty({icon, title, children}: {icon: ReactNode; title: string; children: ReactNode}) {
  return <div className="empty"><div className="empty-icon">{icon}</div><h3>{title}</h3><p>{children}</p></div>
}

export default function App() {
  const [theme, setTheme] = useState<Theme>(readTheme)
  const [page, setPage] = useState<Page>(() => readRoute().page)
  const [runs, setRuns] = useState<Run[]>([])
  const [fixtures, setFixtures] = useState<Fixture[]>([])
  const [config, setConfig] = useState<Config | null>(null)
  const [metrics, setMetrics] = useState<Metrics | null>(null)
  const [selected, setSelected] = useState<Run | null>(null)
  const [modal, setModal] = useState<boolean | Run | string>(false)
  const closeModal = useCallback(() => setModal(false), [])
  const [notice, setNotice] = useState('')
  const [connection, setConnection] = useState(true)
  const [loading, setLoading] = useState(true)
  const [fixturesFailed, setFixturesFailed] = useState(false)
  const [routeRunId, setRouteRunId] = useState(() => readRoute().runId)
  const [detailError, setDetailError] = useState('')
  const [source, setSource] = useState<RunSource>('all')
  const [filter, setFilter] = useState('all')
  const [query, setQuery] = useState('')
  const [busy, setBusy] = useState(false)
  const submission = useRef<{body: string; key: string} | null>(null)
  const selectedId = useRef(routeRunId)
  const announce = (message: string) => setNotice(message)
  useEffect(() => {
    applyTheme(theme)
    if (theme !== 'system') return
    const preference = window.matchMedia(colorSchemeQuery)
    const sync = () => applyTheme('system')
    preference.addEventListener('change', sync)
    return () => preference.removeEventListener('change', sync)
  }, [theme])
  const refresh = useCallback(async () => {
    try {
      const [nextRuns, nextMetrics] = await Promise.all([api<Run[]>('/runs'), api<Metrics>('/metrics')])
      setRuns(nextRuns); setMetrics(nextMetrics); setConnection(true)
    } catch { setConnection(false) }
    finally { setLoading(false) }
    const id = selectedId.current
    if (!id) return
    try {
      const detail = await api<Run>(`/runs/${id}`)
      if (id === selectedId.current) {setSelected(detail); setDetailError('')}
    } catch (error) {
      if (id === selectedId.current) setDetailError((error as Error).message)
    }
  }, [])
  useEffect(() => {
    void refresh()
    const timer = setInterval(() => {void refresh()}, 1600)
    return () => clearInterval(timer)
  }, [refresh])
  useEffect(() => {
    if (!connection) return
    let current = true
    api<Fixture[]>('/fixtures')
      .then(f => {if (current) {setFixtures(f); setFixturesFailed(false)}})
      .catch(() => {if (current) setFixturesFailed(true)})
    api<Config>('/config').then(c => {if (current) setConfig(c)}).catch(() => {})
    return () => {current = false}
  }, [connection])
  useEffect(() => {
    const route = () => {
      const next = readRoute()
      setPage(next.page)
      if (selectedId.current !== next.runId) {setSelected(null); setDetailError('')}
      selectedId.current = next.runId
      setRouteRunId(next.runId)
      if (next.runId) void refresh()
    }
    window.addEventListener('hashchange', route)
    return () => window.removeEventListener('hashchange', route)
  }, [refresh])
  useEffect(() => {if (!notice) return; const t = setTimeout(() => setNotice(''), 5500); return () => clearTimeout(t)}, [notice])
  const selectedRunId = selected?.id
  useEffect(() => {window.scrollTo(0, 0)}, [page, selectedRunId])
  const navigate = (next: Page) => {
    setPage(next)
    setSelected(null)
    setRouteRunId(null)
    setDetailError('')
    selectedId.current = null
    window.location.hash = next
    window.scrollTo(0, 0)
  }
  const openRun = async (run: Run) => {
    selectedId.current = run.id; setRouteRunId(run.id); setDetailError(''); setSelected(run); setPage('runs')
    window.location.hash = `repair/${run.id}`
    try {const detail = await api<Run>(`/runs/${run.id}`); if (selectedId.current === run.id) setSelected(detail)}
    catch (error) {announce((error as Error).message)}
  }
  const start = async (body: unknown) => {
    setBusy(true)
    try {
      const serialized = JSON.stringify(body)
      if (submission.current?.body !== serialized) submission.current = {body: serialized, key: crypto.randomUUID()}
      const run = await api<Run>('/runs', body, submission.current.key)
      submission.current = null
      setModal(false); await openRun(run); await refresh()
      announce('Repair queued. Follow the evidence as it is collected.')
    } catch (error) {announce((error as Error).message); throw error}
    finally {setBusy(false)}
  }
  const cancel = async () => {
    if (!selected) return
    setBusy(true)
    try {
      const run = await api<Run>(`/runs/${selected.id}/cancel`, {})
      if (selectedId.current === run.id) setSelected(run)
      await refresh()
      announce(run.status === 'cancelled' ? 'Repair cancelled.' : 'Cancellation requested.')
    } catch (error) {announce((error as Error).message)}
    finally {setBusy(false)}
  }
  const review = async (decision: 'approve' | 'reject', note: string) => {
    if (!selected?.evidence) return
    setBusy(true)
    try {
      const updated = await api<Run>(`/runs/${selected.id}/review`, {decision, note, patch_sha256: selected.evidence.patch_sha256,
        publication_target_sha256: selected.review_publication_target?.sha256})
      if (selectedId.current === updated.id) setSelected(updated)
      await refresh()
      announce(decision === 'approve' ? 'Exact patch approved locally. Your review package is ready to export.' : 'Patch rejected. The decision is saved.')
    } catch (error) {announce((error as Error).message)}
    finally {setBusy(false)}
  }
  const waiting = runs.filter(r => r.status === 'review').length
  const sourceRuns = runs.filter(run => matchesSource(run, source))
  const filtered = sourceRuns.filter(r => (filter === 'all' || (filter === 'active' ? active(r) : r.status === filter)) &&
    `${r.title} ${r.repo} ${r.id} ${r.number == null ? '' : `#${r.number}`}`.toLowerCase().includes(query.trim().toLowerCase()))
  const header = [...workspacePages, ...resourcePages].find(item => item.id === page)?.label ?? 'Workbench'
  const engineStatus = loading ? 'Connecting to engine' : connection ? 'Engine connected' : 'Engine disconnected'
  const navButton = ({id, label, icon: Icon}: (typeof workspacePages | typeof resourcePages)[number]) =>
    <button key={id} type="button" className={page === id ? 'nav-item active' : 'nav-item'}
      aria-current={page === id ? 'page' : undefined} aria-label={label} title={label} onClick={() => navigate(id)}>
      <Icon size={18} aria-hidden="true" />
      {id === 'benchmarks' ? <><span className="nav-label desktop-label">{label}</span><span className="nav-label mobile-label">Benchmarks</span></>
        : <span className="nav-label">{label}</span>}
      {id === 'runs' && waiting > 0 && <span className="nav-count">{waiting}</span>}
    </button>

  return <div className="app-shell">
    <aside className="sidebar">
      <Brand />
      <button className="workspace-switch" type="button" onClick={() => navigate('settings')} title="Workspace settings">
        <span className="workspace-avatar"><Terminal size={17} /></span>
        <span className="workspace-name">Local workspace<small>Personal project</small></span>
        <ChevronRight size={15} />
      </button>
      <nav className="sidebar-nav" aria-label="Main navigation">
        <div className="nav-group">
          <div className="nav-caption">Workspace</div>
          {workspacePages.map(navButton)}
        </div>
        <div className="nav-group">
          <div className="nav-caption">Resources</div>
          {resourcePages.map(navButton)}
        </div>
      </nav>
      <div className="sidebar-footer"><LockKeyhole size={15} /><span>Local edition</span><code>v{config?.version ?? '0.2.0'}</code></div>
    </aside>
    <div className="main-shell">
      <header className="topbar">
        <div className="topbar-inner">
          <div className="breadcrumb"><span>Workspace</span><ChevronRight size={14} aria-hidden="true" /><b>{header}</b></div>
          <div className="mobile-brand"><Brand /></div>
          <div className="topbar-right">
            <span className="local-label" title={engineStatus}>
              <span className={loading ? 'live-dot pending' : connection ? 'live-dot' : 'live-dot offline'} />
              <span>{engineStatus}</span>
            </span>
            <ThemeControl theme={theme} onChange={next => {setTheme(next); saveTheme(next)}} />
          </div>
        </div>
      </header>
      <main>
        {!connection && <div className="connection-banner" role="alert"><XCircle size={17} /><span>Cannot reach the engine. Start it with <code>python -m fixforge</code>. Retrying automatically.</span></div>}
        {page === 'runs' && !routeRunId && <>
          <div className="page-heading heading-line">
            <div><h1>Repair workbench</h1><p>Turn Python issues into verified patches that a human can review.</p></div>
            <button className="button primary" onClick={() => setModal(true)}><Plus size={18} />New repair</button>
          </div>
          <SampleRepair disabled={busy || loading || !connection}
            onStart={() => {void start({provider: 'demo', fixture_id: 'payment-zero'}).catch(() => {})}} />
          <WorkspaceOverview runs={runs} source={source} onSource={setSource} available={metrics !== null} />
          <section className="runs-section" aria-labelledby="activity-heading">
            <div className="section-heading">
              <h2 id="activity-heading">Recent repair activity{metrics && <span className="count-chip">{filtered.length}</span>}</h2>
              {metrics && <span className="quiet-label"><span className={`live-dot${connection ? '' : ' offline'}`} />{connection ? 'Live updates' : 'Last loaded'}</span>}
            </div>
            <div className="table-panel">
              <div className="table-toolbar">
                <div className="filter-tabs" role="group" aria-label="Filter repairs">
                  {[['all', 'All statuses'], ['active', 'In progress'], ['review', 'Needs approval'], ['approved', 'Approved'], ['failed', 'Stopped'], ['rejected', 'Rejected']].map(([value, label]) =>
                    <button key={value} className={filter === value ? 'selected' : ''} aria-pressed={filter === value}
                      onClick={() => setFilter(value)}>{label}</button>)}
                </div>
                <label className="search-box"><Search size={16} /><input aria-label="Search repairs" placeholder="Search repairs" value={query} onChange={event => setQuery(event.target.value)} /></label>
              </div>
              {loading ? <div className="loading-row" role="status"><LoaderCircle size={18} className="spin" />Loading repair activity…</div>
                : metrics === null ? <Empty icon={<Terminal size={22} />} title="Repair history unavailable">Waiting for the local engine to respond.</Empty>
                : filtered.length > 0 ? <div className="table-scroll" tabIndex={0} role="region" aria-label="Repair activity table">
                  <table className="run-table" role="table"><thead role="rowgroup"><tr role="row">
                    <th scope="col" role="columnheader">Issue / repair</th><th scope="col" role="columnheader">Status</th><th scope="col" role="columnheader">Evidence</th><th scope="col" role="columnheader">Started</th><th scope="col" role="columnheader" aria-label="Open repair" />
                  </tr></thead><tbody role="rowgroup">{filtered.map(run => <tr role="row" key={run.id} onClick={() => {void openRun(run)}}>
                    <td role="cell"><button className="issue-cell" onClick={event => {event.stopPropagation(); void openRun(run)}}>
                      <span className="issue-icon"><CircleDot size={18} /></span>
                      <span><b>{run.title}</b><small>{run.repo}<span>·</span>{run.number ? `#${run.number}` : run.id}<span>·</span>{run.provider === 'demo' ? 'Curated demo' : 'AI repair'}</small></span>
                    </button></td>
                    <td role="cell"><Status run={run} /></td>
                    <td role="cell">{run.evidence ? <span className="evidence-cell"><Fingerprint size={15} />Evidence sealed</span>
                      : <span className="muted">{active(run) ? 'Collecting…' : 'No sealed evidence'}</span>}</td>
                    <td role="cell" className="muted"><time dateTime={run.created_at}>{dateTime.format(new Date(run.created_at))}</time></td><td role="cell"><ArrowUpRight size={16} aria-hidden="true" /></td>
                  </tr>)}</tbody></table>
                </div> : runs.length === 0 ? <div className="first-run">
                  <span className="first-run-symbol"><GitBranch size={23} /></span>
                  <div><h3>No repairs yet</h3><p>Run a sample or start with a registered repository.</p></div>
                    <button className="button secondary" onClick={() => setModal(true)}>Start a repair<ArrowRight size={15} /></button>
                </div> : <Empty icon={<Search size={22} />} title="No matching repairs">Try another run source, search, or status.</Empty>}
            </div>
          </section>
        </>}
        {page === 'runs' && routeRunId && !selected && <><button className="back-link" onClick={() => navigate('runs')}><ArrowLeft size={15} />All repairs</button>
          <div className="panel">{detailError ? <Empty icon={<CircleDot size={22} />} title="Repair unavailable">{detailError}</Empty>
            : <p className="loading-row" role="status"><LoaderCircle size={18} className="spin" />Loading repair evidence…</p>}</div></>}
        {page === 'runs' && selected && selected.id === routeRunId && <RunDetail key={selected.id} run={selected} config={config} busy={busy} onBack={() => navigate('runs')} onReview={review} onCancel={cancel} notify={announce} onRetry={() => {
          if (selected.provider !== 'demo') setModal(selected)
          else void start({provider: 'demo', fixture_id: selected.fixture_id}).catch(() => {})
        }} />}
        {page === 'benchmarks' && <>
          <PageHeading title="Benchmark lab" description="Compare local model outcomes, read the published evaluation, or run a curated case." />
          <PublishedEvaluation />
          {metrics?.operational && <Operations metrics={metrics.operational} />}
          <ModelOutcomes outcomes={metrics?.model_outcomes} runs={runs} loading={loading} />
          <section aria-labelledby="regression-challenge-title">
            <div className="section-heading"><div>
              <h2 id="regression-challenge-title">Curated regression challenges</h2>
              <p>Run built-in patches through the same verification gates with real tests and no model calls.</p>
            </div></div>
            {fixtures.length ? <div className="case-grid">{fixtures.map(fixture => <article className="case-card" key={fixture.id}>
              <h3>{fixture.title}</h3>
              {fixture.expected_outcome === 'blocked' && <span className="status failed challenge-control">Expected outcome · Blocked</span>}
              <p>{fixture.body}</p>
              <div className="tag-row">{fixture.tags.map(tag => <span key={tag}>{tag}</span>)}</div>
              <button className="button secondary" disabled={busy || !connection}
                onClick={() => {void start({provider: 'demo', fixture_id: fixture.id}).catch(() => {})}}>
                <Play size={13} />Run challenge<ArrowUpRight size={14} />
              </button>
            </article>)}</div> : <div className="panel"><p className="loading-row" role="status">{!connection || fixturesFailed ? 'Curated cases are unavailable.' : 'Loading curated cases…'}</p></div>}
          </section>
        </>}
        {page === 'repositories' && <>
          <PageHeading title="Repositories" description="Inspect server-registered Python checkouts and start a repair from the selected repository." />
          <RepositoryWorkspace runs={runs} provider={config?.ai_provider ?? 'ollama'} onNewRepair={setModal} />
        </>}
        {page === 'settings' && <>
          <PageHeading title="Settings" description="Check the local engine, model providers, and GitHub configuration." />
          <WorkspaceSettings config={config} connected={loading ? null : connection} />
        </>}
        {page === 'guide' && <><PageHeading title="Field guide" description="How FixForge turns an issue into a verified patch." /><div className="guide-grid">{[{icon: <CircleDot />, title: 'Start with a real contract', text: 'Pick a curated demo or provide an issue for a registered repository. State expected behavior and edge cases clearly.'}, {icon: <Braces />, title: 'Locate the cause', text: 'Python AST indexing identifies functions, classes and imports. Lexical relevance ranks source files for a bounded repair plan.'}, {icon: <FlaskConical />, title: 'Prove the bug exists', text: 'The existing suite must pass first. Then the new regression must fail against the original code. Import failures and zero discovered tests cannot pass the gate.'}, {icon: <ShieldCheck />, title: 'Verify the counterfactual', text: 'The identical named test set must pass on a patched copy. Then original production code is restored in a third copy: the same failure signatures must return. Existing tests stay intact.'}, {icon: <Fingerprint />, title: 'Inspect the receipts', text: 'Evidence binds the source revision, issue, explanation, patch, named outcomes and provider receipt. Repository approval checks for source drift. These hashes are local integrity checks, not external signatures.'}, {icon: <GitPullRequest />, title: 'Make the final call', text: 'Read the diff, inspect the logs, then approve or reject the exact patch digest. Export a patch, evidence JSON, or review description. Review the GitHub destination and confirm publication to open a draft for an approved repository repair.'}].map(item => <article className="guide-card" key={item.title}><span>{item.icon}</span><h3>{item.title}</h3><p>{item.text}</p></article>)}</div><button className="button primary" onClick={() => setModal(true)}>Start an investigation<ArrowRight size={15} /></button></>}
      </main>
    </div>
    {modal && <NewRepair fixtures={fixtures} config={config} busy={busy} initialRun={typeof modal === 'object' ? modal : undefined}
      initialRepository={typeof modal === 'string' ? modal : undefined} onClose={closeModal} onStart={start} />}
    {notice && <div className="toast" role="status"><CircleDot size={16} /><span>{notice}</span><button aria-label="Dismiss notification" onClick={() => setNotice('')}><X size={14} /></button></div>}
  </div>
}

function PageHeading({title, description}: {title: string; description: string}) {
  return <div className="page-heading"><h1>{title}</h1><p>{description}</p></div>
}
function NewRepair({fixtures, config, busy, initialRun, initialRepository, onClose, onStart}: {
  fixtures: Fixture[]; config: Config | null; busy: boolean; initialRun?: Run; initialRepository?: string
  onClose: () => void; onStart: (body: unknown) => Promise<void>
}) {
  const [mode, setMode] = useState<'demo' | 'ai'>(initialRun || initialRepository ? 'ai' : 'demo')
  const [fixture, setFixture] = useState('payment-zero')
  const [repositorySelection, setRepository] = useState(initialRun?.repository_id ?? initialRepository)
  const [providerSelection, setProvider] = useState<InferenceProvider | undefined>(
    initialRun?.provider !== 'demo' ? initialRun?.provider : undefined,
  )
  const [title, setTitle] = useState(initialRun?.title ?? '')
  const [body, setBody] = useState(initialRun?.body ?? '')
  const [url, setUrl] = useState(initialRun?.issue_url ?? '')
  const [regression, setRegression] = useState(initialRun?.supplied_regression ?? '')
  const [regressionAuthor, setRegressionAuthor] = useState<'model' | 'operator'>(initialRun?.supplied_regression ? 'operator' : 'model')
  const [preview, setPreview] = useState<SourcePreview | null>(null)
  const [previewing, setPreviewing] = useState(false)
  const [preflight, setPreflight] = useState<{repository: string; provider: InferenceProvider; result: Readiness} | null>(null)
  const [checking, setChecking] = useState(false)
  const [preflightError, setPreflightError] = useState('')
  const [error, setError] = useState('')
  const pending = busy || previewing || checking
  const repository = repositorySelection ?? config?.repositories[0] ?? ''
  const inferenceProvider = providerSelection ?? (config?.ai_configured ? config.ai_provider : 'ollama')
  const providerConfig = config?.providers?.[inferenceProvider]
  const readiness = preflight?.repository === repository && preflight.provider === inferenceProvider ? preflight.result : null
  const githubMappings = config?.github_issue_repositories ?? {}
  const githubRepository = Object.hasOwn(githubMappings, repository) ? githubMappings[repository] : undefined
  const importing = !!url.trim()
  const dialog = useRef<HTMLDivElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const errorMessage = useRef<HTMLParagraphElement>(null)
  const pendingRef = useRef(false)
  useEffect(() => {pendingRef.current = pending}, [pending])
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null
    heading.current?.focus()
    const oldOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const keydown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !pendingRef.current) onClose()
      if (event.key === 'Tab') {
        const elements = dialog.current?.querySelectorAll<HTMLElement>(
          'button:enabled, input:enabled, textarea:enabled, select:enabled, summary, pre[tabindex="0"]',
        )
        if (!elements?.length) return
        const first = elements[0], last = elements[elements.length - 1]
        if (event.shiftKey && (document.activeElement === first || document.activeElement === heading.current)) {
          event.preventDefault()
          last.focus()
        } else if (!event.shiftKey && document.activeElement === last) {
          event.preventDefault()
          first.focus()
        }
      }
    }
    document.addEventListener('keydown', keydown)
    return () => {
      document.removeEventListener('keydown', keydown)
      document.body.style.overflow = oldOverflow
      previous?.focus()
    }
  }, [onClose])
  useEffect(() => {
    if (!dialog.current) return
    dialog.current.scrollTop = 0
    heading.current?.focus()
  }, [preview])
  useEffect(() => {
    if (error || preflightError) errorMessage.current?.focus()
  }, [error, preflightError])
  const changeMode = (next: 'demo' | 'ai') => {
    setMode(next)
    setError('')
  }
  const clearReadiness = () => {
    setPreflight(null)
    setPreflightError('')
    setError('')
  }
  const checkReadiness = async () => {
    setChecking(true)
    clearReadiness()
    try {
      const result = await api<Readiness>('/repair-preflight', {repository_id: repository || null, provider: inferenceProvider})
      setPreflight({repository, provider: inferenceProvider, result})
    } catch (exc) {
      setPreflightError((exc as Error).message)
    } finally {
      setChecking(false)
    }
  }
  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (pending) return
    setError('')
    const issue = {repository_id: repository, title, body, issue_url: url.trim(),
      supplied_regression: regressionAuthor === 'operator' ? regression : ''}
    try {
      if (mode === 'demo') {
        await onStart({provider: mode, fixture_id: fixture})
      } else if (preview) {
        if (!isReady(readiness)) return
        await onStart({provider: preview.provider, ...issue, source_review_sha256: preview.sha256})
      } else {
        if (importing && !githubRepository) throw new Error('Map the checkout to a GitHub repository or clear the URL and describe the issue manually.')
        if (!importing && (!title.trim() || !body.trim())) throw new Error('Enter a title, expected behavior, and reproduction details.')
        if (regressionAuthor === 'operator' && !regression.trim()) throw new Error('Paste your Python unittest module or choose a model-written regression.')
        setPreviewing(true)
        const nextPreview = await api<SourcePreview>('/source-preview', {...issue, provider: inferenceProvider})
        setRepository(repository)
        setProvider(inferenceProvider)
        setPreview(nextPreview)
      }
    } catch (exc) {
      if (preview) setPreflight(null)
      setError((exc as Error).message)
    } finally {
      setPreviewing(false)
    }
  }
  const disabled = pending || (mode === 'ai' && (!config || !repository || (!!preview && !isReady(readiness))))
  const action = previewing ? 'Preparing preview…' : busy ? 'Starting…' :
    preview ? (preview.provider === 'ollama' ? 'Start local repair' : 'Send to OpenAI and start') :
    mode === 'ai' ? 'Review source' : 'Start repair'
  return <div className="modal-overlay" onMouseDown={event => {
    if (event.target === event.currentTarget && !pending) onClose()
  }}>
    <div ref={dialog} className={mode === 'ai' ? 'modal ai-repair-modal' : 'modal'} role="dialog" aria-modal="true" aria-labelledby="repair-title">
      <div className="modal-heading">
        <span className="modal-symbol"><GitBranch size={23} /></span>
        <button className="icon-button" aria-label="Close new repair" onClick={onClose} disabled={pending}><X size={19} /></button>
      </div>
      <h2 id="repair-title" ref={heading} tabIndex={-1}>{preview ? 'Review source for inference' : 'Start a new repair'}</h2>
      {!preview && <div className="mode-switch">
        <button className={mode === 'demo' ? 'selected' : ''} aria-pressed={mode === 'demo'} disabled={pending} onClick={() => changeMode('demo')}><Play size={14} />Curated demo</button>
        <button className={mode === 'ai' ? 'selected' : ''} aria-pressed={mode === 'ai'} disabled={pending} onClick={() => changeMode('ai')}><Sparkles size={14} />AI repository repair</button>
      </div>}
      <form onSubmit={event => {void submit(event)}}>
        {preview ? <SourceReview preview={preview} /> : mode === 'demo' ? <>
          <div className="field-label">CHOOSE A CHALLENGE</div>
          <div className="fixture-options">{fixtures.map(f => <button type="button" disabled={pending} className={fixture === f.id ? 'fixture-option selected' : 'fixture-option'} key={f.id} onClick={() => setFixture(f.id)}><span className="radio-dot">{fixture === f.id && <span />}</span><span><b>{f.title}</b><small>{f.repo} · #{f.number}</small></span></button>)}</div>
          <div className="mode-note"><FlaskConical size={16} /><span>Deterministic patch recipes with real Python test execution. No AI calls, credentials, or Docker required.</span></div>
        </> : <fieldset className="repair-fields" disabled={pending}>
          {!config?.repositories.length && <p className="form-warning">Register a repository in .env, then restart FixForge.</p>}
          <fieldset className="repair-choice">
            <legend>AI provider</legend>
            <div className="repair-options">
              <label><input type="radio" name="repair-provider" value="ollama" checked={inferenceProvider === 'ollama'}
                onChange={() => {setProvider('ollama'); clearReadiness()}} /><span><strong>Ollama · Local</strong><small>Recommended for local inference without paid API credits.</small></span></label>
              <label><input type="radio" name="repair-provider" value="openai" checked={inferenceProvider === 'openai'}
                onChange={() => {setProvider('openai'); clearReadiness()}} /><span><strong>OpenAI · Cloud</strong><small>Uses the server’s API key and account credits.</small></span></label>
            </div>
            <p className="provider-model"><strong>Server model</strong> <code>{providerConfig?.model || 'Not configured'}</code>
              {providerConfig && !providerConfig.configured && <span>Setup required</span>}</p>
          </fieldset>
          <label className="field-label" htmlFor="repository">Registered repository</label>
          <select id="repository" value={repository} onChange={event => {setRepository(event.target.value); clearReadiness()}} required>
            <option value="">Select a repository</option>
            {config?.repositories.map(repo => <option key={repo} value={repo}>{repo}</option>)}
          </select>
          <RepairReadiness readiness={readiness} checking={checking} disabled={pending || !config} onCheck={() => {void checkReadiness()}} />
          <label className="field-label" htmlFor="issue-url">GitHub issue URL <span>optional</span></label>
          <input id="issue-url" type="url" maxLength={1000} placeholder="https://github.com/owner/repo/issues/123"
            aria-describedby="github-issue-help" value={url} onChange={event => {setUrl(event.target.value); setError('')}} />
          <p className="field-help" id="github-issue-help">{githubRepository ? <>Accepts issues from <code>{githubRepository}</code>.{importing && ' FixForge will import the title and description.'}</>
            : 'GitHub import requires a checkout mapping in FIXFORGE_GITHUB_TARGETS. You can enter the details manually.'}</p>
          {!importing && <>
            <label className="field-label" htmlFor="issue-title">Issue title</label>
            <input id="issue-title" maxLength={250} required placeholder="What is broken?" value={title} onChange={event => setTitle(event.target.value)} />
            <label className="field-label" htmlFor="issue-body">Expected behavior and reproduction</label>
            <textarea id="issue-body" required maxLength={20000} rows={4} placeholder="What happens now? What should happen? Include an example." value={body} onChange={event => setBody(event.target.value)} />
          </>}
          <fieldset className="repair-choice regression-field">
            <legend>Regression test</legend>
            <div className="repair-options">
              <label><input type="radio" name="regression-author" checked={regressionAuthor === 'model'} onChange={() => setRegressionAuthor('model')} />
                <span><strong>Model-written</strong><small>The model proposes the failing test and the patch.</small></span></label>
              <label><input type="radio" name="regression-author" checked={regressionAuthor === 'operator'} onChange={() => setRegressionAuthor('operator')} />
                <span><strong>Operator-supplied</strong><small>You provide the failing test. The model proposes the patch.</small></span></label>
            </div>
            {regressionAuthor === 'operator' && <><label className="field-label" htmlFor="supplied-regression">Python unittest module</label>
            <textarea id="supplied-regression" rows={6} maxLength={8000} spellCheck={false}
              placeholder="Paste a complete unittest module, including imports."
              required value={regression} onChange={event => setRegression(event.target.value)} /></>}
          </fieldset>
        </fieldset>}
        {preview && <RepairReadiness readiness={readiness} checking={checking} disabled={pending} onCheck={() => {void checkReadiness()}} />}
        {preview && !isReady(readiness) && <p className="field-help">All preflight checks must pass before you can start inference.</p>}
        {(error || (mode === 'ai' && preflightError)) && <p ref={errorMessage} tabIndex={-1} className="form-warning" role="alert">
          {error || `Preflight unavailable. ${preflightError}`}</p>}
        <div className="modal-actions">
          <button type="button" className="button secondary" disabled={pending} onClick={preview ? () => setPreview(null) : onClose}>{preview ? 'Back to issue' : 'Cancel'}</button>
          <button className="button primary" disabled={disabled}>
            {pending ? <LoaderCircle size={15} className="spin" /> : <ArrowRight size={15} />}{action}
          </button>
        </div>
      </form>
    </div>
  </div>
}

function SourceReview({preview}: {preview: SourcePreview}) {
  const {issue, supplied_regression: regression, untrusted_repository: files} = preview.input
  return <section className="source-review" aria-label="Data selected for inference">
    <p>{preview.provider === 'ollama' ? 'Local Ollama model' : 'OpenAI model'} <code>{preview.model}</code> will receive this issue and {files.length} Python {files.length === 1 ? 'file' : 'files'}{regression && ', along with the supplied regression test'}.</p>
    {preview.repair_policy && <p>Up to {preview.repair_policy.candidate_attempt_limit} candidates per repair.
      Retried requests can include verification diagnostics and the fixed regression.</p>}
    {preview.context_budget && <p>Reviewed input uses at most {preview.context_budget.input_token_upper_bound.toLocaleString()} tokens
      of a {preview.context_budget.token_limit.toLocaleString()}-token budget.</p>}
    <p className="preview-regression"><strong>Regression author</strong> {regression ? 'Operator-supplied' : 'Model-written'}</p>
    <details open>
      <summary>Issue text</summary>
      <div className="source-issue">
        <h3>{issue.title}</h3>
        {preview.issue_url && <a className="source-issue-link" href={preview.issue_url} target="_blank" rel="noreferrer">
          View issue on GitHub<ArrowUpRight size={13} />
        </a>}
        <p>{issue.body}</p>
      </div>
    </details>
    {regression && <details>
      <summary>Supplied regression test</summary>
      <pre tabIndex={0}><code>{regression}</code></pre>
    </details>}
    {files.map(file => <details key={file.path}>
      <summary><code>{file.path}</code>{file.start_line && <span> · Lines {file.start_line}–{file.end_line}</span>}</summary>
      <pre tabIndex={0}><code>{file.source}</code></pre>
    </details>)}
  </section>
}

const stages = [['index', 'Understand'], ['baseline', 'Baseline'], ['plan', 'Plan'], ['reproduce', 'Reproduce'], ['patch', 'Patch'], ['verify', 'Verify'], ['review', 'Review']]
const detailViews = [
  {id: 'overview', label: 'Investigation', icon: Workflow},
  {id: 'diff', label: 'Code changes', icon: GitCompareArrows},
  {id: 'tests', label: 'Test evidence', icon: Terminal},
  {id: 'evidence', label: 'Evidence record', icon: Fingerprint},
] as const

function RunDetail({run, config, busy, onBack, onReview, onCancel, notify, onRetry}: {
  run: Run; config: Config | null; busy: boolean; onBack: () => void;
  onReview: (d: 'approve' | 'reject', note: string) => Promise<void>; onCancel: () => Promise<void>;
  notify: (s: string) => void; onRetry: () => void
}) {
  const [view, setView] = useState<(typeof detailViews)[number]['id']>('overview')
  const [file, setFile] = useState(0)
  const [note, setNote] = useState('')
  const [publicationPhase, setPublicationPhase] = useState<PublicationPhase>('idle')
  const [latestPublication, setLatestPublication] = useState<Publication>()
  const complete = !!run.evidence
  const publication = run.integrity_valid === true ? latestPublication ?? run.publication : undefined
  const blockedPublication = publicationBlock(run, config)
  const approvalDestination = run.review_publication_target ?? run.decision?.publication_target
  const model = run.provider_record?.model || run.reviewed_model
  const expectedBlock = run.expected_outcome === 'blocked' && run.status === 'failed' && run.checks.length === 3 &&
    run.checks[0].assessment?.accepted && run.checks[1].assessment?.accepted && run.checks[2].assessment?.accepted === false
  const copy = async (value: string) => {
    try {await navigator.clipboard.writeText(value); notify('Copied to clipboard.')}
    catch {notify('Clipboard unavailable. Use the evidence export to copy the complete record.')}
  }

  return <div className="run-detail">
    <button className="back-link" onClick={onBack}><ArrowLeft size={15} />All repairs</button>
    <div className="detail-heading">
      <div><div className="detail-meta"><span>{run.repo}</span><span aria-hidden="true">/</span>
        <span>{run.number != null ? `Issue #${run.number}` : run.id}</span>
        <span className="tiny-tag">{run.provider === 'demo' ? 'Curated demo' : 'AI repair'}</span>
      </div><h1>{run.title}</h1><div className="detail-provenance">
        <span><Sparkles size={14} aria-hidden="true" />{run.provider === 'demo' ? 'Deterministic fixture' : <>{providerNames[run.provider]} · {model ? <code>{model}</code> : 'Model unrecorded'}</>}</span>
        <span><FlaskConical size={14} aria-hidden="true" />{run.provider === 'demo' ? 'Fixture regression' : run.supplied_regression ? 'Operator-supplied regression' : 'Model-written regression'}</span>
      </div><div className="detail-status"><Status run={run} /><span><Clock3 size={13} />
        <time dateTime={run.created_at}>{dateTime.format(new Date(run.created_at))}</time></span>
        {run.duration_ms != null && <span>{duration(run.duration_ms)}</span>}
        {run.retry_at && <span>Retry after <time dateTime={run.retry_at}>{shortTime(run.retry_at)}</time></span>}
      </div></div>
      {complete && <a className="button secondary" href={`/api/runs/${run.id}/export/review`}><ArrowDownToLine size={15} />Review package</a>}
      {active(run) && <button className="button secondary" disabled={busy || run.status === 'cancelling'}
        onClick={() => {void onCancel()}}><X size={15} />Cancel repair</button>}
    </div>
    <RepairSummary run={run} publicationStatus={publicationLabel(publication, blockedPublication, publicationPhase)} published={publication} />
    <GateSummary run={run} />
    {run.error && <div className="error-callout" role="alert"><XCircle size={19} /><div><b>{expectedBlock ? 'Incorrect patch blocked before approval' : 'Repair stopped'}</b><p>{run.error}</p>
      {expectedBlock && <p>The narrow regression passed, but the candidate changed existing behavior. Open Test evidence to inspect the failing baseline tests on the patched code.</p>}</div>
      <button className="button secondary" disabled={busy} onClick={onRetry}>Retry<ArrowRight size={14} /></button></div>}
    {run.status === 'running' && <ol className="stage-bar" aria-label="Repair progress">{stages.map(([key, label], i) => {
      const currentStage = stages.findIndex(stage => stage[0] === run.stage)
      const done = currentStage > i || run.stage === 'evidence'
      const ongoing = key === run.stage
      return <li key={key} aria-current={ongoing ? 'step' : undefined} className={done ? 'stage done' : ongoing ? 'stage ongoing' : 'stage'}>
        <span>{done ? <Check size={13} /> : ongoing ? <LoaderCircle size={13} className="spin" /> : <Circle size={8} />}</span>{label}
        {i < stages.length - 1 && <ChevronRight size={12} aria-hidden="true" />}</li>
    })}</ol>}
    <div className="detail-tabs" role="group" aria-label="Repair evidence views">{detailViews.map(({id, label, icon: Icon}) =>
      <button key={id} type="button" aria-pressed={view === id} className={view === id ? 'selected' : ''} onClick={() => setView(id)}>
        <Icon size={16} />{label}{id === 'diff' && run.files.length > 0 && <span className="count-chip">{run.files.length}</span>}</button>)}</div>
    {view === 'overview' && <Investigation run={run} onCopy={copy} />}
    {view === 'diff' && <RepairDiff files={run.files} running={active(run)} file={file} onFile={setFile} onCopy={copy} />}
    {view === 'tests' && <TestEvidence run={run} />}
    {view === 'evidence' && <EvidencePanel run={run} onCopy={copy} />}
    {complete && <section className={`review-gate ${run.status}`} aria-labelledby="decision-title">
      <div className="review-gate-icon"><GitPullRequest size={23} /></div>
      <div className="review-gate-copy">
        <h2 id="decision-title">{run.status === 'review' ? 'Human approval required' : run.status === 'approved' ? 'Patch approved' : 'Patch rejected'}</h2>
        {run.decision
          ? <p>Recorded <time dateTime={run.decision.at}>{dateTime.format(new Date(run.decision.at))}</time> for this exact patch.</p>
          : <p>Inspect the changes and test evidence before recording a decision. Approval is saved locally.</p>}
        {run.decision?.note && <p className="decision-note">“{run.decision.note}”</p>}
        {approvalDestination && <p>GitHub destination <code>{approvalDestination.repo}</code> · <code>{approvalDestination.base}</code>
          {approvalDestination.source_commit && <> · <code title={approvalDestination.source_commit}>
            {approvalDestination.source_commit.slice(0, 12)}</code></>}</p>}
        {run.status === 'review' && <textarea aria-label="Review note" placeholder="Add a review note (optional)…" rows={2} maxLength={2000} value={note} onChange={e => setNote(e.target.value)} />}
      </div>
      {run.status === 'review' && <div className="review-buttons">
        <button className="button secondary" disabled={busy} onClick={() => {void onReview('reject', note)}}><X size={14} />Reject</button>
        <button className="button primary" disabled={busy || run.integrity_valid !== true} onClick={() => {void onReview('approve', note)}}>
          {busy ? <LoaderCircle size={14} className="spin" /> : <Check size={14} />}Approve patch</button>
      </div>}
    </section>}
    {run.status === 'approved' && run.provider !== 'demo' && <GitHubPublication runId={run.id} result={publication}
      blocked={blockedPublication} phase={publicationPhase} onPhase={setPublicationPhase} onPublished={setLatestPublication} />}
  </div>
}

function RepairSummary({run, publicationStatus, published}: {run: Run; publicationStatus: string; published?: Publication}) {
  const revision = run.source_revision
  const sourceLabel = revision?.kind === 'fixture' || (revision && run.provider === 'demo') ? 'Built-in fixture'
    : revision?.commit ? 'Git commit' : revision ? 'Captured source snapshot' : 'Source revision'
  return <dl className="panel repair-summary">
    <div><dt><GitBranch size={15} />{sourceLabel}</dt><dd>{revision?.commit
      ? <><code title={revision.commit}>{revision.commit.slice(0, 12)}</code>{revision.dirty != null && <small>{revision.dirty ? 'Working tree changed' : 'Clean working tree'}</small>}</>
      : revision ? <code title={revision.identity_sha256}>{revision.identity_sha256.slice(0, 12)}</code>
      : active(run) ? 'Awaiting capture' : 'Unavailable'}</dd></div>
    <div><dt><ShieldCheck size={15} />Verification</dt><dd>{run.evidence
      ? run.integrity_valid === false ? 'Integrity check failed' : 'Evidence sealed'
      : active(run) ? 'Collecting evidence' : 'No sealed evidence'}</dd></div>
    <div><dt><GitPullRequest size={15} />GitHub publication</dt><dd><span aria-live="polite">{publicationStatus}</span>
      {published && <small><a href={published.url} target="_blank" rel="noreferrer">Pull request #{published.number}<ArrowUpRight size={12} aria-hidden="true" /></a></small>}
    </dd></div>
  </dl>
}

function Investigation({run, onCopy}: {run: Run; onCopy: (value: string) => Promise<void>}) {
  return <div className="investigation-grid">
    <div>
      <section className="panel issue-panel">
        <div className="panel-heading"><h2><CircleDot size={16} />Issue description</h2></div>
        <p className="issue-body">{run.body || 'No description was supplied.'}</p>
        {run.rationale && <>
          <div className="inner-divider" />
          <div className="panel-heading"><h2><Braces size={16} />Root cause and proposed repair</h2></div>
          <p className="issue-body">{run.rationale}</p>
          {!!run.plan?.length && <ol className="repair-plan">{run.plan.map((step, index) => <li key={index}>{step}</li>)}</ol>}
        </>}
      </section>
      <section className="panel timeline-panel" aria-labelledby="timeline-title">
        <div className="panel-heading"><h2 id="timeline-title">Investigation timeline</h2><span className="quiet-label">{run.events.length} events</span></div>
        {!run.events.length && <p className="loading-row">{active(run) ? 'Waiting for the worker…' : 'No timeline events were recorded.'}</p>}
        <div className="timeline">{run.events.map((event, i) => {
          const next = run.events[i + 1]
          const elapsed = next ? Date.parse(next.at) - Date.parse(event.at) : NaN
          return <article className="timeline-event" key={event.seq}>
          <span className={event.stage === 'failed' ? 'timeline-dot failed' : 'timeline-dot'}>
            {i === run.events.length - 1 && active(run) ? <LoaderCircle size={12} className="spin" /> : event.stage === 'failed' ? <X size={12} /> : <Check size={12} />}
          </span>
          <div><h3>{event.title}<time dateTime={event.at}>{shortTime(event.at)}</time>
            {Number.isFinite(elapsed) && elapsed >= 0 && <span className="event-duration" title="Elapsed to the next recorded event">{duration(elapsed)}</span>}
          </h3><p>{event.detail}</p><button type="button" className="event-hash" title="Copy full event hash" aria-label={`Copy event hash for ${event.title}`}
            onClick={() => {void onCopy(event.hash)}}><Copy size={12} />{event.hash.slice(0, 12)}</button></div>
          </article>
        })}</div>
      </section>
    </div>
    <aside className="investigation-aside">
      <section className="panel">
        <div className="panel-heading"><h2>Repository map</h2><Code2 size={17} /></div>
        {run.index_receipt && <details className="aside-note">
          <summary>Index v{run.index_receipt.version} · {run.index_receipt.parsed_files} parsed · {run.index_receipt.reused_files} reused</summary>
          {Object.entries(run.index_receipt.changed_files).filter(([, files]) => files.length > 0).map(([kind, files]) =>
            <p key={kind}>{kind[0].toUpperCase() + kind.slice(1)} · {files.join(', ')}</p>)}
          {run.index_receipt.invalidated_dependencies.length > 0 &&
            <p>Relinked dependencies · {run.index_receipt.invalidated_dependencies.join(', ')}</p>}
        </details>}
        {run.index.length === 0 ? <p className="aside-note">{active(run) ? 'Source indexing starts when the worker picks up this run.' : 'No source symbols were recorded.'}</p>
          : run.index.map(entry => <div className="index-entry" key={entry.path}><div><FileCode2 size={14} /><b>{entry.path}</b><small>{entry.lines} lines</small></div>
            {entry.dependencies?.length ? <p>Imports · {entry.dependencies.join(', ')}</p> : null}
            {entry.symbols.map(symbol => <details key={`${symbol.name}-${symbol.line}`}>
              <summary>{symbol.qualified_name ?? symbol.name} <small>L{symbol.line}</small></summary>
              {([['Calls', symbol.calls], ['Callers', symbol.callers], ['Tests', symbol.tests], ['Inherits', symbol.inherits]] as const)
                .map(([label, references]) => references?.length
                  ? <p key={label}>{label} · {references.map(ref => `${ref.path}${ref.symbol ? ` · ${ref.symbol}` : ''}`).join(', ')}</p>
                  : null)}
            </details>)}
          </div>)}
      </section>
    </aside>
  </div>
}

function RepairDiff({files, running, file, onFile, onCopy}: {
  files: Change[]; running: boolean; file: number; onFile: (file: number) => void; onCopy: (value: string) => Promise<void>
}) {
  const change = files[file]
  return <section className="diff-view panel">
    <div className="panel-heading"><h2>{files.length} changed {files.length === 1 ? 'file' : 'files'}</h2>
      {!!files.length && <span className="diff-count"><b>+{files.reduce((a, f) => a + f.additions, 0)}</b><span>−{files.reduce((a, f) => a + f.deletions, 0)}</span></span>}</div>
    {!change ? <Empty icon={<GitCompareArrows size={24} />} title="No code changes recorded">
      {running ? 'Changes appear once the planner proposes a valid repair.' : 'This run did not record a candidate patch.'}
    </Empty> : <div className="diff-layout">
      <aside aria-label="Changed files">{files.map((entry, i) => <button key={entry.path} aria-pressed={file === i} className={file === i ? 'selected' : ''} onClick={() => onFile(i)}>
        <FileCode2 size={15} /><span>{entry.path}</span><small className={entry.kind === 'added' ? 'new-file' : ''}>{entry.kind === 'added' ? 'A' : 'M'}</small>
      </button>)}</aside>
      <div className="diff-code"><div className="diff-file-heading"><span><FileCode2 size={14} />{change.path}</span>
        <button className="icon-button" aria-label="Copy file diff" onClick={() => {void onCopy(change.diff)}}><Copy size={14} /></button></div>
        <Diff change={change} />
      </div>
    </div>}
  </section>
}

function EvidencePanel({run, onCopy}: {run: Run; onCopy: (value: string) => Promise<void>}) {
  const {evidence} = run
  return <section className="panel evidence-panel">
    <div className="panel-heading"><h2><Fingerprint size={18} />Evidence record</h2>{evidence &&
      <span className={`status ${run.integrity_valid === true ? 'approved' : run.integrity_valid === false ? 'failed' : ''}`}>
        <ShieldCheck size={13} />{run.integrity_valid === true ? 'Integrity verified' : run.integrity_valid === false ? 'Integrity failed' : 'Checking integrity…'}</span>}</div>
    {!evidence ? <Empty icon={<Fingerprint size={25} />} title="No sealed evidence">A record is sealed once all verification contracts pass.</Empty>
      : <>
        <p className="evidence-intro">The record binds the source snapshot, patch, and test results. Approval applies to this exact patch. Evidence v{evidence.version ?? 1}.</p>
        <EvidenceReceipt run={run} />
        {[['Source snapshot', evidence.source_sha256], ['Patch SHA-256', evidence.patch_sha256], ['Manifest SHA-256', evidence.manifest_sha256]].map(([label, value]) =>
          <div className="digest-row" key={label}><span>{label}</span><code>{value}</code>
            <button type="button" className="button secondary digest-copy" aria-label={`Copy ${label}`} onClick={() => {void onCopy(value)}}>
              <Copy size={14} />Copy</button></div>)}
        <div className="evidence-downloads">
          <a className="button secondary" href={`/api/runs/${run.id}/export/evidence`}><ArrowDownToLine size={14} />Evidence JSON</a>
          <a className="button secondary" href={`/api/runs/${run.id}/export/patch`}><ArrowDownToLine size={14} />Unified patch</a>
          <a className="button secondary" href={`/api/runs/${run.id}/export/review`}><ArrowDownToLine size={14} />Review description</a>
        </div>
        <div className="limitations"><b>Evidence limitations</b>{evidence.limitations.map(limitation => <p key={limitation}>{limitation}</p>)}</div>
      </>}
  </section>
}

function Diff({change}: {change: Change}) {
  let before = 0, after = 0
  return <div className="diff-lines" tabIndex={0} role="region" aria-label="Unified diff">{change.diff.split('\n').filter((line, i, all) => i < all.length - 1 || line).map((line, i) => {
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)/.exec(line)
    if (hunk) {before = Number(hunk[1]) - 1; after = Number(hunk[2]) - 1}
    const meta = line.startsWith('@@') || line.startsWith('---') || line.startsWith('+++')
    const addition = line.startsWith('+') && !meta, deletion = line.startsWith('-') && !meta
    if (!meta && !addition) before++
    if (!meta && !deletion) after++
    return <div key={i} className={`diff-line ${meta ? 'meta' : addition ? 'addition' : deletion ? 'deletion' : ''}`}><span className="line-no">{meta || addition ? '' : before}</span><span className="line-no">{meta || deletion ? '' : after}</span><code>{line || ' '}</code></div>
  })}</div>
}
function TestLog({check}: {check: TestCheck}) {
  const outcomes = check.report?.outcomes
  const coverage = check.report?.coverage && Object.entries(check.report.coverage)
  return <>
    {check.assessment && <div className={`assessment-note ${check.assessment.accepted ? 'accepted' : 'declined'}`}>
      {check.assessment.accepted ? <ShieldCheck size={18} /> : <XCircle size={18} />}
      <div><b>{check.assessment.reason}</b><small>Test identity digest <code>{check.assessment.test_identity_sha256.slice(0, 20)}…</code></small></div>
    </div>}
    {!!coverage?.length && <details className="named-tests">
      <summary>Statement coverage by file</summary>
      <ul>{coverage.map(([path, counts]) => <li key={path}><code>{path}</code> · {counts.covered} of {counts.statements}</li>)}</ul>
    </details>}
    {outcomes && <div className="named-tests"><h3>Named test outcomes <span>{Object.keys(outcomes).length}</span></h3>
      <div className="named-test-list">{Object.entries(outcomes).map(([id, result]) => <div className={`named-test ${result.outcome}`} key={id}>
        {result.outcome === 'passed' ? <CheckCircle2 size={14} /> : <CircleDot size={14} />}
        <div><code>{id}</code>{result.exception && <small>{result.exception} · {result.category?.replaceAll('_', ' ')}{result.production_frames.length > 0 && ` · ${result.production_frames.join(', ')}`}</small>}</div>
        <span>{result.outcome}</span>
      </div>)}</div>
    </div>}
    <div className="test-log"><div><span><Terminal size={14} />{check.label}</span><small>exit {check.exit_code}{check.timed_out ? ' · timed out' : ''}</small></div><pre tabIndex={0} aria-label="Raw test output">{check.log || 'No output captured.'}</pre></div>
  </>
}

const verificationGates = [
  {title: 'Baseline', description: 'Existing tests pass on the original code.'},
  {title: 'Reproduction', description: 'The new regression exposes the bug on the original code.'},
  {title: 'Patch verification', description: 'The full suite passes with the candidate patch.'},
  {title: 'Restored-code replay', description: 'Reverting the production patch brings back the same failure.'},
]

function gateOutcome(run: Run, index: number) {
  const check = run.checks[index]
  if (!check) return {label: active(run) ? 'Pending' : run.status === 'failed' ? 'Not reached' : 'No result recorded', tone: '', icon: Circle}
  const reproduced = index === 1 && run.events.some(event => event.stage === 'patch')
  const accepted = check.assessment?.accepted ?? (check.passed || reproduced)
  if (!accepted) return {label: 'Gate failed', tone: 'failed', icon: XCircle}
  const expected = check.assessment?.expected_failure ?? !check.passed
  return {label: expected ? 'Failure confirmed' : 'Passed', tone: 'approved', icon: CheckCircle2}
}

function GateSummary({run}: {run: Run}) {
  return <section className="panel gate-summary" aria-labelledby="gate-summary-title">
    <h2 id="gate-summary-title">Verification summary</h2>
    <dl>{verificationGates.map((gate, index) => {
      const {label, tone, icon: Icon} = gateOutcome(run, index)
      return <div key={gate.title}><dt>{gate.title}</dt><dd className={`status ${tone}`}><Icon size={13} aria-hidden="true" />{label}</dd></div>
    })}</dl>
  </section>
}

function TestEvidence({run}: {run: Run}) {
  return <section className="panel test-panel" aria-labelledby="gates-title">
    <div className="panel-heading"><h2 id="gates-title">Verification gates</h2>
      <span className="quiet-label">{run.provider === 'demo' ? 'Local Python' : 'Docker'}</span></div>
    <div className="gate-list">{verificationGates.map((gate, index) => {
      const check = run.checks[index]
      const description = <span className="gate-name"><strong>{gate.title}</strong><small>{gate.description}</small></span>
      const {label, tone, icon: Icon} = gateOutcome(run, index)
      if (!check) return <div className="gate-row missing" key={gate.title}>
        <Circle size={17} />{description}
        <span className="status">{label}</span>
      </div>
      return <details className="gate-details" key={gate.title}>
        <summary className="gate-row">
          <Icon size={18} className={tone === 'approved' ? 'gate-accepted' : 'gate-rejected'} aria-hidden="true" />
          {description}
          <span className="gate-meta">{check.report && <span>{check.report.tests} {check.report.tests === 1 ? 'test' : 'tests'}</span>}
            <span>{duration(check.duration_ms)}</span></span>
          <span className={`status ${tone}`}>{label}</span>
          <ChevronDown size={16} className="gate-chevron" aria-hidden="true" />
        </summary>
        <TestLog check={check} />
      </details>
    })}</div>
  </section>
}

function EvidenceReceipt({run}: {run: Run}) {
  const source = run.source_revision, provider = run.provider_record
  if (!source && !provider) return <p className="legacy-evidence-note">Legacy record: source revision and per-test identity receipts were introduced in v0.2. Start a new repair to collect them.</p>
  return <div className="receipt-grid">
    <section className="receipt-card"><div className="receipt-title"><GitBranch size={16} /><h3>Source identity</h3></div>
      <dl><div><dt>Snapshot</dt><dd>{source?.kind === 'git' ? 'Git checkout' : source?.kind === 'trusted_fixture' ? 'Curated fixture' : 'Directory snapshot'}</dd></div>
        <div><dt>Revision</dt><dd><code>{source?.commit ? source.commit : 'No Git commit'}</code></dd></div>
        <div><dt>Working tree</dt><dd>{source?.kind === 'trusted_fixture' ? 'Fixed demo source' : source?.dirty === true ? 'Uncommitted changes captured' : source?.dirty === false ? 'Clean at capture' : 'Content fingerprint captured'}</dd></div>
        <div><dt>Python files</dt><dd>{source?.file_count ?? '—'}</dd></div></dl>
      <p>{run.provider === 'demo' ? 'This source is a deterministic fixture.' : 'The checkout is revalidated when you approve. Changes block approval and require a new run.'}</p>
    </section>
    <section className="receipt-card"><div className="receipt-title"><Sparkles size={16} /><h3>Inference receipt</h3></div>
      <dl><div><dt>Planner</dt><dd>{provider?.model ?? 'Not recorded'}</dd></div>
        {provider?.provider && <div><dt>Provider</dt><dd>{providerNames[provider.provider]}</dd></div>}
        <div><dt>Model requests</dt><dd>{provider?.attempts ?? '—'}</dd></div>
        {run.supplied_regression && <div><dt>Regression test</dt><dd>Operator-supplied</dd></div>}
        <div><dt>Reported usage</dt><dd>{provider?.usage ? `${provider.usage.total_tokens.toLocaleString()} tokens` : 'Not reported'}</dd></div>
        <div><dt>Output ceiling</dt><dd>{run.provider === 'demo' ? 'No model call' : provider?.limits.output_tokens ? `${provider.limits.output_tokens.toLocaleString()} tokens` : 'Not recorded'}</dd></div>
        {provider?.disclosure && <>
          <div><dt>Files sent</dt><dd>{provider.disclosure.paths.join(', ')}</dd></div>
          <div><dt>Source review SHA-256</dt><dd><code>{provider.disclosure.sha256}</code></dd></div>
        </>}</dl>
      <p>{run.provider === 'demo' ? 'No model request was made.' : run.provider === 'ollama'
        ? 'Inference ran on the local Ollama server with a token limit and timeout.'
        : 'OpenAI requests use the workspace spending limit and per-request token and time limits.'}</p>
    </section>
    {!!run.repair_attempts?.length && <section className="receipt-card">
      <div className="receipt-title"><Workflow size={16} /><h3>Repair attempts</h3></div>
      {run.repair_attempts.map(attempt => <details key={attempt.number}>
        <summary>Attempt {attempt.number} · {attempt.verification.replaceAll('_', ' ')}</summary>
        {attempt.error && <p>{attempt.error}</p>}
        <dl>
          <div><dt>Job execution</dt><dd>{attempt.job_attempt}</dd></div>
          {attempt.provider?.model_version && <div><dt>Model version</dt><dd>{attempt.provider.model_version}</dd></div>}
          {attempt.provider?.duration_ms != null && <div><dt>Response time</dt><dd>{duration(attempt.provider.duration_ms)}</dd></div>}
          {attempt.provider?.stop_reason && <div><dt>Stop reason</dt><dd>{attempt.provider.stop_reason}</dd></div>}
          {attempt.patch_sha256 && <div><dt>Patch SHA-256</dt><dd><code>{attempt.patch_sha256}</code></dd></div>}
        </dl>
        {attempt.checks?.map(check => <p key={check.label}>{check.label} · {check.assessment?.reason}</p>)}
      </details>)}
    </section>}
    {run.execution_record && <ExecutionReceipt execution={run.execution_record} />}
  </div>
}

function ExecutionReceipt({execution}: {execution: NonNullable<Run['execution_record']>}) {
  return <section className="receipt-card runtime-receipt">
    <div className="receipt-title"><Terminal size={16} /><h3>Execution environment</h3></div>
    <dl>
      <div><dt>Runner</dt><dd>{execution.runner}{execution.architecture && ` · ${execution.architecture}`}</dd></div>
      {execution.image_id && <div><dt>Image ID</dt><dd><code>{execution.image_id}</code></dd></div>}
      {execution.python_version && <div><dt>Python</dt><dd>{execution.python_version}</dd></div>}
      {execution.framework && <div><dt>Test framework</dt><dd>{execution.framework}</dd></div>}
      {execution.dependency_lock_sha256 && <div><dt>Dependency lock SHA-256</dt><dd><code>{execution.dependency_lock_sha256}</code></dd></div>}
      <div><dt>Harness SHA-256</dt><dd><code>{execution.harness_sha256}</code></dd></div>
    </dl>
  </section>
}
