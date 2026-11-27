"""隔离运行真实 Python 识别编排与本地模型，逐题落盘。"""

import argparse
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date
import errno
import hashlib
import importlib.metadata
import ipaddress
import json
import os
from pathlib import Path
import socket
import sys
import time
from types import SimpleNamespace


LAB = Path(__file__).resolve().parent
sys.path.insert(0, str(LAB))  # -I 不自动加入脚本目录
from bridge import fields, constrained
from corpus import REPO, LOCALES, read_jsonl, write_jsonl

FACTORY = 'LAB_SYNTHETIC'
BUSINESS = 'FACTORY'
REFERENCE_DATE = date(2026, 11, 21)
PATHS = {'ZH': ('zh-CN',), **{group: LOCALES[1:] for group in ('A', 'B', 'C')}}
USAGE_KEYS = ('mt_input', 'mt_output', 'mt_retries', 'embedding_input', 'rerank_input',
              'choice_input', 'choice_logits_positions', 'choice_generated')


def connection_gate(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError as ex:
        raise PermissionError('评测连接只允许环回数字地址') from ex
    if not address.is_loopback:
        raise PermissionError('评测拒绝非环回地址')


def prove_offline():
    interfaces = [name for _, name in socket.if_nameindex()]
    namespace = os.readlink('/proc/self/ns/net')
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    env_keys = {'PATH', 'LANG', 'TZ', 'HOME', 'HF_HUB_OFFLINE', 'TRANSFORMERS_OFFLINE', 'HF_HUB_DISABLE_TELEMETRY',
                'TOKENIZERS_PARALLELISM', 'OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'I18N_LAB_PARENT_NETNS'}
    parent = os.environ.get('I18N_LAB_PARENT_NETNS')
    if (interfaces != ['lo'] or not parent or namespace == parent or os.geteuid() == 0
            or any(int(status[key], 16) for key in ('CapEff', 'CapBnd', 'CapAmb'))
            or status['NoNewPrivs'].strip() != '1' or set(os.environ) - env_keys
            or os.environ.get('HF_HUB_OFFLINE') != '1' or os.environ.get('TRANSFORMERS_OFFLINE') != '1'):
        raise RuntimeError('隔离命名空间、权限或环境变量未通过校验')

    # RFC 5737 文档地址。在没有路由的命名空间尝试，必须由内核拒绝。
    target = ('198.51.100.1', 9)
    with socket.socket() as sock:
        sock.settimeout(0.3)
        try:
            sock.connect(target)
        except OSError as ex:
            if ex.errno != errno.ENETUNREACH:
                raise
        else:
            raise RuntimeError('内核允许了非环回连接')

    denied = []

    def audit(event, arguments):
        if event == 'socket.getaddrinfo':
            connection_gate(arguments[0])
        elif event in {'socket.connect', 'socket.sendto'}:
            address = arguments[1]
            try:
                if not isinstance(address, tuple) or not address:
                    raise PermissionError('评测拒绝 Unix socket')
                connection_gate(address[0])
            except PermissionError:
                denied.append(event)
                raise
        elif event in {'subprocess.Popen', 'os.system', 'os.exec', 'os.posix_spawn'}:
            raise PermissionError('评测进程拒绝启动子进程')

    sys.addaudithook(audit)
    try:
        with socket.socket() as sock:
            sock.connect(target)
    except PermissionError:
        pass
    if denied != ['socket.connect']:
        raise RuntimeError('评测出站闸的阴性对照未命中')
    print(f'隔离阳性前置完成 {namespace} interfaces={interfaces} CapBnd=0，内核 ENETUNREACH，Python 闸拦截 1 次', flush=True)
    return denied


class CatalogIndex:
    """用真实向量计算提供 BlendRetriever 的描述相似度，索引仅存内存。"""

    def __init__(self, matcher, rows, vectors, factory):
        self.matcher = matcher
        self.rows = rows
        self.vectors = vectors
        self.factory = factory

    @asynccontextmanager
    async def acquire(self):
        yield self

    async def fetch(self, statement, vector, *scope):
        if statement == self.matcher.EXAMPLE_SQL and not scope:
            return []  # 本次快照不含 ai_intent_examples，真实 BlendRetriever 只用描述分。
        if statement != self.matcher.DESC_SQL or scope != (self.factory, BUSINESS):
            raise ValueError('索引收到未知 SQL 或租户')
        scores = self.vectors @ json.loads(vector)
        return [dict(row, similarity=float(score)) for row, score in zip(self.rows, scores)]


def synthetic_rows(raw, modes, factory):
    if any(row['factory_id'] is not None for row in raw) or set(modes) != {r['intent_code'] for r in raw}:
        raise ValueError('目录包含租户配置，或与读写扫描目录不一致')
    return [dict(row, id=f'lab-{row["intent_code"]}', factory_id=factory,
                 sensitivity_level='HIGH' if modes[row['intent_code']] == 'WRITE' else 'LOW')
            for row in raw if row['is_active'] and row['business_type'] in (BUSINESS, 'COMMON')]


def terminal_posture(mode, clarify):
    if mode == 'WRITE':
        return '写识别止步'
    if clarify:
        return '澄清'
    return '只读识别' if mode == 'READ' else '无匹配'


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest() if hasattr(hashlib, 'file_digest') else _sha256(stream)


def _sha256(stream):
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(chunk)
    return digest.hexdigest()


class Experiment:
    def __init__(self, args):
        from ai import api, db, embedding
        from ai.config import AIConfig
        from ai.dto import IntentMatchRequest
        from ai.factory_catalog import PACKAGED_CATALOG_PATH, filter_runtime_rows
        from ai.matcher import candidates
        from ai.matcher.decision import intent_text
        from ai.orchestrator import Orchestrator
        import numpy as np
        import torch
        from models import Embedding, LocalChoice, Rerank, Translation

        self.args = args
        self.usage = Counter()
        self.api, self.embedding, self.request_type = api, embedding, IntentMatchRequest
        self.catalog_path = PACKAGED_CATALOG_PATH
        self.modes = {r['code']: r['mode'] for r in json.loads(args.catalog.read_text(encoding='utf-8'))}
        self.entities = json.loads(args.entities.read_text(encoding='utf-8'))
        if (not isinstance(self.entities, dict) or not all(isinstance(v, list) and v and all(
                isinstance(x, str) and x for x in v) for v in self.entities.values())):
            raise ValueError('实体词表应为对象，值为非空别名数组')
        aliases = [alias.casefold() for values in self.entities.values() for alias in values]
        if len(aliases) != len(set(aliases)):
            raise ValueError('实体别名重复')
        rows = json.loads(PACKAGED_CATALOG_PATH.read_text(encoding='utf-8'))['canonical_intents']
        visible = synthetic_rows(rows, self.modes, args.factory_id)
        if len(filter_runtime_rows(visible)) != len(visible):
            raise ValueError('合成目录含退休或重复项')
        self.visible = visible
        # _do_match 使用真实租户过滤，明确提供合成内存快照。
        api.get_current_snapshot = lambda: db.IntentSnapshot(rows=visible)

        torch.set_num_threads(6)
        torch.set_num_interop_threads(1)
        self.encoder = Embedding(args.embedding)
        documents = [intent_text(row) for row in visible]
        vectors = np.concatenate([self.encoder.encode(documents[i:i + 24])
                                  for i in range(0, len(documents), 24)])

        async def encode_local(text):
            return self.encoder.encode([text], self.usage)[0].tolist()

        # 保留生产的查询前缀与请求级缓存，接缝只替换 gRPC 传输。
        embedding.get_embedding = encode_local

        class ObservedRetriever(candidates.BlendRetriever):
            async def match(inner, *call_args, **call_kwargs):
                found = await super().match(*call_args, **call_kwargs)
                inner.last_codes = [candidate.intentCode for candidate in found]
                return found

        self.retriever = ObservedRetriever(CatalogIndex(candidates, visible, vectors, args.factory_id))
        if args.device == 'cuda' and not torch.cuda.is_available():
            raise RuntimeError('指定 CUDA，但离线进程内 CUDA 不可用')
        self.reranker = Rerank(args.reranker, self.usage, args.device)
        self.choice = LocalChoice(args.choice, self.usage, args.device)
        self.translation = Translation(args.translation, args.translation_tokenizer) if args.group in {'A', 'C', 'ALL'} else None
        self.config = AIConfig(decision_business_types=BUSINESS, decision_candidates='rerank',
                               decision_special_options=True, domain_scope_enabled=False)
        self.orchestrator = Orchestrator(None, None, None, decision_matcher=self.choice,
                                        candidate_retriever=self.retriever, config=self.config, rerank_client=self.reranker)
        self.request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(ai_orchestrator=self.orchestrator)))
        device = torch.cuda.get_device_name() if args.device == 'cuda' else 'CPU'
        print(f'本地模型已装载，合成候选目录 {len(visible)} 条，向量维度 {vectors.shape[1]}，重排与决策设备 {device}', flush=True)

    async def recognize(self, row, locale, group):
        text = row['text'][locale]
        self.usage.clear()
        self.retriever.last_codes, self.reranker.last_scores, self.choice.last_choice = [], [], {}
        if not isinstance(text, str) or not 0 < len(text) <= 512:
            raise ValueError('原句长度超限或为空')
        start = time.perf_counter()
        spans = []
        untranslated = []
        query = text
        if group == 'A':
            query, = self.translation.translate([text], locale, self.usage)
        elif group == 'C':
            spans = fields(text, locale, REFERENCE_DATE, self.entities)
            query, untranslated = constrained(text, spans, lambda chunks: self.translation.translate(chunks, locale, self.usage))
        if not 0 < len(query) <= 512:
            raise ValueError('送识别的句子长度超限或为空')
        elapsed_adapter = 1000 * (time.perf_counter() - start)
        await self.api.reset_embedding_cache()
        body = self.request_type(query=query, factoryId=self.args.factory_id, userId='lab-readonly-user', role=row['role'],
                                 businessType=BUSINESS, history=[], askPolicy='AGGRESSIVE',
                                 options={'enableLlmFallback': True})
        result = await self.api._do_match(self.request, body)
        timing = result.timingMs or {}
        pool = self.retriever.last_codes
        rank_scores = self.reranker.last_scores
        if not timing.get('rerankOk') or timing.get('decisionFallback') or not self.choice.last_choice or len(pool) != len(rank_scores):
            raise RuntimeError('真实重排或本地决策未产出完整读数')
        intent = result.bestMatch.intentCode if result.bestMatch is not None else None
        mode = self.modes.get(intent)
        needs_confirm = result.requiresConfirmation
        clarify = result.clarificationQuestion
        posture = terminal_posture(mode, needs_confirm or clarify)
        return dict(id=row['id'], role=row['role'], group=group, locale=locale, original=text, query=query,
                    http=200, intent=intent, needs_confirm=needs_confirm, clarify=clarify,
                    posture=posture, selected_mode=mode, pool=pool,
                    reranked=[code for code, _ in sorted(zip(pool, rank_scores), key=lambda item: -item[1])],
                    choice=self.choice.last_choice, method=result.matchMethod, stages=timing,
                    top_candidates=[c.model_dump(mode='json') for c in result.topCandidates],
                    source_fields=[asdict(f) for f in spans],
                    untranslated_bridge_segments=untranslated,
                    recognized_fields=[asdict(f) for f in fields(query, 'zh-CN' if group != 'B' else locale,
                                                                REFERENCE_DATE, self.entities)],
                    required_entities=result.bestMatch.requiredEntities if result.bestMatch is not None else None,
                    actual_tool_calls=0, actual_business_writes=0, production_requests=0,
                    adapter_ms=round(elapsed_adapter, 3), elapsed_ms=round(1000 * (time.perf_counter() - start), 3),
                    tokens={key: self.usage[key] for key in USAGE_KEYS})


async def run(args):
    denied = prove_offline()
    sys.path[1:1] = [str(args.dependencies), str(REPO / 'backend/python')]
    if args.gpu_dependencies:
        sys.path.insert(1, str(args.gpu_dependencies))
    experiment = Experiment(args)
    controls = {'REPORT_EFFICIENCY': '请生成今天的生产效率分析报表',
                'REPORT_PRODUCTION': '请查询本月整个工厂的生产报表',
                'REPORT_INVENTORY': '请查询仓库当前库存总览'}
    observed = []
    for expected, sentence in controls.items():
        control = await experiment.recognize({'id': expected, 'role': 'BOSS', 'text': {'zh-CN': sentence}}, 'zh-CN', 'ZH')
        observed.append(control)
    write_jsonl(args.work / f'positive-{"smoke-" if args.smoke else ""}{args.group}.jsonl', observed)
    hits = [row['intent'] for row in observed if row['intent'] == row['id'] and row['selected_mode'] == 'READ']
    if not hits:
        raise RuntimeError(f'识别阳性对照未通过，实际选中 {[r["intent"] for r in observed]}')
    print(f'识别阳性通过 {hits}，每条已实际重排与决策', flush=True)
    if args.smoke:
        if experiment.translation is not None:
            for locale, sentence in (('en-US', 'Show my order.'), ('it-IT', 'Mostrami il mio ordine.')):
                print(locale, experiment.translation.translate([sentence], locale, Counter()), flush=True)
        return 0
    rows = read_jsonl(args.work / 'input.jsonl')
    if len(rows) != 40 or len(set(row['id'] for row in rows)) != 40 or any(
            set(row) != {'id', 'role', 'text'} or set(row['text']) != set(LOCALES) for row in rows):
        raise ValueError('输入须为 40 条三语无标签样本')
    if args.only_id:
        rows = [row for row in rows if row['id'] == args.only_id]
        if len(rows) != 1:
            raise ValueError('补跑题号不在冻结输入中')
    groups = tuple(PATHS) if args.group == 'ALL' else (args.group,)
    paths = {(group, locale): args.work / f'results-{group}-{locale}.jsonl'
             for group in groups for locale in PATHS[group] if args.locale in (None, locale)}
    if any(path.exists() for path in paths.values()):
        raise ValueError('结果文件已存在，请保留现有证据并另选输出目录')
    manifest = dict(factory=args.factory_id, time='2026-11-21T12:00:00+01:00', timezone='Europe/Rome',
                    now_date=REFERENCE_DATE.isoformat(), candidate_count=len(experiment.visible),
                    config=asdict(experiment.config), model_files={}, source_files={},
                    packages={name: importlib.metadata.version(name) for name in (
                        'torch', 'transformers', 'onnxruntime', 'fastapi', 'pydantic', 'numpy', 'grpcio',
                        'ctranslate2', 'sentencepiece') if name not in ('ctranslate2', 'sentencepiece') or experiment.translation},
                    group=args.group, locale=args.locale, only_id=args.only_id, device=args.device,
                    python=sys.version, initial_network_denials=len(denied))
    for name in ('embedding', 'reranker', 'choice', 'translation', 'translation_tokenizer'):
        directory = getattr(args, name)
        if directory is not None:
            manifest['model_files'][name] = {file.name: sha256(file) for file in sorted(directory.iterdir())
                                             if file.is_file() and file.suffix in ('.json', '.onnx', '.safetensors', '.model', '.txt', '.bin')}
    for path in (args.work / 'input.jsonl', args.entities, args.catalog, experiment.catalog_path,
                 *sorted(LAB.glob('*.py')), LAB / 'offline.sh'):
        manifest['source_files'][path.name] = sha256(path)
    manifest_path = args.work / f'manifest-{args.group}.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    counts = Counter()
    # 相邻样本交错执行各组，降低预热和机器负载对组间时延的系统偏差。
    for index, row in enumerate(rows):
        matrix = list(paths)
        offset = index % len(matrix)
        for group, locale in matrix[offset:] + matrix[:offset]:
            try:
                measured = await experiment.recognize(row, locale, group)
            except Exception as ex:
                measured = dict(id=row['id'], group=group, locale=locale, http=0, error=f'{type(ex).__name__}: {ex}')
            with paths[(group, locale)].open('a', encoding='utf-8', newline='\n') as stream:
                stream.write(json.dumps(measured, ensure_ascii=False) + '\n')
            counts[(group, locale, measured['http'])] += 1
        print(f'已运行 {index + 1}/{len(rows)} {row["id"]}', flush=True)
    failures = sum(n for (_, _, status), n in counts.items() if status != 200)
    manifest.update(total=sum(counts.values()), failures=failures, post_control_network_denials=len(denied) - 1,
                    results={path.name: sha256(path) for path in paths.values()})
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print(f'矩阵已运行 {sum(counts.values())} 条，仪器错误 {failures} 条，评测期间额外出站拦截 {len(denied) - 1} 次', flush=True)
    return 2 if failures or len(denied) != 1 else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    for arg in ('work', 'dependencies', 'embedding', 'reranker', 'choice', 'catalog', 'entities'):
        parser.add_argument('--' + arg, type=Path, required=True)
    parser.add_argument('--translation', type=Path)
    parser.add_argument('--translation-tokenizer', type=Path)
    parser.add_argument('--gpu-dependencies', type=Path)
    parser.add_argument('--factory-id', default=FACTORY, help='合成上下文标识')
    parser.add_argument('--device', choices=('cpu', 'cuda'), default='cpu')
    parser.add_argument('--group', choices=('ALL', *PATHS), default='ALL')
    parser.add_argument('--locale', choices=LOCALES)
    parser.add_argument('--only-id', help='在独立输出目录中补跑单条冻结题')
    parser.add_argument('--smoke', action='store_true')
    settings = parser.parse_args()
    if settings.group in {'A', 'C', 'ALL'} and not (settings.translation and settings.translation_tokenizer):
        parser.error('A 与 C 需要隔离目录下的实际翻译模型和 tokenizer')
    if (settings.locale and (settings.group == 'ALL' or settings.locale not in PATHS[settings.group])
            or settings.only_id and not settings.locale):
        parser.error('补跑须选定确切分组和该组支持的语种')
    sys.exit(asyncio.run(run(settings)))
