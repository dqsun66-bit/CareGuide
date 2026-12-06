# 审核式医院知识更新与字符重叠实验

2026-12-06更新：已在独立`data/jiangsu_hefei_hospitals_v3_20261206`发布17家医院、18个院区、99条正式知识，并建立99个1024维bge-m3向量。44个去重来源网址对应88条按类别/院区登记的来源记录，不能混淆计数。旧46条语料与旧集合保留。详见[扩展核验记录](agentarts/hospital-expansion-verification-2026-12-06.md)。以下首次演练、3条待审候选及5例字符重叠实验属于12月5日记录，不应误读为12月6日仍未建索引。

本流程只处理明确指定的本地快照，不抓取网络、不调用模型、不创建生产索引。原有冻结语料的摘要没有原文坐标，继续保持 `provenance=None`，不能据此宣称全文已切片或全部网页已入库。

## 准备候选

从语料 `sources.json` 选择一个 `Source` 对象保存为独立 JSON。保留来源的 `acquisition_method`、局限说明、原始字节 SHA256；`indexed_excerpt` 仍然只是摘录。新修订应使用新的 `source_id`、新的 `snapshot_path` 和重新审核的来源元数据。

```powershell
.venv/Scripts/python.exe scripts/prepare_hospital_knowledge.py prepare --snapshot path/to/source.html --source path/to/source.json --document-id official-guide --campus-id js_taizhou_003_main --city 泰州 --output output/review/candidates.json
```

输出文件必须不存在。输入按 UTF-8 严格解码；HTML 去掉脚本、样式、语义导航/页眉/页脚、已知导航类名和隐藏内容，保留正文标题及完整编号步骤。老网站未标注的侧栏或版权文字可能残留，候选审核需核对原快照和类别相关性；本工具不保证每种页面模板均完整抽取。

候选束仅保存一次归一化正文。每条候选保存显式医院/院区/类别、源文档 ID、原始快照哈希、归一化全文哈希、半开字符区间 `[start,end)`、标题及切片策略版本。区间对应归一化后正文，不能用于直接定位原始 HTML 字节。策略标明 `min/max/overlap`；`target_min` 是参数下限校验，不保证每个短章节达到该长度。超长编号项整体保留，可能超过切片上限。

## 明确审核并发布新目录

审核者逐条查看 `bundle.normalized_text[start:end]`、官方快照和来源元数据，填写独立 JSON 数组。工具不自动生成批准决定；每个候选都必须具有明确的 `approved` 或 `rejected` 决定。`candidate_sha256` 应取审核当时 `candidate.digest()` 的值；它绑定正文、区间、范围、策略和完整来源元数据。任何文本、修订、来源网址、有效期或策略改变均需重新审核。

```json
[
  {
    "candidate_id": "chunk_<id>",
    "candidate_sha256": "<64-character digest of the reviewed candidate>",
    "decision": "approved",
    "reviewer": "explicit reviewer identity",
    "reviewed_at": "2026-12-05T16:00:00+08:00"
  }
]
```

```powershell
.venv/Scripts/python.exe scripts/prepare_hospital_knowledge.py publish --base-corpus data/jiangsu_hospitals_v2 --bundle output/review/candidates.json --reviews output/review/decisions.json --snapshot path/to/source.html --target output/review/corpus-next --built-at 2026-12-05T16:00:00+08:00 --replace-document-id explicitly-reviewed-old-record-id
.venv/Scripts/python.exe scripts/index_jiangsu_hospitals.py --corpus-dir output/review/corpus-next --today 2026-12-05
```

`--replace-document-id` 可重复，且必须为确实存在的旧记录；不传则只追加。只有明确批准、当前快照及元数据仍匹配的候选可转成 `KnowledgeRecord`。现有正式记录仍限制为 50–1000 字符，不合规候选不能直接发布。发布使用既有 `write_corpus` 的完整校验和原子目录写入；目标存在即失败。未经替换的旧记录、来源和验证记录保留，因此基础语料在发布时间也必须有效；涉及医院身份/地址来源变更或旧来源移除时，需单独准备经审核的完整新版本并调用现有 `write_corpus`。

上述索引命令默认只验证并预览集合名，`external_calls=0`。正式向量构建仍由现有工具的显式 `--apply` 与私有配置控制，此次开发和评测没有执行。集合名绑定新语料 manifest 指纹；新目录自然得到独立集合名，旧目录与集合不删除。启用新版本或恢复旧版本时，显式配置 `CAREGUIDE_HOSPITAL_CORPUS_DIR` 为对应目录，使用匹配指纹的集合并重新加载服务；此流程本身不会切换运行配置。

## 查询上下文

`merge_evidence_context(evidence)` 先按排名去重 ID，再合并同范围、源文档、两个来源哈希、策略、标题及来源归属一致的相邻或重叠区间。重叠处字符必须完全相同；无坐标旧摘要保持原样，跨医院、类别、修订或有未提供原文的间隙不拼接。结果保留最早检索排名及其展示字段，`merged_ids` 保留被合并的原记录 ID。原始检索数量与合并后 `context_count` 分别报告。

## 离线重叠实验

```powershell
.venv/Scripts/python.exe scripts/evaluate_hospital_overlap.py --output output/hospital_knowledge_lifecycle/overlap_comparison.json
```

使用 `tests/fixtures/hospital_overlap_cases.json` 的 5 个作者设定、回归测试核对答案区间的合成案例：第一/第二个 600 字符边界、段内对照、完整编号项、多查询词干扰。它们不是医院正式审核事实，也不是独立真实问答集。比较 `max=600` 时的 `overlap=0/60/90/120`（0/10/15/20%），在既定范围内使用本地 BM25、top-k=3。

报告同时列出全部候选中的答案覆盖、检索单片段精确答案召回、合并上下文精确答案召回、索引总字符与重复字符、检索原上下文/合并上下文字符和减少的重复字符。精确答案召回按完整预期字符串判定，不能证明答案生成质量或临床正确性。字符开销只计算正文 Unicode 字符，不包括元数据、提示模板，也不表示模型 token 数。

本次结果：

| overlap 字符 | 单片段召回 | 合并上下文召回 | 索引重复字符 | 原上下文字符 | 合并上下文字符 | 去除重复字符 |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | 0.4 | 1.0 | 0 | 5443 | 5443 | 0 |
| 60 | 1.0 | 1.0 | 540 | 5563 | 5383 | 180 |
| 90 | 1.0 | 1.0 | 900 | 5113 | 4843 | 270 |
| 120 | 1.0 | 1.0 | 1200 | 5203 | 4843 | 360 |

零重叠也能在检索到相邻片段时通过合并恢复边界答案；有重叠时部分答案可单片段覆盖。该小型合成实验不代表全院语料上的通用最优参数，增加重叠也会提高索引冗余。

本次实际快照演练：`src_taizhou_003_appointment` 为 `direct_http` 官方 HTML，生成 2 条未审核候选；另一个 `src_taizhou_001_registration` 为 `indexed_excerpt`，生成 1 条未审核候选。候选输出保存在忽略的 `output/hospital_knowledge_lifecycle/`，没有批准或发布这些真实来源候选，没有改变原 46 条记录或生产索引。端到端发布测试仅在临时目录使用明确批准的合成资料演练。
