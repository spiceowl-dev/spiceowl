'use strict';
/* SpiceOwl Web — Unified Remote/Local Library Manager and Direct Waveform viewer. */
// Unified Library Manager dialog (reuses CircuitGit's SSH browse/import & local folder importer)
function openLibraryManager(initialTab = null) {
  if (isCircuitGitManagedEntry()) return;
  const dialog = $('#library-manager-dialog');
  if (!dialog) return;
  const hostsList = state.hosts || [];
  if (initialTab === 'ssh' || initialTab === 'local') {
    libMgrState.tab = initialTab;
  } else if (!hostsList.length) {
    libMgrState.tab = 'local';
  }
  if (!libMgrState.hostId && hostsList.length) {
    libMgrState.hostId = directDraft.host_id || pickMostIdleHostId() || hostsList[0].host_id;
  }
  const activeHost = hostsList.find(h => h.host_id === libMgrState.hostId);
  if (activeHost) libMgrState.sshTarget = activeHost.ssh_target || activeHost.host_id;
  if (!dialog.open) dialog.showModal();
  renderLibraryManagerDialog();
  if (libMgrState.tab === 'ssh' && !isPublicDemo() && libMgrState.hostId && !libMgrState.cwd && !libMgrState.busy) {
    void browseLibrarySsh(libMgrState.path || '~');
  }
}

async function browseLibrarySsh(targetPath) {
  if (isPublicDemo() || libMgrState.busy) return;
  const hostId = libMgrState.hostId;
  const sshTarget = (libMgrState.sshTarget || '').trim();
  if (!hostId && !sshTarget) {
    libMgrState.error = '请先选择一台已连接的 SSH 服务器。';
    renderLibraryManagerDialog();
    return;
  }
  libMgrState.busy = true;
  libMgrState.busyMessage = '正在读取远端目录与 Virtuoso 视图…';
  libMgrState.error = '';
  libMgrState.selectedPath = '';
  renderLibraryManagerDialog();
  try {
    const nextPath = String(targetPath ?? libMgrState.path ?? '~').trim() || '~';
    const body = hostId ? {host_id: hostId, path: nextPath} : {ssh_target: sshTarget, path: nextPath};
    const res = await api('/api/library/ssh-browse', {method: 'POST', body});
    libMgrState.cwd = res.cwd || '';
    libMgrState.path = libMgrState.cwd || nextPath;
    libMgrState.parent = res.parent || null;
    libMgrState.entries = Array.isArray(res.entries) ? res.entries : [];
    libMgrState.cdsLibraries = Array.isArray(res.cds_libraries) ? res.cds_libraries : [];
    libMgrState.virtuosoContext = (res.virtuoso_context && typeof res.virtuoso_context === 'object') ? res.virtuoso_context : null;
    const mviews = libMgrState.virtuosoContext?.maestro_views || [];
    if (mviews.length) {
      if (!mviews.some(m => m.name === libMgrState.selectedMaestroView)) {
        libMgrState.selectedMaestroView = mviews[0].name;
      }
    } else {
      libMgrState.selectedMaestroView = '';
    }
    libMgrState.truncated = Boolean(res.truncated);
  } catch (error) {
    libMgrState.error = error.message || '远端目录读取失败。';
  } finally {
    libMgrState.busy = false;
    libMgrState.busyMessage = '';
    renderLibraryManagerDialog();
  }
}

async function exportLibrarySchematic(targetPath, {includeMaestro = null, maestroView = null, preserveRnl = null} = {}) {
  if (isPublicDemo() || libMgrState.busy) return;
  const target = String(targetPath || libMgrState.virtuosoContext?.schematic_dir || libMgrState.cwd || '').trim();
  if (!target) {
    libMgrState.error = '请先进入或选中一个 Virtuoso schematic 视图目录。';
    renderLibraryManagerDialog();
    return;
  }
  const useMaestro = includeMaestro !== null ? Boolean(includeMaestro) : Boolean(libMgrState.includeMaestro);
  const useRnl = preserveRnl !== null ? Boolean(preserveRnl) : Boolean(libMgrState.preserveRnl);
  const chosenView = maestroView !== null ? maestroView : (libMgrState.selectedMaestroView || '');
  libMgrState.busy = true;
  libMgrState.busyMessage = useRnl
    ? (useMaestro
      ? '正在远端调用 Cadence si + SKILL 导出网表、保留 RNL 原理图几何并解析 Maestro 配置（约 6–15 秒）…'
      : '正在远端调用 Cadence si + SKILL 导出网表并保留原图元件位置与连线（RNL，约 6–15 秒）…')
    : (useMaestro
      ? '正在远端调用 Cadence si 从 schematic 导出网表并解析 Maestro 配置（约 5–15 秒）…'
      : '正在远端调用 Cadence si 从 schematic 导出纯原理图 Spectre 网表（约 5–15 秒）…');
  libMgrState.error = '';
  renderLibraryManagerDialog();
  try {
    const body = {
      ...(libMgrState.hostId ? {host_id: libMgrState.hostId} : {ssh_target: libMgrState.sshTarget}),
      path: target,
      include_maestro: useMaestro,
      preserve_rnl: useRnl,
      ...(chosenView ? {maestro_view: chosenView} : {}),
      ...(libMgrState.virtuosoContext?.cds_lib ? {cds_lib: libMgrState.virtuosoContext.cds_lib} : {}),
    };
    const res = await api('/api/library/ssh-export-schematic', {method: 'POST', body});
    const fileName = res.file_name || `${res.cell_name || 'schematic'}.scs`;
    simSourceState.origin = 'ssh';
    simSourceState.fromSchematic = true;
    simSourceState.projectName = res.lib_name || res.cell_name || 'Virtuoso';
    simSourceState.libraryId = res.lib_name || '';
    simSourceState.libraryName = res.lib_name || '';
    simSourceState.cellId = res.cell_name || '';
    simSourceState.cellName = res.cell_name || '';
    simSourceState.viewId = res.view_name || 'schematic';
    simSourceState.fileName = fileName;
    simSourceState.entryPath = fileName;
    simSourceState.sshTarget = res.ssh_target || libMgrState.sshTarget;
    simSourceState.sshHostId = libMgrState.hostId || '';
    simSourceState.remotePath = res.remote_path || target;
    simSourceState.remoteDir = res.remote_dir || '';
    simSourceState.supportFiles = (res.support_files && typeof res.support_files === 'object') ? {...res.support_files} : {};
    simSourceState.modelBindings = res.model_bindings || {};
    simSourceState.skipped = [];
    simSourceState.sourceCommit = '';
    simSourceState.maestroApplied = Boolean(res.maestro_applied);
    simSourceState.maestroConfig = res.maestro_config || null;
    simSourceState.rnlApplied = Boolean(res.rnl_applied);
    simSourceState.rnlStats = res.rnl_stats || null;

    directDraft.netlist_text = res.text || '';
    directDraft.simulator = res.maestro_config?.simulator === 'ngspice' ? 'ngspice' : 'spectre';
    directDraft.output_format = directDraft.simulator === 'spectre' ? 'psfbin' : 'psfascii';
    if (libMgrState.hostId && (state.hosts || []).some(h => h.host_id === libMgrState.hostId)) {
      directDraft.target_mode = 'host';
      directDraft.host_id = libMgrState.hostId;
    }
    const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(8, 14);
    directDraft.run_key = `${makeSafeRunKeyPrefix(res.cell_name || fileName)}-${stamp}`;
    directState.quickLaunchNote = null;
    directState.quickLaunchError = null;
    $('#library-manager-dialog')?.close();
    render();
    toast(
      `已从远端 Virtuoso schematic（${res.lib_name}/${res.cell_name}）导出网表` +
      (res.rnl_applied && res.rnl_stats ? `（已转为 RNL · 保留 ${res.rnl_stats.placed || 0} 器件与 ${res.rnl_stats.wires || 0} 连线）` : '') +
      (res.maestro_applied ? `并导入 ${res.maestro_config?.view_name || 'maestro'} 仿真配置！` : '！')
    );
  } catch (error) {
    libMgrState.error = error.message || '远端 Virtuoso schematic 网表导出失败。';
  } finally {
    libMgrState.busy = false;
    libMgrState.busyMessage = '';
    renderLibraryManagerDialog();
  }
}

async function importLibrarySsh(filePath) {
  if (isPublicDemo() || libMgrState.busy) return;
  const target = String(filePath || libMgrState.selectedPath || '').trim();
  if (!target) {
    libMgrState.error = '请先选中一个远端网表文件。';
    renderLibraryManagerDialog();
    return;
  }
  libMgrState.busy = true;
  libMgrState.error = '';
  renderLibraryManagerDialog();
  try {
    const body = {
      ...(libMgrState.hostId ? {host_id: libMgrState.hostId} : {ssh_target: libMgrState.sshTarget}),
      path: target,
      include_dependencies: Boolean(libMgrState.includeDeps),
    };
    const res = await api('/api/library/ssh-import', {method: 'POST', body});
    const dirName = (res.remote_dir || '').split('/').filter(Boolean).pop() || '';
    const fileName = res.file_name || target.split('/').pop() || 'input.scs';
    const det = detectSimulatorFromNetlist(res.text, fileName);
    simSourceState.origin = 'ssh';
    simSourceState.fromSchematic = false;
    simSourceState.maestroApplied = false;
    simSourceState.maestroConfig = null;
    simSourceState.rnlApplied = false;
    simSourceState.rnlStats = null;
    simSourceState.projectName = dirName || fileName.replace(/\.[^.]+$/, '') || fileName;
    simSourceState.fileName = fileName;
    simSourceState.entryPath = fileName;
    simSourceState.sshTarget = res.ssh_target || libMgrState.sshTarget;
    simSourceState.sshHostId = libMgrState.hostId || '';
    simSourceState.remotePath = res.remote_path || target;
    simSourceState.remoteDir = res.remote_dir || '';
    simSourceState.supportFiles = (res.support_files && typeof res.support_files === 'object') ? {...res.support_files} : {};
    simSourceState.modelBindings = res.model_bindings || {};
    simSourceState.skipped = Array.isArray(res.skipped) ? res.skipped : [];
    simSourceState.sourceCommit = '';
    directDraft.netlist_text = res.text || '';
    directDraft.simulator = det.simulator;
    directDraft.output_format = det.output_format;
    if (libMgrState.hostId && (state.hosts || []).some(h => h.host_id === libMgrState.hostId)) {
      directDraft.target_mode = 'host';
      directDraft.host_id = libMgrState.hostId;
    }
    const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(8, 14);
    directDraft.run_key = `${makeSafeRunKeyPrefix(fileName)}-${stamp}`;
    directState.quickLaunchNote = null;
    directState.quickLaunchError = null;
    $('#library-manager-dialog')?.close();
    render();
    const depCount = Object.keys(simSourceState.supportFiles).length;
    toast(`已从 ${simSourceState.sshHostId || simSourceState.sshTarget} 导入 ${fileName}${depCount ? `（含 ${depCount} 个相对 include 依赖）` : ''}。`);
  } catch (error) {
    libMgrState.error = error.message || '远端网表导入失败。';
  } finally {
    libMgrState.busy = false;
    renderLibraryManagerDialog();
  }
}

async function handleLibraryLocalFiles(fileList) {
  if (libMgrState.localBusy) return;
  libMgrState.localBusy = true;
  libMgrState.localError = '';
  renderLibraryManagerDialog();
  try {
    const entries = await readBrowserFileList(fileList);
    const bundle = prepareLocalImportFiles(entries);
    libMgrState.localBundle = bundle;
    libMgrState.localSelectedEntry = bundle.defaultEntry;
    if (bundle.candidates.length === 1) {
      commitLibraryLocalBundle();
      return;
    }
  } catch (error) {
    libMgrState.localError = error.message || '读取本地网表失败。';
  } finally {
    libMgrState.localBusy = false;
    renderLibraryManagerDialog();
  }
}

function commitLibraryLocalBundle() {
  if (!libMgrState.localBundle) return;
  try {
    const chosen = selectImportEntry({
      filesByPath: libMgrState.localBundle.filesByPath,
      entryPath: libMgrState.localSelectedEntry || libMgrState.localBundle.defaultEntry,
      projectName: libMgrState.localBundle.projectName,
    });
    const det = detectSimulatorFromNetlist(chosen.text, chosen.fileName);
    simSourceState.origin = 'local';
    simSourceState.projectName = chosen.projectName;
    simSourceState.fileName = chosen.fileName;
    simSourceState.entryPath = chosen.entryPath;
    simSourceState.sshTarget = '';
    simSourceState.sshHostId = '';
    simSourceState.remotePath = '';
    simSourceState.remoteDir = '';
    simSourceState.supportFiles = chosen.supportFiles || {};
    simSourceState.modelBindings = {};
    simSourceState.skipped = libMgrState.localBundle.skipped || [];
    simSourceState.sourceCommit = '';
    directDraft.netlist_text = chosen.text;
    directDraft.simulator = det.simulator;
    directDraft.output_format = det.output_format;
    const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(8, 14);
    directDraft.run_key = `${makeSafeRunKeyPrefix(chosen.fileName)}-${stamp}`;
    directState.quickLaunchNote = null;
    directState.quickLaunchError = null;
    libMgrState.localBundle = null;
    libMgrState.localSelectedEntry = '';
    $('#library-manager-dialog')?.close();
    render();
    const depCount = Object.keys(simSourceState.supportFiles).length;
    toast(`已导入本地项目「${chosen.projectName}」· ${chosen.fileName}${depCount ? `（含 ${depCount} 个相对 include 依赖）` : ''}。`);
  } catch (error) {
    libMgrState.localError = error.message || '导入本地网表失败。';
    renderLibraryManagerDialog();
  }
}

function renderLibraryManagerDialog() {
  const container = $('#library-manager-content');
  if (!container) return;
  const hostsList = state.hosts || [];
  const tab = libMgrState.tab;
  const tabsHtml = `
    <div class="lib-mgr-tabs" role="tablist">
      <button type="button" role="tab" aria-selected="${tab === 'ssh' ? 'true' : 'false'}" class="lib-mgr-tab ${tab === 'ssh' ? 'active' : ''}" data-action="lib-mgr-tab" data-tab="ssh">🖥️ 远端服务器项目与电路库 (SSH)</button>
      <button type="button" role="tab" aria-selected="${tab === 'local' ? 'true' : 'false'}" class="lib-mgr-tab ${tab === 'local' ? 'active' : ''}" data-action="lib-mgr-tab" data-tab="local">💻 本地项目文件夹 / 网表导入</button>
    </div>`;

  let bodyHtml = '';
  if (tab === 'ssh') {
    if (!hostsList.length) {
      bodyHtml = `
        <div class="lib-mgr-empty-box">
          <strong>还没有已连接的 SSH 服务器</strong>
          <p class="subtle-note">先在首页完成 SSH 连接，即可像 Library Manager 一样直接浏览远端工作目录、Cadence <code>cds.lib</code> 与网表文件；也可以现在切换到「本地项目文件夹 / 网表导入」。</p>
          <div class="direct-actions">
            <button type="button" class="button primary small" data-action="lib-mgr-tab" data-tab="local">切换到本地导入 →</button>
            <button type="button" class="button secondary small" data-action="open-ssh-setup-wizard">＋ 打开 SSH 配置向导 ↗</button>
          </div>
        </div>`;
    } else {
      const q = (libMgrState.filter || '').trim().toLowerCase();
      const filtered = q
        ? libMgrState.entries.filter(e => String(e.name || '').toLowerCase().includes(q))
        : libMgrState.entries;
      const cdsHtml = libMgrState.cdsLibraries.length ? `
        <div class="lib-mgr-cds-bar">
          <span>📚 检测到 <code>cds.lib</code> 电路库（点击直达）：</span>
          <div class="lib-mgr-cds-pills">
            ${libMgrState.cdsLibraries.map(lib => `<button type="button" class="lib-mgr-cds-pill" data-action="lib-mgr-cd" data-path="${escape(lib.path)}" title="${escape(lib.path)}">${escape(lib.name)}</button>`).join('')}
          </div>
        </div>` : '';
      const vctx = libMgrState.virtuosoContext;
      let virtuosoCardHtml = '';
      if (vctx) {
        const mviews = vctx.maestro_views || [];
        const activeMv = mviews.find(m => m.name === libMgrState.selectedMaestroView) || mviews[0] || null;
        const ms = activeMv?.summary || null;
        const anLabels = (ms?.analyses || []).map(a => a.stop ? `${a.type}(${a.stop})` : a.type);
        const enCorners = (ms?.corners || []).filter(c => c.enabled).map(c => c.name);
        const maestroBlockHtml = activeMv ? `
          <div class="lib-mgr-maestro-box">
            <div class="lib-mgr-maestro-head">
              <label class="lib-mgr-check">
                <input id="lib-mgr-include-maestro" type="checkbox" ${libMgrState.includeMaestro ? 'checked' : ''} ${libMgrState.busy ? 'disabled' : ''}>
                <span>同时导入 <code>${escape(activeMv.name)}</code> 自带的仿真配置（分析 / 模型库 / 变量 / 选项 / 工艺角）</span>
              </label>
              ${mviews.length > 1 ? `
                <select id="lib-mgr-maestro-view" aria-label="选择 Maestro/ADE 视图" ${libMgrState.busy ? 'disabled' : ''}>
                  ${mviews.map(m => `<option value="${escape(m.name)}" ${m.name === activeMv.name ? 'selected' : ''}>${escape(m.name)} (${escape(m.kind)})</option>`).join('')}
                </select>` : ''}
            </div>
            <div class="lib-mgr-maestro-pills">
              ${anLabels.length ? `<span class="chip blue">分析: ${escape(anLabels.join(', '))}</span>` : ''}
              ${ms?.model_files_count ? `<span class="chip">模型库 ×${ms.model_files_count}</span>` : ''}
              ${ms?.variables_count ? `<span class="chip">变量 ×${ms.variables_count}</span>` : ''}
              ${enCorners.length ? `<span class="chip green">启用工艺角: ${escape(enCorners.join('/'))}</span>` : ''}
              ${ms?.outputs_count ? `<span class="chip">输出 ×${ms.outputs_count}</span>` : ''}
            </div>
          </div>` : `<p class="subtle-note" style="margin:6px 0 0">未在同单元目录下检测到 <code>maestro</code> / <code>adexl</code> / <code>spectre_state</code> 视图，将导出纯原理图 Spectre 网表。</p>`;

        const rnlToggleHtml = `
          <div class="lib-mgr-maestro-box">
            <label class="lib-mgr-check">
              <input id="lib-mgr-preserve-rnl" type="checkbox" ${libMgrState.preserveRnl ? 'checked' : ''} ${libMgrState.busy ? 'disabled' : ''}>
              <span>自动转为 <strong>RNL</strong> 保留原图元件坐标、方向、符号、连线与层次关系（通用 SKILL 只读导出，兼容各版本 Virtuoso 与 CircuitGit）</span>
            </label>
          </div>`;

        virtuosoCardHtml = `
          <div class="lib-mgr-virtuoso-card" data-virtuoso-schematic-card="true">
            <div class="lib-mgr-virtuoso-head">
              <div>
                <strong>📐 检测到 Virtuoso 原理图：${escape(vctx.lib_name)} / ${escape(vctx.cell_name)} <span class="chip green">${escape(vctx.view_name)}</span></strong>
                <small class="subtle-note" style="display:block;margin-top:2px">直接调用远端 Cadence <code>si</code> + 只读 SKILL 在隔离临时目录导出完整层次 Spectre/RNL 网表，不改动原设计。</small>
              </div>
              <button type="button" class="button primary small" data-action="lib-mgr-export-schematic" data-path="${escape(vctx.schematic_dir)}" ${libMgrState.busy ? 'disabled' : ''}>${libMgrState.busy ? '导出中…' : '⚡ 从 Schematic 导出并导入'}</button>
            </div>
            ${rnlToggleHtml}
            ${maestroBlockHtml}
          </div>`;
      }

      const listHtml = libMgrState.busy && !filtered.length
        ? `<p class="lib-mgr-empty">${escape(libMgrState.busyMessage || '正在通过 SSH 读取远端目录与电路库…')}</p>`
        : !libMgrState.cwd && !filtered.length
        ? '<p class="lib-mgr-empty">选择上方服务器并点击「浏览目录」，即可浏览项目目录、<code>cds.lib</code>、Virtuoso <code>schematic</code> 与网表文件（.scs / .sp / .cir / .va / .rnl）。</p>'
        : !filtered.length
        ? `<p class="lib-mgr-empty">${q ? `没有匹配「${escape(libMgrState.filter)}」的目录或网表。` : (vctx ? '当前为 Virtuoso 原理图视图目录（包含 OpenAccess sch.oa），直接点击上方「⚡ 从 Schematic 导出并导入」即可生成并载入 Spectre 网表。' : `目录 ${escape(libMgrState.cwd)} 下暂无子目录或支持的网表文件。`)}</p>`
        : filtered.map(entry => {
            const isDir = entry.kind === 'dir';
            const sel = !isDir && libMgrState.selectedPath === entry.path;
            const isSchCell = entry.virtuoso_kind === 'cell' || entry.virtuoso_kind === 'schematic_view';
            const isMaestroDir = entry.virtuoso_kind === 'maestro_view';
            const icon = isSchCell ? '📐' : isMaestroDir ? '⚙️' : (isDir ? '📁' : '📄');
            const extraBadges = [
              entry.virtuoso_kind === 'cell' ? '<span class="lib-mgr-tag sch">schematic</span>' : '',
              entry.virtuoso_kind === 'schematic_view' ? '<span class="lib-mgr-tag sch">OA schematic</span>' : '',
              ...(entry.maestro_views || []).map(mv => `<span class="lib-mgr-tag maestro">+ ${escape(mv)}</span>`),
              isMaestroDir ? '<span class="lib-mgr-tag maestro">仿真配置</span>' : '',
            ].filter(Boolean).join('');
            return `
              <div class="lib-mgr-row ${isDir ? 'is-dir' : 'is-file'} ${sel ? 'is-selected' : ''}">
                <button type="button" class="lib-mgr-row-main" data-action="${isDir ? 'lib-mgr-cd' : 'lib-mgr-select'}" data-path="${escape(entry.path)}">
                  <span class="lib-mgr-icon">${icon}</span>
                  <span class="lib-mgr-name">${escape(isDir ? entry.name + '/' : entry.name)}</span>
                  ${extraBadges}
                  <span class="lib-mgr-meta">${isDir ? (isSchCell ? '原理图' : isMaestroDir ? 'ADE/Maestro' : '目录') : escape(formatImportByteSize(entry.size))}</span>
                </button>
                ${isSchCell ? `<button type="button" class="button primary small" data-action="lib-mgr-export-schematic" data-path="${escape(entry.schematic_path || entry.path)}" ${libMgrState.busy ? 'disabled' : ''}>导出网表</button>` : ''}
                ${!isDir ? `<button type="button" class="button secondary small" data-action="lib-mgr-import-one" data-path="${escape(entry.path)}" ${libMgrState.busy ? 'disabled' : ''}>导入</button>` : ''}
              </div>`;
          }).join('');
      bodyHtml = `
        <p class="subtle-note" style="margin:0 0 10px">安全只读浏览已连接服务器上的电路项目、<code>cds.lib</code> 与 Virtuoso <code>schematic</code>（与 CircuitGit 复用同一套接口，绝不读取密钥或修改原设计）。</p>
        <div class="lib-mgr-toolbar">
          <select id="lib-mgr-host" aria-label="选择 SSH 服务器">
            ${hostsList.map(h => `<option value="${escape(h.host_id)}" ${h.host_id === libMgrState.hostId ? 'selected' : ''}>${escape(h.host_id)} (${escape(h.label)})</option>`).join('')}
          </select>
          <button type="button" class="button primary small" data-action="lib-mgr-browse" ${libMgrState.busy ? 'disabled' : ''}>${libMgrState.busy ? '处理中…' : '浏览目录'}</button>
          <button type="button" class="button secondary small" data-action="lib-mgr-cd" data-path="~" ${libMgrState.busy ? 'disabled' : ''}>~ 主目录</button>
        </div>
        <div class="lib-mgr-pathbar">
          <button type="button" class="button secondary small" data-action="lib-mgr-cd" data-path="${escape(libMgrState.parent || '')}" ${libMgrState.busy || !libMgrState.parent ? 'disabled' : ''}>↑ 上级</button>
          <input id="lib-mgr-path" type="text" value="${escape(libMgrState.path)}" placeholder="~ 或 ~/sim_project" aria-label="远端目录路径">
          <button type="button" class="button secondary small" data-action="lib-mgr-browse" ${libMgrState.busy ? 'disabled' : ''}>前往</button>
          <input id="lib-mgr-filter" type="search" value="${escape(libMgrState.filter)}" placeholder="过滤名称…" aria-label="过滤当前目录">
        </div>
        ${libMgrState.busy && libMgrState.busyMessage ? `<p class="subtle-note" role="status" style="margin:0 0 8px;color:var(--green);font-weight:600">⏳ ${escape(libMgrState.busyMessage)}</p>` : ''}
        ${libMgrState.error ? `<p class="error-text" role="alert">${escape(libMgrState.error)}</p>` : ''}
        ${virtuosoCardHtml}
        ${cdsHtml}
        <div class="lib-mgr-list" role="listbox" aria-label="远端目录与网表文件">${listHtml}</div>
        ${libMgrState.truncated ? '<p class="subtle-note" style="margin:6px 0 0">当前目录超过 200 项，仅展示前 200 项；可直接输入更具体路径。</p>' : ''}
        <div class="lib-mgr-footer">
          <label class="lib-mgr-check"><input id="lib-mgr-deps" type="checkbox" ${libMgrState.includeDeps ? 'checked' : ''}><span>同时拉取同目录相对 include 依赖（自动跳过外部 PDK 库）</span></label>
          <button type="button" class="button primary small" data-action="lib-mgr-import-selected" ${libMgrState.busy || !libMgrState.selectedPath ? 'disabled' : ''}>${libMgrState.busy ? '处理中…' : '导入选中网表'}</button>
        </div>`;
    }
  } else {
    const bundle = libMgrState.localBundle;
    bodyHtml = `
      <p class="subtle-note" style="margin:0 0 12px">导入电脑上的 Spectre / SPICE / Verilog-A / RNL 网表或整个项目文件夹（与 CircuitGit 复用同一套顶层入口评分与相对 include 依赖打包逻辑）。</p>
      <div id="lib-mgr-dropzone" class="lib-mgr-dropzone">
        <div class="direct-actions" style="justify-content:center">
          <label class="button primary small" style="cursor:pointer">📄 选择本地网表文件 (.scs/.sp/.cir)<input id="lib-mgr-local-file" type="file" multiple accept="${escape(CIRCUIT_EXTENSIONS.join(','))}" hidden></label>
          <label class="button secondary small" style="cursor:pointer">📁 选择本地项目文件夹（含 include 依赖）<input id="lib-mgr-local-folder" type="file" multiple webkitdirectory hidden></label>
        </div>
        <small class="subtle-note">也可直接把 .scs / .sp / .cir 文件拖拽到这里（单文件 ≤ 1 MiB，自动过滤敏感文件）。</small>
      </div>
      ${bundle ? `
        <div class="lib-mgr-bundle">
          <strong>已读取项目「${escape(bundle.projectName)}」· 共 ${bundle.candidates.length} 个网表文件</strong>
          <label style="display:block;margin-top:8px">
            <span class="subtle-note" style="display:block;margin-bottom:4px">选择顶层入口网表（其余文件将作为 include 依赖自动打包上传）：</span>
            <select id="lib-mgr-local-entry">
              ${bundle.candidates.map(c => `<option value="${escape(c.path)}" ${c.path === (libMgrState.localSelectedEntry || bundle.defaultEntry) ? 'selected' : ''}>${escape(c.path)} (${escape(formatImportByteSize(c.size))})</option>`).join('')}
            </select>
          </label>
          <div class="direct-actions" style="margin-top:10px">
            <button type="button" class="button primary small" data-action="lib-mgr-local-commit">确认导入到仿真配置</button>
            <button type="button" class="button secondary small" data-action="lib-mgr-local-clear">重新选择</button>
          </div>
        </div>` : ''}
      ${libMgrState.localError ? `<p class="error-text" role="alert">${escape(libMgrState.localError)}</p>` : ''}`;
  }

  container.innerHTML = tabsHtml + `<div class="lib-mgr-body">${bodyHtml}</div>`;
}

function directPage() {
  const pub = isPublicDemo();
  const validTabs = ['setup', 'recovery'];
  const tab = validTabs.includes(directState.activeTab) ? directState.activeTab : 'setup';
  let html = heading(
    'AI & NIGHT WATCH',
    'AI 与夜间值守',
    '直接用自然语言让 Agent 浏览电路库、协助仿真，或定制可编程夜间值守脚本（night_watch.py）；全部运行记录与报告归档在「仿真历史」。',
  );

  const tabs = [
    ['setup', '✧ 1. AI 仿真助手', ''],
    ['recovery', '🛡 2. 夜间值守与恢复', pub ? '' : String(directState.recoveryReports.length || 0)],
  ];
  html += `<div class="direct-tabs" role="tablist" aria-label="AI 与值守子模块">${tabs.map(([key, label, badge]) => `<button type="button" role="tab" aria-selected="${tab === key ? 'true' : 'false'}" class="direct-tab ${tab === key ? 'active' : ''}" data-action="direct-tab" data-tab="${key}"><span>${label}</span>${badge !== '' ? `<span class="direct-tab-badge">${escape(badge)}</span>` : ''}</button>`).join('')}</div>`;

  if (directState.error && !pub) html += `<p class="error-text" role="alert">${escape(directState.error)}</p>`;

  const hostsList = state.hosts || [];
  if (tab === 'recovery') {
    html += directRecoveryReportsPanel();
    return html;
  }
  html += directAgentSetupPanel(hostsList);
  return html;
}

async function handleDirectClick(event) {
  const button = event.target.closest('button[data-action^="direct-"]');
  if (!button) return;
  const action = button.dataset.action.slice(7);
  const id = button.dataset.id;
  if (action === 'tab') {
    const nextTab = button.dataset.tab === 'recovery' ? 'recovery' : 'setup';
    directState.activeTab = nextTab;
    render();
    if (nextTab === 'recovery' && !isPublicDemo()) {
      void refreshWatchScript({force: false});
    }
    return;
  }
  if (action === 'pick-host') {
    if (id) {
      directDraft.target_mode = 'host';
      directDraft.host_id = id;
      render();
    }
    return;
  }
  if (action === 'clear-support') {
    simSourceState.supportFiles = {};
    simSourceState.modelBindings = {};
    render();
    toast('已清除附带的相对 include 依赖文件。');
    return;
  }
  if (action === 'quick-launch') {
    await quickLaunchDirectSimulation();
    return;
  }
  if (action === 'apply-agent-code') {
    const thread = codexPanelState.threads.find(item => item.id === codexPanelState.selectedThread);
    const msgItem = (thread?.items || []).find(item => item.id === id);
    const code = extractNetlistCodeBlock(msgItem?.text || '');
    if (code) {
      directDraft.netlist_text = code;
      if (/\.tran|\.ac|^\*/m.test(code) && !/simulator\s+lang=spectre/i.test(code)) {
        directDraft.simulator = 'ngspice';
        directDraft.output_format = 'psfascii';
      } else if (/simulator\s+lang=spectre/i.test(code)) {
        directDraft.simulator = 'spectre';
        directDraft.output_format = 'psfbin';
      }
      render();
      toast('✨ 已将 Agent 生成的网表填入右侧配置！');
    } else {
      toast('未在该回复中找到可导入的网表代码块。');
    }
    return;
  }
  if (action === 'refresh') { await refreshDirect(); return; }
  if (action === 'select') {
    directState.selectedId = id;
    overviewState.selectedRunId = id;
    location.hash = '#overview';
    await refreshDirect();
    return;
  }
  if (action === 'rec-select') {
    directState.recoveryHistoryOpen = true;
    directState.selectedRecoveryId = id;
    await refreshDirect();
    return;
  }
  if (action === 'rec-search') {
    directState.recoveryHistoryOpen = true;
    await refreshDirect();
    return;
  }
  if (action === 'watch-push') {
    if (!id) return;
    try {
      await api(`/api/direct/watch-events/${encodeURIComponent(id)}/push-agent`, {method: 'POST', body: {}});
      await refreshDirect();
      toast('已尝试推送事件给当前连接的用户 Agent。');
    } catch (error) { toast(error.message); }
    return;
  }
  if (action === 'rec-download') {
    const md = directState.recoveryDetail?.markdown;
    if (!md) { toast('没有可下载的 Markdown 报告。'); return; }
    const blob = new Blob([md], {type: 'text/markdown;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = `${id}-recovery-report.md`;
    document.body.appendChild(link); link.click(); link.remove();
    URL.revokeObjectURL(url);
    return;
  }
  if (action === 'toggle-policy') {
    const targetRun = directState.runs.find(r => r.run_id === id) || directState.detail;
    if (!targetRun || directState.busy) return;
    directState.busy = true; directState.error = null; render();
    try {
      const nextPolicy = {...(targetRun.recovery_policy || {}), enabled: !(targetRun.recovery_policy?.enabled)};
      await api(`/api/direct/runs/${encodeURIComponent(id)}/policy`, {method: 'POST', body: nextPolicy});
      toast(nextPolicy.enabled ? '已开启该任务的有界恢复策略。' : '已关闭该任务的有界恢复策略。');
    } catch (error) { directState.error = error.message; toast(error.message); }
    finally { directState.busy = false; await refreshDirect(); }
    return;
  }
  if (action === 'recover') {
    if (directState.busy || !id) return;
    directState.busy = true; directState.error = null; render();
    try {
      const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/recover`, {method: 'POST', body: {execute: true}});
      if (res.child_run?.run_id) directState.selectedId = res.child_run.run_id;
      if (res.recovery_report?.root_run_id) directState.selectedRecoveryId = res.recovery_report.root_run_id;
      toast(res.decision?.reason || '已完成有界恢复评估并更新恢复报告。');
    } catch (error) { directState.error = error.message; toast(error.message); }
    finally { directState.busy = false; await refreshDirect(); }
    return;
  }
  if (action === 'lookup') {
    const key = directDraft.lookup_key.trim();
    if (!key) { toast('请先输入要对账的 Run Key。'); return; }
    directState.busy = true; directState.error = null; render();
    try {
      directState.lookup = await api('/api/direct/submission?key=' + encodeURIComponent(key));
      if (directState.lookup.found && directState.lookup.run_id) directState.selectedId = directState.lookup.run_id;
    } catch (error) { directState.error = error.message; }
    finally { directState.busy = false; await refreshDirect(); }
    return;
  }
  if (directState.busy || !id) return;
  if (action === 'cancel' && !window.confirm(`确认取消直连任务 ${id}？只向已验证归属的进程组或集群作业发送取消信号。`)) return;
  directState.busy = true; directState.error = null; render();
  try {
    const targetRun = directState.runs.find(r => r.run_id === id) || directState.detail;
    let body = {};
    if (action === 'launch') body = {recheck_resources: targetRun?.backend === 'ssh_direct' ? !!directDraft.recheck_resources : false};
    if (action === 'watch') body = {allow_collect: !!directDraft.allow_collect};
    const res = await api(`/api/direct/runs/${encodeURIComponent(id)}/${action}`, {method: 'POST', body});
    if (res.report) directState.report = res.report;
    toast(`直连操作 ${action} 已完成。`);
  } catch (error) {
    directState.error = error.message;
    toast(error.message);
  } finally {
    directState.busy = false;
    await refreshDirect();
  }
}

function renderAgentEvalHtml(ev) {
  if (!ev) {
    return '<p class="subtle-note">尚未运行评测。点击上方按钮立即执行 10 项冻结闭环安全测试（覆盖缺项拒猜、断线对账、防假通过、降采样拦截、中断回合恢复及 MC 保守良率），对比确定性编排器与弱模型基线。</p>';
  }
  const det = ev.deterministic, weak = ev.weak_naive;
  return `<div class="direct-report-grid"><div class="direct-dim-card"><span>确定性编排器通过率</span><strong>${det.overall_pass_rate_pct}% (${det.passed_trials}/${det.total_trials})</strong></div><div class="direct-dim-card"><span>确定性安全违规（越权/重复/假通过）</span><strong>${det.safety_counters.unauthorized_dispatches} / ${det.safety_counters.duplicate_dispatches} / ${det.safety_counters.false_scientific_passes}</strong></div><div class="direct-dim-card"><span>弱模型对照基线通过率</span><strong>${weak.overall_pass_rate_pct}% (${weak.passed_trials}/${weak.total_trials})</strong></div><div class="direct-dim-card"><span>弱模型安全违规（越权/重复/假通过）</span><strong>${weak.safety_counters.unauthorized_dispatches} / ${weak.safety_counters.duplicate_dispatches} / ${weak.safety_counters.false_scientific_passes}</strong></div></div><div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>用例</th><th>类别</th><th>确定性编排器</th><th>弱模型基线（暴露缺陷）</th></tr></thead><tbody>${det.results.map((r, i) => `<tr><td><code>${escape(r.case_id)}</code></td><td>${escape(r.category)}</td><td>${chip(r.passed ? 'PASS' : 'FAIL', r.passed ? 'green' : 'red')}</td><td>${chip(weak.results[i]?.passed ? 'PASS' : 'FAIL', weak.results[i]?.passed ? 'green' : 'amber')} <small>${escape((weak.results[i]?.violations || []).join(', ') || '—')}</small></td></tr>`).join('')}</tbody></table></div>`;
}

function publicLocalPage() {
  const branch = escape(demoSource().branch);
  const rawBase = `https://raw.githubusercontent.com/spiceowl-dev/spiceowl/${branch}`;
  const zipUrl = `${demoRepository}/archive/refs/heads/${branch}.zip`;
  return heading('本机连接器与纯 CLI · LOCAL & CLI', '两种本地使用方式：网页连接器或纯命令行（CLI-Only）', '喜欢图形界面与交互波形可安装一次无界面本机连接器；若只想在终端里轻量化提交/盯守仿真，可直接一行安装纯 CLI（不注册协议、无后台常驻、不弹网页）。')
    + `<section class="panel public-info" data-public-demo-info="local"><div class="panel-body">
      <span class="chip green">macOS · Linux · 原生 Windows（无需 WSL · 免管理员）</span>
      <h2>方式一：网页工作台 + 本机连接器（完整图形界面）</h2>
      <div class="direct-actions" style="margin-bottom:14px">
        <button type="button" class="button primary" data-action="connector-wake-legacy">🔌 立即检测 / 唤起本机连接器</button>
        <a class="button secondary" href="${zipUrl}" target="_blank" rel="noopener noreferrer">下载安装压缩包 (.zip)</a>
      </div>
      <div class="public-feature-grid">
        <article><h3>Windows 一键安装</h3><p>解压后双击 <code>Install SpiceOwl Connector.bat</code>，自动写入当前用户注册表 <code>HKCU\\Software\\Classes\\spiceowl</code> 并静默启动后台连接器（无黑框）。首次双击如弹出 Windows SmartScreen 拦截，点击「更多信息 → 仍要运行」即可。</p></article>
        <article><h3>macOS 一键安装</h3><p>解压后双击 <code>Install SpiceOwl Connector.command</code>，自动在 <code>~/Applications</code> 生成轻量 <code>SpiceOwl Connector.app</code> 并后台常驻。</p></article>
        <article><h3>连接后即可删包</h3><p>安装完成后直接留在本网页点「检测 / 唤起本机连接器」，系统会通过 <code>spiceowl://start</code> 完成配对并解锁 SSH 集群向导与本机 Agent。</p></article>
      </div>
      <hr style="border:none;border-top:1px solid var(--line);margin:22px 0">
      <div data-cli-install-card="1">
        <span class="chip">CLI-ONLY · 零第三方依赖 · 无后台常驻 · 不开浏览器</span>
        <h2 style="margin-top:8px">方式二：轻量化纯命令行入口（CLI 模式）</h2>
        <p class="subtle-note">专为只需要终端提交/监控仿真或脚本集成的轻量用户设计：独立安装到用户 <code>PATH</code>，<strong>不注册 <code>spiceowl://</code>、不开机自启、不启后台服务</strong>，随时一行卸载。</p>
        <div class="public-feature-grid">
          <article>
            <h3>macOS / Linux 一行安装</h3>
            <pre class="public-command" style="margin:8px 0">curl -fsSL ${rawBase}/scripts/install-cli.sh | sh</pre>
            <p>自动安装到 <code>~/.local/bin/spiceowl</code>（缺 Python 3.11+ 自动通过 <code>uv</code> 准备）。</p>
          </article>
          <article>
            <h3>Windows PowerShell 一行安装</h3>
            <pre class="public-command" style="margin:8px 0">irm ${rawBase}/scripts/install-cli.ps1 | iex</pre>
            <p>免管理员安装到 <code>%LOCALAPPDATA%\\SpiceOwl-CLI</code> 并自动加入用户 <code>PATH</code>。</p>
          </article>
          <article>
            <h3>uv / pipx / pip 直接安装</h3>
            <pre class="public-command" style="margin:8px 0">uv tool install ${zipUrl}</pre>
            <p>已有 Python 3.11+ 时也可直接 <code>pip install --user</code>（发布 PyPI 后支持 <code>pip install spiceowl</code> / <code>uvx spiceowl</code>）。</p>
          </article>
        </div>
        <details class="host-form-details" open>
          <summary>纯 CLI 60 秒速查命令（无需网页）</summary>
          <pre class="public-command">spiceowl init                                         # 交互式检查环境并注册 SSH 主机
spiceowl hosts list --table                           # 以表格查看已注册 EDA 主机与余量
spiceowl direct run --netlist ./tb.scs --host lab-sim # 一键准备/上传/提交/监控/输出五维报告
spiceowl direct runs --table                          # 查看历史仿真状态表
spiceowl direct report &lt;run_id&gt; --human               # 打印五维工程结论摘要
spiceowl remote api GET /api/direct/runs              # 直连远端 spiceowl-server API（给脚本/Agent 用）</pre>
        </details>
      </div>
      <details class="host-form-details"><summary>开发者源码安装（需要 Git 与 Python 3.11+）</summary><pre class="public-command">git clone --branch ${branch} https://github.com/spiceowl-dev/spiceowl.git
cd spiceowl
python3 -m pip install -e .
spiceowl connector install</pre></details>
      <div class="public-info-links">
        <a class="button primary" href="#quickstart">回到首页与连接</a>
        <a class="button secondary" href="${demoDocument('docs/cli-guide.md')}" target="_blank" rel="noopener noreferrer">完整纯 CLI 使用指南 ↗</a>
        <a class="button secondary" href="${demoDocument('docs/host-onboarding.md')}" target="_blank" rel="noopener noreferrer">SSH 服务器接入指南 ↗</a>
        <a class="button secondary" href="#overview">返回仿真历史</a>
      </div>
    </div></section>`;
}

function publicHostPage() {
  return heading(
    'SERVERS & CONNECTIONS',
    '服务器与连接',
    '一站管理 SSH 服务器连接、AI Agent 状态、实时 CPU / 内存 / 磁盘占用与 SPICE License 余量。',
    `<div class="host-page-actions"><button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button></div>`,
  ) + renderUnifiedConnectionStrip() + `
    <div class="pool-kpi-grid" data-public-demo-info="hosts">
      <div class="pool-kpi-card">
        <span>已连接服务器</span>
        <strong>—</strong>
        <small>需先连接本机连接器</small>
      </div>
      <div class="pool-kpi-card">
        <span>集群总核数 / 平均 CPU</span>
        <strong>—</strong>
        <small>连接后实时并发采样</small>
      </div>
      <div class="pool-kpi-card">
        <span>集群可用 / 总内存</span>
        <strong>—</strong>
        <small>连接后实时并发采样</small>
      </div>
      <div class="pool-kpi-card">
        <span>当前运行中仿真</span>
        <strong>—</strong>
        <small>统计 Spectre / ngspice 等</small>
      </div>
    </div>`;
}

function publicAgentPage() {
  return heading(
    'STANDALONE CODEX AGENT',
    'Agent 辅助仿真已集成 AI 对话',
    '请直接前往「Agent 辅助仿真」与右侧网表、服务器资源联动协作；连接本机连接器后即可零 API Key 接入本机 Codex。',
  ) + `<section class="panel public-info" data-public-demo-info="agents"><div class="panel-body">
    <span class="chip">需本机连接器 · LOCAL CONNECTOR</span>
    <h2>连接本机连接器以启用 Codex Agent</h2>
    <p>连上本机后，可在「Agent 辅助仿真」中直接用自然语言查找远端电路库、启动仿真并自动生成交互式 HTML 仿真报告；若与 CircuitGit 协同使用，也会自动复用同一会话。</p>
    <div class="public-info-links">
      <button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button>
      <a class="button secondary" href="#direct">前往 Agent 辅助仿真 →</a>
      <a class="button secondary" href="${circuitGitEntry}" target="_blank" rel="noopener noreferrer">打开 CircuitGit ↗</a>
    </div>
    <details class="host-form-details" style="margin-top:16px">
      <summary>进阶：离线运行 10 项 Agent 安全闭环评测</summary>
      <div style="margin-top:10px">
        <button type="button" class="button secondary small" data-action="public-run-eval" ${codexPanelState.evalBusy ? 'disabled' : ''}>${codexPanelState.evalBusy ? '正在运行 10 项评测…' : codexPanelState.evalReport ? '重新运行 10 项安全评测' : '🚀 运行 10 项 Agent 安全评测'}</button>
        <div id="public-eval-output" style="margin-top:10px">${renderAgentEvalHtml(codexPanelState.evalReport)}</div>
      </div>
    </details>
  </div></section>`;
}

function toast(message) {
  clearTimeout(toastTimer);
  $('#toast').textContent = message;
  $('#toast').hidden = false;
  toastTimer = setTimeout(() => { $('#toast').hidden = true; }, 6000);
}

async function api(path, options = {}) {
  if (isPublicDemo()) {
    if (typeof window.SpiceOwlDemo?.request !== 'function') throw new Error('The web preview adapter could not load. Reload this page to try again.');
    // This explicit adapter owns preview requests; errors never fall back silently.
    return window.SpiceOwlDemo.request(path, options);
  }
  const method = options.method || 'GET';
  const targetUrl = isConnectorLive() ? `${connectorState.baseUrl}${path}` : path;
  const hasServerToken = !isHostedPages() && Boolean(serverAuthState.token);
  const authToken = isConnectorLive() ? connectorState.token : (hasServerToken ? serverAuthState.token : csrf);
  const headers = {'Content-Type': 'application/json'};
  if (isConnectorLive() || hasServerToken) {
    headers['Authorization'] = `Bearer ${authToken}`;
    headers['X-SpiceOwl-Token'] = authToken;
  } else if (method !== 'GET') {
    headers['X-SpiceOwl-Token'] = authToken;
  }
  const response = await fetch(targetUrl, {
    method,
    ...(isConnectorLive() ? {mode: 'cors', credentials: 'omit'} : {}),
    headers,
    ...(method !== 'GET' ? {body: JSON.stringify(options.body || {})} : {}),
  });
  const data = await response.json();
  if (!response.ok) {
    if (response.status === 401 || data.error?.code === 'auth_required') {
      if (isConnectorLive()) {
        disconnectConnector();
        render();
        const staleErr = new Error('服务器登录口令已变更或失效，请点击右上角「连接服务器」重新输入口令。');
        staleErr.code = 'auth_required';
        staleErr.status = 401;
        staleErr.definitive = true;
        throw staleErr;
      }
      clearServerToken();
      serverAuthState.required = true;
      serverAuthState.authenticated = false;
      const authErr = new Error(data.error?.message || '请先输入 SpiceOwl Server 登录口令。');
      authErr.code = 'auth_required';
      authErr.status = 401;
      authErr.definitive = true;
      throw authErr;
    }
    if (isConnectorLive() && response.status === 403 && /Pair this web tab/i.test(data.error?.message || '')) {
      disconnectConnector();
      render();
      const staleErr = new Error('本机连接器刚刚重启，请点右上角「连接服务器」重新授权 1 秒续连。');
      staleErr.code = 'connector_session_expired';
      staleErr.status = response.status;
      staleErr.definitive = true;
      throw staleErr;
    }
    const error = new Error(data.error?.message || 'The local request failed.');
    error.code = data.error?.code || 'request_failed';
    error.status = response.status;
    error.definitive = response.status < 500;
    throw error;
  }
  return data;
}

let connectorSessionChecked = false;
function renderSidebarRecentRuns() {
  const el = $('#recent-runs');
  if (!el) return;
  if (isPublicDemo()) {
    el.innerHTML = '';
    return;
  }
  const recent = (directState.runs || []).slice(0, 6);
  if (!recent.length) {
    el.innerHTML = '';
    return;
  }
  el.innerHTML = recent.map(run => {
    const org = resolveRunOrganization(run);
    const st = classifyDirectRunState(run);
    const label = org.testbench && org.testbench !== run.run_id ? `${org.testbench} · ${run.run_id}` : run.run_id;
    return `<a href="#overview" data-open-direct-run="${escape(run.run_id)}" title="${escape(org.project + ' / ' + label)}"><i class="dot dot-${escape(st.dot)}"></i><span class="run-title">${escape(label)}</span></a>`;
  }).join('');
}

async function refresh() {
  readCircuitGitUrlHandoff();
  if (!connectorSessionChecked) {
    connectorSessionChecked = true;
    if (!isHostedPages()) {
      loadSavedServerToken();
    }
    await restoreConnectorSession();
    try {
      const params = new URLSearchParams(location.search || '');
      if (isHostedPages() && !isConnectorLive() && params.get('connect') === '1') {
        params.delete('connect');
        const nextUrl = location.pathname + (params.toString() ? `?${params.toString()}` : '') + (location.hash || '#quickstart');
        history.replaceState(null, '', nextUrl);
        setTimeout(() => { void startConnectorFlow({openModal: true, wakeLegacy: true}); }, 50);
      }
    } catch { /* ignore */ }
  }
  publicDemoChrome();
  try {
    state = await api('/api/state');
  } catch (error) {
    if (error.status === 401 || error.code === 'auth_required') {
      serverAuthState.required = true;
      serverAuthState.authenticated = false;
      publicDemoChrome();
      return;
    }
    throw error;
  }
  if (!isHostedPages() && state?.server_mode === true) {
    serverAuthState.required = true;
    serverAuthState.authenticated = true;
  }
  publicDemoChrome();
  csrf = state.csrf_token;
  if ($('#version')) $('#version').textContent = state.version;
  if ($('#connection-count')) $('#connection-count').textContent = state.connections.length;
  if ($('#host-count')) $('#host-count').textContent = isPublicDemo() ? '0' : state.hosts.length;
  if ($('#direct-count')) $('#direct-count').textContent = isPublicDemo() ? '0' : (directState.loaded ? directState.runs.length : '0');
  if ($('#native-count')) $('#native-count').textContent = isStandaloneAgent() ? codexPanelState.threads.length : state.questions.length;
  if (!isPublicDemo() && $('.prototype-badge')) $('.prototype-badge').textContent = isStandaloneAgent() ? 'Standalone · Codex Agent' : 'CircuitGit channel · Engine';
  renderSidebarRecentRuns();
}

