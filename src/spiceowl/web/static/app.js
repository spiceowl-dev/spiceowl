'use strict';
/* SpiceOwl Web — Host forms, placement engine, page router, event delegation, and bootstrap. */
async function submitWizardHost(probeAfter = false) {
  if (wizardState.busy) return;
  const payload = {
    host_id: wizardDraft.host_id.trim(),
    label: (wizardDraft.label || wizardDraft.host_id).trim(),
    ssh_target: wizardDraft.ssh_target.trim(),
    expected_host: wizardDraft.expected_host.trim(),
    expected_user: wizardDraft.expected_user.trim(),
    simulator: wizardDraft.simulator || 'spectre',
    simulator_executable: wizardDraft.simulator_executable.trim() || null,
    probe: !!probeAfter,
  };
  if (!payload.host_id || !payload.ssh_target || !payload.expected_host || !payload.expected_user) {
    wizardState.error = '请完整填写服务器 ID、OpenSSH 别名、期望远端主机名与用户名。';
    render();
    return;
  }
  wizardState.busy = true; wizardState.error = null; render();
  try {
    const res = await api('/api/wizard/register-host', {method: 'POST', body: payload});
    wizardState.lastProbe = res.probe || null;
    wizardDraft.selected_host_id = res.host.host_id;
    await refresh();
    toast(probeAfter
      ? (res.probe?.identity?.verified && !res.probe?.error ? `服务器 ${res.host.host_id} 验证通过！可以继续第 3 步。` : '服务器已登记，但连接验证未通过，请查看提示。')
      : `服务器 ${res.host.host_id} 已登记到本地。`);
  } catch (error) { wizardState.error = error.message; toast(error.message); }
  finally { wizardState.busy = false; await refreshWizard(); }
}

// Interactive waveform drag-to-zoom & trend click-to-drill-down
let wfDrag = null;
function svgClientToViewX(svg, clientX) {
  const rect = svg.getBoundingClientRect();
  const W = Number(svg.dataset.w || 760);
  if (!rect.width) return 0;
  return ((clientX - rect.left) / rect.width) * W;
}
document.addEventListener('pointerdown', event => {
  const svg = event.target.closest('svg[data-wf-zoom-svg="1"]');
  if (!svg || directState.wfBusy) return;
  const padL = Number(svg.dataset.padl || 66), padR = Number(svg.dataset.padr || 18), W = Number(svg.dataset.w || 760);
  const x = Math.max(padL, Math.min(W - padR, svgClientToViewX(svg, event.clientX)));
  if (directState.wfToolMode === 'cursor') {
    const plotW = W - padL - padR;
    const xMin = Number(svg.dataset.xmin), xMax = Number(svg.dataset.xmax);
    const valX = xMin + ((x - padL) / Math.max(1, plotW)) * (xMax - xMin);
    if (directState.wfCursorNext === 'A') {
      directState.wfCursorA = valX;
      directState.wfCursorNext = 'B';
    } else {
      directState.wfCursorB = valX;
      directState.wfCursorNext = 'A';
    }
    render();
    return;
  }
  wfDrag = {svg, startX: x, curX: x, padL, padR, W};
  const brush = svg.querySelector('.wf-zoom-brush');
  if (brush) { brush.setAttribute('x', x); brush.setAttribute('width', '0'); brush.hidden = false; }
});
document.addEventListener('pointermove', event => {
  if (!wfDrag) return;
  const x = Math.max(wfDrag.padL, Math.min(wfDrag.W - wfDrag.padR, svgClientToViewX(wfDrag.svg, event.clientX)));
  wfDrag.curX = x;
  const brush = wfDrag.svg.querySelector('.wf-zoom-brush');
  if (brush) {
    brush.setAttribute('x', Math.min(wfDrag.startX, x).toFixed(1));
    brush.setAttribute('width', Math.abs(x - wfDrag.startX).toFixed(1));
  }
});
document.addEventListener('pointerup', async () => {
  if (!wfDrag) return;
  const d = wfDrag; wfDrag = null;
  const brush = d.svg.querySelector('.wf-zoom-brush');
  if (brush) brush.hidden = true;
  if (Math.abs(d.curX - d.startX) < 12) return;
  const plotW = d.W - d.padL - d.padR;
  const xMin = Number(d.svg.dataset.xmin), xMax = Number(d.svg.dataset.xmax);
  const f0 = (Math.min(d.startX, d.curX) - d.padL) / plotW;
  const f1 = (Math.max(d.startX, d.curX) - d.padL) / plotW;
  const newMin = xMin + f0 * (xMax - xMin);
  const newMax = xMin + f1 * (xMax - xMin);
  if (newMax > newMin) await runWaveformQuery({xMin: String(newMin), xMax: String(newMax)});
});
document.addEventListener('click', async event => {
  const svg = event.target.closest('svg[data-wf-trend-svg="1"]');
  if (!svg || directState.wfBusy) return;
  const count = Number(svg.dataset.count || 0);
  if (count <= 0) return;
  const padL = Number(svg.dataset.padl || 66), padR = Number(svg.dataset.padr || 18), W = Number(svg.dataset.w || 760);
  const x = Math.max(padL, Math.min(W - padR, svgClientToViewX(svg, event.clientX)));
  const frac = (x - padL) / Math.max(1, W - padL - padR);
  const idx = Math.max(0, Math.min(count - 1, Math.round(frac * Math.max(0, count - 1))));
  await runWaveformCycles(idx);
});

$('#connection-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector('[type=submit]'); button.disabled = true;
  try {
    const fields = new FormData(form);
    const kind = fields.get('kind');
    await api('/api/connections', {method: 'POST', body: {label: fields.get('label'), kind, backend: `fake_${kind}`, scenario: fields.get('scenario')}});
    $('#connection-dialog').close(); await refresh(); render(); toast('Demo connection created.');
  } catch (error) { $('#form-error').textContent = error.message; }
  finally { button.disabled = false; }
});

function resetPoolPreview() {
  poolImportPreview = null;
  $('#pool-import-preview').hidden = true;
  $('#pool-import-preview').textContent = '';
  $('#pool-import-submit').textContent = 'Review import';
}

function setHostFormBusy(form, busy) {
  form.querySelectorAll('input, select, textarea, button').forEach(control => { control.disabled = busy; });
}

$('#host-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (isPublicDemo()) { location.hash = '#local'; return; }
  const form = event.currentTarget, fields = new FormData(form);
  const profile = {schema: 'spiceowl.host.v1', tools: []};
  for (const key of ['host_id', 'label', 'ssh_target', 'expected_host', 'expected_user']) profile[key] = fields.get(key).trim();
  const override = fields.get('ssh_hostname').trim();
  if (override) { profile.schema = 'spiceowl.host.v2'; profile.ssh_hostname = override; }
  for (const kind of ['spectre', 'virtuoso', 'ngspice']) {
    const executable = fields.get(kind).trim();
    if (executable) profile.tools.push({kind, executable});
  }
  setHostFormBusy(form, true);
  $('#host-form-error').textContent = '';
  try {
    await api('/api/hosts', {method: 'POST', body: profile});
    $('#host-dialog').close(); form.reset();
    placement = null; executionPlan = null;
    await refresh(); render(); toast('Host registered locally. Use Check connection to verify it.');
  } catch (error) {
    if ($('#host-dialog').open) $('#host-form-error').textContent = error.message;
    else toast(error.message + ' Refresh the host list to inspect saved registrations.');
  }
  finally { setHostFormBusy(form, false); }
});

$('#pool-import-form').addEventListener('submit', async event => {
  event.preventDefault();
  if (isPublicDemo()) { location.hash = '#local'; return; }
  const form = event.currentTarget, fields = new FormData(form);
  $('#pool-form-error').textContent = '';
  try {
    const names = fields.get('names').trim().split(/[\s,]+/).filter(Boolean);
    if (!names.length || names.length > 32 || new Set(names).size !== names.length) throw new Error('Enter 1–32 distinct target hostnames.');
    const label = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$/;
    if (names.some(name => name.length > 253 || name.split('.').some(part => !label.test(part)))) throw new Error('Use explicit DNS hostnames: no wildcards, commands, user@host values or URLs.');
    const request = {template_id: fields.get('template_id'), names};
    if (!state.hosts.some(host => host.host_id === request.template_id)) throw new Error('Select an existing registered host as a route template.');
    if (poolImportPreview !== JSON.stringify(request)) {
      poolImportPreview = JSON.stringify(request);
      const template = state.hosts.find(host => host.host_id === request.template_id);
      $('#pool-import-preview').innerHTML = `<strong>Review ${names.length} target hostname(s)</strong><p>Route template: ${escape(template.label)} · ${escape(template.host_id)}</p><ul>${names.map(name => `<li>${escape(name)}</li>`).join('')}</ul><p>Matching existing registrations are reused. Every target needs an independent connection check.</p>`;
      $('#pool-import-preview').hidden = false;
      $('#pool-import-submit').textContent = 'Register listed hosts';
      return;
    }
    setHostFormBusy(form, true);
    await api('/api/hosts/import-pool', {method: 'POST', body: request});
    $('#pool-dialog').close(); form.reset(); resetPoolPreview();
    placement = null; executionPlan = null;
    await refresh(); render(); toast('Pool registered locally. Use Check selected hosts to verify the hosts and resources.');
  } catch (error) {
    if ($('#pool-dialog').open) $('#pool-form-error').textContent = error.message;
    else toast(error.message + ' Refresh the host list to inspect saved registrations.');
  }
  finally { setHostFormBusy(form, false); }
});

document.addEventListener('input', event => {
  const codexFields = {'codex-profile': 'profile', 'codex-model': 'model', 'codex-message': 'draft'};
  if (codexFields[event.target.id]) {
    codexPanelState[codexFields[event.target.id]] = event.target.value;
    if (event.target.id === 'codex-message') {
    if ($('#codex-send')) {
      $('#codex-send').disabled = location.hash === '#direct'
        ? (codexPanelState.busy || !event.target.value.trim())
        : (!codexCanSend() || !event.target.value.trim());
    }
  }
  }
  const liveFields = {'live-configuration': 'configuration', 'live-source-commit': 'source_commit', 'live-run-id': 'run_id'};
  if (liveFields[event.target.id]) {
    liveDraft[liveFields[event.target.id]] = event.target.value;
    const collect=document.querySelector('[data-action="live-collect"]');
    if(collect){try{collect.disabled=live.busy||!live.runtime?.capabilities?.direct_collect||!!livePending('collect')||!liveCollectReady();}catch{collect.disabled=true;}}
  }
  const directInputs = {
    'direct-run-key': 'run_key', 'direct-cpus': 'cpus', 'direct-memory': 'memory_gib',
    'direct-wall': 'wall_seconds', 'direct-queue': 'queue', 'direct-project': 'project',
    'direct-job-group': 'job_group', 'direct-partition': 'partition', 'direct-account': 'account',
    'direct-qos': 'qos', 'direct-python': 'remote_python', 'direct-root': 'remote_root',
    'direct-includes': 'include_dirs', 'direct-env-modules': 'env_modules', 'direct-env-scripts': 'env_scripts',
    'direct-netlist': 'netlist_text', 'direct-lookup-key': 'lookup_key',
    'direct-rec-attempts': 'rec_max_attempts', 'direct-rec-maxmem': 'rec_max_memory_gib',
    'direct-rec-backoff': 'rec_license_backoff', 'direct-rec-elapsed': 'rec_max_elapsed_min',
  };
  if (directInputs[event.target.id]) directDraft[directInputs[event.target.id]] = event.target.value;
  if (event.target.id === 'direct-rec-query') directState.recoveryQuery = event.target.value;
  if (event.target.id === 'wf-xmin') directState.wfWindow.xMin = event.target.value;
  if (event.target.id === 'wf-xmax') directState.wfWindow.xMax = event.target.value;
  if (event.target.id === 'wf-maxpts') directState.wfMaxPoints = Number(event.target.value) || 1200;
  if (event.target.id === 'wf-period') directState.wfPeriod = event.target.value;
  if (event.target.id === 'wf-jump-cycle') directState.wfJumpCycle = event.target.value;
  const batchInputs = {
    'batch-id': 'batch_id', 'batch-corners': 'corners', 'batch-voltages': 'voltages',
    'batch-temps': 'temps', 'batch-mc-samples': 'mc_samples', 'batch-mc-seed': 'mc_base_seed',
    'batch-max-conc': 'max_concurrency', 'batch-spec-name': 'spec_name',
    'batch-spec-signal': 'spec_signal', 'batch-spec-min': 'spec_min', 'batch-spec-max': 'spec_max',
  };
  if (batchInputs[event.target.id]) batchDraft[batchInputs[event.target.id]] = event.target.value;
  const wizInputs = {
    'wiz-ssh-target': 'ssh_target', 'wiz-host-id': 'host_id', 'wiz-expected-host': 'expected_host',
    'wiz-expected-user': 'expected_user', 'wiz-sim-exe': 'simulator_executable',
    'wiz-queue': 'queue', 'wiz-partition': 'partition', 'wiz-remote-root': 'remote_root',
    'wiz-custom-netlist': 'custom_netlist',
  };
  if (wizInputs[event.target.id]) wizardDraft[wizInputs[event.target.id]] = event.target.value;
  if (event.target.id === 'diagnostic-question') draftQuestion = event.target.value;
  if (event.target.closest('#pool-import-form')) resetPoolPreview();
});
document.addEventListener('change', event => {
  if (event.target.id === 'codex-session') {
    codexPanelState.selectedThread = event.target.value;
    renderCodexActivity();
  }
  if (event.target.id === 'mcp-open-ui-toggle') {
    codexPanelState.mcpOpenUiInAgent = event.target.checked;
    render();
    return;
  }
  if (event.target.id === 'home-agent-backend' || event.target.id === 'sim-agent-backend' || event.target.id === 'codex-backend') {
    codexPanelState.selectedBackend = event.target.value;
    codexPanelState.model = '';
    codexPanelState.defaultModel = '';
    codexPanelState.models = [];
    codexPanelState.modelsLoaded = false;
    render();
    return;
  }
  if (event.target.id === 'sim-agent-backend-switch') {
    void switchAgentBackend(event.target.value);
    return;
  }
  if (event.target.id === 'sim-ai-model') {
    codexPanelState.model = event.target.value;
  }
  if (event.target.id === 'sim-ai-effort') {
    codexPanelState.reasoningEffort = event.target.value;
  }
  if (event.target.id === 'codex-rec-confirm') {
    codexPanelState.recoveryConfirmed = event.target.checked;
    if (!location.hash || location.hash === '#hosts' || location.hash === '#quickstart') render();
    else renderCodexActivity();
  }
  if (event.target.matches('[data-host-select]')) {
    if (!poolScanning) {
      selectedHostIds ??= new Set();
      if (event.target.checked) selectedHostIds.add(event.target.dataset.hostSelect);
      else selectedHostIds.delete(event.target.dataset.hostSelect);
      invalidateHostPlans();
    }
    updateHostSelectionUI();
  }
  if (event.target.id === 'direct-backend') { directDraft.backend = event.target.value; render(); }
  if (event.target.id === 'direct-simulator') directDraft.simulator = event.target.value;
  if (event.target.id === 'direct-target-mode') { directDraft.target_mode = event.target.value; render(); }
  if (event.target.id === 'direct-host-id') directDraft.host_id = event.target.value;
  if (event.target.id === 'direct-format') directDraft.output_format = event.target.value;
  if (event.target.id === 'direct-exclusive') directDraft.exclusive = event.target.checked;
  if (event.target.id === 'direct-recheck') directDraft.recheck_resources = event.target.checked;
  if (event.target.id === 'direct-allow-collect') directDraft.allow_collect = event.target.checked;
  if (event.target.id === 'direct-rec-enabled') { directDraft.rec_enabled = event.target.checked; render(); }
  if (event.target.id === 'direct-rec-lic') directDraft.rec_retry_license = event.target.checked;
  if (event.target.id === 'direct-rec-oom') directDraft.rec_retry_oom = event.target.checked;
  if (event.target.id === 'direct-rec-relocate') directDraft.rec_allow_relocate = event.target.checked;
  if (event.target.id === 'direct-rec-outcome') {
    directState.recoveryHistoryOpen = true;
    directState.recoveryOutcome = event.target.value;
    refreshDirect();
  }
  if (event.target.id === 'watch-script-test-scenario') {
    const val = String(event.target.value || '');
    if (val.startsWith('run:')) {
      watchScriptState.testRunId = val.slice(4);
    } else {
      watchScriptState.testRunId = '';
      watchScriptState.testScenario = val || 'queue_timeout';
    }
  }
  if (event.target.id === 'wf-dataset') {
    directState.wfDataset = event.target.value;
    syncWaveformSelection(true);
    render();
  }
  if (event.target.matches('[data-wf-signal]')) {
    const name = event.target.dataset.wfSignal;
    if (event.target.checked) {
      if (!directState.wfSignals.includes(name)) directState.wfSignals = [...directState.wfSignals, name];
    } else {
      directState.wfSignals = directState.wfSignals.filter(s => s !== name);
    }
    syncWaveformSelection(false);
    render();
  }
  if (event.target.id === 'wf-clock') { directState.wfClock = event.target.value; render(); }
  if (event.target.id === 'wf-worst-metric') directState.wfWorstMetric = event.target.value;
  if (event.target.id === 'wf-worst-signal') directState.wfWorstSignal = event.target.value;
  if (event.target.id === 'batch-kind') { batchDraft.kind = event.target.value; render(); }
  if (event.target.id === 'batch-metric-select') { directState.batchMetric = event.target.value; render(); }
  if (event.target.id === 'wiz-alias-pick') {
    const picked = (wizardState.status?.ssh_aliases || []).find(a => a.alias === event.target.value);
    if (picked) { applySshAliasToDraft(picked); render(); }
  }
  if (event.target.id === 'wiz-simulator') {
    wizardDraft.simulator = event.target.value;
    wizardDraft.template_id = event.target.value === 'ngspice' ? 'ngspice_rc_smoke' : 'spectre_rc_smoke';
    render();
  }
  if (event.target.id === 'wiz-target-host') wizardDraft.selected_host_id = event.target.value;
  if (event.target.id === 'wiz-backend') { wizardDraft.backend = event.target.value; render(); }
  if (event.target.id === 'wiz-template') { wizardDraft.template_id = event.target.value; render(); }
  if (event.target.id === 'direct-netlist-file' && event.target.files?.[0]) {
    const reader = new FileReader();
    reader.onload = () => {
      directDraft.netlist_text = String(reader.result || '');
      const box = $('#direct-netlist');
      if (box) box.value = directDraft.netlist_text;
      toast(`已读取网表文件：${event.target.files[0].name}`);
    };
    reader.readAsText(event.target.files[0]);
  }
  if (event.target.id === 'diagnostic-connection') selectedConnection = event.target.value;
  if (event.target.id === 'session-picker') { selectedSession = event.target.value; sessionView = null; routeEpoch++; pollSession(); }
  if (event.target.closest('#pool-import-form')) resetPoolPreview();
});

function placementRequirements() {
  requestedCpus = Number($('#pool-cpus').value);
  requestedMemory = Number($('#pool-memory').value);
  requestedSimulator = $('#pool-simulator').value;
  if (!Number.isInteger(requestedCpus) || requestedCpus < 1 || !Number.isFinite(requestedMemory) || requestedMemory <= 0) throw new Error('Enter positive CPU and memory requirements.');
  return {cpu_count: requestedCpus, memory_bytes: Math.ceil(requestedMemory * 2**30), simulator: requestedSimulator};
}

document.addEventListener('click', async event => {
  const button = event.target.closest('button[data-action]');
  const action = button?.dataset.action;
  if (!action?.startsWith('codex-') || !isStandaloneAgent()) return;
  if (action === 'codex-refresh') { await refreshCodexStatus(); return; }
  if (action === 'codex-details') {
    try {
      const approval = await api(`/api/codex/approval?approval_id=${encodeURIComponent(button.dataset.id)}`);
      if (approval.approval_id !== button.dataset.id) throw new Error('The action details returned a different approval identity.');
      codexPanelState.approvals.set(approval.approval_id, approval);
    } catch (error) { codexPanelState.error = error.message; }
    renderCodexActivity(); return;
  }
  if (action === 'codex-inspect-recovery') {
    try {
      codexPanelState.recoverySnapshot = await api('/api/codex/recovery');
      codexPanelState.recoveryConfirmed = false;
    } catch (error) { codexPanelState.error = error.message; toast(error.message); }
    if (!location.hash || location.hash === '#hosts' || location.hash === '#quickstart') render();
    else renderCodexActivity();
    return;
  }
  if (action === 'codex-run-eval') {
    if (codexPanelState.evalBusy) return;
    codexPanelState.evalBusy = true; codexPanelState.error = null; renderCodexActivity();
    try {
      codexPanelState.evalReport = await api('/api/agent/eval', {method: 'POST', body: {baseline: 'compare', repeats: 1}});
      toast('已完成 10 项 Agent 闭环安全评测。');
    } catch (error) { codexPanelState.error = error.message; toast(error.message); }
    finally { codexPanelState.evalBusy = false; renderCodexActivity(); }
    return;
  }
  if (action === 'codex-interrupt') {
    if (codexPanelState.interrupting) return;
    codexPanelState.interrupting = true;
    codexPanelState.error = null;
    renderCodexActivity();
    try {
      await api('/api/codex/interrupt', {method: 'POST', body: {}});
      const tId = codexPanelState.status?.thread_id || codexPanelState.selectedThread;
      for (const row of codexPanelState.approvals.values()) {
        if ((!tId || row.thread_id === tId) && ['pending', 'resolving'].includes(row.status || 'pending')) {
          Object.assign(row, {status: 'resolved', decision: 'interrupted', can_approve: false, can_deny: false});
        }
      }
      if (codexPanelState.pending) {
        try { sessionStorage.removeItem(CODEX_PENDING_KEY); } catch { /* ignore */ }
        codexPanelState.pending = null;
      }
      await refreshCodexStatus();
      toast('已停止当前 AI 回合（未取消任何已启动的仿真）。');
    } catch (error) {
      codexPanelState.error = error.message;
      toast(error.message);
      await refreshCodexStatus();
    } finally {
      codexPanelState.interrupting = false;
      renderCodexActivity();
    }
    return;
  }
  if (action === 'codex-cancel-full-access') {
    codexPanelState.permissionConfirmPending = false;
    renderCodexActivity();
    return;
  }
  if (action === 'codex-set-permission') {
    if (isPublicDemo()) return;
    const targetMode = button.dataset.mode;
    if (!['safe', 'supervised', 'full_access'].includes(targetMode)) return;
    if (codexPanelState.busy || button.disabled || codexActiveTurn() || codexPanelState.status?.recovery_required) return;
    if (targetMode === codexPermissionMode()) {
      if (codexPanelState.permissionConfirmPending) {
        codexPanelState.permissionConfirmPending = false;
        renderCodexActivity();
      }
      return;
    }
    if (targetMode === 'full_access') {
      codexPanelState.permissionConfirmPending = true;
      renderCodexActivity();
      return;
    }
  }
  if (action === 'codex-confirm-full-access') {
    if (isPublicDemo() || codexPanelState.busy || button.disabled || codexActiveTurn() || codexPanelState.status?.recovery_required) return;
  }
  if (codexPanelState.busy || button.disabled) return;
  codexPanelState.busy = true;
  codexPanelState.error = null;
  let approval = null;
  try {
    if (action === 'codex-set-permission' || action === 'codex-confirm-full-access') {
      if (isPublicDemo() || codexActiveTurn() || codexPanelState.status?.recovery_required) return;
      const mode = action === 'codex-confirm-full-access' ? 'full_access' : button.dataset.mode;
      if (!['safe', 'supervised', 'full_access'].includes(mode)) return;
      renderCodexActivity();
      const res = await api('/api/codex/permission', {
        method: 'POST',
        body: {
          permission_mode: mode,
          ...(mode === 'full_access' ? {confirmed_full_access: true} : {}),
        },
      });
      setCodexStatus(res);
      codexPanelState.permissionConfirmPending = false;
      if (res.connected && !res.thread_id && location.hash === '#direct') {
        const th = await api('/api/codex/thread', {method: 'POST'});
        if (th?.thread_id) {
          codexThread(th.thread_id);
          codexPanelState.selectedThread = th.thread_id;
        }
      }
      const effectiveMode = codexPermissionMode();
      const modeToasts = {
        full_access: '🚀 已开启「满血全权」模式：Codex 现在拥有完整本机 Shell 与免弹窗仿真提交能力！',
        supervised: '⚡ 已切换至「满血受控」模式：开放本机 Shell/Python/Skill，高危操作人工审批。',
        safe: '🔒 已切换至「安全托管」模式。',
      };
      toast(modeToasts[effectiveMode] || modeToasts.safe);
    } else if (action === 'codex-reconcile') {
      codexPanelState.permissionConfirmPending = false;
      const resolution = (button.dataset.reconnect === '1' || location.hash === '#direct')
        ? 'abort_and_reset_thread'
        : 'acknowledge_and_archive';
      const recRes = await api('/api/codex/recover', {method: 'POST', body: {
        resolution,
        note: 'Reconciled interrupted turn from local console.',
        confirmed_side_effects_checked: !!codexPanelState.recoveryConfirmed,
      }});
      if (codexPanelState.pending) {
        const pItem = codexThread(codexPanelState.pending.thread_id)?.items
          .find(row => row.requestKey === codexPanelState.pending.request_key);
        if (pItem && pItem.status === 'unconfirmed') pItem.status = 'interrupted';
      }
      codexPanelState.pending = null;
      try { sessionStorage.removeItem(CODEX_PENDING_KEY); } catch { /* ignore */ }
      codexPanelState.turnStartedAt = null;
      codexPanelState.lastTurnStatus = null;
      codexPanelState.recoverySnapshot = null;
      codexPanelState.recoveryConfirmed = false;
      codexPanelState.recoveryAutoLoadedKey = null;
      for (const row of codexPanelState.approvals.values()) {
        if (['pending', 'resolving', 'unknown'].includes(row.status || 'pending')) {
          Object.assign(row, {status: 'resolved', decision: 'interrupted_reconciled', can_approve: false, can_deny: false});
        }
      }
      if (button.dataset.reconnect === '1') {
        const alreadyConnected = Boolean(recRes?.status?.connected);
        if (!alreadyConnected) {
          await api('/api/codex/connect', {method: 'POST', body: {}});
        }
        if (location.hash === '#direct') {
          const th = await api('/api/codex/thread', {method: 'POST'});
          codexPanelState.selectedThread = th.thread_id || null;
        }
        toast('🟢 已归档中断记录并切换到全新 Codex 会话，可直接继续对话！');
      } else {
        toast('中断回合已归档（未重放任何操作）并解除锁定。');
      }
    } else if (action === 'codex-thread') {
      const status = codexPanelState.status;
      if (!status?.connected || status.recovery_required || codexActiveTurn() || codexPanelState.pending) return;
      renderCodexActivity();
      const receipt = await api('/api/codex/thread', {method: 'POST'});
      codexPanelState.selectedThread = receipt.thread_id || null;
    } else if (action === 'codex-disconnect') {
      closeCodexEvents();
      codexPanelState.settingsOpen = false;
      codexPanelState.permissionConfirmPending = false;
      codexPanelState.modelsLoaded = false;
      codexPanelState.authAccount = null;
      renderCodexActivity();
      await api('/api/codex/disconnect', {method: 'POST'});
    } else if (['codex-approve', 'codex-deny'].includes(action)) {
      approval = codexPanelState.approvals.get(button.dataset.id);
      const status = codexPanelState.status;
      const allowed = action === 'codex-approve' ? approval?.can_approve : approval?.can_deny;
      if (!allowed || approval.status !== 'pending' || !status?.connected || status.recovery_required
          || status.state !== 'awaiting_approval' || codexPanelState.streamState !== 'connected'
          || approval.thread_id !== status.thread_id || approval.thread_id !== codexPanelState.selectedThread
          || !status.turn_id || approval.turn_id !== status.turn_id) return;
      if (action === 'codex-approve' && (approval.preview_only === true
          || JSON.stringify(approval.params ?? null, null, 2).length > 65536)) return;
      const decision = action === 'codex-approve' ? 'approve' : 'deny';
      approval.status = 'resolving';
      renderCodexActivity();
      await api('/api/codex/approval', {method: 'POST', body: {approval_id: approval.approval_id, decision}});
      Object.assign(approval, {status: 'resolved', decision, can_approve: false, can_deny: false});
      renderCodexActivity();
    }
    await refreshCodexStatus();
  } catch (error) {
    await refreshCodexStatus();
    codexPanelState.error = error.message;
    toast(error.message);
    if (approval) Object.assign(approval, {status: 'unknown', can_approve: false, can_deny: false});
  } finally {
    codexPanelState.busy = false;
    if (!location.hash || location.hash === '#hosts' || location.hash === '#quickstart') render();
    else renderCodexActivity();
  }
});

document.addEventListener('submit', async event => {
  const id = event.target.id;
  if (!['placement-form', 'execution-plan-form'].includes(id)) return;
  event.preventDefault();
  if (isPublicDemo()) { location.hash = '#local'; return; }
  if (planningBusy) return;
  const button = event.target.querySelector('[type=submit]');
  button.disabled = true;
  try {
    if (id === 'placement-form') {
      const host_ids = selectedPoolIds(), revision = hostSelectionRevision;
      planningBusy = true; updateHostSelectionUI();
      const result = await api('/api/placement/recommend', {method: 'POST', body: {...placementRequirements(), host_ids}});
      if (revision !== hostSelectionRevision) throw new Error('The host selection changed during evaluation. Evaluate the selected hosts again.');
      placement = result;
      executionPlan = null; render();
    } else if (id === 'execution-plan-form') {
      const form = new FormData(event.target), kind = form.get('kind'), reference = form.get('reference');
      plannedKind = kind; plannedReference = reference; plannedHost = form.get('host');
      const origin = kind === 'standalone' ? {kind, simulator: requestedSimulator, input_ref: reference} : {kind, simulator: 'spectre', host_id: form.get('host'), native_run_ref: reference};
      const requirements = placementRequirements();
      if (kind === 'standalone') origin.simulator = requirements.simulator;
      const host_ids = selectedPoolIds(), revision = hostSelectionRevision;
      planningBusy = true; updateHostSelectionUI();
      const result = await api('/api/execution/plan', {method: 'POST', body: {origin, requirements, host_ids}});
      if (revision !== hostSelectionRevision) throw new Error('The host selection changed during planning. Prepare a plan for the selected hosts again.');
      executionPlan = result;
      render();
    }
  } catch (error) {
    toast(error.message);
  } finally { if (button.isConnected) button.disabled = false; planningBusy = false; updateHostSelectionUI(); }
});

document.addEventListener('submit', async event => {
  if (event.target.id === 'sim-agent-form') {
    event.preventDefault();
    await sendPromptToSimAgent(codexPanelState.draft);
    return;
  }
  if (!['codex-connect-form', 'codex-message-form'].includes(event.target.id)) return;
  event.preventDefault();
  if (!isStandaloneAgent() || codexPanelState.busy) return;
  const connecting = event.target.id === 'codex-connect-form';
  if (connecting && (codexPanelState.status?.connected || codexPanelState.status?.recovery_required)) return;
  if (!connecting && (!codexCanSend() || !codexPanelState.draft.trim())) return;
  codexPanelState.busy = true;
  codexPanelState.error = null;
  renderCodexActivity();
  try {
    if (connecting) {
      await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload({includeModel: true, includeProfile: true})});
      await refreshCodexStatus();
      void loadCodexCatalogAndAuth({force: true});
    } else {
      const request = {thread_id: codexPanelState.status.thread_id, text: codexPanelState.draft.trim(),
        request_key: `codex-${crypto.randomUUID()}`};
      // Persist before dispatch. No startup, reconnect or refresh path posts it.
      sessionStorage.setItem(CODEX_PENDING_KEY, JSON.stringify(request));
      codexPanelState.pending = request;
      codexItem(codexThread(request.thread_id), 'request:' + request.request_key, 'user',
        {text: request.text, status: 'unconfirmed', requestKey: request.request_key});
      codexPanelState.draft = '';
      $('#codex-message').value = '';
      renderCodexActivity();
      const receipt = await api('/api/codex/message', {method: 'POST', body: request});
      if (receipt.request_key === request.request_key && !receipt.recovery_required) confirmCodexPending(receipt.request_key, receipt.turn_id);
      await refreshCodexStatus();
    }
  } catch (error) {
    const rejected = ['codex_rpc_rejected', 'codex_turn_busy', 'codex_thread_mismatch',
      'codex_journal_full', 'codex_not_connected', 'codex_embedded_mode', 'codex_bridge_closed', 'codex_recovery_required'];
    codexPanelState.turnStartedAt = null;
    codexPanelState.lastTurnStatus = 'failed';
    if (!connecting && (rejected.includes(error.code) || error.code === 'codex_protocol') && codexPanelState.pending) {
      const pending = codexPanelState.pending;
      try {
        sessionStorage.removeItem(CODEX_PENDING_KEY);
        codexPanelState.pending = null;
        if (rejected.includes(error.code)) codexPanelState.draft = pending.text;
        const item = codexThread(pending.thread_id)?.items.find(row => row.requestKey === pending.request_key);
        if (item) item.status = rejected.includes(error.code) ? 'rejected' : 'failed';
      } catch { /* Preserve an unreadable request record without replay. */ }
    }
    await refreshCodexStatus().catch(() => {});
    codexPanelState.error = formatCodexErrorMessage(error);
  } finally { codexPanelState.busy = false; renderCodexActivity(); }
});

document.addEventListener('submit', async event => {
  if (event.target.id === 'wizard-host-form') {
    event.preventDefault();
    if (!isPublicDemo()) await submitWizardHost(false);
    return;
  }
  if (event.target.id === 'wizard-first-sim-form') {
    event.preventDefault();
    if (isPublicDemo() || wizardState.busy) return;
    const hostId = wizardDraft.selected_host_id || (wizardState.status?.workspace?.hosts?.[0]?.host_id) || '';
    if (!hostId) { toast('请先在第 2 步登记至少一台 EDA 服务器。'); return; }
    wizardState.busy = true; wizardState.error = null; render();
    try {
      const payload = {
        host_id: hostId,
        simulator: wizardDraft.template_id === 'ngspice_rc_smoke' ? 'ngspice' : wizardDraft.simulator || 'spectre',
        backend: wizardDraft.backend || 'ssh_direct',
        remote_python: wizardDraft.remote_python.trim() || '/usr/bin/python3',
        remote_root: wizardDraft.remote_root.trim() || '.spiceowl-runs',
      };
      if (wizardDraft.template_id === 'custom') payload.netlist_text = wizardDraft.custom_netlist;
      else payload.template_id = wizardDraft.template_id;
      if (payload.backend === 'lsf') payload.queue = wizardDraft.queue.trim();
      if (payload.backend === 'slurm') payload.partition = wizardDraft.partition.trim();
      wizardState.firstSim = await api('/api/wizard/first-sim', {method: 'POST', body: payload});
      directState.selectedId = wizardState.firstSim.run.run_id;
      toast(`首个仿真计划 ${wizardState.firstSim.run.run_id} 已冻结！现在点击第 4 步「① 上传输入」即可开始运行。`);
    } catch (error) { wizardState.error = error.message; toast(error.message); }
    finally { wizardState.busy = false; await refreshWizard(); }
    return;
  }
  if (event.target.id !== 'direct-batch-form') return;
  event.preventDefault();
  if (isPublicDemo() || directState.batchBusy) return;
  const managed = simSourceState.origin==='circuitgit' && simSourceState.workspaceRef;
  if (managed && directDraft.netlist_text!==simSourceState.workingText) {
    toast('请先将网表修改应用到工作树再启动批量仿真。');
    return;
  }
  const tpl = directDraft.netlist_text.trim();
  if (!tpl) { toast('请先在上方「1. 冻结并准备实验」中填入或导入网表模板。'); return; }
  directState.batchBusy = true; directState.batchError = null; render();
  try {
    const parseNums = s => String(s || '').split(/[,\s]+/).map(x => x.trim()).filter(Boolean).map(Number);
    const parseStrs = s => String(s || '').split(/[,\s]+/).map(x => x.trim()).filter(Boolean);
    const payload = {
      batch_id: batchDraft.batch_id.trim(),
      kind: batchDraft.kind,
      ...(managed ? {workspace_ref:simSourceState.workspaceRef}
                  : {netlist_template:tpl,support_files:{...simSourceState.supportFiles}}),
      process_corners: parseStrs(batchDraft.corners),
      voltages: parseNums(batchDraft.voltages),
      temperatures: parseNums(batchDraft.temps),
      max_concurrency: Number(batchDraft.max_concurrency) || 4,
      backend: directDraft.backend,
      simulator: directDraft.simulator,
      output_format: directDraft.output_format,
      cpus: Number(directDraft.cpus) || 1,
      memory_gib: Number(directDraft.memory_gib) || 4,
      wall_seconds: Number(directDraft.wall_seconds) || 3600,
      remote_python: directDraft.remote_python.trim() || '/usr/bin/python3',
      remote_root: directDraft.remote_root.trim() || '.spiceowl-runs',
    };
    if (batchDraft.kind !== 'pvt') {
      payload.mc_samples = Number(batchDraft.mc_samples) || 10;
      payload.mc_base_seed = Number(batchDraft.mc_base_seed) || 1001;
      payload.mc_variation = batchDraft.mc_variation || 'mismatch';
    }
    if (batchDraft.spec_name.trim()) {
      const sp = {
        name: batchDraft.spec_name.trim(),
        signal: batchDraft.spec_signal.trim() || null,
        metric: batchDraft.spec_metric || 'max',
        unit: batchDraft.spec_unit || '',
      };
      if (batchDraft.spec_min !== '') sp.min = Number(batchDraft.spec_min);
      if (batchDraft.spec_max !== '') sp.max = Number(batchDraft.spec_max);
      payload.specs = [sp];
    }
    if (directDraft.target_mode === 'pool') payload.host_ids = state.hosts.slice(0, 32).map(h => h.host_id);
    else payload.host_id = directDraft.host_id;
    const res = await api('/api/direct/batches/prepare', {method: 'POST', body: payload});
    directState.selectedBatchId = res.batch.batch_id;
    batchDraft.batch_id = '';
    toast(`批量计划 ${res.batch.batch_id}（共 ${res.summary.counts.total} 个任务）已冻结在本地。`);
  } catch (error) {
    directState.batchError = error.message;
    toast(error.message);
  } finally {
    directState.batchBusy = false;
    await refreshDirect();
  }
});

document.addEventListener('submit', async event => {
  if (event.target.id !== 'direct-prepare-form') return;
  event.preventDefault();
  if (isPublicDemo() || directState.busy) return;
  directState.busy = true; directState.error = null; render();
  try {
    const payload = buildDirectPreparePayload();
    const res = await api('/api/direct/prepare', {method: 'POST', body: payload});
    directState.selectedId = res.run.run_id;
    directDraft.run_key = '';
    toast(`计划 ${res.run.run_id} 已冻结在本地，可以执行上传与启动。`);
  } catch (error) {
    directState.error = error.message;
    toast(error.message);
  } finally {
    directState.busy = false;
    await refreshDirect();
  }
});

// Library Manager dialog interactions (reused CircuitGit SSH & local folder import flow)
document.addEventListener('click', async event => {
  const btn = event.target.closest('[data-action^="lib-mgr-"]');
  if (!btn) return;
  const action = btn.dataset.action.slice(8);
  if (action === 'open') {
    openLibraryManager(btn.dataset.tab || null);
    return;
  }
  if (action === 'close') {
    $('#library-manager-dialog')?.close();
    return;
  }
  if (action === 'tab') {
    const nextTab = btn.dataset.tab === 'local' ? 'local' : 'ssh';
    libMgrState.tab = nextTab;
    renderLibraryManagerDialog();
    if (nextTab === 'ssh' && !isPublicDemo() && libMgrState.hostId && !libMgrState.cwd && !libMgrState.busy) {
      await browseLibrarySsh(libMgrState.path || '~');
    }
    return;
  }
  if (action === 'browse') {
    await browseLibrarySsh(libMgrState.path || '~');
    return;
  }
  if (action === 'cd') {
    const targetPath = btn.dataset.path;
    if (targetPath) await browseLibrarySsh(targetPath);
    return;
  }
  if (action === 'select') {
    libMgrState.selectedPath = btn.dataset.path || '';
    renderLibraryManagerDialog();
    return;
  }
  if (action === 'import-one') {
    const targetPath = btn.dataset.path || '';
    if (targetPath) await importLibrarySsh(targetPath);
    return;
  }
  if (action === 'import-selected') {
    if (libMgrState.selectedPath) await importLibrarySsh(libMgrState.selectedPath);
    return;
  }
  if (action === 'export-schematic') {
    await exportLibrarySchematic(btn.dataset.path || libMgrState.virtuosoContext?.schematic_dir || '');
    return;
  }
  if (action === 'local-commit') {
    commitLibraryLocalBundle();
    return;
  }
  if (action === 'local-clear') {
    libMgrState.localBundle = null;
    libMgrState.localSelectedEntry = '';
    libMgrState.localError = '';
    renderLibraryManagerDialog();
    return;
  }
});

document.addEventListener('dblclick', async event => {
  const btn = event.target.closest('[data-action="lib-mgr-select"]');
  if (!btn || !btn.dataset.path) return;
  await importLibrarySsh(btn.dataset.path);
});

document.addEventListener('click', event => {
  const link = event.target.closest('a[data-open-direct-run]');
  if (link) {
    const rid = link.dataset.openDirectRun || '';
    if (rid) {
      directState.selectedId = rid;
      overviewState.selectedRunId = rid;
    }
    if (location.hash === '#overview') {
      event.preventDefault();
      void refreshDirect();
    }
    return;
  }
  const newSim = event.target.closest('a[data-action="overview-new-sim"]');
  if (newSim) {
    directState.activeTab = isPublicDemo() ? 'waveforms' : 'setup';
  }
});

document.addEventListener('change', event => {
  if (event.target.id === 'overview-filter-project') {
    overviewState.project = event.target.value;
    overviewState.testbench = '';
    render();
    return;
  }
  if (event.target.id === 'overview-filter-tb') {
    overviewState.testbench = event.target.value;
    render();
    return;
  }
  if (event.target.id === 'overview-filter-status') {
    overviewState.status = event.target.value;
    render();
    return;
  }
  if (event.target.id === 'lib-mgr-host') {
    libMgrState.hostId = event.target.value;
    const h = (state.hosts || []).find(item => item.host_id === libMgrState.hostId);
    libMgrState.sshTarget = h?.ssh_target || libMgrState.hostId;
    libMgrState.path = '~';
    libMgrState.cwd = '';
    libMgrState.entries = [];
    libMgrState.cdsLibraries = [];
    void browseLibrarySsh('~');
  }
  if (event.target.id === 'lib-mgr-deps') {
    libMgrState.includeDeps = Boolean(event.target.checked);
  }
  if (event.target.id === 'lib-mgr-include-maestro') {
    libMgrState.includeMaestro = Boolean(event.target.checked);
  }
  if (event.target.id === 'lib-mgr-preserve-rnl') {
    libMgrState.preserveRnl = Boolean(event.target.checked);
  }
  if (event.target.id === 'lib-mgr-maestro-view') {
    libMgrState.selectedMaestroView = event.target.value;
    renderLibraryManagerDialog();
  }
  if (event.target.id === 'lib-mgr-local-entry') {
    libMgrState.localSelectedEntry = event.target.value;
  }
  if ((event.target.id === 'lib-mgr-local-file' || event.target.id === 'lib-mgr-local-folder') && event.target.files?.length) {
    void handleLibraryLocalFiles(event.target.files);
    event.target.value = '';
  }
});

document.addEventListener('input', event => {
  if (event.target.id === 'watch-script-editor') {
    watchScriptState.draftCode = event.target.value;
    watchScriptState.dirty = watchScriptState.draftCode !== (watchScriptState.script?.code ?? '');
    const dirtyBadge = $('#watch-script-dirty-badge');
    if (dirtyBadge) dirtyBadge.hidden = !watchScriptState.dirty;
    const lc = $('#watch-script-line-count');
    if (lc) {
      const n = watchScriptState.draftCode ? watchScriptState.draftCode.split(/\r?\n/).length : 0;
      lc.textContent = `共 ${n} 行`;
    }
    return;
  }
  if (event.target.id === 'watch-script-ai-input') {
    watchScriptState.aiPrompt = event.target.value;
    return;
  }
  if (event.target.id === 'watch-script-test-log') {
    watchScriptState.testLogExcerpt = event.target.value;
    return;
  }
  if (event.target.id === 'report-custom-prompt') {
    reportModalState.customPrompt = event.target.value;
    return;
  }
  if (event.target.id === 'overview-filter-query') {
    overviewState.query = event.target.value;
    render();
    const inp = $('#overview-filter-query');
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
    return;
  }
  if (event.target.id === 'lib-mgr-path') {
    libMgrState.path = event.target.value;
  }
  if (event.target.id === 'lib-mgr-filter') {
    libMgrState.filter = event.target.value;
    renderLibraryManagerDialog();
    const inp = $('#lib-mgr-filter');
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
  }
});

document.addEventListener('keydown', event => {
  if (event.target.id === 'watch-script-editor') {
    if (event.key === 'Tab' && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      const ta = event.target;
      const start = ta.selectionStart ?? 0;
      const end = ta.selectionEnd ?? start;
      const val = ta.value;
      ta.value = `${val.slice(0, start)}    ${val.slice(end)}`;
      ta.selectionStart = ta.selectionEnd = start + 4;
      watchScriptState.draftCode = ta.value;
      watchScriptState.dirty = watchScriptState.draftCode !== (watchScriptState.script?.code ?? '');
      const dirtyBadge = $('#watch-script-dirty-badge');
      if (dirtyBadge) dirtyBadge.hidden = !watchScriptState.dirty;
      const lc = $('#watch-script-line-count');
      if (lc) {
        const n = watchScriptState.draftCode ? watchScriptState.draftCode.split(/\r?\n/).length : 0;
        lc.textContent = `共 ${n} 行`;
      }
      return;
    }
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
      event.preventDefault();
      void saveWatchScript();
      return;
    }
  }
  if (event.key === 'Escape' && reportModalState.open) {
    event.preventDefault();
    closeReportModal();
    return;
  }
  if (event.target.id === 'lib-mgr-path' && event.key === 'Enter') {
    event.preventDefault();
    void browseLibrarySsh(libMgrState.path || '~');
  }
  if (
    event.target.id === 'codex-message'
    && location.hash === '#direct'
    && event.key === 'Enter'
    && !event.shiftKey
    && !event.isComposing
    && event.keyCode !== 229
  ) {
    event.preventDefault();
    const form = $('#sim-agent-form');
    if (form && !codexPanelState.busy && codexPanelState.draft.trim()) {
      void sendPromptToSimAgent(codexPanelState.draft);
    }
  }
});

document.addEventListener('dragover', event => {
  const dz = event.target.closest('#lib-mgr-dropzone');
  if (!dz) return;
  event.preventDefault();
  dz.classList.add('is-dragover');
});

document.addEventListener('dragleave', event => {
  const dz = event.target.closest('#lib-mgr-dropzone');
  if (dz) dz.classList.remove('is-dragover');
});

document.addEventListener('drop', event => {
  const dz = event.target.closest('#lib-mgr-dropzone');
  if (!dz) return;
  event.preventDefault();
  dz.classList.remove('is-dragover');
  if (event.dataTransfer?.files?.length) void handleLibraryLocalFiles(event.dataTransfer.files);
});

// Interactive HTML Simulation Report Viewer Modal interactions
document.addEventListener('click', event => {
  if (reportModalState.open && event.target?.classList?.contains('report-modal-backdrop')) {
    closeReportModal();
    return;
  }
  const btn = event.target.closest?.('button[data-action]');
  if (!btn) return;
  const action = btn.dataset.action;
  if (action === 'overview-open-run-report') {
    event.preventDefault();
    event.stopPropagation();
    const id = btn.dataset.id || '';
    if (!id) return;
    const run = (directState.runs || []).find(r => r.run_id === id) || (directState.detail?.run_id === id ? directState.detail : null);
    const org = run ? resolveRunOrganization(run) : {project: '', testbench: ''};
    void openReportModal({scope: 'run', runId: id, project: org.project || '', testbench: org.testbench || ''});
    return;
  }
  if (action === 'overview-open-scope-report') {
    event.preventDefault();
    event.stopPropagation();
    const scope = btn.dataset.scope === 'testbench' ? 'testbench' : 'project';
    const project = btn.dataset.project || '';
    const testbench = btn.dataset.testbench || '';
    if (!project) return;
    void openReportModal({scope, project, testbench});
    return;
  }
  if (action === 'report-close') {
    closeReportModal();
    return;
  }
  if (action === 'report-refresh') {
    void fetchReportModalData();
    return;
  }
  if (action === 'report-mode-select') {
    event.preventDefault();
    const nextMode = btn.dataset.mode === 'deep' ? 'deep' : 'fast';
    setReportMode(nextMode);
    renderReportViewerModal();
    return;
  }
  if (action === 'report-instant-draft') {
    event.preventDefault();
    void triggerReportInstantDraft();
    return;
  }
  if (action === 'report-generate') {
    event.preventDefault();
    void triggerReportModalGenerate();
    return;
  }
  if (action === 'report-download-html') {
    const htmlDoc = buildStandaloneReportHtml(reportModalState);
    if (!htmlDoc) { toast('当前暂无可下载的报告内容。'); return; }
    const blob = new Blob([htmlDoc], {type: 'text/html;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = reportDownloadFilename(reportModalState);
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
    toast(`⬇ 已导出离线 HTML 仿真报告：${a.download}`);
    return;
  }
  if (action === 'report-open-tab') {
    const htmlDoc = buildStandaloneReportHtml(reportModalState);
    if (!htmlDoc) { toast('当前暂无可打开的报告内容。'); return; }
    const blob = new Blob([htmlDoc], {type: 'text/html;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    window.open(url, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    return;
  }
});

document.addEventListener('click', async event => {
  const btn = event.target.closest?.('button[data-action^="watch-script-"]');
  if (!btn) return;
  const action = btn.dataset.action.slice(13);
  if (action === 'toggle') {
    await toggleWatchScriptEnabled();
    return;
  }
  if (action === 'save') {
    await saveWatchScript();
    return;
  }
  if (action === 'reset') {
    await resetWatchScriptToDefault();
    return;
  }
  if (action === 'refresh') {
    if (watchScriptState.dirty && typeof window.confirm === 'function'
        && !window.confirm('当前编辑器有未保存修改，强制刷新将覆盖本地草稿。继续刷新吗？')) {
      return;
    }
    await refreshWatchScript({force: true});
    toast('↻ 已重新加载最新 night_watch.py。');
    return;
  }
  if (action === 'test') {
    await runWatchScriptTest();
    return;
  }
  if (action === 'quick-prompt') {
    const prompt = btn.dataset.prompt || '';
    watchScriptState.aiPrompt = prompt;
    const inp = $('#watch-script-ai-input');
    if (inp) {
      inp.value = prompt;
      inp.focus();
      if (typeof inp.setSelectionRange === 'function') {
        inp.setSelectionRange(inp.value.length, inp.value.length);
      }
    }
    return;
  }
});

document.addEventListener('submit', event => {
  if (event.target.id === 'watch-script-ai-form') {
    event.preventDefault();
    void submitWatchScriptAiEdit();
    return;
  }
  if (event.target.id === 'report-agent-form') {
    event.preventDefault();
    void triggerReportModalGenerate();
  }
});

// Shared CircuitGit <-> SpiceOwl postMessage bridge (entry handoff + embed navigation)
window.addEventListener('message', event => {
  const origin = String(event.origin || '');
  if (!isTrustedCircuitGitOrigin(origin)) return;
  const data = event.data;
  if (!data || typeof data !== 'object') return;
  if (data.type === 'circuitgit.spiceowl.navigate') {
    simSourceState.parentOrigin = origin;
    if (data.tab === 'setup' || data.tab === 'recovery') directState.activeTab = data.tab;
    if (typeof data.run_id === 'string' && data.run_id) {
      overviewState.selectedRunId = data.run_id;
      directState.selectedId = data.run_id;
    }
    const targetHash = typeof data.hash === 'string' && /^#[a-z0-9/_-]+$/i.test(data.hash) ? data.hash : '';
    if (targetHash && location.hash !== targetHash) location.hash = targetHash;
    else render();
    if (data.open_report && typeof data.run_id === 'string' && data.run_id) {
      void openRunReportModal(data.run_id);
    }
    try { event.source?.postMessage({type: 'spiceowl.circuitgit.navigate.ack', ok: true, hash: location.hash}, origin); } catch { /* ignore */ }
    return;
  }
  if (data.type !== 'circuitgit.spiceowl.entry' && data.schema !== 'spiceowl.circuitgit-entry.v1') return;
  simSourceState.parentOrigin = origin;
  const payload = data.entry && typeof data.entry === 'object' ? data.entry : data;
  if (applyCircuitGitEntry(payload)) {
    directState.activeTab = 'setup';
    if (location.hash !== '#direct') location.hash = '#direct';
    else render();
    try { event.source?.postMessage({type: 'spiceowl.circuitgit.entry.ack', ok: true}, origin); } catch { /* ignore */ }
  }
});

document.addEventListener('click', event => {
  const toggleBtn = event.target.closest('button[data-action="toggle-sidebar"]');
  if (toggleBtn) {
    const collapsed = document.documentElement.dataset.sidebarCollapsed === '1';
    applySidebarCollapsed(!collapsed, {persist: true});
    return;
  }
  const btn = event.target.closest('button[data-action^="circuitgit-"]');
  if (!btn) return;
  const action = btn.dataset.action;
  if (action === 'circuitgit-close-embed') {
    notifyCircuitGitParent('spiceowl.circuitgit.close', {});
    return;
  }
  if (action === 'circuitgit-ask-agent') {
    const prompt = btn.dataset.prompt || '请结合当前 SpiceOwl 仿真上下文协助我。';
    notifyCircuitGitParent('spiceowl.circuitgit.ask_agent', {
      kind: 'simulation',
      prompt,
      run_id: directState.selectedId || overviewState.selectedRunId || null,
      host_id: directDraft.host_id || null,
      project_name: simSourceState.projectName || null,
      cell_name: simSourceState.cellName || null,
    });
    return;
  }
  if (action === 'circuitgit-open-waveforms') {
    const runId = btn.dataset.id || overviewState.selectedRunId || directState.selectedId || '';
    if (runId) notifyCircuitGitParent('spiceowl.circuitgit.open_waveforms', {run_id: runId});
    return;
  }
  if (action === 'circuitgit-send-rnl') {
    if (!directDraft.netlist_text) return;
    notifyCircuitGitParent('spiceowl.circuitgit.import_rnl', {
      fileName: simSourceState.fileName || `${simSourceState.cellName || 'schematic'}.scs`,
      text: directDraft.netlist_text,
      supportFiles: simSourceState.supportFiles || {},
      projectName: simSourceState.projectName || simSourceState.libraryName || '',
      cellName: simSourceState.cellName || '',
      sshTarget: simSourceState.sshTarget || '',
      remotePath: simSourceState.remotePath || '',
      maestroApplied: Boolean(simSourceState.maestroApplied),
      maestroConfig: simSourceState.maestroConfig || null,
      rnlApplied: Boolean(simSourceState.rnlApplied),
      rnlStats: simSourceState.rnlStats || null,
    });
    toast('已将当前电路与 RNL 几何发送至 ChipDock 原理图画布。');
  }
});

document.addEventListener('input', event => {
  if (event.target?.id === 'remote-connect-code') {
    const val = event.target.value || '';
    connectorState.connectCodeInput = val;
    if (val.includes('spwlink1_') || /^https?:\/\//i.test(val.trim())) {
      void applyConnectCodeInDialog(val);
    }
  }
});

document.addEventListener('change', event => {
  if (event.target?.id === 'remote-connect-code-file') {
    const file = event.target.files?.[0];
    if (!file) return;
    if (file.size > 16384) {
      connectorState.serverError = '文件过大，请选择服务器上的 server.token 或 server.code 文件。';
      renderConnectorDialog();
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const content = String(reader.result || '').trim();
      const parsed = parseConnectCodeClient(content);
      if (parsed) {
        void applyConnectCodeInDialog(parsed.code || content);
      } else {
        const firstLine = content.split(/\r?\n/).map(s => s.trim()).find(Boolean) || '';
        if (firstLine.startsWith('spw_')) {
          connectorState.serverTokenInput = firstLine;
          connectorState.remoteHasSavedToken = false;
          connectorState.parsedCodeNote = '✓ 已从文件导入登录口令（spw_...）';
          renderConnectorDialog();
        } else {
          connectorState.serverError = '未在文件中识别到 spwlink1_... 连接码或 spw_... 口令。';
          renderConnectorDialog();
        }
      }
    };
    reader.readAsText(file, 'utf-8');
  }
});

document.addEventListener('submit', async event => {
  if (event.target.id === 'server-login-form') {
    event.preventDefault();
    const tokenInput = $('#server-login-token')?.value || '';
    const remember = Boolean($('#server-login-remember')?.checked);
    await submitSameOriginServerLogin(tokenInput, remember);
    return;
  }
  if (event.target.id === 'remote-connect-form') {
    event.preventDefault();
    const isBridge = event.target.dataset.bridge === '1' && hasLocalTunnelBridge();
    const codeInput = $('#remote-connect-code')?.value || '';
    const tokenInput = $('#remote-server-token')?.value || '';
    const remember = Boolean($('#remote-server-remember')?.checked);
    if (isBridge) {
      const portInput = $('#remote-server-port')?.value || '';
      const hostInput = $('#remote-server-host')?.value || connectorState.remoteHostInput || '';
      const jumpInput = $('#remote-server-jump')?.value ?? connectorState.remoteJumpInput ?? '';
      const sshPassword = $('#remote-ssh-password')?.value || '';
      const deployKey = Boolean($('#remote-deploy-key')?.checked);
      connectorState.remotePortInput = String(portInput || '').trim();
      connectorState.remoteHostInput = String(hostInput || '');
      connectorState.remoteJumpInput = String(jumpInput || '');
      connectorState.serverTokenInput = String(tokenInput || '');
      await connectRemoteViaBridge({
        connectCode: codeInput,
        name: connectorState.remoteNameInput,
        sshTarget: hostInput,
        remotePort: portInput,
        token: tokenInput,
        jumpHost: jumpInput,
        sshPassword,
        deployKey,
        remember,
      });
      return;
    }
    const urlInput = $('#remote-server-url')?.value || '';
    let effectiveUrl = urlInput;
    let effectiveTok = tokenInput;
    const parsedCode = parseConnectCodeClient(codeInput) || parseConnectCodeClient(tokenInput);
    if (parsedCode) {
      if (!effectiveUrl.trim() && parsedCode.directUrl) effectiveUrl = parsedCode.directUrl;
      if (!effectiveTok.trim() && parsedCode.token) effectiveTok = parsedCode.token;
    }
    await connectRemoteServerFromDialog(effectiveUrl, effectiveTok, remember, parsedCode?.user || '');
    return;
  }
  if (event.target.id !== 'diagnose-form') return;
  event.preventDefault();
  if (submitting) return;
  submitting = true;
  const button = event.target.querySelector('[type=submit]'); button.disabled = true;
  let request;
  try {
    const run = currentRun();
    const input = {connection_id: selectedConnection, run_id: run.run_id, question: draftQuestion};
    const pending = pendingGet('spiceowl.pending-request');
    if (pending) {
      request = JSON.parse(pending);
      if (request.connection_id !== input.connection_id || request.run_id !== input.run_id || request.question !== input.question) throw new Error('A previous request has an unknown delivery outcome. Retry its original connection, run and question first.');
    } else {
      request = {...input, request_key: `request-${crypto.randomUUID()}`};
      pendingSet('spiceowl.pending-request', JSON.stringify(request));
    }
    const result = await api('/api/diagnose', {method: 'POST', body: request});
    pendingRemove('spiceowl.pending-request');
    selectedSession = result.session_id;
    await refresh();
    render();
  } catch (error) {
    if (error.definitive) pendingRemove('spiceowl.pending-request');
    toast(error.message);
  } finally { submitting = false; const current = $('#diagnose-form [type=submit]'); if (current) current.disabled = !selectedConnection; }
});

window.addEventListener('hashchange', async () => {
  selectedSession = null;
  if (isServerLoginPending()) { render(); return; }
  try { await refresh(); render(); } catch (error) { toast(error.message); }
});
setInterval(() => { if (!isServerLoginPending() && currentRun() && selectedSession && !document.hidden) pollSession(); }, 900);
// Only cached CircuitGit snapshots or local RuntimeMonitor state refresh; no SSH is implicit.
setInterval(() => {
  if (isServerLoginPending()) return;
  if (!isPublicDemo() && location.hash === '#live' && live.enabled && !live.busy && !live.loading && !document.hidden
      && !document.activeElement?.closest('.live-input-grid')) refreshLive();
  if (!isPublicDemo() && location.hash === '#direct' && !directState.busy && !directState.loading && !document.hidden
      && directState.monitor?.watches?.some(w => w?.watch_state === 'armed')
      && !document.activeElement?.closest('#direct-prepare-form')
      && !document.activeElement?.closest('#watch-script-editor, #watch-script-ai-form, .watch-studio-card')
      && !(directState.activeTab === 'recovery' && watchScriptState.dirty)) refreshDirect();
}, 3000);
// Update the age label locally; this does not request another remote sample.
setInterval(() => {
  if (isServerLoginPending() || isPublicDemo() || !state || location.hash !== '#hosts' || document.hidden) return;
  document.querySelectorAll('[data-resource-status]').forEach(cell => {
    const host = state.hosts.find(item => item.host_id === cell.dataset.resourceStatus);
    const status = resourceStatus(host?.last_resources), badge = cell.querySelector('.chip');
    if (badge) badge.outerHTML = chip(status.label, status.color);
  });
}, 10000);
(async () => {
try { await refresh(); render(); }
catch (error) { $('#main').innerHTML = `<div class="error-panel"><h2>${isPublicDemo() ? 'Could not open SpiceOwl Web.' : 'Could not open the local workspace.'}</h2><p>${escape(error.message)} ${isPublicDemo() ? 'Reload this page to try again.' : 'Refresh this page after the Connector is available.'}</p></div>`; }
})();
