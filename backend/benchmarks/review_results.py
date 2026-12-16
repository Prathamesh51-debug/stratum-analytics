"""Recheck saved evidence without making API requests and write a comparison report."""
import argparse
import hashlib
import json
import statistics
from pathlib import Path

from benchmarks.compare_models import ROOT, grade, summarize, write_json


def review(directory):
    directory = Path(directory).resolve()
    data = json.loads((directory / 'results.json').read_text(encoding='utf-8'))
    cases = {c['id']: c for c in json.loads((directory / 'questions.json').read_text(encoding='utf-8'))}
    documents = json.loads((directory / 'documents.json').read_text(encoding='utf-8'))
    rows = data['results']
    identities = [(r['provider'], r['id']) for r in rows]
    if len(identities) != len(set(identities)):
        raise ValueError('Duplicate provider/question results cannot be scored')
    if len(cases) != 100 or len(documents) != 10:
        raise ValueError('Unexpected question or document manifest')
    for document in documents:
        if hashlib.sha256(Path(document['pdf']).read_bytes()).hexdigest() != document['sha256']:
            raise ValueError('A benchmark PDF changed after preparation')
    for row in rows:
        if row['id'] not in cases or row['provider'] not in {'openai', 'anthropic'}:
            raise ValueError('Unknown benchmark result')
        row.setdefault('initial_evidence_passed', row['evidence_passed'])
        row['evidence_passed'] = grade(cases[row['id']], row)
        row['usable_verified'] = row['evidence_passed'] and row['reply'] is not None and row['error'] is None
    summary = summarize(rows)
    for provider, stats in summary.items():
        selected = [r for r in rows if r['provider'] == provider]
        stats.update(usable_verified=sum(r['usable_verified'] for r in selected),
                     api_calls=sum(r['api_calls'] for r in selected),
                     input_tokens=sum(r['usage']['input_tokens'] for r in selected),
                     output_tokens=sum(r['usage']['output_tokens'] for r in selected),
                     mean_seconds=statistics.mean(r['elapsed_seconds'] for r in selected) if selected else None)
    data.update(summary=summary, grading_version='semantic-tool-evidence-v2',
                grading_source_sha256=hashlib.sha256(Path(__file__).with_name('compare_models.py').read_bytes()).hexdigest(),
                grading_note='Equivalent tools are accepted only when their arguments and numerical evidence match the same reference. No new model requests were made when rescoring.')
    write_json(directory / 'reviewed-results.json', data)
    lines = ['# GPT-6 Luna vs Claude Haiku 5.5', '',
             '100 identical questions per model across 10 distinct synthetic PDFs. Both providers used the same tool catalog, JSON response schema, thinking disabled, seven-call limit, and 1,300 output-token limit per call.', '',
             '| Measure | GPT-6 Luna | Claude Haiku 5.5 |', '|---|---:|---:|']
    metrics = [('Questions attempted', 'completed'), ('Correct numerical tool evidence', 'evidence_passed'),
               ('Parsed replies with correct tool evidence (not narrative accuracy)', 'usable_verified'), ('Valid structured replies', 'structured_replies'),
               ('API/response errors', 'errors'), ('Median seconds per question', 'median_seconds'),
               ('95th-percentile seconds per question', 'p95_seconds'), ('API calls', 'api_calls'),
               ('Input tokens', 'input_tokens'), ('Output tokens', 'output_tokens'), ('Estimated USD', 'estimated_usd')]
    for label, key in metrics:
        lines.append(f"| {label} | {summary['openai'][key]} | {summary['anthropic'][key]} |")
    lines += ['', '## Results by task', '', '| Task | Luna verified and usable | Haiku verified and usable |', '|---|---:|---:|']
    for category in sorted({c['category'] for c in cases.values()}):
        counts = [sum(r['usable_verified'] and r['provider'] == p and r['category'] == category for r in rows) for p in ('openai', 'anthropic')]
        lines.append(f'| {category} | {counts[0]}/10 | {counts[1]}/10 |')
    lines += ['', '## Failures', '']
    failures = [r for r in rows if not r['usable_verified']]
    lines.extend([f"- {r['provider']}, {r['id']}: error={r['error']}, numerical evidence={r['evidence_passed']}" for r in failures] or ['No failed responses in the saved results.'])
    lines += ['', '## Interpretation and limits', '',
              '- A numerical-evidence pass means a registered tool returned the independently expected value; it does not prove every sentence of the written answer is correct.',
              '- Written replies and additional claims require separate review. Narrative review status is retained on each result.',
              '- These are ten task families repeated across ten domains, not 100 independent kinds of reasoning.',
              '- The PDF format is controlled and extractable. PDF text and extracted tables were supplied identically; this is not native PDF vision, OCR, scanned-document evaluation, or a new PDF-upload feature.',
              '- The app\'s existing Python tools perform arithmetic. This measures the models selecting tools and explaining results, not unaided numerical reasoning.',
              '- Cost is estimated from reported token usage at $0.10/M input and $0.50/M output. Cache input is conservatively priced at the normal rate; invoice totals may differ.',
              '- The earlier pilot is a separate run and is excluded from these scores and costs. It cost approximately $0.02.',
              '- The original live grades remain in results.json. reviewed-results.json preserves initial grades and applies the same corrected semantic evidence rules to both models.',
              '- No production model setting was changed.', '',
              '## Evidence files', '', '[Reviewed results](reviewed-results.json) · [Original results](results.json) · [Questions and references](questions.json) · [PDF manifest](documents.json) · [Run settings](run-settings.json)']
    (directory / 'comparison.md').write_text('\n'.join(lines), encoding='utf-8')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    if args.directory.resolve().parent != (ROOT / '.run' / 'model-benchmark').resolve():
        parser.error('Select a local benchmark run directory')
    print(json.dumps(review(args.directory), indent=2))
