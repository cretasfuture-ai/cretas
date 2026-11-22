# 三语只读意图隔离实验

用同一组冻结角色、日期和 275 条平台目录，比较中文原文、A 全文离线机翻、B 外语直入既有链、C 保护参数后的中文桥接。评测调用 `ai.api._do_match` 和真实 `Orchestrator.match`。进程仅产生识别结果和澄清姿态。合成目录允许识别写候选，选中写候选时终止于实验记录。

## 准备材料

从仓库根目录运行下列命令。工作目录在工作树之外。`corpus.py` 按规划第九节取双语译稿，从开发集复核姿态和可接受意图，从每日探针 JSON 仅取四个首轮题面。识别进程只读 `input.jsonl`。`items.jsonl` 和独立人工字段判据 `field-oracle.json` 仅用于事后计分。后者以 `2026-11-21T12:00:00+01:00` 为键，按题号、可选语种列出 `date`、`quantity`、`unit`、`negation`、`entity` 的值数组，另列 `known_target_missing_parameters`。`entities.json` 是合成业务名称到别名数组的映射，无别名时用 `{}`。

```powershell
python -I -B -X utf8 tests/intent-acceptance/lab/i18n-intent/corpus.py --plan '<规划文件>' --out '<工作目录>'
python -I -B -X utf8 tests/intent-acceptance/scan_catalog.py --out '<工作目录>/catalog-rw.json'
python -I -X utf8 -m unittest discover -s tests/intent-acceptance/lab/i18n-intent -p test_*.py
python -I -B -X utf8 -m pytest tests/intent-acceptance/test_acceptance_tools.py -q -p no:cacheprovider
```

环境需有 Python 3.10+、仓库识别组件依赖，以及 `torch`、`transformers`、`onnxruntime`、`sentencepiece` 和 `ctranslate2`。单独预取公开模型文件后，以绝对路径传入。实际版本和文件哈希记录在运行 manifest。

| 接缝 | 实验接法 |
|---|---|
| 租户目录 | 平台目录与现有读写扫描器，合成租户作用域，无真实业务表、角色授权和工具注册 |
| 召回 | BGE-base-zh-v1.5 ONNX + 真实 `BlendRetriever`，内存相似度接缝，仅描述向量 |
| 重排 | 真实编排器的 Top-50 → Top-10，基础版 bge-reranker-v2-m3 本地权重 |
| 目的、选择、先问 | 复用产品提示、候选映射与激进档阈值，本机 Qwen2.5-0.5B-Instruct 从实测 logits 归一化选项，目的分类约束在三个枚举的首 token |
| A / C | M2M100 418M CTranslate2 INT8。A 译整句，C 独立提取字段并翻译保护片段之间的文本 |

日期窗口采用 Europe/Rome 固定 2026-11-21，半开区间，周从周一开始，最近七天为此前七个完整日。逐题保留原句、桥接和检测字段。精确表、例句向量、Java 前置、云端强模型、完整多语检索、真实权限、参数绑定和写确认均需要另行实测。

## 离线运行

在支持 Linux 网络命名空间的本机环境中启动。启动侧需要建立命名空间的权限，推理进程切至指定普通用户，清空继承环境与能力，仅可使用该命名空间的环回。非环回地址经内核与 Python 审计钩子分别验证。`--group` 可以选择 `ZH`、`A`、`B`、`C` 或 `ALL`，全量交错执行。默认 CPU，CUDA 用 `--device cuda`，如需要独立 CUDA 包目录可传 `--gpu-dependencies`。普通用户需可读模型、源码、依赖，可写工作目录。

```bash
bash tests/intent-acceptance/lab/i18n-intent/offline.sh "$python" "$dependencies" "$work" "$run_user" \
  --embedding "$embedding" --reranker "$reranker" --choice "$choice" \
  --translation "$translation" --translation-tokenizer "$translation_tokenizer" \
  --catalog "$work/catalog-rw.json" --entities "$work/entities.json" --group ALL
```

原始输出 `results-<组>-<语种>.jsonl` 中的 `http` 是现有计分协议使用的本地结果状态。每组应再单独运行现有计分器，并补充显式先问、参数保真、召回、读写方向与时延读数。

机翻仅产出语言标记时，使用同一权重提高最短解码长度重译一次，token 计数包含两次推理。C 的片段仍为空时，在桥接中保留原语，并记录在 `untranslated_bridge_segments`。补跑可加 `--group C --locale it-IT --only-id '<冻结题号>'`。使用新的工作目录，保留首轮和每次补跑结果。

```bash
python -I -B -X utf8 tests/intent-acceptance/score_recognize.py \
  --items "$work/items.jsonl" --results "$work/results-A-en-US.jsonl" \
  --catalog "$work/catalog-rw.json" --out "$work/score-A-en-US.json" --label A-en-US
python -I -B -X utf8 tests/intent-acceptance/lab/i18n-intent/measure.py --work "$work"
```

共用 scorer 将无匹配也记入先问。补充计分按实际澄清信号统计，并保留候选方向错误。每题记录模型实际输入 token、翻译输出 token、决策读取的 logits 位置和真实生成 token。字段分数来自人工期望与送入识别器的文本字面值，实际业务参数绑定和金额计价记为未测。
