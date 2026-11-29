import { ArrowUpRight, FlaskConical } from 'lucide-react'

// The published evaluation reused the same four issues in each trial.
// Source: examples/evaluation/README.md, original results and operator-regression repeat.
const trials = [
  {format: 'Full-file edits', regression: 'Model-written', reached: 0, resolved: 0},
  {format: 'Exact text replacements', regression: 'Model-written', reached: 0, resolved: 0},
  {format: 'Exact text replacements', regression: 'Operator-supplied', reached: 2, resolved: 2},
  {format: 'Exact text replacements', regression: 'Operator-supplied', reached: 2, resolved: 2, repeat: true},
]

export function PublishedEvaluation() {
  return <section className="panel published-evaluation" aria-labelledby="evaluation-title">
    <div className="evaluation-link">
      <span className="issue-icon"><FlaskConical size={18} /></span>
      <div><h2 id="evaluation-title">Published four-case evaluation</h2>
        <p>28–29 Nov 2026 · Qwen3 4B · Four Python defects across two repositories · One attempt per issue in each trial</p></div>
      <a className="button secondary" href="https://github.com/KrishnaBECOE07/Fixforge/tree/main/examples/evaluation#results-from-28-november-2026"
        target="_blank" rel="noreferrer">Results and method<ArrowUpRight size={15} /></a>
    </div>
    <div className="table-scroll" tabIndex={0} role="region" aria-label="Published evaluation results">
      <table className="model-outcomes-table published-results" aria-labelledby="evaluation-title">
        <thead><tr><th scope="col">Proposal format</th><th scope="col">Regression author</th>
          <th scope="col">Reached review</th><th scope="col">Passed independent tests</th></tr></thead>
        <tbody>{trials.map(trial => <tr key={`${trial.format}-${trial.regression}-${!!trial.repeat}`}>
          <th scope="row">{trial.format}{trial.repeat && <small>Repeat · 29 Nov</small>}</th><td>{trial.regression}</td><td>{trial.reached} of 4</td>
          <td><strong>{trial.resolved} of 4</strong></td>
        </tr>)}</tbody>
      </table>
    </div>
    <p className="evaluation-note">Each trial reused the same four defects. Independent tests scored the patches after FixForge’s own verification gates.</p>
  </section>
}
