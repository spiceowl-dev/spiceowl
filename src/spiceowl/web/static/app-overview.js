'use strict';
/* SpiceOwl Web — Overview hierarchy, report viewer modal, live overview, and host pool cards. */
function currentRun() {
  const hash = location.hash.replace(/^#/, '');
  return state && hash.startsWith('run/') ? state.runs.find(run => run.run_id === hash.slice(4)) : null;
}

function chip(text, color = '') {
  return `<span class="chip ${color}"><i class="dot"></i>${escape(title(text))}</span>`;
}

function runStatus(run) {
  if (run.observation !== 'current') return chip('observation ' + run.observation, 'amber');
  if (run.execution === 'failed') return chip('execution failed', 'red');
  if (run.specification_result === 'fail') return chip('valid · target missed', 'amber');
  if (run.execution === 'completed') return chip('completed', 'green');
  return chip(run.execution, 'blue');
}

function heading(eyebrow, name, subtitle, actions = '') {
  return `<div class="page-heading"><div><div class="eyebrow">${eyebrow}</div><h1>${name}</h1><p class="subtitle">${subtitle}</p></div>${actions}</div>`;
}

function livePending(operation = null) {
  const raw = operation ? pendingGet(livePendingKey(operation)) : pendingGet(LIVE_PENDING) || pendingGet(LIVE_COLLECT_PENDING);
  if (!raw) return null;
  const request = JSON.parse(raw);
  if (!['submit', 'collect'].includes(request.operation) || operation && request.operation !== operation || !request.args || typeof request.idempotency_key !== 'string') throw Error('原请求记录不可读，请在本地客户端核对后继续。');
  return request;
}

async function refreshLive() {
  if (isPublicDemo() || live.loading) return;
  live.loading = true;
  try {
    const value = await api('/api/live/runtime');
    if (value.enabled !== false && (value.enabled !== true || value.runtime?.schema !== 'ic.simulation.runtime.v1' || value.project_id !== value.runtime.project_id)) throw Error('真实仿真快照的项目身份不符。');
    live.enabled = value.enabled; live.projectId = value.project_id || ''; live.runtime = value.runtime; live.error = null;
    const pending = livePending();
    if (pending && !liveDraft.configuration && pending.args.project_id === live.projectId) {
      for (const key of Object.keys(liveDraft)) liveDraft[key] = pending.args[key] || '';
    }
  } catch (error) { live.error = error.message; }
  finally { live.loaded = true; live.loading = false; if (location.hash === '#live') render(); }
}

function liveCollectReady() {
  const candidates=live.runtime?.runs || [];
  return candidates.some(run=>run.run_id===liveDraft.run_id.trim()&&run.configuration===liveDraft.configuration.trim()
    &&run.source_commit===liveDraft.source_commit.trim()&&(!run.project_id||run.project_id===live.projectId)
    &&run.collectable===true);
}

function livePage() {
  let html = heading('STANDALONE SPECTRE', '真实仿真 · CircuitGit', '查看保存的资源与运行记录，明确发起状态检查、仿真提交和结果收集。');
  if (isPublicDemo()) return html + '<section class="panel live-panel" data-public-demo-info="live"><h2>公共演示未启用真实仿真</h2><p>在本地启动服务并配置操作员连接后使用。此页不会访问仿真服务器。</p></section>';
  if (!live.loaded) return html + '<section class="panel live-panel"><p>正在读取连接状态…</p></section>';
  if (!live.enabled) return html + `<section class="panel live-panel" data-live-disabled><h2>真实仿真未启用</h2><p>由本地操作员使用 <code>serve --live-client-config</code> 启动参数指定已配置连接。浏览器不接收配置路径或凭据。</p>${live.error ? `<p class="error-text">${escape(live.error)}</p>` : ''}<button class="button secondary" data-action="live-refresh">刷新连接状态</button></section>`;
  const snapshot = live.runtime || {}, capabilities = snapshot.capabilities || {};
  const hosts = Array.isArray(snapshot.pool?.hosts) ? snapshot.pool.hosts.slice(0, 32) : [];
  const runs = Array.isArray(snapshot.runs) ? snapshot.runs.slice(0, 25) : [];
  const metric = (value, suffix = '') => Number.isFinite(value) ? escape(Number(value.toFixed(1))) + suffix : '未记录';
  const disabled = allowed => live.busy || !allowed ? 'disabled' : '';
  let pending = null, submitPending = null, collectPending = null;
  try { submitPending = livePending('submit'); collectPending = livePending('collect'); pending = submitPending || collectPending; } catch (error) { live.error = error.message; }
  html += `<div class="live-workspace"><section class="panel live-panel"><div class="section-title"><h2>执行身份</h2>${chip('CircuitGit 已配置', 'green')}</div><p class="subtle-note">项目由操作员连接固定。配置、完整提交和运行 ID 必须与目标记录一致。</p><div class="live-input-grid"><label>项目<input id="live-project" value="${escape(live.projectId)}" disabled></label><label>配置 ID<input id="live-configuration" ${live.busy ? 'disabled' : ''} value="${escape(liveDraft.configuration)}" maxlength="180" autocomplete="off" placeholder="tran"></label><label class="live-wide">源提交 · 40 位 SHA<input id="live-source-commit" ${live.busy ? 'disabled' : ''} value="${escape(liveDraft.source_commit)}" maxlength="40" autocomplete="off" spellcheck="false"></label><label class="live-wide">已有运行 ID<input id="live-run-id" ${live.busy ? 'disabled' : ''} value="${escape(liveDraft.run_id)}" maxlength="180" autocomplete="off" spellcheck="false" placeholder="从下方运行记录选取，或输入准确 ID"></label></div><div class="live-actions"><button class="button primary" data-action="live-submit" ${disabled(capabilities.direct_submit && !submitPending)}>提交新仿真</button><button class="button secondary" data-action="live-status" ${disabled(true)}>读取运行状态</button><button class="button secondary" data-action="live-collect" ${disabled(capabilities.direct_collect && !collectPending && liveCollectReady())}>收集结果</button><button class="button secondary" data-action="live-watch" ${disabled(capabilities.monitor)}>开启后台监控</button><button class="button secondary" data-action="live-unwatch" ${disabled(capabilities.monitor)}>停止监控</button></div><p class="subtle-note">停止监控仅停止观察；执行、数据有效性与指标结果分别报告。</p>${pending ? '<p class="live-pending" role="status">原请求键已保存。结果未确认前保留同一请求，不会自动再次提交。</p>' : ''}${submitPending ? '<button class="button secondary small" data-action="live-lookup">查询原提交映射</button>' : ''}${live.busy ? '<p role="status">正在处理明确请求…</p>' : ''}${live.error ? `<p class="error-text" role="alert">${escape(live.error)}</p>` : ''}${live.receipt ? `<div class="live-receipt" role="status"><strong>操作回执</strong><p>状态：${escape(live.receipt.state || live.receipt.status || live.receipt.watch_state || '已返回')}</p>${live.receipt.run_id ? `<code>${escape(live.receipt.run_id)}</code>` : ''}${live.receipt.error_code ? `<p>${escape(live.receipt.error_code)}</p>` : ''}</div>` : ''}</section>`;
  html += `<section class="panel live-panel"><div class="section-title"><h2>资源服务器</h2><div class="live-actions"><button class="button secondary small" data-action="live-refresh" ${disabled(true)}>刷新保存记录</button><button class="button primary small" data-action="live-scan" ${disabled(capabilities.scan && !snapshot.pool?.scan_in_progress)}>检查配置的服务器</button></div></div><p class="subtle-note">资源检查时间：${escape(snapshot.pool?.checked_at || '未检查')}。资源数据是观察值；刷新保存记录不会执行 SSH。</p>${snapshot.pool?.scan_in_progress ? '<p role="status">资源检查进行中…</p>' : ''}<div class="live-table-wrap"><table class="live-table"><thead><tr><th>服务器</th><th>连接</th><th>CPU 使用率 / 核数</th><th>可用 / 总内存</th><th>观察时间</th></tr></thead><tbody>${hosts.map(host => `<tr><td>${escape(host.label || host.host_id)}<br><code>${escape(host.host_id)}</code></td><td>${host.reachable === true ? '已验证' : '未确认'}${host.error_code ? `<br>${escape(host.error_code)}` : ''}</td><td>${metric(host.cpu_busy_percent, '%')} / ${metric(host.cpu_count)}</td><td>${metric(Number.isFinite(host.memory_available_bytes) ? host.memory_available_bytes / 2**30 : null, ' GiB')} / ${metric(Number.isFinite(host.memory_total_bytes) ? host.memory_total_bytes / 2**30 : null, ' GiB')}</td><td>${escape(host.observed_at || '未记录')}</td></tr>`).join('') || '<tr><td colspan="5">尚无资源记录。点击明确检查后查看结果。</td></tr>'}</tbody></table></div></section>`;
  html += `<section class="panel live-panel"><div class="section-title"><h2>真实运行记录</h2><span class="section-note">快照读取：${escape(snapshot.read_at || '未记录')}</span></div><div class="live-run-list">${runs.map(run => {
    const diagnosis = Array.isArray(run.diagnostics?.diagnostics) ? run.diagnostics.diagnostics.slice(0, 8) : [];
    return `<article class="live-run"><div class="section-title"><h3>${escape(run.run_id)}</h3><button class="button secondary small" data-action="live-select" data-id="${escape(run.run_id)}">使用此运行</button></div><div class="live-dimensions"><span>执行：<strong>${escape(title(run.execution?.state))}</strong></span><span>观察：<strong>${escape(title(run.monitor?.state))}</strong></span><span>数据：<strong>${escape(title(run.acceptance?.data_validity))}</strong></span><span>指标：<strong>${escape(title(run.acceptance?.specification))}</strong></span></div><p class="live-identity">配置 ${escape(run.configuration)} · 服务器 ${escape(run.execution_target?.host_id || '未记录')}<br><code>${escape(run.source_commit)}</code></p><p class="subtle-note">最近成功观察：${escape(run.monitor?.last_success_at || '未记录')} · 下一次检查：${escape(run.monitor?.next_check_at || '未安排')}</p>${diagnosis.map(item => `<div class="live-diagnostic"><strong>${escape(item.code || item.category)}</strong>${item.redacted_excerpt ? `<pre>${escape(item.redacted_excerpt)}</pre>` : ''}<ul>${(Array.isArray(item.suggested_actions) ? item.suggested_actions : []).slice(0, 4).map(action => `<li>${escape(action)}</li>`).join('')}</ul></div>`).join('')}</article>`;
  }).join('') || '<p class="muted">当前项目尚无真实运行记录。</p>'}</div></section></div>`;
  return html;
}

function liveArguments(operation) {
  const result = {project_id: live.projectId};
  if (operation === 'scan') return result;
  for (const key of ['configuration', 'source_commit']) result[key] = liveDraft[key].trim();
  if (!/^[A-Za-z0-9_][A-Za-z0-9_.-]{0,179}$/.test(result.configuration) || !/^[a-f0-9]{40}$/.test(result.source_commit)) throw Error('请填写配置 ID 和 40 位小写源提交 SHA。');
  if (operation !== 'submit') {
    result.run_id = liveDraft.run_id.trim();
    if (!/^[A-Za-z0-9_-]{1,180}$/.test(result.run_id)) throw Error('请填写准确的已有运行 ID。');
  }
  return result;
}

async function handleLiveClick(event) {
  const button = event.target.closest('button[data-action^="live-"]');
  if (!button) return;
  if (isPublicDemo()) { location.hash = '#local'; return; }
  const operation = button.dataset.action.slice(5);
  if (operation === 'refresh') { await refreshLive(); return; }
  if (operation === 'lookup') {
    if (live.busy) return;
    try {
      const pending = livePending('submit');
      if (!pending || pending.operation !== 'submit') throw Error('没有待核对的提交键。');
      live.busy = true; live.error = null; render();
      const receipt = await api('/api/live/submission?key=' + encodeURIComponent(pending.idempotency_key));
      live.receipt = receipt;
      if (receipt.run_id) liveDraft = {configuration: pending.args.configuration, source_commit: pending.args.source_commit, run_id: receipt.run_id};
    } catch (error) { live.error = error.message; }
    finally { live.busy = false; if (location.hash === '#live') render(); }
    return;
  }
  if (operation === 'select') {
    const run = live.runtime?.runs.find(item => item.run_id === button.dataset.id);
    if (run) { for (const key of Object.keys(liveDraft)) liveDraft[key] = run[key] || ''; render(); }
    return;
  }
  if (live.busy || !live.enabled || !['scan', 'submit', 'status', 'collect', 'watch', 'unwatch'].includes(operation)) return;
  let request;
  try {
    request = {operation, args: liveArguments(operation)};
    if(operation==='collect'&&!liveCollectReady())throw Error('请先读取此运行状态，确认仿真已结束后再收集结果。');
    if (['submit', 'collect'].includes(operation)) {
      const pending = livePending(operation);
      if (pending) throw Error('请先核对原请求；未知结果不会通过再次提交来恢复。');
      request = {...request, idempotency_key: `live-${crypto.randomUUID()}`};
      pendingSet(livePendingKey(operation), JSON.stringify(request));
    }
    live.busy = true; live.error = null; render();
    const receipt = await api('/api/live/control', {method: 'POST', body: request});
    live.receipt = receipt;
    if (receipt.run_id && (operation === 'submit' || !liveDraft.run_id)) liveDraft.run_id = receipt.run_id;
    const uncertain = ['uncertain', 'outcome_unknown', 'launch_outcome_unknown', 'dispatching'].includes(receipt.state || receipt.status);
    if (request.idempotency_key && !uncertain) pendingRemove(livePendingKey(operation));
    await refreshLive();
  } catch (error) {
    if (request?.idempotency_key && error.definitive && !/uncertain|unresolved|unknown/.test(error.code || '')) pendingRemove(livePendingKey(operation));
    live.error = error.message;
  } finally { live.busy = false; if (location.hash === '#live') render(); }
}

function classifyDirectRunState(run) {
  const s = String(run?.state || 'unknown');
  if (s === 'simulator_complete_pending_measurements') {
    const collected = run?.collection_phase === 'complete';
    return {bucket: 'completed', label: collected ? '已完成 · 已收集' : '已完成', color: 'green', dot: 'green'};
  }
  if (s === 'running_observed') return {bucket: 'active', label: '运行中', color: 'blue', dot: 'blue'};
  if (s === 'submitted' || s === 'staged') return {bucket: 'active', label: s === 'submitted' ? '排队中' : '已上传', color: 'blue', dot: 'blue'};
  if (s === 'prepared') return {bucket: 'prepared', label: '待启动 (Prepared)', color: '', dot: 'muted'};
  if (s === 'simulator_failed' || s === 'job_setup_failed' || s === 'input_hash_failure') {
    const oom = Boolean(run?.oom_evidence?.oom_kill);
    return {bucket: 'failed', label: oom ? 'OOM 失败' : '执行失败', color: 'red', dot: 'red'};
  }
  if (s === 'launch_outcome_unknown' || s === 'reconcile_required') {
    return {bucket: 'failed', label: '待对账核查', color: 'amber', dot: 'amber'};
  }
  return {bucket: 'prepared', label: title(s), color: '', dot: 'muted'};
}

function resolveRunOrganization(run) {
  const org = run?.organization && typeof run.organization === 'object' ? run.organization : {};
  const runId = String(run?.run_id || '');
  const rootId = String(run?.root_run_id || runId);
  const hasChain = Boolean(run?.parent_run_id || (Array.isArray(run?.child_run_ids) && run.child_run_ids.length) || Number(run?.attempt_number || 1) > 1);
  const library = org.library || run?.library_name || '';
  const project = org.project || run?.project_name || library || '未归类项目';
  const inferredStem = rootId.replace(/(?:-(?:20\d{10,12}|\d{6}|r\d+))+$/, '').replace(/^[-_]+|[-_]+$/g, '');
  const fallbackTb = (inferredStem.length >= 2 && !['sim', 'direct', 'run', 'test'].includes(inferredStem.toLowerCase())) ? inferredStem : (runId || '未命名 TB');
  const testbench = org.testbench || run?.cell_name || fallbackTb;
  const view = org.view || run?.view_name || '';
  const batchId = org.batch_id || run?.batch_id || '';
  const submissionGroupId = org.submission_group_id || run?.submission_group_id || (batchId ? `batch:${batchId}` : (hasChain ? `chain:${rootId}` : runId));
  const submissionKind = org.submission_kind || (batchId ? 'batch' : (hasChain ? 'recovery_chain' : (submissionGroupId !== runId ? 'multi_run' : 'single')));
  const submissionLabel = org.submission_label || run?.submission_label || (batchId || (hasChain ? `${testbench} · 重试链` : runId));
  return {
    project,
    library,
    testbench,
    view,
    batchId,
    caseLabel: org.case_label || '',
    submissionGroupId,
    submissionKind,
    submissionLabel,
    sourceOrigin: org.source_origin || run?.source_origin || 'direct',
  };
}

function formatHistoryTime(iso) {
  if (!iso) return '—';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    const p = n => String(n).padStart(2, '0');
    return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  } catch {
    return String(iso);
  }
}

function groupDirectRunsHierarchy(runs, filters = {}) {
  const list = Array.isArray(runs) ? runs : [];
  const enriched = list.map(run => ({
    run,
    org: resolveRunOrganization(run),
    status: classifyDirectRunState(run),
    sortAt: run.updated_at || run.created_at || '',
  }));

  const allProjects = new Map();
  for (const item of enriched) {
    const p = item.org.project;
    if (!allProjects.has(p)) allProjects.set(p, {name: p, count: 0, tbs: new Map()});
    const pEntry = allProjects.get(p);
    pEntry.count++;
    pEntry.tbs.set(item.org.testbench, (pEntry.tbs.get(item.org.testbench) || 0) + 1);
  }

  const q = String(filters.query || '').trim().toLowerCase();
  const filtered = enriched.filter(item => {
    if (filters.project && item.org.project !== filters.project) return false;
    if (filters.testbench && item.org.testbench !== filters.testbench) return false;
    if (filters.status && item.status.bucket !== filters.status) return false;
    if (q) {
      const hay = [
        item.run.run_id,
        item.org.project,
        item.org.library,
        item.org.testbench,
        item.org.submissionLabel,
        item.org.caseLabel,
        item.run.host_id,
        item.run.simulator,
        item.run.backend,
        item.status.label,
      ].filter(Boolean).join(' ').toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const projectMap = new Map();
  const globalSubs = new Set();
  const counts = {totalRuns: enriched.length, filteredRuns: filtered.length, active: 0, completed: 0, failed: 0, prepared: 0};
  for (const item of enriched) {
    counts[item.status.bucket] = (counts[item.status.bucket] || 0) + 1;
    globalSubs.add(`${item.org.project}::${item.org.testbench}::${item.org.submissionGroupId}`);
  }

  for (const item of filtered) {
    const pKey = item.org.project;
    if (!projectMap.has(pKey)) {
      projectMap.set(pKey, {
        project: pKey,
        library: item.org.library,
        latestAt: '',
        runCount: 0,
        submissionCount: 0,
        counts: {active: 0, completed: 0, failed: 0, prepared: 0},
        tbMap: new Map(),
      });
    }
    const pNode = projectMap.get(pKey);
    pNode.runCount++;
    pNode.counts[item.status.bucket]++;
    if (item.sortAt > pNode.latestAt) pNode.latestAt = item.sortAt;

    const tbKey = item.org.testbench;
    if (!pNode.tbMap.has(tbKey)) {
      pNode.tbMap.set(tbKey, {
        testbench: tbKey,
        library: item.org.library,
        view: item.org.view,
        latestAt: '',
        runCount: 0,
        counts: {active: 0, completed: 0, failed: 0, prepared: 0},
        subMap: new Map(),
      });
    }
    const tbNode = pNode.tbMap.get(tbKey);
    tbNode.runCount++;
    tbNode.counts[item.status.bucket]++;
    if (item.sortAt > tbNode.latestAt) tbNode.latestAt = item.sortAt;
    if (!tbNode.view && item.org.view) tbNode.view = item.org.view;

    const subKey = item.org.submissionGroupId;
    if (!tbNode.subMap.has(subKey)) {
      tbNode.subMap.set(subKey, {
        groupId: subKey,
        label: item.org.submissionLabel,
        kind: item.org.submissionKind,
        batchId: item.org.batchId,
        latestAt: '',
        createdAt: item.run.created_at || '',
        hosts: new Set(),
        simulators: new Set(),
        counts: {active: 0, completed: 0, failed: 0, prepared: 0},
        runs: [],
      });
    }
    const subNode = tbNode.subMap.get(subKey);
    subNode.runs.push(item);
    subNode.counts[item.status.bucket]++;
    if (item.sortAt > subNode.latestAt) subNode.latestAt = item.sortAt;
    if (item.run.created_at && (!subNode.createdAt || item.run.created_at < subNode.createdAt)) subNode.createdAt = item.run.created_at;
    if (item.run.host_id) subNode.hosts.add(item.run.host_id);
    if (item.run.simulator) subNode.simulators.add(item.run.simulator);
  }

  const projects = [...projectMap.values()].map(pNode => {
    const tbs = [...pNode.tbMap.values()].map(tbNode => {
      const submissions = [...tbNode.subMap.values()].map(subNode => {
        subNode.runs.sort((a, b) => (b.sortAt || '').localeCompare(a.sortAt || '') || String(a.run.run_id).localeCompare(String(b.run.run_id)));
        const resolvedKind = subNode.runs.length > 1
          ? (subNode.kind === 'single' ? 'multi_run' : subNode.kind)
          : subNode.kind;
        return {
          ...subNode,
          kind: resolvedKind,
          hosts: [...subNode.hosts],
          simulators: [...subNode.simulators],
        };
      }).sort((a, b) => (b.latestAt || '').localeCompare(a.latestAt || ''));
      pNode.submissionCount += submissions.length;
      return {...tbNode, submissions};
    }).sort((a, b) => (b.latestAt || '').localeCompare(a.latestAt || ''));
    return {...pNode, testbenches: tbs};
  }).sort((a, b) => (b.latestAt || '').localeCompare(a.latestAt || ''));

  const totalTbs = [...allProjects.values()].reduce((acc, p) => acc + p.tbs.size, 0);
  return {
    projects,
    allProjects: [...allProjects.values()].sort((a, b) => b.count - a.count || a.name.localeCompare(b.name)),
    totalProjects: allProjects.size,
    totalTestbenches: totalTbs,
    totalSubmissions: globalSubs.size,
    counts,
  };
}

function renderStatusSummaryPills(counts) {
  const pills = [];
  if (counts.active) pills.push(`<span class="ov-pill is-active">● ${counts.active} 进行中</span>`);
  if (counts.completed) pills.push(`<span class="ov-pill is-done">✓ ${counts.completed} 已完成</span>`);
  if (counts.failed) pills.push(`<span class="ov-pill is-fail">✕ ${counts.failed} 异常</span>`);
  if (counts.prepared) pills.push(`<span class="ov-pill is-prep">○ ${counts.prepared} 待启动</span>`);
  return pills.join('');
}

const escapeAttr = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));

function findScopeReportMeta(scope, project, testbench = '') {
  return (directState.scopeReports || []).find(item =>
    item
    && item.scope === scope
    && String(item.project || '') === String(project || '')
    && (scope === 'project' || String(item.testbench || '') === String(testbench || ''))
  ) || null;
}

function reportDownloadFilename(st = reportModalState) {
  const safeSlug = s => String(s || '').replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 80) || 'spiceowl';
  if (st.scope === 'run') return `${safeSlug(st.runId || 'simulation')}-report.html`;
  if (st.scope === 'testbench') return `${safeSlug(`${st.project}-${st.testbench}` || 'testbench')}-report.html`;
  return `${safeSlug(st.project || 'project')}-report.html`;
}

function buildStandaloneReportHtml(st = reportModalState) {
  const rep = st.report;
  if (!rep) return '';
  if (rep.html && String(rep.html).trim()) return String(rep.html);
  if (!rep.markdown || !String(rep.markdown).trim()) return '';
  const scopeLabel = st.scope === 'project' ? '项目总报告' : st.scope === 'testbench' ? 'TB 综合报告' : '单次仿真报告';
  const titleText = rep.title || (st.scope === 'run' ? st.runId : st.scope === 'testbench' ? `${st.project} / ${st.testbench}` : st.project) || 'SpiceOwl 仿真报告';
  const subtitle = st.scope === 'run'
    ? `Run ID: ${st.runId}${st.project ? ` · ${st.project}${st.testbench ? '/' + st.testbench : ''}` : ''}`
    : st.scope === 'testbench'
    ? `${st.project} / ${st.testbench}`
    : `${st.project}`;
  const generatedAt = rep.generated_at ? ` · 生成于 ${formatHistoryTime(rep.generated_at)}` : '';
  return `<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>${escape(titleText)} · SpiceOwl</title>
<style>
  body { margin:0; padding:32px 20px; background:#f4f7f5; color:#182620; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; line-height:1.65; }
  main { max-width:960px; margin:0 auto; background:#fff; border:1px solid #d4e3db; border-radius:12px; padding:28px 32px; box-shadow:0 4px 16px rgba(18,42,32,.06); }
  .badge { display:inline-block; padding:2px 10px; border-radius:999px; background:#e6f4ec; color:#15583d; font-size:12px; font-weight:600; }
  h1 { margin:10px 0 6px; font-size:22px; color:#123c2b; }
  .meta { margin:0 0 20px; font-size:12.5px; color:#52665e; border-bottom:1px solid #e3ece7; padding-bottom:14px; }
  .sim-ai-heading { margin:18px 0 8px; font-size:16px; color:#154935; }
  code { font-family:ui-monospace,SFMono-Regular,Menlo,monospace; font-size:12.5px; background:#eff4f1; padding:1px 5px; border-radius:4px; }
  pre { background:#f5f8f6; border:1px solid #d9e5df; border-radius:8px; padding:12px 14px; overflow:auto; }
  pre code { background:none; padding:0; }
  .md-table-wrap { overflow-x:auto; margin:12px 0; border:1px solid #d5e2db; border-radius:8px; }
  .md-table { width:100%; border-collapse:collapse; font-size:13px; }
  .md-table th, .md-table td { padding:8px 12px; border-bottom:1px solid #e6eee9; text-align:left; }
  .md-table thead th { background:#f2f8f5; color:#184a36; font-weight:600; }
  .md-table tbody tr:last-child td { border-bottom:0; }
</style>
</head>
<body>
<main>
  <span class="badge">${escape(scopeLabel)}</span>
  <h1>${escape(titleText)}</h1>
  <p class="meta">${escape(subtitle)}${escape(generatedAt)}</p>
  ${renderMarkdownHtml(rep.markdown)}
</main>
</body>
</html>`;
}

function renderReportViewerModalHtml() {
  if (!reportModalState.open) return '';
  const st = reportModalState;
  const rep = st.report;
  const scopeLabel = st.scope === 'project' ? '项目总报告' : st.scope === 'testbench' ? 'TB 综合报告' : '单次仿真报告';
  const defaultTitle = st.scope === 'run'
    ? (st.runId || '仿真报告')
    : st.scope === 'testbench'
    ? `${st.testbench || 'Testbench'} 综合报告`
    : `${st.project || '项目'} 总报告`;
  const modalTitle = rep?.title || defaultTitle;
  const subtitleParts = [];
  if (st.scope === 'run') {
    if (st.runId) subtitleParts.push(`Run ID: ${st.runId}`);
    if (st.project) subtitleParts.push(`${st.project}${st.testbench ? ` / ${st.testbench}` : ''}`);
  } else if (st.scope === 'testbench') {
    subtitleParts.push(`${st.project} / ${st.testbench}`);
  } else {
    subtitleParts.push(st.project);
  }
  if (Array.isArray(rep?.run_ids) && rep.run_ids.length) {
    subtitleParts.push(`汇总 ${rep.run_ids.length} 次仿真`);
  }
  if (rep?.generated_at) {
    subtitleParts.push(`更新于 ${formatHistoryTime(rep.generated_at)}`);
  }
  const hasHtml = Boolean(rep?.html && String(rep.html).trim());
  const hasMarkdown = Boolean(rep?.markdown && String(rep.markdown).trim());
  const hasDownloadable = hasHtml || hasMarkdown;
  const selectedMode = st.mode === 'deep' ? 'deep' : 'fast';
  const modeBadge = formatReportModeBadge(rep?.mode);
  const modeClass = ['fast', 'deep', 'instant'].includes(rep?.mode) ? ` mode-${rep.mode}` : '';
  const promptPlaceholder = selectedMode === 'deep'
    ? '自由创作模式：可描述定制排版、深度分析指标或特殊图表要求…'
    : '快速模式（约 1 分钟）：可选补充想重点展示的波形或结论方向，留空直接生成…';
  const submitLabel = selectedMode === 'deep' ? '🎨 自由创作/更新' : '⚡ 快速生成/更新';
  const emptyCtaLabel = selectedMode === 'deep'
    ? '🎨 让 AI 自由创作报告'
    : '⚡ 让 AI 快速生成报告（约 1 分钟）';

  let bodyHtml = '';
  if (st.loading) {
    bodyHtml = `<div class="report-empty-state"><p>正在读取仿真报告…</p></div>`;
  } else if (hasHtml) {
    bodyHtml = `<iframe class="report-html-frame" title="${escapeAttr(modalTitle)}" sandbox="allow-scripts" srcdoc="${escapeAttr(rep.html)}"></iframe>`;
  } else if (hasMarkdown) {
    bodyHtml = `<div class="report-md-scroll"><div class="ov-ai-report-body">${renderMarkdownHtml(rep.markdown)}</div></div>`;
  } else {
    const emptyDesc = st.scope === 'project'
      ? `AI 将汇总项目「${st.project}」下所有 Testbench 与仿真结果，生成带图表、规格对比表与设计结论的独立交互式 HTML 总报告，并支持随时导出离线网页。`
      : st.scope === 'testbench'
      ? `AI 将汇总「${st.project} / ${st.testbench}」下的全部历史仿真与多工况对比，生成带波形图、参数指标表与诊断结论的交互式 HTML 综合报告。`
      : `AI 将结合本次仿真的真实波形、日志与测量结果，生成带交互式图表、指标对比表与工程诊断结论的 HTML 仿真报告（支持离线下载与随时按需求编辑重做）。`;
    bodyHtml = `<div class="report-empty-state">
      <h3>还没有已归档的${escape(scopeLabel)}</h3>
      <p>${escape(emptyDesc)}</p>
      <div class="direct-actions report-empty-actions">
        <button type="button" class="button primary" data-action="report-generate" ${st.generating || st.instantBusy ? 'disabled' : ''}>${st.generating ? '正在推送给 AI…' : emptyCtaLabel}</button>
        <button type="button" class="button secondary" data-action="report-instant-draft" ${st.instantBusy || st.generating ? 'disabled' : ''}>${st.instantBusy ? '正在生成波形初稿…' : '📈 立即秒出波形初稿（无需等待 AI）'}</button>
      </div>
      <p class="report-empty-mode-note">快速模式由 SpiceOwl 自动抓取波形并套用框架，AI 只写精炼总结（约 1 分钟）；自由创作模式由 AI 完全自主定制排版与深度分析。</p>
    </div>`;
  }

  return `<div class="report-modal-backdrop" role="dialog" aria-modal="true" aria-label="${escapeAttr(modalTitle)}">
    <div class="report-modal-dialog">
      <header class="report-modal-head">
        <div class="report-modal-title">
          <span class="report-scope-badge">${escape(scopeLabel)}</span>
          <div class="report-modal-headings">
            <div class="report-modal-title-row">
              <h2>${escape(modalTitle)}</h2>
              ${modeBadge ? `<span class="report-mode-chip${modeClass}">${escape(modeBadge)}</span>` : ''}
            </div>
            <p class="report-modal-sub">${escape(subtitleParts.join(' · '))}</p>
          </div>
        </div>
        <div class="report-modal-actions">
          <button type="button" class="button secondary small" data-action="report-download-html" ${hasDownloadable ? '' : 'disabled'}>⬇ 下载 HTML</button>
          <button type="button" class="button secondary small" data-action="report-open-tab" ${hasDownloadable ? '' : 'disabled'}>↗ 新标签打开</button>
          <button type="button" class="button secondary small" data-action="report-refresh" ${st.loading || st.instantBusy ? 'disabled' : ''}>↻ 刷新</button>
          <button type="button" class="button secondary small" data-action="report-close">关闭</button>
        </div>
      </header>
      <form id="report-agent-form" class="report-agent-bar">
        <div class="report-mode-switch" role="group" aria-label="报告生成模式">
          <button type="button" class="report-mode-btn ${selectedMode === 'fast' ? 'is-active' : ''}" data-action="report-mode-select" data-mode="fast" aria-pressed="${selectedMode === 'fast' ? 'true' : 'false'}" title="约 1 分钟：AI 写精炼总结 + 自动整理波形图，套用预设框架极速出稿">⚡ 快速报告</button>
          <button type="button" class="report-mode-btn ${selectedMode === 'deep' ? 'is-active' : ''}" data-action="report-mode-select" data-mode="deep" aria-pressed="${selectedMode === 'deep' ? 'true' : 'false'}" title="深度定制：AI 自主设计排版、物理分析与定制图表">🎨 自由创作</button>
        </div>
        <input id="report-custom-prompt" type="text" value="${escape(st.customPrompt)}" placeholder="${escapeAttr(promptPlaceholder)}">
        <div class="report-agent-bar-actions">
          <button type="submit" class="button primary small" data-action="report-generate" ${st.generating || st.instantBusy ? 'disabled' : ''}>${st.generating ? '推送中…' : submitLabel}</button>
          <button type="button" class="button secondary small" data-action="report-instant-draft" ${st.instantBusy || st.generating ? 'disabled' : ''} title="无需等待 AI，约 0.2 秒直接生成带真实 SVG 波形图的 HTML 初稿">${st.instantBusy ? '生成初稿中…' : '📈 秒出波形初稿'}</button>
        </div>
      </form>
      ${st.error ? `<p class="error-text report-modal-error" role="alert">${escape(st.error)}</p>` : ''}
      <div class="report-modal-body">${bodyHtml}</div>
    </div>
  </div>`;
}

function renderReportViewerModal() {
  const html = renderReportViewerModalHtml();
  let root = $('#report-modal-root');
  if (!root && html && typeof document.createElement === 'function' && document.body?.appendChild) {
    root = document.createElement('div');
    root.id = 'report-modal-root';
    document.body.appendChild(root);
  }
  if (root) {
    root.innerHTML = html;
  }
  return html;
}

function closeReportModal() {
  reportModalState.open = false;
  reportModalState.loading = false;
  reportModalState.generating = false;
  reportModalState.instantBusy = false;
  reportModalState.error = null;
  renderReportViewerModal();
}

async function fetchReportModalData() {
  if (isPublicDemo() || !reportModalState.open) return;
  const targetScope = reportModalState.scope;
  const targetRunId = reportModalState.runId;
  const targetProject = reportModalState.project;
  const targetTb = reportModalState.testbench;
  reportModalState.loading = true;
  reportModalState.error = null;
  renderReportViewerModal();
  try {
    let rep = null;
    if (targetScope === 'run') {
      const res = await api(`/api/direct/runs/${encodeURIComponent(targetRunId)}/ai-report`);
      rep = res?.ai_report || null;
    } else {
      const q = new URLSearchParams({scope: targetScope, project: targetProject});
      if (targetScope === 'testbench' && targetTb) q.set('testbench', targetTb);
      const res = await api(`/api/direct/scope-reports/read?${q.toString()}`);
      rep = res?.report || null;
    }
    if (!reportModalState.open || reportModalState.scope !== targetScope || reportModalState.runId !== targetRunId || reportModalState.project !== targetProject || reportModalState.testbench !== targetTb) {
      return;
    }
    reportModalState.report = (rep && (rep.html || rep.markdown || rep.summary)) ? rep : null;
  } catch (error) {
    if (!reportModalState.open) return;
    if (error?.status === 404) {
      reportModalState.report = null;
      reportModalState.error = null;
    } else {
      reportModalState.error = error.message || '读取仿真报告失败。';
    }
  } finally {
    if (reportModalState.open && reportModalState.scope === targetScope && reportModalState.runId === targetRunId && reportModalState.project === targetProject && reportModalState.testbench === targetTb) {
      reportModalState.loading = false;
      renderReportViewerModal();
    }
  }
}

async function openReportModal({scope = 'run', runId = '', project = '', testbench = ''} = {}) {
  if (isPublicDemo()) return;
  const sameTarget = reportModalState.open
    && reportModalState.scope === scope
    && reportModalState.runId === (runId || '')
    && reportModalState.project === (project || '')
    && reportModalState.testbench === (testbench || '');
  reportModalState.open = true;
  reportModalState.scope = scope;
  reportModalState.runId = runId || '';
  reportModalState.project = project || '';
  reportModalState.testbench = testbench || '';
  reportModalState.report = null;
  reportModalState.error = null;
  if (!sameTarget) reportModalState.customPrompt = '';
  await fetchReportModalData();
}

async function triggerReportModalGenerate() {
  if (isPublicDemo() || !reportModalState.open || reportModalState.generating || reportModalState.instantBusy) return;
  const mode = reportModalState.mode === 'deep' ? 'deep' : 'fast';
  reportModalState.generating = true;
  reportModalState.error = null;
  renderReportViewerModal();
  try {
    const customPrompt = String(reportModalState.customPrompt || '').trim();
    let res = null;
    if (reportModalState.scope === 'run') {
      const body = {force: true, mode};
      if (customPrompt) body.custom_prompt = customPrompt;
      res = await api(`/api/direct/runs/${encodeURIComponent(reportModalState.runId)}/ai-report`, {
        method: 'POST',
        body,
      });
    } else {
      const body = {
        scope: reportModalState.scope,
        project: reportModalState.project,
        mode,
      };
      if (reportModalState.scope === 'testbench') body.testbench = reportModalState.testbench;
      if (customPrompt) body.custom_prompt = customPrompt;
      res = await api('/api/direct/scope-reports/generate', {
        method: 'POST',
        body,
      });
    }
    const pushed = Boolean(res?.handoff?.pushed ?? res?.pushed);
    if (pushed) {
      toast(mode === 'deep'
        ? '🎨 已按「自由创作」模式推送给 AI，正在深度编排网页报告…'
        : '⚡ 已按「快速报告」模式推送给 AI（套用模板+自动绘波形，约 1 分钟内完成）…');
      if (isStandaloneAgent()) {
        if (codexPanelState.status?.connected) openCodexEvents();
        else void refreshCodexStatus();
      }
      void refreshDirect();
    } else if (isCircuitGitEmbedded() && notifyCircuitGitParent('spiceowl.circuitgit.ask_agent', {
      kind: 'report',
      mode,
      scope: reportModalState.scope,
      run_id: reportModalState.scope === 'run' ? reportModalState.runId : null,
      project: reportModalState.project || null,
      testbench: reportModalState.testbench || null,
      prompt: reportModalState.scope === 'run'
        ? `请使用 SpiceOwl ${mode === 'deep' ? '深度创作' : '快速'}模式为仿真 ${reportModalState.runId} 生成交互式 HTML 仿真报告${customPrompt ? '，补充要求：' + customPrompt : ''}。`
        : `请为 ${reportModalState.project || ''}${reportModalState.testbench ? ' / ' + reportModalState.testbench : ''} 生成 ${mode === 'deep' ? '深度' : '快速'}综合仿真报告${customPrompt ? '，补充要求：' + customPrompt : ''}。`,
    })) {
      toast('✨ 已将报告生成请求转交 ChipDock AI 助手处理。');
    } else {
      const msg = res?.handoff?.note || res?.note || '请先连接本机 Codex Agent 再生成仿真报告。';
      reportModalState.error = msg;
      toast(msg);
    }
  } catch (error) {
    reportModalState.error = error.message || '推送 AI 生成报告失败。';
    toast(reportModalState.error);
  } finally {
    reportModalState.generating = false;
    renderReportViewerModal();
  }
}

async function triggerReportInstantDraft() {
  if (isPublicDemo() || !reportModalState.open || reportModalState.instantBusy || reportModalState.generating) return;
  const targetScope = reportModalState.scope;
  const targetRunId = reportModalState.runId;
  const targetProject = reportModalState.project;
  const targetTb = reportModalState.testbench;
  reportModalState.instantBusy = true;
  reportModalState.error = null;
  renderReportViewerModal();
  try {
    let rep = null;
    if (targetScope === 'run') {
      const res = await api(`/api/direct/runs/${encodeURIComponent(targetRunId)}/ai-report/instant`, {
        method: 'POST',
        body: {},
      });
      rep = res?.ai_report || null;
      if (rep && directState.detail?.run_id === targetRunId) directState.aiReport = rep;
    } else {
      const body = {scope: targetScope, project: targetProject};
      if (targetScope === 'testbench') body.testbench = targetTb;
      const res = await api('/api/direct/scope-reports/instant', {
        method: 'POST',
        body,
      });
      rep = res?.report || null;
    }
    const sameTarget = reportModalState.open
      && reportModalState.scope === targetScope
      && reportModalState.runId === targetRunId
      && reportModalState.project === targetProject
      && reportModalState.testbench === targetTb;
    if (sameTarget) {
      if (rep && (rep.html || rep.markdown || rep.summary)) {
        reportModalState.report = rep;
      } else {
        await fetchReportModalData();
      }
    }
    void refreshDirect();
    toast('📈 已秒出带真实波形图的报告初稿！可继续让 AI 补充总结或直接下载。');
  } catch (error) {
    if (reportModalState.open) {
      reportModalState.error = error.message || '生成波形报告初稿失败。';
    }
    toast(error.message || '生成波形报告初稿失败。');
  } finally {
    reportModalState.instantBusy = false;
    renderReportViewerModal();
  }
}

function renderOverviewRunDetailPanel(run) {
  if (!run) return '';
  const org = resolveRunOrganization(run);
  const st = classifyDirectRunState(run);
  const watchEntry = directState.monitor?.watches?.find(w => w && w.run_id === run.run_id) || null;
  const watchArmed = watchEntry?.watch_state === 'armed';
  const terminal = ['simulator_complete_pending_measurements', 'simulator_failed', 'job_setup_failed', 'input_hash_failure'].includes(run.state);
  const canStage = ['prepared', 'stage_incomplete'].includes(run.state) && !directState.busy;
  const canLaunch = run.state === 'staged' && !run.dispatch_claimed && !directState.busy;
  const canStatus = run.state !== 'prepared' && !directState.busy;
  const canWatch = run.dispatch_claimed && !terminal && !watchArmed && !directState.busy;
  const canUnwatch = watchArmed && !directState.busy;
  const canCancel = run.dispatch_claimed && !terminal && !directState.busy;
  const canCollect = terminal && run.collection_phase !== 'complete' && !directState.busy;
  const canRecover = terminal && run.state !== 'simulator_complete_pending_measurements' && !directState.busy;
  const neverStaged = !run.remote_directory && (!run.remote_state || run.remote_state === 'not_staged');
  const isActiveRemote = Boolean(run.dispatch_claimed && !terminal && !neverStaged && !['prepared', 'staged', 'stage_incomplete', 'not_staged'].includes(run.state));
  const canDelete = !isActiveRemote && !directState.busy;
  const recPolicy = run.recovery_policy || {};
  const report = directState.detail?.run_id === run.run_id ? directState.report : null;
  const aiRep = (directState.detail?.run_id === run.run_id ? directState.aiReport : null)
    || (directState.detail?.run?.run_id === run.run_id ? directState.detail?.ai_report : null)
    || (run.ai_report && typeof run.ai_report === 'object' ? run.ai_report : null);
  const hasAiReportMarkdown = Boolean(aiRep?.markdown && String(aiRep.markdown).trim());
  const hasAiReportHtml = Boolean(aiRep?.has_html || (aiRep?.html && String(aiRep.html).trim()) || run.ai_report?.has_html);
  const hasAnyAiReport = Boolean(hasAiReportMarkdown || hasAiReportHtml || run.ai_report?.available);
  const canGenerateAiReport = ['simulator_complete_pending_measurements', 'simulator_failed', 'job_setup_failed'].includes(run.state);
  const isAutoWatchActive = ['submitted', 'running_observed'].includes(run.state);
  const cpus = run.limits?.cpu_count ? `${run.limits.cpu_count} 核` : '—';
  const memBytes = run.limits?.memory_bytes;
  const memText = Number.isFinite(memBytes) && memBytes > 0 ? `${(memBytes / 2**30).toFixed(memBytes % 2**30 === 0 ? 0 : 1)} GiB` : '—';
  const autoWatchBar = isAutoWatchActive
    ? `<div class="ov-auto-watch-bar"><span class="ov-pulse-dot" aria-hidden="true">●</span><span>后台每 4 秒自动巡检远端状态 · 仿真完成后将自动收集结果并推送给 AI 生成仿真报告</span></div>`
    : '';
  const preparedHint = ['prepared', 'stage_incomplete'].includes(run.state)
    ? `<p class="ov-prepared-hint">💡 该任务目前仅在本地冻结了网表与配置，<strong>尚未上传到远端服务器，也没有占用远端算力</strong>。你可以直接点击「🚀 立即上传并启动」，或点击「✧ 载入工作台 / 交给 Agent」重新对接 AI 检查修改；如果不再需要，直接点「🗑 删除记录」清理即可。</p>`
    : '';
  let aiHandoffHint = '';
  if (!hasAiReportMarkdown && !hasAiReportHtml && canGenerateAiReport) {
    if (run.completion_handoff?.pushed === true) {
      aiHandoffHint = `<p class="ov-prepared-hint ov-ai-handoff-hint">✨ 已自动推送给 AI 正在撰写仿真报告（稍候自动显示，也可去「Agent 辅助仿真」对话查看）</p>`;
    } else if (run.completion_handoff?.status === 'agent_disconnected') {
      aiHandoffHint = `<p class="subtle-note ov-ai-handoff-note">提示：连接本机 Codex 后点「✨ 让 AI 生成仿真报告」即可一键生成。</p>`;
    } else if (aiRep?.summary) {
      aiHandoffHint = `<p class="ov-prepared-hint ov-ai-handoff-hint">✨ AI 仿真报告摘要：${escape(aiRep.summary)}</p>`;
    }
  }
  const aiRepModeBadge = formatReportModeBadge(aiRep?.mode);
  const aiRepModeClass = ['fast', 'deep', 'instant'].includes(aiRep?.mode) ? ` mode-${aiRep.mode}` : '';
  const aiReportCard = (hasAiReportMarkdown || hasAiReportHtml)
    ? `<section class="ov-ai-report-card">
        <div class="ov-ai-report-head">
          <div class="ov-ai-report-title">
            <strong>✨ AI 仿真报告${aiRep?.title ? ` · ${escape(aiRep.title)}` : ''}</strong>
            ${aiRepModeBadge ? `<span class="report-mode-chip${aiRepModeClass}">${escape(aiRepModeBadge)}</span>` : ''}
            ${aiRep?.generated_at ? `<span class="ov-ai-report-time">${escape(formatHistoryTime(aiRep.generated_at))}</span>` : ''}
          </div>
          <div class="ov-row-actions">
            <button type="button" class="button primary small" data-action="overview-open-run-report" data-id="${escape(run.run_id)}">📊 打开交互式网页报告</button>
            <button type="button" class="button secondary small" data-action="overview-generate-ai-report" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>重新生成报告</button>
          </div>
        </div>
        <div class="ov-ai-report-body">${hasAiReportMarkdown ? renderMarkdownHtml(aiRep.markdown) : `<p>${escape(aiRep?.summary || '已生成交互式 HTML 仿真报告，点击上方「📊 打开交互式网页报告」即可查看图表、下载离线 HTML 或让 AI 继续编辑。')}</p>`}</div>
      </section>`
    : '';
  return `<section class="panel direct-panel ov-detail-panel" data-overview-run-detail="${escape(run.run_id)}">
    <div class="section-title">
      <div class="ov-detail-head">
        <h2>任务详情与控制 · <code>${escape(run.run_id)}</code></h2>
        ${chip(st.label, st.color)}
        <span class="ov-meta-tag">${escape(org.project)} / ${escape(org.testbench)}${org.view ? ` (${escape(org.view)})` : ''}</span>
      </div>
      <button type="button" class="button secondary small" data-action="overview-close-run">收起详情</button>
    </div>
    <p class="subtle-note">第 <strong>#${escape(run.attempt_number || 1)}</strong> 次尝试 · 主机 <strong>${escape(run.host_id)}</strong> · 后端 <strong>${escape(String(run.backend || '').toUpperCase())}</strong> · 仿真器 <strong>${escape(run.simulator)}</strong> · 资源 <strong>${cpus} / ${memText}</strong>${run.scheduler?.job_id ? ` · Job ID <code>${escape(run.scheduler.job_id)}</code>` : ''}<br>网表冻结摘要 <code>${escape((run.manifest_sha256 || '').slice(0, 16))}…</code> · 创建于 ${escape(formatHistoryTime(run.created_at))} · 最近观察 ${escape(run.observed_at ? formatHistoryTime(run.observed_at) : '尚未联网')}</p>
    ${autoWatchBar}
    ${preparedHint}
    ${aiHandoffHint}
    ${run.state === 'launch_outcome_unknown' ? '<p class="denial">提交回执未知：已锁定原 Key，禁止盲目重提。请点击「查询状态」与远端对账。</p>' : ''}
    ${run.oom_evidence?.oom_kill ? '<p class="denial">调度器已确认该作业触发 OOM（内存耗尽）。</p>' : ''}
    ${run.last_error ? `<p class="error-text">${escape(run.last_error.message || run.last_error.code)}</p>` : ''}
    <div class="direct-actions">
      ${canStage ? `<button type="button" class="button primary small" data-action="overview-launch-now" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>🚀 立即上传并启动</button>` : ''}
      ${canLaunch ? `<button type="button" class="button primary small" data-action="direct-launch" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>🚀 立即启动仿真</button>` : ''}
      ${canStatus ? `<button type="button" class="button secondary small" data-action="direct-status" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>↻ 查询状态 (Status)</button>` : ''}
      ${canCollect ? `<button type="button" class="button primary small" data-action="direct-collect" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>📥 收集报告与结果 (Collect)</button>` : ''}
      <button type="button" class="button secondary small ov-report-btn ${hasAnyAiReport ? 'has-report' : ''}" data-action="overview-open-run-report" data-id="${escape(run.run_id)}">${hasAnyAiReport ? '<span class="ov-report-dot" aria-hidden="true"></span>' : ''}📊 查看仿真报告</button>
      ${!hasAiReportMarkdown && !hasAiReportHtml && canGenerateAiReport ? `<button type="button" class="button ${canCollect ? 'secondary' : 'primary'} small" data-action="overview-generate-ai-report" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>✨ 让 AI 生成仿真报告</button>` : ''}
      ${!hasAiReportMarkdown && !hasAiReportHtml && canGenerateAiReport ? `<button type="button" class="button secondary small" data-action="overview-instant-report" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''} title="无需等待 AI，立即生成带真实波形图的 HTML 初稿">📈 秒出波形初稿</button>` : ''}
      ${isCircuitGitEmbedded() && run.collection_phase === 'complete' ? `<button type="button" class="button secondary small" data-action="circuitgit-open-waveforms" data-id="${escape(run.run_id)}">📐 在 ChipDock 原理图探针</button>` : ''}
      <button type="button" class="button secondary small" data-action="overview-handoff-agent" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>✧ 载入工作台 / 交给 Agent</button>
      <button type="button" class="button secondary small ov-btn-danger" data-action="overview-delete-run" data-id="${escape(run.run_id)}" ${canDelete ? '' : 'disabled'} title="${canDelete ? '删除此本地归档记录' : '运行中或待对账任务请先取消/对账后再删除'}">🗑 删除记录</button>
    </div>
    ${aiReportCard}
    <details class="host-form-details">
      <summary>进阶控制：分步上传 (Stage) / 后台盯守 (Watch) / 取消作业 / 有界自动恢复</summary>
      <div class="direct-check-row">
        <label><input id="direct-recheck" type="checkbox" ${directDraft.recheck_resources ? 'checked' : ''} ${run.backend !== 'ssh_direct' ? 'disabled' : ''}> 启动前复查主机余量（仅 ssh_direct）</label>
        <label><input id="direct-allow-collect" type="checkbox" ${directDraft.allow_collect ? 'checked' : ''}> Watch 确认终态后自动收集并生成报告</label>
      </div>
      <div class="direct-actions">
        <button type="button" class="button secondary small" data-action="direct-stage" data-id="${escape(run.run_id)}" ${canStage ? '' : 'disabled'}>仅上传输入 (Stage)</button>
        <button type="button" class="button secondary small" data-action="direct-launch" data-id="${escape(run.run_id)}" ${canLaunch ? '' : 'disabled'}>仅启动 (Launch)</button>
        <button type="button" class="button secondary small" data-action="direct-watch" data-id="${escape(run.run_id)}" ${canWatch ? '' : 'disabled'}>开启后台盯守 (Watch)</button>
        <button type="button" class="button secondary small" data-action="direct-unwatch" data-id="${escape(run.run_id)}" ${canUnwatch ? '' : 'disabled'}>停止盯守</button>
        <button type="button" class="button secondary small" data-action="direct-cancel" data-id="${escape(run.run_id)}" ${canCancel ? '' : 'disabled'}>取消作业 (Cancel)</button>
        <button type="button" class="button secondary small" data-action="direct-toggle-policy" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>${recPolicy.enabled ? '关闭有界恢复' : '开启有界恢复'}</button>
        <button type="button" class="button primary small" data-action="direct-recover" data-id="${escape(run.run_id)}" ${canRecover ? '' : 'disabled'}>执行有界恢复 (Recover)</button>
      </div>
      ${watchEntry ? `<p class="subtle-note">后台盯守：<strong>${escape(title(watchEntry.watch_state))}</strong> · 通信：<strong>${escape(title(watchEntry.observation?.state))}</strong> · 下次轮询：${escape(watchEntry.observation?.next_check_at || '无')}</p>` : ''}
    </details>
    ${run.collection ? `<p class="subtle-note">已收集 ${run.collection.file_count} 个文件（${Math.round((run.collection.total_bytes || 0) / 1024)} KiB）${run.collection.collection_complete ? ' · 完整校验通过' : ` · ${(run.collection.skipped_files || []).length} 个超大原始文件已跳过并保留日志`}</p>` : ''}
    ${directReportSection(report)}
  </section>`;
}

function liveOverview() {
  const actions = `<div class="split-actions"><button type="button" class="button secondary" data-action="overview-refresh" ${directState.loading ? 'disabled' : ''}>${directState.loading ? '刷新中…' : '↻ 刷新记录'}</button><a class="button primary" href="#direct" data-action="overview-new-sim">＋ 新建仿真</a></div>`;
  let html = heading(
    'SIMULATION HISTORY · 仿真历史归档',
    '仿真总览与历史记录',
    '按项目（Library）与 Testbench（TB）统一管理所有历史仿真；同一次提交、同一批次或自动重试链的多个仿真自动归档到一起。',
    actions,
  );

  if (directState.loading && !directState.loaded) {
    return html + `<div class="empty"><h2>正在加载历史仿真记录…</h2><p>正在从本机连接器读取已归档的仿真与提交记录。</p></div>`;
  }
  if (directState.error && !directState.runs.length) {
    return html + `<p class="error-text" role="alert">${escape(directState.error)}</p>`;
  }

  const runs = directState.runs || [];
  if (!runs.length) {
    return html + `<div class="empty"><img src="./owl.svg" alt=""><h1>还没有历史仿真记录</h1><p>前往「Agent 辅助仿真」导入远端 Virtuoso schematic / 网表，或让 AI 辅助配置并启动仿真；每次提交的仿真都会自动按项目与 TB 归档在这里。</p><div class="direct-actions" style="justify-content:center"><a class="button primary" href="#direct" data-action="overview-new-sim">前往 Agent 辅助仿真 →</a></div></div>`;
  }

  const tree = groupDirectRunsHierarchy(runs, overviewState);
  const selectedProjEntry = overviewState.project ? tree.allProjects.find(p => p.name === overviewState.project) : null;
  const tbOptionsMap = new Map();
  if (selectedProjEntry) {
    for (const [tb, cnt] of selectedProjEntry.tbs.entries()) tbOptionsMap.set(tb, cnt);
  } else {
    for (const p of tree.allProjects) {
      for (const [tb, cnt] of p.tbs.entries()) tbOptionsMap.set(tb, (tbOptionsMap.get(tb) || 0) + cnt);
    }
  }
  const tbOptions = [...tbOptionsMap.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  const hasFilters = Boolean(overviewState.project || overviewState.testbench || overviewState.status || overviewState.query.trim());

  const stats = [
    ['历史仿真总数', tree.counts.totalRuns, `归档为 ${tree.totalSubmissions} 次提交`, '▦'],
    ['项目 / Testbench', `${tree.totalProjects} / ${tree.totalTestbenches}`, '按项目与 TB 分层管理', '▤'],
    ['运行中 / 待启动', `${tree.counts.active} / ${tree.counts.prepared}`, '实时状态可在任务控制刷新', '◷'],
    ['已完成 / 异常', `${tree.counts.completed} / ${tree.counts.failed}`, '含失败与待对账记录', '✓'],
  ];
  html += `<div class="stat-grid">${stats.map(([label, value, note, glyph]) => `<div class="stat-card"><div class="stat-label">${label}<span class="stat-glyph" aria-hidden="true">${glyph}</span></div><div class="stat-value">${value}</div><div class="stat-note">${note}</div></div>`).join('')}</div>`;

  const selectedRun = overviewState.selectedRunId
    ? ((directState.detail?.run_id === overviewState.selectedRunId ? directState.detail : null) || runs.find(r => r.run_id === overviewState.selectedRunId) || null)
    : null;
  if (selectedRun) {
    html += renderOverviewRunDetailPanel(selectedRun);
  }

  html += `<div class="panel ov-filter-bar">
    <select id="overview-filter-project" aria-label="按项目筛选">
      <option value="">全部项目 (${tree.totalProjects})</option>
      ${tree.allProjects.map(p => `<option value="${escape(p.name)}" ${overviewState.project === p.name ? 'selected' : ''}>${escape(p.name)} (${p.count})</option>`).join('')}
    </select>
    <select id="overview-filter-tb" aria-label="按 Testbench 筛选">
      <option value="">全部 TB (${tbOptions.length})</option>
      ${tbOptions.map(([tb, cnt]) => `<option value="${escape(tb)}" ${overviewState.testbench === tb ? 'selected' : ''}>${escape(tb)} (${cnt})</option>`).join('')}
    </select>
    <select id="overview-filter-status" aria-label="按状态筛选">
      <option value="" ${!overviewState.status ? 'selected' : ''}>全部状态</option>
      <option value="active" ${overviewState.status === 'active' ? 'selected' : ''}>运行中 / 排队 (${tree.counts.active})</option>
      <option value="completed" ${overviewState.status === 'completed' ? 'selected' : ''}>已完成 (${tree.counts.completed})</option>
      <option value="failed" ${overviewState.status === 'failed' ? 'selected' : ''}>失败 / 异常 (${tree.counts.failed})</option>
      <option value="prepared" ${overviewState.status === 'prepared' ? 'selected' : ''}>待启动 (${tree.counts.prepared})</option>
    </select>
    <input id="overview-filter-query" type="search" value="${escape(overviewState.query)}" placeholder="搜索 Run ID、项目、TB、主机或提交名称…">
    ${hasFilters ? `<button type="button" class="button secondary small" data-action="overview-clear-filters">清空筛选</button>` : ''}
  </div>`;

  if (!tree.projects.length) {
    return html + `<div class="empty"><h2>没有匹配的历史仿真记录</h2><p>请放宽筛选条件或清空关键词后再试。</p><button type="button" class="button secondary" data-action="overview-clear-filters">清空筛选</button></div>`;
  }

  const formatMem = r => {
    const bytes = r?.limits?.memory_bytes;
    return Number.isFinite(bytes) && bytes > 0 ? `${(bytes / 2**30).toFixed(bytes % 2**30 === 0 ? 0 : 1)} GiB` : '—';
  };
  const formatCollection = r => {
    if (r?.collection_phase === 'complete') {
      const files = r.collection?.file_count ?? 0;
      return `已收集 · ${files} 文件`;
    }
    if (r?.state === 'prepared') return '未上传';
    if (r?.state === 'staged') return '已上传待启动';
    return '—';
  };

  html += `<div class="ov-tree" data-live-history-archive="true">${tree.projects.map(pNode => {
    const tbHtml = pNode.testbenches.map(tbNode => {
      const subHtml = tbNode.submissions.map(sub => {
        if (sub.runs.length === 1) {
          const item = sub.runs[0];
          const r = item.run;
          const cpus = r.limits?.cpu_count ? `${r.limits.cpu_count} 核` : '—';
          return `<div class="ov-single-row" data-run-id="${escape(r.run_id)}">
            <div class="ov-single-main">
              <div class="ov-single-title">
                <code>${escape(r.run_id)}</code>
                ${chip(item.status.label, item.status.color)}
                ${r.ai_report?.available ? chip('✨ AI 报告', 'green') : ''}
                ${r.scheduler?.job_id ? `<span class="ov-meta-tag">Job ${escape(r.scheduler.job_id)}</span>` : ''}
                ${r.attempt_number > 1 ? `<span class="ov-meta-tag">第 #${r.attempt_number} 次尝试</span>` : ''}
              </div>
              <div class="ov-single-meta">
                <span>主机 <strong>${escape(r.host_id || '—')}</strong></span>
                <span>·</span>
                <span>${escape(String(r.simulator || 'spectre'))} (${escape(String(r.backend || 'ssh_direct').toUpperCase())})</span>
                <span>·</span>
                <span>${cpus} / ${formatMem(r)}</span>
                <span>·</span>
                <span>${escape(formatCollection(r))}</span>
                <span>·</span>
                <span>${escape(formatHistoryTime(r.updated_at || r.created_at))}</span>
              </div>
            </div>
            <div class="ov-row-actions">
              <button type="button" class="button secondary small ov-report-btn ${r.ai_report?.available ? 'has-report' : ''}" data-action="overview-open-run-report" data-id="${escape(r.run_id)}">${r.ai_report?.available ? '<span class="ov-report-dot" aria-hidden="true"></span>' : ''}📊 仿真报告</button>
              <button type="button" class="button secondary small" data-action="overview-open-run" data-id="${escape(r.run_id)}">查看 / 控制 →</button>
            </div>
          </div>`;
        }
        const kindBadge = sub.kind === 'batch'
          ? `批量提交 · ${sub.runs.length} 次仿真`
          : sub.kind === 'recovery_chain'
          ? `重试归档 · ${sub.runs.length} 次尝试`
          : `同次提交 · ${sub.runs.length} 次仿真`;
        const openByDefault = sub.runs.length <= 8 ? 'open' : '';
        const rowsHtml = sub.runs.map(item => {
          const r = item.run;
          const cpus = r.limits?.cpu_count ? `${r.limits.cpu_count} 核` : '—';
          const caseNote = item.org.caseLabel ? `<small class="ov-case-label">${escape(item.org.caseLabel)}</small>` : '';
          return `<tr>
            <td><code>${escape(r.run_id)}</code>${caseNote}</td>
            <td>${chip(item.status.label, item.status.color)}${r.ai_report?.available ? ` ${chip('✨ AI 报告', 'green')}` : ''}</td>
            <td>${escape(r.host_id || '—')} <small class="muted">${escape(String(r.backend || '').toUpperCase())}</small></td>
            <td>${escape(r.simulator || '—')} · ${cpus} / ${formatMem(r)}</td>
            <td>${escape(formatCollection(r))}</td>
            <td>${escape(formatHistoryTime(r.updated_at || r.created_at))}</td>
            <td><div class="ov-row-actions"><button type="button" class="button secondary small ov-report-btn ${r.ai_report?.available ? 'has-report' : ''}" data-action="overview-open-run-report" data-id="${escape(r.run_id)}">${r.ai_report?.available ? '<span class="ov-report-dot" aria-hidden="true"></span>' : ''}📊 仿真报告</button><button type="button" class="button secondary small" data-action="overview-open-run" data-id="${escape(r.run_id)}">查看 →</button></div></td>
          </tr>`;
        }).join('');
        return `<details class="ov-sub-card" data-submission-group="${escape(sub.groupId)}" ${openByDefault}>
          <summary class="ov-sub-head">
            <div class="ov-sub-title-wrap">
              <span class="ov-sub-badge">${escape(kindBadge)}</span>
              <strong>${escape(sub.label)}</strong>
              <span class="ov-sub-meta">主机 ${escape(sub.hosts.join(', ') || '—')} · ${escape(sub.simulators.join(', ') || '—')} · ${escape(formatHistoryTime(sub.latestAt || sub.createdAt))}</span>
            </div>
            <div class="ov-pill-row">${renderStatusSummaryPills(sub.counts)}</div>
          </summary>
          <div class="ov-run-table-wrap">
            <table class="ov-run-table">
              <thead><tr><th>Run ID / 工况</th><th>状态</th><th>主机 / 后端</th><th>仿真器与资源</th><th>结果归档</th><th>更新时间</th><th>操作</th></tr></thead>
              <tbody>${rowsHtml}</tbody>
            </table>
          </div>
        </details>`;
      }).join('');

      const tbRep = findScopeReportMeta('testbench', pNode.project, tbNode.testbench);
      return `<div class="ov-tb-group" data-tb-name="${escape(tbNode.testbench)}">
        <div class="ov-tb-head">
          <div class="ov-tb-title">
            <span class="ov-tb-icon" aria-hidden="true">🧪</span>
            <h3>${escape(tbNode.testbench)}</h3>
            ${tbNode.view ? `<span class="ov-meta-tag">${escape(tbNode.view)}</span>` : ''}
            <span class="subtle-note">${tbNode.submissions.length} 次提交 · ${tbNode.runCount} 次仿真</span>
          </div>
          <div class="ov-pill-row">
            ${renderStatusSummaryPills(tbNode.counts)}
            <button type="button" class="button secondary small ov-report-btn ${tbRep ? 'has-report' : ''}" data-action="overview-open-scope-report" data-scope="testbench" data-project="${escape(pNode.project)}" data-testbench="${escape(tbNode.testbench)}" title="${tbRep ? '查看或更新本 TB 综合报告' : '让 AI 总结本 TB 全部仿真'}">${tbRep ? '<span class="ov-report-dot" aria-hidden="true"></span>' : ''}📊 TB 综合报告</button>
          </div>
        </div>
        <div class="ov-sub-list">${subHtml}</div>
      </div>`;
    }).join('');

    const projRep = findScopeReportMeta('project', pNode.project);
    return `<details class="panel ov-project-card" data-project-name="${escape(pNode.project)}" open>
      <summary class="ov-project-head">
        <div class="ov-project-title">
          <span class="ov-project-icon" aria-hidden="true">📁</span>
          <h2>${escape(pNode.project)}</h2>
          <span class="ov-meta-tag">${pNode.testbenches.length} 个 TB</span>
          <span class="ov-meta-tag">${pNode.submissionCount} 次提交 · ${pNode.runCount} 次仿真</span>
        </div>
        <div class="ov-pill-row">
          ${renderStatusSummaryPills(pNode.counts)}
          <button type="button" class="button secondary small ov-report-btn ${projRep ? 'has-report' : ''}" data-action="overview-open-scope-report" data-scope="project" data-project="${escape(pNode.project)}" title="${projRep ? '查看或更新本项目总报告' : '让 AI 总结本项目全部仿真'}">${projRep ? '<span class="ov-report-dot" aria-hidden="true"></span>' : ''}📊 项目总报告</button>
        </div>
      </summary>
      <div class="ov-project-body">${tbHtml}</div>
    </details>`;
  }).join('')}</div>`;
  return html;
}

function overview() {
  if (!isPublicDemo()) return liveOverview();
  const actions = `<div class="split-actions"><button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button><a class="button secondary" href="#direct">＋ 新建仿真</a></div>`;
  const stats = [
    ['历史仿真总数', '0', '按提交与批次自动归档', '▦'],
    ['项目 / Testbench', '0 / 0', '按项目与 TB 分层管理', '▤'],
    ['运行中 / 待启动', '0 / 0', '每 4 秒自动刷新状态', '◷'],
    ['已完成 / 异常', '0 / 0', '支持单次 / TB / 项目网页报告', '✓'],
  ];
  let html = heading(
    'SIMULATION HISTORY · 仿真历史归档',
    '仿真总览与历史记录',
    '按项目（Library）与 Testbench（TB）统一管理所有历史仿真；同一次提交、同一批次或自动重试链的多个仿真自动归档到一起。',
    actions,
  );
  html += `<div class="stat-grid">${stats.map(([label, value, note, glyph]) => `<div class="stat-card"><div class="stat-label">${label}<span class="stat-glyph" aria-hidden="true">${glyph}</span></div><div class="stat-value">${value}</div><div class="stat-note">${note}</div></div>`).join('')}</div>`;
  html += `<div class="empty" data-public-demo-info="overview"><img src="./owl.svg" alt=""><h1>连接本机连接器以查看历史仿真与网页报告</h1><p>连上本机后，所有提交的仿真都会按项目（Library）与 Testbench（TB）自动归档在这里，支持自动更新状态与可下载的交互式 HTML 仿真报告。</p><div class="direct-actions" style="justify-content:center"><button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button><a class="button secondary" href="#direct">前往 Agent 辅助仿真 →</a></div></div>`;
  return html;
}

function connections() {
  let html = heading('连接测试沙箱 · AI CONNECTIONS', '模拟不同 AI 连接与故障状态', '用于在浏览器内演练「正常诊断、拒权、中途断线、工具拦截」四类行为，无需真实密钥，不联系任何外部模型。', `<button class="button primary" data-action="add-connection"><span aria-hidden="true">＋</span> 新建模拟连接</button>`);
  if (!state.connections.length) {
    html += `<div class="empty"><h2>还没有模拟连接</h2><p>创建一个模拟 Agent 或模型连接，测试权限检查、流式中断与证据保护机制。</p><button class="button primary" data-action="add-connection">新建模拟连接</button></div>`;
  }
  html += `<div class="connections-list">${state.connections.map(c => {
    const status = c.status || {};
    const fields = [['传输层 Transport', status.transport || 'unchecked'], ['身份校验 Auth', status.authentication || 'unchecked'], ['模型列表 Catalog', status.catalog || 'unchecked'], ['推理权限 Inference', status.inference_access || 'unverified']];
    return `<article class="panel connection-card"><div class="connection-main"><div class="provider-icon" aria-hidden="true">${c.kind === 'agent' ? '✧' : '⌁'}</div><div class="connection-name"><h3>${escape(c.label)} ${chip(c.enabled ? 'enabled' : 'disabled', c.enabled ? 'green' : '')}</h3><p>${c.kind === 'agent' ? 'Agent 运行时' : '模型 API'} · 离线沙箱 · 演练场景：${escape(title(c.scenario))}</p></div><div class="connection-actions"><button class="button secondary small" data-action="probe" data-id="${escape(c.connection_id)}" ${c.enabled ? '' : 'disabled'}>测试元数据 (Probe)</button><button class="button secondary small" data-action="toggle" data-id="${escape(c.connection_id)}">${c.enabled ? '停用' : '启用'}</button><button class="button secondary small" data-action="remove" data-id="${escape(c.connection_id)}" aria-label="Remove ${escape(c.label)}">删除</button></div></div><div class="connection-readiness">${fields.map(([name, value]) => `<div class="readiness-field"><span>${name}</span><strong>${escape(title(value))}</strong></div>`).join('')}</div><div class="connection-bottom"><span>全部状态来自本地离线模拟，无真实外部调用。</span><span>Revision ${c.revision} · 零凭据</span></div></article>`;
  }).join('')}</div>`;
  if (isPublicDemo()) return html + `<div class="planned-note"><strong>提示：这页用来做什么？</strong><p>你可以在这里新建「中途断线」或「越权拦截」模拟连接，然后回到 <a href="#overview">仿真总览</a> 点开任意场景，在右侧诊断框选中该连接，就能亲眼看到 SpiceOwl 如何拦截危险操作并保留原请求。也可前往 <a href="#agents">AI 助手与评测</a> 或 <a href="#local">本地运行</a>。</p></div>`;
  return html + `<div class="planned-note"><strong>关于真实 AI 助手</strong><p>本页连接卡片仅用于离线沙箱演练。要连接本机真实 Codex 对话或查看 ChipDock 嵌入通道，请前往 <a href="#agents">AI 助手与评测</a>。</p></div>`;
}

function formatBytesHuman(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '—';
  const tib = 1024 ** 4, gib = 1024 ** 3, mib = 1024 ** 2;
  if (bytes >= tib) return `${(bytes / tib).toFixed(2)} TiB`;
  if (bytes >= gib) return `${(bytes / gib).toFixed(1)} GiB`;
  if (bytes >= mib) return `${(bytes / mib).toFixed(0)} MiB`;
  return `${Math.round(bytes / 1024)} KiB`;
}

function formatCpuWithCores(pct) {
  if (!Number.isFinite(pct)) return '—';
  if (pct >= 150) return `${pct.toFixed(0)}% (${(pct / 100).toFixed(1)}核)`;
  return `${pct.toFixed(1)}%`;
}

function recomputeHostLiveSummary() {
  const entries = state.hosts.map(h => hostLiveState.byId.get(h.host_id)).filter(Boolean);
  const reachable = entries.filter(e => e.ok);
  const cpuVals = reachable.map(e => e.resources?.cpu_busy_percent).filter(v => Number.isFinite(v));
  hostLiveState.summary = {
    total_hosts: state.hosts.length,
    reachable_hosts: reachable.length,
    total_cpus: reachable.reduce((acc, e) => acc + (Number(e.resources?.cpu_count) || 0), 0),
    avg_cpu_busy_percent: cpuVals.length ? Number((cpuVals.reduce((a, b) => a + b, 0) / cpuVals.length).toFixed(1)) : null,
    total_memory_bytes: reachable.reduce((acc, e) => acc + (Number(e.resources?.memory_total_bytes) || 0), 0),
    available_memory_bytes: reachable.reduce((acc, e) => acc + (Number(e.resources?.memory_available_bytes) || 0), 0),
    active_simulations: reachable.reduce((acc, e) => acc + (Number(e.simulations?.active_count) || 0), 0),
    my_active_simulations: reachable.reduce((acc, e) => acc + (Number(e.simulations?.my_active_count) || 0), 0),
    my_active_eda_tools: reachable.reduce((acc, e) => acc + (Number(e.simulations?.my_eda_tool_count) || 0), 0),
    active_eda_tools: reachable.reduce((acc, e) => acc + (Number(e.simulations?.eda_tool_count) || 0), 0),
    managed_active_runs: entries.reduce((acc, e) => acc + (e.managed_runs || []).filter(r => r.active).length, 0),
  };
  const mySims = [];
  for (const e of entries) {
    for (const mr of (e.managed_runs || [])) {
      if (mr.active) {
        mySims.push({
          source: 'managed',
          host_id: e.host_id,
          run_id: mr.run_id,
          tool: mr.simulator || 'spectre',
          state: mr.state || 'running',
          cpu_percent: null,
          rss_bytes: null,
          elapsed: '',
        });
      }
    }
    for (const p of (e.simulations?.processes || [])) {
      if (p.is_me && p.category === 'simulation') {
        mySims.push({
          source: 'remote',
          host_id: e.host_id,
          pid: p.pid,
          tool: p.tool,
          state: 'running',
          cpu_percent: p.cpu_percent,
          rss_bytes: p.rss_bytes,
          elapsed: p.elapsed,
        });
      }
    }
  }
  mySims.sort((a, b) => (a.source === 'managed' ? 0 : 1) - (b.source === 'managed' ? 0 : 1) || (b.cpu_percent || 0) - (a.cpu_percent || 0));
  hostLiveState.mySimulations = mySims;
}

async function refreshHostLiveStatus({hostIds = null, silent = false} = {}) {
  if (isPublicDemo() || hostLiveState.loading) return null;
  if (!hostIds && !state.hosts.length) {
    hostLiveState.loaded = true;
    hostLiveState.loadedAt = Date.now();
    hostLiveState.hostSignature = '';
    hostLiveState.byId = new Map();
    hostLiveState.summary = null;
    hostLiveState.mySimulations = [];
    hostLiveState.licenses = null;
    hostLiveState.error = null;
    return null;
  }
  hostLiveState.loading = true;
  hostLiveState.error = null;
  if (location.hash === '#hosts') render();
  try {
    const data = await api('/api/hosts/live-status', {
      method: 'POST',
      body: hostIds ? {host_ids: hostIds} : {},
    });
    if (!hostIds) {
      hostLiveState.byId = new Map();
    }
    for (const item of (data.hosts || [])) {
      hostLiveState.byId.set(item.host_id, item);
    }
    if (data.licenses) {
      hostLiveState.licenses = data.licenses;
    }
    if (Array.isArray(data.registry_hosts)) {
      state.hosts = data.registry_hosts;
      if ($('#host-count')) $('#host-count').textContent = state.hosts.length;
    }
    hostLiveState.observedAt = data.observed_at || new Date().toISOString();
    hostLiveState.loaded = true;
    hostLiveState.loadedAt = Date.now();
    hostLiveState.hostSignature = state.hosts.map(h => h.host_id).sort().join(',');
    recomputeHostLiveSummary();
    if (!silent) {
      const okCnt = (data.hosts || []).filter(h => h.ok).length;
      toast(`已刷新 ${okCnt}/${(data.hosts || []).length} 台服务器的实时资源、仿真与 License 状态。`);
    }
    return data;
  } catch (error) {
    hostLiveState.error = error.message;
    hostLiveState.loaded = true;
    hostLiveState.loadedAt = Date.now();
    hostLiveState.hostSignature = state.hosts.map(h => h.host_id).sort().join(',');
    if (!silent) toast(error.message);
    return null;
  } finally {
    hostLiveState.loading = false;
    if (location.hash === '#hosts') {
      render();
    } else if (location.hash === '#direct' && !['codex-message', 'direct-netlist'].includes(document.activeElement?.id || '')) {
      render();
    }
  }
}

function renderMySimulationsStrip() {
  const mySims = hostLiveState.mySimulations || [];
  if (!mySims.length) return '';

  const hostSet = new Set(mySims.map(m => m.host_id));
  const totalCores = mySims.reduce((acc, m) => acc + (Number.isFinite(m.cpu_percent) ? m.cpu_percent / 100 : 0), 0);
  const totalRss = mySims.reduce((acc, m) => acc + (Number.isFinite(m.rss_bytes) ? m.rss_bytes : 0), 0);

  const chips = mySims.map(item => {
    if (item.source === 'managed') {
      return `<div class="pool-my-sim-chip"><strong>${escape(item.host_id)}</strong><code>${escape(item.tool)}</code><span>${escape(item.run_id)}</span>${chip(item.state, 'blue')}<button type="button" class="button secondary small" data-action="host-open-run" data-id="${escape(item.run_id)}">盯守 →</button></div>`;
    }
    return `<div class="pool-my-sim-chip"><strong>${escape(item.host_id)}</strong><code>${escape(item.tool)}</code><small>${escape(formatCpuWithCores(item.cpu_percent))} · ${escape(formatBytesHuman(item.rss_bytes))} · ${escape(item.elapsed)}</small></div>`;
  }).join('');

  return `
    <section class="pool-my-sims-strip active">
      <div class="pool-my-sims-head">
        <h2>👤 我的运行中仿真 <span class="pool-my-sims-badge">${mySims.length} 个 · 分布于 ${hostSet.size} 台服务器</span></h2>
        <div class="pool-bar-legend">
          <span><i class="pool-legend-dot me"></i> 紫色条 = 我的仿真占用（共 ${totalCores.toFixed(1)} 核 · ${escape(formatBytesHuman(totalRss))}）</span>
          <span><i class="pool-legend-dot other"></i> 其他颜色 = 服务器其余占用</span>
        </div>
      </div>
      <div class="pool-my-sims-list">${chips}</div>
    </section>`;
}

function renderLicenseBar() {
  const lic = hostLiveState.licenses;
  if (!lic && hostLiveState.loading) {
    return `<section class="pool-license-bar"><div class="pool-license-head"><strong>🔑 SPICE 仿真 License 余量</strong><span class="subtle-note">正在自动检测 FlexLM SPICE License 服务…</span></div></section>`;
  }
  if (!lic) return '';
  if (!lic.available) {
    const msg = lic.status === 'no_lmstat'
      ? '未在远端 PATH 中检测到 FlexLM lmstat（如使用开源 ngspice 无需商业 License）'
      : lic.status === 'no_specs'
      ? '未在远端环境或 rc 中发现 License 服务器配置'
      : '未能连上 FlexLM License 服务器（稍后点击刷新重试）';
    return `<section class="pool-license-bar"><div class="pool-license-head"><strong>🔑 SPICE 仿真 License 余量</strong><span class="subtle-note">${escape(msg)}</span></div></section>`;
  }

  const pillClass = f => (f.used_percent >= 90 ? 'high' : f.used_percent >= 70 ? 'warn' : '');
  const renderPill = f => {
    const tip = (f.servers || []).map(sv => `${sv.spec}: ${sv.in_use}/${sv.issued}`).join(' | ');
    return `<div class="pool-lic-pill ${pillClass(f)}" title="${escape(tip || f.feature)}"><strong>${escape(f.label)}</strong><span class="lic-count">${f.in_use}/${f.issued}</span><span class="lic-avail">余 ${f.available}</span></div>`;
  };
  const primary = lic.features || [];
  const shownKeys = new Set(primary.map(f => f.label));
  const extraActive = (lic.all_active_features || []).filter(f => !shownKeys.has(f.label));

  return `
    <section class="pool-license-bar">
      <div class="pool-license-head">
        <strong>🔑 SPICE 仿真 License 余量</strong>
        <span class="subtle-note">已检测 ${lic.servers_responsive} 台 License 服务 · 格式：已用/总数 · 剩余可用（悬停看分服明细）</span>
      </div>
      <div class="pool-lic-grid">${primary.map(renderPill).join('') || '<span class="subtle-note">当前未检测到 SPICE 仿真相关 License 特征</span>'}</div>
      ${extraActive.length ? `<details class="home-advanced"><summary>展开其余 ${extraActive.length} 项在用 EDA License（Virtuoso / 数字后端等）</summary><div class="pool-lic-grid" style="margin-top:8px">${extraActive.map(renderPill).join('')}</div></details>` : ''}
    </section>`;
}

function renderHostLiveCard(host) {
  const live = hostLiveState.byId.get(host.host_id) || null;
  const fallbackRes = host.last_resources?.resources || {};
  const res = live ? (live.resources || {}) : fallbackRes;
  const cpuPct = Number.isFinite(res.cpu_busy_percent) ? Math.max(0, Math.min(100, res.cpu_busy_percent)) : null;
  const cpuCount = Number.isFinite(res.cpu_count) ? res.cpu_count : null;
  const load1 = Number.isFinite(res.load_1m) ? res.load_1m.toFixed(2) : '—';
  const load5 = Number.isFinite(res.load_5m) ? res.load_5m.toFixed(2) : '—';
  const memTotal = Number.isFinite(res.memory_total_bytes) ? res.memory_total_bytes : null;
  const memAvail = Number.isFinite(res.memory_available_bytes) ? res.memory_available_bytes : null;
  const memUsed = (memTotal !== null && memAvail !== null && memTotal >= memAvail) ? (memTotal - memAvail) : null;
  const memPct = (memUsed !== null && memTotal > 0) ? Math.max(0, Math.min(100, (memUsed / memTotal) * 100)) : null;
  const diskAvail = Number.isFinite(res.home_disk_available_bytes) ? res.home_disk_available_bytes : null;

  const myCpuPct = Number.isFinite(res.my_sim_cpu_percent) ? Math.max(0, Math.min(cpuPct ?? 100, res.my_sim_cpu_percent)) : 0;
  const myCpuCores = Number.isFinite(res.my_sim_cpu_cores) ? res.my_sim_cpu_cores : 0;
  const otherCpuPct = cpuPct !== null ? Math.max(0, cpuPct - myCpuPct) : 0;

  const myMemBytes = Number.isFinite(res.my_sim_memory_bytes) ? res.my_sim_memory_bytes : 0;
  const myMemPct = Number.isFinite(res.my_sim_memory_percent) ? Math.max(0, Math.min(memPct ?? 100, res.my_sim_memory_percent)) : 0;
  const otherMemPct = memPct !== null ? Math.max(0, memPct - myMemPct) : 0;

  const sims = live?.simulations || null;
  const simCount = sims ? (sims.active_count || 0) : 0;
  const mySimCount = sims ? (sims.my_active_count || 0) : 0;
  const edaToolCount = sims ? (sims.eda_tool_count || 0) : 0;
  const processes = sims?.processes || [];
  const managedRuns = live?.managed_runs || [];
  const activeManagedRuns = managedRuns.filter(r => r.active);
  const hasMySim = mySimCount > 0 || activeManagedRuns.length > 0;

  const level = live ? live.load_level : (hostLiveState.loading ? 'moderate' : 'idle');
  const levelBadge = !live && hostLiveState.loading
    ? chip('采样中…', 'blue')
    : !live
    ? chip('待采样', '')
    : !live.ok
    ? chip('连接异常', 'amber')
    : level === 'busy'
    ? chip('高负载', 'red')
    : level === 'moderate'
    ? chip(simCount > 0 ? '仿真运行中' : '中等负载', 'blue')
    : chip(simCount > 0 ? '较空闲' : '空闲推荐', 'green');

  const barClass = pct => (pct === null ? 'ok' : pct >= 80 ? 'high' : pct >= 55 ? 'warn' : 'ok');

  const toolTags = sims ? Object.entries(sims.by_tool || {}).map(([tool, cnt]) => {
    const isSim = processes.some(p => p.tool === tool && p.category === 'simulation');
    return `<span class="pool-tool-tag ${isSim ? 'sim' : 'eda'}">${escape(tool)} ×${cnt}</span>`;
  }).join('') : '';

  const renderProcRow = p => `<tr class="${p.is_me ? 'is-me' : ''}"><td><strong>${escape(p.tool)}</strong></td><td>${escape(p.user)}${p.is_me ? '<span class="pool-me-pill">我</span>' : ''}</td><td>${escape(formatCpuWithCores(p.cpu_percent))}</td><td>${escape(formatBytesHuman(p.rss_bytes))}</td><td>${escape(p.elapsed)}</td></tr>`;

  const mySimProcs = processes.filter(p => p.is_me && p.category === 'simulation');
  const otherProcs = processes.filter(p => !(p.is_me && p.category === 'simulation'));
  const otherSimCount = Math.max(0, simCount - mySimCount);

  let simsBody = '';
  if (!live && hostLiveState.loading) {
    simsBody = '<p class="subtle-note">正在实时读取 CPU、内存与仿真进程…</p>';
  } else if (!live) {
    simsBody = '<p class="subtle-note">点击右上角「刷新」读取该服务器实时资源与正在运行的仿真。</p>';
  } else if (!live.ok) {
    simsBody = `<p class="error-text">${escape(live.error?.message || '无法读取该服务器的实时状态。')}</p>`;
  } else {
    const parts = [];
    if (activeManagedRuns.length) {
      parts.push(`<div class="pool-managed-list">${activeManagedRuns.map(r => `<div class="pool-managed-item"><span><strong>${escape(r.run_id)}</strong> · ${escape(r.simulator)} (${escape(r.backend)})</span><div>${chip(r.state, 'blue')} <button type="button" class="button secondary small" data-action="host-open-run" data-id="${escape(r.run_id)}">盯守 →</button></div></div>`).join('')}</div>`);
    }
    if (mySimProcs.length) {
      parts.push(`<div class="pool-proc-wrap"><table class="pool-proc-table"><thead><tr><th>我的仿真</th><th>用户</th><th>CPU</th><th>内存</th><th>时长</th></tr></thead><tbody>${mySimProcs.map(renderProcRow).join('')}</tbody></table></div>`);
    }
    if (otherProcs.length) {
      const otherLabel = otherSimCount > 0
        ? `查看其他用户仿真与 EDA 进程（${otherSimCount} 个仿真 · 共 ${otherProcs.length} 个进程）`
        : `查看本机其他 EDA 工具进程（${otherProcs.length} 个）`;
      parts.push(`<details class="home-advanced"><summary>${escape(otherLabel)}</summary>${toolTags ? `<div class="pool-tool-tags" style="margin-top:8px">${toolTags}</div>` : ''}<div class="pool-proc-wrap" style="margin-top:8px"><table class="pool-proc-table"><thead><tr><th>进程</th><th>用户</th><th>CPU</th><th>内存</th><th>时长</th></tr></thead><tbody>${otherProcs.map(renderProcRow).join('')}</tbody></table></div></details>`);
    } else if (!hasMySim) {
      parts.push('<div class="pool-sim-idle">✓ 当前空闲，可直接提交仿真</div>');
    }
    simsBody = parts.join('');
  }

  const mySimHeadHtml = live && live.ok && hasMySim
    ? `<div class="pool-sims-head"><strong>我的仿真运行中：${mySimCount + activeManagedRuns.length} 个（占 ${escape(formatCpuWithCores(sims?.my_sim_cpu_percent || 0))} · ${escape(formatBytesHuman(myMemBytes))}）</strong></div>`
    : '';

  const obsStamp = live?.observed_at || host.last_resources?.observed_at || host.last_probe?.observed_at || null;
  const obsTime = obsStamp && Number.isFinite(Date.parse(obsStamp)) ? new Date(obsStamp).toLocaleTimeString() : '尚未采样';

  const myCpuNote = myCpuPct > 0 || myCpuCores > 0
    ? ` <span class="pool-me-stat">· 我占 ${myCpuPct.toFixed(1)}% (${myCpuCores.toFixed(1)}核)</span>`
    : '';
  const myMemNote = myMemBytes > 0
    ? ` <span class="pool-me-stat">· 我占 ${escape(formatBytesHuman(myMemBytes))}</span>`
    : '';

  return `
    <article class="pool-live-card level-${escape(level)} ${hasMySim ? 'has-my-sim' : ''}">
      <div class="pool-live-head">
        <div class="pool-live-title">
          <h3>${escape(host.host_id)} ${levelBadge} ${hasMySim ? `<span class="pool-my-sims-badge">👤 我的仿真 ×${mySimCount + activeManagedRuns.length}</span>` : ''}</h3>
          <small>${escape(host.label)}</small>
        </div>
        <button type="button" class="button secondary small" data-action="host-live-refresh-one" data-id="${escape(host.host_id)}" ${hostLiveState.loading ? 'disabled' : ''}>刷新</button>
      </div>
      <div class="pool-meters">
        <div class="pool-meter">
          <div class="pool-meter-top">
            <strong>CPU 占用</strong>
            <span>${cpuPct !== null ? `${cpuPct.toFixed(1)}%` : '—'}${cpuCount !== null ? ` · ${cpuCount} 核` : ''}${myCpuNote} · Load ${load1} / ${load5}</span>
          </div>
          <div class="pool-bar" title="${myCpuPct > 0 ? `紫色：我的仿真 ${myCpuPct.toFixed(1)}% | 其余占用 ${otherCpuPct.toFixed(1)}%` : ''}">${myCpuPct > 0 ? `<i class="seg-me" style="width:${myCpuPct.toFixed(1)}%"></i>` : ''}<i class="${barClass(cpuPct)}" style="width:${otherCpuPct.toFixed(1)}%"></i></div>
        </div>
        <div class="pool-meter">
          <div class="pool-meter-top">
            <strong>内存占用</strong>
            <span>${memUsed !== null && memTotal !== null ? `${formatBytesHuman(memUsed)} / ${formatBytesHuman(memTotal)}（可用 ${formatBytesHuman(memAvail)}）` : '—'}${myMemNote}</span>
          </div>
          <div class="pool-bar" title="${myMemPct > 0 ? `紫色：我的仿真 ${myMemPct.toFixed(1)}% | 其余占用 ${otherMemPct.toFixed(1)}%` : ''}">${myMemPct > 0 ? `<i class="seg-me" style="width:${myMemPct.toFixed(1)}%"></i>` : ''}<i class="${barClass(memPct)}" style="width:${otherMemPct.toFixed(1)}%"></i></div>
        </div>
        <div class="pool-disk-row">
          <span>主目录可用磁盘</span>
          <code>${diskAvail !== null ? formatBytesHuman(diskAvail) : '—'}</code>
        </div>
      </div>
      <div class="pool-sims-box">
        ${mySimHeadHtml}
        ${simsBody}
      </div>
      <div class="pool-live-foot">
        <span>最近采样：${escape(obsTime)}</span>
        <button type="button" class="button secondary small" data-action="direct-use-placement" data-id="${escape(host.host_id)}">在此机新建仿真 →</button>
      </div>
    </article>`;
}

function hosts() {
  if (isPublicDemo()) return publicHostPage();
  syncHostSelection();
  let html = heading(
    'SERVER POOL & LIVE SIMULATIONS',
    '服务器池资源与运行中仿真',
    '实时展示已连接服务器的 CPU、内存、磁盘占用与 SPICE License 余量。',
    `<div class="host-page-actions"><button type="button" class="button secondary" data-action="host-live-refresh" ${hostLiveState.loading || !state.hosts.length ? 'disabled' : ''}>${hostLiveState.loading ? '采样中…' : '刷新资源'}</button><button type="button" class="button secondary" data-action="open-ssh-setup-wizard">＋ 管理服务器 ↗</button><button type="button" class="button primary" data-action="hosts-next-sim" ${!state.hosts.length ? 'disabled' : ''}>${directState.runs.length ? '下一步：配置仿真 →' : '下一步：运行第一个仿真 →'}</button></div>`
  );

  if (hostLiveState.error) {
    html += `<p class="error-text" role="alert">${escape(hostLiveState.error)}</p>`;
  }

  if (!state.hosts.length) {
    html += `<div class="empty"><h2>尚未连接任何 EDA 服务器</h2><p>请先在「首页与连接」中完成服务器配置与连接，连上的服务器会自动在这里展示实时资源占用与运行中的仿真。</p><div class="direct-actions" style="justify-content:center"><a class="button primary" href="#quickstart">返回首页与连接 →</a><button type="button" class="button secondary" data-action="open-ssh-setup-wizard">＋ 打开 SSH 配置向导 ↗</button></div></div>`;
  } else {
    const s = hostLiveState.summary;
    const totalMemGiB = s && s.total_memory_bytes ? (s.total_memory_bytes / 2 ** 30).toFixed(0) : '—';
    const availMemGiB = s && s.available_memory_bytes ? (s.available_memory_bytes / 2 ** 30).toFixed(0) : '—';
    html += `
      <div class="pool-kpi-grid">
        <div class="pool-kpi-card">
          <span>已连接服务器</span>
          <strong>${state.hosts.length} 台</strong>
          <small>${s ? `${s.reachable_hosts} 台在线已采样` : (hostLiveState.loading ? '正在并发采样…' : '准备采样')}</small>
        </div>
        <div class="pool-kpi-card">
          <span>集群总核数 / 平均 CPU</span>
          <strong>${s && s.total_cpus ? `${s.total_cpus} 核` : '—'}</strong>
          <small>${s && Number.isFinite(s.avg_cpu_busy_percent) ? `平均 CPU 占用 ${s.avg_cpu_busy_percent}%` : '等待实时采样'}</small>
        </div>
        <div class="pool-kpi-card">
          <span>集群可用 / 总内存</span>
          <strong>${s && s.total_memory_bytes ? `${availMemGiB} / ${totalMemGiB} GiB` : '—'}</strong>
          <small>${s && s.total_memory_bytes ? `整体内存占用 ${(((s.total_memory_bytes - s.available_memory_bytes) / s.total_memory_bytes) * 100).toFixed(1)}%` : '等待实时采样'}</small>
        </div>
        <div class="pool-kpi-card">
          <span>当前运行中仿真</span>
          <strong>${s ? `${s.active_simulations} 个` : '—'}</strong>
          <small>${s ? `${s.my_active_simulations ? `我的 ${s.my_active_simulations} 个 · ` : ''}${s.active_eda_tools} 个 EDA 工具 · ${s.managed_active_runs} 个托管任务` : '统计 Spectre / ngspice 等'}</small>
        </div>
      </div>`;

    html += renderMySimulationsStrip();
    html += renderLicenseBar();

    // Automatically pin servers running the current user's simulations to the very front!
    const sortedHosts = state.hosts
      .map((host, idx) => {
        const live = hostLiveState.byId.get(host.host_id);
        const mySims = (live?.simulations?.my_active_count || 0) + (live?.managed_runs || []).filter(r => r.active).length;
        const myCpu = live?.simulations?.my_sim_cpu_percent || 0;
        return {host, idx, mySims, myCpu};
      })
      .sort((a, b) =>
        (b.mySims > 0 ? 1 : 0) - (a.mySims > 0 ? 1 : 0)
        || b.mySims - a.mySims
        || b.myCpu - a.myCpu
        || a.idx - b.idx
      )
      .map(item => item.host);

    html += `<div class="pool-live-grid">${sortedHosts.map(renderHostLiveCard).join('')}</div>`;
  }

  return html;
}

function metric(value, suffix = '', digits = 1) {
  return Number.isFinite(value) ? `${escape(value.toFixed(digits))}${suffix}` : 'Unknown';
}

function syncHostSelection() {
  // A newly registered host must not silently expand an established selection.
  if (selectedHostIds === null && state.hosts.length) selectedHostIds = new Set(state.hosts.length <= 32 ? state.hosts.map(host => host.host_id) : []);
  if (selectedHostIds !== null) {
    const registered = new Set(state.hosts.map(host => host.host_id));
    selectedHostIds = new Set([...selectedHostIds].filter(id => registered.has(id)));
  }
}

function hostSelectionLabel() {
  const count = selectedHostIds?.size || 0;
  return `${count} of ${state.hosts.length} hosts selected · maximum 32 per check or plan${count > 32 ? ' · Reduce the selection to continue' : ''}`;
}

function selectedPoolIds() {
  syncHostSelection();
  const ids = state.hosts.filter(host => selectedHostIds?.has(host.host_id)).map(host => host.host_id);
  if (!ids.length || ids.length > 32) throw new Error('Select 1–32 hosts in the table before checking resources or preparing a placement plan.');
  return ids;
}

function hostPlanScope() {
  return `Placement scope: ${selectedHostIds?.size || 0} selected host(s). Choose 1–32 rows above. An existing native run keeps its original host even when that host is outside this selection.`;
}

function invalidateHostPlans() {
  hostSelectionRevision++;
  placement = null; executionPlan = null;
  const result = $('.placement-result');
  if (result) result.innerHTML = '<p class="subtle-note">Selection changed. Evaluate the selected hosts again to prepare a new recommendation or plan.</p>';
  $('.pool-placement .plan-summary')?.remove();
}

function updateHostSelectionUI() {
  syncHostSelection();
  const count = selectedHostIds?.size || 0, label = $('#host-selection-count');
  if (label) label.textContent = hostSelectionLabel();
  document.querySelectorAll('[data-host-select]').forEach(input => {
    input.checked = selectedHostIds?.has(input.dataset.hostSelect) || false;
    input.disabled = poolScanning;
  });
  const scan = $('[data-action="pool-scan"]');
  if (scan) scan.disabled = poolScanning || !count || count > 32;
  const scope = $('#placement-scope');
  if (scope) scope.textContent = hostPlanScope();
  document.querySelectorAll('#placement-form [type="submit"], #execution-plan-form [type="submit"]').forEach(button => {
    button.disabled = planningBusy || poolScanning || !count || count > 32;
  });
  const all = $('[data-action="host-select-all"]'), none = $('[data-action="host-select-none"]');
  if (all) all.disabled = poolScanning || !state.hosts.length || state.hosts.length > 32;
  if (none) none.disabled = poolScanning || !count;
}

function observationTime(observation) {
  if (!observation) return 'Never checked';
  const time = Date.parse(observation.observed_at);
  return Number.isFinite(time) ? new Date(time).toLocaleString() : 'Timestamp unavailable';
}

function connectionEvidence(host) {
  const observations = [host.last_probe, host.last_resources].filter(Boolean);
  const now = Date.now();
  const valid = observation => Number.isFinite(Date.parse(observation.observed_at)) && Date.parse(observation.observed_at) <= now;
  return observations.sort((a, b) => Number(valid(b)) - Number(valid(a)) || (valid(a) && valid(b) ? Date.parse(b.observed_at) - Date.parse(a.observed_at) : 0))[0] || null;
}

function connectionStatus(observation) {
  if (!observation) return {label: 'Never checked', color: '', help: ''};
  const stamp = Date.parse(observation.observed_at);
  if (!Number.isFinite(stamp) || stamp > Date.now()) return {label: 'Timestamp invalid', color: 'amber', help: 'This observation has an invalid or future timestamp. Check the clock and obtain a new connection observation.'};
  const guidance = {
    ssh_host_key_unverified: ['Trust pending', 'Verify the server fingerprint with your administrator or another trusted source, establish SSH trust, then check again. Your login key is a separate identity.'],
    ssh_host_key_changed: ['Host key changed', 'Ask the administrator to verify the changed server identity before updating its trust record.'],
    ssh_permission_denied: ['Authentication denied', 'Check the SSH alias, remote account and authorized login key, including the jump host.'],
    ssh_config_invalid: ['SSH configuration error', 'Review the selected alias and the SSH configuration on the computer running SpiceOwl.'],
    ssh_name_resolution_failed: ['Name resolution failed', 'Check the target and jump-host names and the required VPN or internal DNS.'],
    ssh_network_unreachable: ['Route unavailable', 'Check the network, VPN and jump-host route. The failing hop is not yet identified.'],
    ssh_connection_refused: ['Connection refused', 'Check the SSH service and port on the target and jump hosts.'],
    ssh_connection_timeout: ['Connection timed out', 'Check network access, VPN and the jump-host route, then retry the bounded check.'],
    ssh_connection_lost: ['Connection lost', 'The SSH connection closed before the check completed. Simulation state remains unknown.'],
    probe_timeout: ['Check timed out', 'The bounded check did not finish. Review the route and server responsiveness before checking again.'],
    identity_mismatch: ['Identity mismatch', 'The returned hostname or username differs from the registered identity. Review the target mapping before proceeding.'],
    identity_unverified: ['Identity unverified', 'Verify the connection and registered hostname and username before reading resources.'],
  };
  if (observation.error) {
    const [label, help] = guidance[observation.error.code] || ['Check incomplete', observation.error.message || 'Inspect the saved connection error.'];
    return {label, help, color: observation.error.code === 'ssh_host_key_changed' || observation.error.code === 'identity_mismatch' ? 'red' : 'amber'};
  }
  if (observation.synthetic !== false || observation.transport !== 'reachable' || observation.identity?.verified !== true) return {label: 'Identity unverified', color: 'amber', help: 'A verified remote identity has not been established by this observation.'};
  return {label: 'Verified at last check', color: 'green', help: ''};
}

function resourceStatus(sample) {
  if (!sample) return {label: 'No resource check', color: ''};
  if (sample.error) return {label: 'Resource check failed', color: 'amber'};
  if (sample.synthetic !== false || sample.transport !== 'reachable' || sample.identity?.verified !== true) return {label: 'Resource identity unverified', color: 'amber'};
  const age = (Date.now() - Date.parse(sample.observed_at)) / 1000;
  if (!Number.isFinite(age) || age < 0) return {label: 'Timestamp invalid', color: 'amber'};
  if (age > 120) return {label: 'Resource data stale', color: 'amber'};
  const keys = ['cpu_count', 'cpu_busy_percent', 'load_1m', 'load_5m', 'memory_total_bytes', 'memory_available_bytes', 'home_disk_available_bytes'];
  if (keys.some(key => !Number.isFinite(sample.resources?.[key]))) return {label: 'Resource data incomplete', color: 'amber'};
  return {label: 'Recent resource sample', color: 'green'};
}

function poolOverview() {
  const rows = state.hosts.map(host => {
    const sample = host.last_resources, r = sample?.resources || {};
    const evidence = connectionEvidence(host), connection = connectionStatus(evidence), resources = resourceStatus(sample);
    return `<tr><td class="host-select-cell"><input type="checkbox" data-host-select="${escape(host.host_id)}" aria-label="Select ${escape(host.label)} for pool check" ${selectedHostIds?.has(host.host_id) ? 'checked' : ''} ${poolScanning ? 'disabled' : ''}></td><th scope="row">${escape(host.label)}<small>${escape(host.host_id)}</small></th><td class="host-connection-cell">${chip(connection.label, connection.color)}<small>Connection: ${escape(observationTime(evidence))}</small>${connection.help ? `<details class="host-next-step"><summary>Next step</summary><p>${escape(connection.help)}</p></details>` : ''}<button class="button secondary small" data-action="host-probe" data-id="${escape(host.host_id)}">Check connection</button></td><td>${metric(r.cpu_busy_percent, '%')}<small>${metric(r.cpu_count, ' CPUs', 0)}</small></td><td>${metric(r.load_1m)} / ${metric(r.load_5m)}</td><td>${metric(Number.isFinite(r.memory_available_bytes) ? r.memory_available_bytes / 2**30 : null, ' GiB')}<small>of ${metric(Number.isFinite(r.memory_total_bytes) ? r.memory_total_bytes / 2**30 : null, ' GiB')}</small></td><td data-resource-status="${escape(host.host_id)}">${chip(resources.label, resources.color)}<small>Resources: ${escape(observationTime(sample))}</small>${sample?.error ? `<small>${escape(sample.error.message)}</small>` : ''}</td></tr>`;
  }).join('');
  let html = `<section class="panel"><div class="panel-head"><h2>Connections and resources</h2><span class="section-note">Two hosts checked at a time · explicit checks</span></div><p class="host-table-note">Listed hosts are registered candidates. Resource values are saved samples and expire after two minutes; unknown values do not mean idle. No automatic remote polling.</p><div class="host-selection-bar"><div><strong id="host-selection-count" role="status">${escape(hostSelectionLabel())}</strong><small>${state.hosts.length > 32 ? 'Choose the hosts for this check using the row checkboxes. No partial pool is chosen automatically.' : 'Only checked rows will be contacted. New registrations are not added to your existing selection.'}</small></div><div><button class="button secondary small" data-action="host-select-all" ${poolScanning || !state.hosts.length || state.hosts.length > 32 ? 'disabled' : ''}>Select all</button><button class="button secondary small" data-action="host-select-none" ${poolScanning || !selectedHostIds?.size ? 'disabled' : ''}>Clear selection</button></div></div><div class="pool-table-wrap"><table class="pool-table"><thead><tr><th scope="col">Select</th><th>Host</th><th>Connection evidence</th><th>CPU busy</th><th>Load 1m / 5m</th><th>Memory available</th><th>Resource evidence</th></tr></thead><tbody>${rows || '<tr><td colspan="7">No registered hosts.</td></tr>'}</tbody></table></div></section>`;
  html += `<section class="panel pool-placement"><div class="panel-head"><h2>Plan a new execution</h2><span class="chip">NO RESERVATION</span></div><div class="panel-body"><p id="placement-scope" class="subtle-note">${escape(hostPlanScope())}</p><form id="placement-form" class="placement-form"><div><label for="pool-cpus">Requested CPUs</label><input id="pool-cpus" name="cpus" type="number" min="1" max="4096" value="${requestedCpus}" required></div><div><label for="pool-memory">Memory (GiB)</label><input id="pool-memory" name="memory" type="number" min="0.001" step="any" max="1048576" value="${requestedMemory}" required></div><div><label for="pool-simulator">Simulator</label><select id="pool-simulator" name="simulator"><option value="spectre" ${requestedSimulator === 'spectre' ? 'selected' : ''}>Spectre</option><option value="ngspice" ${requestedSimulator === 'ngspice' ? 'selected' : ''}>ngspice</option></select></div><button class="button secondary" type="submit">Evaluate saved data</button></form><div class="placement-result">${placement ? `<strong>${placement.recommended_host_id ? 'Proposed host: ' + escape(placement.recommended_host_id) : 'No eligible host in this snapshot'}</strong><p class="subtle-note">Evaluation: ${escape(new Date(placement.evaluated_at).toLocaleString())} · ${placement.candidates.length} candidate(s). Resource observations expire; this does not reserve the host.</p>${placement.recommended_host_id ? `<div class="direct-handoff"><button class="button primary small" type="button" data-action="direct-use-placement" data-id="${escape(placement.recommended_host_id)}">用推荐主机创建直连仿真 →</button></div>` : ''}<ul>${placement.excluded.map(h => `<li>${escape(h.label || h.host_id)}: ${escape(h.reasons.join('; '))}</li>`).join('')}</ul>` : '<p class="subtle-note">Set requirements, select 1–32 hosts above, then evaluate their saved observations. Unknown nodes are excluded.</p>'}</div><form id="execution-plan-form" class="execution-plan-form"><label for="execution-kind">Simulation origin</label><select id="execution-kind" name="kind"><option value="standalone">New standalone exported netlist</option><option value="virtuoso_managed">Existing Virtuoso-managed run</option></select><label for="execution-ref">Experiment input reference / native run reference</label><input id="execution-ref" name="reference" maxlength="96" placeholder="experiment-rc-check" required><label for="execution-host">Existing native host (Virtuoso only)</label><select id="execution-host" name="host">${state.hosts.map(h => `<option value="${escape(h.host_id)}">${escape(h.label)}</option>`).join('')}</select><button class="button secondary" type="submit">Prepare reviewable plan</button></form>${executionPlan ? planSummary(executionPlan) : ''}</div></section>`;
  return html;
}

function codexThread(id) {
  if (!id || typeof id !== 'string') return null;
  let thread = codexPanelState.threads.find(item => item.id === id);
  if (!thread) {
    thread = {id, items: [], truncated: false};
    codexPanelState.threads.push(thread);
    if (codexPanelState.threads.length > 20) { codexPanelState.threads.shift(); codexPanelState.historyTruncated = true; }
  }
  return thread;
}

