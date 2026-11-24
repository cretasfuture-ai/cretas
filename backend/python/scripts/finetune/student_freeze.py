"""Generate, back-translate and freeze synthetic student data outside the repository."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

from student_cases import DecisionCases, R12, ROOT, bind_executor, digest, git_at, seed, upload_case
from student_eval import same_outcome

from distill_common import append_jsonl, read_jsonl, sha256_file, write_jsonl
from distill_leak_check import ProtectedIndex, SEALED_FINGERPRINTS, fingerprint, load_sealed_hashes

LANGUAGES = {'zh': 'Mandarin Chinese', 'en': 'English', 'it': 'Italian'}
SHARES = {'zh': 60, 'en': 25, 'it': 15}
STYLES = ('direct', 'polite', 'workplace chat', 'brief', 'formal', 'spoken')
HELD_STYLES = ('elliptic with omitted subject', 'colloquial with an afterthought', 'indirect with a correction')
DIFFICULTIES = ('ordinary',) * 10 + ('continue',) * 4 + ('clarify',) * 2 + ('refuse',) * 2 + ('contrast',) * 2
MODELS = {'qwen3.5:9b': ('d63f830f28d5',),
          'qwen3.5:27b': ('2d2e4b8fc7c0', '41eb9db48b39', '64ae5b1d651f')}
AUTH = {'origin': 'synthetic_no_customer_inputs', 'authorization': 'TS-DATA-GEN',
        'customer_data': False, 'training_use': False}
PROTECTED = {
    'sealed_decision': SEALED_FINGERPRINTS,
    'sealed_decision_v2': SEALED_FINGERPRINTS.parents[2] / 'Cretas意图独立验收-v2-20261112/sealed/fingerprints.jsonl',
    'sealed_decision_v3': None,  # hash file exists but its text normalization is unverified
    'bench_upload_ask': None,
    's0b_frozen60': None,
}


def json_file(path, obj):
    payload = json.dumps(obj, indent=2, ensure_ascii=False) + '\n'
    pending = path.with_suffix(path.suffix + '.pending')
    pending.write_text(payload, encoding='utf-8')
    pending.replace(path)


def atomic_jsonl(path, rows):
    pending = path.with_suffix(path.suffix + '.pending')
    write_jsonl(pending, rows)
    pending.replace(path)


def schedule(n):
    if n % 20:
        raise ValueError('Batch sizes must be multiples of 20')
    return [language for language, share in SHARES.items() for _ in range(n * share // 100)]


class Source:
    def __init__(self, r12):
        self.executor = bind_executor(r12)
        self.decisions = DecisionCases()
        self.counts = Counter()

    def row(self, kind, split, language, difficulty):
        self.counts[kind] += 1
        number = self.counts[kind]
        rng = seed(number, kind)
        style = rng.choice(HELD_STYLES if split == 'expression' else STYLES)
        if kind == 'upload':
            row = upload_case(self.executor, rng, number, split, difficulty, language)
        else:
            row = self.decisions.make(rng, number, split, difficulty, language, write=kind == 'write')
        row['style'] = style
        row['provenance'] = dict(AUTH)
        return row


def quota(size, kind):
    counts = Counter(schedule(size))
    hard_counts = {lang: n // 4 if kind != 'write' else 0 for lang, n in counts.items()}
    deficit = (size + 3) // 4 - sum(hard_counts.values()) if kind != 'write' else 0
    for lang in sorted(counts, key=lambda lang: counts[lang] % 4, reverse=True)[:deficit]:
        hard_counts[lang] += 1
    return {(lang, hard): hard_counts[lang] if hard else n - hard_counts[lang]
            for lang, n in counts.items() for hard in (True, False)}


def passes_quota(counts, size, kind):
    languages = Counter(row['language'] for row in counts)
    difficult = sum(row['difficulty'] in {'clarify', 'refuse', 'contrast'} for row in counts)
    return languages == Counter(schedule(size)) and (kind == 'write' or difficult * 4 >= size)


class Ollama:
    """Loopback-only inference on the SSH host, using installed Apache-licensed models."""
    def __init__(self, host):
        self.ssh = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', host]
        self.provenance = {}

    def run(self, cmd, payload=None, timeout=360):
        proc = subprocess.run(self.ssh + [cmd], input=payload, capture_output=True,
                              timeout=timeout, encoding='utf-8', errors='replace')
        if proc.returncode:
            raise RuntimeError(f'SSH command exit {proc.returncode}: {proc.stderr.strip()}')
        return proc.stdout

    def api(self, endpoint, payload=None):
        cmd = f'curl --silent --show-error --fail --max-time 330 http://127.0.0.1:11434/api/{endpoint}'
        if payload is not None:
            cmd += " -H 'Content-Type: application/json' --data-binary @-"
        return json.loads(self.run(cmd, json.dumps(payload) if payload is not None else None))

    def verify(self, name):
        match = next((m for m in self.api('tags')['models'] if m['name'] == name), None)
        if not match or not match['digest'].startswith(MODELS[name]):
            raise ValueError(f'{name} expected digest {MODELS[name]} is unavailable')
        info = self.api('show', {'model': name})
        text = info.get('license', '')
        if not re.search(r'Apache License\s+Version 2\.0', text):
            raise ValueError(f'{name} Apache-2.0 license not verified on host')
        self.provenance[name] = {'digest': match['digest'], 'license': 'Apache-2.0',
                                 'license_text_digest': digest(text), 'details': match['details'],
                                 'ollama': self.api('version')['version'],
                                 'weights': f"https://huggingface.co/Qwen/Qwen3.5-{name.split(':')[1].upper()}"}

    def chat(self, model, instructions, items, *, temperature):
        cmd = ('if pgrep -f "[R]unner.Worker|[m]aven|[g]radle|[x]codebuild" >/dev/null; then exit 75; fi; '
               "nice -n 19 curl --silent --show-error --fail --max-time 330 "
               "http://127.0.0.1:11434/api/chat -H 'Content-Type: application/json' --data-binary @-")
        if model not in self.provenance:
            raise ValueError(f'{model} was not verified')
        by_id = {str(index): item for index, item in enumerate(items)}
        compact_items = [dict(item, id=index) for index, item in by_id.items()]
        output_format = verification_format(items[0]['task']) if model.endswith(':27b') else 'json'
        payload = {'model': model, 'stream': False, 'think': False, 'format': output_format, 'keep_alive': '45s',
                   'options': {'temperature': temperature, 'num_ctx': 24576 if model.endswith(':27b') else 8192,
                               'num_predict': 3500},
                   'messages': [{'role': 'system', 'content': instructions},
                                {'role': 'user', 'content': json.dumps(compact_items, ensure_ascii=False)}]}
        deadline = time.monotonic() + 1800
        while True:
            try:
                reply = json.loads(self.run(cmd, json.dumps(payload)))
                rows = json.loads(reply['message']['content'])['items']
                result = {str(entry['id']): entry for entry in rows}
                if len(result) != len(rows) or set(result) - set(by_id):
                    raise ValueError('Model supplied duplicate or unexpected item IDs')
                if model.endswith(':27b'):
                    return {by_id[i]['id']: decode_phrase(by_id[i], value) for i, value in result.items()}
                return {by_id[i]['id']: value for i, value in result.items()}
            except RuntimeError as exc:
                if not str(exc).startswith('SSH command exit 75:') or time.monotonic() >= deadline:
                    raise
                time.sleep(30)


REWRITE = '''Generate only natural end-user requests from these independent synthetic scenarios.
Return JSON {"items":[{"id":"input id","utterance":"the request"}]} in input order.
Follow each requested language and register. Keep literal field names and filter values where necessary.
Upload: execute means ask for exactly the indicated aggregation, grouping, grain and filter.
Clarify means the user leaves the requested aggregation genuinely undetermined. Refuse means the
user asks for the named unavailable measurement, without saying it is unavailable. For excluded_agg
explicitly contrast the excluded calculation with what is wanted. Make the questions understandable.
Decisions: describe the business intent naturally. For a continuation ask for the next page of the
previous result without starting a new task. For clarification omit the missing slot. For refusal
request the capability as usual. For proposal request the draft, leaving confirmation to a later turn.
Do not mention classification, labels, answer values, option IDs or annotations. Do not answer the request.
Use a separate style for each item; never output the seed as a code snippet or a JSON utterance.'''

BACK_TRANSLATE = '''Read each request independently. Return JSON only: {"items":[{"id":"input id","l":"zh/en/it/other",
"o":{...}}]}. Code language of the phrasing, ignoring quoted fields and codes. Do not think aloud.
For task upload use o keys: a = e execute, c clarify if aggregation undetermined, r refuse absent field;
m = column's i or exact missing field name; g = s sum, a mean, l min, h max, n count;
b = ordered list of grouping column i values; t = d day, w week, m month; f = [column i, exact value];
x = negated aggregation code, if explicitly negated. For r preserve any other requested slots.
Omit g if undetermined. Omit b, t, f, x if unrequested. Never assume an aggregation or filter.
Example of an execute plan with a lower value: {"a":"e","m":2,"g":"l","f":[0,"A-120"]}.
Example of a plan needing clarification: {"a":"c","m":2,"f":[0,"A-120"]}.
For decision/write use o keys: a = s select, n continue, c clarify, r refuse, p propose;
i = exact visible option ID (omit for c/r); p = requested page for n; m = missing slot for c.
Read the previous state. A request for the next page uses n with the previous option and current page + 1.
If the user's reply leaves the required state slot missing, use c for that slot. No permitted option means r.
Never select a write option for a direct answer. Output the fields required for that intent only.'''

UPLOAD_ACTS = {'e': 'execute', 'c': 'clarify', 'r': 'refuse'}
DECISION_ACTS = {'s': 'select', 'n': 'continue', 'c': 'clarify', 'r': 'refuse', 'p': 'propose'}
AGGREGATIONS = {'s': 'sum', 'a': 'mean', 'l': 'min', 'h': 'max', 'n': 'count'}
GRAINS = {'d': 'day', 'w': 'week', 'm': 'month'}


def verification_format(kind):
    def obj(properties, required):
        return {'type': 'object', 'properties': properties, 'required': required, 'additionalProperties': False}

    integer, string = {'type': 'integer'}, {'type': 'string'}
    if kind == 'upload':
        slots = obj({'a': {'enum': list(UPLOAD_ACTS)}, 'm': {'anyOf': [integer, string]},
                     'g': {'enum': list(AGGREGATIONS)}, 'b': {'type': 'array', 'items': integer},
                     't': {'enum': list(GRAINS)},
                     'f': {'type': 'array', 'prefixItems': [integer, string], 'minItems': 2, 'maxItems': 2},
                     'x': {'enum': list(AGGREGATIONS)}}, ['a', 'm'])
    else:
        slots = obj({'a': {'enum': list(DECISION_ACTS)}, 'i': string, 'p': integer, 'm': string}, ['a'])
    match = obj({'id': string, 'l': {'enum': [*LANGUAGES, 'other']}, 'o': slots}, ['id', 'l', 'o'])
    return obj({'items': {'type': 'array', 'items': match}}, ['items'])


def decode_phrase(item, entry):
    """Expand verifier codes to the independently comparable semantic plan."""
    try:
        slots = entry['o']
        if item['task'] == 'upload':
            columns = {c['i']: c['name'] for c in item['input']['columns']}

            def column(index):
                if isinstance(index, str) and index in columns.values():
                    return index
                if type(index) is not int and not (isinstance(index, str) and index.isascii() and index.isdecimal()):
                    raise ValueError('Expected a column ID')
                return columns[int(index)]

            action = UPLOAD_ACTS[slots['a']]
            measure = slots['m'] if action == 'refuse' else column(slots['m'])
            outcome = {'action': action, 'measure': measure}
            if slots.get('g') is not None:
                outcome['agg'] = AGGREGATIONS[slots['g']]
            if slots.get('b'):
                if not isinstance(slots['b'], list):
                    return {}
                outcome['groups'] = [column(c) for c in slots['b']]
            if slots.get('t') is not None:
                outcome['grain'] = GRAINS[slots['t']]
            if slots.get('f') is not None:
                index, value = slots['f']
                outcome['filter'] = {'column': column(index), 'value': value}
            if slots.get('x') is not None:
                outcome['excluded_agg'] = AGGREGATIONS[slots['x']]
            if action != 'execute':
                outcome['missing'] = 'agg' if action == 'clarify' else 'column'
            if set(slots) - {'a', 'm', 'g', 'b', 't', 'f', 'x'}:
                return {}
        else:
            action = DECISION_ACTS[slots['a']]
            outcome = {'action': action, 'option': slots.get('i')}
            if 'p' in slots:
                outcome['page'] = slots['p']
            if 'm' in slots:
                outcome['missing'] = slots['m']
            if set(slots) - {'a', 'i', 'p', 'm'}:
                return {}
        return {'language': entry['l'], 'outcome': outcome}
    except (KeyError, ValueError, TypeError):
        return {}


def rewrite_input(row):
    scenario = row.get('scenario', row['target'])
    return {'id': row['id'], 'language': LANGUAGES[row['language']], 'register': row['style'],
            'task': row['kind'], 'scenario': scenario}


def rewriting_prompt(pack):
    locale = pack[0]['language']
    directive = {'zh': '本批所有用户问句必须用中文。字段名称和编号可保留原文。',
                 'en': 'Write all requests in English. Preserve literal fields and codes.',
                 'it': 'Scrivi tutte le richieste in italiano. Conserva le etichette e i codici letterali.'}[locale]
    return REWRITE + '\n' + directive + '\nNever say the schema lacks a field or ask which aggregation to use.'


def translate_input(row, utterance):
    inputs = {key: value for key, value in row['input'].items() if key != 'serialized_options'}
    if row['kind'] == 'upload':
        inputs['columns'] = [dict(column, i=i) for i, column in enumerate(inputs['columns'])]
    return {'id': row['id'], 'utterance': utterance, 'task': row['kind'], 'input': inputs}


def guarded_question(row, emitted, decoded, hashes, seen, near):
    utterance = emitted.get('utterance')
    if not isinstance(utterance, str) or not (4 <= len(utterance.strip()) <= 320) or not any(
        char.isalnum() for char in utterance
    ):
        return 'malformed_utterance'
    if decoded.get('language') != row['language'] or not same_outcome(row['target'], decoded.get('outcome')):
        return 'back_translation_mismatch'
    literal = row['target'].get('filter', {}).get('value')
    if literal and literal not in utterance:
        return 'missing_filter_literal'
    h = fingerprint(utterance)
    if any(h in values for values in hashes.values()):
        return 'sealed_fingerprint'
    if h in seen:
        return 'exact_duplicate'
    if near and near.check(utterance):
        return 'near_another_split'
    return None


def utterance(row, reply):
    text = reply.get(row['id'], {}).get('utterance')
    return text.strip() if isinstance(text, str) else ''


def plausible_script(row, text):
    if row['language'] != 'zh':
        return True
    names = [c['name'] for c in row['input'].get('columns', [])]
    names += [option['name'] for option in row['input'].get('options', [])]
    for name in names:
        text = text.replace(name, '')
    return len(re.findall(r'[\u3400-\u9fff]', text)) >= 2


def make_case(source, kind, split, language, hard):
    rng = seed(source.counts[kind], f'{split}/{kind}/difficulty')
    difficulty = rng.choice(('clarify', 'refuse', 'contrast') if hard else
                            ('ordinary', 'continue') if kind == 'decision' else ('ordinary',))
    return source.row(kind, split, language, difficulty)


def rewrite_ahead(source, model, out, batch_size, budget):
    """Save unverified candidates so rewriting can run while the verifier is being staged."""
    queue = out / 'unverified-rewrites.jsonl'
    json_file(out / 'unverified-rewrites-source.json', {
        'authorization': AUTH, 'model': model.provenance['qwen3.5:9b'],
        'prompt_digest': digest(REWRITE), 'status': 'rewrite_only_pending_backtranslation',
    })
    source.counts.update({'upload': 2000, 'decision': 2000})
    existing = read_jsonl(queue)
    for record in existing:
        row = record['row']
        source.counts[row['kind']] = max(source.counts[row['kind']], int(row['id'].rsplit('-', 1)[1]))
    start = time.monotonic()
    step = 0
    while time.monotonic() - start < budget:
        kind = ('upload', 'decision')[step % 2]
        slots = list(quota(500, kind).items())
        choices = [slot for slot, weight in slots for _ in range(weight)]
        rng = seed(source.counts[kind], 'ahead')
        pack = [make_case(source, kind, 'train', *rng.choice(choices)) for _ in range(batch_size)]
        step += 1
        try:
            answers = model.chat('qwen3.5:9b', REWRITE, [rewrite_input(r) for r in pack], temperature=.65)
        except (ValueError, KeyError, TypeError) as exc:
            print('Unverified rewrite batch rejected', kind, type(exc).__name__, flush=True)
            continue
        for row in pack:
            if text := utterance(row, answers):
                append_jsonl(queue, {'row': row, 'utterance': text, 'model': model.provenance['qwen3.5:9b'],
                                     'prompt_digest': digest(REWRITE)})
        print('Unverified rewrite attempts', kind, source.counts[kind] - 2000, flush=True)


def write_controls(source, out):
    for kind in ('upload', 'decision'):
        source.counts[kind] = 0
        rows = []
        for target_size, segment in ((500, schedule(500)), (2000, schedule(1500))):
            seed(target_size, kind).shuffle(segment)
            for language in segment:
                row = source.row(kind, 'train', language, DIFFICULTIES[len(rows) % len(DIFFICULTIES)])
                row['split'] = 'structured_control'
                rows.append(row)
            write_jsonl(out / f'control-{kind}-{target_size}.jsonl', rows)


def publish_stage(out, split, kind, size, rows):
    names = []
    if split in {'expression', 'structure', 'capability'}:
        # Hand the runner only inputs, and the scorer only gold. Keep evidence in the gold file.
        names = [f'{split}-{kind}-input-{size}.jsonl', f'{split}-{kind}-gold-{size}.jsonl']
        public = ('id', 'kind', 'split', 'language', 'input', 'utterance')
        private = ('id', 'kind', 'split', 'language', 'target', 'difficulty', 'family', 'evidence', 'fingerprints', 'provenance')
        inputs = [{k: r[k] for k in public} for r in rows]
        if kind == 'upload':
            for sample, row in zip(inputs, rows):
                table = {k: v for k, v in row['evidence'].items() if k in {'columns', 'metadata', 'rows'}}
                sample['input'] = dict(sample['input'], table=table)
        write_jsonl(out / names[0], inputs)
        write_jsonl(out / names[1], [{k: r[k] for k in private} for r in rows])
    else:
        names = [f'{split}-{kind}-{size}.jsonl']
        frozen = [dict(row, provenance=dict(row['provenance'], training_use=True,
                                           training_scope='proposal_only' if kind == 'write' else kind))
                  for row in rows]
        write_jsonl(out / names[0], frozen)
    return {name: sha256_file(out / name) for name in names}


def protected_hashes(name, path):
    if name == 'sealed_decision_v2':
        # v2's MANIFEST records the same normalization but its registry uses `fp`.
        return {row['fp'] for row in read_jsonl(path)}
    return load_sealed_hashes(path)


def review_pack(accepted):
    """Round robin by split, task, locale and difficulty to expose errors in small slices."""
    buckets = defaultdict(list)
    for (_, kind), rows in accepted.items():
        for row in rows:
            buckets[row['split'], kind, row['language'], row['difficulty']].append(row)
    pack = []
    while buckets and len(pack) < 60:
        for key in sorted(buckets):
            pack.append(buckets[key].pop(0))
            if not buckets[key]:
                del buckets[key]
            if len(pack) == 60:
                break
    return pack


def run_batch(source, model, out, batches, batch_size, budget):
    hashes = {key: protected_hashes(key, path) for key, path in PROTECTED.items() if path and path.is_file()}
    if any(not values or any(not re.fullmatch('[0-9a-f]{64}', h) for h in values) for values in hashes.values()):
        raise ValueError('Malformed or empty protected fingerprint input')
    report = {key: {'result': 'available_exact_only', 'fingerprints': len(hashes[key]), 'sha256': sha256_file(path)}
              if key in hashes else {'result': 'not_compared_no_fingerprint_tool'} for key, path in PROTECTED.items()}
    code_hashes = {p.name: sha256_file(p) for p in Path(__file__).parent.glob('student_*.py')}
    manifest = {'generator_source': {'head': git_at(ROOT, 'rev-parse', 'HEAD'), 'sha256': code_hashes}, 'executor': R12,
                'capability_catalog': source.decisions.revision, 'models': model.provenance,
                'authorization': AUTH, 'protected': report, 'near_neighbor': 'existing character and bigram index; cross-split',
                'real_corrections': 0, 'stages': {}, 'duration_budget_seconds': budget}
    state_path = out / 'run-state.json'
    run_key = digest([code_hashes, R12, source.decisions.revision, model.provenance, batches, report])
    previous = json.loads(state_path.read_text(encoding='utf-8')) if state_path.is_file() else {}
    if previous and previous['run_key'] != run_key:
        raise ValueError('Checkpoint belongs to a different run configuration')
    seen = set()
    accepted = defaultdict(list)
    source.counts.update({'upload': 2000, 'decision': 2000})
    spool = defaultdict(list)
    spool_discarded = 0
    for record in read_jsonl(out / 'unverified-rewrites.jsonl'):
        row = record['row']
        if record['model'] != model.provenance['qwen3.5:9b'] or record['prompt_digest'] != digest(REWRITE):
            spool_discarded += 1
            continue
        kind = row['kind']
        number = int(row['id'].rsplit('-', 1)[1])
        prior = source.counts[kind]
        source.counts[kind] = number - 1
        rebuilt = source.row(kind, 'train', row['language'], row['difficulty'])
        source.counts[kind] = max(prior, number)
        if digest(rewrite_input(rebuilt)) != digest(rewrite_input(row)):
            spool_discarded += 1
            continue
        # IDs, permissions and numeric evidence come from the current verified generator.
        hard = rebuilt['difficulty'] in {'clarify', 'refuse', 'contrast'}
        spool[kind, rebuilt['language'], hard].append(dict(record, row=rebuilt))
    manifest['obsolete_rewrites_discarded'] = spool_discarded
    consumed = set(previous.get('consumed', []))
    for key, records in spool.items():
        spool[key] = [record for record in records if record['row']['id'] not in consumed]
    for kind, count in previous.get('source_counts', {}).items():
        source.counts[kind] = max(count, source.counts[kind])
    audit = previous.get('audit', [])
    stats_by_stage = previous.get('stats', {})
    for split, kind, _ in batches:
        key = (split, kind)
        if previous and key not in accepted:
            accepted[key] = read_jsonl(out / f'checkpoint-{split}-{kind}.jsonl')
            seen.update(row['fingerprints']['utterance'] for row in accepted[key])
    manifest['stages'] = previous.get('stages', {})
    for stage in manifest['stages'].values():
        for name, expected in stage.get('files', {}).items():
            if sha256_file(out / name) != expected:
                raise ValueError(f'Frozen artifact checksum mismatch: {name}')
    json_file(out / 'manifest.json', manifest)

    def save_state():
        json_file(state_path, {'run_key': run_key, 'source_counts': dict(source.counts),
                               'consumed': sorted(consumed), 'stats': stats_by_stage,
                               'stages': manifest['stages'], 'audit': audit})
        json_file(out / 'manifest.json', manifest)

    started = time.monotonic()
    # Balance time across initial milestones and holdouts when GPU time is limited.
    weights = [2 if size < 500 else 8 for _, _, size in batches]
    elapsed_weight = 0
    for (split, kind, size), weight in zip(batches, weights):
        elapsed_weight += weight
        deadline = started + budget * elapsed_weight / sum(weights)
        if split == 'train' and size == 2000 and not manifest['stages'].get(f'train/{kind}/500', {}).get('complete'):
            # Give the unfinished milestone the remainder of this task's allocated time.
            manifest['stages'][f'train/{kind}/2000'] = {'total_accepted': len(accepted[split, kind]),
                                                        'target': size, 'complete': False,
                                                        'reason': 'waiting_for_500'}
            size = 500
        target = accepted[split, kind]
        remaining = quota(size, kind)
        key = f'{split}/{kind}/{size}'
        if manifest['stages'].get(key, {}).get('complete'):
            continue
        stats = Counter(stats_by_stage.get(key, {}))
        near_rows = [r['utterance'] for (s, _), rows in accepted.items() if s != split for r in rows]
        near = ProtectedIndex(near_rows) if near_rows else None
        while len(target) < size and stats['attempted'] < size * 6 and time.monotonic() < deadline:
            needs = Counter(remaining)
            for row in target:
                needs[(row['language'], row['difficulty'] in {'clarify', 'refuse', 'contrast'})] -= 1
            slots = list(needs.elements())
            seed(stats['attempted'], key).shuffle(slots)
            if slots:
                locale = slots[0][0]
                slots = [slot for slot in slots if slot[0] == locale]
            pack = []
            rewrite = {}
            for language, hard in slots[:batch_size]:
                queue = spool[kind, language, hard]
                if split == 'train' and queue:
                    record = queue.pop()
                    row = record['row']
                    rewrite[row['id']] = {'utterance': record['utterance']}
                else:
                    row = make_case(source, kind, split, language, hard)
                pack.append(row)
            if not pack:
                break
            stats['attempted'] += len(pack)
            try:
                new = [rewrite_input(r) for r in pack if r['id'] not in rewrite]
                if new:
                    rewrite.update(model.chat('qwen3.5:9b', rewriting_prompt(pack), new, temperature=.65))
                to_verify = []
                for row in pack:
                    text = utterance(row, rewrite)
                    if text and plausible_script(row, text):
                        to_verify.append(translate_input(row, text))
                verify = (model.chat('qwen3.5:27b', BACK_TRANSLATE, to_verify, temperature=0)
                          if to_verify else {})
            except (ValueError, KeyError, TypeError) as exc:
                stats['invalid_model_batches'] += 1
                audit.append({'stage': key, 'rejected': len(pack), 'reason': str(type(exc).__name__)})
                rewrite, verify = {}, {}
            for row in pack:
                first = rewrite.get(row['id'], {})
                second = verify.get(row['id'], {})
                if row['id'] in rewrite:
                    consumed.add(row['id'])
                reason = guarded_question(row, first, second, hashes, seen, near)
                if reason not in {'back_translation_mismatch', 'malformed_utterance', 'missing_filter_literal'}:
                    stats['fingerprint_checks'] += 1
                if reason:
                    stats[reason] += 1
                    continue
                row['utterance'] = first['utterance'].strip()
                h = fingerprint(row['utterance'])
                seen.add(h)
                row['fingerprints'] = {'utterance': h, 'context_target': digest([row['input'], row['target']]),
                                       'semantic_family': digest([kind, row.get('schema_family'), row['family']])}
                row['provenance'].update(rewrite_model='qwen3.5:9b', backtranslation_model='qwen3.5:27b')
                row.pop('scenario', None)
                target.append(row)
                stats['accepted_new'] += 1
            counts = dict(stats, total_accepted=len(target), target=size)
            stats_by_stage[key] = dict(stats)
            manifest['stages'][key] = counts
            atomic_jsonl(out / f'checkpoint-{split}-{kind}.jsonl', target)
            save_state()
            print(key, counts, flush=True)
        complete = len(target) == size and passes_quota(target, size, kind)
        manifest['stages'][key] = dict(
            stats, total_accepted=len(target), target=size, complete=complete,
            languages=dict(Counter(row['language'] for row in target)),
            difficulties=dict(Counter(row['difficulty'] for row in target)),
            yield_rate=stats['accepted_new'] / stats['attempted'] if stats['attempted'] else None,
        )
        if complete:
            manifest['stages'][key]['files'] = publish_stage(out, split, kind, size, target)
        save_state()
    write_jsonl(out / 'real-corrections.jsonl', [])
    write_jsonl(out / 'batch-audit.jsonl', audit)
    review = review_pack(accepted)
    write_jsonl(out / 'organizer-review.jsonl', review)
    manifest['organizer_review'] = {'rows': len(review), 'sha256': sha256_file(out / 'organizer-review.jsonl')}
    for name in hashes:
        manifest['protected'][name]['compared'] = sum(s.get('fingerprint_checks', 0) for s in stats_by_stage.values())
    json_file(out / 'manifest.json', manifest)
    return all(r['complete'] for r in manifest['stages'].values())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', required=True, type=Path)
    parser.add_argument('--r12-checkout', required=True, type=Path)
    parser.add_argument('--ssh-host', choices=('canada-mini', 'canada-mini-pomelox'), default='canada-mini')
    parser.add_argument('--controls-only', action='store_true')
    parser.add_argument('--rewrite-ahead', action='store_true')
    parser.add_argument('--batch-size', type=int, default=12, choices=range(1, 25))
    parser.add_argument('--budget-seconds', type=int, default=10800)
    args = parser.parse_args()
    out = args.out.resolve()
    if out.is_relative_to(ROOT):
        parser.error('Corpus destination must be outside the repository')
    sys.dont_write_bytecode = True
    source = Source(args.r12_checkout)
    out.mkdir(parents=True, exist_ok=True)
    if args.controls_only:
        write_controls(source, out)
        write_jsonl(out / 'real-corrections.jsonl', [])
        json_file(out / 'structured-controls-manifest.json', {
            'authorization': AUTH, 'executor': R12, 'catalog': source.decisions.revision,
            'real_corrections': 0, 'contains_natural_language_samples': False,
            'generator_sources': {p.name: sha256_file(p) for p in Path(__file__).parent.glob('student_*.py')},
            'files': {p.name: sha256_file(p) for p in sorted(out.glob('control-*.jsonl'))},
        })
        return 0
    model = Ollama(args.ssh_host)
    if args.rewrite_ahead:
        model.verify('qwen3.5:9b')
        rewrite_ahead(source, model, out, args.batch_size, args.budget_seconds)
        return 0
    for name in MODELS:
        model.verify(name)
    batches = [('train', k, 500) for k in ('upload', 'decision')]
    batches += [(split, kind, 20) for split in ('expression', 'structure', 'capability')
                for kind in ('upload', 'decision') if split != 'structure' or kind == 'upload']
    batches.append(('proposals', 'write', 20))
    batches += [('train', k, 2000) for k in ('upload', 'decision')]
    return 0 if run_batch(source, model, out, batches, args.batch_size, args.budget_seconds) else 1


if __name__ == '__main__':
    raise SystemExit(main())
