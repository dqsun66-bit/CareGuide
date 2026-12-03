<template>
  <main :class="['app-shell', `app-shell-${activeView}`, { 'is-focus': focusMode }]">
    <a class="skip-link" href="#main-content">跳到主要内容</a>
    <header class="topbar">
      <a class="brand" href="#" aria-label="CareGuide 首页" @click.prevent="activeView = 'chat'">
        <span class="brand-mark" aria-hidden="true">十</span>
        <span class="brand-name">CareGuide</span>
      </a>

      <nav class="view-nav" aria-label="页面导航">
        <button :class="{ active: activeView === 'chat' }" @click="activeView = 'chat'">对话</button>
        <button :class="{ active: activeView === 'knowledge' }" @click="activeView = 'knowledge'">知识库</button>
        <button v-if="identity.role !== 'user'" :class="{ active: activeView === 'operations' }" @click="activeView = 'operations'; loadOperations()">咨询记录与评测</button>
        <button :class="{ active: activeView === 'appointments' }" @click="activeView = 'appointments'; loadAppointments()">模拟预约</button>
        <button :class="{ active: activeView === 'parking' }" @click="activeView = 'parking'">行程重规划</button>
      </nav>

      <div class="topbar-tools">
        <span class="environment-pill">
          <i :class="healthOk ? 'online' : 'offline'"></i>
          {{ healthOk ? '服务在线' : '服务未连接' }}
        </span>
        <a class="docs-link" :href="docsUrl" target="_blank" rel="noreferrer">API 文档</a>
        <button class="avatar-button" title="当前用户">{{ userInitial }}</button>
      </div>
    </header>

    <div v-if="toast" class="toast" role="status">{{ toast }}</div>

    <section v-if="activeView === 'chat'" id="main-content" class="page page-chat">
      <div class="page-heading">
        <div class="heading-copy">
          <span class="kicker">个人学习项目</span>
          <h1>CareGuide 对话</h1>
          <p>查询药品信息、科室资料或挂号流程，查看来源和执行记录。</p>
        </div>
        <div class="heading-actions">
          <span class="session-label">{{ settings.conversationId || '新会话' }}</span>
          <button class="quiet-button" title="清空当前消息并创建新会话" @click="clearConversation">新会话</button>
        </div>
      </div>

      <div class="chat-layout" :class="{ 'is-wide': sidebarCollapsed }">
        <button
          v-if="!focusMode"
          class="sidebar-handle"
          type="button"
          :title="sidebarCollapsed ? '展开会话侧栏' : '收起会话侧栏'"
          :aria-label="sidebarCollapsed ? '展开会话侧栏' : '收起会话侧栏'"
          :aria-expanded="!sidebarCollapsed"
          @click="sidebarCollapsed = !sidebarCollapsed"
        >
          <span aria-hidden="true">{{ sidebarCollapsed ? '‹' : '›' }}</span>
        </button>
        <section class="chat-stage">
          <div class="stage-bar">
            <div class="stage-context">
              <span class="context-dot"></span>
              <span>{{ currentBackend.baseUrl }}</span>
            </div>
            <div class="stage-bar-actions">
              <button class="link-button stage-sidebar-toggle" type="button" @click="focusMode = !focusMode">
                {{ focusMode ? '退出半全屏 · Esc' : '半全屏' }}
              </button>
            </div>
          </div>

          <div class="messages" ref="messageList" @scroll="trackScroll">
            <article v-for="item in messages" :key="item.id" :class="['message', item.role]">
              <div class="message-meta">
                <span>{{ item.role === 'user' ? '你' : currentBackend.label + ' Agent' }}</span>
                <small v-if="item.meta">{{ item.meta }}</small>
              </div>
              <AnswerBody v-if="item.role === 'assistant'" :content="item.answer?.body || item.content" :sources="item.answer?.sources || []" />
              <p v-else>{{ item.content }}</p>
              <RegistrationEntry v-if="item.role === 'assistant' && !item.simulation && hasRegistrationGuide(item)" />
              <div v-if="item.role === 'user' && item.attachments?.length" class="message-attachments">
                <span v-for="att in item.attachments" :key="att.id" class="message-attachment">
                  {{ att.kind === 'pdf' ? 'PDF' : '图片' }} · {{ att.filename }}
                </span>
              </div>
              <div v-if="item.role === 'assistant' && (item.answer?.body || item.content)" class="message-actions">
                <button class="link-button message-copy" type="button" @click="copyMessage(item)">复制回答</button>
              </div>
              <section v-if="item.mapSelection" class="chat-map-card" aria-label="真实院区候选">
                <div class="chat-map-card-heading">
                  <strong>请选择真实院区</strong>
                  <small>院区信息来自高德地图，请确认后查询周边停车场。</small>
                </div>
                <button v-for="hospital in item.mapSelection.hospitals" :key="hospital.hospital_id"
                  class="chat-map-option" :data-testid="`map-hospital-${hospital.hospital_id}`"
                  :disabled="busy || item.mapSelection.resolved"
                  @click="selectChatHospital(item.mapSelection, hospital)">
                  <strong>{{ hospital.name }}</strong>
                  <span>{{ hospital.address || '地址未提供' }}</span>
                  <small>{{ [hospital.city_name, hospital.district_name].filter(Boolean).join(' · ') || '行政区未知' }}</small>
                  <small class="source-badge">高德地图 · map_poi</small>
                </button>
              </section>
              <section v-if="item.mapParking" class="chat-map-card" aria-label="真实停车摘要">
                <div class="chat-map-card-heading">
                  <strong>{{ item.mapParking.hospital.name || '已选真实院区' }}</strong>
                  <small>{{ item.mapParking.hospital.address || '院区地址未提供' }}</small>
                  <small class="source-badge">高德地图 · map_poi · {{ formatMapObservation(item.mapParking.hospital.observed_at) }}</small>
                </div>
                <div v-if="item.mapParking.candidates.length" class="chat-parking-list">
                  <button v-for="candidate in item.mapParking.candidates" :key="candidate.parking_id"
                    type="button" class="chat-map-option chat-parking-route"
                    @click="openChatParkingMap(item.mapParking, candidate.parking_id)">
                    <strong>{{ candidate.name }}</strong>
                    <span>{{ mapParkingDistance(candidate) }} · {{ parkingTruthLabels(candidate).availability }}</span>
                    <small>{{ parkingTruthLabels(candidate).accessibility }}</small>
                    <small class="source-badge">高德地图 · map_poi · {{ formatMapObservation(candidate.observed_at) }}</small>
                    <b>规划路线 →</b>
                  </button>
                </div>
                <p v-else class="chat-map-empty">高德地图暂未返回周边停车场；实时车位未知，无障碍通行未核实。</p>
                <button data-testid="open-map-parking" :disabled="busy" @click="openChatParkingMap(item.mapParking)">在地图中查看</button>
              </section>
              <details v-if="item.timings" class="answer-timings">
                <summary>处理耗时 · {{ Math.round(item.timings.total_ms) }} ms</summary>
                <span v-for="(ms, phase) in item.timings.phases_ms" :key="phase">{{ phaseLabel(phase) }}：{{ Math.round(ms) }} ms · </span>
                <small v-if="item.timings.first_content_ms != null">首段正文：{{ Math.round(item.timings.first_content_ms) }} ms。</small>
                <small>阶段可能嵌套或并行，不能直接相加。</small>
              </details>
              <div v-if="item.progress" class="work-panel" aria-live="polite" data-testid="stream-progress">
                <div class="work-panel-bar" aria-hidden="true"><span></span></div>
                <ol class="work-stages">
                  <li v-for="(stage, index) in item.progress.stages" :key="`${stage.stage || 'stage'}-${index}`"
                    :class="{ 'is-done': index < item.progress.stages.length - 1, 'is-active': index === item.progress.stages.length - 1 }">
                    <span class="stage-dot" aria-hidden="true"></span>
                    <span class="stage-text">{{ stage.message }}</span>
                    <span v-if="index === item.progress.stages.length - 1" class="stage-ellipsis" aria-hidden="true"></span>
                  </li>
                </ol>
                <p v-if="!item.progress.stages?.length" class="work-stages-fallback">
                  <span class="stage-dot is-active" aria-hidden="true"></span>{{ item.progress.message }}
                </p>
                <ul v-if="item.progress.workflow?.tasks?.length" class="work-tasks">
                  <li v-for="task in item.progress.workflow.tasks" :key="`${task.id}-${task.revision}`">
                    <span class="task-name">{{ task.label }}</span>
                    <span class="task-state">{{ taskProgressLabel(task.status) }}</span>
                  </li>
                </ul>
              </div>
              <div v-if="item.simulation" class="simulation-banner">CareGuide 合成医院 · 模拟数据 · 不可用于真实就诊</div>
              <div v-if="item.evidence?.length && !item.answer?.sources?.length" class="evidence-list">
                <div v-for="source in item.evidence" :key="source.record_id" class="evidence-source">
                  <a :href="safeSourceUrl(source.citation?.url || source.source_url)" target="_blank" rel="noopener noreferrer">
                    {{ source.title || source.record_id }}
                  </a>
                  <small v-if="source.citation?.review_status === 'open_dataset_unreviewed'">
                    开放研究数据 · 未经临床审核
                  </small>
                </div>
              </div>
              <div v-for="action in item.actionRequests" :key="action.id" class="action-card">
                <strong>{{ actionLabel(action.type) }}</strong>
                <span>{{ action.status === 'pending_confirmation' && !currentAction(activeWorkflow, action) ? '已失效，请查看当前操作' : action.status }}</span>
                <pre>{{ formatJson(action.arguments) }}</pre>
                <p>{{ action.message }}</p>
                <div v-if="action.status === 'pending_confirmation'" class="action-buttons">
                  <button :disabled="busy || !currentAction(activeWorkflow, action)" @click="confirmPendingAction(action)">确认执行模拟操作</button>
                  <button :disabled="busy || !currentAction(activeWorkflow, action)" class="quiet-button" @click="rejectPendingAction(action)">拒绝</button>
                </div>
                <button v-if="['reconciling', 'executing'].includes(action.status)" :disabled="busy" @click="confirmPendingAction(action)">核对操作结果</button>
              </div>
              <div v-for="task in item.workflow?.tasks || []" :key="`${task.id}-${task.revision}`" class="action-card">
                <strong>{{ task.label }}</strong><span>{{ currentTask(activeWorkflow, item.workflow, task) ? task.status : '已有更新，请查看最新任务' }}</span>
                <small v-for="scope in task.current_scope || []" :key="scope.label">{{ scope.label }}：{{ scope.value }}</small>
                <form v-if="task.status === 'waiting_input'" @submit.prevent="answerTask(item.workflow, task)">
                  <label v-for="field in task.missing_fields" :key="field">
                    {{ workflowFieldLabel(field) }}
                    <select v-if="task.options.some(option => option.field === field)"
                      v-model="workflowAnswers[`${item.workflow.id}:${task.id}:${task.revision}:${field}`]"
                      :disabled="busy || !currentTask(activeWorkflow, item.workflow, task)">
                      <option disabled value="">请选择</option>
                      <option v-for="option in task.options.find(option => option.field === field).values" :key="option.id" :value="option.id">
                        {{ option.name || option.start || option.id }} · {{ option.department || option.id }}
                      </option>
                    </select>
                    <select v-else-if="field === 'time_period'"
                      v-model="workflowAnswers[`${item.workflow.id}:${task.id}:${task.revision}:${field}`]"
                      :disabled="busy || !currentTask(activeWorkflow, item.workflow, task)">
                      <option disabled value="">请选择时段</option>
                      <option value="morning">上午</option><option value="afternoon">下午</option><option value="evening">晚上</option>
                    </select>
                    <input v-else v-model="workflowAnswers[`${item.workflow.id}:${task.id}:${task.revision}:${field}`]"
                      :disabled="busy || !currentTask(activeWorkflow, item.workflow, task)" />
                  </label>
                  <button :disabled="busy || !currentTask(activeWorkflow, item.workflow, task)">提交并继续</button>
                </form>
                <button v-if="['waiting_input', 'waiting_confirmation', 'waiting_dependencies', 'running', 'ready', 'blocked'].includes(task.status)"
                  :disabled="busy || !currentTask(activeWorkflow, item.workflow, task)" @click="cancelTask(item.workflow, task)">取消该任务</button>
              </div>
              <div v-if="item.trace" class="message-trace">
                <div class="trace-head">
                  <span>工具调用</span>
                  <small v-if="item.trace.requestId">#{{ item.trace.requestId }}</small>
                </div>
                <div v-if="item.trace.toolCalls?.length" class="trace-calls">
                  <details v-for="(call, index) in item.trace.toolCalls" :key="`${item.id}-${index}`" open>
                    <summary>
                      <strong>{{ call.tool_name || 'unknown_tool' }}</strong>
                      <span>{{ call.success ? '成功' : '失败' }}</span>
                    </summary>
                    <pre>{{ formatJson(call.input || {}) }}</pre>
                  </details>
                </div>
                <div v-else class="trace-empty-block">
                  <p>本次请求已生成 trace，但没有可展示的工具输入。</p>
                  <p v-if="item.trace.toolsUsed?.length" class="trace-note">已调用：{{ item.trace.toolsUsed.join(' · ') }}</p>
                </div>
              </div>
            </article>

            <div v-if="messages.length === 0" class="empty-state">
              <div class="empty-symbol">✦</div>
              <h2>从一个就医咨询开始</h2>
              <p>选择一个资料查询，或输入症状咨询、药品及挂号问题。</p>
              <div class="starter-prompts">
                <button @click="usePrompt('头痛就诊前要记录哪些信息？')">就诊准备</button>
                <button @click="usePrompt('请查询精氨酸布洛芬片0.2g的说明书注意事项')">药品说明书</button>
                <button @click="usePrompt('查询CareGuide合成医院消化内科的模拟医生')">模拟医生</button>
                <button @click="usePrompt('查询CareGuide合成医院消化内科2030年1月2日的模拟号源')">模拟号源</button>
              </div>
            </div>
          </div>

          <form class="composer" @submit.prevent="sendMessage">
            <div v-if="pendingAttachments.length" class="attachment-chips">
              <div v-for="(item, index) in pendingAttachments" :key="`${item.filename}-${index}`"
                class="attachment-chip" :class="{ 'is-uploading': item.status !== 'ready' }">
                <img v-if="item.preview" :src="item.preview" alt="" class="attachment-thumb" />
                <span v-else class="attachment-kind">PDF</span>
                <span class="attachment-name" :title="item.filename">{{ item.filename }}</span>
                <small v-if="item.status !== 'ready'">识别中…</small>
                <small v-else-if="item.warning" class="attachment-warn" :title="item.warning">⚠</small>
                <small v-else>{{ item.chars }} 字</small>
                <button type="button" class="attachment-remove" title="移除附件" @click="removeAttachment(index)">×</button>
              </div>
            </div>
            <textarea
              ref="composerRef"
              v-model="draft"
              rows="2"
              aria-label="输入消息"
              placeholder="描述症状、科室或挂号问题…"
              @input="autoGrowComposer"
              @keydown="onComposerKeydown"
            ></textarea>
            <div class="composer-bottom">
              <span class="composer-hint">{{ busy ? (activeStageMessage ? activeStageMessage + ' · 输入可保留，发送请稍候' : '正在接收实时进度，可停止接收。') : 'Enter 发送 · Shift + Enter 换行' }}</span>
              <div class="composer-actions">
                <button class="quiet-button attach-button" type="button" title="上传病例或检查报告（PDF / JPG / PNG，本地识别）" @click="pickAttachments">＋ 附件</button>
                <button class="quiet-button" type="button" :disabled="!settings.conversationId" @click="restoreWorkflow">恢复会话任务</button>
                <button v-if="busy" class="quiet-button" type="button" @click="cancelRequest">停止接收</button>
                <button v-else type="submit" :disabled="!draft.trim() || attaching">发送</button>
              </div>
            </div>
            <input ref="attachInput" type="file" multiple accept=".pdf,.jpg,.jpeg,.png,.webp" hidden @change="onAttachFiles" />
          </form>
        </section>

        <aside v-show="!sidebarCollapsed" class="chat-sidebar" ref="sidebarRef">
          <div class="chat-sidebar-scroll">
            <section class="side-card session-card">
              <div class="card-heading">
                <div>
                  <span class="kicker">Session</span>
                  <h2>会话信息</h2>
                </div>
                <span class="status-copy muted">{{ settings.conversationId ? '已启用' : '新会话' }}</span>
              </div>
              <div class="session-grid">
                <div>
                  <span>会话 ID</span>
                  <strong>{{ settings.conversationId || '自动生成' }}</strong>
                </div>
                <div>
                  <span>用户 ID</span>
                  <strong>{{ settings.userId || 'anonymous' }}</strong>
                </div>
              </div>
            </section>

            <section class="side-card connection-card">
              <div class="card-heading">
                <div>
                  <span class="kicker">Connection</span>
                  <h2>连接配置</h2>
                </div>
                <span class="status-copy" :class="healthOk ? 'success' : 'muted'">{{ healthLabel }}</span>
              </div>

              <label>
                <span>用户 ID</span>
                <input v-model="settings.userId" @change="persist" placeholder="u001" />
              </label>
              <label>
                <span>会话 ID</span>
                <input v-model="settings.conversationId" @change="persist" placeholder="自动生成" />
              </label>
              <div class="side-actions">
                <button @click="checkHealth">检查连接</button>
                <button class="quiet-button" @click="refreshConsole">刷新</button>
              </div>
            </section>

            <details class="access-settings side-access">
              <summary>
                <span>{{ identity.mode === 'bearer' ? `已认证：${settings.userId}` : identity.mode === 'required' ? '需要访问令牌' : '访问设置（本地演示无需填写）' }}</span>
              </summary>
              <label>访问令牌 <input v-model="accessInput" type="password" autocomplete="off" placeholder="仅启用认证的服务需要" /></label>
              <button :disabled="busy" @click="connectIdentity">连接</button>
              <small>令牌仅保存在当前浏览器标签页会话中。</small>
            </details>

            <section class="side-card trace-card">
              <div class="card-heading">
                <div>
                  <span class="kicker">Last trace</span>
                  <h2>最近一次请求</h2>
                </div>
                <span class="trace-status" :class="lastResponse ? 'has-data' : ''"></span>
              </div>

              <div v-if="lastResponse" class="trace-body">
                <div class="latency">
                  <span>响应耗时</span>
                  <strong>{{ lastResponse.latencyMs || '-' }}<small> ms</small></strong>
                </div>
                <dl class="detail-list">
                  <div><dt>主 Agent</dt><dd>{{ lastResponse.primaryAgent || lastResponse.agentType || '-' }}</dd></div>
                  <div><dt>意图</dt><dd>{{ lastResponse.intent || '-' }}</dd></div>
                  <div><dt>置信度</dt><dd>{{ formatPercent(lastResponse.routingConfidence) }}</dd></div>
                  <div><dt>知识库</dt><dd :class="lastResponse.knowledgeUsed ? 'success' : 'muted'">{{ lastResponse.knowledgeUsed ? '已使用' : '未使用' }}</dd></div>
                  <div><dt>检索后端</dt><dd>{{ lastResponse.retrievalBackend || '-' }}</dd></div>
                  <div><dt>模拟操作</dt><dd :class="lastResponse.simulation ? 'danger' : 'muted'">{{ lastResponse.simulation ? '是' : '否' }}</dd></div>
                  <div><dt>转人工</dt><dd :class="lastResponse.escalated ? 'danger' : 'muted'">{{ lastResponse.escalated ? '是' : '否' }}</dd></div>
                </dl>
                <div v-if="lastResponse.retrieval.mode !== 'not_used'" class="retrieval-summary">
                  <strong>{{ retrievalModeLabel(lastResponse.retrieval) }}</strong>
                  <div class="retrieval-metrics">
                    <span>BM25 {{ lastResponse.retrieval.lexicalCount }}</span>
                    <span>向量 {{ lastResponse.retrieval.denseCount }}</span>
                    <span>融合 {{ lastResponse.retrieval.fusedCount }}</span>
                    <span>Rerank {{ lastResponse.retrieval.reranked ? '已完成' : '未执行' }}</span>
                    <span>证据 {{ lastResponse.retrieval.finalCount }}</span>
                  </div>
                  <p v-if="lastResponse.retrieval.degradedReason" class="retrieval-warning">
                    降级原因：{{ lastResponse.retrieval.degradedReason }}
                  </p>
                </div>
                <div v-if="lastResponse.safety.disposition !== 'not_assessed'" class="safety-summary">
                  <span>安全分流：{{ safetyLabel(lastResponse.safety.disposition) }}</span>
                  <span v-if="lastResponse.recommendedDepartment">建议科室：{{ lastResponse.recommendedDepartment }}</span>
                </div>
                <p v-if="lastResponse.routingReason" class="routing-reason">{{ lastResponse.routingReason }}</p>
                <div v-if="lastTrace?.trace" class="trace-call-list">
                  <div class="trace-call-title">工具调用</div>
                  <div v-for="(call, index) in lastTrace.trace.toolCalls" :key="`${call.tool_use_id || index}`" class="trace-call-item">
                    <div class="trace-call-meta">
                      <strong>{{ call.tool_name || 'unknown_tool' }}</strong>
                      <span>{{ call.latency_ms || 0 }} ms</span>
                    </div>
                    <pre>{{ formatJson(call.input || {}) }}</pre>
                  </div>
                  <div v-if="!lastTrace.trace.toolCalls?.length" class="trace-empty-block">
                    <p>这次 trace 没有记录到工具输入。</p>
                    <p v-if="lastTrace.trace.toolsUsed?.length" class="trace-note">已调用：{{ lastTrace.trace.toolsUsed.join(' · ') }}</p>
                  </div>
                </div>
              </div>
              <p v-else class="side-empty">发送消息后，这里会显示 Agent 路由、意图和耗时。</p>
            </section>

            <section class="side-card monitor-card">
              <div class="card-heading">
                <div>
                  <span class="kicker">Runtime</span>
                  <h2>运行状态</h2>
                </div>
                <button class="link-button" @click="loadMonitor">刷新</button>
              </div>
              <div class="mini-stats">
                <div><strong>{{ totalRequests }}</strong><span>请求</span></div>
                <div><strong>{{ agentCount }}</strong><span>Agent</span></div>
                <div><strong>{{ activeAlerts.length }}</strong><span>告警</span></div>
              </div>
              <div v-if="activeAlerts.length" class="alert-note">{{ activeAlerts[0].message || '检测到运行告警' }}</div>
              <p v-else class="healthy-note">当前没有活跃告警。</p>
            </section>
          </div>
        </aside>
      </div>
    </section>

    <section v-else-if="activeView === 'knowledge'" id="main-content" class="page page-knowledge">
      <div class="page-heading">
        <div class="heading-copy">
          <span class="kicker">Knowledge operations</span>
          <h1>知识库</h1>
          <p>检索带来源的医疗资料；新增资料需先核验来源与适用范围。</p>
        </div>
        <div class="count-display"><strong>{{ knowledgeCount }}</strong><span>chunks</span></div>
      </div>

      <div class="knowledge-layout">
        <section class="workspace-card search-workspace">
          <div class="card-heading">
            <div><span class="kicker">Retrieval</span><h2>检索知识</h2></div>
            <code>POST /search</code>
          </div>
          <div class="search-line">
            <input v-model="searchQuery" placeholder="例如：头痛就诊前记录哪些信息" @keydown.enter="searchKnowledge" />
            <button @click="searchKnowledge" :disabled="busy || !searchQuery.trim()">搜索</button>
          </div>
          <label><input type="checkbox" v-model="rewriteSearch" /> 查询改写</label>
          <label><input type="checkbox" v-model="rerankSearch" /> 模型重排</label>
          <div v-if="searchResults.length" class="result-list">
            <article v-for="(item, index) in searchResults" :key="item.id || item.title || index" class="result-item">
              <span class="result-number">{{ String(index + 1).padStart(2, '0') }}</span>
              <div>
                <div class="result-title"><strong>{{ item.title || '未命名文档' }}</strong><small>score {{ item.score ?? '-' }}</small></div>
                <p>{{ item.content }}</p>
              </div>
            </article>
          </div>
          <div v-else class="workspace-empty">输入就医问题开始搜索。</div>
        </section>

        <section class="workspace-card import-workspace">
          <div class="card-heading"><h2>资料来源</h2></div>
          <p>查询结果保留来源和适用范围。药品需确认名称、剂型与规格；挂号指南需确认医院和院区。</p>
          <p>资料未覆盖时会说明无法核实。当前不提供诊断、处方、实时号源或实际预约。</p>
          <label>上传带来源的 JSON 资料包<input type="file" accept="application/json,.json" @change="importBundle" /></label>
          <button @click="loadOperations">刷新待审核资料</button>
          <article v-for="item in knowledgeSubmissions" :key="item.id">
            <p>{{ item.id }} · {{ item.status }} · {{ item.bundle.records.length }} 条资料</p>
            <button v-if="item.status === 'pending'" @click="reviewBundle(item, true)">审核通过</button>
            <button v-if="item.status === 'pending'" @click="reviewBundle(item, false)">驳回</button>
            <button v-if="item.status === 'reviewed'" @click="publishBundle(item)">发布</button>
          </article>
          <input v-model="reviewNote" placeholder="填写来源核对与适用范围审核意见" />
        </section>
      </div>

      <section class="workspace-card skills-workspace">
        <div class="card-heading">
          <div><span class="kicker">Loaded skills</span><h2>已加载能力</h2></div>
          <button class="link-button" @click="reloadSkillSet">重新加载</button>
        </div>
        <div class="skill-table">
          <div v-for="skill in skillsData.skills" :key="skill.skillId" class="skill-item">
            <span class="skill-dot"></span><strong>{{ skill.name || skill.skillId }}</strong><span>{{ skill.description || skill.scopeLabel }}</span><small>{{ skill.versionLabel }}</small>
          </div>
          <div v-if="!skillsData.skills.length" class="workspace-empty">暂无已加载 Skill。</div>
        </div>
      </section>
    </section>

    <section v-else-if="activeView === 'operations'" id="main-content" class="page">
      <div class="page-heading"><h1>咨询记录与开发评测</h1><button @click="loadOperations">刷新</button></div>
      <section class="workspace-card">
        <h2>我的咨询交接记录</h2>
        <p>对话中输入“转人工协助”即可创建本地记录。该队列尚未连接医院或医护。</p>
        <article v-for="item in handoffs" :key="item.id">
          <p><strong>{{ item.id }}</strong> · {{ item.status }} · {{ item.urgency }}</p>
          <p>{{ item.summary }}</p>
          <button v-if="item.status === 'open'" @click="updateHandoff(item, 'in_progress')">开始处理</button>
          <button v-if="item.status === 'in_progress'" @click="updateHandoff(item, 'resolved')">标记处理完成</button>
          <button v-if="['open', 'in_progress'].includes(item.status)" @click="updateHandoff(item, 'cancelled')">取消记录</button>
        </article>
        <p v-if="!handoffs.length">暂无咨询记录。</p>
      </section>
      <section class="workspace-card">
        <h2>开发集评测</h2>
        <p>运行意图识别评测；可附带对话和证据一致性 Judge。不会运行保留集或自动更新基线。</p>
        <label>开发样本数<input type="number" min="1" max="240" v-model.number="evalLimit" /></label>
        <label><input type="checkbox" v-model="evalJudge" /> 启用 Judge</label>
        <textarea v-model="evalDialog" placeholder="可选：填写一段测试对话，每行一轮" />
        <button :disabled="evalBusy" @click="runDevEvaluation">{{ evalBusy ? '评测中…' : '运行开发评测' }}</button>
        <pre v-if="evalReport">{{ formatJson(evalReport) }}</pre>
        <button v-if="evalReport?.id" @click="promoteBaseline">将当前报告设为开发基线</button>
      </section>
    </section>

    <section v-else-if="activeView === 'appointments'" id="main-content" class="page">
      <div class="page-heading">
        <div class="heading-copy"><span class="kicker">Synthetic FHIR</span><h1>模拟预约</h1>
          <p>这里只显示 CareGuide 合成医院数据，不连接中大医院或任何真实医院。</p></div>
        <button @click="loadAppointments">刷新</button>
      </div>
      <div class="simulation-banner">所有医生、号源和预约均为模拟数据，不可用于真实就诊。</div>
      <section class="workspace-card">
        <article v-for="item in appointments" :key="item.id" class="appointment-item">
          <div class="appointment-title">
            <strong>{{ item.department || '科室待确认' }}</strong>
            <span>{{ formatAppointmentStatus(item.status) }}</span>
          </div>
          <p>{{ item.practitioner_name || '医生待确认' }} · {{ formatAppointmentTime(item.start) }}</p>
          <small>预约编号 {{ item.id }}<template v-if="appointmentSlotId(item)"> · 号源 {{ appointmentSlotId(item) }}</template></small>
        </article>
        <p v-if="!appointments.length">当前没有模拟预约。</p>
      </section>
    </section>

    <section v-else-if="activeView === 'parking'" id="main-content" class="page page-parking">
      <div class="page-heading">
        <div class="heading-copy">
          <span class="kicker">Hospital journey</span>
          <h1>医院停车与行程规划</h1>
          <p>用高德地图查找真实院区和周边停车场；车位变化只在独立模拟模式中演示。</p>
        </div>
        <div class="parking-mode-switch" role="group" aria-label="停车数据模式">
          <button :class="{ active: parkingMode === 'real' }" @click="parkingMode = 'real'">真实地图</button>
          <button :class="{ active: parkingMode === 'simulation' }" @click="parkingMode = 'simulation'">模拟重规划</button>
        </div>
      </div>

      <template v-if="parkingMode === 'real'">
        <div class="truth-banner">高德提供地点、地址和普通道路路线。未接入停车运营方，实时车位为未知；无障碍通行尚未核实。</div>
        <div class="parking-layout real-parking-layout">
          <section class="workspace-card parking-controls">
            <div class="card-heading"><div><span class="kicker">Amap POI</span><h2>选择院区</h2></div></div>
            <label>医院名称
              <input v-model="mapSearch.query" @keydown.enter.prevent="searchHospitals" />
            </label>
            <label>城市
              <input v-model="mapSearch.city" @keydown.enter.prevent="searchHospitals" />
            </label>
            <button :disabled="parkingBusy || !mapSearch.query.trim()" @click="searchHospitals">
              {{ parkingBusy ? '正在查询…' : '查询真实院区' }}
            </button>
            <button v-for="hospital in mapHospitals" :key="hospital.hospital_id"
              class="map-result-button" :class="{ active: selectedHospital?.hospital_id === hospital.hospital_id }"
              :data-hospital-id="hospital.hospital_id"
              :disabled="parkingBusy"
              @click="selectHospital(hospital)">
              <strong>{{ hospital.name }}</strong><small>{{ hospital.address || '地址未提供' }}</small>
            </button>
            <small>数据等级：map_poi · 来源：高德地图</small>
          </section>

          <section class="workspace-card parking-result real-map-card">
            <ParkingMap :hospital="selectedHospital" :candidates="mapParking"
              :selected-parking-id="selectedParking?.parking_id || ''" :route="mapRoute"
              @select-parking="selectParking" @map-error="showToast" />
            <div class="parking-candidates real-candidates">
              <article v-for="item in mapParking" :key="item.parking_id"
                :class="{ eligible: selectedParking?.parking_id === item.parking_id }"
                :data-parking-id="item.parking_id"
                role="button" tabindex="0" @click="selectParking(item)" @keydown.enter="selectParking(item)"
                @keydown.space.prevent="selectParking(item)">
                <strong>{{ item.name }}</strong>
                <span>{{ item.distance_to_hospital_m == null ? '距离未知' : `${item.distance_to_hospital_m} 米` }} · {{ parkingTruthLabels(item).availability }}</span>
                <small>{{ parkingTruthLabels(item).accessibility }} · {{ item.parking_type || '停车类型未知' }}</small>
                <small class="source-badge">map_poi · 高德地图 · {{ formatMapObservation(item.observed_at) }}</small>
              </article>
            </div>
            <div v-if="selectedParking" ref="routeSummary" class="route-summary" tabindex="-1">
              <strong>{{ selectedParking.name }}</strong>
              <a v-if="drivingUrl" :href="drivingUrl" target="_blank" rel="noopener noreferrer">用高德地图驾车去这里 ↗</a>
              <a v-if="walkingUrl" :href="walkingUrl" target="_blank" rel="noopener noreferrer">停车后步行到院区 ↗</a>
              <span v-if="mapRoute" role="status">停车场到院区的普通步行路线 {{ mapRoute.distance_m }} 米。该路线不代表轮椅可通行。</span>
              <small>终点{{ selectedHospital?.entrance_location ? '使用地图中的院区入口点' : '使用院区定位点，尚未核验真实门诊入口' }}；实时余位和无障碍通行仍需现场确认。</small>
              <button :disabled="parkingBusy" @click="planSelectedRoute">{{ parkingBusy ? '正在规划步行路线…' : '生成普通步行路线' }}</button>
            </div>
            <div v-if="!mapParking.length && !selectedHospital" class="workspace-empty">先搜索并选择院区，再查看周边真实停车场。</div>
            <div v-else-if="!mapParking.length" class="workspace-empty parking-empty-selected">
              <span>已确认{{ selectedHospital.name }}，高德未返回1公里停车场。</span>
              <button :disabled="parkingBusy" @click="expandSelectedHospitalParking">
                {{ parkingBusy ? '正在扩大搜索…' : '扩大到3公里搜索' }}
              </button>
            </div>
          </section>
        </div>
      </template>

      <template v-else>
      <div class="simulation-banner">停车场、距离、车位与路线全部为虚构测试数据，不可用于实际就医或导航。</div>
      <div class="parking-layout">
        <section class="workspace-card parking-controls">
          <div class="card-heading"><div><span class="kicker">Constraints</span><h2>用户约束</h2></div></div>
          <label>最多步行距离（米）
            <input v-model.number="parkingForm.maxWalkingDistanceM" type="number" min="0" max="5000" />
          </label>
          <label class="checkbox-label"><input v-model="parkingForm.requiresWheelchairAccess" type="checkbox" /> 需要已确认的轮椅通行路线</label>
          <label>模拟变化
            <select v-model="parkingForm.eventLotId">
              <option value="SIM-A">模拟停车场 A</option>
              <option value="SIM-B">模拟停车场 B</option>
              <option value="SIM-C">模拟停车场 C</option>
            </select>
          </label>
          <label>变化后的可用车位
            <input v-model.number="parkingForm.availableSpaces" type="number" min="0" max="100000" />
          </label>
          <button :disabled="parkingBusy" @click="runParkingDemo">{{ parkingBusy ? '正在重规划…' : '运行重规划演示' }}</button>
          <small>默认情节：A 从 3 个模拟空位变为 0，系统由 A 改选 B。</small>
        </section>

        <section class="workspace-card parking-result">
          <div class="card-heading"><div><span class="kicker">Decision trace</span><h2>规划结果</h2></div></div>
          <div v-if="parkingResult" class="replan-timeline">
            <article>
              <span>变化前</span>
              <strong>{{ parkingResult.before.selected_lot_id || '无可行方案' }}</strong>
              <p>{{ parkingResult.before.message }}</p>
            </article>
            <div class="replan-arrow">车位事件 →</div>
            <article>
              <span>变化后</span>
              <strong>{{ parkingResult.after.selected_lot_id || '无可行方案' }}</strong>
              <p>{{ parkingResult.change_reason }}</p>
            </article>
          </div>
          <div v-if="parkingResult" class="parking-candidates">
            <article v-for="item in parkingResult.after.candidates" :key="item.id" :class="{ eligible: item.eligible }">
              <strong>{{ item.name }}</strong>
              <span>{{ item.walking_distance_m }} 米 · {{ item.available_spaces ?? '未知' }} 个模拟空位</span>
              <small>{{ item.eligible ? '满足当前约束' : item.reasons.join('、') }}</small>
            </article>
          </div>
          <div v-else class="workspace-empty">设置约束后运行演示，查看系统如何解释停车方案变化。</div>
        </section>
      </div>
      </template>
    </section>
  </main>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, toRaw, watch } from 'vue'
import {
  backendMeta,
  createInitialSettings,
  reloadSkills,
  requestChat,
  requestHealth,
  requestKnowledgeStats,
  requestMonitor,
  requestSearch,
  requestToolTrace,
  requestSkills,
  requestAction,
  requestAppointments,
  saveSettings,
  uploadAttachment,
  deleteAttachment
} from './lib/backends'
import { requestOperations, uploadKnowledge } from './lib/backends'
import { acceptWorkflow, currentTask, currentAction, answerEvent } from './lib/workflow'
import { applyAnswerEvent } from './lib/sse'
import AnswerBody from './components/AnswerBody.vue'
import RegistrationEntry from './components/RegistrationEntry.vue'
import { hasRegistrationGuide } from './lib/registration-entry.js'
import ParkingMap from './components/ParkingMap.vue'
import { safeSourceUrl } from './lib/markdown'
import { requestIdentity } from './lib/backends'
import { accessToken, setAccessToken } from './lib/auth'
import { hospitalSelectionEvent, mapHandoff } from './lib/chat-parking'
import {
  buildParkingToHospitalRoute,
  buildParkingNavigation,
  parkingTruthLabels,
  requestMapRoute,
  requestParkingReplan,
  searchMapHospitals,
  searchMapParking,
} from './lib/parking'

const settings = reactive(createInitialSettings())
const identity = reactive({ mode: 'unknown', role: 'demo' })
const accessInput = ref(accessToken(backendMeta(settings.backend, settings).baseUrl))
const composerRef = ref(null)

// 输入框随内容自动增高（54~200px），发送后回到初始高度
function autoGrowComposer() {
  const el = composerRef.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(Math.max(el.scrollHeight, 54), 200)}px`
}

function resetComposerHeight() {
  const el = composerRef.value
  if (el) el.style.height = ''
}

// ---------------------------------------------------------------- 病例附件
const ATTACH_EXTENSIONS = ['pdf', 'jpg', 'jpeg', 'png', 'webp']
const MAX_ATTACHMENT_MB = 10
const MAX_ATTACHMENTS = 3
const pendingAttachments = ref([])
const attachInput = ref(null)
const attaching = computed(() => pendingAttachments.value.some((item) => item.status !== 'ready'))

function pickAttachments() {
  attachInput.value?.click()
}

async function onAttachFiles(event) {
  const files = Array.from(event.target.files || [])
  event.target.value = ''
  for (const file of files) {
    if (pendingAttachments.value.length >= MAX_ATTACHMENTS) {
      showToast(`一次最多上传 ${MAX_ATTACHMENTS} 个附件`)
      break
    }
    const ext = (file.name.split('.').pop() || '').toLowerCase()
    if (!ATTACH_EXTENSIONS.includes(ext)) {
      showToast('仅支持 PDF、JPG、PNG、WebP')
      continue
    }
    if (file.size > MAX_ATTACHMENT_MB * 1024 * 1024) {
      showToast(`附件超过大小上限（最大 ${MAX_ATTACHMENT_MB}MB）`)
      continue
    }
    const item = reactive({
      id: '',
      filename: file.name,
      kind: ext === 'pdf' ? 'pdf' : 'image',
      preview: file.type.startsWith('image/') ? URL.createObjectURL(file) : null,
      status: 'uploading',
      chars: 0,
      warning: null
    })
    pendingAttachments.value.push(item)
    try {
      const res = await uploadAttachment(settings.backend, settings, file)
      item.id = res.attachment_id
      item.status = 'ready'
      item.chars = res.text_chars || 0
      item.warning = res.warning || null
    } catch (error) {
      pendingAttachments.value = pendingAttachments.value.filter((entry) => entry !== item)
      if (item.preview) URL.revokeObjectURL(item.preview)
      showToast(error.message || '附件上传失败')
    }
  }
}

function removeAttachment(index) {
  const [item] = pendingAttachments.value.splice(index, 1)
  if (item?.preview) URL.revokeObjectURL(item.preview)
  if (item?.id) deleteAttachment(settings.backend, settings, item.id).catch(() => {})
}

function clearAttachments() {
  for (const item of pendingAttachments.value) {
    if (item.preview) URL.revokeObjectURL(item.preview)
  }
  pendingAttachments.value = []
}

// Enter 发送、Shift+Enter 换行；输入法组词中的 Enter 不触发发送
function onComposerKeydown(event) {
  if (event.key !== 'Enter' || event.shiftKey) return
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (busy.value) {
    showToast('上一条仍在处理中，输入已保留；完成后即可发送，或先停止接收')
    return
  }
  if (draft.value.trim()) sendMessage()
}

async function copyMessage(item) {
  const text = item.answer?.body || item.content || ''
  if (!text) return
  try {
    await navigator.clipboard.writeText(text)
    showToast('已复制回答')
  } catch {
    showToast('复制失败，请手动选择文本')
  }
}

async function connectIdentity() {
  setAccessToken(currentBackend.value.baseUrl, accessInput.value)
  try {
    const value = await requestIdentity(settings.backend, settings)
    if (value.user_id && value.user_id !== settings.userId) {
      clearConversation()
      settings.userId = value.user_id
    }
    Object.assign(identity, value)
    persist()
    await refreshConsole()
  } catch (error) { identity.mode = 'required'; showToast(error.message) }
}
const activeView = ref('chat')
const sidebarCollapsed = ref(false)
const focusMode = ref(false)
const messages = ref([])
const draft = ref('')
const busy = ref(false)
const activeStageMessage = ref('')
const activeWorkflow = ref(null)
const workflowAnswers = reactive({})

function workflowFieldLabel(field) {
  return ({ specification: '药品规格', drug_name: '药品全名', dosage_form: '剂型',
    time_period: '时段',
    practitioner_id: '医生', slot_id: '号源', date: '日期', department: '科室',
    appointment_id: '预约编号', hospital_id: '医院', campus: '院区' })[field] || field
}

function taskProgressLabel(status) {
  return ({ waiting_dependencies: '等待前序任务', ready: '待执行', running: '执行中',
    succeeded: '已完成', failed: '未完成', waiting_input: '待补充或选择',
    waiting_confirmation: '待确认', cancelled: '已取消', expired: '已过期',
    blocked: '依赖受阻', invalidated: '已失效', reconciling: '结果待核对' })[status] || status
}

async function answerTask(workflow, task) {
  if (!currentTask(activeWorkflow.value, workflow, task)) return
  try {
    const values = Object.fromEntries(task.missing_fields.map(field => [field,
      workflowAnswers[`${workflow.id}:${task.id}:${task.revision}:${field}`]]).filter(([, value]) => value?.trim()))
    await sendMessage(answerEvent(workflow, task, values, createMessageId()))
  } catch (error) { toast.value = error.message }
}

async function cancelTask(workflow, task) {
  if (!currentTask(activeWorkflow.value, workflow, task)) return
  await sendMessage({ kind: 'cancel', workflow_id: workflow.id, plan_version: workflow.version,
    task_id: task.id, task_revision: task.revision })
}

async function restoreWorkflow() {
  if (!settings.conversationId) return
  try {
    const query = new URLSearchParams({ user_id: settings.userId, conv_id: settings.conversationId })
    const result = await requestOperations(settings.backend, settings, `/workflows/latest?${query}`)
    if (!result.workflow) { showToast('当前会话没有已保存任务'); return }
    activeWorkflow.value = acceptWorkflow(activeWorkflow.value, result.workflow)
    messages.value.push({ id: createMessageId(), role: 'assistant', content: result.response,
      workflow: result.workflow, actionRequests: result.action_requests, evidence: result.evidence })
  } catch (error) { toast.value = error.message }
}
const healthOk = ref(false)
const healthLabel = ref('未检查')
const statusText = ref('')
const knowledgeCount = ref('-')
const searchQuery = ref('头痛就诊前记录哪些信息')
const searchResults = ref([])
const rewriteSearch = ref(false)
const rerankSearch = ref(false)
const knowledgeSubmissions = ref([])
const handoffs = ref([])
const appointments = ref([])
const parkingBusy = ref(false)
const parkingResult = ref(null)
const parkingMode = ref('real')
const mapSearch = reactive({ query: '泰州市人民医院', city: '泰州' })
const mapHospitals = ref([])
const selectedHospital = ref(null)
const mapParking = ref([])
const selectedParking = ref(null)
const routeSummary = ref(null)
const parkingNavigation = computed(() => buildParkingNavigation(selectedHospital.value, selectedParking.value))
const drivingUrl = computed(() => parkingNavigation.value.drivingUrl)
const walkingUrl = computed(() => parkingNavigation.value.walkingUrl)
const mapRoute = ref(null)
let mapOperationGeneration = 0
let pendingParkingRoute = null
let pendingParkingKey = ''
const parkingForm = reactive({
  maxWalkingDistanceM: 200,
  requiresWheelchairAccess: true,
  eventLotId: 'SIM-A',
  availableSpaces: 0,
})
const reviewNote = ref('')
const evalLimit = ref(12)
const evalJudge = ref(false)
const evalDialog = ref('')
const evalBusy = ref(false)
const evalReport = ref(null)

async function loadOperations() {
  try {
    const results = await Promise.all([
      requestOperations(settings.backend, settings, `/handoffs?user_id=${encodeURIComponent(settings.userId || 'demo-user')}`),
      requestOperations(settings.backend, settings, '/knowledge/submissions')
    ])
    handoffs.value = results[0].records
    knowledgeSubmissions.value = results[1].submissions
  } catch (error) { toast.value = error.message }
}
async function loadAppointments() {
  try {
    const data = await requestAppointments(settings.backend, settings)
    appointments.value = data.appointments || []
  } catch (error) { toast.value = error.message }
}

async function runParkingDemo() {
  parkingBusy.value = true
  try {
    parkingResult.value = await requestParkingReplan(
      (path, body) => requestOperations(settings.backend, settings, path, body),
      parkingForm,
    )
  } catch (error) { showToast(error.message) }
  finally { parkingBusy.value = false }
}

function mapRequester(path, body) {
  return requestOperations(settings.backend, settings, path, body)
}

async function searchHospitals() {
  const generation = ++mapOperationGeneration
  parkingBusy.value = true
  selectedHospital.value = null
  selectedParking.value = null
  mapParking.value = []
  mapRoute.value = null
  try {
    const hospitals = await searchMapHospitals(mapRequester, mapSearch.query.trim(), mapSearch.city.trim())
    if (generation !== mapOperationGeneration) return
    mapHospitals.value = hospitals
    if (!hospitals.length) showToast('未找到院区，请补充城市或具体院区名')
  } catch (error) {
    if (generation === mapOperationGeneration) showToast(error.message)
  } finally {
    if (generation === mapOperationGeneration) parkingBusy.value = false
  }
}

async function selectHospital(hospital) {
  if (parkingBusy.value) return
  selectedHospital.value = hospital
  await loadSelectedHospitalParking(hospital.hospital_id, 1000)
}

async function expandSelectedHospitalParking() {
  if (!selectedHospital.value || parkingBusy.value) return
  await loadSelectedHospitalParking(selectedHospital.value.hospital_id, 3000)
}

async function loadSelectedHospitalParking(hospitalId, radiusM) {
  const generation = ++mapOperationGeneration
  parkingBusy.value = true
  if (selectedHospital.value?.hospital_id === hospitalId) {
    mapParking.value = []
    selectedParking.value = null
    mapRoute.value = null
  }
  try {
    const candidates = await searchMapParking(mapRequester, hospitalId, radiusM)
    if (generation !== mapOperationGeneration || selectedHospital.value?.hospital_id !== hospitalId) return
    mapParking.value = candidates
    selectedParking.value = null
    mapRoute.value = null
    if (!candidates.length) showToast(`高德未返回 ${radiusM / 1000} 公里内的停车场`)
  } catch (error) {
    if (generation === mapOperationGeneration && selectedHospital.value?.hospital_id === hospitalId) showToast(error.message)
  } finally {
    if (generation === mapOperationGeneration) parkingBusy.value = false
  }
}

async function selectChatHospital(selection, hospital) {
  if (busy.value || selection.resolved) return
  try {
    const event = hospitalSelectionEvent(selection, hospital)
    selection.resolved = true
    const sent = await sendMessage(undefined, event, `选择院区：${hospital.name}`)
    if (!sent) selection.resolved = false
  } catch (error) {
    selection.resolved = false
    showToast(error.message)
  }
}

async function openChatParkingMap(value, parkingId) {
  try {
    const handoff = mapHandoff(toRaw(value))
    ++mapOperationGeneration
    parkingBusy.value = false
    parkingMode.value = handoff.mode
    selectedHospital.value = handoff.hospital
    mapHospitals.value = [handoff.hospital]
    mapParking.value = handoff.candidates
    selectedParking.value = null
    mapRoute.value = null
    activeView.value = 'parking'
    if (parkingId) {
      const routePromise = selectParking(handoff.candidates.find(candidate => candidate.parking_id === parkingId))
      await nextTick()
      routeSummary.value?.focus()
      await routePromise
    }
  } catch (error) {
    showToast(error.message)
  }
}

function mapParkingDistance(candidate) {
  const distance = candidate.distance_to_hospital_m ?? candidate.distance_m
  return distance == null ? '距离未知' : `${distance} 米`
}

async function selectParking(parking) {
  const key = `${selectedHospital.value?.hospital_id || ''}:${parking?.parking_id || ''}`
  if (parkingBusy.value && pendingParkingRoute && pendingParkingKey === key) return pendingParkingRoute
  ++mapOperationGeneration
  parkingBusy.value = false
  selectedParking.value = parking
  mapRoute.value = null
  if (parking && selectedHospital.value) await planSelectedRoute()
}

function formatMapObservation(value) {
  if (!value) return '查询时间未知'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return '查询时间未知'
  return `查询于 ${new Intl.DateTimeFormat('zh-CN', {
    month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date)}`
}

async function planSelectedRoute() {
  if (!selectedHospital.value || !selectedParking.value) return
  const key = `${selectedHospital.value.hospital_id}:${selectedParking.value.parking_id}`
  if (parkingBusy.value && pendingParkingRoute && pendingParkingKey === key) return pendingParkingRoute
  const routePromise = fetchSelectedRoute()
  pendingParkingKey = key
  pendingParkingRoute = routePromise
  try { await routePromise } finally {
    if (pendingParkingRoute === routePromise) {
      pendingParkingRoute = null
      pendingParkingKey = ''
    }
  }
}

async function fetchSelectedRoute() {
  const generation = ++mapOperationGeneration
  const hospitalId = selectedHospital.value.hospital_id
  const parkingId = selectedParking.value.parking_id
  parkingBusy.value = true
  try {
    const route = await requestMapRoute(
      mapRequester,
      buildParkingToHospitalRoute(selectedHospital.value, selectedParking.value),
    )
    if (generation !== mapOperationGeneration
        || selectedHospital.value?.hospital_id !== hospitalId
        || selectedParking.value?.parking_id !== parkingId) return
    mapRoute.value = route
  } catch (error) {
    if (generation === mapOperationGeneration
        && selectedHospital.value?.hospital_id === hospitalId
        && selectedParking.value?.parking_id === parkingId) showToast(error.message)
  } finally {
    if (generation === mapOperationGeneration) parkingBusy.value = false
  }
}

async function confirmPendingAction(action) {
  try {
    const result = await requestAction(settings.backend, settings, action.id, 'confirm')
    action.status = result.status
    action.result = result.result
    if (result.workflow) activeWorkflow.value = acceptWorkflow(activeWorkflow.value, result.workflow)
    showToast(result.status === 'completed' ? '模拟操作已完成' : `操作状态：${result.status}`)
    await loadAppointments()
  } catch (error) { toast.value = error.message }
}

async function rejectPendingAction(action) {
  try {
    const result = await requestAction(settings.backend, settings, action.id, 'reject')
    action.status = result.status
    if (result.workflow) activeWorkflow.value = acceptWorkflow(activeWorkflow.value, result.workflow)
    showToast('已拒绝模拟操作')
  } catch (error) { toast.value = error.message }
}

function actionLabel(type) {
  return ({ appointment_create: '创建模拟预约', appointment_reschedule: '改期模拟预约',
    appointment_cancel: '取消模拟预约' })[type] || type
}
function formatAppointmentStatus(status) {
  return ({ booked: '已预约', cancelled: '已取消', pending: '待处理', proposed: '待确认' })[status] || status || '未知状态'
}
function formatAppointmentTime(value) {
  if (!value) return '时间待确认'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return new Intl.DateTimeFormat('zh-CN', {
    year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false
  }).format(date)
}
function appointmentSlotId(item) {
  return item.slot_id || item.slot_ids?.[0] || ''
}
async function updateHandoff(item, status) {
  try {
    await requestOperations(settings.backend, settings, `/handoffs/${item.id}/status`, { user_id: settings.userId || 'demo-user', status })
    await loadOperations()
  } catch (error) { toast.value = error.message }
}
async function importBundle(event) {
  try {
    const file = event.target.files[0]
    if (file) await uploadKnowledge(settings.backend, settings, file)
    await loadOperations()
  } catch (error) { toast.value = error.message }
}
async function reviewBundle(item, approve) {
  try {
    await requestOperations(settings.backend, settings, `/knowledge/${item.id}/review`, {
      reviewer: settings.userId || 'local-developer', approve, note: reviewNote.value })
    await loadOperations()
  } catch (error) { toast.value = error.message }
}
async function publishBundle(item) {
  try {
    await requestOperations(settings.backend, settings, `/knowledge/${item.id}/publish`, {})
    await loadOperations(); await loadStats()
  } catch (error) { toast.value = error.message }
}
async function runDevEvaluation() {
  evalBusy.value = true
  try {
    evalReport.value = await requestOperations(settings.backend, settings, '/eval/run', {
      limit: evalLimit.value, judge: evalJudge.value,
      dialogs: evalDialog.value.trim() ? [evalDialog.value.trim().split('\n')] : [] })
  } catch (error) { toast.value = error.message }
  finally { evalBusy.value = false }
}
async function promoteBaseline() {
  try {
    await requestOperations(settings.backend, settings, `/eval/baseline/${evalReport.value.id}`, {})
    toast.value = '开发基线已更新'
  } catch (error) { toast.value = error.message }
}
const messageList = ref(null)
const followOutput = ref(true)
function trackScroll() {
  const node = messageList.value
  if (node) followOutput.value = node.scrollHeight - node.scrollTop - node.clientHeight < 80
}
function phaseLabel(phase) {
  return ({ memory_read: '读取上下文', understanding: '理解请求', intent_candidates: '检索意图线索',
    planning: '生成计划', model: '模型调用', tool: '工具调用', answering: '生成回答', memory_write: '保存会话' })[phase] || phase
}
async function followStream() {
  await nextTick()
  if (followOutput.value && messageList.value) messageList.value.scrollTop = messageList.value.scrollHeight
}
const sidebarRef = ref(null)
const monitorData = ref(emptyMonitorData())
const skillsData = ref({ count: 0, skills: [], errors: [] })
const lastResponse = ref(null)
const lastTrace = ref(null)
const toast = ref('')
let toastTimer
let messageSequence = 0
let chatAbortController

const currentBackend = computed(() => backendMeta(settings.backend, settings))
const docsUrl = computed(() => `${currentBackend.value.baseUrl}/docs`)
const userInitial = computed(() => (settings.userId || 'U').slice(0, 1).toUpperCase())
const activeAlerts = computed(() => monitorData.value.activeAlerts)
const agentCount = computed(() => Object.keys(monitorData.value.agentStats).length)
const totalRequests = computed(() => Object.values(monitorData.value.agentStats).reduce((sum, item) => sum + Number(item.total || 0), 0))

watch(() => settings.conversationId, persist)
// 半全屏专注模式：隐藏顶栏/标题/侧栏，Esc 退出；离开对话页自动退出
function onFocusModeKeydown(event) {
  if (event.key === 'Escape' && focusMode.value) focusMode.value = false
}
watch(activeView, (view) => {
  if (view !== 'chat') focusMode.value = false
})

onMounted(() => {
  window.addEventListener('keydown', onFocusModeKeydown)
  void requestIdentity(settings.backend, settings).then(value => {
    Object.assign(identity, value)
    if (value.user_id && value.user_id !== settings.userId) {
      clearConversation(); settings.userId = value.user_id; persist()
    }
  }).catch(() => { identity.mode = 'required' })
  refreshConsole()
})

onBeforeUnmount(() => {
  chatAbortController?.abort()
  window.removeEventListener('keydown', onFocusModeKeydown)
})

function persist() { saveSettings(settings) }

function emptyMonitorData() {
  return { agentStats: {}, toolStats: {}, activeAlerts: [], suggestions: [] }
}

async function refreshConsole() {
  await Promise.allSettled([checkHealth(), loadStats(), loadMonitor(), loadSkills()])
}

async function checkHealth() {
  try {
    const data = await requestHealth(settings.backend, settings)
    healthOk.value = data.status === 'ok'
    healthLabel.value = data.status || 'ok'
    statusText.value = JSON.stringify(data, null, 2)
  } catch (error) {
    healthOk.value = false
    healthLabel.value = '不可用'
    statusText.value = error.message

  }
}

async function loadStats() {
  try {
    const data = await requestKnowledgeStats(settings.backend, settings)
    knowledgeCount.value = data.total_chunks ?? data.totalChunks ?? '-'
  } catch {
    knowledgeCount.value = '-'
  }
}

async function loadMonitor() {
  try {
    monitorData.value = await requestMonitor(settings.backend, settings)
  } catch {
    monitorData.value = emptyMonitorData()
  }
}

async function loadSkills() {
  try {
    skillsData.value = await requestSkills(settings.backend, settings)
  } catch {
    skillsData.value = { count: 0, skills: [], errors: [] }
  }
}

async function reloadSkillSet() {
  busy.value = true
  try {
    skillsData.value = await reloadSkills(settings.backend, settings)
    showToast('Skills 已重新加载')
  } catch (error) {
    statusText.value = error.message
    showToast('Skills 加载失败')
  } finally { busy.value = false }
}

async function sendMessage(workflowEvent, mapEvent, displayContent) {
  if (!['answer', 'run', 'change', 'cancel'].includes(workflowEvent?.kind)) workflowEvent = undefined
  if (mapEvent?.kind !== 'map_hospital_select') mapEvent = undefined
  const content = displayContent || (workflowEvent?.kind === 'cancel' ? '取消当前任务' : workflowEvent ? Object.entries(workflowEvent.values || {}).map(([field, value]) =>
    `${workflowFieldLabel(field)}：${value}`).join('，') || '继续任务' : draft.value.trim())
  if (busy.value) {
    showToast('上一条仍在处理中，输入已保留；完成后即可发送，或先停止接收')
    return false
  }
  if (!content) return false
  if (attaching.value) {
    showToast('附件仍在识别中，请稍候再发送')
    return false
  }
  const attachmentIds = pendingAttachments.value
    .filter((item) => item.status === 'ready' && item.id)
    .map((item) => item.id)
  const attachmentMeta = pendingAttachments.value
    .filter((item) => item.status === 'ready' && item.id)
    .map((item) => ({ id: item.id, filename: item.filename, kind: item.kind }))
  const startsNewParkingQuery = /停车场|停车|车停|开车去/.test(content) && /医院|院区|就医地点/.test(content)
  if (!workflowEvent && !mapEvent && !startsNewParkingQuery && activeWorkflow.value && /改成|改为|改查|换成|换号源|更换|取消|不用|另外|增加|再加|不查/.test(content)) {
    workflowEvent = { kind: 'change', workflow_id: activeWorkflow.value.id,
      plan_version: activeWorkflow.value.version }
  }
  messages.value.push({ id: createMessageId(), role: 'user', content, attachments: attachmentMeta })
  clearAttachments()
  followOutput.value = true
  draft.value = ''
  busy.value = true
  activeStageMessage.value = ''
  chatAbortController = new AbortController()
  const assistantId = createMessageId()
  messages.value.push({ id: assistantId, role: 'assistant', content: '',
    meta: '实时处理', progress: { message: '正在连接…', stages: [] } })
  // 用户消息与加载面板入 DOM 后立即滚到底部，不等首个 delta。
  nextTick(() => {
    resetComposerHeight()
    if (followOutput.value) messageList.value?.scrollTo({ top: messageList.value.scrollHeight })
  })
  const assistant = () => messages.value.find(item => item.id === assistantId)
  const requestSettings = { ...settings }
  let streamConversation = settings.conversationId
  const stillCurrent = () => settings.userId === requestSettings.userId &&
    settings.endpoint === requestSettings.endpoint && settings.backend === requestSettings.backend &&
    settings.conversationId === streamConversation
  try {
    const response = await requestChat(settings.backend, settings, content, chatAbortController.signal, workflowEvent, ({ event, data }) => {
      if (!stillCurrent() || !assistant()) return
      if (event === 'session' && !settings.conversationId) {
        settings.conversationId = data.conversation_id
        streamConversation = data.conversation_id
        persist()
      }
      if (event === 'delta' || event === 'answer_reset') {
        applyAnswerEvent(assistant(), event, data)
        assistant().meta = event === 'delta' ? '正在生成，尚未完成' : '正在展示查询结果'
        void followStream()
      }
      if (event === 'stage') {
        const stages = [...(assistant().progress?.stages || [])]
        const stageId = data.stage ?? ''
        const known = stages.findIndex((item) => (item.stage ?? '') === stageId)
        if (known >= 0) stages.splice(known, 1)
        stages.push({ stage: stageId, message: data.message })
        assistant().progress = { ...assistant().progress, message: data.message, stages }
        activeStageMessage.value = data.message
        void followStream()
      }
      if (event === 'workflow') {
        const previous = assistant().progress?.workflow
        const incoming = acceptWorkflow(previous, data.workflow)
        if (incoming === data.workflow) assistant().progress = { ...assistant().progress,
          message: data.stage === 'plan_ready' ? '计划已校验，准备执行' : '任务进度', workflow: incoming }
      }
    }, mapEvent, attachmentIds)
    const settled = assistant()
    if (!settled) return false
    if (!stillCurrent()) {
      settled.progress = null
      return false
    }
    if (response.conversationId && !settings.conversationId) {
      settings.conversationId = response.conversationId
      persist()
    }
    lastResponse.value = response
    activeWorkflow.value = acceptWorkflow(activeWorkflow.value, response.workflow)
    lastTrace.value = null
    const meta = [response.intent, response.primaryAgent || response.agentType, response.knowledgeUsed ? 'RAG' : '', response.escalated ? '转人工' : ''].filter(Boolean).join(' · ')
    Object.assign(settled, { content: response.response, answer: response.answer, timings: response.timings, meta, progress: null,
      trace: null, simulation: response.simulation,
      actionRequests: response.actionRequests, evidence: response.evidence, workflow: response.workflow,
      mapSelection: response.mapSelection, mapParking: response.mapParking })
    // Diagnostics must not delay displaying the terminal result or unlocking
    // its answer/confirmation controls.
    void loadToolTrace(response.requestId).then(trace => {
      if (!stillCurrent() || !assistant()) return
      assistant().trace = trace?.trace || null
      if (lastResponse.value?.requestId === response.requestId) lastTrace.value = trace
    })
    void loadMonitor()
    return true
  } catch (error) {
    const failed = assistant()
    if (failed) {
      if (stillCurrent()) Object.assign(failed, {
        content: error.message, meta: '接收已结束', progress: null, answerId: null, answerOffset: 0 })
      else failed.progress = null
    }
    return false
  } finally {
    chatAbortController = null
    busy.value = false
    activeStageMessage.value = ''
    await nextTick()
    if (followOutput.value && messageList.value) {
      messageList.value.scrollTop = messageList.value.scrollHeight
    }
  }
}

function cancelRequest() {
  chatAbortController?.abort()
}

function usePrompt(prompt) { draft.value = prompt }

function clearConversation() {
  if (busy.value) { showToast('请先停止接收，再清空会话'); return }
  activeWorkflow.value = null
  messages.value = []
  lastResponse.value = null
  lastTrace.value = null
  settings.conversationId = ''
  persist()
}

async function searchKnowledge() {
  busy.value = true
  try {
    const data = await requestSearch(settings.backend, settings, searchQuery.value, 5, rewriteSearch.value, rerankSearch.value)
    searchResults.value = data.results || []
    showToast(`检索完成，返回 ${searchResults.value.length} 条结果`)
  } catch (error) {
    statusText.value = error.message
    showToast('检索失败，请检查连接')
  } finally { busy.value = false }
}

async function loadToolTrace(requestId) {
  try {
    return await requestToolTrace(settings.backend, settings, requestId)
  } catch {
    return null
  }
}

function formatPercent(value) {
  const number = Number(value || 0)
  return `${(number <= 1 ? number * 100 : number).toFixed(1)}%`
}

function retrievalModeLabel(retrieval) {
  if (retrieval.degradedReason || retrieval.mode === 'bm25_degraded') return 'BM25降级'
  if (retrieval.mode === 'hybrid' && retrieval.reranked) return '混合检索'
  if (retrieval.mode === 'hybrid') return 'Rerank不可用'
  if (retrieval.mode === 'dense') return '向量检索'
  if (retrieval.mode === 'bm25') return 'BM25检索'
  return '未使用检索'
}

function safetyLabel(value) {
  return ({ emergency: '建议立即急诊', needs_clarification: '需要补充信息',
    non_emergency_information: '未发现已询问的危险信号' })[value] || value
}

function formatJson(value) {
  try {
    return JSON.stringify(value ?? {}, null, 2)
  } catch {
    return String(value ?? '')
  }
}

function createMessageId() {
  messageSequence += 1
  return `message-${Date.now()}-${messageSequence}`
}

function showToast(message) {
  toast.value = message
  clearTimeout(toastTimer)
  toastTimer = setTimeout(() => { toast.value = '' }, 2600)
}
</script>
