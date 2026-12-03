import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, CheckCircle2, GitPullRequest, LoaderCircle } from 'lucide-react'
import { api } from './api'
import type { Config, Publication, PublicationPreview, Run } from './types'

export type PublicationPhase = 'idle' | 'publishing' | 'failed' | 'destination-unavailable'

type PublicationBlock = {label: string; detail?: string}

export function publicationBlock(run: Run, config: Config | null): PublicationBlock | null {
  if (run.provider === 'demo') return {label: 'Local sample'}
  if (run.status === 'failed' || run.status === 'rejected') return {label: 'Patch blocked'}
  if (run.status !== 'approved') return {label: run.status === 'review' ? 'Requires approval' : 'Awaiting verification'}
  if (run.integrity_valid === false) return {label: 'Integrity check failed', detail: 'Verify a new repair before publishing.'}
  if (run.integrity_valid !== true) return {label: 'Checking integrity…'}
  const revision = run.source_revision
  if (revision?.kind !== 'git' || revision.dirty !== false || !/^[0-9a-f]{40}$/.test(revision.commit ?? '')) {
    return {label: 'Requires a clean Git revision', detail: 'Run the repair against a clean registered Git checkout with a SHA-1 commit.'}
  }
  if (!config) return {label: 'Checking configuration…'}
  if (!run.repository_id || !Object.hasOwn(config.github_issue_repositories ?? {}, run.repository_id)) {
    return {label: 'Setup required', detail: 'Map this checkout in FIXFORGE_GITHUB_TARGETS and restart FixForge.'}
  }
  if (!config.github_publish_configured) {
    return {label: 'Setup required', detail: 'Configure the GitHub App for this repository and restart FixForge.'}
  }
  if (!run.decision?.publication_target) {
    return {label: 'Destination approval required', detail: 'Verify and approve a new repair for this GitHub destination.'}
  }
  return null
}

export function publicationLabel(result: Publication | undefined, blocked: PublicationBlock | null, phase: PublicationPhase) {
  if (result) return result.state === 'closed' ? 'Pull request closed' : result.draft ? 'Draft PR published' : 'PR open for review'
  if (blocked) return blocked.label
  if (phase === 'publishing') return 'Publishing…'
  if (phase === 'failed') return 'Publication failed'
  if (phase === 'destination-unavailable') return 'Destination unavailable'
  return 'Ready to publish'
}

export function GitHubPublication({runId, result, blocked, phase, onPhase, onPublished}: {
  runId: string; result: Publication | undefined; blocked: PublicationBlock | null; phase: PublicationPhase;
  onPhase: (phase: PublicationPhase) => void; onPublished: (result: Publication) => void
}) {
  const [preview, setPreview] = useState<PublicationPreview | null>(null)
  const [checking, setChecking] = useState(false)
  const [error, setError] = useState('')
  const heading = useRef<HTMLHeadingElement>(null)
  const reviewButton = useRef<HTMLButtonElement>(null)
  const busy = checking || phase === 'publishing'

  useEffect(() => {
    if (preview) heading.current?.focus()
  }, [preview])

  const review = async () => {
    setChecking(true)
    setError('')
    onPhase('idle')
    try {
      setPreview(await api<PublicationPreview>(`/runs/${runId}/publication-preview`))
    } catch (exc) {
      setError((exc as Error).message)
      onPhase('destination-unavailable')
    } finally {
      setChecking(false)
    }
  }
  const publish = async () => {
    if (!preview) return
    onPhase('publishing')
    setError('')
    try {
      const published = await api<Publication>(`/runs/${runId}/publication`, {sha256: preview.sha256})
      onPublished(published)
      onPhase('idle')
      requestAnimationFrame(() => heading.current?.focus())
    } catch (exc) {
      setError((exc as Error).message)
      onPhase('failed')
    }
  }
  const cancel = () => {
    onPhase('idle')
    setError('')
    setPreview(null)
    requestAnimationFrame(() => reviewButton.current?.focus())
  }

  return <section className={`panel publication-panel${result ? ' publication-saved' : ''}`} aria-labelledby="publication-heading">
    <div className="panel-heading"><h2 id="publication-heading" ref={heading} tabIndex={-1}>
      {result && result.state === 'open' ? <CheckCircle2 size={18} /> : <GitPullRequest size={18} />}
      {result ? publicationLabel(result, blocked, phase) : preview && !blocked ? 'Confirm GitHub publication' : 'GitHub publication'}
    </h2></div>
    <div className="publication-content">
      {result ? <>
        <dl className="publication-details">
          <dt>Human approval</dt><dd>Recorded for the verified patch</dd>
          <dt>Publication</dt><dd>{result.state === 'closed' ? 'Closed pull request' : result.draft ? 'Draft pull request' : 'Open pull request'}</dd>
          <dt>Merge policy</dt><dd>Maintainers review and merge on GitHub</dd>
        </dl>
        <div className="publication-actions"><a className="button secondary" href={result.url} target="_blank" rel="noreferrer">
          View pull request #{result.number}<ArrowUpRight size={14} /></a></div>
      </> : blocked ? <p>{blocked.detail ?? blocked.label}</p> : <>
        {preview ? <>
          <p>Confirm the exact approved patch, source commit, and destination before opening a draft.</p>
          <dl className="publication-details">
            <dt>Repository</dt><dd><code>{preview.repo}</code></dd>
            <dt>Base branch</dt><dd><code>{preview.base}</code></dd>
            <dt>Verified commit</dt><dd><code>{preview.base_commit}</code></dd>
            <dt>Repair branch</dt><dd><code>{preview.branch}</code></dd>
            <dt>Patch SHA-256</dt><dd><code>{preview.patch_sha256}</code></dd>
            <dt>Evidence SHA-256</dt><dd><code>{preview.evidence_sha256}</code></dd>
          </dl>
        </> : <p>Review the destination for this approved patch.</p>}
        {error && <p className="publication-error" role="alert">{error}</p>}
        <div className="publication-actions">
          {preview ? <>
            <button className="button secondary" disabled={busy} onClick={cancel}>Cancel</button>
            <button className="button primary" disabled={busy} onClick={() => {void publish()}}>
              {busy ? <><LoaderCircle size={14} className="spin" />Publishing…</> : <><GitPullRequest size={14} />Publish draft PR</>}
            </button>
          </> : <button className="button secondary" ref={reviewButton} disabled={busy} onClick={() => {void review()}}>
            {checking ? <><LoaderCircle size={14} className="spin" />Loading destination…</> : 'Review GitHub destination'}
          </button>}
        </div>
      </>}
    </div>
  </section>
}
