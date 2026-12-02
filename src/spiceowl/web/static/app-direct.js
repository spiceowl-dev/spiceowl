'use strict';
/* SpiceOwl Web — Direct simulation refresh, watch scripts, reports, Markdown, and Agent setup. */
function renderLocalEdaOnboardingPanel() {
  const st = wizardState.status;
  const aliases = st?.ssh_aliases || [];
  const hosts = st?.workspace?.hosts || state.hosts || [];
  const templates = st?.templates || [];
  const activeTpl = templates.find(t => t.id === wizardDraft.template_id) || templates[0] || null;
  const fRun = wizardState.firstSim?.run || null;
  const selHostId = wizardDraft.selected_host_id || hosts[0]?.host_id || '';
  const fTerminal = fRun && ['simulator_complete_pending_measurements', 'simulator_failed', 'job_setup_failed', 'input_hash_failure'].includes(fRun.state);

  let html = `<section class="panel wizard-eda-panel">`;
  html += `<div class="wizard-step-block"><h3>跑一条零 PDK 烟雾仿真（1-3 秒验证远端仿真器）</h3><form id="wizard-first-sim-form"><div class="direct-grid"><label>目标服务器<select id="wiz-target-host" ${hosts.length ? '' : 'disabled'}>${hosts.length ? hosts.map(h => `<option value="${escape(h.host_id)}" ${h.host_id === selHostId ? 'selected' : ''}>${escape(h.label)}${h.last_probe?.identity?.verified ? ' · 已就绪 ✓' : ''}</option>`).join('') : '<option value="">请先点击上方服务器完成连通</option>'}</select></label><label>执行方式<select id="wiz-backend"><option value="ssh_direct" ${wizardDraft.backend === 'ssh_direct' ? 'selected' : ''}>SSH 直连工作站</option><option value="lsf" ${wizardDraft.backend === 'lsf' ? 'selected' : ''}>LSF 集群 (bsub)</option><option value="slurm" ${wizardDraft.backend === 'slurm' ? 'selected' : ''}>Slurm 集群 (sbatch)</option></select></label><label>烟雾网表<select id="wiz-template">${templates.map(t => `<option value="${escape(t.id)}" ${t.id === wizardDraft.template_id ? 'selected' : ''}>${escape(t.title)}</option>`).join('')}<option value="custom" ${wizardDraft.template_id === 'custom' ? 'selected' : ''}>自定义粘贴网表 (.scs / .sp)</option></select></label>${wizardDraft.backend === 'lsf' ? `<label>LSF Queue<input id="wiz-queue" value="${escape(wizardDraft.queue)}" required placeholder="analog_short"></label>` : wizardDraft.backend === 'slurm' ? `<label>Slurm Partition<input id="wiz-partition" value="${escape(wizardDraft.partition)}" required placeholder="sim_compute"></label>` : `<label>远端目录<input id="wiz-remote-root" value="${escape(wizardDraft.remote_root)}" placeholder=".spiceowl-runs"></label>`}</div>${wizardDraft.template_id === 'custom' ? `<textarea id="wiz-custom-netlist" class="direct-netlist" placeholder="在此粘贴你的 Spectre 或 ngspice 网表…">${escape(wizardDraft.custom_netlist)}</textarea>` : (activeTpl ? `<p class="subtle-note">${escape(activeTpl.description)}</p>` : '')}<div class="direct-actions"><button type="submit" class="button primary small" ${wizardState.busy || !hosts.length ? 'disabled' : ''}>准备烟雾仿真 (Prepare)</button></div></form>`;
  if (fRun) {
    html += `<div class="direct-rec-card" style="margin-top:10px"><div class="section-title"><strong><code>${escape(fRun.run_id)}</code>（${escape(fRun.host_id)} · ${escape(fRun.simulator)}）</strong>${directRunChip(fRun)}</div><div class="direct-actions"><button type="button" class="button secondary small" data-action="wizard-sim-op" data-op="stage" data-id="${escape(fRun.run_id)}" ${wizardState.busy || !['prepared', 'stage_incomplete'].includes(fRun.state) ? 'disabled' : ''}>① 上传</button><button type="button" class="button primary small" data-action="wizard-sim-op" data-op="launch" data-id="${escape(fRun.run_id)}" ${wizardState.busy || fRun.state !== 'staged' || fRun.dispatch_claimed ? 'disabled' : ''}>② 启动</button><button type="button" class="button secondary small" data-action="wizard-sim-op" data-op="status" data-id="${escape(fRun.run_id)}" ${wizardState.busy || fRun.state === 'prepared' ? 'disabled' : ''}>③ 状态</button><button type="button" class="button primary small" data-action="wizard-sim-op" data-op="collect" data-id="${escape(fRun.run_id)}" ${wizardState.busy || !fTerminal || fRun.collection_phase === 'complete' ? 'disabled' : ''}>④ 收集波形</button><button type="button" class="button secondary small" data-action="wizard-goto" data-route="#direct" data-tab="runs" data-run="${escape(fRun.run_id)}" data-batch="">查看完整报告 →</button></div>${fRun.last_error ? `<p class="error-text">${escape(fRun.last_error.message || fRun.last_error.code)}</p>` : ''}</div>`;
  }
  html += `</div>`;
  html += `<details class="host-form-details"><summary>高级：手动覆盖远端身份或自定义仿真器绝对路径</summary><form id="wizard-host-form" style="margin-top:10px"><div class="direct-grid">${aliases.length ? `<label class="direct-wide">SSH 别名<select id="wiz-alias-pick"><option value="">— 选择别名 —</option>${aliases.map(a => `<option value="${escape(a.alias)}" ${a.alias === wizardDraft.alias_pick ? 'selected' : ''}>${escape(a.alias)}</option>`).join('')}</select></label>` : ''}<label>SSH 别名<input id="wiz-ssh-target" value="${escape(wizardDraft.ssh_target)}" required placeholder="eda-sim"></label><label>服务器 ID<input id="wiz-host-id" value="${escape(wizardDraft.host_id)}" required pattern="[A-Za-z0-9][A-Za-z0-9_\\-]*" placeholder="eda-sim-01"></label><label>远端 hostname<input id="wiz-expected-host" value="${escape(wizardDraft.expected_host)}" required placeholder="sim-node-01"></label><label>远端用户名<input id="wiz-expected-user" value="${escape(wizardDraft.expected_user)}" required placeholder="your_user"></label><label>仿真器<select id="wiz-simulator"><option value="spectre" ${wizardDraft.simulator === 'spectre' ? 'selected' : ''}>Cadence Spectre</option><option value="ngspice" ${wizardDraft.simulator === 'ngspice' ? 'selected' : ''}>ngspice</option></select></label><label>仿真器绝对路径（可选）<input id="wiz-sim-exe" value="${escape(wizardDraft.simulator_executable)}" placeholder="/opt/cadence/tools/bin/spectre"></label></div><div class="direct-actions"><button type="submit" class="button secondary small" data-probe="0" ${wizardState.busy ? 'disabled' : ''}>仅保存</button><button type="button" class="button primary small" data-action="wizard-register-probe" ${wizardState.busy ? 'disabled' : ''}>保存并校验</button></div></form></details>`;
  html += `</section>`;
  return html;
}

function clearDirectLivePoll() {
  if (directState.directPollTimer !== null) {
    if (typeof clearInterval === 'function') clearInterval(directState.directPollTimer);
    directState.directPollTimer = null;
  }
}

function hasActiveDirectRuns() {
  return (directState.runs || []).some(r =>
    r && (
      ['submitted', 'running_observed', 'launch_outcome_unknown'].includes(r.state)
      || (r.state === 'simulator_complete_pending_measurements' && r.collection_phase !== 'complete')
    )
  );
}

async function pollDirectRunsSilently() {
  if (isPublicDemo()) {
    clearDirectLivePoll();
    return;
  }
  const curHash = typeof location === 'object' && location ? (location.hash || '') : '';
  if (!['#overview', '#direct', '#hosts', ''].includes(curHash)) {
    clearDirectLivePoll();
    return;
  }
  if (document.hidden || directState.loading || directState.busy || directState.directPollInFlight) return;
  directState.directPollInFlight = true;
  try {
    const data = await api('/api/direct/runs');
    directState.runs = Array.isArray(data.runs) ? data.runs : [];
    directState.scopeReports = Array.isArray(data.scope_reports) ? data.scope_reports : [];
    directState.monitor = data.monitor || null;
    directState.error = null;
    if ($('#direct-count')) $('#direct-count').textContent = directState.runs.length;
    if (curHash === '#overview' && overviewState.selectedRunId && directState.runs.some(r => r.run_id === overviewState.selectedRunId)) {
      directState.selectedId = overviewState.selectedRunId;
      const detail = await api(`/api/direct/runs/${encodeURIComponent(overviewState.selectedRunId)}`);
      directState.detail = detail.run;
      directState.report = detail.report || null;
      directState.aiReport = detail.ai_report || null;
      directState.wfIndex = detail.waveforms || null;
    }
    renderSidebarRecentRuns();
    const activeEl = document.activeElement;
    const activeTag = String(activeEl?.tagName || '').toUpperCase();
    const activeId = String(activeEl?.id || '');
    const editingWatch = ['watch-script-editor', 'watch-script-ai-input', 'watch-script-test-log', 'watch-script-test-scenario'].includes(activeId)
      || Boolean(activeEl?.closest?.('#watch-script-ai-form, .watch-studio-card'));
    const editingField = ['INPUT', 'TEXTAREA', 'SELECT'].includes(activeTag)
      || editingWatch
      || (curHash === '#direct' && directState.activeTab === 'recovery' && watchScriptState.dirty);
    if (!editingField && ['#overview', '#direct'].includes(curHash)) {
      render();
    }
  } catch { /* silent background poll */ }
  finally {
    directState.directPollInFlight = false;
    syncDirectLivePoll();
  }
}

function syncDirectLivePoll() {
  if (isPublicDemo() || typeof setInterval !== 'function') {
    clearDirectLivePoll();
    return;
  }
  const curHash = typeof location === 'object' && location ? (location.hash || '') : '';
  const activePage = ['#overview', '#direct', '#hosts', ''].includes(curHash);
  if (activePage && hasActiveDirectRuns()) {
    if (directState.directPollTimer === null) {
      const handle = setInterval(() => {
        void pollDirectRunsSilently();
      }, 4000);
      directState.directPollTimer = handle !== undefined ? handle : 0;
    }
  } else {
    clearDirectLivePoll();
  }
}

async function refreshDirect() {
  if (isPublicDemo()) {
    directState.loaded = true;
    if ($('#direct-count')) $('#direct-count').textContent = '0';
    return;
  }
  if (directState.loading) {
    directState.pendingRefresh = true;
    return;
  }
  directState.loading = true;
  directState.pendingRefresh = false;
  let shouldAutoPlotWf = false;
  try {
    const data = await api('/api/direct/runs');
    directState.runs = Array.isArray(data.runs) ? data.runs : [];
    directState.scopeReports = Array.isArray(data.scope_reports) ? data.scope_reports : [];
    directState.monitor = data.monitor || null;
    directState.error = null;
    if ($('#direct-count')) $('#direct-count').textContent = directState.runs.length;
    if (location.hash === '#overview' && overviewState.selectedRunId && directState.runs.some(r => r.run_id === overviewState.selectedRunId)) {
      directState.selectedId = overviewState.selectedRunId;
    } else if (!directState.selectedId || !directState.runs.some(r => r.run_id === directState.selectedId)) {
      const wfRun = directState.runs.find(r => r.run_id === 'demo-psfbin-500c');
      directState.selectedId = (directState.activeTab === 'waveforms' && wfRun) ? wfRun.run_id : (directState.runs[0]?.run_id || null);
    }
    const prevRunId = directState.detail?.run_id || null;
    if (directState.selectedId) {
      const detail = await api(`/api/direct/runs/${encodeURIComponent(directState.selectedId)}`);
      directState.detail = detail.run;
      directState.report = detail.report || null;
      directState.aiReport = detail.ai_report || null;
      directState.wfIndex = detail.waveforms || null;
      syncWaveformSelection(prevRunId !== directState.selectedId);
      if (directState.activeTab === 'waveforms' && directState.wfIndex?.datasets?.length && !directState.wfQuery) {
        shouldAutoPlotWf = true;
      }
    } else {
      directState.detail = null;
      directState.report = null;
      directState.aiReport = null;
      directState.wfIndex = null;
      syncWaveformSelection(true);
    }
    const qParams = new URLSearchParams();
    if (directState.recoveryQuery.trim()) qParams.set('q', directState.recoveryQuery.trim());
    if (directState.recoveryOutcome) qParams.set('outcome', directState.recoveryOutcome);
    const qs = qParams.toString();
    const recList = await api('/api/direct/recovery-reports' + (qs ? '?' + qs : ''));
    directState.recoveryReports = Array.isArray(recList.reports) ? recList.reports : [];
    if (directState.selectedRecoveryId && !directState.recoveryReports.some(r => r.root_run_id === directState.selectedRecoveryId)) {
      directState.selectedRecoveryId = directState.recoveryReports[0]?.root_run_id || null;
    } else if (!directState.selectedRecoveryId && directState.recoveryReports.length) {
      directState.selectedRecoveryId = directState.recoveryReports[0].root_run_id;
    }
    if (directState.selectedRecoveryId) {
      directState.recoveryDetail = await api(`/api/direct/recovery-reports/${encodeURIComponent(directState.selectedRecoveryId)}`);
    } else {
      directState.recoveryDetail = null;
    }
    const bList = await api('/api/direct/batches');
    directState.batches = Array.isArray(bList.batches) ? bList.batches : [];
    if (directState.selectedBatchId && !directState.batches.some(b => b.batch_id === directState.selectedBatchId)) {
      directState.selectedBatchId = directState.batches[0]?.batch_id || null;
    } else if (!directState.selectedBatchId && directState.batches.length) {
      directState.selectedBatchId = directState.batches[0].batch_id;
    }
    if (directState.selectedBatchId) {
      directState.batchDetail = await api(`/api/direct/batches/${encodeURIComponent(directState.selectedBatchId)}`);
      const mKeys = Object.keys(directState.batchDetail?.summary?.metric_stats || {});
      if (!mKeys.includes(directState.batchMetric)) directState.batchMetric = mKeys[0] || '';
    } else {
      directState.batchDetail = null;
      directState.batchMetric = '';
    }
    try {
      const wData = await api('/api/direct/watch-events');
      directState.watchEvents = Array.isArray(wData.events) ? wData.events : [];
      directState.watchPolicy = wData.policy || null;
      directState.watchAgentConnected = Boolean(wData.agent_connected);
      directState.watchAgentState = wData.agent_state || 'disconnected';
    } catch {
      directState.watchEvents = [];
    }
    await loadCircuitGitEntryFromServer();
  } catch (error) {
    directState.error = error.message;
  } finally {
    directState.loaded = true;
    directState.loading = false;
    renderSidebarRecentRuns();
    syncDirectLivePoll();
    if (location.hash === '#direct' || location.hash === '#overview') render();
    if (directState.pendingRefresh) {
      directState.pendingRefresh = false;
      void refreshDirect();
    }
  }
  if (shouldAutoPlotWf && location.hash === '#direct') {
    await runWaveformQuery();
    if (directState.wfClock || directState.wfPeriod) await runWaveformCycles();
  }
}

function recoveryOutcomeChip(outcome) {
  const map = {
    recovered: ['已自动恢复', 'green'],
    completed_first_try: ['首次即成功', 'green'],
    in_progress: ['恢复执行中', 'blue'],
    exhausted: ['预算耗尽停止', 'amber'],
    not_recoverable: ['不可自动恢复', ''],
    policy_disabled: ['未开启恢复', ''],
  };
  const [label, color] = map[outcome] || [title(outcome), ''];
  return chip(label, color);
}

function normalizeWatchRules(rules) {
  if (!Array.isArray(rules)) return [];
  return rules.map(item => {
    if (typeof item === 'string') return {name: item, doc: ''};
    if (item && typeof item === 'object') {
      return {
        name: String(item.name || item.id || item.rule || ''),
        doc: String(item.doc || item.description || item.summary || ''),
      };
    }
    return {name: '', doc: ''};
  }).filter(item => item.name);
}

function watchScriptSourceLabel(script) {
  if (!script) return '加载中…';
  const src = String(script.source || '').toLowerCase();
  if (script.is_default || src === 'default' || src === 'template' || src === 'reset') return '默认模板';
  if (src === 'ai' || src === 'agent' || src === 'ai_edit' || src === 'codex' || src === 'mcp') return 'AI 定制';
  if (src === 'manual' || src === 'user' || src === 'web' || src === 'editor' || src === 'ui') return '手动编辑';
  return script.source || '已自定义';
}

async function refreshWatchScript({force = false} = {}) {
  if (isPublicDemo()) return null;
  if (watchScriptState.loading) {
    if (force) watchScriptPendingForce = true;
    return null;
  }
  if (watchScriptState.loaded && !force) return watchScriptState.script;
  watchScriptState.loading = true;
  watchScriptState.error = null;
  try {
    const data = await api('/api/direct/watch-script');
    const script = data?.script || null;
    watchScriptState.script = script;
    if (script && typeof script.code === 'string' && (force || !watchScriptState.dirty || !watchScriptState.loaded)) {
      watchScriptState.draftCode = script.code;
      watchScriptState.dirty = false;
    }
    watchScriptState.loaded = true;
    return script;
  } catch (error) {
    watchScriptState.error = error.message || '读取 night_watch.py 失败。';
    return null;
  } finally {
    watchScriptState.loading = false;
    const shouldReRun = watchScriptPendingForce;
    watchScriptPendingForce = false;
    if (location.hash === '#direct' && directState.activeTab === 'recovery') {
      const activeId = String(document.activeElement?.id || '');
      if (activeId !== 'watch-script-editor' || force) {
        render();
      }
    }
    if (shouldReRun) {
      void refreshWatchScript({force: true});
    }
  }
}

async function saveWatchScript() {
  if (isPublicDemo() || watchScriptState.saving || watchScriptState.loading) return;
  const code = typeof watchScriptState.draftCode === 'string' ? watchScriptState.draftCode : (watchScriptState.script?.code || '');
  watchScriptState.saving = true;
  watchScriptState.error = null;
  render();
  try {
    const res = await api('/api/direct/watch-script', {
      method: 'PUT',
      body: {code, note: '网页编辑器手动保存'},
    });
    const script = res?.script || null;
    watchScriptState.script = script;
    if (script && typeof script.code === 'string') {
      watchScriptState.draftCode = script.code;
    }
    watchScriptState.dirty = false;
    watchScriptState.loaded = true;
    if (script && script.valid === false) {
      toast(`⚠ 脚本已保存，但检测到语法错误：${script.syntax_error || '请检查 Python 语法'}`);
    } else {
      toast('💾 已保存 night_watch.py 夜间值守脚本！');
    }
  } catch (error) {
    watchScriptState.error = error.message || '保存脚本失败。';
    toast(watchScriptState.error);
  } finally {
    watchScriptState.saving = false;
    render();
  }
}

async function toggleWatchScriptEnabled() {
  if (isPublicDemo() || watchScriptState.saving || watchScriptState.loading) return;
  const currentConfig = watchScriptState.script?.config && typeof watchScriptState.script.config === 'object'
    ? watchScriptState.script.config
    : {};
  const nextEnabled = currentConfig.enabled === false;
  watchScriptState.saving = true;
  watchScriptState.error = null;
  render();
  try {
    const res = await api('/api/direct/watch-script/config', {
      method: 'POST',
      body: {
        enabled: nextEnabled,
        note: nextEnabled ? '网页一键开启夜间值守' : '网页一键暂停夜间值守',
      },
    });
    const script = res?.script || null;
    if (script) {
      watchScriptState.script = script;
      watchScriptState.draftCode = script.code || '';
      watchScriptState.dirty = false;
      watchScriptState.loaded = true;
    }
    if (res?.policy) {
      watchState.policy = res.policy;
    }
    toast(nextEnabled ? '▶ 已开启夜间值守（脚本与运行策略已同步）' : '⏸ 已暂停夜间值守（脚本与运行策略已同步）');
  } catch (error) {
    watchScriptState.error = error.message || '切换夜间值守开关失败。';
    toast(watchScriptState.error);
  } finally {
    watchScriptState.saving = false;
    render();
  }
}

async function resetWatchScriptToDefault() {
  if (isPublicDemo() || watchScriptState.saving || watchScriptState.loading) return;
  if (typeof window.confirm === 'function' && !window.confirm('确认将 night_watch.py 恢复为默认内置模板？当前自定义修改将被覆盖。')) return;
  watchScriptState.saving = true;
  watchScriptState.error = null;
  render();
  try {
    const res = await api('/api/direct/watch-script', {
      method: 'PUT',
      body: {reset: true},
    });
    const script = res?.script || null;
    watchScriptState.script = script;
    watchScriptState.draftCode = script?.code || '';
    watchScriptState.dirty = false;
    watchScriptState.loaded = true;
    watchScriptState.testResult = null;
    toast('↺ 已恢复为默认 night_watch.py 夜间值守脚本模板。');
  } catch (error) {
    watchScriptState.error = error.message || '恢复默认脚本失败。';
    toast(watchScriptState.error);
  } finally {
    watchScriptState.saving = false;
    render();
  }
}

async function runWatchScriptTest() {
  if (isPublicDemo() || watchScriptState.testing || watchScriptState.loading) return;
  watchScriptState.testing = true;
  watchScriptState.error = null;
  render();
  try {
    const code = watchScriptState.draftCode || watchScriptState.script?.code || '';
    const body = {code};
    if (watchScriptState.testRunId) {
      body.run_id = watchScriptState.testRunId;
      body.scenario = watchScriptState.testScenario || 'unknown_bug';
    } else {
      body.scenario = watchScriptState.testScenario || 'queue_timeout';
    }
    const excerpt = String(watchScriptState.testLogExcerpt || '').trim();
    if (excerpt) body.log_excerpt = excerpt;
    const res = await api('/api/direct/watch-script/test', {method: 'POST', body});
    watchScriptState.testResult = res?.test_result || res || null;
    if (watchScriptState.testResult?.ok) {
      const ruleName = watchScriptState.testResult?.decision?.rule || '默认兜底';
      const actionName = watchScriptState.testResult?.decision?.action || '—';
      toast(`▶ 试运行通过：命中 ${ruleName} → ${actionName}`);
    } else {
      toast('⚠ 试运行发现异常，请查看下方诊断输出。');
    }
  } catch (error) {
    watchScriptState.error = error.message || '试运行脚本失败。';
    toast(watchScriptState.error);
  } finally {
    watchScriptState.testing = false;
    render();
  }
}

async function submitWatchScriptAiEdit() {
  if (isPublicDemo() || watchScriptState.aiBusy) return;
  const inputEl = $('#watch-script-ai-input');
  const instruction = String(watchScriptState.aiPrompt || inputEl?.value || '').trim();
  if (!instruction) {
    toast('请先输入你希望 AI 修改或新增的夜间值守规则说明。');
    if (inputEl) inputEl.focus();
    return;
  }
  watchScriptState.aiPrompt = instruction;
  watchScriptState.aiBusy = true;
  watchScriptState.error = null;
  render();
  try {
    const body = {instruction};
    if (watchScriptState.testRunId) body.run_id = watchScriptState.testRunId;
    const res = await api('/api/direct/watch-script/ai-edit', {method: 'POST', body});
    if (isStandaloneAgent()) {
      if (!codexPanelState.status?.connected) void refreshCodexStatus();
      else openCodexEvents();
    }
    const handoff = res?.handoff || {};
    if (handoff.pushed === false) {
      if (isCircuitGitEmbedded() && notifyCircuitGitParent('spiceowl.circuitgit.ask_agent', {
        kind: 'watch_script',
        prompt: `请按 SpiceOwl night_watch.py 规范修改夜间值守规则：${instruction}`,
        run_id: watchScriptState.testRunId || null,
      })) {
        watchScriptState.aiPrompt = '';
        toast('✨ 已将夜间值守规则修改请求交由 CircuitGit AI 助手处理。');
      } else {
        toast(handoff.note || '当前未检测到已连接的 Agent，请先在首页连接本机 Codex Agent 后重试。');
      }
    } else {
      watchScriptState.aiPrompt = '';
      toast('✨ 已推送给 AI，正在按 spiceowl-night-watch 规范编辑并试运行 night_watch.py…');
    }
  } catch (error) {
    watchScriptState.error = error.message || '推送 AI 修改请求失败。';
    toast(watchScriptState.error);
  } finally {
    watchScriptState.aiBusy = false;
    render();
  }
}

function renderWatchTestResult(tr) {
  if (!tr || typeof tr !== 'object') return '';
  const ok = Boolean(tr.ok);
  const dec = (tr.decision && typeof tr.decision === 'object') ? tr.decision : null;
  const durationLabel = Number.isFinite(Number(tr.duration_ms)) ? `${Number(tr.duration_ms).toFixed(1)} ms` : '';
  const ruleLabel = dec?.rule || dec?.matched_rule || '—';
  const actionLabel = dec?.action || '—';
  const reasonText = dec?.reason || dec?.summary || '';
  const overrides = dec?.overrides && typeof dec.overrides === 'object' && Object.keys(dec.overrides).length ? dec.overrides : null;
  const completedHook = tr.completed_hook && typeof tr.completed_hook === 'object' && Object.keys(tr.completed_hook).length ? tr.completed_hook : null;
  const actionTone = ['resubmit', 'retry', 'migrate', 'scale_memory', 'auto_recover'].some(k => String(actionLabel).includes(k))
    ? 'green'
    : ['handoff', 'notify', 'agent', 'pause', 'review'].some(k => String(actionLabel).includes(k))
    ? 'amber'
    : 'blue';
  return `
    <div class="watch-test-result ${ok ? 'is-ok' : 'is-fail'}" role="status">
      <div class="watch-test-result-head">
        <div class="watch-test-result-badges">
          ${ok ? chip('试运行通过 · Dry-Run OK', 'green') : chip('试运行失败 · Dry-Run Error', 'red')}
          ${tr.scenario ? `<span class="chip">场景：${escape(tr.scenario)}</span>` : ''}
          ${durationLabel ? `<span class="subtle-note">耗时 ${escape(durationLabel)}</span>` : ''}
        </div>
        ${dec ? `<span class="chip ${actionTone}">决策：${escape(actionLabel)}</span>` : ''}
      </div>
      ${dec ? `
        <div class="watch-test-kv">
          <div><span>命中规则 (decision.rule)</span><code>${escape(ruleLabel)}</code></div>
          <div><span>执行动作 (decision.action)</span><code>${escape(actionLabel)}</code></div>
          ${reasonText ? `<div class="watch-test-kv-wide"><span>判定依据 (decision.reason)</span><p>${escape(reasonText)}</p></div>` : ''}
        </div>` : ''}
      ${overrides ? `<div class="watch-test-block"><strong>参数覆写 (overrides)</strong><pre class="watch-test-json">${escape(JSON.stringify(overrides, null, 2))}</pre></div>` : ''}
      ${tr.error ? `<div class="watch-test-block"><strong>错误信息</strong><pre class="watch-test-err">${escape(tr.error)}</pre></div>` : ''}
      ${tr.stderr ? `<div class="watch-test-block"><strong>标准错误 (stderr)</strong><pre class="watch-test-err">${escape(tr.stderr)}</pre></div>` : ''}
      ${tr.stdout ? `<details class="watch-test-io"><summary>标准输出 (stdout)</summary><pre>${escape(tr.stdout)}</pre></details>` : ''}
      ${completedHook ? `<details class="watch-test-io"><summary>完成钩子输出 (on_run_completed)</summary><pre>${escape(JSON.stringify(completedHook, null, 2))}</pre></details>` : ''}
    </div>`;
}

function directRecoveryReportsPanel() {
  const pub = isPublicDemo();
  if (pub) {
    return `
      <section class="panel direct-panel direct-rec-panel" data-public-demo-info="direct-recovery">
        <div class="section-title">
          <h2>夜间值守与可编程恢复脚本（night_watch.py）</h2>
          ${chip('未连接本机', '')}
        </div>
        <div class="empty" style="margin:8px 0 4px">
          <h2>连接本机连接器，解锁可编程夜间值守 Studio</h2>
          <p>夜间值守由一份自带详细注释、可由你和 Agent 任意 DIY 定制的 <code>night_watch.py</code> 脚本驱动——内置排队超时、OOM、License 阻塞、收敛异常与未知 Bug 兜底规则，遇到新 Bug 直接让 Agent 改代码并一键试运行验证（严禁擅自修改原始网表与科学条件）。</p>
          <div class="direct-actions" style="justify-content:center">
            <button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button>
            <a class="button secondary" href="#quickstart">返回首页与连接 →</a>
          </div>
        </div>
      </section>`;
  }

  const script = watchScriptState.script;
  const config = (script && typeof script.config === 'object' && script.config) ? script.config : {};
  const rules = normalizeWatchRules(script?.rules);
  const draftCode = watchScriptState.draftCode || script?.code || '';
  const lineCount = draftCode ? draftCode.split(/\r?\n/).length : (Number(script?.line_count) || 0);
  const scriptPaused = config.enabled === false;
  const sourceLabel = watchScriptSourceLabel(script);
  const updatedLabel = script?.updated_at ? new Date(script.updated_at).toLocaleString() : '';

  const ruleTagsHtml = rules.length
    ? rules.map(r => `<code class="watch-rule-tag" title="${escape(r.doc || r.name)}">${escape(r.name)}</code>`).join('')
    : `<span class="subtle-note">${watchScriptState.loading ? '正在解析规则列表…' : '暂无已解析规则'}</span>`;

  const builtinScenarios = [
    ['queue_timeout', '排队超时 (queue_timeout)'],
    ['confirmed_oom', '确认 OOM (confirmed_oom)'],
    ['license_unavailable', 'License 阻塞 (license_unavailable)'],
    ['convergence_failure', '收敛失败 (convergence_failure)'],
    ['unknown_bug', '未知新 Bug (unknown_bug)'],
  ];
  const selectedScenarioVal = watchScriptState.testRunId
    ? `run:${watchScriptState.testRunId}`
    : (watchScriptState.testScenario || 'queue_timeout');
  const realRuns = Array.isArray(directState.runs) ? directState.runs : [];
  const realRunOptionsHtml = realRuns.length
    ? `<optgroup label="使用真实仿真记录日志测试">${realRuns.slice(0, 30).map(r => `<option value="run:${escape(r.run_id)}" ${selectedScenarioVal === `run:${r.run_id}` ? 'selected' : ''}>真实任务：${escape(r.run_id)} (${escape(r.host_id || '-')} · ${escape(r.state || '-')})</option>`).join('')}</optgroup>`
    : '';

  const studioCard = `
    <section class="panel direct-panel direct-rec-panel watch-studio-card">
      <div class="watch-studio-head">
        <div class="watch-studio-title-group">
          <h2>夜间值守与可编程恢复脚本（night_watch.py）</h2>
          <div class="watch-studio-chips">
            ${scriptPaused ? chip('脚本已暂停', 'amber') : chip('夜间值守已启用', 'green')}
            <span class="chip">Skill: spiceowl-night-watch</span>
            <span class="chip">${rules.length} 条规则</span>
            ${script && script.valid === false ? chip('语法错误', 'red') : ''}
            <span id="watch-script-dirty-badge" class="chip amber" ${watchScriptState.dirty ? '' : 'hidden'}><i class="dot"></i>未保存修改</span>
          </div>
        </div>
        <div class="watch-studio-actions">
          <button type="button" class="button ${scriptPaused ? 'primary' : 'secondary'} small" data-action="watch-script-toggle" ${watchScriptState.saving || watchScriptState.loading ? 'disabled' : ''}>${scriptPaused ? '▶ 开启夜间值守' : '⏸ 暂停夜间值守'}</button>
          <button type="button" class="button primary small" data-action="watch-script-save" ${watchScriptState.saving || watchScriptState.loading ? 'disabled' : ''}>${watchScriptState.saving ? '保存中…' : '💾 保存脚本'}</button>
          <button type="button" class="button secondary small" data-action="watch-script-reset" ${watchScriptState.saving || watchScriptState.loading ? 'disabled' : ''}>↺ 恢复默认</button>
          <button type="button" class="button secondary small" data-action="watch-script-refresh" ${watchScriptState.loading ? 'disabled' : ''}>${watchScriptState.loading ? '加载中…' : '↻ 刷新'}</button>
        </div>
      </div>
      <p class="subtle-note">夜间值守由你本机的 <code>night_watch.py</code> 驱动：可直接手改规则或用自然语言指挥 Agent 按 <code>spiceowl-night-watch</code> 规范编写与试运行验证（🔒 科学红线锁定：严禁擅自修改原始网表、激励与验收标准）。</p>
      ${watchScriptState.error ? `<p class="error-text" role="alert">${escape(watchScriptState.error)}</p>` : ''}
      ${script && script.valid === false && script.syntax_error ? `<p class="error-text" role="alert">Python 语法错误：${escape(script.syntax_error)}</p>` : ''}

      <div class="watch-ai-bar">
        <form id="watch-script-ai-form" class="watch-ai-form">
          <input
            id="watch-script-ai-input"
            type="text"
            value="${escape(watchScriptState.aiPrompt)}"
            placeholder="用自然语言指挥 Agent 修改或新增夜间值守规则（例如：“遇到 FlexLM License 队列满时每隔 5 分钟重试最多 6 次”或“针对刚才的新报错新增一条恢复规则”）…"
            autocomplete="off"
            ${watchScriptState.aiBusy ? 'disabled' : ''}
          >
          <button type="submit" class="button primary small" ${watchScriptState.aiBusy ? 'disabled' : ''}>${watchScriptState.aiBusy ? '推送中…' : '✨ 让 AI 修改脚本'}</button>
        </form>
        <div class="watch-quick-chips">
          <button type="button" class="watch-quick-chip" data-action="watch-script-quick-prompt" data-prompt="新增一条自定义报错恢复规则：匹配日志中的特定报错关键字后执行安全的退避重试或迁移主机，严禁改动原始网表，改完后试运行验证。" ${watchScriptState.aiBusy ? 'disabled' : ''}>＋ 添加自定义报错规则</button>
          <button type="button" class="watch-quick-chip" data-action="watch-script-quick-prompt" data-prompt="调整 night_watch.py 中 CONFIG 的夜间内存上限、排队超时阈值与优先主机列表，并试运行验证。" ${watchScriptState.aiBusy ? 'disabled' : ''}>⚙ 调整内存上限与优先主机</button>
          <button type="button" class="watch-quick-chip" data-action="watch-script-quick-prompt" data-prompt="定制 night_watch.py 的 on_run_completed 钩子：仿真完成后按任务特征自动生成深度或快速仿真报告，并试运行验证。" ${watchScriptState.aiBusy ? 'disabled' : ''}>📊 完成后自动生成深度/快速报告</button>
        </div>
      </div>

      <div class="watch-editor-wrap">
        <div class="watch-editor-meta">
          <div class="watch-editor-meta-left">
            <strong>📄 night_watch.py</strong>
            <span id="watch-script-line-count" class="watch-meta-item">共 ${lineCount} 行</span>
            <span class="watch-meta-item">${escape(sourceLabel)}</span>
            ${script?.note ? `<span class="watch-meta-note" title="${escape(script.note)}">· ${escape(script.note)}</span>` : ''}
          </div>
          ${updatedLabel ? `<span class="watch-meta-time">更新于 ${escape(updatedLabel)}</span>` : ''}
        </div>
        <div class="watch-rule-tags" aria-label="当前生效规则列表">
          <span class="watch-rule-label">BUG_RULES</span>
          ${ruleTagsHtml}
        </div>
        <textarea
          id="watch-script-editor"
          class="watch-script-editor"
          spellcheck="false"
          autocomplete="off"
          autocapitalize="off"
          autocorrect="off"
          aria-label="night_watch.py 代码编辑器"
          placeholder="${watchScriptState.loading ? '正在加载 night_watch.py…' : '# 在此查看或编辑 night_watch.py（支持 Tab 缩进与 Ctrl/Cmd+S 保存）'}"
        >${escape(draftCode)}</textarea>
      </div>

      <div class="watch-test-bar">
        <div class="watch-test-controls">
          <select id="watch-script-test-scenario" aria-label="试运行场景">
            <optgroup label="内置异常场景">
              ${builtinScenarios.map(([val, label]) => `<option value="${escape(val)}" ${selectedScenarioVal === val ? 'selected' : ''}>${escape(label)}</option>`).join('')}
            </optgroup>
            ${realRunOptionsHtml}
          </select>
          <input
            id="watch-script-test-log"
            type="text"
            value="${escape(watchScriptState.testLogExcerpt)}"
            placeholder="可选：粘贴一段报错日志用于测试自定义规则…"
            autocomplete="off"
          >
          <button type="button" class="button primary small" data-action="watch-script-test" ${watchScriptState.testing || watchScriptState.loading ? 'disabled' : ''}>${watchScriptState.testing ? '试运行中…' : '▶ 试运行检验 (Dry-Run)'}</button>
        </div>
        ${renderWatchTestResult(watchScriptState.testResult)}
      </div>
    </section>`;

  const rows = directState.recoveryReports || [];
  const detail = directState.recoveryDetail?.report || null;
  const markdown = directState.recoveryDetail?.markdown || '';
  const listHtml = rows.map(row => `<button type="button" class="direct-run-row ${row.root_run_id === detail?.root_run_id ? 'selected' : ''}" data-action="direct-rec-select" data-id="${escape(row.root_run_id)}"><div><strong>${escape(row.root_run_id)} · ${row.attempts_count} 次尝试</strong><small>${escape(row.summary_zh)}</small><small>${escape(row.backend.toUpperCase())} · 主机 ${escape((row.hosts || []).join(', '))} · 更新于 ${escape(row.updated_at ? new Date(row.updated_at).toLocaleString() : '-')}</small></div>${recoveryOutcomeChip(row.outcome)}</button>`).join('')
    || '<p class="subtle-note">当前还没有有界恢复报告。开启有界恢复并在任务触发评估或恢复后，报告会自动归档在这里并支持检索。</p>';

  let detailHtml = '';
  if (detail) {
    const integrity = detail.input_integrity || {};
    const budget = detail.budget_usage || {};
    const attemptRows = (detail.attempts || []).map(a => {
      const fd = a.five_dim_summary || {};
      const fdText = fd.available ? `${fd.execution_status || '-'} / ${fd.measurement_validity || '-'} / ${fd.functional_performance || '-'} / ${fd.operating_qualification || '-'}` : '未收集';
      return `<tr><td>#${a.attempt_number}</td><td><button type="button" class="button secondary small" data-action="direct-select" data-id="${escape(a.run_id)}">${escape(a.run_id)}</button></td><td>${escape(a.host_id)}</td><td>${escape(a.memory_gib)} GiB</td><td>${escape(a.scheduler_job_id || '-')}</td><td>${escape(a.state)}</td><td>${escape(a.failure_class)}</td><td>${escape(fdText)}</td></tr>`;
    }).join('');
    const decisionRows = (detail.decisions || []).map(dec => {
      const diff = dec.resource_diff || {};
      const parts = [];
      if (diff.memory_bytes && diff.memory_bytes.from !== diff.memory_bytes.to) parts.push(`内存 ${(diff.memory_bytes.from / 2**30).toFixed(2)} → ${(diff.memory_bytes.to / 2**30).toFixed(2)} GiB`);
      if (diff.host_id && diff.host_id.from !== diff.host_id.to) parts.push(`主机 ${diff.host_id.from} → ${diff.host_id.to}`);
      return `<li><strong>[${escape(String(dec.result || '').toUpperCase())}] ${escape(dec.action)}</strong>（${escape(dec.source_run_id)}${dec.child_run_id ? ` → ${escape(dec.child_run_id)}` : ''}）：${escape(dec.reason)}${parts.length ? ` · <em>${escape(parts.join('，'))}</em>` : ''}</li>`;
    }).join('');
    detailHtml = `<div class="direct-rec-card"><div class="section-title"><h3>恢复报告详情 · ${escape(detail.root_run_id)}</h3>${recoveryOutcomeChip(detail.outcome)}</div><p>${escape(detail.summary_zh)}</p><div class="direct-rec-integrity"><strong>输入完整性验证：</strong><span>网表 SHA-256 ${integrity.preserved_across_all_attempts ? '全程一致 ✓' : '存在差异'}</span><span>·</span><span>科学条件未修改 ✓</span><span>·</span><span>预算：尝试 ${budget.attempts_used}/${budget.max_recovery_attempts} 次 · 峰值内存 ${((budget.peak_memory_bytes || 0) / 2**30).toFixed(2)} / ${((budget.max_memory_bytes || 0) / 2**30).toFixed(2)} GiB</span></div><div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>尝试</th><th>Run ID</th><th>主机</th><th>内存</th><th>Job ID</th><th>执行状态</th><th>故障类</th><th>五维结论 (执行/测量/性能/SOA)</th></tr></thead><tbody>${attemptRows}</tbody></table></div><h4>恢复决策与变更记录</h4><ol class="direct-rec-decisions">${decisionRows || '<li>暂无决策记录。</li>'}</ol><div class="direct-actions"><button type="button" class="button secondary small" data-action="direct-rec-download" data-id="${escape(detail.root_run_id)}">下载 Markdown 报告 (.md)</button></div><details class="host-form-details"><summary>查看完整 Markdown 报告（本地路径：${escape(detail.markdown_path || '未记录')}）</summary><pre class="direct-rec-md">${escape(markdown)}</pre></details></div>`;
  }

  const watchStateChip = s => {
    if (s === 'resolved_resubmitted') return chip('Agent 已重提解决', 'green');
    if (s === 'awaiting_morning_review') return chip('留待早起人工审阅', 'amber');
    if (s === 'pushed_to_agent' || s === 'agent_investigating') return chip('已推送给用户 Agent', 'blue');
    if (s === 'dismissed') return chip('已归档', '');
    return chip('已记录待认领', '');
  };
  const watchEvents = directState.watchEvents || [];
  const watchRowsHtml = watchEvents.length
    ? watchEvents.map(ev => {
      const dec = ev.agent_decision;
      const resRows = (dec?.resource_assessment || []).map(r => `<tr><td><code>${escape(r.host_id)}</code></td><td>${escape(r.idle_cpus ?? '-')} 核</td><td>${escape(r.available_gib ?? '-')} GiB</td><td>${escape(r.verdict || '-')}</td></tr>`).join('');
      const cfgDiff = dec?.config_changes ? Object.entries(dec.config_changes).map(([k, v]) => `<li><code>${escape(k)}</code>：${escape(typeof v === 'object' && v !== null && 'from' in v ? `${JSON.stringify(v.from)} → ${JSON.stringify(v.to)}` : String(v))}</li>`).join('') : '';
      const tlRows = (ev.timeline || []).map(t => `<li><strong>[${escape(t.actor)}]</strong> ${escape(t.note)} <span class="subtle-note">(${escape(String(t.at || '').slice(11, 19))})</span></li>`).join('');
      return `<div class="direct-rec-card"><div class="section-title"><strong>🦉 ${escape(ev.anomaly_type)} · <code>${escape(ev.run_id)}</code></strong>${watchStateChip(ev.state)}</div><p class="subtle-note">${escape(ev.summary)}</p><div class="direct-rec-integrity"><span>原主机：<code>${escape(ev.host_id)}</code> (${escape(ev.backend)})</span><span>·</span><span>Agent 推送：${ev.agent_handoff?.pushed ? '已自动唤醒 ✓' : escape(ev.agent_handoff?.push_status || '待推送')}</span>${ev.new_run_id ? `<span>·</span><span>新提交：<code>${escape(ev.new_run_id)}</code></span>` : ''}</div>${dec ? `<p style="margin-top:8px"><strong>Agent 排查结论与依据：</strong>${escape(dec.rationale)}</p>` : ''}${resRows ? `<div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>主机节点</th><th>空闲 CPU</th><th>可用内存</th><th>SpiceOwl 资源评估</th></tr></thead><tbody>${resRows}</tbody></table></div>` : ''}${cfgDiff ? `<h4>配置变更与科学红线校验</h4><ul class="direct-rec-decisions">${cfgDiff}</ul>` : ''}${tlRows ? `<details><summary>查看完整夜间值守时间线（${(ev.timeline || []).length} 步）与 Agent 交接提示词</summary><ol class="direct-rec-decisions">${tlRows}</ol>${ev.agent_handoff?.prompt_preview ? `<pre class="direct-rec-md">${escape(ev.agent_handoff.prompt_preview)}</pre>` : ''}</details>` : ''}${!ev.agent_handoff?.pushed ? `<div class="direct-actions" style="margin-top:8px"><button type="button" class="button secondary small" data-action="direct-watch-push" data-id="${escape(ev.event_id)}">立即推送给已连接的 Agent</button></div>` : ''}</div>`;
    }).join('')
    : '<p class="subtle-note">暂无夜间值守触发记录。可使用上方「▶ 试运行检验 (Dry-Run)」即时验证规则；当真实夜间仿真触发异常时，完整交接时间线会自动留痕在这里。</p>';

  const watchEventsDetails = `
    <details class="panel direct-panel direct-rec-panel watch-history-details" ${watchEvents.length ? 'open' : ''}>
      <summary class="watch-history-summary"><span>夜间值守触发记录（${watchEvents.length} 条）</span><span class="subtle-note">异常分类、资源评估与 Agent 交接时间线</span></summary>
      <div class="watch-history-body">${watchRowsHtml}</div>
    </details>`;

  const recoveryAuditDetails = `
    <details class="panel direct-panel direct-rec-panel watch-history-details" ${directState.recoveryHistoryOpen ? 'open' : ''}>
      <summary class="watch-history-summary"><span>有界自动恢复审计报告（${rows.length} 份）</span><span class="subtle-note">网表 SHA-256 一致性证明与可检索 Markdown 归档</span></summary>
      <div class="watch-history-body">
        <p class="subtle-note">所有触发过有界自动恢复（例如确认 OOM 后自动内存翻倍或许可证退避重试）的任务谱系都会自动保留网表 SHA-256 一致性证明与决策日志，支持一键导出 Markdown。</p>
        <div class="direct-rec-filters"><input id="direct-rec-query" value="${escape(directState.recoveryQuery)}" placeholder="按 Run ID、主机、故障类型（如 confirmed_oom / license）或摘要搜索"><select id="direct-rec-outcome"><option value="" ${directState.recoveryOutcome === '' ? 'selected' : ''}>全部结论</option><option value="recovered" ${directState.recoveryOutcome === 'recovered' ? 'selected' : ''}>已自动恢复</option><option value="in_progress" ${directState.recoveryOutcome === 'in_progress' ? 'selected' : ''}>恢复执行中</option><option value="exhausted" ${directState.recoveryOutcome === 'exhausted' ? 'selected' : ''}>预算耗尽停止</option><option value="not_recoverable" ${directState.recoveryOutcome === 'not_recoverable' ? 'selected' : ''}>不可自动恢复</option><option value="policy_disabled" ${directState.recoveryOutcome === 'policy_disabled' ? 'selected' : ''}>未开启恢复</option></select><button type="button" class="button secondary small" data-action="direct-rec-search" ${directState.busy ? 'disabled' : ''}>检索报告</button></div>
        <div class="direct-run-list">${listHtml}</div>
        ${detailHtml}
      </div>
    </details>`;

  return `${studioCard}${watchEventsDetails}${recoveryAuditDetails}`;
}

function directRunChip(run) {
  const s = run.state || 'unknown';
  if (s === 'simulator_complete_pending_measurements') return chip('execution completed', 'green');
  if (s === 'running_observed' || s === 'submitted') return chip(s === 'running_observed' ? 'running' : 'queued', 'blue');
  if (s === 'simulator_failed' || s === 'job_setup_failed' || s === 'input_hash_failure') return chip(s, 'red');
  if (s === 'launch_outcome_unknown' || s === 'reconcile_required') return chip(s, 'amber');
  return chip(s, '');
}

function directReportSection(report) {
  if (!report) return '';
  if (report.schema === 'spiceowl.simulation-report.v1') {
    const dims = [
      ['Execution', report.execution_status?.status],
      ['Measurement', report.measurement_validity?.status],
      ['Performance', report.functional_performance?.status],
      ['Operating / SOA', report.operating_qualification?.status],
      ['Dependencies', report.dependency_provenance?.status],
    ];
    const findings = Array.isArray(report.diagnostics?.diagnostics) ? report.diagnostics.diagnostics.slice(0, 8) : [];
    return `<div class="direct-report"><h3>五维仿真报告（Spectre）</h3><div class="direct-report-grid">${dims.map(([k, v]) => `<div class="direct-dim-card"><span>${escape(k)}</span><strong>${escape(title(v))}</strong></div>`).join('')}</div>${findings.map(item => `<div class="live-diagnostic"><strong>${escape(item.code || item.category)} · ${escape(title(item.severity))}</strong>${item.redacted_excerpt ? `<pre>${escape(item.redacted_excerpt)}</pre>` : ''}<ul>${(Array.isArray(item.suggested_actions) ? item.suggested_actions : []).slice(0, 4).map(act => `<li>${escape(act)}</li>`).join('')}</ul></div>`).join('')}</div>`;
  }
  return `<div class="direct-report"><h3>收集报告（${escape(report.simulator || 'direct')}）</h3><pre class="plan-json">${escape(JSON.stringify(report, null, 2))}</pre></div>`;
}

// Safe Markdown subset ported from CircuitGit's ai-panel.js (no raw HTML injection).
function renderMarkdownInline(text) {
  const raw = String(text ?? '');
  const tokens = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[[^\]\n]+\]\([^\s)]+\))/g;
  let out = '';
  let offset = 0;
  for (const match of raw.matchAll(tokens)) {
    out += escape(raw.slice(offset, match.index));
    const tok = match[0];
    if (tok.startsWith('`')) {
      out += `<code>${escape(tok.slice(1, -1))}</code>`;
    } else if (tok.startsWith('**')) {
      out += `<strong>${escape(tok.slice(2, -2))}</strong>`;
    } else if (tok.startsWith('*')) {
      out += `<em>${escape(tok.slice(1, -1))}</em>`;
    } else {
      const link = /^\[([^\]]+)\]\((.+)\)$/.exec(tok);
      let safeHref = '';
      if (link) {
        try {
          const u = new URL(link[2]);
          if (u.protocol === 'https:' || u.protocol === 'http:') safeHref = u.href;
        } catch { /* ignore */ }
      }
      out += safeHref
        ? `<a href="${escape(safeHref)}" target="_blank" rel="noopener noreferrer">${escape(link[1])}</a>`
        : escape(tok);
    }
    offset = match.index + tok.length;
  }
  out += escape(raw.slice(offset));
  return out;
}

function renderMarkdownHtml(text) {
  const lines = String(text ?? '').split(/\r?\n/);
  const parts = [];
  let para = [];
  let listTag = '';
  let listItems = [];
  let inCode = false;
  let codeLines = [];

  const flushPara = () => {
    if (para.length) {
      parts.push(`<p>${para.map(renderMarkdownInline).join('<br>')}</p>`);
      para = [];
    }
  };
  const flushList = () => {
    if (listTag && listItems.length) {
      parts.push(`<${listTag}>${listItems.map(li => `<li>${renderMarkdownInline(li)}</li>`).join('')}</${listTag}>`);
    }
    listTag = '';
    listItems = [];
  };
  const parseTableRow = rawLine => {
    const trimmed = String(rawLine || '').trim();
    if (!trimmed.includes('|')) return null;
    let body = trimmed;
    if (body.startsWith('|')) body = body.slice(1);
    if (body.endsWith('|')) body = body.slice(0, -1);
    const cells = body.split('|').map(c => c.trim());
    return cells.length >= 2 ? cells : null;
  };
  const parseTableAligns = rawLine => {
    const cells = parseTableRow(rawLine);
    if (!cells) return null;
    if (!cells.every(c => /^:?-{1,}:?$/.test(c))) return null;
    return cells.map(c => {
      const left = c.startsWith(':');
      const right = c.endsWith(':');
      if (left && right) return 'center';
      if (right) return 'right';
      return 'left';
    });
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (/^\s*```/.test(line)) {
      flushPara();
      flushList();
      if (inCode) {
        parts.push(`<pre><code>${escape(codeLines.join('\n'))}</code></pre>`);
        codeLines = [];
        inCode = false;
      } else {
        inCode = true;
      }
      continue;
    }
    if (inCode) {
      codeLines.push(line);
      continue;
    }
    if (!line.trim()) {
      flushPara();
      flushList();
      continue;
    }
    const headerCells = parseTableRow(line);
    const aligns = headerCells && (i + 1 < lines.length) ? parseTableAligns(lines[i + 1]) : null;
    if (headerCells && aligns && aligns.length >= 2) {
      flushPara();
      flushList();
      const colCount = Math.max(headerCells.length, aligns.length);
      const bodyRows = [];
      let j = i + 2;
      while (j < lines.length) {
        const nextLine = lines[j];
        if (!nextLine.trim() || /^\s*```/.test(nextLine)) break;
        const rowCells = parseTableRow(nextLine);
        if (!rowCells) break;
        bodyRows.push(rowCells);
        j++;
      }
      const alignAttr = idx => (aligns[idx] && aligns[idx] !== 'left' ? ` style="text-align:${aligns[idx]}"` : '');
      const thHtml = Array.from({length: colCount}, (_, idx) => `<th${alignAttr(idx)}>${renderMarkdownInline(headerCells[idx] ?? '')}</th>`).join('');
      const trHtml = bodyRows.map(row => `<tr>${Array.from({length: colCount}, (_, idx) => `<td${alignAttr(idx)}>${renderMarkdownInline(row[idx] ?? '')}</td>`).join('')}</tr>`).join('');
      parts.push(`<div class="md-table-wrap"><table class="md-table"><thead><tr>${thHtml}</tr></thead>${trHtml ? `<tbody>${trHtml}</tbody>` : ''}</table></div>`);
      i = j - 1;
      continue;
    }
    const listM = /^\s*(?:([-*])|\d+\.)\s+(.+)$/.exec(line);
    const headM = /^#{1,4}\s+(.+)$/.exec(line);
    if (listM) {
      flushPara();
      const tag = listM[1] ? 'ul' : 'ol';
      if (listTag && listTag !== tag) flushList();
      listTag = tag;
      listItems.push(listM[2]);
    } else if (headM) {
      flushPara();
      flushList();
      parts.push(`<p class="sim-ai-heading"><strong>${renderMarkdownInline(headM[1])}</strong></p>`);
    } else {
      flushList();
      para.push(line);
    }
  }
  if (inCode && codeLines.length) parts.push(`<pre><code>${escape(codeLines.join('\n'))}</code></pre>`);
  flushPara();
  flushList();
  return parts.join('') || `<p>${escape(text || '')}</p>`;
}

const SIM_CTX_OPEN = '[SPICEOWL_CTX]';
const SIM_CTX_CLOSE = '[/SPICEOWL_CTX]';

function stripSimAgentContextEnvelope(text) {
  const s = String(text ?? '');
  const start = s.indexOf(SIM_CTX_OPEN);
  const end = s.indexOf(SIM_CTX_CLOSE);
  if (start !== -1 && end !== -1 && end > start) {
    return (s.slice(0, start) + s.slice(end + SIM_CTX_CLOSE.length)).trim();
  }
  return s;
}

function stripRnlCommentsForAgent(netlistText) {
  const lines = String(netlistText || '').split(/\r?\n/);
  const kept = [];
  let inRnl = false;
  let rnlDepth = 0;
  for (const ln of lines) {
    const t = ln.trim();
    if (!inRnl && t.startsWith('//') && t.includes('@RNL')) {
      const opens = (t.match(/\{/g) || []).length;
      const closes = (t.match(/\}/g) || []).length;
      if (opens > closes) { inRnl = true; rnlDepth = opens - closes; }
      continue;
    }
    if (inRnl) {
      const opens = (t.match(/\{/g) || []).length;
      const closes = (t.match(/\}/g) || []).length;
      rnlDepth += opens - closes;
      if (rnlDepth <= 0) inRnl = false;
      continue;
    }
    kept.push(ln);
  }
  return kept.join('\n').trim();
}

function buildSimAgentWorkspaceContext() {
  const lines = [buildSimAgentContextSummary()];
  lines.push(`当前选中主机：${directDraft.host_id || '未选择'}；仿真器：${directDraft.simulator || 'spectre'}；执行后端：${directDraft.backend || 'ssh_direct'}；资源预算：${directDraft.cpus} 核 / ${directDraft.memory_gib} GiB / ${directDraft.wall_seconds}s。`);
  lines.push('提交流程提示：新建并启动仿真优先单次调用 spiceowl_direct_control(operation="submit")（自动复用当前网表与 Project/TB 元数据，支持用 netlist_edits 做精准局部修改，1 次调用完成准备、上传与启动）；对已处于 prepared 状态的任务可直接调用 spiceowl_direct_control(operation="stage_and_launch") 一次上传并启动。');
  if (directState.agentLinkedRunId) {
    const linked = (directState.runs || []).find(r => r.run_id === directState.agentLinkedRunId) || (directState.detail?.run_id === directState.agentLinkedRunId ? directState.detail : null);
    if (linked) {
      const org = resolveRunOrganization(linked);
      const st = classifyDirectRunState(linked);
      lines.push(`当前对接的历史/待处理任务：run_id=${linked.run_id}，状态=${linked.state}（${st.label}），主机=${linked.host_id}，仿真器=${linked.simulator}，项目/TB=${org.project}/${org.testbench}；可直接用 spiceowl_direct_read(inspect/inputs/report) 或 spiceowl_direct_control(stage_and_launch/status/collect/cancel/delete) 操作此任务，或用 operation="submit" 一步新提。`);
    }
  }
  const recentRuns = (directState.runs || []).slice(0, 6);
  if (recentRuns.length) {
    const summary = recentRuns.map(r => {
      const org = resolveRunOrganization(r);
      return `${r.run_id}[${r.state}@${r.host_id},${org.project}/${org.testbench}]`;
    }).join(' ; ');
    lines.push(`已有本地仿真任务列表（最近 ${recentRuns.length} 条）：${summary}。`);
  }
  if (simSourceState.origin !== 'none') {
    const label = simSourceState.fromSchematic && simSourceState.cellName
      ? `${simSourceState.libraryName ? simSourceState.libraryName + '/' : ''}${simSourceState.cellName} (${simSourceState.viewId || 'schematic'})`
      : (simSourceState.fileName || simSourceState.projectName || '当前网表');
    lines.push(`当前电路来源：${label}（${simSourceState.origin}${simSourceState.sshTarget ? ' · ' + simSourceState.sshTarget : ''}）。`);
  }
  const cleanNet = stripRnlCommentsForAgent(directDraft.netlist_text || '');
  if (cleanNet) {
    const maxChars = 9000;
    const excerpt = cleanNet.length > maxChars ? cleanNet.slice(0, maxChars) + '\n... (网表已截断，保留前 9000 字符)' : cleanNet;
    lines.push(`当前编辑网表（${simSourceState.fileName || 'input.scs'}，已省略 RNL 图形注释）：\n\`\`\`spectre\n${excerpt}\n\`\`\``);
  } else {
    lines.push('当前网表内容为空（用户尚未在右侧 Library Manager 选入网表）。');
  }
  return `${SIM_CTX_OPEN}\n${lines.join('\n')}\n${SIM_CTX_CLOSE}`;
}

function agentBackendMeta(id) {
  const target = String(id || '').trim().toLowerCase();
  if (!target) return null;
  return (codexPanelState.backends || []).find(b => b.id === target) || null;
}

function effectiveAgentBackendId() {
  if (codexPanelState.status?.connected && codexPanelState.status?.backend) {
    return codexPanelState.status.backend;
  }
  return codexPanelState.selectedBackend || codexPanelState.status?.backend || 'codex';
}

function cleanAgentDisplayName(raw) {
  const s = String(raw || '').trim();
  if (!s) return 'Codex';
  const cleaned = s
    .replace(/\s*[（(]\s*(?:ACP|原生)(?:\s*[·•,/|-]\s*[^)）]*)?\s*[)）]/gi, '')
    .trim();
  return cleaned || s;
}

function activeAgentLabel() {
  if (codexPanelState.status?.connected && codexPanelState.status?.backend_label) {
    return cleanAgentDisplayName(codexPanelState.status.backend_label);
  }
  const meta = agentBackendMeta(effectiveAgentBackendId());
  if (meta?.label) return cleanAgentDisplayName(meta.label);
  return effectiveAgentBackendId() === 'gemini' ? 'Gemini' : 'Codex';
}

function buildAgentConnectPayload({includeModel = false, includeProfile = false} = {}) {
  const payload = {};
  const backend = codexPanelState.selectedBackend || '';
  if (backend && backend !== 'codex') payload.backend = backend;
  if (includeModel && codexPanelState.model.trim()) payload.model = codexPanelState.model.trim();
  if (includeProfile && (!backend || backend === 'codex') && codexPanelState.profile.trim()) {
    payload.profile = codexPanelState.profile.trim();
  }
  return payload;
}

function renderAgentBackendOptions(selectedId) {
  const list = codexPanelState.backends || [];
  if (!list.length) {
    return `<option value="codex" selected>Codex</option>`;
  }
  return list.map(b => {
    const prefix = b.installed ? '✓ ' : '';
    const suffix = b.installed ? '' : '（未安装）';
    return `<option value="${escape(b.id)}" ${b.id === selectedId ? 'selected' : ''}>${escape(prefix + cleanAgentDisplayName(b.label) + suffix)}</option>`;
  }).join('');
}

async function loadAgentBackends({force = false} = {}) {
  if (!isStandaloneAgent()) return;
  if (codexPanelState.backendsLoaded && !force) return;
  codexPanelState.backendsLoaded = true;
  try {
    const res = await api('/api/codex/backends');
    if (res && Array.isArray(res.backends)) {
      codexPanelState.backends = res.backends;
      if (res.active_backend) {
        codexPanelState.selectedBackend = res.active_backend;
      } else if (!codexPanelState.selectedBackend || !res.backends.some(b => b.id === codexPanelState.selectedBackend)) {
        codexPanelState.selectedBackend = res.recommended || res.backends[0]?.id || 'codex';
      }
      if (!location.hash || ['#quickstart', '#direct', '#agents'].includes(location.hash)) render();
    }
  } catch { /* older connectors or minimal mocks may not expose /api/codex/backends */ }
}

async function copyTextToClipboard(text, successMsg) {
  const val = String(text || '');
  if (!val) return;
  try {
    await navigator.clipboard.writeText(val);
    toast(successMsg || '已复制到剪贴板。');
  } catch {
    toast('浏览器未开放自动剪贴板，请手动选中展开的文本复制。');
  }
}

async function loadMcpSetup({force = false} = {}) {
  if (!isStandaloneAgent() || isPublicDemo()) return;
  if (codexPanelState.mcpLoaded && !force) return;
  codexPanelState.mcpLoaded = true;
  try {
    const res = await api('/api/mcp/status');
    if (res && res.schema === 'spiceowl.mcp-setup.v1') {
      codexPanelState.mcpSetup = res;
      if (!location.hash || ['#quickstart', '#direct'].includes(location.hash)) render();
    }
  } catch { /* older connectors may not expose /api/mcp/status */ }
}

function syncMcpLiveUiPoller() {
  const shouldPoll = !isPublicDemo() && isStandaloneAgent() && codexPanelState.connectMode === 'mcp' && location.hash === '#direct';
  if (shouldPoll && !codexPanelState.mcpPatchTimer && typeof setInterval === 'function') {
    codexPanelState.mcpPatchTimer = setInterval(() => {
      if (codexPanelState.connectMode !== 'mcp' || location.hash !== '#direct') {
        clearInterval(codexPanelState.mcpPatchTimer);
        codexPanelState.mcpPatchTimer = null;
        return;
      }
      void syncAgentUiPatches();
    }, 3000);
  } else if (!shouldPoll && codexPanelState.mcpPatchTimer) {
    clearInterval(codexPanelState.mcpPatchTimer);
    codexPanelState.mcpPatchTimer = null;
  }
}

function renderAgentProtocolToggle() {
  if (isPublicDemo() || !isStandaloneAgent()) return '';
  const mode = codexPanelState.connectMode === 'mcp' ? 'mcp' : 'acp';
  return `<div class="agent-proto-toggle" role="group" aria-label="选择 Agent 连接方式">
    <button type="button" class="agent-proto-btn${mode === 'acp' ? ' is-active' : ''}" data-action="agent-set-mode" data-mode="acp" aria-pressed="${mode === 'acp' ? 'true' : 'false'}">ACP · 网页对话</button>
    <button type="button" class="agent-proto-btn${mode === 'mcp' ? ' is-active' : ''}" data-action="agent-set-mode" data-mode="mcp" aria-pressed="${mode === 'mcp' ? 'true' : 'false'}">MCP · 接入原客户端</button>
  </div>`;
}

function renderMcpModePanel({compact = false} = {}) {
  const setup = codexPanelState.mcpSetup;
  const bid = effectiveAgentBackendId();
  const label = activeAgentLabel().replace(/\s*\(ACP[^)]*\)|\s*（原生）/g, '');
  if (!setup) {
    if (!codexPanelState.mcpLoaded) void loadMcpSetup();
    return `<div class="mcp-mode-panel"><span class="subtle-note">正在读取本地 MCP 网关与 ${escape(label)} 配置状态…</span></div>`;
  }
  if (!setup.enabled) {
    return `<div class="mcp-mode-panel"><span class="subtle-note">当前模式未启用本地 MCP 网关。</span></div>`;
  }
  const client = (setup.clients || {})[bid] || Object.values(setup.clients || {})[0];
  if (!client) {
    return `<div class="mcp-mode-panel"><span class="subtle-note">本地 MCP 地址：<code>${escape(setup.mcp_url)}</code></span></div>`;
  }
  const openUiHint = client.inline_preview_hint
    ? escape(client.inline_preview_hint)
    : (client.supports_inline_browser_preview
      ? `开启后，在 ${escape(label)} 内发送下方指令（或触发 <code>spiceowl_open_ui</code>）即可优先在客户端内置浏览器预览面板中打开 SpiceOwl 界面并实时同步网表与报告。`
      : `${escape(label)} 为终端客户端；调用 <code>spiceowl_open_ui</code> 将一键唤起系统默认浏览器并精准跳到当前仿真页或报告。`);
  const starterPrompt = codexPanelState.mcpOpenUiInAgent
    ? client.starter_prompt
    : '请通过 spiceowl MCP 工具读取当前已连接的 EDA 服务器与仿真任务状态。';

  return `<div class="mcp-mode-panel" data-mcp-backend="${escape(bid)}">
    <div class="mcp-mode-head">
      <strong>🔌 SpiceOwl 本地 MCP 网关（${escape(label)}）</strong>
      ${client.configured ? chip('已写入配置 ✓', 'green') : chip('待配置', 'amber')}
    </div>
    <div class="mcp-mode-endpoint">
      <span>端点 <code>${escape(setup.mcp_url)}</code></span>
      <span>· ${Number(setup.tool_count || 0)} 个仿真工具</span>
      <span>· 网页实时联动</span>
    </div>
    <div class="mcp-mode-actions">
      ${client.can_install
        ? `<button type="button" class="button primary small" data-action="mcp-install" data-backend="${escape(bid)}" ${codexPanelState.mcpBusy ? 'disabled' : ''}>${codexPanelState.mcpBusy ? '正在写入…' : (client.configured ? `🔄 更新 ${escape(label)} MCP 配置` : `⚡ 一键写入 ${escape(label)} MCP 配置`)}</button>`
        : ''}
      ${client.can_install && client.configured
        ? `<button type="button" class="button secondary small" data-action="mcp-uninstall" data-backend="${escape(bid)}" ${codexPanelState.mcpBusy ? 'disabled' : ''}>移除</button>`
        : ''}
      <button type="button" class="button secondary small" data-action="mcp-copy-config" data-backend="${escape(bid)}">📋 复制配置</button>
      ${client.cli_snippet ? `<button type="button" class="button secondary small" data-action="mcp-copy-cli" data-backend="${escape(bid)}">📋 复制 CLI 命令</button>` : ''}
    </div>
    <div class="mcp-ui-bridge-box">
      <label class="direct-check-row" style="margin:0">
        <input id="mcp-open-ui-toggle" type="checkbox" ${codexPanelState.mcpOpenUiInAgent ? 'checked' : ''}>
        <span><strong>一键在 Agent 内打开 SpiceOwl 浏览器界面</strong>（<code>spiceowl_open_ui</code>）</span>
      </label>
      <small class="subtle-note">${openUiHint}</small>
      <div class="mcp-mode-actions">
        ${client.can_launch_app ? `<button type="button" class="button primary small" data-action="mcp-launch-app" data-backend="${escape(bid)}" ${codexPanelState.mcpBusy ? 'disabled' : ''}>🚀 打开 ${escape(client.desktop_app_name || label)}</button>` : ''}
        <button type="button" class="button secondary small" data-action="mcp-copy-open-ui-prompt" data-backend="${escape(bid)}">📋 复制「在 Agent 内打开界面」指令</button>
        ${compact ? '<a class="button secondary small" href="#direct">进入工作台 →</a>' : '<button type="button" class="button secondary small" data-action="mcp-test-open-ui">🌐 测试唤起浏览器界面</button>'}
      </div>
    </div>
    ${!setup.writes_allowed
      ? `<small class="subtle-note">🔒 当前为「安全托管」：外部 MCP 支持只读查库、打开原理图、调网页配置、快速报告与 <code>spiceowl_open_ui</code>；如需从外部 Agent 直接提交远端仿真，请将上方权限切至「满血受控」或「满血全权」。</small>`
      : `<small class="subtle-note">⚡ 当前为「${setup.permission_mode === 'full_access' ? '满血全权' : '满血受控'}」：外部 MCP 已开放完整仿真提交与控制工具，操作结果将实时同步到右侧工作台。</small>`}
    <details class="mcp-snippet-box"${compact ? '' : ' open'}>
      <summary>配置文件路径 <code>${escape(client.config_path)}</code> · 展开查看配置片段与开场指令</summary>
      <pre>${escape(client.config_snippet)}</pre>
      ${client.cli_snippet ? `<pre>${escape(client.cli_snippet)}</pre>` : ''}
      <pre>${escape(starterPrompt)}</pre>
    </details>
  </div>`;
}

async function switchAgentBackend(nextBackend) {
  const target = String(nextBackend || '').trim().toLowerCase();
  if (!target || codexPanelState.busy || codexActiveTurn()) return;
  codexPanelState.selectedBackend = target;
  codexPanelState.model = '';
  codexPanelState.reasoningEffort = '';
  codexPanelState.defaultModel = '';
  codexPanelState.models = [];
  codexPanelState.modelsLoaded = false;
  codexPanelState.authAccount = null;
  if (!codexPanelState.status?.connected) {
    render();
    return;
  }
  if (codexPanelState.status?.backend === target) {
    render();
    return;
  }
  codexPanelState.busy = true;
  codexPanelState.error = null;
  render();
  try {
    closeCodexEvents();
    await api('/api/codex/disconnect', {method: 'POST'});
    codexPanelState.selectedThread = null;
    await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload()});
    await refreshCodexStatus();
    if (codexPanelState.status?.connected && !codexPanelState.status?.thread_id) {
      const th = await api('/api/codex/thread', {method: 'POST'});
      codexPanelState.selectedThread = th.thread_id || null;
      await refreshCodexStatus();
    }
    openCodexEvents();
    void loadCodexCatalogAndAuth({force: true});
    toast(`🟢 已切换到 ${activeAgentLabel()}。`);
  } catch (error) {
    codexPanelState.error = formatCodexErrorMessage(error);
    toast(codexPanelState.error);
    await refreshCodexStatus().catch(() => {});
  } finally {
    codexPanelState.busy = false;
    render();
  }
}

async function loadCodexCatalogAndAuth({force = false} = {}) {
  if (!isStandaloneAgent() || !codexPanelState.status?.connected) return;
  if (codexPanelState.modelsLoaded && !force) return;
  codexPanelState.modelsLoaded = true;
  try {
    const [mRes, aRes] = await Promise.all([
      api('/api/codex/models').catch(() => null),
      api('/api/codex/auth').catch(() => null),
    ]);
    if (mRes && Array.isArray(mRes.models)) {
      codexPanelState.models = mRes.models;
      codexPanelState.defaultModel = mRes.default_model || '';
    }
    if (aRes && aRes.account) {
      codexPanelState.authAccount = aRes.account;
    }
    if (location.hash === '#direct') render();
  } catch { /* older connector versions may not expose /models or /auth */ }
}

function formatCodexAccountLabel(account) {
  if (!account) return `使用本机 ${activeAgentLabel()} 登录与配置`;
  if (account.account_type === 'acp') {
    const label = account.backend_label || activeAgentLabel();
    const detail = account.plan_type && account.plan_type !== label ? ` · ${account.plan_type}` : '';
    return `${label}${detail} · 已就绪`;
  }
  if (account.account_type === 'chatgpt' || account.account_type === 'chatgptAuthTokens') {
    return `Codex 已登录 · ${account.plan_type && account.plan_type !== 'unknown' ? account.plan_type : '订阅已就绪'}`;
  }
  if (account.login_status === 'signed_out') return 'Codex 尚未登录（请先在本机完成 Codex 登录）';
  if (account.requires_openai_auth === false) return '使用本机已配置的模型服务';
  if (account.login_status === 'signed_in') return '使用本机已有登录';
  return `使用本机 ${activeAgentLabel()} 配置`;
}

function simAgentStatusChip(status) {
  if (!status?.connected) return chip('未连接', '');
  const s = status.state;
  if (s === 'starting' || s === 'running') return chip('思考中…', 'blue');
  if (s === 'awaiting_approval') return chip('待审批', 'amber');
  if (s === 'interrupted') return chip('已暂停', 'amber');
  if (status.recovery_required || s === 'unknown') return chip('待核对', 'amber');
  if (s === 'failed') return chip('异常', 'red');
  return chip('已就绪', 'green');
}

function codexPermissionMode() {
  const mode = codexPanelState.status?.permission_mode;
  return ['safe', 'supervised', 'full_access'].includes(mode) ? mode : 'safe';
}

function simAgentPermissionChip(mode = codexPermissionMode()) {
  if (mode === 'full_access') return chip('🚀 满血全权', 'amber');
  if (mode === 'supervised') return chip('⚡ 满血受控', 'blue');
  return chip('🔒 安全托管', '');
}

function codexComposerHint(mode = codexPermissionMode()) {
  const who = activeAgentLabel();
  if (mode === 'full_access') {
    return `🚀 满血全权已开启：${who} 可直接运行本机工具与一键仿真提交（随时可点「⏹ 停止」急停）。`;
  }
  if (mode === 'supervised') {
    return `⚡ 满血受控已开启：开放 ${who} 读写与网页联动，高危写入/提交需人工批准。`;
  }
  return '已自动附带当前电路、Maestro 与实时服务器余量；仅远程变更需人工批准。';
}

function renderCodexPermissionBar() {
  if (!isStandaloneAgent() || isPublicDemo()) return '';
  const mode = codexPermissionMode();
  const locked = Boolean(codexPanelState.busy || codexActiveTurn() || codexPanelState.status?.recovery_required);
  const confirmOpen = Boolean(codexPanelState.permissionConfirmPending && mode !== 'full_access');
  const modes = [
    {id: 'safe', label: '🔒 安全托管', cls: ''},
    {id: 'supervised', label: '⚡ 满血受控', cls: 'is-supervised'},
    {id: 'full_access', label: '🚀 满血全权', cls: 'is-full'},
  ];
  const bar = `<div class="sim-perm-bar" role="group" aria-label="Codex 权限等级">${modes.map(m => `<button type="button" class="sim-perm-btn ${m.cls}${mode === m.id ? ' is-active' : ''}" data-action="codex-set-permission" data-mode="${m.id}" aria-pressed="${mode === m.id ? 'true' : 'false'}" ${locked ? 'disabled' : ''}>${m.label}</button>`).join('')}</div>`;
  const confirmBox = confirmOpen
    ? `<div class="sim-perm-confirm" role="alertdialog" aria-label="确认开启满血全权"><p>确认开启「满血全权（Full Access）」？开启后网页端 Codex 将拥有与本机终端完全一致的 Shell / Python / 文件 / SSH 与一键仿真提交权限，工具与命令将自动执行不再逐项弹窗（你可随时点击「⏹ 停止」急停）。仅限本机受信任环境使用。</p><div class="sim-perm-confirm-actions"><button type="button" class="button primary small sim-perm-confirm-go" data-action="codex-confirm-full-access" ${locked ? 'disabled' : ''}>🚀 确认开启满血全权</button><button type="button" class="button secondary small" data-action="codex-cancel-full-access" ${codexPanelState.busy ? 'disabled' : ''}>取消</button></div></div>`
    : '';
  return `${bar}${confirmBox}`;
}

function formatShellCmd(raw) {
  if (Array.isArray(raw)) return raw.map(part => String(part ?? '')).join(' ').trim();
  return typeof raw === 'string' ? raw.trim() : '';
}

function formatCommandExecutionText(cmd, output, exitCode) {
  const parts = [];
  if (cmd) parts.push(`$ ${cmd}`);
  if (typeof output === 'string' && output.length) parts.push(output.replace(/\n+$/, ''));
  if (Number.isFinite(exitCode)) parts.push(`[exit ${exitCode}]`);
  return parts.join('\n');
}

function pickMostIdleHostId() {
  const list = state.hosts || [];
  if (!list.length) return '';
  let best = list[0].host_id;
  let bestScore = Infinity;
  for (const h of list) {
    const live = hostLiveState.byId.get(h.host_id);
    const res = live?.ok ? live.resources : h.last_resources?.resources;
    const cpu = Number.isFinite(res?.cpu_busy_percent) ? res.cpu_busy_percent : 999;
    const memUsed = Number.isFinite(res?.memory_used_percent) ? res.memory_used_percent : 50;
    const score = cpu + memUsed * 0.25;
    if (score < bestScore) {
      bestScore = score;
      best = h.host_id;
    }
  }
  return best;
}

function extractNetlistCodeBlock(text) {
  if (typeof text !== 'string') return '';
  const blocks = [...text.matchAll(/```(?:spectre|spice|scs|sp|cir|text)?\r?\n([\s\S]*?)```/gi)].map(m => m[1].trim()).filter(Boolean);
  const spiceBlock = blocks.find(b => /simulator\s+lang=|tran\s+|ac\s+|dc\s+|\.tran|\.ac|vsource|resistor|capacitor/i.test(b));
  return spiceBlock || blocks[0] || '';
}

function buildDirectPreparePayload() {
  const payload = {
    run_key: directDraft.run_key.trim(),
    netlist_text: directDraft.netlist_text,
    backend: directDraft.backend,
    simulator: directDraft.simulator,
    output_format: directDraft.output_format,
    cpus: Number(directDraft.cpus),
    memory_gib: Number(directDraft.memory_gib),
    wall_seconds: Number(directDraft.wall_seconds),
    remote_python: directDraft.remote_python.trim() || '/usr/bin/python3',
    remote_root: directDraft.remote_root.trim() || '.spiceowl-runs',
    recovery_policy: {
      enabled: !!directDraft.rec_enabled,
      max_recovery_attempts: Number(directDraft.rec_max_attempts),
      max_memory_bytes: Math.round(Math.max(Number(directDraft.rec_max_memory_gib), Number(directDraft.memory_gib)) * 2**30),
      max_elapsed_seconds: Math.max(60, Math.round(Number(directDraft.rec_max_elapsed_min) * 60)),
      retry_on_license: !!directDraft.rec_retry_license,
      license_backoff_seconds: Number(directDraft.rec_license_backoff),
      retry_on_oom: !!directDraft.rec_retry_oom,
      oom_memory_multiplier: Number(directDraft.rec_oom_multiplier) || 2.0,
      allow_host_relocation: !!directDraft.rec_allow_relocate,
    },
  };
  if (directDraft.target_mode === 'pool') {
    payload.host_ids = state.hosts.slice(0, 32).map(h => h.host_id);
  } else {
    payload.host_id = directDraft.host_id;
  }
  const includes = directDraft.include_dirs.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  if (includes.length) payload.include_dirs = includes;
  const supKeys = Object.keys(simSourceState.supportFiles || {});
  if (supKeys.length) payload.support_files = {...simSourceState.supportFiles};
  if (/^[a-f0-9]{40}$/.test(simSourceState.sourceCommit || '')) payload.source_commit = simSourceState.sourceCommit;
  const metaProject = (simSourceState.projectName || simSourceState.libraryName || '').trim();
  const metaLibrary = (simSourceState.libraryName || '').trim();
  const metaCell = (simSourceState.cellName || (simSourceState.fileName ? simSourceState.fileName.replace(/\.[^.]+$/, '') : '')).trim();
  const metaView = (simSourceState.viewId || '').trim();
  if (metaProject) payload.project_name = metaProject.slice(0, 160);
  if (metaLibrary) payload.library_name = metaLibrary.slice(0, 160);
  if (metaCell) payload.cell_name = metaCell.slice(0, 160);
  if (metaView) payload.view_name = metaView.slice(0, 120);
  if (simSourceState.origin && simSourceState.origin !== 'none') payload.source_origin = simSourceState.origin;
  if (typeof directDraft.submission_group_id === 'string' && directDraft.submission_group_id.trim()) {
    payload.submission_group_id = directDraft.submission_group_id.trim().slice(0, 160);
  }
  if (typeof directDraft.submission_label === 'string' && directDraft.submission_label.trim()) {
    payload.submission_label = directDraft.submission_label.trim().slice(0, 160);
  }
  const mods = directDraft.env_modules.split(/[,\s]+/).map(s => s.trim()).filter(Boolean);
  const scs = directDraft.env_scripts.split(/[,\r\n]+/).map(s => s.trim()).filter(Boolean);
  if (mods.length || scs.length) payload.remote_env = {modules: mods, setup_scripts: scs, shell: 'bash'};
  if (directDraft.backend === 'lsf') {
    payload.scheduler = {queue: directDraft.queue.trim(), exclusive: !!directDraft.exclusive};
    if (directDraft.project.trim()) payload.scheduler.project = directDraft.project.trim();
    if (directDraft.job_group.trim()) payload.scheduler.job_group = directDraft.job_group.trim();
  } else if (directDraft.backend === 'slurm') {
    payload.scheduler = {partition: directDraft.partition.trim(), exclusive: !!directDraft.exclusive};
    if (directDraft.account.trim()) payload.scheduler.account = directDraft.account.trim();
    if (directDraft.qos.trim()) payload.scheduler.qos = directDraft.qos.trim();
  }
  return payload;
}

async function quickLaunchDirectSimulation() {
  if (isPublicDemo() || directState.busy) return;
  if (!directDraft.netlist_text.trim()) {
    toast('请先通过「打开 Library Manager」从远端电路库 / Virtuoso schematic 或本地导入网表，或直接粘贴网表。');
    return;
  }
  if (!state.hosts.length) {
    toast('还没有连接服务器，请先回「首页与连接」接入服务器。');
    return;
  }
  directState.busy = true;
  directState.error = null;
  directState.quickLaunchError = null;
  directState.quickLaunchNote = '⚡ 正在一键准备、上传并启动仿真…';
  render();
  try {
    const res = await api('/api/direct/submit', {
      method: 'POST',
      body: {...buildDirectPreparePayload(), recheck_resources: false},
    });
    const runId = res?.run?.run_id || '';
    const hostId = res?.run?.host_id || directDraft.host_id || '';
    if (runId) {
      directState.selectedId = runId;
      overviewState.selectedRunId = runId;
    }
    directDraft.run_key = '';
    directState.quickLaunchNote = `🚀 仿真 ${runId} 已在 ${hostId} 成功启动！`;
    hostLiveState.loaded = false;
    toast(`🚀 仿真 ${runId} 已成功启动！可查看任务控制或回「服务器池资源」查看紫色个人资源条。`);
  } catch (error) {
    directState.quickLaunchError = error.message;
    directState.quickLaunchNote = null;
    toast(error.message);
  } finally {
    directState.busy = false;
    await refreshDirect();
  }
}

function formatCodexErrorMessage(error) {
  const raw = String(error?.message || '请求失败');
  if (/Codex reused an earlier turn identity/i.test(raw)) {
    return `${raw}（旧会话回合冲突，请点上方「一键归档并恢复对话」或「新对话」）`;
  }
  return raw;
}

async function sendPromptToSimAgent(promptText) {
  if (!isStandaloneAgent() || isCircuitGitManagedEntry() || codexPanelState.busy || codexActiveTurn()) return;
  const userText = String(promptText || '').trim();
  if (!userText) return;
  codexPanelState.busy = true;
  codexPanelState.error = null;
  codexPanelState.turnStartedAt = Date.now();
  codexPanelState.lastTurnStatus = 'running';
  codexPanelState.lastTurnDurationMs = null;
  renderCodexActivity();
  let request = null;
  try {
    if (state.hosts.length && (!hostLiveState.loaded || Date.now() - hostLiveState.loadedAt > 60000) && !hostLiveState.loading) {
      await Promise.race([
        refreshHostLiveStatus({silent: true}),
        new Promise(resolve => setTimeout(resolve, 4000)),
      ]);
    }
    if (!codexPanelState.status?.connected) {
      await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload({includeModel: true, includeProfile: true})});
      await refreshCodexStatus();
      void loadCodexCatalogAndAuth({force: true});
    }
    if (!codexPanelState.status?.thread_id) {
      const th = await api('/api/codex/thread', {method: 'POST'});
      codexPanelState.selectedThread = th.thread_id || null;
      await refreshCodexStatus();
    }
    openCodexEvents();
    const fullText = `${buildSimAgentWorkspaceContext()}\n\n${userText}`;
    request = {
      thread_id: codexPanelState.status.thread_id,
      text: fullText.slice(0, 23800),
      request_key: `codex-${crypto.randomUUID()}`,
      ...(codexPanelState.model.trim() ? {model: codexPanelState.model.trim()} : {}),
      ...(codexPanelState.reasoningEffort ? {reasoning_effort: codexPanelState.reasoningEffort} : {}),
    };
    sessionStorage.setItem(CODEX_PENDING_KEY, JSON.stringify({
      thread_id: request.thread_id,
      request_key: request.request_key,
      text: userText.slice(0, 3900),
    }));
    codexPanelState.pending = {thread_id: request.thread_id, request_key: request.request_key, text: userText};
    codexItem(codexThread(request.thread_id), 'request:' + request.request_key, 'user', {
      text: userText,
      status: 'unconfirmed',
      requestKey: request.request_key,
    });
    codexPanelState.draft = '';
    if ($('#codex-message')) $('#codex-message').value = '';
    renderCodexActivity();
    const receipt = await api('/api/codex/message', {method: 'POST', body: request});
    if (receipt.request_key === request.request_key && !receipt.recovery_required) {
      confirmCodexPending(receipt.request_key, receipt.turn_id);
    }
    await refreshCodexStatus();
  } catch (error) {
    const statusOk = await refreshCodexStatus().catch(() => false);
    const status = codexPanelState.status || {};
    const serverRejected = Boolean(error?.status || error?.code);
    const notPendingOnServer = Boolean(statusOk && request && status.request_key !== request.request_key);
    const shouldClearPending = !request || serverRejected || Boolean(status.recovery_required) || notPendingOnServer;
    codexPanelState.turnStartedAt = null;
    codexPanelState.lastTurnStatus = 'failed';
    if (shouldClearPending) {
      const pending = codexPanelState.pending;
      const reqKey = request?.request_key || pending?.request_key;
      const threadId = request?.thread_id || pending?.thread_id;
      if (reqKey && threadId) {
        const uItem = codexThread(threadId)?.items.find(row => row.requestKey === reqKey);
        if (uItem && uItem.status === 'unconfirmed') uItem.status = 'failed';
      }
      codexPanelState.pending = null;
      try { sessionStorage.removeItem(CODEX_PENDING_KEY); } catch { /* ignore */ }
    }
    const msg = formatCodexErrorMessage(error);
    codexPanelState.error = msg;
    toast(msg);
  } finally {
    codexPanelState.busy = false;
    renderCodexActivity();
  }
}

function buildSimAgentContextSummary() {
  const hostLines = (state.hosts || []).map(h => {
    const live = hostLiveState.byId.get(h.host_id);
    const r = live?.ok ? live.resources : h.last_resources?.resources;
    const cpuCount = Number.isFinite(r?.cpu_count) ? r.cpu_count : null;
    const cpuBusy = Number.isFinite(r?.cpu_busy_percent) ? r.cpu_busy_percent : null;
    const freeCores = cpuCount != null && cpuBusy != null ? Math.max(0, Math.round(cpuCount * (100 - cpuBusy) / 100)) : null;
    const cpu = cpuBusy != null ? `${cpuBusy.toFixed(1)}%/${cpuCount || '?'}核${freeCores != null ? '(约空闲' + freeCores + '核)' : ''}` : '未采样';
    const memAvail = Number.isFinite(r?.memory_available_bytes) ? (r.memory_available_bytes / 2**30).toFixed(0) : '';
    const memTotal = Number.isFinite(r?.memory_total_bytes) ? (r.memory_total_bytes / 2**30).toFixed(0) : '';
    const mem = memAvail ? `可用内存${memAvail}${memTotal ? '/' + memTotal : ''}GiB` : '';
    const simCnt = Number.isFinite(live?.simulations?.active_count) ? `运行中仿真${live.simulations.active_count}个` : '';
    const sims = Object.keys(h.simulators || {}).filter(k => h.simulators[k]).join('/');
    return `${h.host_id}(CPU ${cpu}${mem ? ', ' + mem : ''}${simCnt ? ', ' + simCnt : ''}${sims ? ', 支持' + sims : ''})`;
  });
  const licFeatures = hostLiveState.licenses?.features || [];
  const licLines = licFeatures.slice(0, 12).map(f => `${f.label}:${f.in_use}/${f.issued}(余${f.available})`);
  const licText = licLines.length
    ? `SPICE FlexLM License（已实时采样）：${licLines.join('，')}。`
    : 'SPICE FlexLM License：当前服务器池未返回 FlexLM 许可证详情（无需通过 SSH 逐台探测）。';
  const tsText = hostLiveState.observedAt ? `（采样时间 ${hostLiveState.observedAt}，已由本机连接器实时采集，可直接用于选机，无需再调 spiceowl_scan_resources 或 spiceowl_probe_host）` : '';
  let maestroNote = '';
  if (simSourceState.maestroConfig) {
    const mc = simSourceState.maestroConfig;
    const anStr = (mc.analyses || []).map(a => a.stop ? `${a.type}(stop=${a.stop})` : a.type).join(', ');
    const enCorners = (mc.corners || []).filter(c => c.enabled).map(c => c.name).join('/');
    maestroNote = `当前电路来自 Virtuoso ${simSourceState.libraryName || ''}/${simSourceState.cellName || simSourceState.fileName}，已检测 Maestro 配置（分析：${anStr || '未指定'}；变量 ${Object.keys(mc.variables || {}).length} 个${enCorners ? `；启用工艺角 ${enCorners}` : ''}）。`;
  }
  return `当前已连接服务器${tsText}：${hostLines.join('；') || '暂无'}。${licText}${maestroNote}`;
}

function directAgentSetupPanel(hostsList) {
  const pub = isPublicDemo();
  if (pub) {
    const standbyAgentCard = `
      <section class="sim-agent-card" data-sim-agent-mode="standby" data-public-demo-info="direct">
        <div class="sim-card-head">
          <h2>✧ Agent 仿真配置助手 <span class="chip">未连接本机</span></h2>
          <div class="direct-actions">
            <button type="button" class="button primary small" data-action="connector-open">连接本机</button>
          </div>
        </div>
        <div class="sim-perm-slot">
          <div class="sim-perm-bar is-preview" role="group" aria-label="权限模式预览（连接本机后可切换）">
            <button type="button" class="sim-perm-btn" disabled>🔒 安全托管</button>
            <button type="button" class="sim-perm-btn" disabled>⚡ 满血受控</button>
            <button type="button" class="sim-perm-btn" disabled>🚀 满血全权</button>
          </div>
        </div>
        <div class="sim-standby-empty">
          <strong>连接本机连接器后即可使用 Agent 辅助仿真</strong>
          <p>无需手填 API Key。连上本机连接器并授权 Codex 后，即可直接用自然语言查找远端电路库、修改参数、提交 Spectre/ngspice 仿真，并在完成后自动生成交互式 HTML 网页报告。</p>
          <div class="direct-actions" style="justify-content:center">
            <button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button>
            <a class="button secondary" href="#quickstart">首页引导 →</a>
          </div>
        </div>
        <div class="codex-composer sim-ai-composer">
          <textarea rows="2" disabled placeholder="连接本机连接器后即可向 AI 提问或描述仿真需求…"></textarea>
          <div>
            <span class="subtle-note">连接本机后自动附带当前电路、Maestro 与实时服务器余量</span>
            <div class="sim-ai-composer-actions">
              <button class="button primary small" type="button" disabled>发送</button>
            </div>
          </div>
        </div>
      </section>`;

    const standbyConfigCard = `
      <section class="sim-config-card">
        <div class="sim-card-head">
          <h2>▷ 仿真配置与一键启动</h2>
          <span class="subtle-note">未连接本机连接器</span>
        </div>
        <div class="sim-source-bar" data-standalone-library-entry="true">
          <div class="sim-source-meta">
            <div class="sim-source-title">
              <strong>📚 选择电路项目或导入网表</strong>
              <span class="chip">待连接</span>
            </div>
            <small>连接本机后可浏览 SSH 服务器上的 Virtuoso schematic / cds.lib 与网表，或导入本地项目文件夹。</small>
          </div>
          <div class="direct-actions" style="flex:none">
            <button type="button" class="button secondary small" data-action="connector-open">连接本机后打开</button>
          </div>
        </div>
        <div class="direct-grid">
          <label class="direct-wide">目标服务器
            <select disabled>
              <option value="">请先连接本机连接器</option>
            </select>
          </label>
          <label>仿真器
            <select disabled>
              <option value="spectre" selected>Cadence Spectre</option>
              <option value="ngspice">ngspice</option>
            </select>
          </label>
          <label>任务名称
            <input value="${escape(directDraft.run_key)}" disabled placeholder="sim-first-01">
          </label>
        </div>
        <div class="direct-file-row" style="margin-top:10px">
          <label>网表内容（input.scs · 连接后可从 Library Manager 导入或由左侧 Agent 填入）</label>
        </div>
        <textarea class="direct-netlist" disabled placeholder="连接本机连接器后，可从远端 Virtuoso schematic / 电路库导入网表，或让左侧 Agent 自动读取并配置仿真…"></textarea>
        <div class="direct-actions" style="margin-top:12px">
          <button type="button" class="button primary" data-action="connector-open">🔌 连接本机以启动仿真</button>
          <a class="button secondary" href="#local">安装本机连接器</a>
        </div>
      </section>`;

    return `<div class="sim-setup-grid">${standbyAgentCard}${standbyConfigCard}</div>`;
  }

  const bestHostId = pickMostIdleHostId();
  const bestLive = bestHostId ? hostLiveState.byId.get(bestHostId) : null;
  const bestRes = bestLive?.ok ? bestLive.resources : hostsList.find(h => h.host_id === bestHostId)?.last_resources?.resources;
  const status = codexPanelState.status;
  const agentReady = Boolean(status?.connected);

  const hostOptionLabel = h => {
    const lv = hostLiveState.byId.get(h.host_id);
    const r = lv?.ok ? lv.resources : h.last_resources?.resources;
    const cpu = Number.isFinite(r?.cpu_busy_percent) ? `CPU ${r.cpu_busy_percent.toFixed(1)}%` : '';
    const mem = Number.isFinite(r?.memory_available_bytes) ? `空闲 ${(r.memory_available_bytes / 2**30).toFixed(0)} GiB` : '';
    const rec = h.host_id === bestHostId && cpu ? ' · 推荐' : '';
    const extra = [cpu, mem].filter(Boolean).join(' · ');
    return `${h.host_id}${extra ? `（${extra}${rec}）` : ''}`;
  };

  const schedBox = directDraft.backend === 'lsf'
    ? `<div class="direct-sched-box"><strong>LSF 集群参数（bsub）</strong><div class="direct-grid"><label>Queue（必填）<input id="direct-queue" value="${escape(directDraft.queue)}" placeholder="analog_long" required></label><label>Project（可选）<input id="direct-project" value="${escape(directDraft.project)}" placeholder="adc_proj"></label><label class="direct-wide">Job group（可选）<input id="direct-job-group" value="${escape(directDraft.job_group)}" placeholder="/analog/sim"></label></div><div class="direct-check-row"><label><input id="direct-exclusive" type="checkbox" ${directDraft.exclusive ? 'checked' : ''}> 独占计算节点 (-x)</label></div></div>`
    : directDraft.backend === 'slurm'
    ? `<div class="direct-sched-box"><strong>Slurm 集群参数（sbatch）</strong><div class="direct-grid"><label>Partition（必填）<input id="direct-partition" value="${escape(directDraft.partition)}" placeholder="sim_compute" required></label><label>Account（可选）<input id="direct-account" value="${escape(directDraft.account)}" placeholder="analog_lab"></label><label class="direct-wide">QoS（可选）<input id="direct-qos" value="${escape(directDraft.qos)}" placeholder="normal"></label></div><div class="direct-check-row"><label><input id="direct-exclusive" type="checkbox" ${directDraft.exclusive ? 'checked' : ''}> 独占计算节点 (--exclusive)</label></div></div>`
    : '';

  const recBox = `<details class="host-form-details" ${directDraft.rec_enabled ? 'open' : ''}><summary>夜间有界自动恢复（OOM 扩内存 / License 退避重试）</summary><div class="direct-check-row"><label><input id="direct-rec-enabled" type="checkbox" ${directDraft.rec_enabled ? 'checked' : ''}> 启用有界自动恢复</label></div><div class="direct-grid"><label>最大恢复次数 (0–5)<input id="direct-rec-attempts" type="number" min="0" max="5" value="${escape(directDraft.rec_max_attempts)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>内存上限 (GiB)<input id="direct-rec-maxmem" type="number" min="1" max="16384" value="${escape(directDraft.rec_max_memory_gib)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>许可证退避 (秒)<input id="direct-rec-backoff" type="number" min="0" max="3600" value="${escape(directDraft.rec_license_backoff)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>时间预算 (分钟)<input id="direct-rec-elapsed" type="number" min="1" max="10080" value="${escape(directDraft.rec_max_elapsed_min)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label></div><div class="direct-check-row"><label><input id="direct-rec-lic" type="checkbox" ${directDraft.rec_retry_license ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> License 退避重试</label><label><input id="direct-rec-oom" type="checkbox" ${directDraft.rec_retry_oom ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> OOM 自动内存翻倍</label><label><input id="direct-rec-relocate" type="checkbox" ${directDraft.rec_allow_relocate ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> 允许迁移空闲主机</label></div></details>`;

  const circuitGitManaged = isCircuitGitManagedEntry();
  const activeThread = codexPanelState.threads.find(item => item.id === codexPanelState.selectedThread);
  const hasChatMessages = Boolean((activeThread?.items || []).length || codexPanelState.pending);
  const effortNameMap = {off: '关闭', none: '关闭', minimal: '极简', low: '低', medium: '中', high: '高', xhigh: '很高', max: '极高'};
  const activeModelObj = (codexPanelState.models || []).find(m => m.id === codexPanelState.model) || (codexPanelState.models || [])[0];
  const dynamicEfforts = Array.isArray(activeModelObj?.supportedReasoningEfforts) && activeModelObj.supportedReasoningEfforts.length
    ? activeModelObj.supportedReasoningEfforts
    : ['low', 'medium', 'high', 'xhigh'];
  const effLabels = [['', '沿用会话'], ...dynamicEfforts.map(v => [v, effortNameMap[v] || v])];
  const modelOptions = [
    `<option value="" ${!codexPanelState.model ? 'selected' : ''}>跟随默认${codexPanelState.defaultModel ? ' · ' + escape(codexPanelState.defaultModel) : ''}</option>`,
    ...(codexPanelState.models || []).map(m => `<option value="${escape(m.id)}" ${codexPanelState.model === m.id ? 'selected' : ''}>${escape(m.displayName || m.id)}</option>`),
  ].join('');
  const currentBackendId = effectiveAgentBackendId();
  const currentAgentTitle = activeAgentLabel();
  const backendSwitcherHtml = codexPanelState.backends.length > 0
    ? `<label>Agent 后端<select id="sim-agent-backend-switch" ${codexPanelState.busy || codexActiveTurn() ? 'disabled' : ''}>${renderAgentBackendOptions(currentBackendId)}</select></label>`
    : '';

  const isMcpMode = codexPanelState.connectMode === 'mcp';
  syncMcpLiveUiPoller();
  const agentCard = (isStandaloneAgent() && !circuitGitManaged) ? `
    <section class="sim-agent-card" data-sim-agent-mode="standalone">
      <div class="sim-card-head">
        <h2>✧ Agent 仿真配置助手 ${isMcpMode ? chip('MCP 联动', 'green') : `<span id="codex-runtime-state">${simAgentStatusChip(status)}</span>${agentReady ? chip(currentAgentTitle, 'blue') : ''}`}<span id="codex-perm-chip">${simAgentPermissionChip(codexPermissionMode())}</span></h2>
        <div class="direct-actions">
          ${isMcpMode
            ? `${codexPanelState.backends.length > 0 ? `<select id="sim-agent-backend" class="sim-agent-backend-select" aria-label="选择目标 MCP 客户端" ${codexPanelState.mcpBusy ? 'disabled' : ''}>${renderAgentBackendOptions(currentBackendId)}</select>` : ''}`
            : agentReady
            ? `<button type="button" class="button secondary small sim-ai-gear" data-action="sim-agent-settings" aria-label="AI 设置与连接" aria-expanded="${codexPanelState.settingsOpen ? 'true' : 'false'}" title="Agent 后端、模型与思考强度">⚙</button><button type="button" class="button secondary small" data-action="codex-thread">新对话</button>`
            : `${codexPanelState.backends.length > 0 ? `<select id="sim-agent-backend" class="sim-agent-backend-select" aria-label="选择 Agent 后端" ${codexPanelState.busy ? 'disabled' : ''}>${renderAgentBackendOptions(currentBackendId)}</select>` : ''}<button type="button" class="button primary small" data-action="sim-agent-connect" ${codexPanelState.busy ? 'disabled' : ''}>${codexPanelState.busy ? '连接中…' : `连接 ${escape(currentAgentTitle)}`}</button>`}
        </div>
      </div>
      ${renderAgentProtocolToggle()}
      ${!isPublicDemo() ? `<div id="codex-permission-slot" class="sim-perm-slot">${renderCodexPermissionBar()}</div>` : ''}
      ${isMcpMode ? renderMcpModePanel({compact: false}) : `${agentReady && codexPanelState.settingsOpen ? `
        <div class="sim-ai-settings" role="group" aria-label="AI 设置与连接">
          <div class="sim-ai-settings-account">
            <span>${escape(formatCodexAccountLabel(codexPanelState.authAccount))}</span>
            <div class="direct-actions">
              <button type="button" class="button secondary small" data-action="sim-agent-refresh-models" ${codexPanelState.busy ? 'disabled' : ''}>刷新模型</button>
              <button type="button" class="button secondary small" data-action="codex-disconnect" ${codexPanelState.busy ? 'disabled' : ''}>断开</button>
            </div>
          </div>
          <div class="sim-ai-settings-grid">
            ${backendSwitcherHtml}
            <label>模型
              <select id="sim-ai-model" ${codexPanelState.busy || codexActiveTurn() ? 'disabled' : ''}>${modelOptions}</select>
            </label>
            <label>思考强度
              <select id="sim-ai-effort" ${codexPanelState.busy || codexActiveTurn() ? 'disabled' : ''}>${effLabels.map(([v, l]) => `<option value="${v}" ${codexPanelState.reasoningEffort === v ? 'selected' : ''}>${l}</option>`).join('')}</select>
            </label>
          </div>
          <small class="subtle-note">支持原生 Codex 与通用 ACP 协议（Gemini、Claude Code、DeepSeek、Cursor、OpenCode、Kimi），已内置 SpiceOwl 5 大加速 Skill；日常查库/改参推荐选 Low/Medium 或 Flash 档响应更快。</small>
        </div>` : ''}
      <div id="sim-agent-guide" class="sim-agent-guide" ${hasChatMessages ? 'hidden' : ''}>
        <p class="subtle-note">直接用自然语言描述你想跑的仿真，或点下方快捷指令；对话开始后引导会自动收起。</p>
        <div class="sim-prompt-chips">
          <button type="button" class="sim-prompt-chip" data-action="sim-agent-prompt" data-kind="pick_host" ${codexPanelState.busy ? 'disabled' : ''}>🎯 挑最空闲服务器并核对 SPICE License</button>
          <button type="button" class="sim-prompt-chip" data-action="sim-agent-prompt" data-kind="review_netlist" ${codexPanelState.busy ? 'disabled' : ''}>📝 检查当前网表与仿真配置</button>
          <button type="button" class="sim-prompt-chip" data-action="sim-agent-prompt" data-kind="pvt_plan" ${codexPanelState.busy ? 'disabled' : ''}>▦ 规划 PVT Corner / MC 扫描方案</button>
        </div>
      </div>
      <div id="codex-notices" class="codex-notices"></div>
      ${(() => {
        const linked = directState.agentLinkedRunId
          ? ((directState.runs || []).find(r => r.run_id === directState.agentLinkedRunId) || (directState.detail?.run_id === directState.agentLinkedRunId ? directState.detail : null))
          : null;
        if (!linked) return '';
        const st = classifyDirectRunState(linked);
        const org = resolveRunOrganization(linked);
        return `<div class="sim-linked-run-bar" data-linked-run-id="${escape(linked.run_id)}">
          <div class="sim-linked-run-meta">
            <span>🔗 已对接任务 <code>${escape(linked.run_id)}</code></span>
            ${chip(st.label, st.color)}
            <small>${escape(org.project)} / ${escape(org.testbench)} · 可直接向 AI 提问、修改网表后重提，或让 AI 启动/删除</small>
          </div>
          <div class="sim-linked-run-actions">
            ${['prepared', 'stage_incomplete'].includes(linked.state) ? `<button type="button" class="button primary small" data-action="overview-launch-now" data-id="${escape(linked.run_id)}" ${directState.busy ? 'disabled' : ''}>🚀 启动原任务</button>` : ''}
            <button type="button" class="button secondary small" data-action="sim-agent-unlink-run">取消关联</button>
          </div>
        </div>`;
      })()}
      <div id="codex-timeline" class="sim-agent-timeline" role="log" aria-live="polite" aria-label="Agent 仿真配置对话"></div>
      <div id="codex-approvals" class="codex-approvals"></div>
      <form id="sim-agent-form" class="codex-composer sim-ai-composer">
        <textarea id="codex-message" maxlength="4000" rows="2" placeholder="向 AI 提问或描述仿真需求（Enter 发送，Shift+Enter 换行）…">${escape(codexPanelState.draft)}</textarea>
        <div>
          <span id="codex-composer-hint" class="subtle-note">${escape(codexComposerHint(codexPermissionMode()))}</span>
          <div class="sim-ai-composer-actions">
            <button id="codex-stop" class="button secondary small sim-ai-stop" type="button" data-action="codex-interrupt" ${codexActiveTurn() || codexPanelState.pending ? '' : 'hidden'} ${codexPanelState.interrupting ? 'disabled' : ''}>⏹ 停止</button>
            <button id="codex-send" class="button primary small" type="submit" ${codexPanelState.busy || codexActiveTurn() ? 'disabled' : ''}>发送</button>
          </div>
        </div>
      </form>`}
    </section>` : `
    <section class="sim-agent-card" data-sim-agent-mode="circuitgit">
      <div class="sim-card-head"><h2>✧ ChipDock 协同 Agent</h2>${chip('已复用 ChipDock 对话', 'green')}</div>
      <p class="subtle-note">当前已由 ChipDock 统一托管项目与 AI 助手（Codex / ACP）对话，不再重复启动第二个 Agent。点击下方可携带当前仿真上下文直接回到 ChipDock AI 面板。</p>
      <div class="direct-actions" style="flex-wrap:wrap">
        ${isCircuitGitEmbedded()
          ? `<button type="button" class="button primary small" data-action="circuitgit-ask-agent" data-prompt="请结合当前 SpiceOwl 仿真上下文，帮我检查配置并准备提交仿真。">✧ 在 ChipDock AI 中继续</button>
             <button type="button" class="button secondary small" data-action="circuitgit-ask-agent" data-prompt="请读取 SpiceOwl 最新服务器池状态与最近仿真结果，帮我分析瓶颈或异常。">分析服务器与结果</button>
             <button type="button" class="button secondary small" data-action="circuitgit-ask-agent" data-prompt="请帮我检查并优化 SpiceOwl 的 night_watch.py 夜间值守规则。">调整夜间值守</button>`
          : `<a class="button primary small" href="${escape(simSourceState.returnUrl || circuitGitEntry)}" target="_blank" rel="noopener noreferrer">回到 ChipDock 对话 ↗</a>`}
      </div>
    </section>`;

  const bestBanner = bestHostId && Number.isFinite(bestRes?.cpu_busy_percent)
    ? `<div class="sim-rec-host-bar"><span>💡 当前最空闲推荐节点：<strong>${escape(bestHostId)}</strong>（CPU ${bestRes.cpu_busy_percent.toFixed(1)}% · 可用内存 ${Number.isFinite(bestRes.memory_available_bytes) ? (bestRes.memory_available_bytes / 2**30).toFixed(0) + ' GiB' : '—'}）</span>${directDraft.host_id !== bestHostId ? `<button type="button" class="button secondary small" data-action="direct-pick-host" data-id="${escape(bestHostId)}">一键切到 ${escape(bestHostId)}</button>` : '<span>✓ 已选中</span>'}</div>`
    : '';

  const launchBanner = directState.quickLaunchNote
    ? `<div class="sim-launch-status"><strong>${escape(directState.quickLaunchNote)}</strong><div class="direct-actions"><a class="button primary small" href="#overview" data-open-direct-run="${escape(directState.selectedId || '')}">去仿真总览查看与控制 →</a><a class="button secondary small" href="#hosts">回服务器池看紫色资源条</a></div></div>`
    : directState.quickLaunchError
    ? `<div class="sim-launch-status err"><strong>启动未完成：</strong><span>${escape(directState.quickLaunchError)}</span></div>`
    : '';

  const supportEntries = Object.entries(simSourceState.supportFiles || {});

  let sourceBarHtml = '';
  if (circuitGitManaged) {
    const titleBits = [
      simSourceState.projectName || simSourceState.libraryName || 'ChipDock 当前项目',
      simSourceState.cellName || simSourceState.fileName || '',
    ].filter(Boolean);
    const metaBits = [
      simSourceState.entryPath || simSourceState.fileName || '已绑定 ChipDock 入口',
      supportEntries.length ? `含 ${supportEntries.length} 个 include 依赖` : '',
      simSourceState.sourceCommit ? `commit ${simSourceState.sourceCommit.slice(0, 8)}` : '',
    ].filter(Boolean);
    sourceBarHtml = `
      <div class="sim-source-bar is-circuitgit" data-circuitgit-entry="active">
        <div class="sim-source-meta">
          <div class="sim-source-title">
            <strong>◉ ${escape(titleBits.join(' / '))}</strong>
            <span class="chip green">已复用 ChipDock 入口</span>
          </div>
          <small>${escape(metaBits.join(' · '))}</small>
        </div>
        <div class="direct-actions" style="flex:none">
          <button type="button" class="button secondary small" data-action="lib-mgr-open" data-tab="${hostsList.length ? 'ssh' : 'local'}">远端 SSH / Virtuoso 导入</button>
          ${isCircuitGitEmbedded()
            ? `<button type="button" class="button secondary small" data-action="circuitgit-close-embed">← 返回原理图</button>`
            : `<a class="button secondary small" href="${escape(simSourceState.returnUrl || circuitGitEntry)}" target="_blank" rel="noopener noreferrer">回 ChipDock 切换电路 ↗</a>`}
        </div>
      </div>`;
  } else {
    let srcBadge = '未选项目';
    let srcBadgeCls = '';
    let srcTitle = '选择电路项目或导入网表';
    let srcSub = '可浏览已连接 SSH 服务器上的电路库 / cds.lib 与网表，或导入本地项目文件夹（自动保留相对 include 依赖）。';
    if (simSourceState.origin === 'ssh') {
      srcBadge = `SSH · ${simSourceState.sshTarget || simSourceState.sshHostId}`;
      srcBadgeCls = 'green';
      srcTitle = simSourceState.fromSchematic && simSourceState.cellName
        ? `${simSourceState.libraryName ? simSourceState.libraryName + ' / ' : ''}${simSourceState.cellName} (${simSourceState.viewId || 'schematic'})`
        : (simSourceState.fileName || simSourceState.projectName || '远端网表');
      srcSub = [
        simSourceState.fromSchematic
          ? (simSourceState.maestroApplied ? '已通过 Virtuoso schematic 导出并合并 Maestro 仿真配置' : '已通过 Virtuoso schematic 导出纯电路网表')
          : (simSourceState.remotePath || simSourceState.entryPath),
        simSourceState.rnlApplied && simSourceState.rnlStats
          ? `含 RNL 原图几何（${simSourceState.rnlStats.cells || 1} 级 · ${simSourceState.rnlStats.placed || 0} 器件 · ${simSourceState.rnlStats.wires || 0} 连线）`
          : '',
        supportEntries.length ? `含 ${supportEntries.length} 个相对 include 依赖` : '',
      ].filter(Boolean).join(' · ');
    } else if (simSourceState.origin === 'local') {
      srcBadge = '本地项目';
      srcBadgeCls = 'blue';
      srcTitle = simSourceState.projectName && simSourceState.projectName !== simSourceState.fileName
        ? `${simSourceState.projectName} / ${simSourceState.fileName}`
        : (simSourceState.fileName || '本地网表');
      srcSub = [simSourceState.entryPath, supportEntries.length ? `含 ${supportEntries.length} 个相对 include 依赖` : '单文件网表'].filter(Boolean).join(' · ');
    } else if (simSourceState.origin === 'template') {
      srcBadge = '零 PDK 模板';
      srcBadgeCls = '';
      srcTitle = simSourceState.projectName || '内置烟雾模板';
      srcSub = '适合新服务器 1 秒验证 Spectre / ngspice 环境与 PSF 波形。';
    }
    sourceBarHtml = `
      <div class="sim-source-bar" data-standalone-library-entry="true">
        <div class="sim-source-meta">
          <div class="sim-source-title">
            <strong>📚 ${escape(srcTitle)}</strong>
            <span class="chip ${srcBadgeCls}">${escape(srcBadge)}</span>
          </div>
          <small>${escape(srcSub)}</small>
        </div>
        <div class="direct-actions" style="flex:none">
          ${isCircuitGitEmbedded() && directDraft.netlist_text ? `<button type="button" class="button secondary small" data-action="circuitgit-send-rnl">📐 发送到 ChipDock 原理图</button>` : ''}
          <button type="button" class="button primary small" data-action="lib-mgr-open" data-tab="${hostsList.length ? 'ssh' : 'local'}">打开 Library Manager</button>
        </div>
      </div>`;
  }

  const maestroSummaryHtml = simSourceState.maestroConfig ? (() => {
    const mc = simSourceState.maestroConfig;
    const analyses = (mc.analyses || []).map(a => a.stop ? `${a.type} (stop=${a.stop}${a.errpreset ? ', ' + a.errpreset : ''})` : a.type);
    const vars = Object.entries(mc.variables || {});
    const enCorners = (mc.corners || []).filter(c => c.enabled);
    const models = mc.model_files || [];
    return `
      <details class="sim-support-bar" style="margin-top:8px">
        <summary>⚙️ ${simSourceState.maestroApplied ? '已导入' : '已检测到'} Maestro 仿真配置（${escape(mc.view_name || 'maestro')}）· ${analyses.length} 项分析 · ${vars.length} 个变量 · ${models.length} 个模型库${enCorners.length ? ` · ${enCorners.length} 个启用工艺角` : ''}</summary>
        <div class="sim-maestro-grid">
          ${analyses.length ? `<div><strong>分析：</strong><code>${escape(analyses.join(' ; '))}</code></div>` : ''}
          ${vars.length ? `<div><strong>变量：</strong><code>${escape(vars.map(([k, v]) => `${k}=${v}`).join('  '))}</code></div>` : ''}
          ${enCorners.length ? `<div><strong>启用工艺角：</strong>${enCorners.map(c => `<span class="chip">${escape(c.name)}${c.temperature ? ` (${escape(c.temperature)}°C)` : ''}</span>`).join(' ')}</div>` : ''}
          ${models.length ? `<div><strong>模型库：</strong>${models.slice(0, 6).map(m => `<code>${escape((m.path || '').split('/').pop())}${m.section ? ':' + escape(m.section) : ''}</code>`).join(' ')}</div>` : ''}
        </div>
      </details>`;
  })() : '';

  const supportFilesHtml = (supportEntries.length ? `
    <details class="sim-support-bar">
      <summary>📎 已附带 ${supportEntries.length} 个相对 include 依赖文件（启动仿真时将自动与 input.scs 一并上传）</summary>
      <div class="sim-support-list">
        ${supportEntries.map(([rel, txt]) => `<span><code>${escape(rel)}</code> <small>${escape(formatImportByteSize(new TextEncoder().encode(txt).byteLength))}</small></span>`).join('')}
      </div>
      ${!circuitGitManaged ? `<div style="margin-top:8px"><button type="button" class="button secondary small" data-action="direct-clear-support">清除已附带依赖</button></div>` : ''}
    </details>` : '') + maestroSummaryHtml;

  const configCard = `
    <section class="sim-config-card">
      <div class="sim-card-head">
        <h2>▷ 仿真配置与一键启动</h2>
        <span class="subtle-note">${hostsList.length ? `已连接 ${hostsList.length} 台服务器` : '尚未连接服务器'}</span>
      </div>
      ${sourceBarHtml}
      ${bestBanner}
      <form id="direct-prepare-form">
        <div class="direct-grid">
          <label class="direct-wide">目标服务器
            <select id="direct-host-id" ${!hostsList.length ? 'disabled' : ''}>
              ${hostsList.length ? hostsList.map(h => `<option value="${escape(h.host_id)}" ${h.host_id === directDraft.host_id ? 'selected' : ''}>${escape(hostOptionLabel(h))}</option>`).join('') : '<option value="">请先在首页连接服务器</option>'}
            </select>
          </label>
          <label>仿真器
            <select id="direct-simulator">
              <option value="spectre" ${directDraft.simulator === 'spectre' ? 'selected' : ''}>Cadence Spectre</option>
              <option value="ngspice" ${directDraft.simulator === 'ngspice' ? 'selected' : ''}>ngspice</option>
            </select>
          </label>
          <label>任务名称
            <input id="direct-run-key" value="${escape(directDraft.run_key)}" required maxlength="128" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]*" placeholder="sim-first-01">
          </label>
        </div>
        <div class="direct-file-row" style="margin-top:10px">
          <label for="direct-netlist">网表内容（${escape(simSourceState.fileName || 'input.scs')} · 可从 Library Manager 选择、粘贴或由左侧 Agent 填入）</label>
        </div>
        <textarea id="direct-netlist" class="direct-netlist" required placeholder="${circuitGitManaged ? '当前网表已由 CircuitGit 提供…' : '点上方「打开 Library Manager」浏览远端 Virtuoso schematic / 电路库或导入本地网表，也可直接粘贴…'}">${escape(directDraft.netlist_text)}</textarea>
        ${supportFilesHtml}
        <details class="host-form-details" style="margin-top:10px">
          <summary>更多选项（执行后端 SSH/LSF/Slurm · CPU/内存/波形格式 · 远端环境与夜间恢复）</summary>
          <div class="direct-grid" style="margin-top:8px">
            <label>执行后端<select id="direct-backend"><option value="ssh_direct" ${directDraft.backend === 'ssh_direct' ? 'selected' : ''}>SSH 直连工作站</option><option value="lsf" ${directDraft.backend === 'lsf' ? 'selected' : ''}>LSF 集群 (bsub)</option><option value="slurm" ${directDraft.backend === 'slurm' ? 'selected' : ''}>Slurm 集群 (sbatch)</option></select></label>
            <label>选机方式<select id="direct-target-mode"><option value="host" ${directDraft.target_mode === 'host' ? 'selected' : ''}>指定单台主机</option><option value="pool" ${directDraft.target_mode === 'pool' ? 'selected' : ''}>按资源自动推荐</option></select></label>
            <label>CPU 核数<input id="direct-cpus" type="number" min="1" max="4096" value="${escape(directDraft.cpus)}" required></label>
            <label>内存 (GiB)<input id="direct-memory" type="number" min="0.1" step="any" max="16384" value="${escape(directDraft.memory_gib)}" required></label>
            <label>最大时长 (秒)<input id="direct-wall" type="number" min="10" max="604800" value="${escape(directDraft.wall_seconds)}" required></label>
            <label>波形格式<select id="direct-format"><option value="psfbin" ${directDraft.output_format === 'psfbin' ? 'selected' : ''}>PSF Binary</option><option value="psfascii" ${directDraft.output_format === 'psfascii' ? 'selected' : ''}>PSF ASCII</option><option value="psfxl" ${directDraft.output_format === 'psfxl' ? 'selected' : ''}>PSFXL</option></select></label>
            <label>远端 Python3 路径<input id="direct-python" value="${escape(directDraft.remote_python)}"></label>
            <label>远端工作根目录<input id="direct-root" value="${escape(directDraft.remote_root)}" placeholder=".spiceowl-runs"></label>
            <label>远端 Modules（选填）<input id="direct-env-modules" value="${escape(directDraft.env_modules)}" placeholder="cadence/spectre-23.1"></label>
            <label>远端 Setup 脚本（选填）<input id="direct-env-scripts" value="${escape(directDraft.env_scripts)}" placeholder="/opt/cadence/env.sh"></label>
            <label class="direct-wide">Include 目录（每行一个绝对路径，选填）<textarea id="direct-includes" rows="2" placeholder="/opt/pdk/models">${escape(directDraft.include_dirs)}</textarea></label>
          </div>
          ${schedBox}
          ${recBox}
        </details>
        <div class="direct-actions" style="margin-top:12px">
          <button type="button" class="button primary" data-action="direct-quick-launch" ${directState.busy || !hostsList.length ? 'disabled' : ''}>${directState.busy ? '正在准备并启动…' : '🚀 一键准备并启动仿真'}</button>
          <button type="submit" class="button secondary" ${directState.busy || !hostsList.length ? 'disabled' : ''}>仅冻结计划 (Prepare)</button>
        </div>
      </form>
      ${launchBanner}
    </section>`;

  return `<div class="sim-setup-grid">${agentCard}${configCard}</div>`;
}

