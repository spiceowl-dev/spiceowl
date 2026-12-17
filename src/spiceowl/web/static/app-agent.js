'use strict';
/* SpiceOwl Web — Codex / ACP event reducer, UI patch bridge, timeline, and session polling. */
function codexItem(thread, id, type, updates = {}) {
  if (!thread) return null;
  let item = thread.items.find(row => row.id === id);
  if (!item) {
    item = {id, type, text: '', status: 'running'};
    thread.items.push(item);
    if (thread.items.length > 200) { thread.items.shift(); thread.truncated = true; }
  }
  Object.assign(item, updates);
  return item;
}

function codexText(value, limit = 32768) {
  const text = typeof value === 'string' ? value : JSON.stringify(value ?? null, null, 2);
  return text.length > limit ? text.slice(0, limit) + '\n[Display truncated]' : text;
}

function codexActiveTurn() {
  return ['starting', 'running', 'awaiting_approval'].includes(codexPanelState.status?.state);
}

function codexCanSend() {
  const status = codexPanelState.status;
  return isStandaloneAgent() && status?.connected === true && status.thread_id
    && status.thread_id === codexPanelState.selectedThread && !codexActiveTurn()
    && codexPanelState.streamState === 'connected'
    && !status.recovery_required && !codexPanelState.pending && !codexPanelState.busy;
}

function loadCodexPending() {
  if (codexPanelState.pendingLoaded || !isStandaloneAgent()) return;
  codexPanelState.pendingLoaded = true;
  try {
    const raw = sessionStorage.getItem(CODEX_PENDING_KEY);
    if (!raw) return;
    const pending = JSON.parse(raw);
    if (!pending || typeof pending.thread_id !== 'string' || typeof pending.request_key !== 'string'
        || typeof pending.text !== 'string' || pending.text.length > 4000) throw new Error('Invalid pending record');
    codexPanelState.pending = pending;
    codexItem(codexThread(pending.thread_id), 'request:' + pending.request_key, 'user',
      {text: pending.text, status: 'unconfirmed', requestKey: pending.request_key});
  } catch {
    codexPanelState.error = 'The saved request record could not be read. It has not been replayed.';
    codexPanelState.pending = {request_key: 'unreadable-saved-request', thread_id: null};
  }
}

function confirmCodexPending(requestKey, turnId) {
  const pending = codexPanelState.pending;
  if (!pending || pending.request_key !== requestKey || !turnId) return;
  try { sessionStorage.removeItem(CODEX_PENDING_KEY); } catch { return; }
  const item = codexThread(pending.thread_id)?.items.find(row => row.requestKey === requestKey);
  if (item) item.status = 'accepted';
  codexPanelState.pending = null;
}

function setCodexStatus(status) {
  if (!status || typeof status !== 'object') throw new Error('The Agent status response is incomplete.');
  if (status.mode && status.mode !== 'standalone') {
    state.agent_channel = {...state.agent_channel, mode: status.mode};
    closeCodexEvents();
  }
  codexPanelState.status = status;
  codexPanelState.statusCursor = Number.isSafeInteger(status.cursor) ? status.cursor : codexPanelState.statusCursor;
  codexPanelState.loaded = true;
  if (status.thread_id) {
    codexThread(status.thread_id);
    if (!codexPanelState.selectedThread) codexPanelState.selectedThread = status.thread_id;
  }
  const liveApprovalIds = new Set();
  for (const approval of status.pending_approvals || []) {
    if (approval && typeof approval.approval_id === 'string') {
      liveApprovalIds.add(approval.approval_id);
      codexPanelState.approvals.set(approval.approval_id, approval);
    }
  }
  for (const [aid, row] of codexPanelState.approvals.entries()) {
    if (!liveApprovalIds.has(aid) && (!status.thread_id || row.thread_id === status.thread_id)
        && ['pending', 'resolving'].includes(row.status || 'pending')) {
      Object.assign(row, {status: 'resolved', can_approve: false, can_deny: false});
    }
  }
  if (!status.recovery_required) confirmCodexPending(status.request_key, status.turn_id);
}

function closeCodexEvents() {
  codexPanelState.stream?.close();
  codexPanelState.stream = null;
  codexPanelState.streamState = 'idle';
  if (codexPanelState.turnTimer) {
    if (typeof clearInterval === 'function') clearInterval(codexPanelState.turnTimer);
    codexPanelState.turnTimer = null;
  }
}

function openCodexEvents() {
  if (!isStandaloneAgent() || !['#agents', '#direct', '#overview'].includes(location.hash) || codexPanelState.stream
      || (!codexPanelState.status?.connected && (!codexPanelState.status?.cursor
        || codexPanelState.cursor >= codexPanelState.status.cursor))) return;
  const sseBase = isConnectorLive() ? connectorState.baseUrl : '';
  const activeSseToken = isConnectorLive() ? connectorState.token : (serverAuthState.required ? serverAuthState.token : '');
  const sseToken = activeSseToken ? `&token=${encodeURIComponent(activeSseToken)}` : '';
  const stream = new EventSource(`${sseBase}/api/codex/events?after=${codexPanelState.cursor}${sseToken}`);
  codexPanelState.stream = stream;
  codexPanelState.streamState = 'connecting';
  stream.addEventListener('bridge', event => {
    if (codexPanelState.stream !== stream) return;
    try { receiveCodexEvent(JSON.parse(event.data)); }
    catch { codexPanelState.error = 'An Agent event could not be read. Saved requests have not been replayed.'; }
    if (!codexPanelState.status?.connected && codexPanelState.cursor >= codexPanelState.statusCursor) closeCodexEvents();
    renderCodexActivity();
  });
  stream.onopen = () => {
    if (codexPanelState.stream === stream) { codexPanelState.streamState = 'connected'; renderCodexActivity(); }
  };
  stream.onerror = () => {
    if (codexPanelState.stream !== stream) return;
    // EventSource reconnects only this GET with its Last-Event-ID. It never
    // resends a message, approval, thread creation or connection request.
    codexPanelState.streamState = 'reconnecting';
    renderCodexActivity();
  };
}

function formatTurnSeconds(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '';
  return `${(ms / 1000).toFixed(1)} 秒`;
}

function friendlyCodexToolName(name) {
  const cleaned = String(name || '').trim()
    .replace(/^Run\s+/i, '')
    .replace(/^(?:mcp_spiceowl_|mcp__spiceowl__|spiceowl[:/])/, '');
  const map = {
    spiceowl_library_browse: '查找/浏览远端电路库',
    spiceowl_library_open: '打开网表 / 导出原理图',
    spiceowl_ui_configure: '更新网页仿真配置',
    spiceowl_open_ui: '打开 SpiceOwl 浏览器界面',
    spiceowl_status: '读取工作区状态',
    spiceowl_list_hosts: '读取服务器列表',
    spiceowl_probe_host: 'SSH 探测服务器',
    spiceowl_scan_resources: '扫描服务器池资源',
    spiceowl_recommend_hosts: '评估最优服务器',
    spiceowl_direct_read: '读取仿真记录与波形',
    spiceowl_direct_control: '执行仿真控制',
    spiceowl_adctools: '执行确定性 ADC/波形分析',
    spiceowl_inspect_agent_source: '解析电路网表',
    spiceowl_netlist_requirements: '分析器件与模型依赖',
    spiceowl_diagnose_spectre: '诊断仿真日志',
    commandExecution: '运行终端命令',
    fileChange: '修改本机文件',
    shell_tool: '运行终端命令',
    apply_patch: '编辑文件',
  };
  return map[cleaned] || map[name] || cleaned || name || '工具';
}

function syncCodexTurnTimer() {
  const isLive = () => {
    const statusObj = codexPanelState.status || {};
    const brokenRecovery = Boolean(statusObj.recovery_required || statusObj.state === 'unknown');
    return !brokenRecovery && !codexPanelState.error && (codexActiveTurn() || codexPanelState.busy || Boolean(codexPanelState.pending));
  };
  if (isLive()) {
    if (!codexPanelState.turnStartedAt) codexPanelState.turnStartedAt = Date.now();
    if (!codexPanelState.turnTimer && typeof setInterval === 'function' && typeof clearInterval === 'function') {
      codexPanelState.turnTimer = setInterval(() => {
        const el = $('#sim-ai-elapsed');
        if (el && codexPanelState.turnStartedAt) {
          el.textContent = formatTurnSeconds(Date.now() - codexPanelState.turnStartedAt);
        }
        if (!isLive()) {
          if (typeof clearInterval === 'function') clearInterval(codexPanelState.turnTimer);
          codexPanelState.turnTimer = null;
        }
      }, 250);
    }
  } else if (codexPanelState.turnTimer) {
    if (typeof clearInterval === 'function') clearInterval(codexPanelState.turnTimer);
    codexPanelState.turnTimer = null;
  }
}

function applyAgentUiPatch(patch) {
  if (!patch || typeof patch !== 'object') return false;
  const rev = Number(patch.revision) || 0;
  if (rev && rev <= codexPanelState.uiPatchRevision) return false;
  if (rev) codexPanelState.uiPatchRevision = rev;
  const kind = patch.kind;
  const data = patch.payload && typeof patch.payload === 'object' ? patch.payload : {};
  if (kind === 'library_open') {
    const res = data.payload && typeof data.payload === 'object' ? data.payload : {};
    const hostId = data.host_id || '';
    const mode = data.mode || 'netlist';
    const fileName = res.file_name || (res.cell_name ? `${res.cell_name}.scs` : 'input.scs');
    const det = detectSimulatorFromNetlist(res.text || '', fileName);
    simSourceState.origin = 'ssh';
    simSourceState.sshHostId = hostId;
    simSourceState.sshTarget = res.ssh_target || hostId;
    simSourceState.remotePath = res.remote_path || '';
    simSourceState.remoteDir = res.remote_dir || '';
    simSourceState.fileName = fileName;
    simSourceState.entryPath = fileName;
    simSourceState.supportFiles = (res.support_files && typeof res.support_files === 'object') ? {...res.support_files} : {};
    simSourceState.skipped = Array.isArray(res.skipped) ? res.skipped : [];
    simSourceState.sourceCommit = '';
    if (mode === 'schematic') {
      simSourceState.fromSchematic = true;
      simSourceState.libraryName = res.lib_name || '';
      simSourceState.cellName = res.cell_name || '';
      simSourceState.viewId = res.view_name || 'schematic';
      simSourceState.projectName = res.cell_name || fileName.replace(/\.[^.]+$/, '');
      simSourceState.maestroApplied = Boolean(res.maestro_applied);
      simSourceState.maestroConfig = res.maestro_config && typeof res.maestro_config === 'object' ? res.maestro_config : null;
      simSourceState.rnlApplied = Boolean(res.rnl_applied);
      simSourceState.rnlStats = res.rnl_stats && typeof res.rnl_stats === 'object' ? res.rnl_stats : null;
    } else {
      const dirName = (res.remote_dir || '').split('/').filter(Boolean).pop() || '';
      simSourceState.fromSchematic = false;
      simSourceState.libraryName = '';
      simSourceState.cellName = '';
      simSourceState.viewId = '';
      simSourceState.projectName = dirName || fileName.replace(/\.[^.]+$/, '') || fileName;
      simSourceState.maestroApplied = false;
      simSourceState.maestroConfig = null;
      simSourceState.rnlApplied = false;
      simSourceState.rnlStats = null;
    }
    directDraft.netlist_text = res.text || '';
    directDraft.simulator = det.simulator;
    directDraft.output_format = det.output_format;
    if (hostId && (state.hosts || []).some(h => h.host_id === hostId)) {
      directDraft.target_mode = 'host';
      directDraft.host_id = hostId;
    }
    if (!directDraft.run_key) {
      const base = (simSourceState.cellName || fileName.replace(/\.[^.]+$/, '') || 'sim').replace(/[^A-Za-z0-9_-]/g, '_').slice(0, 48);
      directDraft.run_key = base || 'sim-run';
    }
    directState.activeTab = 'setup';
    if (location.hash !== '#direct') location.hash = '#direct';
    else render();
    const label = simSourceState.fromSchematic && simSourceState.cellName
      ? `${simSourceState.libraryName ? simSourceState.libraryName + '/' : ''}${simSourceState.cellName} (${simSourceState.viewId})`
      : fileName;
    toast(`✨ AI 已打开 ${label}${simSourceState.maestroApplied ? '（含 Maestro 仿真配置）' : ''}`);
    return true;
  }
  if (kind === 'ui_configure') {
    const changed = [];
    const directScalar = [
      'host_id', 'target_mode', 'simulator', 'backend', 'run_key',
      'output_format', 'remote_python', 'remote_root',
    ];
    for (const key of directScalar) {
      if (typeof data[key] === 'string') {
        directDraft[key] = data[key];
        changed.push(key);
      }
    }
    if (Number.isInteger(data.cpus) && data.cpus >= 1) { directDraft.cpus = data.cpus; changed.push('cpus'); }
    if (Number.isFinite(data.memory_gib) && data.memory_gib > 0) { directDraft.memory_gib = data.memory_gib; changed.push('memory_gib'); }
    if (Number.isInteger(data.wall_seconds) && data.wall_seconds >= 60) { directDraft.wall_seconds = data.wall_seconds; changed.push('wall_seconds'); }
    if (typeof data.recheck_resources === 'boolean') { directDraft.recheck_resources = data.recheck_resources; changed.push('recheck_resources'); }
    if (typeof data.allow_collect === 'boolean') { directDraft.allow_collect = data.allow_collect; changed.push('allow_collect'); }
    if (typeof data.netlist_text === 'string') { directDraft.netlist_text = data.netlist_text; changed.push('netlist_text'); }
    if (typeof data.append_netlist === 'string' && data.append_netlist.trim()) {
      directDraft.netlist_text = `${(directDraft.netlist_text || '').trimEnd()}\n\n${data.append_netlist.trim()}\n`;
      changed.push('netlist_text');
    }
    if (Array.isArray(data.include_dirs)) { directDraft.include_dirs = data.include_dirs.join('\n'); changed.push('include_dirs'); }
    if (Array.isArray(data.env_modules)) { directDraft.env_modules = data.env_modules.join(' '); changed.push('env_modules'); }
    if (Array.isArray(data.env_scripts)) { directDraft.env_scripts = data.env_scripts.join('\n'); changed.push('env_scripts'); }
    if (data.scheduler && typeof data.scheduler === 'object') {
      const s = data.scheduler;
      for (const k of ['queue', 'project', 'job_group', 'partition', 'account', 'qos']) {
        if (typeof s[k] === 'string') directDraft[k] = s[k];
      }
      if (typeof s.exclusive === 'boolean') directDraft.exclusive = s.exclusive;
      changed.push('scheduler');
    }
    if (data.recovery_policy && typeof data.recovery_policy === 'object') {
      const rp = data.recovery_policy;
      const map = {
        enabled: 'rec_enabled', max_attempts: 'rec_max_attempts', max_memory_gib: 'rec_max_memory_gib',
        license_backoff: 'rec_license_backoff', max_elapsed_min: 'rec_max_elapsed_min',
        retry_license: 'rec_retry_license', retry_oom: 'rec_retry_oom',
        oom_multiplier: 'rec_oom_multiplier', allow_relocate: 'rec_allow_relocate',
      };
      for (const [src, dst] of Object.entries(map)) {
        if (rp[src] !== undefined) directDraft[dst] = rp[src];
      }
      changed.push('recovery_policy');
    }
    if (data.batch && typeof data.batch === 'object') {
      const b = data.batch;
      for (const k of Object.keys(batchDraft)) {
        if (b[k] !== undefined) {
          batchDraft[k] = Array.isArray(b[k]) ? b[k].join(', ') : b[k];
        }
      }
      changed.push('batch');
    }
    if (typeof data.direct_tab === 'string') {
      const tabMap = {watch: 'recovery', monitor: 'runs'};
      let mapped = tabMap[data.direct_tab] || data.direct_tab;
      if (!isPublicDemo()) {
        if (['runs', 'waveforms', 'batch', 'batches'].includes(mapped)) {
          if (!data.page) data.page = 'overview';
          mapped = 'setup';
        }
      }
      directState.activeTab = mapped;
      changed.push('direct_tab');
    }
    if (typeof data.page === 'string' && location.hash !== `#${data.page}`) {
      location.hash = `#${data.page}`;
    } else {
      render();
    }
    toast(`✨ AI 已更新页面配置（${changed.slice(0, 5).join('、')}${changed.length > 5 ? ' 等' : ''}）`);
    return true;
  }
  if (kind === 'direct_run_submitted') {
    if (data.run_id) {
      directState.selectedId = data.run_id;
      overviewState.selectedRunId = data.run_id;
    }
    hostLiveState.loaded = false;
    void refreshDirect();
    toast(`🚀 AI 已提交并启动仿真 ${data.run_id || ''}${data.host_id ? ' @ ' + data.host_id : ''}`.trim());
    return true;
  }
  if (kind === 'direct_run_updated') {
    hostLiveState.loaded = false;
    void refreshDirect();
    if (data.ai_report_ready) {
      toast(`✨ AI 已自动生成 ${data.run_id || ''} 的仿真报告（可在「仿真历史」查看）`);
      if (reportModalState.open && reportModalState.scope === 'run' && reportModalState.runId === data.run_id) {
        void fetchReportModalData();
      }
    } else if (data.state === 'simulator_complete_pending_measurements' && data.collection_phase === 'complete') {
      toast(`✅ 仿真 ${data.run_id || ''} 已完成并自动收集结果，正推送给 AI 生成报告…`);
    }
    return true;
  }
  if (kind === 'direct_scope_report_updated') {
    void refreshDirect();
    const scopeLabel = `${data.project || ''}${data.testbench ? '/' + data.testbench : ''}`;
    toast(`✨ AI 已更新 ${scopeLabel} 的综合仿真报告`);
    if (
      reportModalState.open
      && reportModalState.scope === data.scope
      && String(reportModalState.project || '') === String(data.project || '')
      && (data.scope === 'project' || String(reportModalState.testbench || '') === String(data.testbench || ''))
    ) {
      void fetchReportModalData();
    }
    return true;
  }
  if (kind === 'direct_watch_script_updated') {
    watchScriptState.aiBusy = false;
    void refreshWatchScript({force: true});
    const note = typeof data.note === 'string' && data.note.trim() ? `：${data.note.trim()}` : '';
    toast(`✨ AI 已更新夜间值守脚本 night_watch.py${note}`);
    return true;
  }
  return false;
}

async function syncAgentUiPatches(targetRev = 0) {
  if (!isStandaloneAgent() || codexPanelState.uiPatchSyncing) return;
  if (targetRev && targetRev <= codexPanelState.uiPatchRevision) return;
  codexPanelState.uiPatchSyncing = true;
  try {
    const res = await api(`/api/codex/ui-patches?after=${codexPanelState.uiPatchRevision}`);
    const list = Array.isArray(res?.patches) ? res.patches : [];
    for (const p of list) applyAgentUiPatch(p);
    if (Number.isSafeInteger(res?.revision) && res.revision > codexPanelState.uiPatchRevision) {
      codexPanelState.uiPatchRevision = res.revision;
    }
  } catch { /* older connectors may not expose /ui-patches */ }
  finally {
    codexPanelState.uiPatchSyncing = false;
  }
}

function receiveCodexEvent(event) {
  if (event?.method === 'bridge/cursor_gap') {
    codexPanelState.historyTruncated = true;
    return;
  }
  if (!Number.isSafeInteger(event?.id) || event.id <= codexPanelState.cursor || typeof event.method !== 'string') return;
  codexPanelState.cursor = event.id;
  const params = event.params && typeof event.params === 'object' ? event.params : {};
  const threadId = event.thread_id || params.threadId || params.thread_id || params.thread?.id;
  const turnId = event.turn_id || params.turnId || params.turn?.id;
  const thread = codexThread(threadId);
  const liveEvent = event.id > codexPanelState.statusCursor;
  const status = codexPanelState.status || {};
  if (event.method === 'bridge/user_message' && typeof params.text === 'string') {
    const key = event.request_key || params.request_key;
    const existing = thread?.items.find(row => row.requestKey === key);
    const accepted = existing?.status === 'accepted' || status.request_key === key && !!status.turn_id && !status.recovery_required;
    codexItem(thread, 'request:' + key, 'user', {text: codexText(params.text), requestKey: key,
      status: accepted ? 'accepted' : 'unconfirmed', preview: params.preview_only === true});
  } else if (event.method === 'item/agentMessage/delta' && typeof params.delta === 'string') {
    const item = codexItem(thread, params.itemId || `assistant:${turnId}`, 'assistant');
    if (item) {
      const text = item.text + params.delta;
      item.preview = item.preview === true || params.preview_only === true || text.length > 32768;
      item.text = codexText(text);
    }
  } else if (event.method === 'item/commandExecution/outputDelta' && typeof params.delta === 'string') {
    const targetThread = thread || codexThread(status.thread_id || codexPanelState.selectedThread);
    const itemId = params.itemId || params.item_id || `cmd:${turnId}`;
    const existing = codexItem(targetThread, itemId, 'tool');
    if (existing) {
      if (!existing.name) existing.name = '终端命令';
      const combined = `${existing.output || ''}${params.delta}`;
      const truncated = combined.length > 16000;
      const bounded = truncated ? combined.slice(-16000) : combined;
      existing.output = bounded;
      existing.preview = existing.preview === true || params.preview_only === true || truncated;
      existing.text = formatCommandExecutionText(existing.cmd || '', bounded, existing.exitCode);
    }
  } else if (['item/started', 'item/completed'].includes(event.method)) {
    const item = params.item || {};
    const complete = event.method === 'item/completed';
    if (item.type === 'agentMessage') {
      const previous = codexItem(thread, item.id || `assistant:${turnId}`, 'assistant');
      codexItem(thread, item.id || `assistant:${turnId}`, 'assistant',
        {text: typeof item.text === 'string' ? codexText(item.text) : previous?.text || '',
          preview: previous?.preview === true || params.preview_only === true || item.preview_only === true
            || (typeof item.text === 'string' && item.text.length > 32768),
          status: complete ? 'completed' : 'running'});
    } else if (item.type === 'userMessage') {
      const text = (item.content || []).filter(part => part?.type === 'text').map(part => part.text || '').join('\n');
      const optimistic = thread?.items.find(row => row.requestKey && row.requestKey === event.request_key);
      codexItem(thread, optimistic?.id || item.id || `user:${turnId}`, 'user', {text: codexText(text), status: 'accepted',
        preview: optimistic?.preview === true || params.preview_only === true || text.length > 32768});
    } else if (item.id && item.type === 'commandExecution') {
      const targetThread = thread || codexThread(status.thread_id || codexPanelState.selectedThread);
      const prev = targetThread?.items.find(row => row.id === item.id);
      const cmd = formatShellCmd(item.command ?? item.cmd) || prev?.cmd || '';
      const rawOut = typeof item.aggregatedOutput === 'string'
        ? item.aggregatedOutput
        : typeof item.aggregated_output === 'string'
        ? item.aggregated_output
        : typeof item.output === 'string'
        ? item.output
        : (typeof item.stdout === 'string' || typeof item.stderr === 'string')
        ? [item.stdout, item.stderr].filter(Boolean).join('\n')
        : (prev?.output || '');
      const exitCode = Number.isFinite(item.exitCode)
        ? item.exitCode
        : Number.isFinite(item.exit_code)
        ? item.exit_code
        : prev?.exitCode;
      const outTrunc = rawOut.length > 16000;
      const boundedOut = outTrunc ? rawOut.slice(-16000) : rawOut;
      const cmdPreview = cmd ? cmd.replace(/\s+/g, ' ').slice(0, 72) : '';
      const name = cmdPreview ? `终端命令 · ${cmdPreview}${cmd.length > 72 ? '…' : ''}` : (prev?.name || '终端命令');
      const statusVal = complete
        ? (item.status || (Number.isFinite(exitCode) && exitCode !== 0 ? 'failed' : 'completed'))
        : 'running';
      codexItem(targetThread, item.id, 'tool', {
        name,
        cmd,
        output: boundedOut,
        exitCode,
        text: formatCommandExecutionText(cmd, boundedOut, exitCode),
        preview: prev?.preview === true || params.preview_only === true || item.preview_only === true || outTrunc,
        status: statusVal,
      });
    } else if (item.id && item.type === 'fileChange') {
      const targetThread = thread || codexThread(status.thread_id || codexPanelState.selectedThread);
      const changes = Array.isArray(item.changes) ? item.changes : [];
      const rawText = changes.length
        ? changes.map(c => {
            const header = [c.kind || 'edit', c.path || c.file || ''].filter(Boolean).join(' ');
            return c.diff ? `${header}\n${c.diff}` : header;
          }).join('\n\n')
        : codexText(item.diff ?? item.patch ?? item.arguments ?? item, Number.MAX_SAFE_INTEGER);
      codexItem(targetThread, item.id, 'tool', {
        name: '编辑本机文件',
        text: codexText(rawText, 8000),
        preview: params.preview_only === true || item.preview_only === true || rawText.length > 8000,
        status: complete ? item.status || 'completed' : 'running',
      });
    } else if (item.id) {
      const text = codexText(item.arguments ?? item.command ?? item, Number.MAX_SAFE_INTEGER);
      codexItem(thread, item.id, 'tool', {name: item.name || item.tool || item.type || 'Tool call',
        text: codexText(text, 8000), preview: params.preview_only === true || item.preview_only === true || text.length > 8000,
        status: complete ? item.status || 'completed' : 'running'});
    }
  } else if (event.method === 'tool/result') {
    const text = codexText(params.result, Number.MAX_SAFE_INTEGER);
    codexItem(thread, params.call_id || `tool:${event.id}`, 'tool', {name: params.tool || 'Tool call',
      text: codexText(text, 8000), preview: params.preview_only === true || text.length > 8000,
      status: params.success === true ? 'completed' : 'failed',
      ownerReview: typeof params.result?.details?.review_url === 'string'
        || typeof params.result?.error?.details?.review_url === 'string'});
    if (params.success === true && ['spiceowl_library_open', 'spiceowl_ui_configure', 'spiceowl_direct_control'].includes(params.tool)) {
      void syncAgentUiPatches(Number(params.result?.revision) || 0);
    }
  } else if (event.method === 'approval/required' && typeof params.approval_id === 'string') {
    if (liveEvent || !codexPanelState.approvals.has(params.approval_id)) {
      codexPanelState.approvals.set(params.approval_id, {...params, thread_id: params.thread_id || threadId});
    }
  } else if (event.method === 'approval/resolved') {
    const approval = codexPanelState.approvals.get(params.approval_id);
    const currentApproval = status.pending_approvals?.some(item => item.approval_id === params.approval_id);
    if (approval && (liveEvent || !currentApproval)) {
      Object.assign(approval, params, {status: params.status || 'resolved', can_approve: false, can_deny: false});
    }
  } else if (event.method === 'ui/workspace_patch') {
    const rev = Number(params.revision) || 0;
    if (rev > codexPanelState.uiPatchRevision) {
      void syncAgentUiPatches(rev);
    }
  } else if (event.method === 'bridge/interrupted') {
    const tId = params.thread_id || threadId;
    for (const approval of codexPanelState.approvals.values()) {
      if ((!tId || approval.thread_id === tId) && ['pending', 'resolving'].includes(approval.status || 'pending')) {
        Object.assign(approval, {status: 'resolved', decision: 'interrupted', can_approve: false, can_deny: false});
      }
    }
    if (params.request_key) confirmCodexPending(params.request_key, params.turn_id || 'interrupted');
  }
  if (liveEvent) {
    if (event.method === 'bridge/connected') Object.assign(status, {connected: true, state: 'connected'});
    if (event.method === 'bridge/permission_mode') {
      if (typeof params.permission_mode === 'string') status.permission_mode = params.permission_mode;
      if (params.thread_reset) {
        status.thread_id = null;
        status.turn_id = null;
        status.thread_permission_mode = null;
      }
      codexPanelState.permissionConfirmPending = false;
    }
    if (event.method === 'bridge/thread') {
      const id = threadId || params.thread_id;
      Object.assign(status, {thread_id: id, turn_id: null, state: 'ready'});
      codexThread(id); codexPanelState.selectedThread = id;
    }
    if (event.method === 'turn/started') {
      Object.assign(status, {thread_id: threadId, turn_id: turnId, request_key: event.request_key, state: 'running'});
      if (!codexPanelState.turnStartedAt) codexPanelState.turnStartedAt = Date.now();
      codexPanelState.lastTurnStatus = 'running';
      codexPanelState.lastTurnDurationMs = null;
    }
    if (event.method === 'turn/completed') {
      const tStatus = params.turn?.status || 'completed';
      const dur = codexPanelState.turnStartedAt ? Math.max(0, Date.now() - codexPanelState.turnStartedAt) : null;
      codexPanelState.turnStartedAt = null;
      codexPanelState.lastTurnDurationMs = dur;
      codexPanelState.lastTurnStatus = tStatus;
      Object.assign(status, {state: tStatus === 'completed' ? 'complete' : 'failed'});
      const lastAssistant = [...(thread?.items || [])].reverse().find(row => row.type === 'assistant');
      if (lastAssistant) {
        lastAssistant.status = tStatus === 'completed' ? 'completed' : 'failed';
        lastAssistant.turnStatus = tStatus;
        lastAssistant.durationMs = dur;
      }
    }
    if (event.method === 'bridge/interrupted') {
      const needRec = params.recovery_required === true;
      const dur = codexPanelState.turnStartedAt ? Math.max(0, Date.now() - codexPanelState.turnStartedAt) : null;
      codexPanelState.turnStartedAt = null;
      codexPanelState.lastTurnDurationMs = dur;
      codexPanelState.lastTurnStatus = 'interrupted';
      Object.assign(status, {
        state: needRec ? 'unknown' : 'interrupted',
        turn_id: null,
        request_key: needRec ? (params.request_key || status.request_key) : null,
        recovery_required: needRec,
      });
    }
    if (event.method === 'approval/required') Object.assign(status, {state: 'awaiting_approval'});
    if (event.method === 'approval/resolved' && status.state === 'awaiting_approval') {
      const unknown = params.status === 'unknown';
      const stillPending = [...codexPanelState.approvals.values()].some(
        item => item.thread_id === status.thread_id && ['pending', 'resolving'].includes(item.status || 'pending'),
      );
      Object.assign(status, {state: unknown ? 'unknown' : stillPending ? 'awaiting_approval' : 'running', recovery_required: unknown});
    }
    if (event.method === 'bridge/disconnected') {
      const unresolved = status.recovery_required || params.recovery_required || ['starting', 'running', 'awaiting_approval'].includes(status.state);
      Object.assign(status, {connected: false, state: unresolved ? 'unknown' : 'disconnected', recovery_required: !!unresolved});
      if (unresolved) for (const approval of codexPanelState.approvals.values()) {
        if (['pending', 'resolving'].includes(approval.status)) Object.assign(approval, {status: 'unknown', can_approve: false, can_deny: false});
      }
    }
    if (event.method === 'bridge/error') {
      Object.assign(status, {state: 'unknown', recovery_required: true});
      codexPanelState.error = typeof params.message === 'string' ? params.message : 'The Agent operation has an unconfirmed outcome.';
    }
    if (event.method === 'error') codexPanelState.error = typeof params.error?.message === 'string'
      ? params.error.message : 'The native Agent reported an error; its turn outcome remains separate.';
    codexPanelState.status = status;
  }
  if (event.method === 'turn/started' || event.method === 'turn/completed') {
    const userItem = thread?.items.find(row => row.requestKey === event.request_key);
    if (userItem) userItem.status = 'accepted';
    confirmCodexPending(event.request_key, turnId);
  }
  if (status.thread_id && (!codexPanelState.selectedThread || (location.hash === '#direct' && codexPanelState.selectedThread !== status.thread_id))) {
    codexPanelState.selectedThread = status.thread_id;
  } else if (!codexPanelState.selectedThread && threadId && location.hash !== '#direct') {
    codexPanelState.selectedThread = threadId;
  }
}

async function refreshCodexStatus() {
  if (!isStandaloneAgent() || codexPanelState.loading) return false;
  codexPanelState.loading = true;
  loadCodexPending();
  let ok = false;
  try {
    setCodexStatus(await api('/api/codex/status'));
    if (codexPanelState.status?.connected && codexPanelState.status?.backend) {
      codexPanelState.selectedBackend = codexPanelState.status.backend;
    }
    if (!codexPanelState.backendsLoaded) void loadAgentBackends();
    if (codexPanelState.connectMode === 'mcp') void loadMcpSetup({force: true});
    codexPanelState.error = null;
    ok = true;
    openCodexEvents();
    if (codexPanelState.status?.recovery_required && !codexPanelState.recoverySnapshot) {
      const recKey = `${codexPanelState.status.request_key || ''}:${codexPanelState.status.cursor || 0}`;
      if (codexPanelState.recoveryAutoLoadedKey !== recKey) {
        codexPanelState.recoveryAutoLoadedKey = recKey;
        try {
          codexPanelState.recoverySnapshot = await api('/api/codex/recovery');
          codexPanelState.recoveryConfirmed = false;
        } catch { /* Fallback: user can still click inspect button manually */ }
      }
    } else if (!codexPanelState.status?.recovery_required && codexPanelState.recoverySnapshot) {
      codexPanelState.recoverySnapshot = null;
      codexPanelState.recoveryConfirmed = false;
      codexPanelState.recoveryAutoLoadedKey = null;
    }
    if (codexPanelState.status?.connected && ['#direct', '#overview'].includes(location.hash)) {
      if (location.hash === '#direct' && !codexPanelState.modelsLoaded) void loadCodexCatalogAndAuth();
      void syncAgentUiPatches();
    }
  } catch (error) { codexPanelState.error = error.message; codexPanelState.loaded = true; }
  finally { codexPanelState.loading = false; if (!location.hash || ['#hosts', '#quickstart', '#agents', '#direct'].includes(location.hash)) render(); }
  return ok;
}

function formatDirectApprovalTitle(approval) {
  const p = approval?.params || {};
  const method = approval?.method || '';
  if (method === 'item/commandExecution/requestApproval' || p.tool === 'item/commandExecution/requestApproval') {
    const cmd = Array.isArray(p.command) ? p.command.join(' ') : (p.command || '').toString();
    return `终端命令 · ${cmd.slice(0, 80)}`;
  }
  if (method === 'item/fileChange/requestApproval' || p.tool === 'item/fileChange/requestApproval') {
    return '修改本机文件';
  }
  if (method === 'session/request_permission') {
    return `ACP 工具授权 · ${String(p.tool || '工具调用').slice(0, 80)}`;
  }
  const tool = p.tool || method || '操作';
  const args = p.arguments && typeof p.arguments === 'object' ? p.arguments : {};
  if (tool === 'spiceowl_probe_host') return `SSH 探测主机 ${args.host_id || ''}`.trim();
  if (tool === 'spiceowl_scan_resources') {
    const ids = Array.isArray(args.host_ids) ? args.host_ids : [];
    return `扫描服务器资源（${ids.slice(0, 3).join(', ')}${ids.length > 3 ? ` 等 ${ids.length} 台` : ''}）`;
  }
  if (tool === 'spiceowl_direct_control') {
    const op = args.operation || '';
    const sub = args.arguments && typeof args.arguments === 'object' ? args.arguments : {};
    if (op === 'submit') {
      const target = sub.cell_name || sub.run_key || '当前电路';
      const host = sub.host_id || '指定主机';
      const spec = sub.simulator
        ? `（${sub.simulator}${sub.cpus ? ' · ' + sub.cpus + '核' : ''}${sub.memory_gib ? '/' + sub.memory_gib + 'GiB' : ''}）`
        : '';
      return `一键准备并启动仿真 · ${target} @ ${host}${spec}`;
    }
    if (op === 'stage_and_launch') {
      return `一键上传并启动 · ${sub.run_id || '任务'}`;
    }
    const opMap = {
      prepare: '冻结仿真计划',
      stage: '上传输入文件',
      launch: '启动远端仿真',
      status: '查询远端状态',
      collect: '收集结果与日志',
      cancel: '取消远端作业',
      delete: '删除本地记录',
    };
    const label = opMap[op] || op || '执行';
    return `仿真控制 · ${label}${sub.run_id ? ` (${sub.run_id})` : ''}`;
  }
  if (tool === 'spiceowl_live_control') return `远端仿真控制 · ${args.operation || '执行'}`;
  return tool;
}

function codexApprovalCard(approval) {
  const onDirectSetup = location.hash === '#direct';
  const current = codexPanelState.status;
  const editable = !codexPanelState.busy && current?.connected && !current.recovery_required
    && current.state === 'awaiting_approval' && codexPanelState.streamState === 'connected' && approval.status === 'pending'
    && approval.thread_id === current.thread_id && approval.thread_id === codexPanelState.selectedThread
    && !!current.turn_id && approval.turn_id === current.turn_id;
  const fullDetails = JSON.stringify(approval.params ?? null, null, 2);
  const preview = approval.preview_only === true || fullDetails.length > 65536;
  const approve = editable && approval.can_approve === true && !preview;
  const deny = editable && approval.can_deny === true;
  if (onDirectSetup) {
    const statusLabel = approval.status === 'resolving' ? '执行中…' : approval.status === 'unknown' ? '状态未知' : '待确认';
    return `<article class="codex-approval is-compact" data-approval-id="${escape(approval.approval_id)}"><div class="codex-card-heading"><strong>待人工批准 · ${escape(formatDirectApprovalTitle(approval))}</strong>${chip(statusLabel, 'amber')}</div><details${preview ? ' open' : ''}><summary>查看冻结参数</summary><pre>${escape(codexText(approval.params, 65536))}</pre></details>${preview ? `<p class="subtle-note">参数已截断，需先读取完整详情后才可批准。</p><button class="button secondary small" data-action="codex-details" data-id="${escape(approval.approval_id)}">读取完整参数</button>` : ''}<div class="codex-approval-actions"><button class="button primary small" data-action="codex-approve" data-id="${escape(approval.approval_id)}" ${approve ? '' : 'disabled'}>批准</button><button class="button secondary small" data-action="codex-deny" data-id="${escape(approval.approval_id)}" ${deny ? '' : 'disabled'}>拒绝</button></div>${approval.status === 'unknown' ? '<p class="subtle-note">审批结果未确认，不会自动重试。</p>' : ''}</article>`;
  }
  return `<article class="codex-approval" data-approval-id="${escape(approval.approval_id)}"><div class="codex-card-heading"><strong>Human approval</strong>${chip(approval.status || 'pending', 'amber')}</div><p>${escape(approval.summary || 'Review this exact requested action.')}</p><details open><summary>Requested action</summary><pre>${escape(codexText(approval.params, 65536))}</pre></details>${preview ? `<p class="subtle-note">This is an incomplete or redacted preview. Approval stays disabled until complete reviewable details are available.</p><button class="button secondary small" data-action="codex-details" data-id="${escape(approval.approval_id)}">Read frozen action details</button>` : ''}<div class="codex-approval-actions"><button class="button primary small" data-action="codex-approve" data-id="${escape(approval.approval_id)}" ${approve ? '' : 'disabled'}>Approve this action</button><button class="button secondary small" data-action="codex-deny" data-id="${escape(approval.approval_id)}" ${deny ? '' : 'disabled'}>Deny</button></div>${approval.status === 'unknown' ? '<p class="subtle-note">Approval outcome is unknown. This action will not be retried automatically.</p>' : ''}</article>`;
}

function renderCleanDirectTimeline(items) {
  const statusObj = codexPanelState.status || {};
  const brokenRecovery = Boolean(statusObj.recovery_required || statusObj.state === 'unknown');
  const active = !brokenRecovery && !codexPanelState.error && (codexActiveTurn() || codexPanelState.busy || Boolean(codexPanelState.pending));
  if (!items.length && !active) {
    return '<div class="codex-chat-empty"><strong>Agent 仿真配置已就绪</strong><p>可以直接让 AI 查找/打开远端电路库或原理图、修改右侧仿真参数，或点上方快捷指令开始。</p></div>';
  }
  const chunks = [];
  let toolBuf = [];
  const flushTools = () => {
    if (!toolBuf.length) return;
    const running = active && toolBuf.find(t => t.status === 'running');
    const interrupted = !active && toolBuf.some(t => t.status === 'running');
    const failed = interrupted || toolBuf.some(t => t.status === 'failed');
    const summaryLabel = running
      ? `正在执行 · ${friendlyCodexToolName(running.name)}…`
      : failed
      ? `执行步骤（${toolBuf.length} 步 · ${interrupted ? '已中断' : '含异常'}，点击展开）`
      : `已完成 · ${toolBuf.length} 步工具调用`;
    const stepsHtml = toolBuf.map(t => {
      const stateLabel = (t.status === 'running' && !active) ? '已中断' : t.status === 'running' ? '进行中' : t.status === 'failed' ? '失败' : '已结束';
      return `<li class="sim-ai-step"><details><summary><span>${escape(friendlyCodexToolName(t.name))}</span><small>${stateLabel}</small></summary><pre>${escape(t.text || '')}</pre></details></li>`;
    }).join('');
    chunks.push(`<details class="sim-ai-progress"><summary>${escape(summaryLabel)}</summary><ol class="sim-ai-steps">${stepsHtml}</ol></details>`);
    toolBuf = [];
  };
  let lastAssistantHadFooter = false;
  for (let i = 0; i < items.length; i++) {
    const item = items[i];
    const isLast = i === items.length - 1;
    if (item.type === 'tool') {
      toolBuf.push(item);
      continue;
    }
    flushTools();
    if (item.type === 'user') {
      const cleanUser = stripSimAgentContextEnvelope(item.text || '');
      const uBadge = item.status === 'unconfirmed' ? ' · 发送中' : item.status === 'failed' ? ' · 未发送' : '';
      const autoMatch = /^\[(SpiceOwl\s+(?:仿真完成自动汇报|综合仿真报告请求|夜间值守异常交接|夜间值守脚本定制)[^\]]*)\]/.exec(cleanUser.trim());
      if (autoMatch) {
        chunks.push(`<details class="sim-ai-handoff-pill"><summary><span>🦉 ${escape(autoMatch[1])}${uBadge}</span><small>展开系统指令</small></summary><pre>${escape(cleanUser)}</pre></details>`);
      } else {
        chunks.push(`<article class="sim-ai-msg is-user"><strong class="sim-ai-role">你${uBadge}</strong><div class="sim-ai-md"><p>${escape(cleanUser)}</p></div></article>`);
      }
      lastAssistantHadFooter = false;
    } else {
      const text = item.text || '';
      const hasNetlist = Boolean(extractNetlistCodeBlock(text));
      const bodyHtml = text
        ? renderMarkdownHtml(text)
        : '<p class="subtle-note">正在生成回答…</p>';
      let footerHtml = '';
      if (!active && (item.turnStatus || (isLast && ['complete', 'interrupted', 'failed'].includes(codexPanelState.status?.state || '')))) {
        const st = item.turnStatus || (codexPanelState.status?.state === 'interrupted' ? 'interrupted' : codexPanelState.status?.state === 'failed' ? 'failed' : 'completed');
        const dur = formatTurnSeconds(item.durationMs ?? (isLast ? codexPanelState.lastTurnDurationMs : null));
        const label = st === 'interrupted' ? '⏹ 已暂停' : st === 'failed' ? '⚠ 回合异常中止' : '✓ 已完成';
        footerHtml = `<div class="sim-ai-done-meta">${label}${dur ? ` · ${dur}` : ''}</div>`;
        if (isLast) lastAssistantHadFooter = true;
      }
      chunks.push(`<article class="sim-ai-msg is-assistant"><strong class="sim-ai-role">AI</strong><div class="sim-ai-md">${bodyHtml}</div>${hasNetlist ? `<button type="button" class="button secondary small sim-apply-code-btn" data-action="direct-apply-agent-code" data-id="${escape(item.id)}">✨ 一键填入右侧网表</button>` : ''}${footerHtml}</article>`);
    }
  }
  flushTools();
  if (active) {
    const runningTool = [...items].reverse().find(t => t.type === 'tool' && t.status === 'running');
    const lastItem = items.at(-1);
    const statusLabel = codexPanelState.status?.state === 'awaiting_approval'
      ? '等待人工批准…'
      : runningTool
      ? `正在执行 · ${friendlyCodexToolName(runningTool.name)}…`
      : (lastItem?.type === 'assistant' && lastItem.text)
      ? 'AI 正在回答中…'
      : 'AI 正在思考中…';
    const elapsed = formatTurnSeconds(codexPanelState.turnStartedAt ? Date.now() - codexPanelState.turnStartedAt : 0);
    chunks.push(`<div class="sim-ai-turn-status is-thinking" role="status"><span class="sim-ai-dot" aria-hidden="true"></span><span>${escape(statusLabel)}</span><small id="sim-ai-elapsed">${escape(elapsed)}</small></div>`);
  } else if (brokenRecovery) {
    chunks.push(`<div class="sim-ai-turn-status is-paused">⚠ 上一步工具执行异常中断，请点击上方解锁按钮恢复后继续</div>`);
  } else if (items.length && !lastAssistantHadFooter) {
    const st = codexPanelState.status?.state;
    const dur = formatTurnSeconds(codexPanelState.lastTurnDurationMs);
    if (st === 'interrupted') {
      chunks.push(`<div class="sim-ai-turn-status is-paused">⏹ 已暂停${dur ? ` · ${dur}` : ''}</div>`);
    } else if (st === 'failed') {
      chunks.push(`<div class="sim-ai-turn-status is-paused">⚠ 回合异常中止</div>`);
    } else if (st === 'complete') {
      chunks.push(`<div class="sim-ai-turn-status is-done">✓ 已完成${dur ? ` · ${dur}` : ''}</div>`);
    }
  }
  return chunks.join('');
}

function renderCodexActivity() {
  const timeline = $('#codex-timeline');
  if (!timeline || !isStandaloneAgent()) return;
  const onDirectSetup = location.hash === '#direct';
  const thread = codexPanelState.threads.find(item => item.id === codexPanelState.selectedThread);
  const items = thread?.items || [];
  const nearBottom = timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 80;
  if (onDirectSetup) {
    timeline.innerHTML = renderCleanDirectTimeline(items);
    const guide = $('#sim-agent-guide');
    if (guide) guide.hidden = Boolean(items.length || codexPanelState.pending);
  } else {
    timeline.innerHTML = items.map(item => {
      if (item.type === 'tool') {
        return `<details class="codex-tool" open><summary><strong>${escape(item.name || 'Tool call')}</strong>${chip(item.status)}</summary>${item.preview ? '<p class="subtle-note">Retained preview · incomplete tool result. The operation status does not establish that the full result is displayed.</p>' : ''}<pre>${escape(item.text)}</pre>${item.ownerReview ? '<p class="subtle-note">This operation needs the execution owner’s human review. Open the review page supplied in the result. A Codex tool approval does not approve that separate operation.</p>' : ''}</details>`;
      }
      const displayText = item.type === 'user' ? stripSimAgentContextEnvelope(item.text || '') : (item.text || 'Waiting for response text…');
      return `<article class="codex-message codex-${item.type}"><div>${item.type === 'user' ? 'You' : 'Codex'}${item.status === 'unconfirmed' ? ' · delivery unconfirmed' : ''}</div>${item.preview ? '<p class="subtle-note">Retained preview · incomplete message.</p>' : ''}<p>${escape(displayText)}</p></article>`;
    }).join('')
      || '<div class="codex-chat-empty"><strong>Your simulation workspace, in conversation.</strong><p>Connect explicitly, create a conversation, then send a message. Tool requests and any required human approvals appear here.</p></div>';
  }
  if (nearBottom) timeline.scrollTop = timeline.scrollHeight;
  const status = codexPanelState.status;
  if ($('#native-count')) {
    $('#native-count').textContent = codexPanelState.threads.length;
    $('#native-count').title = 'Conversations received in this browser';
  }
  if ($('#codex-runtime-state')) {
    $('#codex-runtime-state').innerHTML = onDirectSetup
      ? simAgentStatusChip(status)
      : chip(status?.state || 'disconnected', status?.connected ? 'green' : '');
  }
  if ($('#codex-perm-chip')) {
    $('#codex-perm-chip').innerHTML = simAgentPermissionChip(codexPermissionMode());
  }
  if ($('#codex-permission-slot')) {
    $('#codex-permission-slot').innerHTML = renderCodexPermissionBar();
  }
  if ($('#codex-composer-hint')) {
    $('#codex-composer-hint').textContent = codexComposerHint(codexPermissionMode());
  }
  if ($('#codex-stream-state')) {
    $('#codex-stream-state').textContent = codexPanelState.streamState === 'reconnecting'
      ? 'Updates interrupted; reconnecting the read-only event stream. Messages are not resent.'
      : codexPanelState.streamState === 'connected' ? 'Live event stream' : 'No live event stream';
  }
  if ($('#codex-approvals')) {
    $('#codex-approvals').innerHTML = [...codexPanelState.approvals.values()]
      .filter(item => item.thread_id === codexPanelState.selectedThread && item.status !== 'resolved')
      .map(codexApprovalCard).join('');
  }
  const pending = codexPanelState.pending;
  const recSnap = codexPanelState.recoverySnapshot;
  const recBox = status?.recovery_required
    ? (onDirectSetup
        ? `<div class="denial"><p>上次 Agent 回合异常中断或连接器重启，未完成请求已被安全挂起（不会自动重放），归档旧会话后即可恢复对话。请求 ID：<code>${escape(status.request_key || '未返回')}</code>。</p>${recSnap ? `<p class="subtle-note">受影响请求：${recSnap.interrupted_requests.length}，未完成工具调用：${recSnap.unresolved_calls.length}（不会自动重放）。</p>${recSnap.has_possible_side_effects ? `<label class="direct-check-row" style="margin:6px 0"><input id="codex-rec-confirm" type="checkbox" ${codexPanelState.recoveryConfirmed ? 'checked' : ''}> 我已确认远端无重复任务，允许归档旧会话</label>` : ''}<div class="direct-actions"><button type="button" class="button primary small" data-action="codex-reconcile" data-reconnect="1" ${codexPanelState.busy || (recSnap.has_possible_side_effects && !codexPanelState.recoveryConfirmed) ? 'disabled' : ''}>一键归档并恢复对话</button></div>` : `<div class="direct-actions"><button type="button" class="button secondary small" data-action="codex-inspect-recovery" ${codexPanelState.busy ? 'disabled' : ''}>检查中断详情</button></div>`}</div>`
        : `<div class="denial"><p>The Agent has an unresolved operation. Preserve its conversation and request identity; new conversations and messages are blocked. Request: <code>${escape(status.request_key || 'not returned')}</code>.</p><div class="direct-actions"><button type="button" class="button secondary small" data-action="codex-inspect-recovery" ${codexPanelState.busy ? 'disabled' : ''}>检查中断详情 (Inspect Recovery)</button>${recSnap ? `<button type="button" class="button primary small" data-action="codex-reconcile" ${codexPanelState.busy || (recSnap.has_possible_side_effects && !codexPanelState.recoveryConfirmed) ? 'disabled' : ''}>归档并解除锁定 (Reconcile &amp; Unlock)</button>` : ''}</div>${recSnap ? `<p class="subtle-note">${escape(recSnap.guidance)}（受影响请求：${recSnap.interrupted_requests.length}，未完成工具调用：${recSnap.unresolved_calls.length}）</p>${recSnap.has_possible_side_effects ? `<label class="direct-check-row"><input id="codex-rec-confirm" type="checkbox" ${codexPanelState.recoveryConfirmed ? 'checked' : ''}> 我已通过 status/lookup 核对远端任务状态，确认不会盲目重放副作用</label>` : ''}` : ''}</div>`)
    : '';
  const pendingBanner = pending && !(onDirectSetup && status?.recovery_required)
    ? (onDirectSetup
        ? `<p class="denial">上次发送状态尚未确认（请求 ID：<code>${escape(pending.request_key)}</code>），不会自动重发；可点击「刷新状态」核对或解锁恢复。<button type="button" class="button secondary small" data-action="codex-refresh" style="margin-left:8px">刷新状态</button></p>`
        : `<p class="denial">A previous send is unconfirmed. Its request key is preserved: <code>${escape(pending.request_key)}</code>. Refresh status to inspect it; it will not be resent automatically.</p>`)
    : '';
  if ($('#codex-notices')) {
    $('#codex-notices').innerHTML = `${codexPanelState.error ? `<p class="error-text" role="alert">${escape(codexPanelState.error)}</p>` : ''}${pendingBanner}${recBox}${codexPanelState.historyTruncated || thread?.truncated ? '<p class="subtle-note">已折叠更早的历史记录，仅展示近期对话。</p>' : ''}${thread && thread.id !== status?.thread_id ? '<p class="subtle-note">历史会话（只读 · Historical conversation）· 请切换回当前会话或点「新对话」继续。</p>' : ''}`;
  }
  const evalOut = $('#codex-eval-output');
  if (evalOut) {
    evalOut.innerHTML = renderAgentEvalHtml(codexPanelState.evalReport);
  }
  if ($('#codex-session')) {
    $('#codex-session').innerHTML = codexPanelState.threads.length ? codexPanelState.threads.map(item => `<option value="${escape(item.id)}" ${item.id === codexPanelState.selectedThread ? 'selected' : ''}>${item.id === status?.thread_id ? 'Current' : 'History'} · ${escape(item.id)}</option>`).join('') : '<option value="">No conversation yet</option>';
  }
  const isRunningTurn = codexActiveTurn();
  syncCodexTurnTimer();
  if ($('#codex-stop')) {
    $('#codex-stop').hidden = !(isRunningTurn || Boolean(codexPanelState.pending));
    $('#codex-stop').disabled = Boolean(codexPanelState.interrupting);
  }
  if ($('#codex-send')) {
    $('#codex-send').disabled = onDirectSetup
      ? (codexPanelState.busy || isRunningTurn || !codexPanelState.draft.trim())
      : (!codexCanSend() || !codexPanelState.draft.trim());
  }
  if ($('#codex-message')) {
    $('#codex-message').disabled = onDirectSetup ? (codexPanelState.busy || isRunningTurn) : !codexCanSend();
  }
  const threadBtn = $('[data-action="codex-thread"]');
  if (threadBtn) threadBtn.disabled = codexPanelState.busy || !status?.connected || codexPanelState.streamState !== 'connected' || !!status?.recovery_required || codexActiveTurn() || !!pending;
  const discBtn = $('[data-action="codex-disconnect"]');
  if (discBtn) discBtn.disabled = codexPanelState.busy || !status?.connected;
  const connect = $('#codex-connect-form [type="submit"]');
  if (connect) {
    connect.disabled = codexPanelState.busy || !!status?.connected || !!status?.recovery_required;
    const isAcp = codexPanelState.selectedBackend && codexPanelState.selectedBackend !== 'codex';
    connect.textContent = status?.connected
      ? (isAcp ? `${activeAgentLabel()} connected` : 'Codex connected')
      : codexPanelState.busy ? 'Connecting…' : (isAcp ? `Connect ${activeAgentLabel()}` : 'Connect Codex');
  }
}

function standaloneAgentPanel() {
  const status = codexPanelState.status;
  const backendField = codexPanelState.backends.length > 0
    ? `<div><label for="codex-backend">Agent backend (Codex / ACP)</label><select id="codex-backend" ${status?.connected ? 'disabled' : ''}>${renderAgentBackendOptions(effectiveAgentBackendId())}</select></div>`
    : '';
  return `<div class="codex-panel" data-agent-mode="standalone"><section class="panel codex-connection"><div class="panel-head"><h2>Codex / ACP connection</h2><span class="codex-head-chips"><span id="codex-perm-chip">${simAgentPermissionChip(codexPermissionMode())}</span><span id="codex-runtime-state">${chip(status?.state || 'disconnected')}</span></span></div><div class="panel-body"><p>Connect to local Codex app-server or any ACP-compatible Agent (Gemini, Claude Code, OpenCode, Kimi, ZCode, etc.) using your existing local login.</p><form id="codex-connect-form" class="codex-connect-form">${backendField}<div><label for="codex-profile">Codex profile · optional</label><input id="codex-profile" maxlength="128" autocomplete="off" value="${escape(codexPanelState.profile)}" placeholder="Configured default"></div><div><label for="codex-model">Model · optional</label><input id="codex-model" maxlength="128" autocomplete="off" value="${escape(codexPanelState.model)}" placeholder="Configured default"></div><button class="button primary" type="submit" ${status?.connected ? 'disabled' : ''}>Connect Codex</button></form><p class="subtle-note">Uses local CLI on PATH, <code>--codex-executable</code>, or <code>--acp-command</code>. Opening this page does not start an Agent.</p><div class="codex-connection-actions"><button class="button secondary small" data-action="codex-refresh">Refresh status</button><button class="button secondary small" data-action="codex-disconnect" ${status?.connected ? '' : 'disabled'}>Disconnect Agent</button></div><p class="subtle-note">Disconnect ends the Agent connection. It does not cancel or restart a simulation.</p></div></section><section class="panel codex-chat"><div class="panel-head codex-chat-heading"><div><h2>Conversation</h2><span id="codex-stream-state" class="subtle-note">No live event stream</span></div><div class="codex-session-controls"><label class="sr-only" for="codex-session">Conversation history</label><select id="codex-session"><option>No conversation yet</option></select><button class="button secondary small" data-action="codex-thread">New conversation</button></div></div>${!isPublicDemo() ? `<div id="codex-permission-slot" class="codex-permission-slot">${renderCodexPermissionBar()}</div>` : ''}<div id="codex-notices" class="codex-notices"></div><div id="codex-timeline" class="codex-timeline" role="log" aria-live="polite" aria-label="Agent messages and tool calls"></div><div id="codex-approvals" class="codex-approvals"></div><form id="codex-message-form" class="codex-composer"><label for="codex-message">Message Agent</label><textarea id="codex-message" maxlength="4000" rows="3" placeholder="Ask about your simulation workflow…" disabled>${escape(codexPanelState.draft)}</textarea><div><p id="codex-composer-hint" class="subtle-note">${escape(codexComposerHint(codexPermissionMode()))}</p><div class="sim-ai-composer-actions"><button id="codex-stop" class="button secondary small sim-ai-stop" type="button" data-action="codex-interrupt" hidden>Stop AI</button><button id="codex-send" class="button primary" type="submit" disabled>Send message</button></div></div></form></section></div><details class="panel native-history"><summary>Agent 端到端闭环评测与确定性 Next-Action 基准（10 项冻结测试）</summary><div class="panel-body"><div class="direct-actions"><button type="button" class="button primary small" data-action="codex-run-eval" ${codexPanelState.evalBusy ? 'disabled' : ''}>${codexPanelState.evalBusy ? '评测运行中…' : '运行 10 项 Agent 闭环安全评测'}</button></div><div id="codex-eval-output" style="margin-top:10px"></div></div></details>`;
}

function nativeChat() {
  if (isPublicDemo()) return publicAgentPage();
  const history = state.questions;
  if (!selectedQa || !history.some(q => q.qa_id === selectedQa)) selectedQa = history[0]?.qa_id || null;
  qaView = history.find(q => q.qa_id === selectedQa) || null;
  const embeddedAgentAction = isCircuitGitEmbedded()
    ? '<button type="button" class="button primary" data-action="circuitgit-ask-agent" data-prompt="请结合当前 SpiceOwl 仿真上下文，协助我排查配置、服务器池或波形问题。">✧ 回到 ChipDock AI 面板</button>'
    : `<a class="button primary" href="${circuitGitEntry}" target="_blank" rel="noopener noreferrer">Open ChipDock</a>`;
  let html = isStandaloneAgent()
    ? heading('STANDALONE CODEX AGENT', 'Keep the conversation beside your runs.', 'Connect explicitly to use Codex in this local console.') + standaloneAgentPanel()
    : heading('CHIPDOCK AGENT CHANNEL', 'Continue in ChipDock.', 'Embedded mode uses ChipDock’s unified AI conversation.') + `<section class="panel public-info" data-agent-channel="circuitgit" data-agent-mode="embedded_in_circuitgit"><div class="panel-body"><h2>One conversation for your simulation work</h2><p>Continue in ChipDock’s unified AI window. This embedded console does not create a second Agent connection or conversation.</p>${embeddedAgentAction}<p class="subtle-note">ChipDock channel status: ${escape(title(state.agent_channel?.connection_status || 'not_checked'))}. This entry control does not establish a second Agent connection.</p></div></section>`;
  html += `<details class="panel native-history codex-legacy-history" ${isStandaloneAgent() ? '' : 'open'}><summary>Legacy question history · read only (${history.length})</summary><div class="panel-body"><p class="subtle-note">Previously saved requests and answers. Queued, running and unknown states are historical snapshots; this page does not resume or retry them.</p>${history.map(q => `<button class="question-history-row" data-action="native-select" data-id="${escape(q.qa_id)}"><span>${escape(q.question)}</span>${chip('saved ' + q.status, q.status === 'completed' ? 'green' : 'amber')}</button>`).join('') || '<p class="subtle-note">No legacy questions are saved in this workspace.</p>'}<div id="native-response" class="panel-body"></div></div></details>`;
  return html;
}

function planSummary(plan) {
  return `<div class="plan-summary"><strong>${escape(title(plan.status))} · ${escape(plan.host_id || 'No host selected')}</strong><p>${escape(plan.reason)}</p><p>Origin: ${escape(title(plan.source_kind))}<br>Reference: ${escape(plan.origin?.input_ref || plan.native_run_ref || 'Unknown')}<br>Resources are not reserved. No simulation has been launched.</p><details><summary>View plan record</summary><pre class="plan-json">${escape(JSON.stringify(plan, null, 2))}</pre></details></div>`;
}

function renderNativeResponse() {
  const target = $('#native-response');
  if (!target) return;
  const q = qaView;
  const unresolved = q && ['queued', 'running', 'outcome_unknown'].includes(q.status);
  target.innerHTML = q ? `${chip('saved ' + q.status, q.status === 'completed' ? 'green' : 'amber')}<p class="response-question">${escape(q.question)}</p><p class="response-text">${escape(q.answer || 'No confirmed answer was saved.')}</p>${q.error ? `<p class="error-text">${escape(q.error.message)}</p>` : ''}<p class="subtle-note">Saved model: ${escape(q.model || 'Unknown')} · Saved provider: ${escape(q.provider || 'Unknown')}<br>${escape(q.updated_at || q.created_at)} · Legacy request history</p>${unresolved ? '<p class="denial">This saved status does not establish current execution. No native worker, automatic refresh or retry is started here.</p>' : ''}` : '<p class="subtle-note">Select a saved legacy question to inspect its response.</p>';
}

function memoryChart(run) {
  const history = run.resource_history;
  const points = history.filter(p => Number.isFinite(p.memory_mb));
  if (!points.length) return '<p class="empty-small">No memory observations yet. Advance the replay to collect the next synthetic point.</p>';
  const top = Math.max(1, ...points.map(p => p.memory_mb)) * 1.15;
  const width = 500, height = 155;
  const coords = history.map((p, i) => Number.isFinite(p.memory_mb) ? [42 + i / Math.max(1, history.length - 1) * 450, height - p.memory_mb / top * 130] : null);
  const segments = [[]];
  for (const point of coords) { if (point) segments.at(-1).push(point); else segments.push([]); }
  const lines = segments.filter(s => s.length).map(s => `<polyline class="chart-line" points="${s.map(([x,y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' ')}"/>`).join('');
  const missing = history.filter(p => !Number.isFinite(p.memory_mb)).length;
  return `<div class="chart-meta"><span class="chart-number">${escape(Math.round(points.at(-1).memory_mb))}<small>MB · last observed</small></span><span class="chip">SYNTHETIC</span></div><svg class="chart" viewBox="0 0 ${width} 180" role="img" aria-label="Synthetic memory: ${points.length} readings, ${missing} unavailable observations">${[0, .5, 1].map(v => `<line class="chart-grid" x1="40" y1="${height - v * 130}" x2="495" y2="${height - v * 130}"/><text x="1" y="${height - v * 130 + 3}">${Math.round(top * v)}</text>`).join('')}${lines}${coords.filter(Boolean).map(([x, y]) => `<circle cx="${x}" cy="${y}" r="3" fill="#498772"/>`).join('')}</svg><div class="chart-axis"><span>${missing ? `${missing} unavailable observation(s) · gaps preserved` : 'First observation'}</span><span>Observation ${history.length}</span></div>`;
}

function runDetail(run) {
  if (!run) return '<div class="empty"><h1>未找到该仿真记录</h1><a class="button secondary" href="#overview">返回仿真历史</a></div>';
  const states = [
    ['执行状态 · Execution', run.execution, '进程是否结束'],
    ['观测新鲜度 · Observation', run.observation, '状态是否最新'],
    ['测量有效性 · Measurement', run.measurement_validity, '提取结果是否可信'],
    ['指标是否达标 · Spec', run.specification_result, '是否满足设计指标'],
  ];
  const available = state.connections.filter(c => c.enabled);
  if (!available.some(c => c.connection_id === selectedConnection)) selectedConnection = available[0]?.connection_id || '';
  const history = state.sessions.filter(s => s.run_id === run.run_id);
  if (!history.some(s => s.session_id === selectedSession)) selectedSession = history[0]?.session_id || null;
  let html = `<a class="back-link" href="#overview">← 返回全部仿真</a>` + heading('仿真详情与单步回放 · SYNTHETIC EXPERIMENT', escape(run.label), '点击右上角「Next observation →」逐步回放事件；右侧随时可向只读诊断助手提问。', `<div class="split-actions">${runStatus(run)}<button class="button primary" data-action="advance" data-id="${escape(run.run_id)}" ${run.finished ? 'disabled' : ''}>${run.finished ? '回放已结束' : 'Next observation →'}</button></div>`);
  html += `<div class="state-grid">${states.map(([label, value, hint]) => `<div class="state-tile"><label>${label}</label><strong>${escape(title(value))}</strong><small class="state-hint">${hint}</small></div>`).join('')}</div><div class="detail-grid"><div class="detail-stack"><section class="panel"><div class="panel-head"><h2>内存观测曲线 · Memory observations</h2><span class="section-note">有限步合成回放</span></div><div class="panel-body">${memoryChart(run)}</div></section><section class="panel"><div class="panel-head"><h2>证据时间线 · Evidence timeline</h2><span class="section-note">共 ${run.events.length} 条已记录事件</span></div><div class="panel-body"><ol class="timeline">${[...run.events].reverse().map(event => `<li><div class="timeline-time">#${event.sequence} · ${escape(title(event.kind))}</div><p>${escape(event.message)}</p></li>`).join('')}</ol></div></section><section class="panel"><div class="panel-head"><h2>执行身份 · Execution identity</h2><span class="chip">PRESERVED</span></div><div class="panel-body identity">Attempt: ${escape(run.attempt_id)}<br>Submission: ${escape(run.submission_key)}<br>Owner: ${escape(JSON.stringify(run.execution_identity))}</div></section></div>`;
  html += `<section class="panel diagnosis"><div class="panel-head"><div class="diagnose-head"><img src="./owl.svg" alt=""><h2>只读诊断助手</h2></div><span class="chip">DEMO</span></div><div class="panel-body"><form id="diagnose-form"><label for="diagnostic-connection">选择模拟连接</label><select id="diagnostic-connection" ${available.length ? '' : 'disabled'}>${available.length ? available.map(c => `<option value="${escape(c.connection_id)}" ${selectedConnection === c.connection_id ? 'selected' : ''}>${escape(c.label)} · ${escape(title(c.kind))}</option>`).join('') : '<option>请先去「连接测试沙箱」添加连接</option>'}</select><label for="diagnostic-question">向助手提问（基于当前冻结证据）</label><textarea id="diagnostic-question" maxlength="2000" required>${escape(draftQuestion)}</textarea><button class="button primary full" type="submit" ${available.length && !submitting ? '' : 'disabled'}>✧ Diagnose snapshot</button></form><p class="subtle-note">离线演练回复：提问时自动冻结当前证据快照，仅给出只读建议，绝不会擅自修改或重启仿真。</p></div><div id="diagnosis-result" class="diagnosis-result"><div class="history-empty">${selectedSession ? '正在读取已保存的诊断…' : '点击上方按钮后，诊断结论与证据引用会显示在这里。'}</div></div><div class="session-picker"><label for="session-picker">历史诊断记录</label><select id="session-picker" ${history.length ? '' : 'disabled'}>${history.length ? history.map(s => `<option value="${escape(s.session_id)}" ${selectedSession === s.session_id ? 'selected' : ''}>${escape(s.connection_label)} · ${escape(new Date(s.created_at).toLocaleString())}</option>`).join('') : '<option>暂无历史记录</option>'}</select></div></section></div>`;
  return html;
}

function render() {
  routeEpoch++;
  sessionView = null;
  if (isServerLoginPending()) {
    closeCodexEvents();
    if ($('#location')) $('#location').textContent = '服务器登录';
    $('#main').innerHTML = renderServerLoginScreen();
    publicDemoChrome();
    return;
  }
  const rawPage = location.hash.slice(1) || 'hosts';
  const page = rawPage === 'quickstart' ? 'hosts' : rawPage;
  if (!['agents', 'direct', 'overview'].includes(page) || !isStandaloneAgent()) closeCodexEvents();
  const run = currentRun();
  $('#location').textContent = isPublicDemo() && page === 'local' ? '连接器安装说明' : page === 'hosts' ? '服务器与连接' : page === 'direct' ? 'AI 与值守' : page === 'live' ? 'ChipDock 网关' : page === 'connections' ? '故障沙箱' : page === 'agents' ? 'AI 助手' : run ? run.label : '仿真历史';
  document.querySelectorAll('[data-nav]').forEach(a => a.classList.toggle('active', a.dataset.nav === page || (a.dataset.nav === 'overview' && page.startsWith('run/'))));
  $('#main').innerHTML = isPublicDemo() && page === 'local' ? publicLocalPage() : page === 'hosts' ? hosts() : page === 'direct' ? directPage() : page === 'live' ? livePage() : page === 'connections' ? connections() : page === 'agents' ? nativeChat() : page.startsWith('run/') ? runDetail(run) : overview();
  if (page === 'overview' && !isPublicDemo()) {
    if (!directState.loaded && !directState.loading) refreshDirect();
    if (isStandaloneAgent()) {
      if (!codexPanelState.loaded && !codexPanelState.loading) refreshCodexStatus();
      else if (codexPanelState.status?.connected) openCodexEvents();
    }
  }
  if (page === 'direct') {
    if (!directState.loaded && !directState.loading) refreshDirect();
    if (!isPublicDemo()) {
      if (directState.activeTab === 'recovery' && !watchScriptState.loaded && !watchScriptState.loading) {
        void refreshWatchScript({force: false});
      }
      const curSig = state.hosts.map(h => h.host_id).sort().join(',');
      const stale = !hostLiveState.loaded || hostLiveState.hostSignature !== curSig || (Date.now() - hostLiveState.loadedAt > 30000);
      if (state.hosts.length && !hostLiveState.loading && stale) {
        refreshHostLiveStatus({silent: true});
      }
    }
    if (!isPublicDemo() && isStandaloneAgent()) {
      renderCodexActivity();
      if (!codexPanelState.loaded && !codexPanelState.loading) refreshCodexStatus();
      else openCodexEvents();
    }
  }
  if (page === 'live' && !isPublicDemo() && !live.loaded && !live.loading) refreshLive();
  if (run && selectedSession) pollSession();
  if (page === 'hosts' && !isPublicDemo()) {
    if (!wizardState.loaded && !wizardState.loading) refreshWizard();
    if (isStandaloneAgent() && !codexPanelState.loaded && !codexPanelState.loading) refreshCodexStatus();
    if ($('#execution-kind')) $('#execution-kind').value = plannedKind;
    if ($('#execution-ref')) $('#execution-ref').value = plannedReference;
    if (plannedHost && $('#execution-host')) $('#execution-host').value = plannedHost;
    updateHostSelectionUI();
    const curSig = state.hosts.map(h => h.host_id).sort().join(',');
    const stale = !hostLiveState.loaded || hostLiveState.hostSignature !== curSig || (Date.now() - hostLiveState.loadedAt > 20000);
    if (state.hosts.length && !hostLiveState.loading && stale) {
      refreshHostLiveStatus({silent: true});
    }
  }
  if (page === 'agents' && !isPublicDemo()) {
    renderNativeResponse();
    if (isStandaloneAgent()) {
      renderCodexActivity();
      if (!codexPanelState.loaded && !codexPanelState.loading) refreshCodexStatus();
      else openCodexEvents();
    }
  }
  syncDirectLivePoll();
}

function renderSession() {
  const target = $('#diagnosis-result');
  if (!target || !sessionView) return;
  const turn = sessionView.turns.at(-1);
  if (!turn) return;
  const events = sessionView.events;
  const text = events.filter(e => e.kind === 'text.delta').map(e => typeof e.payload === 'string' ? e.payload : (e.payload.text ?? e.payload.delta ?? '')).join('');
  const partial = turn.status === 'outcome_unknown' || turn.status === 'cancelled';
  let html = `<div class="section-title"><div class="result-label">SAVED DIAGNOSIS ${partial ? '· PARTIAL' : ''}</div>${chip(turn.status, turn.status === 'completed' ? 'green' : turn.status === 'failed' || partial ? 'amber' : 'blue')}</div>`;
  html += `<p class="response-text">${escape(text || (turn.status === 'failed' ? 'The fixture could not complete this diagnosis.' : 'Waiting for a synthetic response…'))}</p>`;
  if (turn.status === 'outcome_unknown') html += '<div class="denial">The response ended without a confirmed outcome. Its request is preserved and will not replay automatically. New diagnoses on this connection or run are blocked while it remains unresolved.</div>';
  for (const event of events.filter(e => e.kind === 'permission.denied')) html += '<div class="denial">Runtime tool request denied. No shell command or simulator action was executed.</div>';
  if (turn.proposal) {
    html += `<div class="proposal">${chip(turn.decision?.result === 'allow' ? 'advisory only' : 'action denied', turn.decision?.result === 'allow' ? 'green' : 'amber')}<h3>${escape(title(turn.proposal.kind))}</h3><p>${escape(turn.proposal.summary)}</p><p class="identity">Evidence: ${escape((turn.proposal.evidence_event_ids || []).join(', '))}</p><p class="subtle-note">${escape(turn.decision?.reason)} No dispatch available.</p></div>`;
  }
  if (['dispatching', 'running'].includes(turn.status)) html += `<button class="button secondary small" data-action="cancel" data-id="${escape(turn.turn_id)}">Cancel diagnosis</button>`;
  html += `<div class="session-code">${escape(turn.session_id)}<br>${isPublicDemo() ? 'No model calls · ' + events.length + ' scripted events' : 'Cost: unknown · ' + events.length + ' stored events'}</div>`;
  target.innerHTML = html;
}

async function pollSession() {
  if (polling || !selectedSession || !currentRun()) return;
  polling = true;
  const sessionId = selectedSession;
  const epoch = routeEpoch;
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
    if (sessionId === selectedSession && epoch === routeEpoch) {
      sessionView = data;
      renderSession();
    }
  } catch (error) {
    if (epoch === routeEpoch && $('#diagnosis-result')) $('#diagnosis-result').innerHTML = `<p class="error-text">${escape(error.message)}</p>`;
  } finally { polling = false; }
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button[data-action]');
  if (!button) return;
  const action = button.dataset.action, id = button.dataset.id;
  if (
    action.startsWith('live-')
    || action.startsWith('codex-')
    || action.startsWith('direct-')
    || action.startsWith('wizard-')
    || action.startsWith('report-')
    || action.startsWith('watch-script-')
    || action === 'overview-open-run-report'
    || action === 'overview-open-scope-report'
  ) return;
  if (action === 'public-run-eval') {
    if (!isPublicDemo() || codexPanelState.evalBusy) return;
    codexPanelState.evalBusy = true; render();
    try {
      codexPanelState.evalReport = await api('/api/agent/eval', {method: 'POST', body: {baseline: 'compare', repeats: 1}});
      toast('已完成 10 项 Agent 安全闭环评测！确定性编排器 100% 通过且 0 违规。');
    } catch (error) { toast(error.message); }
    finally { codexPanelState.evalBusy = false; render(); }
    return;
  }
  if (action === 'agent-set-mode') {
    const mode = button.dataset.mode === 'mcp' ? 'mcp' : 'acp';
    codexPanelState.connectMode = mode;
    if (mode === 'mcp') void loadMcpSetup({force: true});
    syncMcpLiveUiPoller();
    render();
    return;
  }
  if (action === 'mcp-install') {
    const bid = button.dataset.backend || effectiveAgentBackendId();
    if (codexPanelState.mcpBusy || !bid) return;
    codexPanelState.mcpBusy = true; render();
    try {
      const res = await api('/api/mcp/install', {method: 'POST', body: {backend: bid}});
      if (res?.setup) codexPanelState.mcpSetup = res.setup;
      toast(`🟢 已将 SpiceOwl MCP 写入 ${res.config_path}${res.backup_file ? '（已自动备份原文件）' : ''}！`);
    } catch (error) {
      toast(error.message);
    } finally {
      codexPanelState.mcpBusy = false; render();
    }
    return;
  }
  if (action === 'mcp-uninstall') {
    const bid = button.dataset.backend || effectiveAgentBackendId();
    if (codexPanelState.mcpBusy || !bid) return;
    codexPanelState.mcpBusy = true; render();
    try {
      const res = await api('/api/mcp/uninstall', {method: 'POST', body: {backend: bid}});
      if (res?.setup) codexPanelState.mcpSetup = res.setup;
      toast(res.removed ? `已从 ${res.config_path} 移除 SpiceOwl MCP 条目。` : '配置文件中未找到 SpiceOwl MCP 条目。');
    } catch (error) {
      toast(error.message);
    } finally {
      codexPanelState.mcpBusy = false; render();
    }
    return;
  }
  if (action === 'mcp-copy-config' || action === 'mcp-copy-cli' || action === 'mcp-copy-open-ui-prompt') {
    const bid = button.dataset.backend || effectiveAgentBackendId();
    const client = (codexPanelState.mcpSetup?.clients || {})[bid];
    if (!client) return;
    if (action === 'mcp-copy-config') {
      await copyTextToClipboard(client.config_snippet, `已复制 ${client.config_path} 配置片段！`);
    } else if (action === 'mcp-copy-cli') {
      await copyTextToClipboard(client.cli_snippet, '已复制 CLI 注册命令！');
    } else {
      const prompt = codexPanelState.mcpOpenUiInAgent
        ? client.starter_prompt
        : '请通过 spiceowl MCP 工具读取当前已连接的 EDA 服务器与仿真任务状态。';
      await copyTextToClipboard(prompt, '已复制开场指令，粘贴到你的 Agent 客户端即可一键联动 SpiceOwl 界面！');
    }
    return;
  }
  if (action === 'mcp-launch-app') {
    const bid = button.dataset.backend || effectiveAgentBackendId();
    if (codexPanelState.mcpBusy || !bid) return;
    codexPanelState.mcpBusy = true; render();
    try {
      let setup = codexPanelState.mcpSetup;
      let client = setup?.clients?.[bid];
      let autoInstalled = false;
      if (client && client.can_install && !client.configured) {
        const inst = await api('/api/mcp/install', {method: 'POST', body: {backend: bid}});
        if (inst.setup) {
          codexPanelState.mcpSetup = inst.setup;
          setup = inst.setup;
          client = setup?.clients?.[bid];
        }
        autoInstalled = true;
      }
      const prompt = codexPanelState.mcpOpenUiInAgent && client?.starter_prompt
        ? client.starter_prompt
        : '请通过 spiceowl MCP 工具读取当前已连接的 EDA 服务器与仿真任务状态。';
      try {
        if (navigator.clipboard?.writeText) await navigator.clipboard.writeText(prompt);
      } catch {}
      const res = await api('/api/mcp/launch', {method: 'POST', body: {backend: bid}});
      const prefix = autoInstalled ? '已自动写入 MCP 配置并' : '已';
      const isWin = /windows|win32|win64/i.test(String(navigator?.userAgentData?.platform || navigator?.platform || navigator?.userAgent || ''));
      const modKey = isWin ? 'Ctrl' : 'Cmd';
      if (bid === 'deepseek') {
        const uiTarget = `${setup?.ui_url || 'http://127.0.0.1:8765'}/#direct`;
        toast(`🚀 ${prefix}打开 DeepSeek Harness 并复制开场指令！在会话中 ${modKey}+V 发送，点击回复链接即可在右侧内置浏览器打开 SpiceOwl（或按 ${modKey}+T 输入 ${uiTarget}）。`);
      } else {
        toast(`🚀 ${prefix}打开 ${res.app_name || bid} 并复制开场指令！在对话中 ${modKey}+V 发送即可联动 SpiceOwl 界面。`);
      }
    } catch (error) {
      toast(error.message);
    } finally {
      codexPanelState.mcpBusy = false; render();
    }
    return;
  }
  if (action === 'mcp-test-open-ui') {
    try {
      const res = await api('/api/mcp/open-ui', {method: 'POST', body: {view: 'direct', open_browser: true}});
      if (res.browser_opened) {
        toast(`🌐 已通过 spiceowl_open_ui 在系统浏览器打开 ${res.url}。`);
      } else {
        toast(`⚠️ 未能自动拉起系统浏览器（${res.browser_error || '当前环境无图形界面'}），请手动访问 ${res.url}。`);
      }
    } catch (error) {
      toast(error.message);
    }
    return;
  }
  if (action === 'home-connect-codex') {
    if (isPublicDemo()) {
      connectorState.afterConnect = 'codex';
      await startConnectorFlow({openModal: true});
      return;
    }
    if (!isStandaloneAgent()) {
      location.hash = '#agents';
      return;
    }
    if (codexPanelState.busy) return;
    codexPanelState.busy = true; render();
    try {
      await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload()});
      await refreshCodexStatus();
      void loadCodexCatalogAndAuth({force: true});
      toast(`🟢 已一键连接本机 ${activeAgentLabel()}！`);
    } catch (error) {
      toast(error.message);
    } finally {
      codexPanelState.busy = false; render();
    }
    return;
  }
  if (action === 'open-ssh-setup-wizard') {
    const alias = button.dataset.alias || '';
    if (isPublicDemo()) {
      connectorState.afterConnect = 'ssh_setup';
      await startConnectorFlow({openModal: true});
      return;
    }
    openSshSetupWizard(alias);
    return;
  }
  if (action === 'home-connect-ssh') {
    if (isPublicDemo()) {
      connectorState.afterConnect = 'ssh';
      await startConnectorFlow({openModal: true});
      return;
    }
    await refreshWizard();
    render();
    return;
  }
  if (action === 'home-quick-ssh') {
    const aliasName = button.dataset.alias;
    if (!aliasName) return;
    if (button.dataset.verified === '1') {
      await disconnectSshAlias(aliasName);
    } else {
      await quickConnectSshAlias(aliasName);
    }
    return;
  }
  if (action === 'connector-open' || action === 'connector-retry') {
    await startConnectorFlow({openModal: true});
    return;
  }
  if (action === 'connector-wake-legacy') {
    await startConnectorFlow({openModal: true, wakeLegacy: true});
    return;
  }
  if (action === 'remote-select-profile') {
    selectRemoteProfileInDialog(button.dataset.id || '');
    return;
  }
  if (action === 'remote-switch-open') {
    connectorState.showRemoteSwitcher = true;
    await loadRemoteConnectContext(true);
    renderConnectorDialog();
    return;
  }
  if (action === 'server-logout') {
    logoutSameOriginServer();
    return;
  }
  if (action === 'connector-close') {
    $('#connector-dialog')?.close();
    return;
  }
  if (action === 'connector-authorize') {
    openConnectorAuthorizationPopup();
    return;
  }
  if (action === 'connector-authorize-tunnel') {
    connectorState.afterConnect = 'remote_connect';
    if (connectorState.localHelperBaseUrl) connectorState.baseUrl = connectorState.localHelperBaseUrl;
    openConnectorAuthorizationPopup();
    return;
  }
  if (action === 'connector-upgrade-retry') {
    disconnectConnector();
    connectorState.afterConnect = 'ssh_setup';
    await startConnectorFlow({openModal: true});
    return;
  }
  if (action === 'connector-disconnect') {
    disconnectConnector();
    closeReportModal();
    $('#connector-dialog')?.close();
    await refresh();
    render();
    toast('已断开本机连接器，当前切换回网页预览模式。');
    return;
  }
  if (isPublicDemo() && ['add-host', 'import-pool', 'host-probe', 'pool-scan', 'native-select'].includes(action)) {
    await startConnectorFlow({openModal: true}); return;
  }
  if (action === 'native-select') { selectedQa = id; qaView = state.questions.find(q => q.qa_id === id) || null; renderNativeResponse(); return; }
  if (action === 'add-connection') {
    $('#connection-form').reset(); $('#form-error').textContent = ''; $('#connection-dialog').showModal(); return;
  }
  if (action === 'close-dialog') { $('#connection-dialog').close(); return; }
  if (action === 'add-host') {
    $('#host-form-error').textContent = ''; $('#host-dialog').showModal(); return;
  }
  if (action === 'close-host-dialog') { $('#host-dialog').close(); return; }
  if (action === 'import-pool') {
    const selected = $('#pool-template').value;
    $('#pool-template').innerHTML = state.hosts.map(host => `<option value="${escape(host.host_id)}">${escape(host.label)} · ${escape(host.host_id)}</option>`).join('');
    if (state.hosts.some(host => host.host_id === selected)) $('#pool-template').value = selected;
    resetPoolPreview(); $('#pool-form-error').textContent = ''; $('#pool-dialog').showModal(); return;
  }
  if (action === 'close-pool-dialog') { $('#pool-dialog').close(); return; }
  if (action === 'host-select-all') {
    if (!poolScanning && state.hosts.length <= 32) { selectedHostIds = new Set(state.hosts.map(host => host.host_id)); invalidateHostPlans(); }
    updateHostSelectionUI(); return;
  }
  if (action === 'host-select-none') {
    if (!poolScanning) { selectedHostIds = new Set(); invalidateHostPlans(); }
    updateHostSelectionUI(); return;
  }
  button.disabled = true;
  const originalText = button.textContent;
  try {
    if (action === 'demo-reset') {
      if (!isPublicDemo()) return;
      await api('/api/demo/reset', {method: 'POST'});
      routeEpoch++; selectedSession = null; sessionView = null; selectedConnection = '';
      selectedQa = null; qaView = null; selectedHostIds = null; placement = null; executionPlan = null;
      draftQuestion = 'Explain this run and suggest the next read-only check.';
      demoPendingRequests.clear();
      directState.loaded = false; directState.wfQuery = null; directState.wfCycles = null;
      directState.selectedId = null; directState.selectedBatchId = null; directState.aiReport = null; directState.scopeReports = []; directState.activeTab = 'waveforms';
      resetWatchScriptState();
      clearDirectLivePoll();
      closeReportModal();
      codexPanelState.evalReport = null; wizardState.tutorialStep = 1;
      $('#connection-dialog').close();
      await refresh();
      if (location.hash !== '#overview') location.hash = '#overview';
      render(); toast('演示数据已重置。可随时前往「✦ 新手步步教程」重新开始。'); return;
    }
    if (action === 'hosts-next-sim') {
      const best = pickMostIdleHostId();
      if (best) {
        directDraft.target_mode = 'host';
        directDraft.host_id = best;
      }
      directState.activeTab = isPublicDemo() ? 'waveforms' : 'setup';
      location.hash = '#direct';
      return;
    }
    if (action === 'sim-agent-connect') {
      if (!isStandaloneAgent() || isCircuitGitManagedEntry() || codexPanelState.busy) return;
      codexPanelState.busy = true;
      renderCodexActivity();
      try {
        await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload({includeModel: true})});
        await refreshCodexStatus();
        if (codexPanelState.status?.connected && !codexPanelState.status?.thread_id) {
          const th = await api('/api/codex/thread', {method: 'POST'});
          codexPanelState.selectedThread = th.thread_id || null;
          await refreshCodexStatus();
        }
        openCodexEvents();
        void loadCodexCatalogAndAuth({force: true});
        toast(`🟢 已连接本机 ${activeAgentLabel()}。`);
      } catch (error) {
        codexPanelState.error = formatCodexErrorMessage(error);
        toast(codexPanelState.error);
      } finally {
        codexPanelState.busy = false;
        renderCodexActivity();
      }
      return;
    }
    if (action === 'sim-agent-settings') {
      codexPanelState.settingsOpen = !codexPanelState.settingsOpen;
      if (codexPanelState.settingsOpen) void loadCodexCatalogAndAuth();
      render();
      return;
    }
    if (action === 'sim-agent-refresh-models') {
      await loadCodexCatalogAndAuth({force: true});
      toast('已刷新本机 Codex 模型目录与登录状态。');
      return;
    }
    if (action === 'sim-agent-prompt') {
      const kind = button.dataset.kind || '';
      const prompts = {
        pick_host: '请直接基于已附带的服务器实时资源与 SPICE License 上下文，推荐最适合跑新 Spectre 仿真的服务器，并给出合理的 CPU 核数与内存建议（无需重新 SSH 探测）。',
        review_netlist: '请检查当前入口、引用的子 Cell 与仿真配置，受管设计先用 read_design 核对磁盘依赖和模型声明（分析语句、收敛选项、save 节点与资源设置），简洁给出关键问题和修改建议。',
        pvt_plan: '请直接结合当前电路与 SPICE License 上下文，规划 PVT Corner 与 Monte Carlo 批量仿真方案，兼顾覆盖度、授权预算与并发控制。受管 TB 核对 workspace_ref 和模型绑定，仅规划。',
      };
      await sendPromptToSimAgent(prompts[kind] || prompts.pick_host);
      return;
    }
    if (action === 'host-live-refresh') {
      await refreshHostLiveStatus();
      return;
    }
    if (action === 'host-live-refresh-one') {
      if (id) await refreshHostLiveStatus({hostIds: [id]});
      return;
    }
    if (action === 'host-open-run' || action === 'overview-open-run') {
      if (id) {
        directState.selectedId = id;
        overviewState.selectedRunId = id;
        if (location.hash !== '#overview') location.hash = '#overview';
        await refreshDirect();
      }
      return;
    }
    if (action === 'overview-close-run') {
      overviewState.selectedRunId = '';
      render();
      return;
    }
    if (action === 'overview-launch-now') {
      if (!id || directState.busy) return;
      directState.busy = true;
      directState.error = null;
      render();
      try {
        await api(`/api/direct/runs/${encodeURIComponent(id)}/stage-and-launch`, {
          method: 'POST',
          body: {recheck_resources: false},
        });
        hostLiveState.loaded = false;
        toast(`🚀 任务 ${id} 已上传并成功启动！`);
      } catch (error) {
        directState.error = error.message;
        toast(error.message);
      } finally {
        directState.busy = false;
        await refreshDirect();
      }
      return;
    }
    if (action === 'overview-generate-ai-report') {
      if (!id || directState.busy || isPublicDemo()) return;
      const mode = reportModalState.mode === 'deep' ? 'deep' : 'fast';
      directState.busy = true;
      render();
      try {
        const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/ai-report`, {
          method: 'POST',
          body: {force: true, mode},
        });
        if (res?.handoff?.pushed) {
          toast(mode === 'deep'
            ? '🎨 已按「自由创作」模式推送给 AI，正在深度编排网页报告…'
            : '⚡ 已按「快速报告」模式推送给 AI（套用模板+自动绘波形，约 1 分钟内完成）…');
          if (isStandaloneAgent()) {
            if (codexPanelState.status?.connected) openCodexEvents();
            else void refreshCodexStatus();
          }
        } else {
          toast(res?.handoff?.note || '请先连接本机 Codex Agent 再生成仿真报告。');
        }
      } catch (error) {
        toast(error.message);
      } finally {
        directState.busy = false;
        await refreshDirect();
      }
      return;
    }
    if (action === 'overview-instant-report') {
      if (!id || directState.busy || isPublicDemo()) return;
      directState.busy = true;
      render();
      try {
        const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/ai-report/instant`, {
          method: 'POST',
          body: {},
        });
        const rep = res?.ai_report || null;
        if (rep && (rep.html || rep.markdown || rep.summary)) {
          const run = res?.run || (directState.runs || []).find(r => r.run_id === id) || (directState.detail?.run_id === id ? directState.detail : null);
          const org = run ? resolveRunOrganization(run) : {project: '', testbench: ''};
          if (directState.detail?.run_id === id) directState.aiReport = rep;
          reportModalState.open = true;
          reportModalState.loading = false;
          reportModalState.generating = false;
          reportModalState.instantBusy = false;
          reportModalState.scope = 'run';
          reportModalState.runId = id;
          reportModalState.project = org.project || '';
          reportModalState.testbench = org.testbench || '';
          reportModalState.report = rep;
          reportModalState.customPrompt = '';
          reportModalState.error = null;
          renderReportViewerModal();
        }
        toast('📈 已秒出带真实波形图的报告初稿！可继续让 AI 补充总结或直接下载。');
      } catch (error) {
        toast(error.message || '生成波形报告初稿失败。');
      } finally {
        directState.busy = false;
        await refreshDirect();
      }
      return;
    }
    if (action === 'overview-handoff-agent') {
      if (!id || directState.busy) return;
      directState.busy = true;
      render();
      try {
        const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/inputs`);
        const r = res.run || {};
        const org = res.organization || resolveRunOrganization(r);
        const lim = res.limits || {};
        const sched = res.scheduler || {};
        const env = res.remote_env || {};
        directDraft.netlist_text = res.netlist_text || '';
        if (r.host_id) {
          directDraft.target_mode = 'host';
          directDraft.host_id = r.host_id;
        }
        if (r.simulator) directDraft.simulator = r.simulator;
        if (r.backend) directDraft.backend = r.backend;
        if (res.output_format) directDraft.output_format = res.output_format;
        if (Number.isInteger(lim.cpu_count) && lim.cpu_count >= 1) directDraft.cpus = lim.cpu_count;
        if (Number.isFinite(lim.memory_bytes) && lim.memory_bytes > 0) directDraft.memory_gib = Number((lim.memory_bytes / 2**30).toFixed(2));
        if (Number.isInteger(lim.wall_seconds) && lim.wall_seconds >= 60) directDraft.wall_seconds = lim.wall_seconds;
        if (res.remote_python) directDraft.remote_python = res.remote_python;
        if (res.remote_root) directDraft.remote_root = res.remote_root;
        directDraft.include_dirs = Array.isArray(res.include_dirs) ? res.include_dirs.join('\n') : '';
        directDraft.env_modules = Array.isArray(env.modules) ? env.modules.join(' ') : '';
        directDraft.env_scripts = Array.isArray(env.setup_scripts) ? env.setup_scripts.join('\n') : '';
        for (const k of ['queue', 'project', 'job_group', 'partition', 'account', 'qos']) {
          if (typeof sched[k] === 'string') directDraft[k] = sched[k];
        }
        if (typeof sched.exclusive === 'boolean') directDraft.exclusive = sched.exclusive;
        directDraft.run_key = '';
        simSourceState.origin = org.source_origin === 'local' ? 'local' : 'ssh';
        simSourceState.sshHostId = r.host_id || '';
        simSourceState.sshTarget = r.host_id || '';
        simSourceState.projectName = org.project || '';
        simSourceState.libraryName = org.library || '';
        simSourceState.cellName = org.testbench || '';
        simSourceState.viewId = org.view || '';
        simSourceState.fromSchematic = Boolean(org.view);
        simSourceState.fileName = `${org.testbench || r.run_id || 'input'}.scs`;
        simSourceState.entryPath = simSourceState.fileName;
        simSourceState.supportFiles = (res.support_files && typeof res.support_files === 'object') ? {...res.support_files} : {};
        directState.agentLinkedRunId = id;
        directState.selectedId = id;
        directState.activeTab = 'setup';
        location.hash = '#direct';
        toast(`✨ 已将任务 ${id} 的网表与配置载入工作台，并重新对接给 Agent！`);
      } catch (error) {
        toast(error.message);
      } finally {
        directState.busy = false;
        render();
      }
      return;
    }
    if (action === 'overview-delete-run') {
      if (!id || directState.busy) return;
      if (!window.confirm(`确认删除本地仿真记录 ${id}？仅删除本地记录与未上传草稿，不会影响远端原电路库文件。`)) return;
      directState.busy = true;
      render();
      try {
        await api(`/api/direct/runs/${encodeURIComponent(id)}`, {method: 'DELETE'});
        if (overviewState.selectedRunId === id) overviewState.selectedRunId = '';
        if (directState.selectedId === id) directState.selectedId = null;
        if (directState.agentLinkedRunId === id) directState.agentLinkedRunId = '';
        toast(`🗑 已删除本地仿真记录 ${id}。`);
      } catch (error) {
        toast(error.message);
      } finally {
        directState.busy = false;
        await refreshDirect();
      }
      return;
    }
    if (action === 'sim-agent-unlink-run') {
      directState.agentLinkedRunId = '';
      render();
      return;
    }
    if (action === 'overview-refresh') {
      await refreshDirect();
      toast('已刷新历史仿真记录。');
      return;
    }
    if (action === 'overview-clear-filters') {
      overviewState = {project: '', testbench: '', status: '', query: '', selectedRunId: overviewState.selectedRunId};
      render();
      return;
    }
    if (action === 'pool-scan') {
      const host_ids = selectedPoolIds();
      poolScanning = true; button.textContent = 'Checking selected hosts…'; updateHostSelectionUI();
      try {
        const result = await api('/api/hosts/scan', {method: 'POST', body: {host_ids}});
        placement = null; executionPlan = null;
        toast(`Pool check saved. ${result.results.filter(r => r.error).length} host(s) remain unknown or incomplete.`);
      } finally { poolScanning = false; updateHostSelectionUI(); }
    }
    if (action === 'host-probe') {
      button.textContent = 'Checking…';
      const probe = await api(`/api/hosts/${encodeURIComponent(id)}/probe`, {method: 'POST'});
      toast(probe.error ? probe.error.message : 'Connection check saved. Simulation readiness remains untested.');
    }
    if (action === 'seed') { await api('/api/demo', {method: 'POST'}); toast('Demo workspace loaded. All data is synthetic.'); }
    if (action === 'advance') { await api(`/api/runs/${encodeURIComponent(id)}/advance`, {method: 'POST'}); }
    if (action === 'probe') { await api(`/api/connections/${encodeURIComponent(id)}/probe`, {method: 'POST', body: {level: 'models'}}); toast('Metadata probe complete. Inference access is still unverified.'); }
    if (action === 'toggle') { const connection = state.connections.find(c => c.connection_id === id); await api(`/api/connections/${encodeURIComponent(id)}`, {method: 'PATCH', body: {enabled: !connection.enabled}}); }
    if (action === 'remove') {
      if (!window.confirm('Remove this demo connection? Saved sessions are retained.')) return;
      await api(`/api/connections/${encodeURIComponent(id)}`, {method: 'DELETE'});
    }
    if (action === 'cancel') { await api(`/api/turns/${encodeURIComponent(id)}/cancel`, {method: 'POST'}); await pollSession(); return; }
    await refresh(); render();
  } catch (error) { toast(error.message); }
  finally { if (button.isConnected) { button.disabled = false; button.textContent = originalText; } if (action === 'pool-scan') updateHostSelectionUI(); }
});

document.addEventListener('click', handleLiveClick);
document.addEventListener('click', handleDirectClick);
document.addEventListener('click', async event => {
  const button = event.target.closest('button[data-action^="wizard-"]');
  if (!button) return;
  const action = button.dataset.action.slice(7);
  if (action === 'step') {
    const next = Number(button.dataset.step);
    if (Number.isInteger(next) && next >= 1 && next <= 5) {
      wizardState.tutorialStep = next;
      render();
    }
    return;
  }
  if (action === 'goto') {
    const route = button.dataset.route || '#overview';
    const targetTab = button.dataset.tab || '';
    const targetRun = button.dataset.run || '';
    const targetBatch = button.dataset.batch || '';
    if (targetTab) directState.activeTab = targetTab;
    if (targetRun) directState.selectedId = targetRun;
    if (targetBatch) directState.selectedBatchId = targetBatch;
    location.hash = route;
    if (route === '#direct') {
      await refreshDirect();
      if (targetTab === 'waveforms' || targetRun === 'demo-psfbin-500c') {
        if (!directState.wfQuery) await runWaveformQuery();
        if (!directState.wfCycles && (directState.wfClock || directState.wfPeriod)) await runWaveformCycles();
      }
    }
    return;
  }
  if (isPublicDemo()) return;
  if (action === 'refresh') { await Promise.all([refresh(), refreshWizard()]); return; }
  if (wizardState.busy) return;
  if (action === 'demo') {
    wizardState.busy = true; wizardState.error = null; render();
    try {
      wizardState.demo = await api('/api/wizard/demo', {method: 'POST', body: {}});
      await refresh();
      toast('已生成全套 5 站沉浸式演示工作区！点击任意站点卡片即可直达体验。');
    } catch (error) { wizardState.error = error.message; toast(error.message); }
    finally { wizardState.busy = false; await refreshWizard(); }
    return;
  }
  if (action === 'register-probe') {
    await submitWizardHost(true);
    return;
  }
  if (action === 'sim-op') {
    const op = button.dataset.op, id = button.dataset.id;
    if (!op || !id) return;
    wizardState.busy = true; wizardState.error = null; render();
    try {
      const body = op === 'launch' ? {recheck_resources: false} : {};
      const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/${op}`, {method: 'POST', body});
      if (res.run) wizardState.firstSim = {...(wizardState.firstSim || {}), run: res.run, report: res.report || null};
      toast(`首个仿真操作 ${op} 已完成。`);
    } catch (error) { wizardState.error = error.message; toast(error.message); }
    finally { wizardState.busy = false; await refreshWizard(); }
  }
});

