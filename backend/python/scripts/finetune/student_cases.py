"""Offline program-derived targets for TS-DATA-GEN."""
from __future__ import annotations

import hashlib
import io
import json
import random
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BACKEND = ROOT / 'backend/python'
R12 = 'b121960fc9d357fb3b09c05ae527345564dd8710'
PACKAGE = 'backend/python/smartbi/services/upload_ask'
sys.path.insert(0, str(ROOT / 'scripts/finetune'))
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / 'smartbi'))

from ctx_student import serialize_candidates
from distill_common import build_intent_table


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(',', ':')).encode()).hexdigest()


def git_at(root, *args):
    return subprocess.check_output(['git', '-C', str(root), *args], text=True, encoding='utf-8').strip()


def bind_executor(checkout):
    """Import immutable #2160 blobs without depending on the owner's checkout state."""
    checkout = checkout.resolve()
    if not git_at(checkout, 'ls-tree', R12, PACKAGE):
        raise ValueError('Pinned R12 source is unavailable')
    import smartbi.services
    from importlib import import_module

    archived = subprocess.check_output(['git', '-C', str(checkout), 'archive', R12, PACKAGE])
    scratch = tempfile.TemporaryDirectory(prefix='cretas-r12-student-')
    source = Path(scratch.name) / 'upload_ask'
    source.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archived), mode='r:') as bundle:
        for entry in bundle:
            if entry.isfile():
                name = Path(entry.name).relative_to(PACKAGE)
                if len(name.parts) != 1 or name.suffix != '.py':
                    raise ValueError(f'Unexpected pinned package member {name}')
                (source / name).write_bytes(bundle.extractfile(entry).read())
    sys_path = smartbi.services.__path__
    bytecode = sys.dont_write_bytecode
    sys_path.insert(0, str(source.parent))
    try:
        sys.dont_write_bytecode = True
        executor = import_module('smartbi.services.upload_ask.executor')
    finally:
        sys.dont_write_bytecode = bytecode
        sys_path.remove(str(source.parent))
    if not Path(executor.__file__).resolve().is_relative_to(source):
        # An earlier use in the process already loaded the exact same pinned source.
        if getattr(executor, '_student_r12_commit', None) == R12:
            scratch.cleanup()
            return executor
        raise ValueError('Imported executor is outside pinned archive')
    executor._student_r12_commit = R12
    executor._student_r12_archive = scratch
    return executor


HEADERS = (
    ('日期', '车间', '产品', '产量', '单位'),
    ('Date', 'Workshop', 'Product', 'Output', 'Unit'),
    ('Data', 'Reparto', 'Prodotto', 'Produzione', 'Unità'),
)
SCHEMAS = ('scalar', 'dated', 'nested', 'shift', 'period_pivot')


def upload_source(rng, number, schema):
    day, area, item, measure, unit_col = HEADERS[rng.randrange(len(HEADERS))]
    unit = rng.choice(('kg', 'g', 't', 'pcs', '箱'))
    measure = f'{measure} ({unit})'
    if schema in {'shift', 'period_pivot'}:
        area, item = {'shift': ('班组', '配方'), 'period_pivot': ('Linea', 'Famiglia')}[schema]
    columns = [area, item, measure, unit_col]
    extra = {'shift': '库区', 'period_pivot': 'Turno'}.get(schema)
    if extra:
        columns += [extra, '用量 (min)']
    if schema != 'scalar':
        columns.insert(0, day)
    start = date(2023 + number % 4, rng.randrange(1, 13), rng.randrange(1, 24))
    areas = [f'{rng.choice(("A", "B", "C", "D"))}-{rng.randrange(100, 999)}' for _ in range(2)]
    if len(set(areas)) != len(areas):
        areas[1] += 'B'
    items = [f'{prefix}-{rng.randrange(101, 999)}' for prefix in ('P', 'Q', 'R')]
    details = []
    for idx in range(rng.randrange(7, 12)):
        row = {area: areas[idx % 2], item: items[idx % 3],
               measure: None if idx == 3 else rng.randrange(5, 95), unit_col: unit}
        if day in columns:
            row[day] = (start + timedelta(days=idx * rng.choice((1, 3, 7)))).isoformat()
        if extra:
            row.update({extra: f'S-{idx % 3 + 1}', '用量 (min)': rng.randrange(10, 90)})
        details.append(row)
    summary = {**details[0], area: rng.choice(('小计', 'Subtotal', 'Subtotale')),
               measure: sum(r[measure] or 0 for r in details)}
    rng.shuffle(columns)
    metadata = [{"original_name": name, "is_group_key": True, "is_dimension": True}
                for name in (area, item)]
    if extra:
        metadata.append({'original_name': extra, 'is_group_key': True, 'is_dimension': True})
    if day in columns:
        metadata.append({'original_name': day, 'is_time': True})
    return columns, metadata, details, summary, (day, area, item, measure, unit)


def independent_total(details, semantic, day, unit):
    """Recompute from detail values prior to injecting subtotal rows."""
    grouped = defaultdict(list)
    for row in details:
        if 'filter' in semantic and row[semantic['filter']['column']] != semantic['filter']['value']:
            continue
        key = tuple(row[column] for column in semantic.get('groups', []))
        grain = semantic.get('grain')
        if grain:
            stamp = date.fromisoformat(row[day])
            if grain == 'week':
                stamp -= timedelta(days=stamp.weekday())
            key += (stamp.isoformat()[:7] if grain == 'month' else stamp.isoformat(),)
        grouped[key].append(row[semantic['measure']])
    cells = []
    agg = semantic['agg']
    for key, values in sorted(grouped.items()):
        present = [Decimal(value) for value in values if value is not None]
        if agg == 'count':
            value = len(present)
        else:
            value = {'sum': sum, 'min': min, 'max': max,
                     'mean': lambda nums: sum(nums) / len(nums)}[agg](present) if present else None
        cells.append([list(key), decimal_text(value)])
    return {'rows': cells, 'unit': '' if agg == 'count' else unit,
            'matched_rows': sum(map(len, grouped.values()))}


def to_plan(executor, semantic):
    from smartbi.services.upload_ask.entity_scan import Entity

    payload = {'measures': [{'id': 'm1', 'col': semantic['measure'], 'agg': semantic['agg']}]}
    groups = [{'col': col} for col in semantic.get('groups', [])]
    if 'grain' in semantic:
        groups.append({'grain': semantic['grain']})
    if groups:
        payload.update(kind='grouped', group_by=groups)
    entities = []
    if match := semantic.get('filter'):
        col, value = match['column'], match['value']
        entities.append(Entity('e1', 'value', 0, len(value), value, value, ((col, value),)))
        payload['filters'] = [{'col': col, 'op': 'eq', 'ent': ['e1']}]
    return executor.Plan.model_validate(payload), entities


def actual_total(executor, frame, card, plan, entities):
    result = executor.execute(frame, card, plan, entities)
    return {'rows': [[list(r.keys), decimal_text(r.cells[0].value)]
                     for r in result.rows], 'unit': result.units[0], 'matched_rows': result.matched_rows}


def decimal_text(value):
    return None if value is None else format(Decimal(value).normalize(), 'f')


def upload_case(executor, rng, number, split, difficulty, language):
    schema = rng.choice(SCHEMAS[-2:] if split == 'structure' else SCHEMAS[:3])
    cols, meta, details, subtotal, fields = upload_source(rng, number, schema)
    day, area, item, measure, unit = fields
    data = details + [subtotal]
    rng.shuffle(data)
    frame = executor.pd.DataFrame(data, columns=cols)
    from smartbi.services.upload_ask.schema_card import build_card

    card = build_card(frame, meta, version='synthetic-v1', grain=schema)
    semantic = {'action': 'execute', 'measure': measure,
                'agg': rng.choice(('count',) if split == 'capability' else ('sum', 'mean', 'max', 'min'))}
    if schema in {'nested', 'shift'}:
        semantic['groups'] = rng.choice(([area], [item], [area, item]))
    elif schema == 'period_pivot':
        semantic.update(groups=[area], grain=rng.choice(('week', 'month')))
    elif schema == 'dated' and rng.random() < .6:
        semantic['grain'] = rng.choice(('day', 'week', 'month'))
    # Equality parameters create independently testable, closely related alternatives.
    filter_column = rng.choice((area, item))
    semantic['filter'] = {'column': filter_column, 'value': rng.choice(details)[filter_column]}
    plan, entities = to_plan(executor, semantic)
    expected = independent_total(details, semantic, day, unit)
    actual = actual_total(executor, frame, card, plan, entities)
    if actual != expected:
        raise ValueError(f'Executor/oracle discrepancy for generated case {number}: {actual!r} != {expected!r}')
    truth = {'plan': plan.model_dump(mode='json', exclude_defaults=True),
             'entities': [asdict(e) for e in entities], 'result': actual}
    if difficulty == 'clarify':
        # A request omitting the selected aggregate has multiple valid interpretations.
        semantic = {k: v for k, v in semantic.items() if k != 'agg'}
        semantic.update(action='clarify', missing='agg')
        truth = None
    elif difficulty == 'refuse':
        missing = rng.choice(('OEE', 'MTBF', 'MTTR', 'FPY'))
        semantic.update(action='refuse', measure=missing, missing='column')
        invalid, entities = to_plan(executor, semantic)
        try:
            executor.execute(frame, card, invalid, entities)
        except executor.PlanError as exc:
            if exc.code != 'unknown_column':
                raise
            truth = {'error': exc.code}
        else:
            raise ValueError('Missing column unexpectedly executed')
    elif difficulty == 'contrast':
        alternative = 'min' if semantic['agg'] != 'min' else 'max'
        semantic['excluded_agg'] = alternative
        wrong, entities = to_plan(executor, dict(semantic, agg=alternative))
        truth['rejected_plan'] = wrong.model_dump(mode='json', exclude_defaults=True)
        truth['rejected_result'] = actual_total(executor, frame, card, wrong, entities)
    return {'id': f'upload-{number:06d}', 'kind': 'upload', 'split': split,
            'language': language, 'difficulty': difficulty,
            'family': 'count' if split == 'capability' else semantic.get('agg', 'ambiguous'),
            'schema_family': schema, 'target': semantic,
            'input': {'columns': [{'name': c.name, 'role': c.role, 'unit': c.unit, 'values': c.values}
                                  for c in card.columns], 'grain': schema},
            'evidence': {'columns': cols, 'metadata': meta, 'rows': data, 'truth': truth}}


class DecisionCases:
    def __init__(self):
        from ai.db import filter_intents_for_request
        from ai.factory_catalog import get_catalog

        self.table = build_intent_table()
        catalog = get_catalog()
        self.rows = {r['intent_code']: r for r in filter_intents_for_request(
            list(catalog['canonical'].values()), 'SYNTHETIC', 'FACTORY') if r['intent_code'] in self.table}
        self.read = sorted(c for c in self.rows if self.table[c]['read_only'])
        self.write = sorted(set(self.rows) - set(self.read))
        families = {self.table[c]['family'] for c in self.read}
        self.held = set(sorted(families, key=digest)[::7])
        self.revision = digest(catalog['canonical'])

    def make(self, rng, number, split, difficulty, language, *, write=False):
        from ai.db import filter_rows_by_rw_mode

        available = [c for c in self.read if (self.table[c]['family'] in self.held) == (split == 'capability')]
        target_code = rng.choice(self.write if write else available)
        perm = {f"{self.table[c]['family'].lower()}:{'read' if c in self.read else 'write'}"
                for c in available if rng.random() < .6}
        perm_key = self.table[target_code]['family'].lower() + (':write' if write else ':read')
        if difficulty == 'refuse':
            perm.discard(perm_key)
        else:
            perm.add(perm_key)
        alternatives = [c for c in available if c != target_code]
        comparable = [c for c in alternatives if self.table[c]['family'] == self.table[target_code]['family']]
        close = rng.choice(comparable) if comparable else rng.choice(alternatives)
        candidates = [target_code, close] + rng.sample([c for c in alternatives if c != close], 8)
        rows = [dict(self.rows[c], required_permission=self.table[c]['family'].lower() +
                     (':read' if c in self.read else ':write')) for c in candidates]
        visible = [r['intent_code'] for r in filter_rows_by_rw_mode(rows, 'OPERATE' if write else 'READ', perm)
                   if r['required_permission'] in perm][:7]
        if (target_code in visible) != (difficulty != 'refuse'):
            raise ValueError('Catalog filter disagrees with the synthetic permission fixture')
        rng.shuffle(visible)
        ids = dict(zip(visible, [f'o{value:04x}' for value in rng.sample(range(65536), len(visible))]))
        action = ('propose' if write else {'clarify': 'clarify', 'refuse': 'refuse',
                  'continue': 'continue'}.get(difficulty, 'select'))
        state = {}
        missing = None
        if action == 'continue':
            state = {'previous': ids[target_code], 'page': rng.randrange(1, 12), 'pending': 'page'}
        elif action == 'clarify':
            missing = rng.choice(('date_range', 'site', 'item'))
            state = {'previous': ids[target_code], 'missing': missing}
        if difficulty == 'refuse':
            action = 'refuse'
        options = [{'id': ids[c], 'name': self.table[c]['name'], 'description': self.table[c]['description'],
                    'mode': self.table[c]['access_mode']} for c in visible]
        expected = {'action': action, 'option': ids.get(target_code) if action not in {'refuse', 'clarify'} else None}
        if action == 'continue':
            expected['page'] = state['page'] + 1
        if missing:
            expected['missing'] = missing
        target = self.table[target_code]
        scenario = {'capability': target['name'], 'description': target['description'], 'action': action}
        if missing:
            scenario['missing'] = missing
        if difficulty == 'contrast' and close in visible:
            scenario['exclude'] = self.table[close]['name']
            scenario['excluded_description'] = self.table[close]['description']
        return {'id': f'{"write" if write else "decision"}-{number:06d}', 'kind': 'write' if write else 'decision',
                'split': split, 'language': language, 'difficulty': difficulty, 'family': target['family'],
                'input': {'options': options, 'state': state, 'mode': 'proposal_only' if write else 'read_only',
                          'serialized_options': serialize_candidates({'candidates': visible}, self.table, 180)},
                'target': expected, 'scenario': scenario,
                'evidence': {'capability': target_code, 'catalog': self.revision, 'permission_fixture': 'synthetic_scope',
                             'permissions': sorted(perm), 'option_capabilities': ids}}


def seed(number, namespace):
    return random.Random(f'TS-DATA-GEN-v1/{namespace}/{number}')
