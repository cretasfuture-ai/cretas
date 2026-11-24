"""Contract tests for the offline generator and its rejection paths."""
import os
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts/finetune'))

import student_freeze
from student_cases import DecisionCases, bind_executor, digest, seed, upload_case
from student_eval import evaluate
from student_freeze import decode_phrase, guarded_question, passes_quota, publish_stage, quota, translate_input

from distill_common import read_jsonl
from distill_leak_check import ProtectedIndex, fingerprint


def test_wrong_gold_and_tied_confidence_are_detected():
    rows = [{'id': str(i), 'kind': 'upload', 'split': 'expression', 'language': 'it',
             'target': {'action': 'execute', 'agg': 'sum'}} for i in range(3)]
    predictions = [{'id': row['id'], 'score': .9, 'outcome': dict(row['target'])} for row in rows]
    assert evaluate(rows, predictions)['it']['all_correct']['correct'] == 3
    predictions[1]['outcome']['agg'] = 'mean'
    report = evaluate(rows, predictions, threshold=.9)['it']
    assert report['all_correct']['correct'] == 2
    assert report['all_correct']['wilson95'][0] < 2 / 3 < report['all_correct']['wilson95'][1]
    assert report['retrospective_98']['coverage']['correct'] == 0
    assert report['fixed_threshold']['accuracy']['correct'] == 2


def test_coverage_includes_wrong_automatic_answers_and_excludes_proposals():
    rows = [{'id': 'p', 'kind': 'write', 'split': 'proposals', 'language': 'zh',
             'target': {'action': 'propose', 'option': 'o0000'}},
            {'id': 'r', 'kind': 'decision', 'split': 'train', 'language': 'en',
             'target': {'action': 'refuse', 'option': None}}]
    predictions = [{'id': 'p', 'score': .99, 'outcome': rows[0]['target']},
                   {'id': 'r', 'score': .9, 'outcome': {'action': 'select', 'option': 'o0000'}}]
    result = evaluate(rows, predictions, threshold=.8)['all']
    assert result['fixed_threshold']['coverage']['correct'] == 1
    assert result['fixed_threshold']['accuracy']['correct'] == 0
    assert result['all_correct']['correct'] == 1


def test_fingerprint_near_neighbor_and_backtranslation_controls():
    text = 'synthetic holdout wording delta'
    emitted = {'utterance': text}
    row = {'language': 'en', 'target': {'action': 'execute', 'agg': 'sum'}}
    decoded = {'language': 'en', 'outcome': row['target']}
    assert guarded_question(row, emitted, decoded, {}, set(), None) is None
    assert guarded_question(row, emitted, decoded, {'test': {fingerprint(text)}}, set(), None) == 'sealed_fingerprint'
    assert guarded_question(row, emitted, decoded, {}, {fingerprint(text)}, None) == 'exact_duplicate'
    assert guarded_question(row, {'utterance': text + 's'}, decoded, {}, set(),
                            ProtectedIndex([text])) == 'near_another_split'
    wrong = {'language': 'en', 'outcome': {'action': 'execute', 'agg': 'mean'}}
    assert guarded_question(row, emitted, wrong, {}, set(), None) == 'back_translation_mismatch'


def test_compact_backtranslation_preserves_all_requested_slots():
    row = {'id': 'u', 'kind': 'upload', 'input': {'columns': [{'name': 'Area'}, {'name': 'Output'}]}}
    item = translate_input(row, 'fixture only')
    coded = {'l': 'en', 'o': {'a': 'e', 'm': 1, 'g': 's', 'b': [0], 't': 'm', 'f': [0, 'A'], 'x': 'h'}}
    assert decode_phrase(item, coded) == {'language': 'en', 'outcome': {'action': 'execute', 'measure': 'Output',
        'agg': 'sum', 'groups': ['Area'], 'grain': 'month', 'filter': {'column': 'Area', 'value': 'A'},
        'excluded_agg': 'max'}}
    coded['o']['m'] = 1.5
    assert decode_phrase(item, coded) == {}


def test_blind_export_separates_answer_and_evaluator_checks_result(tmp_path):
    row = dict(id='u', kind='upload', split='structure', language='it', input={}, utterance='fixture only',
               target={'action': 'execute', 'agg': 'sum'}, difficulty='ordinary', family='sum',
               evidence={'truth': {'result': {'matched_rows': 2, 'unit': 'kg'}}}, fingerprints={}, provenance={})
    files = publish_stage(tmp_path, 'structure', 'upload', 1, [row])
    assert set(files) == {'structure-upload-input-1.jsonl', 'structure-upload-gold-1.jsonl'}
    public = read_jsonl(tmp_path / 'structure-upload-input-1.jsonl')[0]
    gold = read_jsonl(tmp_path / 'structure-upload-gold-1.jsonl')[0]
    assert {'target', 'evidence'}.isdisjoint(public)
    assert {'input', 'utterance'}.isdisjoint(gold)
    pred = {'id': 'u', 'outcome': row['target'], 'result': {'matched_rows': 2, 'unit': 'kg'}, 'score': 1}
    assert evaluate([gold], [pred])['all']['all_correct']['rate'] == 1
    pred['result']['unit'] = 'g'
    assert evaluate([gold], [pred])['all']['all_correct']['rate'] == 0


def test_freeze_pipeline_refuses_partial_training_and_checks_resumed_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(student_freeze, 'PROTECTED', {})
    goals = {}

    def row(kind, split, language, difficulty):
        number = len(goals)
        case_id = f'fixture-{number}'
        target = {'action': 'select', 'option': f'o{number:04x}'}
        goals[case_id] = (language, target)
        return dict(id=case_id, kind=kind, split=split, language=language, difficulty=difficulty,
                    style='fixture', target=target, input={}, evidence={}, family='fixture',
                    provenance={'training_use': False})

    def chat(_model, instructions, items, **_options):
        result = {}
        for item in items:
            case_id = item['id']
            language, target = goals[case_id]
            result[case_id] = ({'utterance': f'测试夹具 {digest(case_id)}'} if instructions.startswith(student_freeze.REWRITE)
                               else {'language': language, 'outcome': target})
        return result

    source = SimpleNamespace(decisions=SimpleNamespace(revision='fixture'), counts=Counter(), row=row)
    model = SimpleNamespace(provenance={}, chat=chat)
    stages = [('train', 'decision', 20)]
    assert not student_freeze.run_batch(source, model, tmp_path, stages, 10, 0)
    assert not (tmp_path / 'train-decision-20.jsonl').exists()
    assert student_freeze.run_batch(source, model, tmp_path, stages, 10, 30)
    assert len(read_jsonl(tmp_path / 'train-decision-20.jsonl')) == 20
    assert all(not r['provenance']['training_use'] for r in read_jsonl(tmp_path / 'checkpoint-train-decision.jsonl'))
    (tmp_path / 'train-decision-20.jsonl').write_text('edited', encoding='utf-8')
    with pytest.raises(ValueError, match='checksum mismatch'):
        student_freeze.run_batch(source, model, tmp_path, stages, 10, 30)


@pytest.mark.parametrize('size', [60, 500, 2000])
def test_quota_including_rounding(size):
    counts = quota(size, 'upload')
    rows = [{'language': lang, 'difficulty': 'refuse' if hard else 'ordinary'}
            for (lang, hard), n in counts.items() for _ in range(n)]
    assert passes_quota(rows, size, 'upload')
    assert Counter(row['language'] for row in rows) == {'zh': size * .6, 'en': size * .25, 'it': size * .15}
    assert sum(count for (_, hard), count in quota(size, 'write').items() if hard) == 0


def test_production_catalog_filter_is_used_for_denials_and_family_holdout():
    cases = DecisionCases()
    for i in range(36):
        lang = ('zh', 'en', 'it')[i % 3]
        rng = seed(i, 'decision-test')
        denied = cases.make(rng, i, 'train', 'refuse', lang)
        assert denied['target'] == {'action': 'refuse', 'option': None}
        assert denied['evidence']['capability'] not in denied['evidence']['option_capabilities']
        continued = cases.make(rng, i, 'capability', 'continue', lang)
        assert continued['target']['option'] == continued['input']['state']['previous']
        assert continued['target']['page'] == continued['input']['state']['page'] + 1
        assert all(cases.table[code]['family'] in cases.held for code in continued['evidence']['option_capabilities'])
        assert all(cases.table[code]['family'] not in cases.held for code in denied['evidence']['option_capabilities'])
        proposal = cases.make(rng, i, 'proposals', 'ordinary', lang, write=True)
        selected = next(option for option in proposal['input']['options'] if option['id'] == proposal['target']['option'])
        assert proposal['target']['action'] == 'propose' and selected['mode'] == 'WRITE'
        assert all(option['mode'] == 'READ' for option in continued['input']['options'])


def test_pinned_upload_executor_replays_subtotals_and_missing_measures():
    root = os.environ.get('STUDENT_R12_CHECKOUT')
    if root is None:
        pytest.skip('Set STUDENT_R12_CHECKOUT to the read-only #2160 worktree')
    executor = bind_executor(Path(root))
    cases = []
    for i in range(60):
        split = ('train', 'structure', 'capability')[i % 3]
        difficulty = ('ordinary', 'clarify', 'refuse', 'contrast')[i % 4]
        row = upload_case(executor, seed(i, 'test'), i, split, difficulty, 'en')
        cases.append(row)
        if difficulty == 'refuse':
            assert row['evidence']['truth'] == {'error': 'unknown_column'}
        if difficulty == 'contrast':
            assert row['evidence']['truth']['rejected_plan'] != row['evidence']['truth']['plan']
    assert {len(r['input']['columns']) for r in cases if r['split'] == 'structure'} == {7}
    assert not any(len(r['input']['columns']) == 7 for r in cases if r['split'] == 'train')
    assert all(r['family'] == 'count' for r in cases if r['split'] == 'capability')
