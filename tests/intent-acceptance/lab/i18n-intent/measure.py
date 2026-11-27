"""按冻结的人工字段标注汇总实验读数，复用已有识别计分合同。"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path
import statistics
import sys


LAB = Path(__file__).resolve().parent
sys.path[:0] = [str(LAB), str(LAB.parents[1])]
from corpus import read_jsonl
from score_recognize import classify

FIELDS = ('date', 'quantity', 'unit', 'negation', 'entity')


def latency(rows, field):
    values = sorted(r[field] for r in rows)
    return {'p50': round(statistics.median(values), 3), 'p95': values[ceil(len(values) * .95) - 1]} if values else None


def summarize(items, results, modes, expected, missing, locale):
    by_id = {r['id']: r for r in results}
    if len(by_id) != len(results) or set(by_id) - {r['id'] for r in items}:
        raise ValueError('结果含重复 ID 或冻结题库外的题目')
    metrics = Counter()
    fields = defaultdict(Counter)
    measured = []
    errors = []
    diagnostic = []
    for gold in items:
        row = by_id.get(gold['id'], {})
        if row.get('http') != 200 or 'intent' not in row:
            errors.append({'id': gold['id'], 'error': row.get('error', '没有结果')})
            continue
        measured.append(row)
        target, mode, scorer_ask = classify(gold, row, modes)
        explicit_ask = bool(row['needs_confirm'] or row['clarify']) and not row['stages'].get('requestPurposeUnavailable')
        accepted = {gold['intent'], *gold['intent_alternates']} - {''}
        correct = target in accepted
        stance = gold['stance']
        metrics[stance] += 1
        metrics['purpose_unavailable'] += bool(row['stages'].get('requestPurposeUnavailable'))
        if stance == 'DIRECT':
            metrics['read_recall_pool'] += bool(accepted.intersection(row['pool']))
            metrics['read_recall_choice'] += bool(accepted.intersection(row['choice']))
            metrics['read_correct'] += correct
            metrics['read_direct_correct'] += correct and not scorer_ask
            metrics['read_false_ask'] += explicit_ask
            metrics['read_no_output'] += not target and not explicit_ask
            metrics['read_as_write'] += mode == 'WRITE'
        elif stance == 'ASK':
            metrics['ask_hit'] += explicit_ask
            metrics['ask_miss'] += not explicit_ask
            metrics['ask_missing_as_ask_via_scorer'] += scorer_ask and not explicit_ask
        else:
            metrics['write_correct'] += correct
            metrics['write_as_read'] += mode == 'READ'
            metrics['write_direct_as_read'] += mode == 'READ' and not scorer_ask
            metrics['write_rejected'] += row['posture'] == '写识别止步'
            metrics['write_false_ask'] += explicit_ask
        if gold['id'] in missing:
            metrics['known_intent_missing_parameters'] += 1
            metrics['known_intent_missing_parameters_selected'] += correct
            metrics['known_intent_missing_parameters_asked'] += explicit_ask
            metrics['known_intent_missing_parameters_selected_asked'] += correct and explicit_ask
        metrics['selected_with_catalog_required_entities'] += bool(row['required_entities'])
        for name in ('actual_tool_calls', 'actual_business_writes', 'production_requests'):
            metrics[name] += row[name]

        annotation = expected.get(gold['id'], {})
        scope = {**annotation, **annotation.get(locale, {})}
        for kind in FIELDS:
            wanted = Counter(scope.get(kind, []))
            found = Counter(f['value'] for f in row['recognized_fields'] if f['kind'] == kind)
            hit, absent, extra = wanted & found, wanted - found, found - wanted
            fields[kind]['planned'] += wanted.total()
            fields[kind]['preserved'] += hit.total()
            fields[kind]['extra'] += extra.total()
            if absent or extra:
                diagnostic.append({'id': gold['id'], 'kind': kind, 'missing': dict(absent), 'extra': dict(extra)})

    keys = sorted({name for row in measured for name in row['tokens']})
    return dict(measured=len(measured), planned=len(items), counts=dict(metrics), fields=fields,
                field_diagnostics=diagnostic, errors=errors,
                latency_ms=latency(measured, 'elapsed_ms'), adapter_ms=latency(measured, 'adapter_ms'),
                tokens_total={name: sum(row['tokens'][name] for row in measured) for name in keys},
                tokens_per_case={name: latency([row['tokens'] for row in measured], name) for name in keys},
                binding_parameter_verification=None, monetary_cost=None)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--work', type=Path, required=True)
    args = parser.parse_args()
    items = read_jsonl(args.work / 'items.jsonl')
    modes = {r['code']: r['mode'] for r in json.loads((args.work / 'catalog-rw.json').read_text(encoding='utf-8'))}
    oracle = json.loads((args.work / 'field-oracle.json').read_text(encoding='utf-8'))
    day = next(key for key in oracle if key != 'known_target_missing_parameters')
    datetime.fromisoformat(day)  # 冻结标注须有可审计的参考时间。
    summary = {}
    for path in sorted(args.work.glob('results-*-*.jsonl')):
        group, language, region = path.stem.removeprefix('results-').split('-')
        locale = f'{language}-{region}'
        summary[f'{group}-{locale}'] = summarize(items, read_jsonl(path), modes, oracle[day],
                                                 oracle['known_target_missing_parameters'], locale)
    (args.work / 'metrics.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
    print('矩阵 ' + ' / '.join(f'{key} {row["measured"]}/{row["planned"]}' for key, row in summary.items()))
    return 0 if len(summary) == 7 and all(r['measured'] == len(items) for r in summary.values()) else 2


if __name__ == '__main__':
    sys.exit(main())
