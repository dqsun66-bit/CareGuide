# Hospital evidence expansion implementation plan

> **For agentic workers:** Use subagent-driven-development for independent source research, followed by code and source review. Preserve others' changes.

**Goal:** 补深现有医院并将证据充分的合肥/七市医院纳入统一RAG，保留可追溯的真实性边界。

**Architecture:** 官方网页证据采集与核验输出独立批次；共用现有Source、KnowledgeRecord、write_corpus以及指纹索引。ID/manifest只作兼容扩展；先验证新版本再切换生产。

**Tech Stack:** Python/Pydantic、HTML快照、BM25/Chroma/bge-m3、现有AgentArts网关、pytest、Word/PDF。

## Tasks

- [x] 采集并审查现有15家官方就诊/出行资料，记录不可访问、过时和院区不明的缺口。
- [x] 核验合肥原3家及其他同城高质量官方来源；仅收录证据充分、身份与院区能确定的医院。
- [x] 在tests/test_hospital_corpus_models.py对应测试或新测试中先覆盖安徽ID与新manifest；修改careguide/hospital_corpus/models.py的兼容ID/版本约束，保留江苏旧版测试。
- [x] 新增可复现扩展构建脚本，合并审核过的Source/Record/Verification；记录来源与字符坐标、重复/冲突判断和缺失矩阵，写入新data目录。
- [x] 使用validate_jiangsu_hospital_corpus.py验证新版本，增加冻结官方证据检索和跨院区/未知问题负例，运行相关回归。
- [x] 使用index_jiangsu_hospitals.py默认预览，核对后显式--apply创建新集合，保留旧集合，更新私有配置目录并重载原有服务。
- [x] 真实接口与网关多轮验证新数据、材料追问和地址纠正；若云入口不可用，明确记录本地/平台验证边界，不冒充手机通过。
- [x] 同步正式Word、项目PDF、日期分明的验证证据及新版ZIP；渲染逐页检查，保留旧包，不自动替换比赛平台。
- [x] 独立代码/资料复核，修正发现项，记录Git恢复点与最终统计。

## Publication rule

发现某医院官网资料不足不阻塞其他已核实资料发布，但该院必须在缺失表中逐项说明；不能把“已检查15家”写成“15家所有信息已补齐”。实际数量由源资料决定。检索指标按测试集及检索模式分别报告，不承诺普遍100%准确或token降幅。

## 完成证据与边界

17医院18院区99条（新增55、退役2），44去重来源URL；99个1024维bge-m3向量已建并切换。778相关测试、22行政检索正负例、4类真实接口及6轮签名网关实测通过；旧45例显式排除2条退役记录，余43例R@1=96.43%、R@3/5=100%。公开浏览器连接不可用、登录过期，未声称云端公开网页或新版手机通过。最终材料另存V6，不替换报名系统旧包。详细证据见docs/agentarts/hospital-expansion-verification-2026-12-06.md及output/hospital-expansion-20261206。
