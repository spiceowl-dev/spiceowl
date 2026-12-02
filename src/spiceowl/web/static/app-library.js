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
    // Pre-seed PVT batch corners & temps from imported Maestro setup if present
    if (res.maestro_applied && res.maestro_config?.corners?.length) {
      const enabledCorners = res.maestro_config.corners.filter(c => c.enabled);
      if (enabledCorners.length) {
        batchDraft.corners = enabledCorners.map(c => c.name).join(', ');
        const temps = enabledCorners.map(c => c.temperature).find(Boolean);
        if (temps) batchDraft.temps = String(temps).trim().split(/\s+/).join(', ');
      }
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
    'SIMULATION WORKBENCH · AGENT 辅助仿真',
    'Agent 辅助仿真工作台',
    '让 Agent 结合实时服务器资源与 SPICE License 帮你配置并启动仿真，并管理夜间值守与自动恢复；所有历史任务与报告统一归档在「仿真总览」。',
  );

  const tabs = [
    ['setup', '✧ 1. Agent 辅助仿真', ''],
    ['recovery', '🛡 2. 夜间值守与恢复', pub ? '' : String(directState.recoveryReports.length || 0)],
  ];
  html += `<div class="direct-tabs" role="tablist" aria-label="工作台子模块">${tabs.map(([key, label, badge]) => `<button type="button" role="tab" aria-selected="${tab === key ? 'true' : 'false'}" class="direct-tab ${tab === key ? 'active' : ''}" data-action="direct-tab" data-tab="${key}"><span>${label}</span>${badge !== '' ? `<span class="direct-tab-badge">${escape(badge)}</span>` : ''}</button>`).join('')}</div>`;

  if (directState.error && !pub) html += `<p class="error-text" role="alert">${escape(directState.error)}</p>`;

  const hostsList = state.hosts || [];
  if (!directDraft.host_id && hostsList.length) directDraft.host_id = pickMostIdleHostId() || hostsList[0].host_id;
  if (!directDraft.run_key) {
    const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(0, 14);
    directDraft.run_key = `sim-${stamp}`;
  }
  const run = directState.detail || directState.runs.find(r => r.run_id === directState.selectedId) || null;

  if (tab === 'setup') {
    html += directAgentSetupPanel(hostsList);
    return html;
  }
  if (tab === 'waveforms') {
    html += directWaveformPanel(run);
    return html;
  }
  if (tab === 'batches') {
    html += directBatchPanel(hostsList);
    return html;
  }
  if (tab === 'recovery') {
    html += directRecoveryReportsPanel();
    return html;
  }

  // Tab 3: Single simulation & step-by-step control
  const watchEntry = directState.monitor?.watches?.find(w => w && w.run_id === run?.run_id) || null;
  const watchArmed = watchEntry?.watch_state === 'armed';
  const terminal = ['simulator_complete_pending_measurements', 'simulator_failed', 'job_setup_failed', 'input_hash_failure'].includes(run?.state);
  const canStage = run && ['prepared', 'stage_incomplete'].includes(run.state) && !directState.busy;
  const canLaunch = run && run.state === 'staged' && !run.dispatch_claimed && !directState.busy;
  const canStatus = run && run.state !== 'prepared' && !directState.busy;
  const canWatch = !pub && run && run.dispatch_claimed && !terminal && !watchArmed && !directState.busy;
  const canUnwatch = !pub && run && watchArmed && !directState.busy;
  const canCancel = run && run.dispatch_claimed && !terminal && !directState.busy;
  const canCollect = run && terminal && run.collection_phase !== 'complete' && !directState.busy;
  const canRecover = !pub && run && terminal && run.state !== 'simulator_complete_pending_measurements' && !directState.busy;
  const recPolicy = run?.recovery_policy || {};
  const recBox = `<details class="host-form-details" ${directDraft.rec_enabled ? 'open' : ''}><summary>进阶：M4 有界自动恢复策略（不改网表与科学条件）</summary><div class="direct-check-row"><label><input id="direct-rec-enabled" type="checkbox" ${directDraft.rec_enabled ? 'checked' : ''}> 启用有界自动恢复（Watch 自动收集后按预算恢复）</label></div><div class="direct-grid"><label>最大恢复次数 (0–5)<input id="direct-rec-attempts" type="number" min="0" max="5" value="${escape(directDraft.rec_max_attempts)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>最大内存上限 (GiB)<input id="direct-rec-maxmem" type="number" min="1" max="16384" value="${escape(directDraft.rec_max_memory_gib)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>许可证退避等待 (秒)<input id="direct-rec-backoff" type="number" min="0" max="3600" value="${escape(directDraft.rec_license_backoff)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label><label>总时间预算 (分钟)<input id="direct-rec-elapsed" type="number" min="1" max="10080" value="${escape(directDraft.rec_max_elapsed_min)}" ${directDraft.rec_enabled ? '' : 'disabled'}></label></div><div class="direct-check-row"><label><input id="direct-rec-lic" type="checkbox" ${directDraft.rec_retry_license ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> 许可证失败退避重试</label><label><input id="direct-rec-oom" type="checkbox" ${directDraft.rec_retry_oom ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> 确认 OOM 自动内存翻倍</label><label><input id="direct-rec-relocate" type="checkbox" ${directDraft.rec_allow_relocate ? 'checked' : ''} ${directDraft.rec_enabled ? '' : 'disabled'}> 允许迁移至更大内存主机</label></div></details>`;

  const schedBox = directDraft.backend === 'lsf'
    ? `<div class="direct-sched-box"><strong>LSF 集群参数（bsub）</strong><div class="direct-grid"><label>Queue（必填）<input id="direct-queue" value="${escape(directDraft.queue)}" placeholder="analog_long" required></label><label>Project（可选）<input id="direct-project" value="${escape(directDraft.project)}" placeholder="adc_proj"></label><label class="direct-wide">Job group（可选）<input id="direct-job-group" value="${escape(directDraft.job_group)}" placeholder="/analog/sim"></label></div><div class="direct-check-row"><label><input id="direct-exclusive" type="checkbox" ${directDraft.exclusive ? 'checked' : ''}> 独占计算节点 (-x)</label></div></div>`
    : directDraft.backend === 'slurm'
    ? `<div class="direct-sched-box"><strong>Slurm 集群参数（sbatch）</strong><div class="direct-grid"><label>Partition（必填）<input id="direct-partition" value="${escape(directDraft.partition)}" placeholder="sim_compute" required></label><label>Account（可选）<input id="direct-account" value="${escape(directDraft.account)}" placeholder="analog_lab"></label><label class="direct-wide">QoS（可选）<input id="direct-qos" value="${escape(directDraft.qos)}" placeholder="normal"></label></div><div class="direct-check-row"><label><input id="direct-exclusive" type="checkbox" ${directDraft.exclusive ? 'checked' : ''}> 独占计算节点 (--exclusive)</label></div></div>`
    : '';

  if (pub) {
    html += `<div class="direct-workspace"><section class="panel direct-panel"><div class="section-title"><h2>在线沙箱操作指引</h2><span class="chip green">BROWSER SANDBOX</span></div><p class="subtle-note">在右侧列表中选择 <code>demo-sandbox-rc</code>，依次体验完整的 4 步受控仿真生命周期：</p><ol class="tut-list"><li><strong>① 上传输入 (Stage)</strong>：将冻结后的网表与清单上传至隔离工作目录。</li><li><strong>② 启动仿真 (Launch)</strong>：通过幂等占位键原子启动，断线不盲目重提。</li><li><strong>③ 查询状态 (Status)</strong>：读取远端运行进度并观察结束事件。</li><li><strong>④ 收集报告 (Collect)</strong>：输出五维 Spectre 诊断报告并直接查看波形。</li></ol><div class="direct-actions"><button type="button" class="button primary small" data-action="direct-select" data-id="demo-sandbox-rc">选中可交互沙箱任务 (demo-sandbox-rc)</button><a class="button secondary small" href="#local">在本地连接真实 SSH / 集群</a></div></section>`;
  } else {
    html += `<div class="direct-workspace"><section class="panel direct-panel"><div class="section-title"><h2>准备新仿真（本地冻结计划）</h2><span class="chip">PREPARE · NO LAUNCH</span></div><p class="subtle-note">先在本地冻结网表与配置，不联网、不扣算力。${!hostsList.length ? '还没有服务器？可前往 <a href="#quickstart">新手教程第 5 步</a> 或 <a href="#hosts">EDA 服务器管理</a> 登记。' : ''}</p><form id="direct-prepare-form"><div class="direct-grid"><label class="direct-wide">任务名称 / Run Key<input id="direct-run-key" value="${escape(directDraft.run_key)}" required maxlength="128" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]*" placeholder="direct-inv-001"></label><label>执行后端<select id="direct-backend"><option value="ssh_direct" ${directDraft.backend === 'ssh_direct' ? 'selected' : ''}>SSH 直连工作站</option><option value="lsf" ${directDraft.backend === 'lsf' ? 'selected' : ''}>LSF 集群 (bsub)</option><option value="slurm" ${directDraft.backend === 'slurm' ? 'selected' : ''}>Slurm 集群 (sbatch)</option></select></label><label>仿真器<select id="direct-simulator"><option value="spectre" ${directDraft.simulator === 'spectre' ? 'selected' : ''}>Spectre</option><option value="ngspice" ${directDraft.simulator === 'ngspice' ? 'selected' : ''}>ngspice</option></select></label><label>选机方式<select id="direct-target-mode"><option value="host" ${directDraft.target_mode === 'host' ? 'selected' : ''}>指定单台主机</option><option value="pool" ${directDraft.target_mode === 'pool' ? 'selected' : ''}>按资源自动推荐</option></select></label><label>目标主机<select id="direct-host-id" ${directDraft.target_mode === 'pool' || !hostsList.length ? 'disabled' : ''}>${hostsList.length ? hostsList.map(h => `<option value="${escape(h.host_id)}" ${h.host_id === directDraft.host_id ? 'selected' : ''}>${escape(h.label)} (${escape(h.host_id)})</option>`).join('') : '<option value="">尚未注册主机</option>'}</select></label></div>${schedBox}<details class="host-form-details"><summary>进阶：CPU / 内存 / 时长与波形格式（默认 2 核 · 8 GiB）</summary><div class="direct-grid"><label>CPU 核数<input id="direct-cpus" type="number" min="1" max="4096" value="${escape(directDraft.cpus)}" required></label><label>内存 (GiB)<input id="direct-memory" type="number" min="0.1" step="any" max="16384" value="${escape(directDraft.memory_gib)}" required></label><label>最大时长 (秒)<input id="direct-wall" type="number" min="10" max="604800" value="${escape(directDraft.wall_seconds)}" required></label><label>波形格式<select id="direct-format"><option value="psfascii" ${directDraft.output_format === 'psfascii' ? 'selected' : ''}>PSF ASCII</option><option value="psfbin" ${directDraft.output_format === 'psfbin' ? 'selected' : ''}>PSF Binary</option><option value="psfxl" ${directDraft.output_format === 'psfxl' ? 'selected' : ''}>PSFXL</option></select></label></div></details>${recBox}<details class="host-form-details"><summary>进阶：远端环境（module load / setup 脚本）与 PDK Include 目录（可选）</summary><div class="direct-grid"><label>远端 Python3 路径<input id="direct-python" value="${escape(directDraft.remote_python)}"></label><label>远端工作根目录<input id="direct-root" value="${escape(directDraft.remote_root)}" placeholder=".spiceowl-runs 或 /scratch/..."></label><label>远端 Environment Modules（逗号分隔，如 cadence/spectre-23.1）<input id="direct-env-modules" value="${escape(directDraft.env_modules)}" placeholder="cadence/spectre-23.1"></label><label>远端 Setup 脚本绝对路径（逗号分隔）<input id="direct-env-scripts" value="${escape(directDraft.env_scripts)}" placeholder="/opt/cadence/env.sh"></label><label class="direct-wide">Spectre Include 目录（每行一个绝对路径）<textarea id="direct-includes" rows="2" placeholder="/opt/pdk/models">${escape(directDraft.include_dirs)}</textarea></label></div></details><div class="direct-file-row"><label for="direct-netlist">网表内容（input.scs）</label><label class="direct-file-label">从本地文件读取 (.scs/.sp)<input id="direct-netlist-file" type="file" accept=".scs,.sp,.cir,.net,.txt"></label></div><textarea id="direct-netlist" class="direct-netlist" required placeholder="simulator lang=spectre&#10;...">${escape(directDraft.netlist_text)}</textarea><div class="direct-actions"><button class="button primary" type="submit" ${directState.busy || !hostsList.length ? 'disabled' : ''}>冻结并准备计划（Prepare）</button></div></form></section>`;
  }

  html += `<div class="detail-stack"><section class="panel direct-panel"><div class="section-title"><h2>仿真任务列表 (${directState.runs.length})</h2><button class="button secondary small" data-action="direct-refresh" ${directState.busy ? 'disabled' : ''}>刷新列表</button></div><div class="direct-run-list">${directState.runs.map(item => `<button type="button" class="direct-run-row ${item.run_id === run?.run_id ? 'selected' : ''}" data-action="direct-select" data-id="${escape(item.run_id)}"><div><strong>${escape(item.run_id)}</strong><small>${escape(item.backend.toUpperCase())} · ${escape(item.simulator)} · ${escape(item.host_id)}${item.scheduler?.job_id ? ' · Job ' + escape(item.scheduler.job_id) : ''}</small></div>${directRunChip(item)}</button>`).join('') || '<p class="subtle-note">还没有运行记录。先在左侧准备一个实验。</p>'}</div>${!pub ? `<div class="direct-lookup"><input id="direct-lookup-key" value="${escape(directDraft.lookup_key)}" placeholder="按原 Run Key / Submission Key 对账查询"><button type="button" class="button secondary small" data-action="direct-lookup" ${directState.busy ? 'disabled' : ''}>查询原 Key</button></div>${directState.lookup ? `<p class="subtle-note" role="status">${directState.lookup.found ? `已找到原记录：<code>${escape(directState.lookup.run_id)}</code>（状态：${escape(title(directState.lookup.run?.state))}）` : escape(directState.lookup.note)}</p>` : ''}` : ''}</section>`;

  if (run) {
    html += `<section class="panel direct-panel"><div class="section-title"><h2>任务控制 · ${escape(run.run_id)}</h2>${directRunChip(run)}</div><p class="subtle-note">第 <strong>#${escape(run.attempt_number || 1)}</strong> 次尝试（主机：<strong>${escape(run.host_id)}</strong> · 后端：<strong>${escape(run.backend)}</strong> · 仿真器：<strong>${escape(run.simulator)}</strong>${run.scheduler?.job_id ? ` · Job ID：<code>${escape(run.scheduler.job_id)}</code>` : ''}）<br>网表冻结摘要：<code>${escape((run.manifest_sha256 || '').slice(0, 16))}…</code> · 最近观察：${escape(run.observed_at ? new Date(run.observed_at).toLocaleString() : '尚未联网')}</p>${run.state === 'launch_outcome_unknown' ? '<p class="denial">提交回执未知：已锁定原 Key，禁止盲目重提。请点击「③ 查询状态」与远端对账。</p>' : ''}${run.oom_evidence?.oom_kill ? '<p class="denial">调度器已确认该作业触发 OOM（内存耗尽）。</p>' : ''}${run.last_error ? `<p class="error-text">${escape(run.last_error.message || run.last_error.code)}</p>` : ''}<div class="direct-actions"><button type="button" class="button secondary" data-action="direct-stage" data-id="${escape(run.run_id)}" ${canStage ? '' : 'disabled'}>① 上传输入 (Stage)</button><button type="button" class="button primary" data-action="direct-launch" data-id="${escape(run.run_id)}" ${canLaunch ? '' : 'disabled'}>② 启动仿真 (Launch)</button><button type="button" class="button secondary" data-action="direct-status" data-id="${escape(run.run_id)}" ${canStatus ? '' : 'disabled'}>③ 查询状态 (Status)</button><button type="button" class="button primary" data-action="direct-collect" data-id="${escape(run.run_id)}" ${canCollect ? '' : 'disabled'}>④ 收集报告与结果 (Collect)</button>${pub && directState.wfIndex?.datasets?.length ? `<button type="button" class="button secondary" data-action="direct-tab" data-tab="waveforms">📈 打开该任务波形 →</button>` : ''}</div>${!pub ? `<details class="host-form-details"><summary>进阶控制：后台盯守 (Watch) / 取消作业 / M4 有界自动恢复</summary><div class="direct-check-row"><label><input id="direct-recheck" type="checkbox" ${directDraft.recheck_resources ? 'checked' : ''} ${run.backend !== 'ssh_direct' ? 'disabled' : ''}> 启动前复查主机余量（仅 ssh_direct）</label><label><input id="direct-allow-collect" type="checkbox" ${directDraft.allow_collect ? 'checked' : ''}> Watch 确认终态后自动收集并生成报告</label></div><div class="direct-actions"><button type="button" class="button secondary small" data-action="direct-watch" data-id="${escape(run.run_id)}" ${canWatch ? '' : 'disabled'}>开启后台盯守 (Watch)</button><button type="button" class="button secondary small" data-action="direct-unwatch" data-id="${escape(run.run_id)}" ${canUnwatch ? '' : 'disabled'}>停止盯守</button><button type="button" class="button secondary small" data-action="direct-cancel" data-id="${escape(run.run_id)}" ${canCancel ? '' : 'disabled'}>取消作业 (Cancel)</button><button type="button" class="button secondary small" data-action="direct-toggle-policy" data-id="${escape(run.run_id)}" ${directState.busy ? 'disabled' : ''}>${recPolicy.enabled ? '关闭有界恢复' : '开启有界恢复'}</button><button type="button" class="button primary small" data-action="direct-recover" data-id="${escape(run.run_id)}" ${canRecover ? '' : 'disabled'}>执行有界恢复 (Recover)</button></div>${watchEntry ? `<p class="subtle-note">后台盯守：<strong>${escape(title(watchEntry.watch_state))}</strong> · 通信：<strong>${escape(title(watchEntry.observation?.state))}</strong> · 下次轮询：${escape(watchEntry.observation?.next_check_at || '无')}</p>` : ''}</details>` : `<div class="direct-actions"><button type="button" class="button secondary small" data-action="direct-cancel" data-id="${escape(run.run_id)}" ${canCancel ? '' : 'disabled'}>取消当前沙箱作业 (Cancel)</button></div>`}${run.collection ? `<p class="subtle-note">已收集 ${run.collection.file_count} 个文件（${Math.round((run.collection.total_bytes || 0) / 1024)} KiB）${run.collection.collection_complete ? ' · 完整校验通过' : ` · ${run.collection.skipped_files.length} 个超大原始文件已跳过并保留日志`}</p>` : ''}${directReportSection(directState.report)}</section>`;
  }
  html += '</div></div>';
  return html;
}

function batchOutcomeChip(outcome) {
  const map = {
    passed: ['通过 Pass', 'green'],
    failed_spec: ['指标未达标 (有效测量)', 'amber'],
    execution_failed: ['执行失败', 'red'],
    missing: ['缺失 / 未收集', 'red'],
    active: ['运行中', 'blue'],
    pending: ['待派发', ''],
    cancelled: ['已取消', ''],
  };
  const [label, color] = map[outcome] || [title(outcome), ''];
  return chip(label, color);
}

function renderBatchHistogramSvg(summary, metricName) {
  if (!summary || !metricName) return '';
  const st = summary.metric_stats?.[metricName];
  const vals = (summary.cases || [])
    .filter(c => ['passed', 'failed_spec'].includes(c.outcome) && Number.isFinite(Number(c.metrics?.[metricName])))
    .map(c => Number(c.metrics[metricName]));
  if (vals.length < 2 || !st) return '';
  const W = 760, H = 185, padL = 52, padR = 18, padT = 22, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  let xMin = Math.min(...vals), xMax = Math.max(...vals);
  if (st.spec_min !== null && st.spec_min !== undefined) xMin = Math.min(xMin, st.spec_min);
  if (st.spec_max !== null && st.spec_max !== undefined) xMax = Math.max(xMax, st.spec_max);
  const pad = xMax > xMin ? (xMax - xMin) * 0.08 : 1;
  xMin -= pad; xMax += pad;
  const bins = Math.min(18, Math.max(6, Math.round(Math.sqrt(vals.length) * 2)));
  const counts = new Array(bins).fill(0);
  const failBins = new Array(bins).fill(false);
  for (const v of vals) {
    let b = Math.floor(((v - xMin) / (xMax - xMin)) * bins);
    b = Math.max(0, Math.min(bins - 1, b));
    counts[b]++;
    if ((st.spec_min !== null && v < st.spec_min) || (st.spec_max !== null && v > st.spec_max)) failBins[b] = true;
  }
  const maxC = Math.max(1, ...counts);
  const sx = x => padL + ((x - xMin) / (xMax - xMin)) * plotW;
  const bw = plotW / bins;
  const bars = counts.map((cnt, i) => {
    const bh = (cnt / maxC) * plotH;
    const x = padL + i * bw + 1.5;
    const y = padT + plotH - bh;
    const fill = failBins[i] ? '#d97706' : '#1f6f54';
    return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(2, bw - 3).toFixed(1)}" height="${bh.toFixed(1)}" rx="2" fill="${fill}" fill-opacity="0.78"></rect>`;
  }).join('');

  let guides = '';
  if (st.mean !== null && st.mean !== undefined) {
    const mx = sx(st.mean);
    guides += `<line x1="${mx.toFixed(1)}" y1="${padT}" x2="${mx.toFixed(1)}" y2="${padT + plotH}" stroke="#2563eb" stroke-width="1.5" stroke-dasharray="4 3"></line><text x="${mx.toFixed(1)}" y="${padT - 6}" text-anchor="middle" font-size="10" fill="#2563eb">μ=${st.mean.toFixed(3)}</text>`;
  }
  if (st.spec_min !== null && st.spec_min !== undefined) {
    const lx = sx(st.spec_min);
    guides += `<line x1="${lx.toFixed(1)}" y1="${padT}" x2="${lx.toFixed(1)}" y2="${padT + plotH}" stroke="#dc2626" stroke-width="1.6" stroke-dasharray="5 3"></line><text x="${lx.toFixed(1)}" y="${padT + 12}" text-anchor="start" dx="3" font-size="10" font-weight="700" fill="#dc2626">LSL ${st.spec_min}</text>`;
  }
  if (st.spec_max !== null && st.spec_max !== undefined) {
    const ux = sx(st.spec_max);
    guides += `<line x1="${ux.toFixed(1)}" y1="${padT}" x2="${ux.toFixed(1)}" y2="${padT + plotH}" stroke="#dc2626" stroke-width="1.6" stroke-dasharray="5 3"></line><text x="${ux.toFixed(1)}" y="${padT + 12}" text-anchor="end" dx="-3" font-size="10" font-weight="700" fill="#dc2626">USL ${st.spec_max}</text>`;
  }
  const xTicks = [xMin, 0.5 * (xMin + xMax), xMax].map(v => `<text x="${sx(v).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="10" fill="#5e7369">${v.toFixed(3)} ${escape(st.unit || '')}</text>`).join('');
  return `<div class="wf-plot-card"><p class="subtle-note"><strong>分布直方图 · <code>${escape(metricName)}</code></strong>（有效样本 ${st.count}，缺失/执行失败 ${st.missing_or_failed_count}；琥珀色柱表示落入规格外的有效样本）</p><svg class="wf-svg" viewBox="0 0 ${W} ${H}"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="#ffffff" stroke="#d8e2dc"></rect>${bars}${guides}${xTicks}<text x="${padL - 8}" y="${padT + 10}" text-anchor="end" font-size="10" fill="#5e7369">${maxC}</text><text x="${padL - 8}" y="${padT + plotH}" text-anchor="end" font-size="10" fill="#5e7369">0</text></svg></div>`;
}

function directBatchPanel(hostsList) {
  const rows = directState.batches || [];
  const detail = directState.batchDetail;
  const summary = detail?.summary || null;
  const batch = detail?.batch || null;

  const pub = isPublicDemo();
  let html = `<div class="wf-toolbar-top"><p class="subtle-note">统一管理 <strong>PVT Corner 矩阵</strong> 与 <strong>Monte Carlo 失配采样</strong>：点击下方按钮即可切换 27-Corner PVT 与 40 样本 MC，绿色=达标、琥珀色=有效测量但指标超标、红色=执行失败/缺失（绝不静默丢弃种子）。</p><div class="direct-actions"><button type="button" class="button primary small" data-action="direct-batch-demo" data-kind="pvt" ${directState.batchBusy ? 'disabled' : ''}>加载 27-Corner PVT 演示</button><button type="button" class="button secondary small" data-action="direct-batch-demo" data-kind="monte_carlo" ${directState.batchBusy ? 'disabled' : ''}>加载 40 样本 MC 演示</button></div></div>`;
  if (directState.batchError) html += `<p class="error-text" role="alert">${escape(directState.batchError)}</p>`;

  if (!pub) {
    html += `<details class="host-form-details"><summary>新建批量实验（PVT Corner / Monte Carlo · 复用「单次仿真」里的主机与网表模板）</summary><form id="direct-batch-form"><div class="direct-grid"><label>批量标识 (Batch ID)<input id="batch-id" value="${escape(batchDraft.batch_id)}" required pattern="[A-Za-z0-9][A-Za-z0-9_\\-]*" placeholder="opamp-pvt-001"></label><label>批量类型<select id="batch-kind"><option value="pvt" ${batchDraft.kind === 'pvt' ? 'selected' : ''}>PVT Corner 矩阵</option><option value="monte_carlo" ${batchDraft.kind === 'monte_carlo' ? 'selected' : ''}>Monte Carlo 采样</option><option value="pvt_mc" ${batchDraft.kind === 'pvt_mc' ? 'selected' : ''}>混合 PVT × Monte Carlo</option></select></label><label>最大并发数 (1–32)<input id="batch-max-conc" type="number" min="1" max="32" value="${escape(batchDraft.max_concurrency)}" required></label><label>工艺角（逗号分隔）<input id="batch-corners" value="${escape(batchDraft.corners)}" placeholder="tt, ss, ff"></label><label>电源电压 V（逗号分隔）<input id="batch-voltages" value="${escape(batchDraft.voltages)}" placeholder="1.08, 1.20, 1.32"></label><label>温度 °C（逗号分隔）<input id="batch-temps" value="${escape(batchDraft.temps)}" placeholder="-40, 27, 125"></label><label>MC 样本数 (1–256)<input id="batch-mc-samples" type="number" min="1" max="256" value="${escape(batchDraft.mc_samples)}" ${batchDraft.kind === 'pvt' ? 'disabled' : ''}></label><label>MC 起始随机种子<input id="batch-mc-seed" type="number" min="0" value="${escape(batchDraft.mc_base_seed)}" ${batchDraft.kind === 'pvt' ? 'disabled' : ''}></label><label>可选验收指标名（留空不设）<input id="batch-spec-name" value="${escape(batchDraft.spec_name)}" placeholder="vout_settle"></label><label>验收信号名<input id="batch-spec-signal" value="${escape(batchDraft.spec_signal)}" placeholder="v(out)"></label><label>指标下限 min<input id="batch-spec-min" value="${escape(batchDraft.spec_min)}" placeholder="0.85"></label><label>指标上限 max<input id="batch-spec-max" value="${escape(batchDraft.spec_max)}" placeholder="0.95"></label></div><div class="direct-actions"><button type="submit" class="button primary small" ${directState.batchBusy || !hostsList.length ? 'disabled' : ''}>冻结并展开批量计划 (Prepare Batch)</button></div></form></details>`;
  }

  const listHtml = rows.map(b => `<button type="button" class="direct-run-row ${b.batch_id === summary?.batch_id ? 'selected' : ''}" data-action="direct-batch-select" data-id="${escape(b.batch_id)}"><div><strong>${escape(b.title || b.batch_id)}</strong><small><code>${escape(b.batch_id)}</code> · ${escape(String(b.kind || '').toUpperCase())} · 并发上限 ${b.max_concurrency} · 通过 ${b.passed_cases}/${b.total_cases} · 指标未达标 ${b.spec_failed_cases} · 执行失败/缺失 ${b.exec_failed_cases + b.missing_cases}</small></div>${chip(title(b.status), b.status === 'completed_all_passed' ? 'green' : b.status === 'running' ? 'blue' : b.exec_failed_cases > 0 || b.missing_cases > 0 ? 'red' : 'amber')}</button>`).join('')
    || '<p class="subtle-note">当前还没有批量实验。点击上方演示按钮可立即体验 27-Corner PVT 矩阵或 40 样本 Monte Carlo 良率统计。</p>';

  html += `<div class="direct-run-list" style="margin-top:10px">${listHtml}</div>`;

  if (summary && batch) {
    const c = summary.counts, y = summary.yield;
    const metricKeys = Object.keys(summary.metric_stats || {});
    const activeMetric = metricKeys.includes(directState.batchMetric) ? directState.batchMetric : (metricKeys[0] || '');
    const canDispatch = !batch.synthetic && c.pending > 0 && !directState.batchBusy;
    const canRefresh = !batch.synthetic && (c.active > 0 || c.missing_or_uncollected > 0) && !directState.batchBusy;
    const canCancel = !batch.synthetic && (c.active > 0 || c.pending > 0) && !directState.batchBusy;

    html += `<div class="direct-rec-card"><div class="section-title"><h3>批量详情 · ${escape(summary.title)}</h3>${chip(`保守良率 ${y.conservative_yield_pct}% (${y.passed_samples}/${y.total_samples})`, y.execution_failed_samples > 0 || y.missing_or_uncollected_samples > 0 ? 'red' : y.spec_failed_samples > 0 ? 'amber' : 'green')}</div>`;
    html += `<div class="direct-report-grid"><div class="direct-dim-card"><span>总样本 / 覆盖率</span><strong>${c.total} · ${y.measured_coverage_pct}%</strong></div><div class="direct-dim-card"><span>规格通过 (Pass)</span><strong>${c.passed}</strong></div><div class="direct-dim-card"><span>有效测量未达标</span><strong>${c.failed_spec}</strong></div><div class="direct-dim-card"><span>执行失败 / 缺失</span><strong>${c.execution_failed} / ${c.missing_or_uncollected}</strong></div><div class="direct-dim-card"><span>并发控制 (活跃 / 上限)</span><strong>${c.active} / ${summary.max_concurrency}</strong></div></div>`;
    html += `<p class="subtle-note">${escape(y.note)}</p>`;

    html += `<div class="direct-actions"><button type="button" class="button primary small" data-action="direct-batch-dispatch" data-id="${escape(summary.batch_id)}" ${canDispatch ? '' : 'disabled'}>按并发上限派发下一批 (Dispatch)</button><button type="button" class="button secondary small" data-action="direct-batch-refresh" data-id="${escape(summary.batch_id)}" ${canRefresh ? '' : 'disabled'}>刷新状态并收集 (Refresh)</button><button type="button" class="button secondary small" data-action="direct-batch-cancel" data-id="${escape(summary.batch_id)}" ${canCancel ? '' : 'disabled'}>取消未完成任务 (Cancel)</button><button type="button" class="button secondary small" data-action="direct-batch-download-md" data-id="${escape(summary.batch_id)}">下载 Markdown 报告 (.md)</button><button type="button" class="button secondary small" data-action="direct-batch-download-csv" data-id="${escape(summary.batch_id)}">导出 CSV 数据 (.csv)</button>${metricKeys.length > 1 ? `<select id="batch-metric-select" class="batch-metric-picker">${metricKeys.map(m => `<option value="${escape(m)}" ${m === activeMetric ? 'selected' : ''}>展示指标：${escape(m)}</option>`).join('')}</select>` : ''}</div>`;

    if (metricKeys.length) {
      const statRows = metricKeys.map(m => {
        const st = summary.metric_stats[m];
        const fmt = v => (typeof v === 'number' && Number.isFinite(v)) ? v.toFixed(3) : '—';
        const wc = summary.worst_corners?.[m];
        return `<tr><td><code>${escape(m)}</code> ${escape(st.unit || '')}</td><td>[${st.spec_min ?? '—'}, ${st.spec_max ?? '—'}]</td><td>${st.count} / ${st.missing_or_failed_count}</td><td>${fmt(st.mean)}</td><td>${fmt(st.std)}</td><td>${fmt(st.min)} / ${fmt(st.p50)} / ${fmt(st.max)}</td><td><strong>${fmt(st.cpk)}</strong></td><td>${wc ? `<small>${escape(wc.min_case.label)} → ${escape(wc.max_case.label)}</small>` : '—'}</td></tr>`;
      }).join('');
      html += `<div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>指标</th><th>规格区间</th><th>有效 / 缺失</th><th>均值 μ</th><th>标准差 σ</th><th>Min / P50 / Max</th><th>Cpk</th><th>极值 Corner 范围</th></tr></thead><tbody>${statRows}</tbody></table></div>`;
    }

    if (activeMetric) {
      html += renderBatchHistogramSvg(summary, activeMetric);
    }

    // Visual PVT Grid / Sample Cards (click any card to inspect child run & waveform!)
    html += `<p class="subtle-note" style="margin-top:12px"><strong>全部样本 / Corner 矩阵（点击任意卡片立即在上方「任务控制」与「波形查看器」中打开该样本）：</strong></p><div class="batch-case-grid">${(summary.cases || []).map(cs => {
      const mVal = activeMetric && Number.isFinite(Number(cs.metrics?.[activeMetric]))
        ? `${Number(cs.metrics[activeMetric]).toFixed(3)} ${escape(summary.metric_stats?.[activeMetric]?.unit || '')}`
        : (cs.failure_reason ? escape(cs.failure_reason.slice(0, 36)) : escape(cs.run_state));
      const cls = `batch-cell outcome-${escape(cs.outcome)}`;
      return `<button type="button" class="${cls}" data-action="direct-select" data-id="${escape(cs.run_id)}" title="${escape(cs.label + ' · ' + (cs.failure_reason || cs.outcome))}"><strong>${escape(cs.mc_seed !== null && cs.mc_seed !== undefined ? `#${cs.sample_index + 1} · s${cs.mc_seed}` : `${cs.process_corner} · ${cs.voltage}V · ${cs.temperature}°C`)}</strong><span>${mVal}</span></button>`;
    }).join('')}</div>`;

    if ((summary.missing_or_failed_samples || []).length) {
      html += `<h4>显式保留的失败 / 规格未达标 / 缺失样本（共 ${summary.missing_or_failed_samples.length} 条 · 种子与身份不丢弃）</h4><div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>Case ID</th><th>Corner / V / T</th><th>MC Seed</th><th>归类</th><th>原因</th><th>操作</th></tr></thead><tbody>${summary.missing_or_failed_samples.map(item => `<tr><td><code>${escape(item.case_id)}</code></td><td>${escape(item.process_corner)} / ${item.voltage}V / ${item.temperature}°C</td><td>${item.mc_seed ?? '—'}</td><td>${batchOutcomeChip(item.outcome)}</td><td>${escape(item.reason || '—')}</td><td><button type="button" class="button secondary small" data-action="direct-select" data-id="${escape(item.run_id)}">查看详情</button></td></tr>`).join('')}</tbody></table></div>`;
    }
    html += '</div>';
  }

  return `<section class="panel direct-panel direct-batch-panel"><div class="section-title"><h2>PVT / Corner / Monte Carlo 批量实验管理</h2><span class="section-note">共 ${rows.length} 个批次</span></div>${html}</section>`;
}

const WF_COLORS = ['#1f6f54', '#2563eb', '#c2410c', '#7c3aed', '#0891b2', '#be123c', '#a16207', '#4f46e5'];

function formatEng(val, unit = '') {
  if (val === null || val === undefined || !Number.isFinite(Number(val))) return '—';
  const n = Number(val);
  if (n === 0) return `0${unit ? ' ' + unit : ''}`;
  const abs = Math.abs(n);
  const prefixes = [
    [1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''],
    [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p'], [1e-15, 'f'],
  ];
  for (const [scale, p] of prefixes) {
    if (abs >= scale) {
      const scaled = n / scale;
      const digits = Math.abs(scaled) >= 100 ? 1 : Math.abs(scaled) >= 10 ? 2 : 3;
      return `${scaled.toFixed(digits)} ${p}${unit}`.trim();
    }
  }
  return `${n.toExponential(2)}${unit ? ' ' + unit : ''}`;
}

function currentWfDatasetMeta() {
  const list = directState.wfIndex?.datasets || [];
  return list.find(d => d.dataset === directState.wfDataset) || list[0] || null;
}

function syncWaveformSelection(resetData = false) {
  if (resetData) {
    directState.wfQuery = null;
    directState.wfCycles = null;
    directState.wfMeasure = null;
    directState.wfCursorA = null;
    directState.wfCursorB = null;
    directState.wfCursorNext = 'A';
    directState.wfWindow = {xMin: '', xMax: ''};
    directState.wfSelectedCycle = null;
    directState.wfJumpCycle = '';
    directState.wfError = null;
    directState.wfClock = '';
    directState.wfPeriod = '';
    directState.wfWorstSignal = '';
  }
  const datasets = directState.wfIndex?.datasets || [];
  if (!datasets.length) {
    directState.wfDataset = '';
    directState.wfSignals = [];
    return;
  }
  if (!datasets.some(d => d.dataset === directState.wfDataset)) {
    directState.wfDataset = datasets[0].dataset;
  }
  const ds = currentWfDatasetMeta();
  const avail = (ds?.signals || []).map(s => s.name);
  directState.wfSignals = directState.wfSignals.filter(s => avail.includes(s));
  const clk = avail.find(name => /clk|clock/i.test(name)) || '';
  if (!directState.wfSignals.length && avail.length) {
    const primary = avail.find(name => name !== clk);
    directState.wfSignals = primary ? [primary] : avail.slice(0, 1);
  }
  if (!directState.wfClock || !avail.includes(directState.wfClock)) {
    directState.wfClock = clk;
  }
  if (!directState.wfWorstSignal || !directState.wfSignals.includes(directState.wfWorstSignal)) {
    const nonClk = directState.wfSignals.find(name => name !== directState.wfClock);
    directState.wfWorstSignal = nonClk || directState.wfSignals[0] || '';
  }
}

async function runWaveformQuery(overrideWindow = null) {
  const runId = directState.selectedId;
  const ds = currentWfDatasetMeta();
  if (!runId || !ds || !directState.wfSignals.length || directState.wfBusy) return;
  const win = overrideWindow || directState.wfWindow;
  const body = {
    dataset: ds.dataset,
    signals: directState.wfSignals,
    max_points: Number(directState.wfMaxPoints) || 1200,
    mode: 'auto',
  };
  if (win.xMin !== '' && win.xMin !== null && win.xMin !== undefined && Number.isFinite(Number(win.xMin))) {
    body.x_min = Number(win.xMin);
  }
  if (win.xMax !== '' && win.xMax !== null && win.xMax !== undefined && Number.isFinite(Number(win.xMax))) {
    body.x_max = Number(win.xMax);
  }
  directState.wfBusy = true;
  directState.wfError = null;
  render();
  try {
    directState.wfQuery = await api(`/api/direct/runs/${encodeURIComponent(runId)}/waveforms/query`, {method: 'POST', body});
    directState.wfWindow = {
      xMin: body.x_min !== undefined ? String(body.x_min) : '',
      xMax: body.x_max !== undefined ? String(body.x_max) : '',
    };
  } catch (error) {
    directState.wfError = error.message;
    toast(error.message);
  } finally {
    directState.wfBusy = false;
    render();
  }
}

async function runWaveformCycles(explicitCycleIndex = null) {
  const runId = directState.selectedId;
  const ds = currentWfDatasetMeta();
  if (!runId || !ds || !directState.wfSignals.length || directState.wfBusy) return;
  const body = {
    dataset: ds.dataset,
    signals: directState.wfSignals,
    worst_metric: directState.wfWorstMetric || 'peak_to_peak',
    worst_signal: directState.wfWorstSignal || directState.wfSignals[0],
    overlay_cycles: 10,
  };
  if (directState.wfClock) {
    body.clock_signal = directState.wfClock;
    body.edge = 'rising';
  } else if (directState.wfPeriod !== '' && Number.isFinite(Number(directState.wfPeriod)) && Number(directState.wfPeriod) > 0) {
    body.period = Number(directState.wfPeriod);
  } else {
    directState.wfError = '请选择一个时钟信号，或输入正数固定周期（例如 1e-8）。';
    render();
    return;
  }
  const idx = explicitCycleIndex !== null ? explicitCycleIndex : directState.wfSelectedCycle;
  if (Number.isInteger(idx) && idx >= 0) {
    body.cycle_index = idx;
  }
  directState.wfBusy = true;
  directState.wfError = null;
  render();
  try {
    directState.wfCycles = await api(`/api/direct/runs/${encodeURIComponent(runId)}/waveforms/cycles`, {method: 'POST', body});
    if (explicitCycleIndex !== null) {
      directState.wfSelectedCycle = explicitCycleIndex;
      directState.wfJumpCycle = String(explicitCycleIndex);
      directState.wfCycleTab = 'selected';
    } else if (!directState.wfCycles.key_cycles?.[directState.wfCycleTab]) {
      directState.wfCycleTab = 'worst_case';
    }
  } catch (error) {
    directState.wfError = error.message;
    toast(error.message);
  } finally {
    directState.wfBusy = false;
    render();
  }
}

function sampleSignalAtX(q, sigName, targetX) {
  if (!q || !q.signals?.[sigName]) return null;
  const s = q.signals[sigName];
  const xs = q.x || s.x || [], ys = s.values || [];
  if (!xs.length || xs.length !== ys.length) return null;
  const toNum = v => (v && typeof v === 'object' ? Number(v.mag ?? v.real ?? 0) : Number(v));
  let lo = 0, hi = xs.length - 1;
  if (targetX <= xs[0]) return {x: xs[0], y: toNum(ys[0])};
  if (targetX >= xs[hi]) return {x: xs[hi], y: toNum(ys[hi])};
  while (lo + 1 < hi) {
    const mid = (lo + hi) >> 1;
    if (xs[mid] <= targetX) lo = mid; else hi = mid;
  }
  const dx = xs[hi] - xs[lo];
  const frac = dx > 0 ? (targetX - xs[lo]) / dx : 0;
  const y = toNum(ys[lo]) + frac * (toNum(ys[hi]) - toNum(ys[lo]));
  return {x: targetX, y};
}

function renderCursorReadoutBar(q) {
  const ca = directState.wfCursorA, cb = directState.wfCursorB;
  if (ca === null && cb === null) {
    if (directState.wfToolMode !== 'cursor') return '';
    return `<div class="wf-cursor-bar"><span><strong>📏 双游标卡尺模式已开启：</strong>点击下方波形图放置 <strong>游标 A（琥珀色）</strong>，再次点击放置 <strong>游标 B（紫色）</strong>，实时计算 Δt、等效频率、ΔV 与压摆率。</span></div>`;
  }
  const sig = Object.keys(q?.signals || {})[0] || 'v(out)';
  const unit = q?.sweep?.unit || 's';
  const pa = ca !== null ? sampleSignalAtX(q, sig, ca) : null;
  const pb = cb !== null ? sampleSignalAtX(q, sig, cb) : null;
  const items = [];
  if (pa) items.push(`<span class="wf-cur-pill cur-a"><strong>A</strong> t=${escape(formatEng(pa.x, unit))} · ${escape(sig)}=${escape(formatEng(pa.y, 'V'))}</span>`);
  if (pb) items.push(`<span class="wf-cur-pill cur-b"><strong>B</strong> t=${escape(formatEng(pb.x, unit))} · ${escape(sig)}=${escape(formatEng(pb.y, 'V'))}</span>`);
  if (pa && pb) {
    const dt = pb.x - pa.x, dv = pb.y - pa.y;
    const freq = Math.abs(dt) > 1e-18 ? (1 / Math.abs(dt)) : null;
    const sr = Math.abs(dt) > 1e-18 ? Math.abs(dv / dt) : null;
    items.push(`<span class="wf-cur-pill cur-delta"><strong>Δt</strong> ${escape(formatEng(dt, unit))}${freq ? ` (f=${escape(formatEng(freq, 'Hz'))})` : ''}</span>`);
    items.push(`<span class="wf-cur-pill cur-delta"><strong>ΔV</strong> ${escape(formatEng(dv, 'V'))}${sr ? ` · |ΔV/Δt|=${escape(formatEng(sr, 'V/s'))}` : ''}</span>`);
  }
  return `<div class="wf-cursor-bar">${items.join('')}<button type="button" class="button secondary small" data-action="direct-wf-clear-cursors">清除游标</button></div>`;
}

function renderAnalogMetricsCard(mRes) {
  if (!mRes || !mRes.metrics) return '';
  const m = mRes.metrics, u = mRes.unit || 'V', xu = mRes.x_unit || 's';
  const fmt = (val, unitStr = '') => (val === null || val === undefined || !Number.isFinite(Number(val))) ? '—' : formatEng(val, unitStr);
  const cards = [
    ['最小值 / 最大值', `${fmt(m.min, u)} / ${fmt(m.max, u)}`],
    ['峰峰值 (Vpp)', fmt(m.peak_to_peak, u)],
    ['均值 / RMS', `${fmt(m.mean, u)} / ${fmt(m.rms, u)}`],
    ['上升时间 (10–90%)', fmt(m.rise_time, xu)],
    ['下降时间 (90–10%)', fmt(m.fall_time, xu)],
    [`建立时间 (±${m.settling_tol_pct ?? 2}%)`, fmt(m.settling_time, xu)],
    ['过冲 / 下冲', `${m.overshoot_pct !== null && m.overshoot_pct !== undefined ? m.overshoot_pct.toFixed(2) + '%' : '—'} / ${m.undershoot_pct !== null && m.undershoot_pct !== undefined ? m.undershoot_pct.toFixed(2) + '%' : '—'}`],
    ['正压摆率 (SR+)', fmt(m.slew_rate_pos, `${u}/${xu}`)],
    ['周期 / 频率', m.period_mean ? `${fmt(m.period_mean, xu)} / ${fmt(m.frequency_hz, 'Hz')}` : '—'],
    ['占空比 / RMS 抖动', m.duty_cycle_pct !== null && m.duty_cycle_pct !== undefined ? `${m.duty_cycle_pct.toFixed(1)}% / ${fmt(m.period_jitter_rms, xu)}` : '—'],
  ];
  return `<div class="wf-metrics-card"><div class="section-title"><h3>无损模拟量测结果 · <code>${escape(mRes.signal)}</code></h3>${chip(`100% 无损 (${mRes.sample_count} 点 · measurement_safe)`, 'green')}</div><div class="direct-report-grid">${cards.map(([k, v]) => `<div class="direct-dim-card"><span>${escape(k)}</span><strong>${escape(v)}</strong></div>`).join('')}</div></div>`;
}

function renderCompareOverlaySvg(cmp) {
  const traces = cmp?.traces || [];
  if (!traces.length) return '';
  const W = 760, H = 240, padL = 66, padR = 18, padT = 18, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  let xMin = Infinity, xMax = -Infinity, yMin = Infinity, yMax = -Infinity;
  for (const tr of traces) {
    for (const x of tr.x) { if (x < xMin) xMin = x; if (x > xMax) xMax = x; }
    for (const y of tr.y) { if (Number.isFinite(y)) { if (y < yMin) yMin = y; if (y > yMax) yMax = y; } }
  }
  if (!Number.isFinite(xMin) || xMax <= xMin) { xMin = 0; xMax = 1; }
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 1; }
  const yPad = (yMax - yMin) > 0 ? (yMax - yMin) * 0.08 : 0.1;
  yMin -= yPad; yMax += yPad;
  const sx = x => padL + ((x - xMin) / (xMax - xMin)) * plotW;
  const sy = y => padT + (1 - (y - yMin) / (yMax - yMin)) * plotH;
  const yTicks = [yMin, 0.5 * (yMin + yMax), yMax];
  const xTicks = [xMin, xMin + 0.25 * (xMax - xMin), xMin + 0.5 * (xMax - xMin), xMin + 0.75 * (xMax - xMin), xMax];
  const grid = yTicks.map(yv => `<line x1="${padL}" y1="${sy(yv).toFixed(1)}" x2="${W - padR}" y2="${sy(yv).toFixed(1)}" stroke="#e3e9e5" stroke-dasharray="3 3"></line><text x="${padL - 8}" y="${(sy(yv) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#5e7369">${escape(formatEng(yv))}</text>`).join('')
    + xTicks.map(xv => `<text x="${sx(xv).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="#5e7369">${escape(formatEng(xv, 's'))}</text>`).join('');
  const lines = traces.map((tr, idx) => {
    const color = WF_COLORS[idx % WF_COLORS.length];
    const step = Math.max(1, Math.floor(tr.x.length / 500));
    const pts = [];
    for (let i = 0; i < tr.x.length; i += step) pts.push(`${sx(tr.x[i]).toFixed(1)},${sy(tr.y[i]).toFixed(1)}`);
    return `<polyline points="${pts.join(' ')}" fill="none" stroke="${color}" stroke-width="1.8" stroke-linejoin="round"></polyline>`;
  }).join('');
  const legend = traces.map((tr, idx) => `<span class="wf-legend-item"><i style="background:${WF_COLORS[idx % WF_COLORS.length]}"></i>${escape(tr.label)}</span>`).join('');
  const rows = traces.map((tr, idx) => `<tr><td><i class="wf-dot-inline" style="background:${WF_COLORS[idx % WF_COLORS.length]}"></i><strong>${escape(tr.label)}</strong></td><td>${escape(formatEng(tr.metrics?.min, 'V'))}</td><td>${escape(formatEng(tr.metrics?.max, 'V'))}</td><td>${escape(formatEng(tr.metrics?.final_value, 'V'))}</td><td>${escape(formatEng(tr.metrics?.rise_time, 's'))}</td><td>${escape(formatEng(tr.metrics?.settling_time, 's'))}</td><td>${tr.metrics?.overshoot_pct !== null && tr.metrics?.overshoot_pct !== undefined ? tr.metrics.overshoot_pct.toFixed(2) + '%' : '—'}</td></tr>`).join('');
  return `<div class="wf-plot-card"><div class="wf-legend">${legend}</div><svg class="wf-svg" viewBox="0 0 ${W} ${H}"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="#ffffff" stroke="#d8e2dc"></rect>${grid}${lines}</svg><div class="direct-rec-table-wrap"><table class="direct-rec-table"><thead><tr><th>Corner / Run</th><th>Vmin</th><th>Vmax</th><th>稳态终值</th><th>上升时间</th><th>建立时间 (2%)</th><th>过冲</th></tr></thead><tbody>${rows}</tbody></table></div></div>`;
}

function renderWaveformSvg(q, {interactive = false, height = 250} = {}) {
  if (!q || !q.signals) return '';
  const sigNames = Object.keys(q.signals);
  if (!sigNames.length) return '';
  const W = 760, H = height, padL = 66, padR = 18, padT = 18, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const xMin = Number(q.sweep?.min ?? 0);
  const xMax = Number(q.sweep?.max ?? 1);
  const xSpan = xMax > xMin ? (xMax - xMin) : 1;
  let yMin = Infinity, yMax = -Infinity;
  const toNum = v => (v && typeof v === 'object' ? Number(v.mag ?? v.real ?? 0) : Number(v));
  for (const name of sigNames) {
    const s = q.signals[name];
    if (Number.isFinite(s.min)) yMin = Math.min(yMin, s.min);
    if (Number.isFinite(s.max)) yMax = Math.max(yMax, s.max);
    for (const v of (s.values || [])) {
      const nv = toNum(v);
      if (Number.isFinite(nv)) { yMin = Math.min(yMin, nv); yMax = Math.max(yMax, nv); }
    }
  }
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) { yMin = 0; yMax = 1; }
  const yPad = (yMax - yMin) > 0 ? (yMax - yMin) * 0.08 : 0.1;
  yMin -= yPad; yMax += yPad;
  const ySpan = yMax - yMin;
  const sx = x => padL + ((x - xMin) / xSpan) * plotW;
  const sy = y => padT + (1 - (y - yMin) / ySpan) * plotH;

  let shapes = '';
  sigNames.forEach((name, idx) => {
    const color = WF_COLORS[idx % WF_COLORS.length];
    const s = q.signals[name];
    if (!q.exact && q.envelopes?.[name]?.length) {
      const envs = q.envelopes[name];
      const upper = envs.map(b => `${sx(0.5 * (b.t0 + b.t1)).toFixed(1)},${sy(b.max).toFixed(1)}`);
      const lower = [...envs].reverse().map(b => `${sx(0.5 * (b.t0 + b.t1)).toFixed(1)},${sy(b.min).toFixed(1)}`);
      shapes += `<polygon points="${upper.concat(lower).join(' ')}" fill="${color}" fill-opacity="0.20" stroke="none"></polygon>`;
      const xs = s.x || [], ys = s.values || [];
      if (xs.length) {
        const pts = xs.map((x, i) => `${sx(x).toFixed(1)},${sy(toNum(ys[i])).toFixed(1)}`).join(' ');
        shapes += `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.35" stroke-linejoin="round"></polyline>`;
      }
    } else {
      const xs = q.x || s.x || [], ys = s.values || [];
      if (xs.length) {
        const pts = xs.map((x, i) => `${sx(x).toFixed(1)},${sy(toNum(ys[i])).toFixed(1)}`).join(' ');
        shapes += `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.7" stroke-linejoin="round"></polyline>`;
        if (xs.length <= 160) {
          shapes += xs.map((x, i) => `<circle cx="${sx(x).toFixed(1)}" cy="${sy(toNum(ys[i])).toFixed(1)}" r="2.2" fill="${color}"></circle>`).join('');
        }
      }
    }
  });

  const unit = q.sweep?.unit || '';
  const yTicks = [yMin, 0.5 * (yMin + yMax), yMax];
  const xTicks = [xMin, xMin + 0.25 * xSpan, xMin + 0.5 * xSpan, xMin + 0.75 * xSpan, xMax];
  const grid = yTicks.map(yv => `<line x1="${padL}" y1="${sy(yv).toFixed(1)}" x2="${W - padR}" y2="${sy(yv).toFixed(1)}" stroke="#e3e9e5" stroke-dasharray="3 3"></line><text x="${padL - 8}" y="${(sy(yv) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#5e7369">${escape(formatEng(yv))}</text>`).join('')
    + xTicks.map(xv => `<line x1="${sx(xv).toFixed(1)}" y1="${padT}" x2="${sx(xv).toFixed(1)}" y2="${H - padB}" stroke="#edf2ee"></line><text x="${sx(xv).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="#5e7369">${escape(formatEng(xv, unit))}</text>`).join('');

  let cursorOverlay = '';
  if (interactive) {
    const drawCur = (cx, color, lbl) => {
      if (cx === null || cx === undefined || !Number.isFinite(cx) || cx < xMin || cx > xMax) return '';
      const px = sx(cx).toFixed(1);
      return `<line x1="${px}" y1="${padT}" x2="${px}" y2="${H - padB}" stroke="${color}" stroke-width="1.6" stroke-dasharray="4 3"></line><rect x="${(Number(px) - 9).toFixed(1)}" y="${padT + 2}" width="18" height="15" rx="3" fill="${color}"></rect><text x="${px}" y="${padT + 13}" text-anchor="middle" font-size="10" font-weight="700" fill="#ffffff">${lbl}</text>`;
    };
    cursorOverlay = drawCur(directState.wfCursorA, '#d97706', 'A') + drawCur(directState.wfCursorB, '#7c3aed', 'B');
  }
  const legend = sigNames.map((name, idx) => `<span class="wf-legend-item"><i style="background:${WF_COLORS[idx % WF_COLORS.length]}"></i>${escape(name)}</span>`).join('');
  return `<div class="wf-legend">${legend}</div><svg class="wf-svg ${interactive ? (directState.wfToolMode === 'cursor' ? 'wf-clickable' : 'wf-zoomable') : ''}" viewBox="0 0 ${W} ${H}" ${interactive ? `data-wf-zoom-svg="1" data-xmin="${xMin}" data-xmax="${xMax}" data-padl="${padL}" data-padr="${padR}" data-w="${W}"` : ''}><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="#ffffff" stroke="#d8e2dc"></rect>${grid}${shapes}${cursorOverlay}${interactive ? '<rect class="wf-zoom-brush" x="0" y="' + padT + '" width="0" height="' + plotH + '" hidden></rect>' : ''}</svg>`;
}

function renderCycleTrendSvg(cData) {
  const rows = cData?.cycle_metrics || [];
  if (!rows.length) return '';
  const W = 760, H = 165, padL = 66, padR = 18, padT = 18, padB = 30;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  const sig = cData.worst_signal;
  const metric = cData.worst_metric;
  const vals = rows.map(r => {
    if (metric === 'period_deviation') return r.duration;
    const m = r.signals?.[sig] || {};
    if (metric === 'max_value' || metric === 'overshoot') return m.max;
    if (metric === 'min_value') return m.min;
    return m.peak_to_peak;
  });
  const finite = vals.filter(v => Number.isFinite(v));
  if (!finite.length) return '';
  let yMin = Math.min(...finite), yMax = Math.max(...finite);
  const yPad = (yMax - yMin) > 0 ? (yMax - yMin) * 0.12 : 0.05;
  yMin -= yPad; yMax += yPad;
  const n = rows.length;
  const sx = i => padL + (n > 1 ? (i / (n - 1)) * plotW : plotW * 0.5);
  const sy = y => padT + (1 - (y - yMin) / (yMax - yMin)) * plotH;

  // For >600 cycles, decimate polyline points cleanly while preserving exact worst & selected markers
  const step = Math.max(1, Math.floor(n / 400));
  const polyPts = [];
  for (let i = 0; i < n; i += step) {
    if (Number.isFinite(vals[i])) polyPts.push(`${sx(i).toFixed(1)},${sy(vals[i]).toFixed(1)}`);
  }
  const wi = cData.worst_cycle_index;
  if (Number.isFinite(vals[wi])) {
    // Ensure worst point is visibly spiked on the curve too
    const insertIdx = Math.min(polyPts.length, Math.floor(wi / step) + 1);
    polyPts.splice(insertIdx, 0, `${sx(wi).toFixed(1)},${sy(vals[wi]).toFixed(1)}`);
  }
  const si = directState.wfSelectedCycle;
  const metricLabel = {
    peak_to_peak: `${sig} 峰峰值 Vpp`,
    max_value: `${sig} 周期最大值`,
    min_value: `${sig} 周期最小值`,
    overshoot: `${sig} 过冲峰值`,
    period_deviation: '周期时长 ΔT',
  }[metric] || metric;
  const yTicks = [yMin, 0.5 * (yMin + yMax), yMax];
  const grid = yTicks.map(yv => `<line x1="${padL}" y1="${sy(yv).toFixed(1)}" x2="${W - padR}" y2="${sy(yv).toFixed(1)}" stroke="#e3e9e5" stroke-dasharray="3 3"></line><text x="${padL - 8}" y="${(sy(yv) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#5e7369">${escape(formatEng(yv))}</text>`).join('');
  const xMarks = [0, Math.floor((n - 1) * 0.25), Math.floor((n - 1) * 0.5), Math.floor((n - 1) * 0.75), n - 1]
    .map(i => `<text x="${sx(i).toFixed(1)}" y="${H - 10}" text-anchor="middle" font-size="10" fill="#5e7369">#${i}</text>`).join('');
  const worstDot = Number.isFinite(vals[wi])
    ? `<circle cx="${sx(wi).toFixed(1)}" cy="${sy(vals[wi]).toFixed(1)}" r="6" fill="#dc2626" fill-opacity="0.22" stroke="#dc2626" stroke-width="2"></circle><text x="${Math.min(W - padR - 46, Math.max(padL + 46, sx(wi))).toFixed(1)}" y="${Math.max(padT + 12, sy(vals[wi]) - 9).toFixed(1)}" text-anchor="middle" font-size="10" font-weight="700" fill="#b91c1c">Worst #${wi}</text>`
    : '';
  const selDot = (Number.isInteger(si) && si >= 0 && si < n && Number.isFinite(vals[si]))
    ? `<circle cx="${sx(si).toFixed(1)}" cy="${sy(vals[si]).toFixed(1)}" r="5" fill="#2563eb" fill-opacity="0.25" stroke="#2563eb" stroke-width="2"></circle>`
    : '';

  return `<p class="subtle-note"><strong>逐周期趋势图（${escape(metricLabel)} · 共 ${n} 个周期）</strong>：点击图中任意周期位置，立即无损钻取该周期内部波形。</p><svg class="wf-svg wf-clickable" viewBox="0 0 ${W} ${H}" data-wf-trend-svg="1" data-count="${n}" data-padl="${padL}" data-padr="${padR}" data-w="${W}"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="#ffffff" stroke="#d8e2dc"></rect>${grid}${xMarks}<polyline points="${polyPts.join(' ')}" fill="none" stroke="#1f6f54" stroke-width="1.5"></polyline>${worstDot}${selDot}</svg>`;
}

function renderOverlaySvg(cData) {
  const traces = cData?.overlay?.cycles || [];
  if (!traces.length) return '<p class="subtle-note">无多周期叠画数据。</p>';
  const W = 760, H = 230, padL = 66, padR = 18, padT = 18, padB = 34;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  let xMax = 0, yMin = Infinity, yMax = -Infinity;
  for (const tr of traces) {
    for (const t of tr.tau) if (t > xMax) xMax = t;
    for (const v of tr.values) if (Number.isFinite(v)) { yMin = Math.min(yMin, v); yMax = Math.max(yMax, v); }
  }
  if (xMax <= 0) xMax = 1;
  const yPad = (yMax - yMin) > 0 ? (yMax - yMin) * 0.08 : 0.1;
  yMin -= yPad; yMax += yPad;
  const sx = x => padL + (x / xMax) * plotW;
  const sy = y => padT + (1 - (y - yMin) / (yMax - yMin)) * plotH;
  const normal = traces.filter(t => !t.is_worst).map(tr => `<polyline points="${tr.tau.map((x, i) => `${sx(x).toFixed(1)},${sy(tr.values[i]).toFixed(1)}`).join(' ')}" fill="none" stroke="#1f6f54" stroke-opacity="0.35" stroke-width="1.4"></polyline>`).join('');
  const worst = traces.filter(t => t.is_worst).map(tr => `<polyline points="${tr.tau.map((x, i) => `${sx(x).toFixed(1)},${sy(tr.values[i]).toFixed(1)}`).join(' ')}" fill="none" stroke="#dc2626" stroke-width="2.2"></polyline>`).join('');
  const unit = cData.sweep_unit || 's';
  const yTicks = [yMin, 0.5 * (yMin + yMax), yMax];
  const xTicks = [0, 0.25 * xMax, 0.5 * xMax, 0.75 * xMax, xMax];
  const grid = yTicks.map(yv => `<line x1="${padL}" y1="${sy(yv).toFixed(1)}" x2="${W - padR}" y2="${sy(yv).toFixed(1)}" stroke="#e3e9e5" stroke-dasharray="3 3"></line><text x="${padL - 8}" y="${(sy(yv) + 4).toFixed(1)}" text-anchor="end" font-size="10" fill="#5e7369">${escape(formatEng(yv))}</text>`).join('')
    + xTicks.map(xv => `<text x="${sx(xv).toFixed(1)}" y="${H - 12}" text-anchor="middle" font-size="10" fill="#5e7369">+${escape(formatEng(xv, unit))}</text>`).join('');
  return `<div class="wf-legend"><span class="wf-legend-item"><i style="background:#1f6f54"></i>稳态周期叠画 (${traces.filter(t => !t.is_worst).length} 周期)</span><span class="wf-legend-item"><i style="background:#dc2626"></i>最差异常周期 (#${cData.worst_cycle_index})</span></div><svg class="wf-svg" viewBox="0 0 ${W} ${H}"><rect x="${padL}" y="${padT}" width="${plotW}" height="${plotH}" fill="#ffffff" stroke="#d8e2dc"></rect>${grid}${normal}${worst}</svg>`;
}

function directWaveformPanel(run) {
  const pub = isPublicDemo();
  const datasets = directState.wfIndex?.datasets || [];
  const ds = currentWfDatasetMeta();
  const hasSkippedRaw = (run?.collection?.skipped_files || []).some(f => String(f.name || '').startsWith('results.raw/'));
  const q = directState.wfQuery;
  const c = directState.wfCycles;

  let body = `<div class="tut-tip-strip"><span><strong>3 步上手：</strong></span><span>① 选信号或点「加载 500 周期演示」</span><span>→</span><span>② <strong>在图上横向拖拽框选</strong>自动切 100% 无损原始点</span><span>→</span><span>③ 点下方趋势图任意点钻取单周期（自动标出 #317 毛刺）</span></div>`;
  body += `<div class="wf-toolbar-top"><p class="subtle-note">大文件原生保留在远端服务器，仅按需读取选定信号与时间窗口；全局预览采用 <strong>Min-Max 包络</strong>（绝不丢毛刺），放大或单周期切片自动切为 <strong>100% 无损原始点</strong>。</p><div class="direct-actions"><button type="button" class="button primary small" data-action="direct-demo-wf" ${directState.busy || directState.wfBusy ? 'disabled' : ''}>加载 500 周期 PSF Binary 演示波形（含 #317 毛刺）</button>${run && !pub ? `<button type="button" class="button secondary small" data-action="direct-wf-refresh-remote" data-id="${escape(run.run_id)}" ${directState.wfBusy ? 'disabled' : ''}>${hasSkippedRaw ? '扫描远端未下载的大波形' : '刷新波形索引'}</button>` : ''}</div></div>`;

  if (directState.wfError) {
    body += `<p class="error-text" role="alert">${escape(directState.wfError)}</p>`;
  }

  if (!run || !datasets.length) {
    body += `<p class="subtle-note">${run ? '当前选中的任务暂无波形数据集。点击上方绿色按钮可一键生成并载入 500 周期 PSF Binary 演示波形。' : '点击上方绿色按钮一键体验 500 周期（20,000 点）PSF Binary 演示波形。'}</p>`;
    return `<section class="panel direct-panel direct-wf-panel"><div class="section-title"><h2>二进制大波形查看器与周期切片（PSF Binary / PSFXL / ASCII）</h2><span class="chip">COMPUTE-NEAR-DATA</span></div>${body}</section>`;
  }

  const formatChip = chip(String(ds.format || 'unknown').toUpperCase(), ds.format === 'psfbin' || ds.format === 'psfxl' ? 'blue' : '');
  const srcChip = chip(ds.source === 'remote_in_place' ? '远端原位查询（零全量下载）' : pub ? '浏览器内合成二进制波形' : '本地已收集', ds.source === 'remote_in_place' ? 'amber' : 'green');
  const sizeKb = (Number(ds.bytes || 0) / 1024).toFixed(1);
  const availSignals = ds.signals || [];

  body += `<div class="wf-meta-bar">${formatChip}${srcChip}<span class="subtle-note">数据集：<code>${escape(ds.dataset)}</code> · ${sizeKb} KiB · 总采样点 <strong>${escape(ds.sweep?.count ?? 0)}</strong> · 范围 ${escape(formatEng(ds.sweep?.min, ds.sweep?.unit || ''))} ~ ${escape(formatEng(ds.sweep?.max, ds.sweep?.unit || ''))}</span></div>`;

  body += `<div class="wf-signal-box"><strong>选择信号：</strong>${availSignals.map(s => `<label class="wf-sig-pill"><input type="checkbox" data-wf-signal="${escape(s.name)}" ${directState.wfSignals.includes(s.name) ? 'checked' : ''}> ${escape(s.name)}${s.unit ? ` (${escape(s.unit)})` : ''}</label>`).join('')}</div>`;

  body += `<div class="direct-actions"><button type="button" class="button primary small" data-action="direct-wf-query" ${directState.wfBusy || !directState.wfSignals.length ? 'disabled' : ''}>${directState.wfBusy ? '查询中…' : '查询 / 刷新波形'}</button><div class="wf-mode-switch"><button type="button" class="wf-tab ${directState.wfToolMode !== 'cursor' ? 'active' : ''}" data-action="direct-wf-mode" data-mode="zoom">🔍 拖拽缩放</button><button type="button" class="wf-tab ${directState.wfToolMode === 'cursor' ? 'active' : ''}" data-action="direct-wf-mode" data-mode="cursor">📏 双游标卡尺 A/B</button></div><button type="button" class="button secondary small" data-action="direct-wf-zoom-in" ${directState.wfBusy || !q ? 'disabled' : ''}>放大 2×</button><button type="button" class="button secondary small" data-action="direct-wf-zoom-out" ${directState.wfBusy || !q ? 'disabled' : ''}>缩小 2×</button><button type="button" class="button secondary small" data-action="direct-wf-pan-left" ${directState.wfBusy || !q ? 'disabled' : ''}>← 左移</button><button type="button" class="button secondary small" data-action="direct-wf-pan-right" ${directState.wfBusy || !q ? 'disabled' : ''}>右移 →</button><button type="button" class="button secondary small" data-action="direct-wf-reset" ${directState.wfBusy || !q ? 'disabled' : ''}>重置全范围</button><button type="button" class="button primary small" data-action="direct-wf-measure" ${directState.wfBusy || !directState.wfSignals.length ? 'disabled' : ''}>📐 一键无损量测</button><button type="button" class="button secondary small" data-action="direct-wf-export-csv" ${!q ? 'disabled' : ''}>↓ 导出 CSV</button><button type="button" class="button secondary small" data-action="direct-wf-export-svg" ${!q ? 'disabled' : ''}>↓ 导出 SVG</button></div>`;

  body += `<details class="host-form-details"><summary>精确窗口与数据集参数（支持直接拖拽图面缩放，无需手输）</summary><div class="direct-grid wf-controls"><label>波形数据集<select id="wf-dataset">${datasets.map(d => `<option value="${escape(d.dataset)}" ${d.dataset === ds.dataset ? 'selected' : ''}>${escape(d.dataset)} (${escape(d.format)} · ${d.sweep?.count ?? 0} pts)</option>`).join('')}</select></label><label>窗口起点 (${escape(ds.sweep?.unit || 's')})<input id="wf-xmin" value="${escape(directState.wfWindow.xMin)}" placeholder="${escape(String(ds.sweep?.min ?? ''))}"></label><label>窗口终点 (${escape(ds.sweep?.unit || 's')})<input id="wf-xmax" value="${escape(directState.wfWindow.xMax)}" placeholder="${escape(String(ds.sweep?.max ?? ''))}"></label><label>最大预览点数<input id="wf-maxpts" type="number" min="64" max="20000" value="${escape(directState.wfMaxPoints)}"></label></div></details>`;

  if (q) {
    const modeBanner = q.exact
      ? `<div class="wf-mode-banner exact">${chip('100% 原始无损点 (exact_window)', 'green')}<span>当前窗口共 <strong>${q.sweep.window_count}</strong> 个原始采样点，已无损返回（<code>measurement_safe: true</code>，可直接用于精确量测）。${directState.wfToolMode === 'cursor' ? '当前处于游标模式：点击图面放置 A/B 卡尺。' : '继续横向拖拽可进一步放大。'}</span></div>`
      : `<div class="wf-mode-banner preview">${chip('Min-Max 包络预览 (downsampled_preview)', 'amber')}<span>当前窗口共 <strong>${q.sweep.window_count}</strong> 个原始点，已使用 <strong>${q.downsampling?.buckets || 0}</strong> 桶流式 Min-Max 包络（完整保留所有毛刺尖峰，<code>measurement_safe: false</code>）。<strong>在下方图上横向拖拽框选</strong>或点「放大 2×」将自动切换为 100% 无损原始点；点击「📐 一键无损量测」将直接请求无损原始采样进行精确计算。</span></div>`;
    body += `<div class="wf-plot-card">${modeBanner}${renderCursorReadoutBar(q)}${renderWaveformSvg(q, {interactive: true})}</div>`;
  }
  if (directState.wfMeasure) {
    body += renderAnalogMetricsCard(directState.wfMeasure);
  }

  // Multi-Corner / Multi-Run Overlay Comparison Sub-Panel
  body += `<div class="wf-cycle-card"><div class="section-title"><h3>多 Corner / 多任务同图叠画对比（Multi-Corner Overlay）</h3><span class="chip">PVT OVERLAY</span></div><p class="subtle-note">将多个工艺角（例如慢角 <code>ss</code>、典型角 <code>tt</code>、快角 <code>ff</code>）的 <code>v(out)</code> 叠在同一张图上，直观对比上升时间、建立时间与过冲差异。</p><div class="direct-actions"><button type="button" class="button secondary small" data-action="direct-wf-compare-corners" ${directState.wfBusy ? 'disabled' : ''}>${directState.wfBusy ? '加载对比中…' : '📊 一键叠画对比 tt / ss / ff 工艺角'}</button>${directState.wfCompare ? '<button type="button" class="button secondary small" data-action="direct-wf-clear-compare">收起对比图</button>' : ''}</div>${directState.wfCompare ? renderCompareOverlaySvg(directState.wfCompare) : ''}</div>`;

  // Cycle Slicer & Drill-Down Sub-Panel
  body += `<div class="wf-cycle-card"><div class="section-title"><h3>多周期切片分析（Cycle Slicer · 逐周期趋势 + 自动抓最差毛刺 + 单周期无损钻取）</h3><span class="chip">CYCLE SLICER</span></div><p class="subtle-note">面对数百至上千个周期的长瞬态仿真，自动逐周期统计极值/峰峰值/过冲，标出最差异常周期并支持点击任意周期看其 100% 无损内部波形。</p><div class="direct-grid"><label>时钟边沿信号（推荐）<select id="wf-clock"><option value="">（不使用时钟，改用固定周期 T）</option>${availSignals.map(s => `<option value="${escape(s.name)}" ${s.name === directState.wfClock ? 'selected' : ''}>${escape(s.name)}</option>`).join('')}</select></label><label>固定周期 T（无时钟时填写）<input id="wf-period" value="${escape(directState.wfPeriod)}" placeholder="例如 1e-8" ${directState.wfClock ? 'disabled' : ''}></label><label>最差周期判定指标<select id="wf-worst-metric"><option value="peak_to_peak" ${directState.wfWorstMetric === 'peak_to_peak' ? 'selected' : ''}>峰峰值最大 (peak_to_peak)</option><option value="max_value" ${directState.wfWorstMetric === 'max_value' ? 'selected' : ''}>周期峰值最高 (max_value)</option><option value="min_value" ${directState.wfWorstMetric === 'min_value' ? 'selected' : ''}>周期谷值最低 (min_value)</option><option value="overshoot" ${directState.wfWorstMetric === 'overshoot' ? 'selected' : ''}>相对稳态过冲最大 (overshoot)</option><option value="period_deviation" ${directState.wfWorstMetric === 'period_deviation' ? 'selected' : ''}>周期时长偏差最大 (period_deviation)</option></select></label><label>指标评估信号<select id="wf-worst-signal">${(directState.wfSignals.length ? directState.wfSignals : availSignals.map(s => s.name)).map(name => `<option value="${escape(name)}" ${name === directState.wfWorstSignal ? 'selected' : ''}>${escape(name)}</option>`).join('')}</select></label></div><div class="direct-actions"><button type="button" class="button primary small" data-action="direct-wf-cycles" ${directState.wfBusy || !directState.wfSignals.length ? 'disabled' : ''}>${directState.wfBusy ? '分析中…' : '执行周期切片分析'}</button>${c ? `<div class="wf-jump-box"><input id="wf-jump-cycle" type="number" min="0" max="${Math.max(0, c.cycle_count - 1)}" value="${escape(directState.wfJumpCycle)}" placeholder="输入周期号 0~${Math.max(0, c.cycle_count - 1)}"><button type="button" class="button secondary small" data-action="direct-wf-jump-cycle" ${directState.wfBusy ? 'disabled' : ''}>钻取该周期</button></div>` : ''}</div>`;

  if (c) {
    const det = c.detection?.basis === 'clock_signal'
      ? `时钟 <code>${escape(c.detection.clock_signal)}</code> ${escape(c.detection.edge)} 边沿 (阈值 ${escape(formatEng(c.detection.threshold, 'V'))})`
      : `固定周期 ${escape(formatEng(c.detection?.period, c.sweep_unit || 's'))}`;
    body += `<div class="wf-cycle-summary">${chip(`共 ${c.cycle_count} 个周期`, 'blue')}${chip(`最差异常周期：#${c.worst_cycle_index}`, 'amber')}<span class="subtle-note">切片依据：${det} · 评估信号：<code>${escape(c.worst_signal)}</code></span></div>`;
    body += renderCycleTrendSvg(c);

    const tabs = [
      ['worst_case', `最差异常周期 (#${c.worst_cycle_index})`],
      ['first', '起始周期 (#0)'],
      ['steady_last', `稳态末周期 (#${Math.max(0, c.cycle_count - 1)})`],
      ['overlay', '多周期叠画 (Eye Overlay)'],
    ];
    if (c.key_cycles?.selected) {
      tabs.push(['selected', `已钻取周期 (#${c.key_cycles.selected.cycle_index})`]);
    }
    body += `<div class="wf-tabs">${tabs.map(([k, label]) => `<button type="button" class="wf-tab ${directState.wfCycleTab === k ? 'active' : ''}" data-action="direct-wf-tab" data-tab="${k}">${escape(label)}</button>`).join('')}</div>`;

    if (directState.wfCycleTab === 'overlay') {
      body += `<div class="wf-plot-card">${renderOverlaySvg(c)}</div>`;
    } else {
      const kc = c.key_cycles?.[directState.wfCycleTab] || c.key_cycles?.worst_case;
      if (kc?.waveform) {
        const m = kc.metrics?.signals?.[c.worst_signal] || {};
        body += `<div class="wf-plot-card"><div class="wf-mode-banner exact">${chip(kc.exact ? '单周期 100% 无损波形 (exact_cycle)' : '周期预览', kc.exact ? 'green' : 'amber')}<span>周期 <strong>#${kc.cycle_index}</strong> · 时间 [${escape(formatEng(kc.t_start, c.sweep_unit || 's'))}, ${escape(formatEng(kc.t_end, c.sweep_unit || 's'))}] · 原始点数 ${kc.waveform.sweep?.window_count ?? 0} · <code>${escape(c.worst_signal)}</code> Vmin=${escape(formatEng(m.min, 'V'))} / Vmax=${escape(formatEng(m.max, 'V'))} / Vpp=${escape(formatEng(m.peak_to_peak, 'V'))}</span></div>${renderWaveformSvg(kc.waveform, {interactive: false, height: 225})}</div>`;
      }
    }
  }
  body += '</div>';

  return `<section class="panel direct-panel direct-wf-panel"><div class="section-title"><h2>二进制大波形查看器与周期切片（PSF Binary / PSFXL / ASCII）</h2><span class="chip">COMPUTE-NEAR-DATA</span></div>${body}</section>`;
}

async function handleDirectClick(event) {
  const button = event.target.closest('button[data-action^="direct-"]');
  if (!button) return;
  const action = button.dataset.action.slice(7);
  const id = button.dataset.id;
  if (action === 'tab') {
    const nextTab = button.dataset.tab || 'waveforms';
    directState.activeTab = nextTab;
    if (nextTab === 'waveforms' && !directState.wfIndex?.datasets?.length) {
      const wfRun = directState.runs.find(r => r.run_id === 'demo-psfbin-500c');
      if (wfRun) {
        directState.selectedId = wfRun.run_id;
        await refreshDirect();
        return;
      }
    }
    render();
    if (nextTab === 'recovery' && !isPublicDemo()) {
      void refreshWatchScript({force: false});
    }
    if (nextTab === 'waveforms' && directState.wfIndex?.datasets?.length && !directState.wfQuery) {
      await runWaveformQuery();
      if (directState.wfClock || directState.wfPeriod) await runWaveformCycles();
    }
    return;
  }
  if (action === 'use-placement') {
    directDraft.target_mode = 'host';
    directDraft.host_id = id;
    directDraft.cpus = requestedCpus;
    directDraft.memory_gib = requestedMemory;
    directDraft.simulator = requestedSimulator;
    directState.activeTab = isPublicDemo() ? 'runs' : 'setup';
    location.hash = '#direct';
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
    if (isPublicDemo()) {
      if (directState.activeTab !== 'runs') directState.activeTab = 'runs';
      await refreshDirect();
    } else {
      overviewState.selectedRunId = id;
      location.hash = '#overview';
      await refreshDirect();
    }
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
  if (action === 'demo-wf') {
    if (directState.busy || directState.wfBusy) return;
    directState.activeTab = 'waveforms';
    directState.wfBusy = true; directState.wfError = null; render();
    try {
      const res = await api('/api/direct/demo-waveform', {method: 'POST', body: {}});
      directState.selectedId = res.run.run_id;
      directState.wfIndex = res.waveforms;
      directState.wfBusy = false;
      await refreshDirect();
      syncWaveformSelection(true);
      await runWaveformQuery();
      await runWaveformCycles();
      toast('已生成 500 周期 PSF Binary 演示波形并自动定位周期 #317 的隐藏毛刺！');
    } catch (error) {
      directState.wfBusy = false;
      directState.wfError = error.message;
      toast(error.message);
      render();
    }
    return;
  }
  if (action === 'wf-refresh-remote') {
    if (!id || directState.wfBusy) return;
    directState.wfBusy = true; directState.wfError = null; render();
    try {
      directState.wfIndex = await api(`/api/direct/runs/${encodeURIComponent(id)}/waveforms?refresh_remote=1`);
      syncWaveformSelection(false);
      toast(`已刷新波形索引：发现 ${(directState.wfIndex.datasets || []).length} 个波形数据集。`);
    } catch (error) {
      directState.wfError = error.message;
      toast(error.message);
    } finally {
      directState.wfBusy = false; render();
    }
    return;
  }
  if (action === 'wf-query') { await runWaveformQuery(); return; }
  if (action === 'wf-mode') {
    directState.wfToolMode = button.dataset.mode === 'cursor' ? 'cursor' : 'zoom';
    render();
    return;
  }
  if (action === 'wf-clear-cursors') {
    directState.wfCursorA = null;
    directState.wfCursorB = null;
    directState.wfCursorNext = 'A';
    render();
    return;
  }
  if (action === 'wf-measure') {
    const runId = directState.selectedId;
    const ds = currentWfDatasetMeta();
    const sig = directState.wfSignals[0];
    if (!runId || !ds || !sig || directState.wfBusy) return;
    const body = {dataset: ds.dataset, signal: sig, tol_pct: 2.0};
    if (directState.wfWindow.xMin !== '' && Number.isFinite(Number(directState.wfWindow.xMin))) body.x_min = Number(directState.wfWindow.xMin);
    if (directState.wfWindow.xMax !== '' && Number.isFinite(Number(directState.wfWindow.xMax))) body.x_max = Number(directState.wfWindow.xMax);
    directState.wfBusy = true; directState.wfError = null; render();
    try {
      directState.wfMeasure = await api(`/api/direct/runs/${encodeURIComponent(runId)}/waveforms/measure`, {method: 'POST', body});
      toast(`已完成 ${sig} 无损模拟量测（共 ${directState.wfMeasure.sample_count} 点）。`);
    } catch (error) { directState.wfError = error.message; toast(error.message); }
    finally { directState.wfBusy = false; render(); }
    return;
  }
  if (action === 'wf-compare-corners') {
    if (directState.wfBusy) return;
    directState.wfBusy = true; directState.wfError = null; render();
    try {
      const targets = [
        {runId: 'demo-pvt-27-tt-1p2-27', label: 'TT · 1.20V · 27°C (典型角)'},
        {runId: 'demo-pvt-27-ss-1p08-125', label: 'SS · 1.08V · 125°C (慢角)'},
        {runId: 'demo-pvt-27-ff-1p32-m40', label: 'FF · 1.32V · -40°C (快角)'},
      ];
      // On local non-demo workspaces, compare up to 3 collected runs if available
      const traces = [];
      if (!isPublicDemo()) {
        const localRuns = directState.runs.filter(r => r.collection_phase === 'complete').slice(0, 3);
        for (const r of localRuns) {
          try {
            const idx = await api(`/api/direct/runs/${encodeURIComponent(r.run_id)}/waveforms?allow_remote=0`);
            const ds = idx.datasets?.[0];
            if (!ds) continue;
            const sig = ds.signals?.find(s => !/clk|clock/i.test(s.name))?.name || ds.signals?.[0]?.name;
            if (!sig) continue;
            const qRes = await api(`/api/direct/runs/${encodeURIComponent(r.run_id)}/waveforms/query`, {method: 'POST', body: {dataset: ds.dataset, signals: [sig], max_points: 2000, mode: 'exact'}});
            const mRes = await api(`/api/direct/runs/${encodeURIComponent(r.run_id)}/waveforms/measure`, {method: 'POST', body: {dataset: ds.dataset, signal: sig, tol_pct: 2.0}});
            traces.push({label: `${r.run_id} (${sig})`, x: qRes.x || [], y: qRes.signals[sig].values || [], metrics: mRes.metrics});
          } catch { /* skip unreadable run */ }
        }
      } else {
        for (const t of targets) {
          const qRes = await api(`/api/direct/runs/${encodeURIComponent(t.runId)}/waveforms/query`, {method: 'POST', body: {dataset: 'tran.tran.tran', signals: ['v(out)'], max_points: 2000, mode: 'exact'}});
          const mRes = await api(`/api/direct/runs/${encodeURIComponent(t.runId)}/waveforms/measure`, {method: 'POST', body: {dataset: 'tran.tran.tran', signal: 'v(out)', tol_pct: 2.0}});
          traces.push({label: t.label, x: qRes.x || [], y: qRes.signals['v(out)'].values || [], metrics: mRes.metrics});
        }
      }
      if (!traces.length) throw new Error('暂无可对比的已收集波形；可先加载演示波形或收集多个仿真任务。');
      directState.wfCompare = {traces};
      toast(`已同图叠画 ${traces.length} 条波形对比。`);
    } catch (error) { directState.wfError = error.message; toast(error.message); }
    finally { directState.wfBusy = false; render(); }
    return;
  }
  if (action === 'wf-clear-compare') {
    directState.wfCompare = null;
    render();
    return;
  }
  if (action === 'wf-export-csv' || action === 'wf-export-svg') {
    const q = directState.wfQuery;
    if (!q) return;
    if (action === 'wf-export-svg') {
      const svgEl = document.querySelector('svg[data-wf-zoom-svg="1"]');
      if (!svgEl) return;
      const blob = new Blob([`<?xml version="1.0" encoding="UTF-8"?>\n` + svgEl.outerHTML], {type: 'image/svg+xml;charset=utf-8'});
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a'); a.href = url; a.download = `${directState.selectedId || 'waveform'}.svg`;
      document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
      toast('已导出当前波形 SVG 矢量图。');
      return;
    }
    const sigNames = Object.keys(q.signals || {});
    const primaryXs = q.x || q.signals[sigNames[0]]?.x || [];
    const lines = [['sweep_' + (q.sweep?.name || 'time'), ...sigNames].join(',')];
    for (let i = 0; i < primaryXs.length; i++) {
      lines.push([primaryXs[i], ...sigNames.map(s => {
        const v = q.signals[s]?.values?.[i];
        return (v && typeof v === 'object') ? (v.mag ?? v.real ?? '') : (v ?? '');
      })].join(','));
    }
    const blob = new Blob([lines.join('\n') + '\n'], {type: 'text/csv;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a'); a.href = url; a.download = `${directState.selectedId || 'waveform'}.csv`;
    document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url);
    toast(`已导出波形 CSV（${primaryXs.length} 行）。`);
    return;
  }
  if (action === 'wf-reset') { await runWaveformQuery({xMin: '', xMax: ''}); return; }
  if (action === 'wf-zoom-in' || action === 'wf-zoom-out' || action === 'wf-pan-left' || action === 'wf-pan-right') {
    const sw = directState.wfQuery?.sweep;
    if (!sw || sw.min === null || sw.max === null) return;
    const fMin = Number(sw.full_min ?? sw.min), fMax = Number(sw.full_max ?? sw.max);
    let cMin = Number(sw.min), cMax = Number(sw.max);
    const span = Math.max(1e-18, cMax - cMin);
    if (action === 'wf-zoom-in') {
      const mid = 0.5 * (cMin + cMax);
      cMin = mid - span * 0.25; cMax = mid + span * 0.25;
    } else if (action === 'wf-zoom-out') {
      const mid = 0.5 * (cMin + cMax);
      cMin = Math.max(fMin, mid - span); cMax = Math.min(fMax, mid + span);
    } else if (action === 'wf-pan-left') {
      const shift = Math.min(span * 0.35, cMin - fMin);
      cMin -= shift; cMax -= shift;
    } else {
      const shift = Math.min(span * 0.35, fMax - cMax);
      cMin += shift; cMax += shift;
    }
    await runWaveformQuery({xMin: String(cMin), xMax: String(cMax)});
    return;
  }
  if (action === 'wf-cycles') { await runWaveformCycles(); return; }
  if (action === 'wf-jump-cycle') {
    const n = Number(directState.wfJumpCycle);
    if (!Number.isInteger(n) || n < 0) { toast('请输入有效的非负整数周期编号。'); return; }
    await runWaveformCycles(n);
    return;
  }
  if (action === 'wf-tab') {
    directState.wfCycleTab = button.dataset.tab || 'worst_case';
    render();
    return;
  }
  if (action === 'batch-demo') {
    if (directState.batchBusy) return;
    const kind = button.dataset.kind || 'pvt';
    directState.batchBusy = true; directState.batchError = null; render();
    try {
      const res = await api('/api/direct/batches/demo', {method: 'POST', body: {kind}});
      directState.selectedBatchId = res.batch.batch_id;
      toast(kind === 'pvt' ? '已加载 27-Corner PVT 演示矩阵（含 1 个慢角规格未达标与 1 个确认 OOM 样本）。' : '已加载 40 样本 Monte Carlo 演示（含 2 个尾部失配超标与 1 个显式保留的执行失败种子）。');
    } catch (error) {
      directState.batchError = error.message;
      toast(error.message);
    } finally {
      directState.batchBusy = false;
      await refreshDirect();
    }
    return;
  }
  if (action === 'batch-select') {
    directState.selectedBatchId = id;
    await refreshDirect();
    return;
  }
  if (action === 'batch-dispatch' || action === 'batch-refresh' || action === 'batch-cancel') {
    if (!id || directState.batchBusy) return;
    const op = action.slice(6);
    if (op === 'cancel' && !window.confirm(`确认取消批次 ${id} 中所有运行中及待派发的任务？`)) return;
    directState.batchBusy = true; directState.batchError = null; render();
    try {
      const body = op === 'refresh' ? {auto_collect: true, dispatch_more: true} : {};
      await api(`/api/direct/batches/${encodeURIComponent(id)}/${op}`, {method: 'POST', body});
      toast(`批量操作 ${op} 已完成。`);
    } catch (error) {
      directState.batchError = error.message;
      toast(error.message);
    } finally {
      directState.batchBusy = false;
      await refreshDirect();
    }
    return;
  }
  if (action === 'batch-download-md' || action === 'batch-download-csv') {
    const isCsv = action === 'batch-download-csv';
    const content = isCsv ? directState.batchDetail?.csv : directState.batchDetail?.markdown;
    if (!content) { toast('没有可导出的批量报告。'); return; }
    const blob = new Blob([content], {type: isCsv ? 'text/csv;charset=utf-8' : 'text/markdown;charset=utf-8'});
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url; link.download = `${id}-batch-summary.${isCsv ? 'csv' : 'md'}`;
    document.body.appendChild(link); link.click(); link.remove();
    URL.revokeObjectURL(url);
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
        <a class="button secondary" href="#overview">返回仿真总览</a>
      </div>
    </div></section>`;
}

function publicHostPage() {
  return heading(
    'SERVER POOL & LIVE SIMULATIONS',
    '服务器池资源与运行中仿真',
    '实时展示已连接服务器的 CPU、内存、磁盘占用与 SPICE License 余量。',
    `<div class="host-page-actions"><button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button><a class="button secondary" href="#quickstart">返回首页与连接</a></div>`,
  ) + `
    <div class="pool-kpi-grid">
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
    </div>
    <div class="empty" data-public-demo-info="hosts">
      <h2>尚未连接本机连接器</h2>
      <p>连接本机 SpiceOwl Connector 并在「首页与连接」接入 SSH 服务器后，这里会自动展示实时 CPU、内存、SPICE License 与运行中仿真。所有 SSH 密钥与配置始终留在本机。</p>
      <div class="direct-actions" style="justify-content:center">
        <button type="button" class="button primary" data-action="connector-open">🔌 连接本机连接器</button>
        <a class="button secondary" href="#quickstart">返回首页与连接 →</a>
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

