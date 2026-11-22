"""用本地模型执行翻译、向量编码、重排和候选概率计算。"""

import numpy as np
import torch
from transformers import AutoModelForCausalLM, AutoModelForSequenceClassification, AutoTokenizer, M2M100Tokenizer

from ai.matcher.decision import (
    ASK_PREDICATE_RULES, DecisionMatcher, RequestPurpose, ask_predicate_text, build_purpose_messages,
)


class Translation:
    def __init__(self, model, tokenizer):
        import ctranslate2

        self.engine = ctranslate2.Translator(str(model), device='cpu', compute_type='int8', intra_threads=6)
        self.tokenizer = M2M100Tokenizer.from_pretrained(str(tokenizer), local_files_only=True)

    def translate(self, texts, locale, usage):
        if not texts:
            return []
        self.tokenizer.src_lang = locale[:2]
        tokens = [self.tokenizer.convert_ids_to_tokens(self.tokenizer.encode(text)) for text in texts]
        if any(len(row) > 256 for row in tokens):
            raise ValueError('翻译输入超过固定 token 上限')
        target = '__zh__'

        def decode(batch, minimum):
            output = self.engine.translate_batch(batch, target_prefix=[[target] for _ in batch], beam_size=4,
                                                 max_input_length=256, max_decoding_length=160,
                                                 min_decoding_length=minimum)
            hypotheses = [row.hypotheses[0] for row in output]
            if any(not row or row[0] != target or len(row) >= 160 for row in hypotheses):
                raise ValueError('翻译输出缺少目标语言标记或达到上限')
            usage['mt_input'] += sum(len(row) for row in batch)
            usage['mt_output'] += sum(len(row) for row in hypotheses)
            return [self.tokenizer.decode(self.tokenizer.convert_tokens_to_ids(row), skip_special_tokens=True)
                    for row in hypotheses]

        translated = decode(tokens, 1)
        empty = [i for i, result in enumerate(translated) if not result.strip()]
        if empty:
            usage['mt_retries'] += len(empty)
            for index, retried in zip(empty, decode([tokens[i] for i in empty], 3)):
                translated[index] = retried
        return translated


class Embedding:
    def __init__(self, path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tokenizer = Tokenizer.from_file(str(path / 'tokenizer.json'))
        self.tokenizer.enable_padding()
        options = ort.SessionOptions()
        options.intra_op_num_threads = 6
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(path / 'model.onnx'), options, providers=['CPUExecutionProvider'])

    def encode(self, texts, usage=None):
        batch = self.tokenizer.encode_batch(texts)
        if len(batch[0].ids) > 256:
            raise ValueError('向量输入超过固定 token 上限')
        feeds = {'input_ids': [x.ids for x in batch], 'attention_mask': [x.attention_mask for x in batch],
                 'token_type_ids': [x.type_ids for x in batch]}
        matrix = self.session.run(None, {x.name: np.asarray(feeds[x.name], dtype=np.int64)
                                         for x in self.session.get_inputs()})[0]
        if matrix.ndim == 3:
            matrix = matrix[:, 0, :]
        norm = np.linalg.norm(matrix, axis=1, keepdims=True)
        if not np.isfinite(matrix).all() or (norm == 0).any():
            raise ValueError('向量非有限或为零')
        if usage is not None:
            usage['embedding_input'] += sum(sum(x.attention_mask) for x in batch)
        return matrix / norm


class Rerank:
    def __init__(self, path, usage, device):
        self.tokenizer = AutoTokenizer.from_pretrained(str(path), local_files_only=True)
        self.device = device
        self.model = AutoModelForSequenceClassification.from_pretrained(
            str(path), local_files_only=True, dtype=torch.float16 if device == 'cuda' else torch.float32,
        ).to(device).eval()
        self.usage = usage

    async def scores(self, query, documents):
        output = []
        with torch.inference_mode():
            for start in range(0, len(documents), 16):
                docs = documents[start:start + 16]
                batch = self.tokenizer([query] * len(docs), docs, padding=True, return_tensors='pt')
                if batch.input_ids.shape[1] > 256:
                    raise ValueError('重排输入超过固定 token 上限')
                self.usage['rerank_input'] += int(batch.attention_mask.sum())
                logits = self.model(**batch.to(self.device)).logits.flatten()
                if len(logits) != len(docs) or not torch.isfinite(logits).all():
                    raise ValueError('重排分数形状错误或非有限')
                output.extend(logits.tolist())
        self.last_scores = output
        return output


class LocalChoice(DecisionMatcher):
    """沿用产品选择和先问提示、映射及阈值。模型概率来自本机 Qwen。"""

    def __init__(self, path, usage, device):
        super().__init__()
        self.tokenizer = AutoTokenizer.from_pretrained(str(path), local_files_only=True)
        self.device = device
        self.model = AutoModelForCausalLM.from_pretrained(
            str(path), local_files_only=True, dtype=torch.float16 if device == 'cuda' else torch.float32,
        ).to(device).eval()
        self.usage = usage

    def batch(self, messages):
        continuation = messages[-1]['role'] == 'assistant'
        batch = self.tokenizer.apply_chat_template(messages, tokenize=True, add_generation_prompt=not continuation,
                                                   continue_final_message=continuation,
                                                   return_tensors='pt', return_dict=True)
        if batch.input_ids.shape[1] > 4096:
            raise ValueError('判断输入超过固定 token 上限')
        self.usage['choice_input'] += int(batch.input_ids.numel())
        return batch.to(self.device)

    def probabilities(self, messages, answer_tokens):
        batch = self.batch(messages)
        with torch.inference_mode():
            logits = self.model(**batch, use_cache=False, logits_to_keep=1).logits[0, -1]
        allowed = torch.stack([logits[ids].float().logsumexp(dim=0) for ids in answer_tokens.values()])
        if not torch.isfinite(allowed).all():
            raise ValueError('选择概率非有限')
        self.usage['choice_logits_positions'] += 1
        return dict(zip(answer_tokens, allowed.softmax(dim=0).tolist()))

    def letters(self, messages, answers):
        tokens = {letter: [self.tokenizer.encode(prefix + letter, add_special_tokens=False)
                           for prefix in ('', ' ')] for letter in answers}
        if any(len(ids) != 1 for variants in tokens.values() for ids in variants):
            raise ValueError('受限字母必须编码为一个 token')
        return self.probabilities(messages, {letter: list({t[0] for t in variants})
                                             for letter, variants in tokens.items()})

    async def _choose_native(self, messages, letters, opts):
        probabilities = self.letters(messages, letters)
        self.last_choice = dict(zip((row['intent_code'] for row in opts), probabilities.values()))
        return probabilities

    async def ask_probability(self, query, role, history=None, rules=None):
        messages = [{'role': 'system', 'content': (rules or ASK_PREDICATE_RULES) + '\n只回答 A 或 B。A = 必须先问，B = 可以直接处理。'},
                    {'role': 'user', 'content': ask_predicate_text(query, role, history)}]
        return self.letters(messages, 'AB')['A']

    async def request_purpose(self, query, role, history=None):
        messages = build_purpose_messages(query, role, history)
        messages.append({'role': 'assistant', 'content': '{"purpose":"'})
        # 三个枚举的首 token 各不相同，可以在同一个 JSON 槽内约束选择。
        tokens = {purpose: self.tokenizer.encode(purpose.value, add_special_tokens=False)[:1]
                  for purpose in RequestPurpose}
        if len({tuple(ids) for ids in tokens.values()}) != len(tokens):
            raise ValueError('目的枚举的首 token 无法区分')
        distribution = self.probabilities(messages, tokens)
        return max(distribution, key=distribution.get)

    async def _call(self, payload, body_validator=None, content_validator=None):
        # 用于复用候选粗选的输出验证。无 SDK、URL 或 API 密钥。
        if body_validator is not None:
            raise RuntimeError('本地实验未接入云端组合退路')
        batch = self.batch(payload['messages'])
        with torch.inference_mode():
            result = self.model.generate(**batch, do_sample=False, temperature=None, top_p=None, top_k=None,
                                         max_new_tokens=payload['max_tokens'])
        tokens = result[0, batch.input_ids.shape[1]:]
        self.usage['choice_generated'] += len(tokens)
        content = self.tokenizer.decode(tokens, skip_special_tokens=True)
        if content_validator is not None:
            problem = content_validator(content)
            if problem is not None:
                raise ValueError(problem)
        return {'choices': [{'message': {'content': content}}]}
