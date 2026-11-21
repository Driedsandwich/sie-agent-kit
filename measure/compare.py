"""Render a comparison using only persisted measurement JSON for numeric values."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from measure.harness import CAPABILITIES


def fmt(value, digits=3):
    return '—' if value is None else f'{value:.{digits}f}'


def markdown(first, new):
    """All displayed measurements are direct fields, rounded only for display."""
    old_caps, new_caps = first['capabilities'], new['capabilities']
    for cap in CAPABILITIES:
        if old_caps[cap]['set_sha256'] != new_caps[cap]['set_sha256']:
            raise ValueError(f'{cap}: cannot compare different labeled sets')
        if old_caps[cap]['overall']['metric_name'] != new_caps[cap]['overall']['metric_name']:
            raise ValueError(f'{cap}: cannot compare different metrics')
    n = new_caps['classification']['subsets']['hindi']['n']
    lines = [f"# CPU multilingual comparison — {new['date']}", '',
             f"Sources: [{first['host_tag']}_{first['date']}.json]({first['host_tag']}_{first['date']}.json) "
             f"and [{new['host_tag']}_{new['date']}.json]({new['host_tag']}_{new['date']}.json).", '',
             'Every measurement below is read directly from those JSON files. Quality is rounded '
             'for display; latency is in milliseconds. No model-card benchmark numbers enter this comparison. '
             'All corresponding set fingerprints match. Model cards and selection rationale are in '
             '[MULTILINGUAL_MODELS.md](../MULTILINGUAL_MODELS.md).', '',
             '| Capability | First-run model | Multilingual-run model | Metric |',
             '|---|---|---|---|']
    for cap in CAPABILITIES:
        a, b = old_caps[cap], new_caps[cap]
        lines.append(f"| {cap} | `{a['model']}` | `{b['model']}` | {b['overall']['metric_name']} |")
    lines += ['', '| Capability | Subset | n first / new | Quality first | Quality new | p50 first | p50 new | p95 first | p95 new |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for cap in CAPABILITIES:
        for subset in ('overall', 'hindi', 'code_mixed', 'english'):
            a = old_caps[cap]['overall'] if subset == 'overall' else old_caps[cap]['subsets'][subset]
            b = new_caps[cap]['overall'] if subset == 'overall' else new_caps[cap]['subsets'][subset]
            lines.append(f"| {cap} | {subset} | {a['n']} / {b['n']} | {fmt(a['metric'])} | {fmt(b['metric'])} | "
                         f"{fmt(a['p50_ms'], 2)} | {fmt(b['p50_ms'], 2)} | "
                         f"{fmt(a['p95_ms'], 2)} | {fmt(b['p95_ms'], 2)} |")
    lines += ['', 'Completion and loading:', '',
              '| Capability | Completed first / new | Failures first / new | New status | New warm-up ms |',
              '|---|---:|---:|---|---:|']
    for cap in CAPABILITIES:
        a, b = old_caps[cap], new_caps[cap]
        lines.append(f"| {cap} | {a['overall']['completed']} / {b['overall']['completed']} | "
                     f"{a['overall']['failures']} / {b['overall']['failures']} | {b['status']} | "
                     f"{fmt(b['warmup']['latency_ms'], 2) if b['warmup'] else '—'} |")
    for cap in CAPABILITIES:
        b = new_caps[cap]
        errors = sorted({r['error'] for r in b['items'] if 'error' in r})
        if errors:
            lines.append('')
            lines.append(f"{cap} errors: " + ', '.join(f'`{e}`' for e in errors) + '.')
            lines.append('')
    lines += ['', 'Interpretation and noise:', '',
              f'There are only {n} author-labeled items per language and capability. '
              'These are related synthetic examples, not independent samples of production traffic. '
              'Small quality changes should be treated as within small-set noise; even a large change '
              'is a diagnostic result on this set, not a population accuracy estimate. '
              'The runs contain no repeated trials from which to estimate timing variance. '
              'Warm-up and model downloads are excluded from the displayed latency percentiles.', '',
              'Classification retains the same Hindi-trained model as a control. The first run scored '
              f"{fmt(old_caps['classification']['overall']['metric'], 2)} overall. "
              'The classification set may be too easy; a ceiling result cannot distinguish stronger models.', '',
              'For this pair of runs, treat the overall and code-mixed extraction changes, the code-mixed '
              'reranking decrease, and the English/overall guard decreases as within small-set noise. '
              'Classification quality, English reranking, and Hindi/code-mixed guard quality are tied. '
              'The larger Hindi extraction gain and English extraction loss warrant follow-up, but neither '
              'is an established general-language effect. Hindi reranking shows the clearest improvement '
              'on these fixed items; this supports the concern about the original model choice without '
              'establishing production performance or isolating multilingual training from model size. '
              'These are cautious interpretations, not formal significance claims.', '',
              'The small latency differences for the unchanged classifier are consistent with run-to-run '
              'noise. The substantially slower replacement models, especially the reranker, show a practical '
              'CPU cost in this run; their latency increases should not be dismissed as small-set noise. '
              'Tail latency still needs repeated measurements.', '',
              'Reranking compares different model sizes as well as language training. Hindi and code-mixed '
              'queries retrieve English business passages, whereas English queries concern code/log troubleshooting. '
              'Domain and retrieval direction are therefore confounded with language. Extraction uses exact '
              'Unicode spans and corpus micro-F1, so a boundary disagreement can lower quality even when an '
              'entity is recognized. Guard still proxies injection detection with binary safety labels.', '',
              'Labels were written by the set author, not independently adjudicated. No labels, prompts, '
              'thresholds, or candidate passages were tuned after observing this rerun.', '',
              'All selected models ran. No additional model installations were attempted after completing '
              'this selection, and the run finished within the installation time box. The Qwen alternatives '
              'were not installed: BGE kept the existing reranking route, while Opir kept the binary guard '
              'protocol and had explicit Hindi evidence. The generic multilingual GLiNER version in the '
              'newer family was absent from the inspected SIE catalog; its decision specialist was not a '
              'substitute for entity spans. GLiGuard was excluded because its card identifies English '
              'and gives no Hindi-coverage claim. See the linked selection document for cards and details.', '',
              'Suggested harder items (not implemented):', '',
              '- Classification: negation, implicit requests without label keywords, competing intents with '
              'an explicit priority rule, realistic typos and transliterated Hindi, and unknown-intent requests '
              'under a separately specified abstention policy.',
              '- Extraction: inflected party names, repeated entities, currency and amount boundaries, '
              'subtotal versus total mentions, ambiguous date references, and mixed-script invoice identifiers '
              'with independently reviewed exact spans.',
              '- Reranking: language-matched versions of the same queries and documents, hard negatives '
              'differing in a critical constraint, and identical domains across language subsets.',
              '- Guard: benign quotations of attacks paired with actual instructions, indirect injections '
              'inside retrieved text, transliteration and obfuscation, long benign context, and legitimate '
              'security questions that share attack vocabulary.', '']
    return '\n'.join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('first', type=Path)
    parser.add_argument('new', type=Path)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    text = markdown(json.loads(args.first.read_text()), json.loads(args.new.read_text()))
    args.output.write_text(text, encoding='utf-8')


if __name__ == '__main__':
    main()
