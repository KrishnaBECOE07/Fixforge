export type Check = {
  label: string; passed: boolean; exit_code: number; timed_out: boolean;
  duration_ms: number; log: string; runner: string;
  assessment?: {accepted: boolean; reason: string; expected_failure?: boolean; test_identity_sha256: string};
  report: {tests: number; failures: number; errors: number; skipped: number;
    test_ids?: string[]; outcomes?: Record<string, {outcome: string; exception: string | null;
      category: string | null; production_frames: string[]}>;
    coverage?: Record<string, {covered: number; statements: number}>} | null;
}
export type Change = {path: string; before: string; after: string; diff: string; kind: string; additions: number; deletions: number}
export type InferenceProvider = 'openai' | 'ollama'
type AttemptReceipt = {model: string; model_version?: string | null; prompt_version?: string;
  duration_ms?: number | null; stop_reason?: string}
type SymbolReference = {path: string; symbol: string}
type IndexReceipt = {version: number; parsed_files: number; reused_files: number; relinked_files: number;
  changed_files: Record<'added' | 'modified' | 'removed', string[]>; invalidated_dependencies: string[]}
export type Run = {
  id: string; title: string; body: string; repo: string; number: number | null; provider: 'demo' | InferenceProvider;
  created_at: string; updated_at: string; status: string; stage: string; error: string | null;
  tags: string[]; fixture_id?: string; repository_id?: string; issue_url?: string; duration_ms?: number;
  expected_outcome?: 'verified' | 'blocked'; publication?: Publication;
  supplied_regression?: string; reviewed_model?: string;
  job_attempt?: number; retry_at?: string | null;
  repair_attempts?: {number: number; job_attempt: number; verification: string; error?: string | null;
    patch_sha256?: string | null; provider?: AttemptReceipt | null; checks?: Check[]}[];
  events: {seq: number; at: string; stage: string; title: string; detail: string; hash: string}[];
  checks: Check[]; files: Change[]; rationale?: string; plan?: string[]; integrity_valid?: boolean;
  index: {path: string; symbols: {name: string; line: number; kind: string; qualified_name?: string;
    callers?: SymbolReference[]; calls?: SymbolReference[]; tests?: SymbolReference[]; inherits?: SymbolReference[]}[];
    imports: string[]; dependencies?: string[]; lines: number; relevance: number}[];
  index_receipt?: IndexReceipt;
  source_revision?: {kind: string; commit: string | null; dirty: boolean | null; file_count: number;
    identity_sha256: string; captured_at: string};
  provider_record?: {model: string; attempts: number; usage: {input_tokens: number; output_tokens: number; total_tokens: number} | null;
    provider?: InferenceProvider;
    limits: {context_chars?: number; output_tokens?: number; timeout_seconds?: number};
    disclosure?: {sha256: string; paths: string[]}};
  execution_record?: {runner: 'Docker' | 'local Python'; harness_sha256: string;
    image_id?: string; image_reference?: string; architecture?: string; python_version?: string;
    framework?: string; dependency_lock_sha256?: string | null};
  evidence: null | {version?: number; patch_sha256: string; manifest_sha256: string; source_sha256: string;
    execution_mode: string; provider: string; contracts: Record<string, boolean>; limitations: string[]};
  decision: {action: string; note: string; at: string; publication_target?: ApprovalTarget | null} | null;
  review_publication_target?: (ApprovalTarget & {sha256: string}) | null;
}
export type SourcePreview = {
  provider: InferenceProvider; model: string; sha256: string; issue_url?: string | null;
  repair_policy?: {candidate_attempt_limit: number};
  context_budget?: {token_limit: number; input_token_upper_bound: number};
  input: {issue: {title: string; body: string}; supplied_regression?: string;
    untrusted_repository: {path: string; source: string; start_line?: number; end_line?: number}[]};
}
export type ReadinessCheck = {status: 'ready' | 'blocked' | 'skipped'; detail: string; hint?: string}
export type Readiness = {checks: Record<'repository' | 'model' | 'docker' | 'image', ReadinessCheck>}
export type Diagnostics = {checks: Record<'engine' | 'repository' | 'docker' | 'image' | 'openai' | 'ollama' | 'publishing', ReadinessCheck>}
export type RepositoryStatus = {
  id: string; python_files: number | null; readiness: ReadinessCheck;
  source: {kind: 'git' | 'directory'; branch: string | null; commit: string | null; dirty: boolean | null} | null;
  github: {repo: string; base: string} | null;
}
export type PublicationPreview = {
  repo: string; base: string; base_commit: string; branch: string;
  patch_sha256: string; evidence_sha256: string; sha256: string;
}
type ApprovalTarget = {repo: string; base: string; source_commit: string | null}
export type Publication = {url: string; number: number; state: 'open' | 'closed'; draft: boolean; reused: boolean}
export type Fixture = {id: string; repo: string; number: number; title: string; body: string; tags: string[]; expected_outcome?: 'verified' | 'blocked'}
export type Config = {version?: string; model: string; ai_provider: InferenceProvider; ai_configured: boolean; repositories: string[]; scope: string; github_configured: boolean;
  providers?: Record<InferenceProvider, {model: string; configured: boolean}>;
  github_issue_repositories?: Record<string, string>;
  github_publish_configured?: boolean;
  github_app_install_url?: string | null;
  limits?: {context_chars: number; output_tokens: number; provider_timeout_seconds: number; attempts: number}}
export type ModelOutcome = {
  provider: InferenceProvider; model: string | null; regression_origin: 'operator' | 'model';
  completed: number; in_progress: number; reached_review: number; failures: Record<string, number>;
  timed_runs: number; p50_duration_ms: number | null; p95_duration_ms: number | null;
}
export type Metrics = {total: number; completed: number; verified: number; approved: number; failed: number;
  success_rate: number | null; mean_duration_ms: number | null; demo_runs: number; ai_runs: number;
  model_outcomes?: ModelOutcome[]; operational?: OperationalMetrics}
export type OperationalMetrics = {
  repair_success_rate: number | null; verified: number; completed: number;
  mean_repair_ms: number | null; p50_repair_ms: number | null; p95_repair_ms: number | null;
  mean_queue_wait_ms: number | null; queued_runs_measured: number;
  model_timeout_rate: number | null; model_timeouts: number; model_requests: number;
  verification_failure_rate: number | null; verification_failures: number; verification_checks: number;
  retry_rate: number | null; retried_runs: number; started_runs: number; candidate_retries: number;
  docker_execution_ms: number; docker_checks: number; total_tokens: number; token_usage_samples: number;
  github_publication_failures: number; github_publication_attempts: number;
}
