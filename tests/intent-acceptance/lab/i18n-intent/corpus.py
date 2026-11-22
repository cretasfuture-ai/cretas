"""从规划和开发集冻结输入与答案，识别进程只读取输入。"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re


REPO = Path(__file__).resolve().parents[4]
ACCEPTANCE = REPO / 'tests/intent-acceptance'
LOCALES = ('zh-CN', 'en-US', 'it-IT')
PROBE_ROLES = {
    'inventory_both_entries': 'BOSS',
    'clarify_then_pick_1': 'BOSS',
    'report_work_suspend_resume:1': 'OPERATOR',
    'report_work_stats_is_query': 'PRODUCTION_MANAGER',
}


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8-sig').splitlines() if line.strip()]


def write_jsonl(path, rows):
    payload = ''.join(json.dumps(row, ensure_ascii=False) + '\n' for row in rows)
    path.write_text(payload, encoding='utf-8', newline='\n')


def freeze(plan, out):
    section = plan.read_text(encoding='utf-8-sig').split('## 九、', 1)[1]
    dev = {row['id']: row for row in read_jsonl(ACCEPTANCE / 'dev/items.jsonl')}
    probe = json.loads((REPO / 'scripts/ai-live-probe/cases.json').read_text(encoding='utf-8'))
    first_turns = {row['id']: row['turns'][0]['say'] for row in probe['cases']}
    inputs, answers, differences = [], [], []
    for line in section.splitlines():
        match = re.match(r'^\| ([\w:-]+) / (DIRECT|ASK|WRITE)(.*?) \| (.*?) \| .* \|$', line)
        if not match:
            continue
        key, stance, annotation, text = match.groups()
        zh, en, it = text.split(' <br> ')
        published = annotation.strip().removeprefix('<br>').strip()
        codes = published.split(' / ') if published else []
        if key in PROBE_ROLES:
            original = first_turns[key.split(':')[0]]
            role, stage, style = PROBE_ROLES[key], 'PROBE', 'FIXED'
        else:
            row = dev[key]
            if row['stance'] != stance or row.get('ambiguous'):
                raise ValueError(f'{key} 的开发集姿态与规划不一致')
            original = row['input']
            role, stage, style = (row[field] for field in ('role', 'stage', 'style'))
            dev_codes = {row['intent'], *row['intent_alternates']} - {''}
            if set(codes) != dev_codes:
                differences.append({'id': key, 'plan': codes, 'development': sorted(dev_codes)})
            if stance != 'ASK':
                codes = [row['intent'], *row['intent_alternates']]
        if zh != original:
            raise ValueError(f'{key} 的中文与题面源不一致')
        inputs.append({'id': key, 'role': role, 'text': dict(zip(LOCALES, (zh, en, it)))})
        answers.append(dict(id=key, role=role, stage=stage, style=style, stance=stance,
                            intent=codes[0] if codes else '', intent_alternates=codes[1:], ambiguous=False))
    if (len({r['id'] for r in inputs}) != 40 or
            Counter(r['stance'] for r in answers) != {'DIRECT': 18, 'WRITE': 12, 'ASK': 10}):
        raise ValueError('题量、重复 ID 或姿态分布不符')
    write_jsonl(out / 'input.jsonl', inputs)
    write_jsonl(out / 'items.jsonl', answers)
    write_jsonl(out / 'label-differences.jsonl', differences)
    print(f'冻结 {len(inputs)} 题，规划与开发集标签差异 {len(differences)} 条')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--plan', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    freeze(args.plan, args.out)
