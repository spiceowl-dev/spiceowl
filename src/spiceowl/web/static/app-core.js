'use strict';
/* SpiceOwl Web — Core state, utilities, auth/connect bridge, and Quickstart wizard. */
const $ = (selector) => document.querySelector(selector);
const escape = (value) => String(value ?? '').replace(/[&<>"']/g, (c) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const title = (value) => String(value ?? 'unknown').replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
let state = {connections: [], runs: [], sessions: [], hosts: [], native_agents: [], questions: []};
let csrf = '';
let selectedSession = null;
let sessionView = null;
let selectedConnection = '';
let draftQuestion = 'Explain this run and suggest the next read-only check.';
let polling = false;
let submitting = false;
let toastTimer;
let routeEpoch = 0;
let placement = null, executionPlan = null, poolScanning = false;
let requestedCpus = 4, requestedMemory = 8, requestedSimulator = 'spectre';
let plannedKind = 'standalone', plannedReference = '', plannedHost = '';
let selectedQa = null, qaView = null;
const codexPanelState = {loaded: false, loading: false, busy: false, interrupting: false, status: null, error: null,
  backends: [], backendsLoaded: false, selectedBackend: '',
  connectMode: 'acp', mcpSetup: null, mcpLoaded: false, mcpBusy: false, mcpOpenUiInAgent: true, mcpPatchTimer: null,
  stream: null, streamState: 'idle', cursor: 0, statusCursor: 0, threads: [], selectedThread: null,
  approvals: new Map(), profile: '', model: '', reasoningEffort: '', draft: '', pending: null, pendingLoaded: false,
  models: [], defaultModel: '', modelsLoaded: false, authAccount: null, settingsOpen: false,
  permissionConfirmPending: false,
  turnStartedAt: null, turnTimer: null, lastTurnStatus: '', lastTurnDurationMs: null,
  uiPatchRevision: 0, uiPatchSyncing: false,
  historyTruncated: false, recoverySnapshot: null, recoveryConfirmed: false, recoveryAutoLoadedKey: null, evalReport: null, evalBusy: false};
const CODEX_PENDING_KEY = 'spiceowl.codex-pending';
const isStandaloneAgent = () => !isPublicDemo() && state.agent_channel?.mode === 'standalone';
let poolImportPreview = null;
let selectedHostIds = null;
let hostSelectionRevision = 0, planningBusy = false;
let live = {loaded: false, loading: false, enabled: false, projectId: '', runtime: null, error: null, busy: false, receipt: null};
let liveDraft = {configuration: '', source_commit: '', run_id: ''};
let directState = {
  loaded: false, loading: false, busy: false, runs: [], scopeReports: [], monitor: null,
  activeTab: '',
  agentLinkedRunId: '',
  quickLaunchNote: null, quickLaunchError: null,
  selectedId: null, detail: null, report: null, aiReport: null, lookup: null, error: null,
  directPollTimer: null, directPollInFlight: false, pendingRefresh: false,
  recoveryReports: [], selectedRecoveryId: null, recoveryDetail: null,
  recoveryQuery: '', recoveryOutcome: '', recoveryHistoryOpen: false,
  watchEvents: [], watchPolicy: null, watchAgentConnected: false, watchAgentState: 'disconnected',
  wfIndex: null, wfDataset: '', wfSignals: [], wfQuery: null,
  wfWindow: {xMin: '', xMax: ''}, wfMaxPoints: 1200,
  wfToolMode: 'zoom', wfCursorA: null, wfCursorB: null, wfCursorNext: 'A',
  wfMeasure: null, wfCompare: null,
  wfCycles: null, wfCycleTab: 'worst_case', wfClock: '', wfPeriod: '',
  wfWorstMetric: 'peak_to_peak', wfWorstSignal: '', wfSelectedCycle: null,
  wfJumpCycle: '', wfBusy: false, wfError: null,
  batches: [], selectedBatchId: null, batchDetail: null, batchMetric: '',
  batchBusy: false, batchError: null,
};
function createInitialWatchScriptState() {
  return {
    loaded: false,
    loading: false,
    saving: false,
    testing: false,
    aiBusy: false,
    script: null,
    draftCode: '',
    dirty: false,
    aiPrompt: '',
    testScenario: 'queue_timeout',
    testRunId: '',
    testLogExcerpt: '',
    testResult: null,
    error: null,
  };
}
let watchScriptState = createInitialWatchScriptState();
let watchScriptPendingForce = false;
function resetWatchScriptState() {
  watchScriptState = createInitialWatchScriptState();
  watchScriptPendingForce = false;
}
let overviewState = {
  project: '',
  testbench: '',
  status: '',
  query: '',
  selectedRunId: '',
};
const REPORT_MODE_STORAGE_KEY = 'spiceowl.report.mode';
function loadSavedReportMode() {
  try {
    if (typeof localStorage !== 'undefined') {
      const saved = localStorage.getItem(REPORT_MODE_STORAGE_KEY);
      if (saved === 'fast' || saved === 'deep') return saved;
    }
  } catch { /* ignore */ }
  return 'fast';
}
function setReportMode(mode) {
  const next = mode === 'deep' ? 'deep' : 'fast';
  reportModalState.mode = next;
  try {
    if (typeof localStorage !== 'undefined') {
      localStorage.setItem(REPORT_MODE_STORAGE_KEY, next);
    }
  } catch { /* ignore */ }
  return next;
}
function formatReportModeBadge(mode) {
  if (mode === 'fast') return '⚡ 快速报告';
  if (mode === 'deep') return '🎨 深度创作';
  if (mode === 'instant') return '📈 波形初稿';
  return '';
}
let reportModalState = {
  open: false,
  loading: false,
  generating: false,
  instantBusy: false,
  mode: loadSavedReportMode(),
  scope: 'run',
  runId: '',
  project: '',
  testbench: '',
  report: null,
  customPrompt: '',
  error: null,
};
let batchDraft = {
  batch_id: '', title: '', kind: 'pvt', corners: 'tt, ss, ff',
  voltages: '1.08, 1.20, 1.32', temps: '-40, 27, 125', voltage_param: 'vdd',
  mc_samples: 20, mc_base_seed: 1001, mc_variation: 'mismatch', max_concurrency: 4,
  spec_name: '', spec_signal: 'v(out)', spec_metric: 'max', spec_min: '', spec_max: '', spec_unit: 'V',
};
let wizardState = {
  loaded: false, loading: false, busy: false, status: null, demo: null,
  firstSim: null, lastProbe: null, error: null, tutorialStep: 1,
};
let hostLiveState = {
  loading: false,
  loaded: false,
  loadedAt: 0,
  hostSignature: '',
  observedAt: null,
  summary: null,
  mySimulations: [],
  licenses: null,
  byId: new Map(),
  error: null,
};
let wizardDraft = {
  alias_pick: '', host_id: '', label: '', ssh_target: '', expected_host: '', expected_user: '',
  simulator: 'spectre', simulator_executable: '', backend: 'ssh_direct', queue: '', partition: '',
  selected_host_id: '', template_id: 'spectre_rc_smoke', custom_netlist: '',
  remote_python: '/usr/bin/python3', remote_root: '.spiceowl-runs',
};
let directDraft = {
  run_key: '', target_mode: 'host', host_id: '', backend: 'ssh_direct', simulator: 'spectre',
  output_format: 'psfascii', cpus: 2, memory_gib: 8, wall_seconds: 3600,
  queue: '', project: '', job_group: '', partition: '', account: '', qos: '', exclusive: false,
  remote_python: '/usr/bin/python3', remote_root: '.spiceowl-runs', include_dirs: '',
  env_modules: '', env_scripts: '',
  netlist_text: '', lookup_key: '', allow_collect: true, recheck_resources: true,
  rec_enabled: false, rec_max_attempts: 2, rec_max_memory_gib: 64, rec_max_elapsed_min: 240,
  rec_retry_license: true, rec_license_backoff: 300, rec_retry_oom: true,
  rec_oom_multiplier: 2, rec_allow_relocate: true,
};
// Active circuit/project entry for Page 3 (reused directly from CircuitGit when invoked/embedded,
// or selected via SpiceOwl's CircuitGit-shared Library Manager in standalone mode).
let simSourceState = {
  origin: 'none', // none | template | local | ssh | circuitgit
  projectId: '',
  projectName: '',
  libraryId: '',
  libraryName: '',
  cellId: '',
  cellName: '',
  viewId: '',
  entryPath: '',
  fileName: '',
  sshTarget: '',
  sshHostId: '',
  remotePath: '',
  remoteDir: '',
  supportFiles: {},
  skipped: [],
  sourceCommit: '',
  returnUrl: '',
  fromSchematic: false,
  maestroApplied: false,
  maestroConfig: null,
  rnlApplied: false,
  rnlStats: null,
  serverEntryChecked: false,
  urlHandoffChecked: false,
};
let libMgrState = {
  tab: 'ssh', // ssh | local
  hostId: '',
  sshTarget: '',
  path: '~',
  cwd: '',
  parent: null,
  entries: [],
  cdsLibraries: [],
  virtuosoContext: null,
  includeMaestro: true,
  preserveRnl: true,
  selectedMaestroView: '',
  truncated: false,
  selectedPath: '',
  filter: '',
  includeDeps: true,
  busy: false,
  busyMessage: '',
  error: '',
  localBundle: null,
  localSelectedEntry: '',
  localError: '',
  localBusy: false,
};

// Reused directly from CircuitGit (web/studio/project-import.js) so local project/netlist
// import filtering, top-level entry scoring, and support-file bundling stay 100% consistent.
const CIRCUIT_EXTENSIONS = Object.freeze([
  '.scs', '.sp', '.spi', '.spice', '.cir', '.ckt', '.net',
  '.inc', '.va', '.vams', '.v', '.rnl', '.txt', '.cdl', '.mdl',
]);
const CIRCUIT_EXT_SET = new Set(CIRCUIT_EXTENSIONS);
const MAX_LOCAL_IMPORT_FILES = 48;
const MAX_SINGLE_IMPORT_BYTES = 1024 * 1024;
const MAX_BUNDLE_IMPORT_BYTES = 1400 * 1024;
const SENSITIVE_IMPORT_NAME = /^(?:\.|id_rsa|id_dsa|id_ecdsa|id_ed25519|authorized_keys$|known_hosts$|shadow$|passwd$)|(?:\.(?:key|pem|p12|pfx|jks|lic|ppk)$)|(?:secret|password|passwd|token|credential|license)/i;

function isCircuitFileName(name) {
  if (typeof name !== 'string' || !name) return false;
  const base = name.split('/').pop() || '';
  if (!base || SENSITIVE_IMPORT_NAME.test(base)) return false;
  const dot = base.lastIndexOf('.');
  if (dot < 0) return false;
  return CIRCUIT_EXT_SET.has(base.slice(dot).toLowerCase());
}

function normalizeRelativePath(raw) {
  if (typeof raw !== 'string') return null;
  const cleaned = raw.replace(/\\/g, '/').replace(/^\/+/, '').replace(/^\.\//, '');
  if (!cleaned || cleaned.length > 512 || /[\x00-\x1f\x7f]/.test(cleaned)) return null;
  const parts = cleaned.split('/').filter(Boolean);
  if (!parts.length || parts.some(p => p === '.' || p === '..' || SENSITIVE_IMPORT_NAME.test(p))) return null;
  return parts.join('/');
}

function scoreEntryCandidate(relPath) {
  const parts = String(relPath || '').split('/');
  const base = (parts[parts.length - 1] || '').toLowerCase();
  const depth = parts.length - 1;
  let score = Math.max(0, 40 - depth * 12);
  if (base.endsWith('.scs')) score += 28;
  else if (base.endsWith('.sp') || base.endsWith('.spice') || base.endsWith('.cir')) score += 22;
  else if (base.endsWith('.rnl')) score += 18;
  else if (base.endsWith('.net') || base.endsWith('.ckt') || base.endsWith('.cdl')) score += 14;
  else if (base.endsWith('.va') || base.endsWith('.vams')) score += 6;
  if (/^tb[_-]|[_-]tb\./i.test(base)) score += 18;
  if (/top|main|schematic/i.test(base)) score += 12;
  if (/model|corner|param|lib|inc|header/i.test(base)) score -= 14;
  return score;
}

function formatImportByteSize(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function prepareLocalImportFiles(entries) {
  const list = Array.isArray(entries) ? entries : [];
  const valid = [];
  const skipped = [];
  for (const item of list) {
    const rel = normalizeRelativePath(item?.path || item?.name || '');
    if (!rel) { skipped.push({path: String(item?.path || item?.name || ''), reason: 'invalid_or_sensitive_path'}); continue; }
    if (!isCircuitFileName(rel)) { skipped.push({path: rel, reason: 'unsupported_extension'}); continue; }
    if (typeof item?.text !== 'string') { skipped.push({path: rel, reason: 'not_text'}); continue; }
    const size = new TextEncoder().encode(item.text).byteLength;
    if (size === 0) { skipped.push({path: rel, reason: 'empty_file'}); continue; }
    if (size > MAX_SINGLE_IMPORT_BYTES) { skipped.push({path: rel, reason: 'exceeds_1mib'}); continue; }
    valid.push({path: rel, text: item.text, size});
  }
  if (!valid.length) throw new Error('未找到可导入的网表文件（支持 .scs / .sp / .spice / .cir / .va / .rnl / .txt，单文件 ≤ 1 MiB）。');
  const firstSegs = new Set(valid.map(f => (f.path.includes('/') ? f.path.split('/')[0] : '')));
  let projectName = '';
  let stripped = valid;
  if (firstSegs.size === 1) {
    const only = [...firstSegs][0];
    if (only) {
      projectName = only;
      stripped = valid.map(f => ({...f, path: f.path.slice(only.length + 1)}));
    }
  }
  const limited = stripped.slice(0, MAX_LOCAL_IMPORT_FILES);
  if (stripped.length > MAX_LOCAL_IMPORT_FILES) {
    for (const extra of stripped.slice(MAX_LOCAL_IMPORT_FILES)) skipped.push({path: extra.path, reason: 'file_count_limit'});
  }
  const candidates = [...limited].sort((a, b) => scoreEntryCandidate(b.path) - scoreEntryCandidate(a.path) || a.path.localeCompare(b.path));
  const filesByPath = Object.create(null);
  for (const row of limited) filesByPath[row.path] = row.text;
  const defaultEntry = candidates[0].path;
  if (!projectName) projectName = defaultEntry.split('/').pop().replace(/\.[^.]+$/, '') || defaultEntry;
  return {projectName, candidates: candidates.map(c => ({path: c.path, size: c.size})), defaultEntry, filesByPath, skipped};
}

function selectImportEntry({filesByPath, entryPath, projectName = ''}) {
  const cleanEntry = normalizeRelativePath(entryPath);
  if (!cleanEntry || !Object.prototype.hasOwnProperty.call(filesByPath || {}, cleanEntry)) {
    throw new Error('请选择有效的顶层入口网表文件。');
  }
  const text = filesByPath[cleanEntry];
  const fileName = cleanEntry.split('/').pop() || cleanEntry;
  const entryDir = cleanEntry.includes('/') ? cleanEntry.slice(0, cleanEntry.lastIndexOf('/')) : '';
  const supportFiles = {};
  let totalBytes = new TextEncoder().encode(text).byteLength;
  for (const [rel, content] of Object.entries(filesByPath)) {
    if (rel === cleanEntry) continue;
    let supportKey = rel;
    if (entryDir && rel.startsWith(entryDir + '/')) supportKey = rel.slice(entryDir.length + 1);
    const bytes = new TextEncoder().encode(content).byteLength;
    if (totalBytes + bytes <= MAX_BUNDLE_IMPORT_BYTES && Object.keys(supportFiles).length < MAX_LOCAL_IMPORT_FILES) {
      supportFiles[supportKey] = content;
      totalBytes += bytes;
    }
  }
  return {
    projectName: projectName || fileName.replace(/\.[^.]+$/, '') || fileName,
    entryPath: cleanEntry,
    fileName,
    text,
    supportFiles,
  };
}

async function readBrowserFileList(fileList) {
  const files = Array.from(fileList || []);
  const out = [];
  for (const file of files) {
    const rel = file.webkitRelativePath || file.name;
    if (!isCircuitFileName(rel)) continue;
    if (file.size > MAX_SINGLE_IMPORT_BYTES) continue;
    const text = await file.text();
    out.push({path: rel, text});
  }
  return out;
}

function isCircuitGitManagedEntry() {
  return state.agent_channel?.mode === 'embedded_in_circuitgit' || simSourceState.origin === 'circuitgit';
}

function detectSimulatorFromNetlist(text, fileName = '') {
  const lowName = String(fileName || '').toLowerCase();
  if (lowName.endsWith('.scs') || /simulator\s+lang=spectre/i.test(String(text || ''))) return {simulator: 'spectre', output_format: 'psfbin'};
  if ((lowName.endsWith('.sp') || lowName.endsWith('.cir') || lowName.endsWith('.spice')) && /^\s*\.(?:tran|ac|dc|op|end)\b/im.test(String(text || ''))) {
    return {simulator: 'ngspice', output_format: 'psfascii'};
  }
  return {simulator: directDraft.simulator || 'spectre', output_format: directDraft.output_format || 'psfbin'};
}

function makeSafeRunKeyPrefix(raw) {
  const clean = String(raw || '').replace(/\.[^.]+$/, '').replace(/[^A-Za-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 32);
  return (clean && /^[A-Za-z0-9]/.test(clean)) ? clean : 'sim';
}

function applyCircuitGitEntry(entry, {silent = false} = {}) {
  if (!entry || typeof entry !== 'object') return false;
  simSourceState.origin = 'circuitgit';
  simSourceState.projectId = String(entry.project_id || entry.projectId || '');
  simSourceState.projectName = String(entry.project_name || entry.projectName || entry.project_id || '');
  simSourceState.libraryId = String(entry.library_id || entry.libraryId || '');
  simSourceState.libraryName = String(entry.library_name || entry.libraryName || entry.library_id || '');
  simSourceState.cellId = String(entry.cell_id || entry.cellId || '');
  simSourceState.cellName = String(entry.cell_name || entry.cellName || entry.cell_id || '');
  simSourceState.viewId = String(entry.view_id || entry.viewId || '');
  simSourceState.entryPath = String(entry.entry_path || entry.entryPath || entry.file_name || '');
  simSourceState.fileName = String(entry.file_name || entry.fileName || simSourceState.entryPath.split('/').pop() || 'circuitgit_entry.scs');
  simSourceState.sshTarget = String(entry.ssh_target || entry.sshTarget || '');
  simSourceState.remotePath = String(entry.remote_path || entry.remotePath || '');
  simSourceState.remoteDir = String(entry.remote_dir || entry.remoteDir || '');
  simSourceState.supportFiles = (entry.support_files && typeof entry.support_files === 'object') ? {...entry.support_files} : {};
  simSourceState.skipped = [];
  simSourceState.sourceCommit = String(entry.source_commit || entry.sourceCommit || '');
  simSourceState.returnUrl = String(entry.return_url || entry.returnUrl || '');
  simSourceState.maestroConfig = (entry.maestro_config && typeof entry.maestro_config === 'object') ? entry.maestro_config : null;
  simSourceState.maestroApplied = Boolean(simSourceState.maestroConfig);
  simSourceState.fromSchematic = simSourceState.viewId === 'schematic';
  if (typeof entry.netlist_text === 'string' && entry.netlist_text.trim()) {
    directDraft.netlist_text = entry.netlist_text;
    const det = entry.simulator
      ? {simulator: entry.simulator, output_format: entry.simulator === 'ngspice' ? 'psfascii' : 'psfbin'}
      : detectSimulatorFromNetlist(entry.netlist_text, simSourceState.fileName);
    directDraft.simulator = det.simulator;
    directDraft.output_format = det.output_format;
  }
  if (simSourceState.sshTarget) {
    const matched = (state.hosts || []).find(h => h.ssh_target === simSourceState.sshTarget || h.host_id === simSourceState.sshTarget);
    if (matched) directDraft.host_id = matched.host_id;
  }
  const stamp = new Date().toISOString().replace(/[-:T.Z]/g, '').slice(8, 14);
  directDraft.run_key = `${makeSafeRunKeyPrefix(simSourceState.cellName || simSourceState.fileName)}-${stamp}`;
  if (!silent) toast(`已直接复用 ChipDock 项目入口：${simSourceState.cellName || simSourceState.projectName || simSourceState.fileName}`);
  return true;
}

function isTrustedCircuitGitOrigin(origin) {
  const s = String(origin || '').trim();
  if (!s) return false;
  return s === window.location.origin
    || s === 'https://chipdock-dev.github.io'
    || /^http:\/\/(?:127\.0\.0\.1|localhost)(?::\d{1,5})?$/i.test(s);
}

function isCircuitGitEmbedded() {
  return Boolean(simSourceState.embedMode) || document.documentElement?.dataset?.embed === '1';
}

function notifyCircuitGitParent(type, payload = {}) {
  if (!window.parent || window.parent === window) return false;
  const target = isTrustedCircuitGitOrigin(simSourceState.parentOrigin)
    ? simSourceState.parentOrigin
    : (isTrustedCircuitGitOrigin(document.referrer ? new URL(document.referrer).origin : '') ? new URL(document.referrer).origin : '');
  if (!target) return false;
  try {
    window.parent.postMessage({type, ...payload}, target);
    return true;
  } catch {
    return false;
  }
}

const SIDEBAR_COLLAPSED_STORAGE_KEY = 'spiceowl.sidebarCollapsed.v1';
const EMBED_SIDEBAR_COLLAPSED_STORAGE_KEY = 'spiceowl.embed.sidebarCollapsed.v1';

function applySidebarCollapsed(collapsed, {persist = false} = {}) {
  const isCollapsed = Boolean(collapsed);
  document.documentElement.dataset.sidebarCollapsed = isCollapsed ? '1' : '0';
  const btn = document.getElementById('sidebar-toggle');
  if (btn) {
    btn.setAttribute('aria-expanded', String(!isCollapsed));
    const label = isCollapsed ? '展开侧栏' : '收起侧栏为图标栏';
    btn.title = label;
    btn.setAttribute('aria-label', label);
  }
  if (persist) {
    try {
      if (isCircuitGitEmbedded()) {
        sessionStorage.setItem(EMBED_SIDEBAR_COLLAPSED_STORAGE_KEY, isCollapsed ? '1' : '0');
      } else {
        localStorage.setItem(SIDEBAR_COLLAPSED_STORAGE_KEY, isCollapsed ? '1' : '0');
      }
    } catch { /* ignore storage restrictions */ }
  }
}

function initSidebarRail() {
  const embedded = isCircuitGitEmbedded();
  let initial = embedded;
  try {
    const saved = embedded
      ? sessionStorage.getItem(EMBED_SIDEBAR_COLLAPSED_STORAGE_KEY)
      : localStorage.getItem(SIDEBAR_COLLAPSED_STORAGE_KEY);
    if (saved === '1') initial = true;
    else if (saved === '0') initial = false;
  } catch { /* ignore */ }
  applySidebarCollapsed(initial, {persist: false});
}

function readCircuitGitUrlHandoff() {
  if (simSourceState.urlHandoffChecked) return;
  simSourceState.urlHandoffChecked = true;
  try {
    const params = new URLSearchParams(location.search || '');
    if (params.get('embed') === '1') {
      simSourceState.embedMode = true;
      document.documentElement.dataset.embed = '1';
    }
    initSidebarRail();
    const parentOrigin = params.get('parent_origin') || '';
    if (isTrustedCircuitGitOrigin(parentOrigin)) {
      simSourceState.parentOrigin = parentOrigin;
    }
    const tabParam = params.get('tab') || '';
    if (tabParam === 'setup' || tabParam === 'recovery') {
      directState.activeTab = tabParam;
    }
    const runParam = params.get('run_id') || '';
    if (runParam) {
      overviewState.selectedRunId = runParam;
      directState.selectedId = runParam;
    }
    if (params.get('source') !== 'circuitgit') return;
    simSourceState.origin = 'circuitgit';
    simSourceState.projectId = params.get('project') || params.get('project_id') || '';
    simSourceState.projectName = params.get('project_name') || simSourceState.projectId;
    simSourceState.libraryId = params.get('library') || params.get('library_id') || '';
    simSourceState.libraryName = params.get('library_name') || simSourceState.libraryId;
    simSourceState.cellId = params.get('cell') || params.get('cell_id') || '';
    simSourceState.cellName = params.get('cell_name') || simSourceState.cellId;
    simSourceState.fileName = params.get('file') || params.get('file_name') || '';
    simSourceState.entryPath = params.get('entry') || params.get('entry_path') || simSourceState.fileName;
    const ret = params.get('return_url') || '';
    if (/^https?:\/\//i.test(ret)) simSourceState.returnUrl = ret;
    if (!location.hash) {
      directState.activeTab = tabParam === 'recovery' ? 'recovery' : 'setup';
      location.hash = '#direct';
    }
  } catch { /* ignore */ }
}

async function loadCircuitGitEntryFromServer() {
  if (isPublicDemo() || simSourceState.serverEntryChecked) return;
  simSourceState.serverEntryChecked = true;
  try {
    const res = await api('/api/library/circuitgit-entry');
    if (res?.active && res.entry) {
      applyCircuitGitEntry(res.entry, {silent: true});
    }
  } catch { /* older connectors may not expose this endpoint yet */ }
}
const LIVE_PENDING = 'spiceowl.live-pending';
const LIVE_COLLECT_PENDING = 'spiceowl.live-collect-pending';
const livePendingKey = operation => operation === 'collect' ? LIVE_COLLECT_PENDING : LIVE_PENDING;
const CONNECTOR_STORAGE_KEY = 'spiceowl.connector.session';
const CONNECTOR_REMEMBER_KEY = 'spiceowl.connector.remembered';
const LOCAL_BRIDGE_STORAGE_KEY = 'spiceowl.local-bridge.session';
const SERVER_TOKEN_KEY = 'spiceowl.server.token';
const DEFAULT_CONNECTOR_BASE = 'http://127.0.0.1:8765';
const CONNECTOR_CANDIDATE_BASES = [
  'http://127.0.0.1:8765',
  'http://127.0.0.1:18765',
  'http://127.0.0.1:28765',
  'http://127.0.0.1:38765',
  'http://127.0.0.1:48765',
];
const serverAuthState = {
  required: false,
  authenticated: false,
  token: '',
  remembered: false,
  error: '',
  busy: false,
};
const localBridgeState = {
  connected: false,
  baseUrl: '',
  token: '',
  version: '',
  capabilities: null,
};
const connectorState = {
  connected: false,
  mode: 'local', // 'local' | 'remote_server'
  baseUrl: DEFAULT_CONNECTOR_BASE,
  token: '',
  version: '',
  capabilities: null,
  phase: 'idle', // idle | probing | waking | ready_to_pair | remote_login | not_installed | upgrade_required | connected
  note: '',
  afterConnect: '', // '' | 'codex' | 'ssh' | 'ssh_setup' | 'remote_connect'
  serverUrlInput: DEFAULT_CONNECTOR_BASE,
  serverTokenInput: '',
  serverRemember: true,
  serverError: '',
  serverBusy: false,
  directOpenHintUrl: '',
  connectCodeInput: '',
  parsedCodeNote: '',
  remoteNameInput: '',
  remoteHostInput: '',
  remotePortInput: '',
  remoteJumpInput: '',
  remoteExpectedUser: '',
  remoteOwnerUser: '',
  remoteHasSavedToken: false,
  remoteCtx: null,
  remoteCtxLoaded: false,
  remoteProfileName: '',
  remoteAutoNotes: [],
  sshPrompt: null, // {auth_target, message, legacy_rsa, tunnel_mode}
  showRemoteSwitcher: false,
  localHelperDetected: false,
  localHelperBaseUrl: '',
  remoteDetected: false,
};
const hasLocalTunnelBridge = () => Boolean(
  localBridgeState.connected && localBridgeState.baseUrl && localBridgeState.token && localBridgeState.capabilities?.remote_tunnel === true
);
const isHostedPages = () => window.SpiceOwlDemo !== undefined || document.documentElement?.dataset?.publicDemo === 'true';
const isConnectorLive = () => Boolean(connectorState.connected && connectorState.baseUrl && connectorState.token);
const isPublicDemo = () => isHostedPages() && !isConnectorLive();
const isServerLoginPending = () => !isHostedPages() && serverAuthState.required && !serverAuthState.authenticated;

function saveLocalBridge(baseUrl, token, version = '', capabilities = null) {
  localBridgeState.connected = true;
  localBridgeState.baseUrl = baseUrl;
  localBridgeState.token = token;
  localBridgeState.version = version || localBridgeState.version;
  localBridgeState.capabilities = capabilities && typeof capabilities === 'object' ? capabilities : localBridgeState.capabilities;
  try {
    sessionStorage.setItem(LOCAL_BRIDGE_STORAGE_KEY, JSON.stringify({
      baseUrl: localBridgeState.baseUrl,
      token: localBridgeState.token,
      version: localBridgeState.version,
      capabilities: localBridgeState.capabilities,
    }));
  } catch { /* ignore */ }
}

function clearLocalBridge() {
  localBridgeState.connected = false;
  localBridgeState.baseUrl = '';
  localBridgeState.token = '';
  localBridgeState.version = '';
  localBridgeState.capabilities = null;
  connectorState.remoteCtx = null;
  connectorState.remoteCtxLoaded = false;
  try { sessionStorage.removeItem(LOCAL_BRIDGE_STORAGE_KEY); } catch { /* ignore */ }
}

async function restoreLocalBridge() {
  if (!isHostedPages()) return false;
  try {
    const raw = sessionStorage.getItem(LOCAL_BRIDGE_STORAGE_KEY);
    if (!raw) return false;
    const saved = JSON.parse(raw);
    if (!saved?.baseUrl || !saved?.token || !isValidStoredConnectorUrl(saved.baseUrl)) return false;
    const health = await probeConnectorHealth(saved.baseUrl, 900);
    if (!health || health.server_mode) {
      sessionStorage.removeItem(LOCAL_BRIDGE_STORAGE_KEY);
      return false;
    }
    saveLocalBridge(saved.baseUrl, saved.token, health.version || saved.version || '', health.capabilities || saved.capabilities || null);
    return true;
  } catch {
    return false;
  }
}

async function localBridgeApi(path, {method = 'GET', body = null} = {}) {
  if (!localBridgeState.connected || !localBridgeState.baseUrl || !localBridgeState.token) {
    throw new Error('本机 SpiceOwl Connector 尚未连接。');
  }
  const headers = {
    'Authorization': `Bearer ${localBridgeState.token}`,
    'X-SpiceOwl-Token': localBridgeState.token,
  };
  let payload = undefined;
  if (method !== 'GET') {
    headers['Content-Type'] = 'application/json';
    payload = JSON.stringify(body === null ? {} : body);
  }
  const res = await fetch(`${localBridgeState.baseUrl}${path}`, {
    method,
    mode: 'cors',
    credentials: 'omit',
    headers,
    ...(payload !== undefined ? {body: payload} : {}),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error?.message || `本机连接器请求失败（HTTP ${res.status}）`);
  }
  return data;
}

const MULTIUSER_PORT_BASE = 18800;
const MULTIUSER_PORT_SPAN = 9000;
const _CRC32_TABLE = (() => {
  const table = new Uint32Array(256);
  for (let i = 0; i < 256; i += 1) {
    let c = i;
    for (let k = 0; k < 8; k += 1) c = (c & 1) ? (0xEDB88320 ^ (c >>> 1)) : (c >>> 1);
    table[i] = c >>> 0;
  }
  return table;
})();

function deriveUserPortClient(username) {
  const key = String(username || '').trim();
  if (!key) return null;
  const bytes = new TextEncoder().encode(key);
  let crc = 0xFFFFFFFF;
  for (let i = 0; i < bytes.length; i += 1) {
    crc = _CRC32_TABLE[(crc ^ bytes[i]) & 0xFF] ^ (crc >>> 8);
  }
  return MULTIUSER_PORT_BASE + (((crc ^ 0xFFFFFFFF) >>> 0) % MULTIUSER_PORT_SPAN);
}

function extractUserFromTarget(target) {
  const s = String(target || '').trim();
  const idx = s.lastIndexOf('@');
  return idx > 0 ? s.slice(0, idx).trim() : '';
}

function isHeaderSafeToken(value) {
  return Boolean(value) && value.length <= 256 && /^[\x21-\x7e]+$/.test(value);
}

function parseConnectCodeClient(raw) {
  const text = String(raw || '').trim().replace(/^['"]|['"]$/g, '');
  if (!text) return null;
  const m = text.match(/spwlink1_([A-Za-z0-9_-]{12,2048})/);
  if (m && m[1]) {
    try {
      let b64 = m[1].replace(/-/g, '+').replace(/_/g, '/');
      while (b64.length % 4) b64 += '=';
      const bin = atob(b64);
      const bytes = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
      const parsed = JSON.parse(new TextDecoder('utf-8').decode(bytes));
      if (!parsed || Number(parsed.v) !== 1 || !parsed.h || !parsed.p || !parsed.t) return null;
      const host = String(parsed.h).trim();
      const user = parsed.u ? String(parsed.u).trim() : '';
      const port = Number(parsed.p);
      if (!Number.isFinite(port) || port < 1 || port > 65535) return null;
      const sshTarget = user && !host.includes('@') ? `${user}@${host}` : host;
      return {
        source: 'code',
        code: m[0],
        name: String(parsed.n || host).trim(),
        host,
        ips: Array.isArray(parsed.ips) ? parsed.ips.map(String) : [host],
        user,
        sshTarget,
        port,
        token: String(parsed.t).trim(),
        jumpHost: parsed.j ? String(parsed.j).trim() : '',
        directUrl: `http://${host}:${port}`,
      };
    } catch {
      return null;
    }
  }
  if (/^https?:\/\//i.test(text)) {
    try {
      const u = new URL(text);
      if (!u.hostname) return null;
      const port = u.port ? Number(u.port) : (u.protocol === 'https:' ? 443 : 80);
      let tok = '';
      if (u.hash) {
        const hm = u.hash.match(/(?:^#|&)token=([^&]+)/);
        if (hm && hm[1]) tok = decodeURIComponent(hm[1]).trim();
      }
      if (!tok && u.searchParams.get('token')) tok = u.searchParams.get('token').trim();
      return {
        source: 'url',
        code: '',
        name: u.hostname,
        host: u.hostname,
        ips: [u.hostname],
        user: '',
        sshTarget: u.hostname,
        port,
        token: tok,
        jumpHost: '',
        directUrl: `${u.protocol}//${u.host}`,
      };
    } catch {
      return null;
    }
  }
  return null;
}

async function loadRemoteConnectContext(force = false) {
  if (!hasLocalTunnelBridge()) return null;
  if (connectorState.remoteCtxLoaded && !force) return connectorState.remoteCtx;
  try {
    const ctx = await localBridgeApi('/api/remote-connect/context');
    connectorState.remoteCtx = ctx;
    connectorState.remoteCtxLoaded = true;
    // Auto-prefill from remembered default server if user hasn't typed anything yet
    const servers = Array.isArray(ctx?.servers) ? ctx.servers : [];
    const def = servers.find(s => s.name === ctx.default) || servers[0] || null;
    if (def && !connectorState.connectCodeInput) {
      if (!connectorState.remoteNameInput) connectorState.remoteNameInput = def.name || '';
      if (!connectorState.remoteHostInput) connectorState.remoteHostInput = def.ssh_target || def.url || '';
      if (!connectorState.remoteJumpInput && (def.jump_host || ctx.last_jump_host)) {
        connectorState.remoteJumpInput = def.jump_host || ctx.last_jump_host || '';
      }
      connectorState.remoteHasSavedToken = Boolean(def.has_token);
    } else if (!connectorState.remoteJumpInput && (ctx?.last_jump_host || ctx?.detected_jump_hosts?.[0])) {
      connectorState.remoteJumpInput = ctx.last_jump_host || ctx.detected_jump_hosts[0] || '';
    }
    return ctx;
  } catch {
    return null;
  }
}

function selectRemoteProfileInDialog(profileName) {
  const servers = Array.isArray(connectorState.remoteCtx?.servers) ? connectorState.remoteCtx.servers : [];
  const prof = servers.find(s => s.name === profileName);
  if (!prof) return;
  connectorState.connectCodeInput = '';
  connectorState.parsedCodeNote = '';
  connectorState.remoteNameInput = prof.name || '';
  connectorState.remoteHostInput = prof.ssh_target || prof.url || '';
  connectorState.remotePortInput = '';
  connectorState.remoteJumpInput = prof.jump_host || connectorState.remoteCtx?.last_jump_host || '';
  connectorState.remoteExpectedUser = extractUserFromTarget(prof.ssh_target || '');
  connectorState.remoteHasSavedToken = Boolean(prof.has_token);
  connectorState.serverTokenInput = '';
  connectorState.serverUrlInput = prof.url || (prof.ssh_target && prof.remote_port ? `http://${prof.ssh_target.split('@').pop()}:${prof.remote_port}` : DEFAULT_CONNECTOR_BASE);
  connectorState.sshPrompt = null;
  connectorState.serverError = '';
  renderConnectorDialog();
}

async function applyConnectCodeInDialog(rawValue) {
  connectorState.connectCodeInput = String(rawValue || '');
  connectorState.sshPrompt = null;
  connectorState.serverError = '';
  const parsed = parseConnectCodeClient(rawValue);
  if (!parsed) {
    connectorState.parsedCodeNote = '';
    return;
  }
  connectorState.remoteNameInput = parsed.name || connectorState.remoteNameInput;
  connectorState.remoteHostInput = parsed.sshTarget || parsed.host || connectorState.remoteHostInput;
  connectorState.remotePortInput = parsed.port ? String(parsed.port) : '';
  connectorState.remoteExpectedUser = parsed.user || extractUserFromTarget(parsed.sshTarget || '');
  if (parsed.token) {
    connectorState.serverTokenInput = parsed.token;
    connectorState.remoteHasSavedToken = false;
  }
  if (parsed.jumpHost) connectorState.remoteJumpInput = parsed.jumpHost;
  connectorState.serverUrlInput = parsed.directUrl || (parsed.port ? `http://127.0.0.1:${parsed.port}` : DEFAULT_CONNECTOR_BASE);
  connectorState.parsedCodeNote = `✓ 已自动识别：${parsed.name} (${parsed.host}:${parsed.port}${parsed.jumpHost ? ` · 跳板机 ${parsed.jumpHost}` : ''})`;
  if (hasLocalTunnelBridge()) {
    try {
      const info = await localBridgeApi('/api/remote-connect/parse', {
        method: 'POST',
        body: {connect_code: rawValue},
      });
      if (info?.spec) {
        if (info.spec.jump_host && !connectorState.remoteJumpInput) {
          connectorState.remoteJumpInput = info.spec.jump_host;
        }
        if (info.spec.ssh_target) connectorState.remoteHostInput = info.spec.ssh_target;
        if (info.spec.name) connectorState.remoteNameInput = info.spec.name;
        const jNote = info.spec.jump_host ? ` · 已自动配好跳板机 ${info.spec.jump_host}` : '';
        connectorState.parsedCodeNote = `✓ 已自动识别：${info.spec.name} (:${info.spec.remote_port}${jNote})`;
      }
    } catch { /* keep client-parsed preview */ }
  }
  renderConnectorDialog();
}

function loadSavedServerToken() {
  // Support one-time `#token=spw_...` auto-login from `spiceowl open` and wipe hash immediately
  try {
    const rawHash = String(location.hash || '');
    const m = rawHash.match(/(?:^#|&)token=([^&]+)/);
    if (m && m[1]) {
      const hashToken = decodeURIComponent(m[1]).trim();
      const cleanedHash = rawHash
        .replace(/(?:^#|&)token=[^&]+/, m[0].startsWith('#') ? '#' : '')
        .replace(/^#&/, '#');
      const finalHash = cleanedHash === '#' || !cleanedHash ? '#quickstart' : cleanedHash;
      history.replaceState(null, '', location.pathname + (location.search || '') + finalHash);
      if (hashToken) {
        saveServerToken(hashToken, false);
        return hashToken;
      }
    }
  } catch { /* ignore */ }
  try {
    const sess = sessionStorage.getItem(SERVER_TOKEN_KEY);
    if (sess) {
      serverAuthState.token = sess;
      serverAuthState.remembered = false;
      return sess;
    }
    const perm = localStorage.getItem(SERVER_TOKEN_KEY);
    if (perm) {
      serverAuthState.token = perm;
      serverAuthState.remembered = true;
      return perm;
    }
  } catch { /* ignore storage restrictions */ }
  return '';
}

function saveServerToken(tokenValue, remember = false) {
  serverAuthState.token = tokenValue;
  serverAuthState.remembered = Boolean(remember);
  try {
    sessionStorage.setItem(SERVER_TOKEN_KEY, tokenValue);
    if (remember) localStorage.setItem(SERVER_TOKEN_KEY, tokenValue);
    else localStorage.removeItem(SERVER_TOKEN_KEY);
  } catch { /* ignore */ }
}

function clearServerToken() {
  serverAuthState.token = '';
  serverAuthState.authenticated = false;
  serverAuthState.remembered = false;
  try {
    sessionStorage.removeItem(SERVER_TOKEN_KEY);
    localStorage.removeItem(SERVER_TOKEN_KEY);
  } catch { /* ignore */ }
}

function normalizeRemoteServerUrl(raw) {
  let trimmed = String(raw || '').trim();
  if (!trimmed) return {ok: false, error: '请输入服务器地址或本机端口号（例如 18765 或 http://127.0.0.1:18765）。'};
  if (/^\d{1,5}$/.test(trimmed)) {
    const p = Number(trimmed);
    if (p < 1 || p > 65535) return {ok: false, error: '端口号需在 1–65535 之间。'};
    trimmed = `http://127.0.0.1:${p}`;
  }
  const withScheme = /^https?:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`;
  let parsed;
  try {
    parsed = new URL(withScheme);
  } catch {
    return {ok: false, error: '服务器地址格式不正确，请输入完整的 http:// 或 https:// 地址。'};
  }
  if (!['http:', 'https:'].includes(parsed.protocol) || !parsed.hostname) {
    return {ok: false, error: '仅支持 http:// 或 https:// 服务器地址。'};
  }
  if (parsed.username || parsed.password) {
    return {ok: false, error: '不要把账号密码写在 URL 里，请在下方口令框填写登录口令。'};
  }
  const isLoopback = ['127.0.0.1', 'localhost', '[::1]'].includes(parsed.hostname.toLowerCase());
  const baseUrl = (isLoopback && parsed.protocol === 'http:' && parsed.port)
    ? `http://127.0.0.1:${parsed.port}`
    : `${parsed.protocol}//${parsed.host}`;
  if (location.protocol === 'https:' && parsed.protocol === 'http:' && !isLoopback) {
    return {
      ok: false,
      mixedContent: true,
      directUrl: baseUrl,
      error: `当前网页是 HTTPS，浏览器会拦截对明文内网地址 ${baseUrl} 的直接请求。你可以直接在新标签页打开 ${baseUrl}（免装客户端），或在本机运行 ssh -N -L 18765:127.0.0.1:${parsed.port || '18765'} user@server 后填 http://127.0.0.1:18765。`,
    };
  }
  if (isHostedPages() && isLoopback && parsed.protocol === 'http:' && !CONNECTOR_CANDIDATE_BASES.includes(baseUrl)) {
    const portNum = parsed.port || '80';
    return {
      ok: false,
      directUrl: baseUrl,
      error: `为保障安全，当前官网页面仅放行 8765 / 18765 / 28765 / 38765 / 48765 这 5 个本机回环端口。点击下方按钮即可直接在新标签页打开 ${baseUrl}（无需任何插件）；若想留在本页，可把本地 SSH 转发端口设为 18765（ssh -N -L 18765:127.0.0.1:${portNum} user@server）。`,
    };
  }
  return {ok: true, baseUrl, isLoopback};
}

function isValidStoredConnectorUrl(raw) {
  try {
    const u = new URL(String(raw || ''));
    if (u.protocol === 'https:') return Boolean(u.hostname);
    if (u.protocol === 'http:') return ['127.0.0.1', 'localhost'].includes(u.hostname.toLowerCase()) || location.protocol === 'http:';
    return false;
  } catch {
    return false;
  }
}
const demoRepository = 'https://github.com/spiceowl-dev/spiceowl';
const circuitGitEntry = 'https://chipdock-dev.github.io/ChipDock/';
function demoSource() {
  const metadata = window.SpiceOwlDemo?.metadata || {};
  const branch = /^[A-Za-z0-9][A-Za-z0-9._/-]{0,120}$/.test(metadata.source_branch || '') ? metadata.source_branch : 'main';
  return {branch, ref: /^[a-f0-9]{40}$/i.test(metadata.commit || '') ? metadata.commit : branch};
}
const demoDocument = path => demoRepository + '/blob/' + demoSource().ref + '/' + path;
const demoPendingRequests = new Map();
const pendingGet = key => isPublicDemo() ? demoPendingRequests.get(key) || null : sessionStorage.getItem(key);
const pendingSet = (key, value) => isPublicDemo() ? demoPendingRequests.set(key, value) : sessionStorage.setItem(key, value);
const pendingRemove = key => isPublicDemo() ? demoPendingRequests.delete(key) : sessionStorage.removeItem(key);

async function probeConnectorHealth(baseUrl = connectorState.baseUrl, timeoutMs = 1200) {
  const controller = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = controller ? setTimeout(() => controller.abort(), timeoutMs) : null;
  try {
    const res = await fetch(`${baseUrl}/health`, {
      method: 'GET',
      mode: 'cors',
      credentials: 'omit',
      cache: 'no-store',
      ...(controller ? {signal: controller.signal} : {}),
    });
    if (!res.ok) return null;
    const data = await res.json();
    return data && data.ok === true && data.product === 'spiceowl' ? data : null;
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

async function discoverConnectorHealth(preferredBase = connectorState.baseUrl, timeoutMs = 1200) {
  const primary = CONNECTOR_CANDIDATE_BASES.includes(preferredBase) ? preferredBase : DEFAULT_CONNECTOR_BASE;
  const first = await probeConnectorHealth(primary, timeoutMs);
  if (first) return {baseUrl: primary, health: first};
  const rest = CONNECTOR_CANDIDATE_BASES.filter(url => url !== primary);
  const results = await Promise.all(rest.map(async baseUrl => ({
    baseUrl,
    health: await probeConnectorHealth(baseUrl, Math.min(timeoutMs, 800)),
  })));
  return results.find(item => item.health) || null;
}

function triggerConnectorUriScheme() {
  try {
    const iframe = document.createElement('iframe');
    iframe.style.display = 'none';
    iframe.src = 'spiceowl://start';
    document.body.appendChild(iframe);
    setTimeout(() => { try { iframe.remove(); } catch {} }, 1500);
  } catch { /* ignore */ }
}

async function restoreConnectorSession() {
  if (!isHostedPages()) return false;
  await restoreLocalBridge();
  try {
    const raw = sessionStorage.getItem(CONNECTOR_STORAGE_KEY) || localStorage.getItem(CONNECTOR_REMEMBER_KEY);
    if (!raw) return false;
    const saved = JSON.parse(raw);
    if (!saved?.baseUrl || !saved?.token || !isValidStoredConnectorUrl(saved.baseUrl)) return false;
    const health = await probeConnectorHealth(saved.baseUrl, 1500);
    if (!health) {
      sessionStorage.removeItem(CONNECTOR_STORAGE_KEY);
      return false;
    }
    const res = await fetch(`${saved.baseUrl}/api/state`, {
      method: 'GET',
      mode: 'cors',
      credentials: 'omit',
      headers: {
        'Authorization': `Bearer ${saved.token}`,
        'X-SpiceOwl-Token': saved.token,
      },
    });
    if (!res.ok) {
      sessionStorage.removeItem(CONNECTOR_STORAGE_KEY);
      localStorage.removeItem(CONNECTOR_REMEMBER_KEY);
      return false;
    }
    connectorState.connected = true;
    connectorState.mode = saved.mode || (health.server_mode ? 'remote_server' : 'local');
    connectorState.baseUrl = saved.baseUrl;
    connectorState.serverUrlInput = saved.baseUrl;
    connectorState.token = saved.token;
    connectorState.version = health.version || '';
    connectorState.capabilities = health.capabilities && typeof health.capabilities === 'object' ? health.capabilities : null;
    connectorState.remoteProfileName = saved.profileName || '';
    connectorState.phase = 'connected';
    if (connectorState.mode === 'local' && !health.server_mode) {
      saveLocalBridge(saved.baseUrl, saved.token, connectorState.version, connectorState.capabilities);
    }
    return true;
  } catch {
    return false;
  }
}

function disconnectConnector({keepLocalBridge = false} = {}) {
  const prevProfile = connectorState.remoteProfileName;
  if (connectorState.mode === 'remote_server' && hasLocalTunnelBridge()) {
    void localBridgeApi('/api/remote-connect/disconnect', {
      method: 'POST',
      body: prevProfile ? {name: prevProfile} : {},
    }).catch(() => {});
  }
  try {
    sessionStorage.removeItem(CONNECTOR_STORAGE_KEY);
    localStorage.removeItem(CONNECTOR_REMEMBER_KEY);
  } catch {}
  if (!keepLocalBridge) clearLocalBridge();
  connectorState.connected = false;
  connectorState.mode = 'local';
  connectorState.token = '';
  connectorState.capabilities = null;
  connectorState.phase = 'idle';
  connectorState.note = '';
  connectorState.serverError = '';
  connectorState.directOpenHintUrl = '';
  connectorState.sshPrompt = null;
  connectorState.remoteProfileName = '';
  connectorState.remoteAutoNotes = [];
  connectorState.showRemoteSwitcher = false;
  directState.loaded = false;
  resetWatchScriptState();
  wizardState.loaded = false;
  live.loaded = false;
  codexPanelState.loaded = false;
  codexPanelState.backendsLoaded = false;
  codexPanelState.backends = [];
  codexPanelState.selectedBackend = '';
  codexPanelState.mcpLoaded = false;
  codexPanelState.mcpSetup = null;
  if (codexPanelState.mcpPatchTimer) { clearInterval(codexPanelState.mcpPatchTimer); codexPanelState.mcpPatchTimer = null; }
  if (codexPanelState.stream) { try { codexPanelState.stream.close(); } catch {} codexPanelState.stream = null; }
}

async function connectRemoteViaBridge({
  connectCode = '',
  name = '',
  sshTarget = '',
  remotePort = '',
  token = '',
  jumpHost = '',
  sshPassword = '',
  deployKey = false,
  remember = true,
} = {}) {
  connectorState.serverBusy = true;
  connectorState.serverError = '';
  connectorState.note = '';
  connectorState.directOpenHintUrl = '';
  connectorState.serverRemember = Boolean(remember);
  renderConnectorDialog();
  try {
    const body = {
      prefer_loopback: location.protocol === 'https:',
      remember: Boolean(remember),
    };
    if (String(connectCode || '').trim()) body.connect_code = String(connectCode).trim();
    if (String(name || '').trim()) body.name = String(name).trim();
    if (String(sshTarget || '').trim()) {
      const val = String(sshTarget).trim();
      if (/^https?:\/\//i.test(val)) body.url = val;
      else body.ssh_target = val;
    }
    if (String(remotePort || '').trim()) body.remote_port = Number(remotePort);
    if (String(token || '')) body.secret = String(token);
    if (String(jumpHost || '').trim()) body.jump_host = String(jumpHost).trim();
    const expUser = connectorState.remoteExpectedUser || extractUserFromTarget(sshTarget);
    if (expUser) body.expected_user = expUser;
    if (connectorState.sshPrompt?.legacy_rsa) body.legacy_rsa = true;
    if (String(sshPassword || '')) {
      body.ssh_password = String(sshPassword);
      body.deploy_key = Boolean(deployKey);
    }

    const res = await localBridgeApi('/api/remote-connect/connect', {method: 'POST', body});
    if (res && res.needs_password) {
      connectorState.serverBusy = false;
      connectorState.sshPrompt = res;
      connectorState.serverError = '';
      renderConnectorDialog();
      setTimeout(() => $('#remote-ssh-password')?.focus(), 40);
      return;
    }
    if (!res || !res.ok || !res.base_url || !res.token) {
      throw new Error(res?.message || '连接远程服务器失败，请核对登录密码或配对码。');
    }

    connectorState.connected = true;
    connectorState.mode = 'remote_server';
    connectorState.baseUrl = res.base_url;
    connectorState.serverUrlInput = res.base_url;
    connectorState.token = res.token;
    connectorState.serverTokenInput = '';
    connectorState.version = res.version || '';
    connectorState.capabilities = res.capabilities && typeof res.capabilities === 'object' ? res.capabilities : null;
    connectorState.remoteProfileName = res.profile?.name || name || '';
    connectorState.remoteOwnerUser = res.owner_user || '';
    connectorState.remoteAutoNotes = Array.isArray(res.auto_notes) ? res.auto_notes : [];
    connectorState.sshPrompt = null;
    connectorState.showRemoteSwitcher = false;
    connectorState.phase = 'connected';
    connectorState.serverBusy = false;
    connectorState.serverError = '';
    connectorState.remoteCtxLoaded = false;

    const record = JSON.stringify({
      baseUrl: res.base_url,
      token: res.token,
      mode: 'remote_server',
      profileName: connectorState.remoteProfileName,
    });
    try {
      sessionStorage.setItem(CONNECTOR_STORAGE_KEY, record);
      if (remember) localStorage.setItem(CONNECTOR_REMEMBER_KEY, record);
      else localStorage.removeItem(CONNECTOR_REMEMBER_KEY);
    } catch { /* ignore */ }

    $('#connector-dialog')?.close();
    directState.loaded = false;
    resetWatchScriptState();
    wizardState.loaded = false;
    live.loaded = false;
    codexPanelState.loaded = false;
    await refresh();
    if (!isPublicDemo()) {
      await refreshWizard();
    }
    render();
    const noteSuffix = connectorState.remoteAutoNotes.length ? `（${connectorState.remoteAutoNotes[0]}）` : '';
    toast(`🟢 已自动连通 ${connectorState.remoteProfileName || res.base_url}${noteSuffix}`);
  } catch (error) {
    connectorState.serverBusy = false;
    connectorState.serverError = error?.message || '连接失败，请检查服务器端口、口令或跳板机。';
    renderConnectorDialog();
  }
}

async function connectRemoteServerFromDialog(rawUrl, rawToken, remember = true, expectedUser = '') {
  const urlCheck = normalizeRemoteServerUrl(rawUrl);
  connectorState.serverUrlInput = String(rawUrl || '').trim();
  connectorState.serverRemember = Boolean(remember);
  connectorState.directOpenHintUrl = '';
  if (!urlCheck.ok) {
    connectorState.serverError = urlCheck.error;
    if (urlCheck.directUrl) connectorState.directOpenHintUrl = urlCheck.directUrl;
    renderConnectorDialog();
    return;
  }
  const secret = String(rawToken || '');
  if (!secret.trim()) {
    connectorState.serverError = '请输入登录密码、8 位短配对码（如 K7M9-P4QX）或 Token。';
    renderConnectorDialog();
    return;
  }
  connectorState.serverBusy = true;
  connectorState.serverError = '';
  renderConnectorDialog();
  try {
    const reqHeaders = {'Content-Type': 'application/json'};
    if (isHeaderSafeToken(secret.trim())) {
      reqHeaders['Authorization'] = `Bearer ${secret.trim()}`;
      reqHeaders['X-SpiceOwl-Token'] = secret.trim();
    }
    const payload = {secret};
    const expU = String(expectedUser || connectorState.remoteExpectedUser || '').trim();
    if (expU) payload.expected_user = expU;
    const res = await fetch(`${urlCheck.baseUrl}/api/auth/verify`, {
      method: 'POST',
      mode: 'cors',
      credentials: 'omit',
      headers: reqHeaders,
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error?.message || `验证失败（HTTP ${res.status}），请核对登录密码或配对码。`);
    }
    const sessionTok = data.session_token || secret.trim();
    connectorState.connected = true;
    connectorState.mode = 'remote_server';
    connectorState.baseUrl = urlCheck.baseUrl;
    connectorState.serverUrlInput = urlCheck.baseUrl;
    connectorState.token = sessionTok;
    connectorState.serverTokenInput = '';
    connectorState.remoteOwnerUser = data.owner_user || '';
    connectorState.version = data.version || '';
    connectorState.capabilities = data.capabilities && typeof data.capabilities === 'object' ? data.capabilities : null;
    connectorState.phase = 'connected';
    connectorState.serverBusy = false;
    connectorState.serverError = '';
    const record = JSON.stringify({baseUrl: urlCheck.baseUrl, token: sessionTok, mode: 'remote_server'});
    try {
      sessionStorage.setItem(CONNECTOR_STORAGE_KEY, record);
      if (remember) localStorage.setItem(CONNECTOR_REMEMBER_KEY, record);
      else localStorage.removeItem(CONNECTOR_REMEMBER_KEY);
    } catch { /* ignore */ }
    $('#connector-dialog')?.close();
    directState.loaded = false;
    resetWatchScriptState();
    wizardState.loaded = false;
    live.loaded = false;
    codexPanelState.loaded = false;
    await refresh();
    if (!isPublicDemo()) {
      await refreshWizard();
    }
    render();
    toast(`🟢 已连接到 SpiceOwl Server（${data.owner_user ? `${data.owner_user} · ` : ''}${urlCheck.baseUrl}）！`);
  } catch (error) {
    connectorState.serverBusy = false;
    connectorState.serverError = error?.message === 'Failed to fetch'
      ? `无法连接到 ${urlCheck.baseUrl}：请确认服务器已运行 spiceowl-server，且网络直通或已建立 SSH 隧道。`
      : (error?.message || '连接失败，请核对地址和登录密码。');
    renderConnectorDialog();
  }
}

function renderServerLoginScreen() {
  const originLabel = location.origin || 'SpiceOwl Server';
  const errHtml = serverAuthState.error ? `<p class="error-text" role="alert">${escape(serverAuthState.error)}</p>` : '';
  return `<section class="server-login-wrap" aria-label="登录 SpiceOwl Server">
    <div class="server-login-eyebrow">SPICEOWL SERVER · 身份验证</div>
    <h1>登录你的仿真服务器</h1>
    <div class="server-login-origin">${escape(originLabel)}</div>
    <p class="subtle-note">请输入自定义密码、服务器启动时打印的 <strong>8 位短配对码</strong>（如 <code>K7M9-P4QX</code>，不区分大小写）或完整 Token。</p>
    <form id="server-login-form" class="server-login-form" autocomplete="off">
      <label for="server-login-token">登录密码 / 8 位配对码</label>
      <input id="server-login-token" name="token" type="password" required placeholder="输入自定义密码或 8 位短配对码（如 K7M9-P4QX）" autocomplete="current-password" ${serverAuthState.busy ? 'disabled' : ''}>
      <label class="server-login-check"><input id="server-login-remember" type="checkbox" checked> 在此浏览器记住登录会话（仅存会话令牌，不保存明文密码）</label>
      ${errHtml}
      <div class="dialog-actions">
        <button type="submit" class="button primary" ${serverAuthState.busy ? 'disabled' : ''}>${serverAuthState.busy ? '正在验证身份…' : '登录进入工作台'}</button>
      </div>
    </form>
    <div class="server-login-hint">
      <strong>提示：</strong>本页面由服务器直接提供，无需在个人电脑安装任何客户端软件。查看配对码运行 <code>spiceowl-server info</code>，设置自定义密码运行 <code>spiceowl-server passwd</code>。
    </div>
  </section>`;
}

async function submitSameOriginServerLogin(rawToken, remember = true) {
  let secret = String(rawToken || '');
  const parsedCode = parseConnectCodeClient(secret.trim());
  if (parsedCode?.token) secret = parsedCode.token;
  if (!secret.trim()) {
    serverAuthState.error = '请输入登录密码、8 位短配对码或一键连接码。';
    render();
    return;
  }
  serverAuthState.busy = true;
  serverAuthState.error = '';
  render();
  try {
    const reqHeaders = {'Content-Type': 'application/json'};
    if (isHeaderSafeToken(secret.trim())) {
      reqHeaders['Authorization'] = `Bearer ${secret.trim()}`;
      reqHeaders['X-SpiceOwl-Token'] = secret.trim();
    }
    const payload = {secret};
    if (parsedCode?.user) payload.expected_user = parsedCode.user;
    const res = await fetch('/api/auth/verify', {
      method: 'POST',
      headers: reqHeaders,
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.error?.message || '登录密码或配对码无效，请核对后重试。');
    }
    const sessionTok = data.session_token || secret.trim();
    saveServerToken(sessionTok, remember);
    serverAuthState.required = true;
    serverAuthState.authenticated = true;
    serverAuthState.busy = false;
    serverAuthState.error = '';
    directState.loaded = false;
    wizardState.loaded = false;
    await refresh();
    render();
    toast(`🟢 已登录 SpiceOwl Server${data.owner_user ? `（${data.owner_user}）` : ''}！`);
  } catch (error) {
    serverAuthState.busy = false;
    serverAuthState.error = error?.message || '登录失败，请稍后重试。';
    render();
  }
}

function logoutSameOriginServer() {
  clearServerToken();
  serverAuthState.required = true;
  serverAuthState.authenticated = false;
  serverAuthState.error = '';
  directState.loaded = false;
  wizardState.loaded = false;
  closeCodexEvents();
  publicDemoChrome();
  render();
  toast('已退出 SpiceOwl Server 登录。');
}

function renderRemoteConnectFormHtml({bridgeMode = false} = {}) {
  const directHintBtn = connectorState.directOpenHintUrl
    ? `<div style="margin:6px 0"><a class="button primary" href="${escapeAttr(connectorState.directOpenHintUrl)}" target="_blank" rel="noopener noreferrer">直接打开 ${escape(connectorState.directOpenHintUrl)} ↗</a></div>`
    : '';
  const errHtml = connectorState.serverError ? `<p class="error-text" role="alert">${escape(connectorState.serverError)}</p>${directHintBtn}` : '';
  const parsedNoteHtml = connectorState.parsedCodeNote
    ? `<div class="remote-autoconfig-pill">${escape(connectorState.parsedCodeNote)}</div>`
    : '';

  if (bridgeMode) {
    const ctx = connectorState.remoteCtx || {};
    const savedServers = Array.isArray(ctx.servers) ? ctx.servers : [];
    const sshAliases = Array.isArray(ctx.ssh_aliases) ? ctx.ssh_aliases : [];
    const jumpSuggestions = Array.isArray(ctx.detected_jump_hosts) ? ctx.detected_jump_hosts : [];
    const savedPills = savedServers.length
      ? `<div class="remote-profile-pills"><span class="subtle-note">已记住的服务器：</span>${savedServers.map(s => {
          const active = s.name === connectorState.remoteNameInput;
          return `<button type="button" class="remote-pill-btn ${active ? 'is-active' : ''}" data-action="remote-select-profile" data-id="${escapeAttr(s.name)}">${escape(s.name)}</button>`;
        }).join('')}</div>`
      : '';
    const hostReady = Boolean(connectorState.remoteHostInput);
    const inferredUser = connectorState.remoteExpectedUser || extractUserFromTarget(connectorState.remoteHostInput);
    const derivedPort = deriveUserPortClient(inferredUser);
    const jumpLabel = connectorState.remoteJumpInput ? ` · 跳板机 ${connectorState.remoteJumpInput}` : ' · 自动判断直连/SSH';
    const portHint = connectorState.remotePortInput
      ? ` · 端口 :${connectorState.remotePortInput}`
      : ' · 端口自动分配';
    const hostSummary = hostReady
      ? `✓ 已自动配置：${connectorState.remoteHostInput}${jumpLabel}${portHint}（点此修改）`
      : '填写服务器地址与跳板机（只需填一次，端口自动分配无需手填）';
    const promptBox = connectorState.sshPrompt?.needs_password
      ? `<div class="remote-ssh-pass-box">
          <div class="remote-ssh-pass-title">🔐 ${escape(connectorState.sshPrompt.auth_target || '跳板机')} 需要 SSH 密码认证</div>
          <p class="subtle-note" style="margin:4px 0 8px">${escape(connectorState.sshPrompt.message || '密码仅经本机 127.0.0.1 临时传给 OpenSSH，不落盘、不上云。')}</p>
          <input id="remote-ssh-password" name="ssh_password" type="password" required placeholder="输入跳板机 / SSH 登录密码" autocomplete="current-password" ${connectorState.serverBusy ? 'disabled' : ''}>
          <label class="server-login-check" style="margin-top:6px"><input id="remote-deploy-key" type="checkbox" checked> 顺便为该跳板机配置免密公钥（下次零密码秒进）</label>
        </div>`
      : '';
    const tokenPlaceholder = connectorState.remoteHasSavedToken && !connectorState.serverTokenInput
      ? '已保存登录会话（留空直接连，或输入密码 / 8 位配对码）'
      : '输入自定义密码或 8 位短配对码（如 K7M9-P4QX）';
    const portPlaceholder = derivedPort
      ? `留空即可（自动按用户名分配 ${derivedPort}）`
      : '留空即可（自动按用户名分配）';
    const hostOptions = sshAliases.map(a => `<option value="${escapeAttr(a.alias)}">${escape(a.alias)}${a.hostname ? ` (${escape(a.hostname)})` : ''}</option>`).join('');
    const jumpOptions = jumpSuggestions.map(j => `<option value="${escapeAttr(j)}"></option>`).join('');

    return `
      <div class="remote-connect-card">
        <h3>⚡ 连接远程 EDA 服务器（免填端口 · 自动穿透跳板机）</h3>
        <p class="subtle-note">输入<strong>自定义密码</strong>或服务器终端打印的 <strong>8 位短配对码</strong>（如 <code>K7M9-P4QX</code>）即可连接——端口号按用户名自动匹配，无需手填，也支持直接粘贴一键连接码。</p>
        ${savedPills}
        <form id="remote-connect-form" data-bridge="1" class="server-login-form" autocomplete="off">
          <label for="remote-server-token">登录密码 / 8 位短配对码</label>
          <input id="remote-server-token" name="token" type="password" ${connectorState.remoteHasSavedToken ? '' : 'required'} value="${escapeAttr(connectorState.serverTokenInput || '')}" placeholder="${escapeAttr(tokenPlaceholder)}" ${connectorState.serverBusy ? 'disabled' : ''}>
          ${parsedNoteHtml}
          <details class="remote-autoconfig-details" ${hostReady ? '' : 'open'}>
            <summary>${escape(hostSummary)}</summary>
            <div class="remote-autoconfig-body">
              <label for="remote-server-host">服务器地址 / SSH 别名</label>
              <input id="remote-server-host" name="host" type="text" list="remote-ssh-alias-list" value="${escapeAttr(connectorState.remoteHostInput || '')}" placeholder="例如 user@10.0.0.10 或 ~/.ssh/config 别名" ${connectorState.serverBusy ? 'disabled' : ''}>
              <datalist id="remote-ssh-alias-list">${hostOptions}</datalist>
              <label for="remote-server-jump">跳板机（可选 · 自动记住并复用 ~/.ssh/config）</label>
              <input id="remote-server-jump" name="jump" type="text" list="remote-jump-list" value="${escapeAttr(connectorState.remoteJumpInput || '')}" placeholder="直连可留空；需要跳板机填 user@jump.example.internal" ${connectorState.serverBusy ? 'disabled' : ''}>
              <datalist id="remote-jump-list">${jumpOptions}</datalist>
              <label for="remote-server-port">自定义端口号（可选 · 通常留空自动分配）</label>
              <input id="remote-server-port" name="port" type="number" min="1" max="65535" value="${escapeAttr(connectorState.remotePortInput || '')}" placeholder="${escapeAttr(portPlaceholder)}" ${connectorState.serverBusy ? 'disabled' : ''}>
            </div>
          </details>
          <details class="remote-autoconfig-details" ${connectorState.connectCodeInput ? 'open' : ''}>
            <summary>或粘贴一键连接码 / 导入文件（可选）</summary>
            <div class="remote-autoconfig-body">
              <div class="remote-code-label-row">
                <label for="remote-connect-code">一键连接码（粘贴或导入 <code>server.token</code> / <code>connection-info.txt</code>）</label>
                <label class="remote-file-import-btn">导入文件<input id="remote-connect-code-file" type="file" accept=".token,.code,.txt,text/plain" hidden ${connectorState.serverBusy ? 'disabled' : ''}></label>
              </div>
              <input id="remote-connect-code" name="connect_code" type="text" value="${escapeAttr(connectorState.connectCodeInput || '')}" placeholder="粘贴 spwlink1_... 或点右侧导入文件" ${connectorState.serverBusy ? 'disabled' : ''}>
            </div>
          </details>
          ${promptBox}
          <label class="server-login-check"><input id="remote-server-remember" type="checkbox" ${connectorState.serverRemember ? 'checked' : ''}> 记住此服务器与登录会话（仅存会话令牌，不保存明文密码）</label>
          ${errHtml}
          <div class="dialog-actions">
            <button type="button" class="button secondary" data-action="connector-close">取消</button>
            <button type="submit" class="button primary" ${connectorState.serverBusy ? 'disabled' : ''}>${connectorState.serverBusy ? '正在自动探测并打通连接…' : (connectorState.sshPrompt?.needs_password ? '确认密码并打通隧道' : '一键自动连接')}</button>
          </div>
        </form>
      </div>`;
  }

  // Zero-install direct browser connect form (also supports pasting spwlink1_... connect code!)
  const detectedBanner = connectorState.remoteDetected
    ? `<div class="direct-rec-integrity" style="margin-bottom:10px"><strong>✓ 已检测到远程 SpiceOwl Server 在线</strong><span>·</span><code>${escape(connectorState.serverUrlInput || connectorState.baseUrl)}</code></div>`
    : '';
  const helperSection = connectorState.localHelperDetected
    ? `<div class="remote-connect-legacy" style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
        <div style="flex:1;min-width:220px">
          <div style="font-size:12.5px;font-weight:600;color:var(--ink)">⚡ 检测到本机隧道助手已就绪（<code>${escape(connectorState.localHelperBaseUrl || DEFAULT_CONNECTOR_BASE)}</code>）</div>
          <p class="subtle-note" style="margin:3px 0 0">启用后无需手动填端口，也不用手敲 SSH 命令，网页内自动穿透跳板机并按用户名自动匹配端口。</p>
        </div>
        <button type="button" class="button secondary" data-action="connector-authorize-tunnel">启用跳板机自动打洞</button>
      </div>`
    : `<details class="remote-connect-legacy" ${connectorState.phase === 'not_installed' && connectorState.note ? 'open' : ''}>
        <summary>服务器在机房跳板机后、无法直接访问？启用本机隧道助手（可选）</summary>
        ${connectorState.phase === 'not_installed' && connectorState.note ? `<p class="error-text" style="margin:8px 0 4px">${escape(connectorState.note)}</p>` : ''}
        <p class="subtle-note" style="margin-top:8px">直连或已在终端跑 <code>spiceowl open</code> 时无需安装任何本地程序；若希望纯网页一键穿透跳板机且免填端口，可装一次轻量本机隧道助手（Windows 解压后双击 <code>Install SpiceOwl Connector.bat</code>，如遇 SmartScreen 提示点「更多信息 → 仍要运行」）。</p>
        <div class="dialog-actions">
          <a class="button secondary" href="${demoRepository}/archive/refs/heads/${escape(demoSource().branch)}.zip" target="_blank" rel="noopener noreferrer">下载安装包 (.zip)</a>
          <button type="button" class="button secondary" data-action="connector-wake-legacy">检测 / 唤起本机助手</button>
        </div>
      </details>`;
  return `
    ${detectedBanner}
    <div class="remote-connect-card">
      <h3>连接 SpiceOwl Server（个人电脑零下载）</h3>
      <p class="subtle-note">输入服务器地址和<strong>自定义密码 / 8 位短配对码</strong>（或粘贴/导入 <code>connection-info.txt</code> / <code>spwlink1_...</code>）：</p>
      <form id="remote-connect-form" data-bridge="0" class="server-login-form" autocomplete="off">
        <div class="remote-code-label-row">
          <label for="remote-connect-code">一键连接码（可选 · 粘贴或导入 <code>connection-info.txt</code> / <code>server.token</code>）</label>
          <label class="remote-file-import-btn">导入文件<input id="remote-connect-code-file" type="file" accept=".token,.code,.txt,text/plain" hidden ${connectorState.serverBusy ? 'disabled' : ''}></label>
        </div>
        <input id="remote-connect-code" name="connect_code" type="text" value="${escapeAttr(connectorState.connectCodeInput || '')}" placeholder="粘贴 spwlink1_... 或点右侧导入 connection-info.txt / server.token" ${connectorState.serverBusy ? 'disabled' : ''}>
        ${parsedNoteHtml}
        <label for="remote-server-url">服务器地址</label>
        <input id="remote-server-url" name="url" type="text" required value="${escapeAttr(connectorState.serverUrlInput || DEFAULT_CONNECTOR_BASE)}" placeholder="http://127.0.0.1:18765 或内网服务器地址" ${connectorState.serverBusy ? 'disabled' : ''}>
        <label for="remote-server-token">登录密码 / 8 位配对码 / Token</label>
        <input id="remote-server-token" name="token" type="password" required value="${escapeAttr(connectorState.serverTokenInput || '')}" placeholder="输入自定义密码或 8 位短配对码（如 K7M9-P4QX）" ${connectorState.serverBusy ? 'disabled' : ''}>
        <label class="server-login-check"><input id="remote-server-remember" type="checkbox" ${connectorState.serverRemember ? 'checked' : ''}> 在此浏览器记住登录会话（仅存会话令牌，不存明文密码）</label>
        ${errHtml}
        <div class="dialog-actions">
          <button type="button" class="button secondary" data-action="connector-close">取消</button>
          <button type="submit" class="button primary" ${connectorState.serverBusy ? 'disabled' : ''}>${connectorState.serverBusy ? '正在验证连接…' : '登录并连接服务器'}</button>
        </div>
      </form>
      <p class="subtle-note" style="margin-top:8px">💡 若已在终端执行 <code>spiceowl open</code>，浏览器会自动弹出并免输密码进入工作台。</p>
    </div>
    ${helperSection}
    <details class="remote-connect-legacy" style="margin-top:10px">
      <summary>只想在终端用命令行（纯 CLI 轻量化模式 · 无需网页与后台常驻）</summary>
      <p class="subtle-note" style="margin-top:8px">零第三方依赖，不注册协议、不开机自启、不弹浏览器：</p>
      <pre class="public-command" style="margin:8px 0"># macOS / Linux
curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/${escape(demoSource().branch)}/scripts/install-cli.sh | sh

# Windows PowerShell
irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/${escape(demoSource().branch)}/scripts/install-cli.ps1 | iex</pre>
      <div class="dialog-actions"><a class="button secondary" href="#local" data-action="connector-close">查看完整纯 CLI 速查指南</a></div>
    </details>`;
}

function renderConnectorDialog() {
  const box = $('#connector-dialog-content');
  if (!box) return;
  if (connectorState.phase === 'upgrade_required') {
    const zipUrl = `${demoRepository}/archive/refs/heads/${escape(demoSource().branch)}.zip`;
    box.innerHTML = `<div class="direct-rec-integrity"><strong>⚠️ 本机 SpiceOwl Connector 版本较旧</strong><span>·</span><code>${escape(connectorState.baseUrl)}</code></div><p class="subtle-note">${escape(connectorState.note || '当前后台运行的本机连接器缺少「SSH 图形化配置向导（/ssh/setup）」接口。')}</p><p class="subtle-note">请下载最新安装包并<strong>确保解压后双击新目录中的</strong> <code>Install SpiceOwl Connector.command</code>（macOS）或 <code>Install SpiceOwl Connector.bat</code>（Windows）。</p><div class="dialog-actions"><a class="button secondary" href="${zipUrl}" target="_blank" rel="noopener noreferrer">下载最新版安装包 (.zip)</a><button type="button" class="button secondary" data-action="connector-close">稍后再说</button><button type="button" class="button primary" data-action="connector-upgrade-retry">我已升级，重新连接</button></div>`;
    return;
  }
  if (connectorState.connected) {
    const isRemote = connectorState.mode === 'remote_server';
    const ownerSuffix = connectorState.remoteOwnerUser ? ` · 用户 ${connectorState.remoteOwnerUser}` : '';
    const label = isRemote
      ? `🟢 远程 SpiceOwl Server 已连接${connectorState.remoteProfileName ? ` (${connectorState.remoteProfileName}${ownerSuffix})` : (ownerSuffix ? ` (${connectorState.remoteOwnerUser})` : '')}`
      : '🟢 本机 SpiceOwl Connector 已连接';
    const desc = isRemote
      ? '当前网页已连上你的远程 SpiceOwl Server：可直接在网页管理本机与内网算力、提交 SSH/LSF/Slurm 仿真、查看波形切片与 24h 夜间值守记录。'
      : '本机连接器已在线：可直接使用本机直连工作台，或在下方一键自动穿透跳板机连入远程 EDA 服务器。';
    const notesHtml = isRemote && connectorState.remoteAutoNotes?.length
      ? `<div class="remote-autoconfig-pill" style="margin-bottom:10px">${escape(connectorState.remoteAutoNotes.join(' · '))}</div>`
      : '';
    const switcherHtml = (!isRemote && hasLocalTunnelBridge()) || (isRemote && hasLocalTunnelBridge() && connectorState.showRemoteSwitcher)
      ? `<div style="margin-top:12px">${renderRemoteConnectFormHtml({bridgeMode: true})}</div>`
      : '';
    const switchBtn = isRemote && hasLocalTunnelBridge() && !connectorState.showRemoteSwitcher
      ? `<button type="button" class="button secondary" data-action="remote-switch-open">切换 / 连接其他服务器</button>`
      : '';
    box.innerHTML = `<div class="direct-rec-integrity"><strong>${escape(label)}</strong><span>·</span><code>${escape(connectorState.baseUrl)}</code>${connectorState.version ? `<span>· v${escape(connectorState.version)}</span>` : ''}</div><p class="subtle-note">${escape(desc)}</p>${notesHtml}<div class="dialog-actions">${switchBtn}<button type="button" class="button secondary" data-action="connector-disconnect">断开连接（切回网页预览）</button><button type="button" class="button primary" data-action="connector-close">返回工作台</button></div>${switcherHtml}`;
    return;
  }
  if (connectorState.phase === 'probing' || connectorState.phase === 'waking') {
    const msg = connectorState.phase === 'probing'
      ? `正在探测服务器 (${connectorState.baseUrl}/health)…`
      : '正在通过 spiceowl://start 唤起本机连接器（等待最多 4 秒）…';
    box.innerHTML = `<p class="subtle-note">${escape(msg)}</p><div class="dialog-actions"><button type="button" class="button secondary" data-action="connector-close">取消</button></div>`;
    return;
  }
  if (connectorState.phase === 'ready_to_pair') {
    box.innerHTML = `<div class="direct-rec-integrity"><strong>✓ 已检测到本机 SpiceOwl Connector 在线！</strong><span>·</span><code>${escape(connectorState.baseUrl)}</code></div><p class="subtle-note">点击下方按钮完成一次性网页授权后，即可在本网页内全自动配置并穿透跳板机连接任意远程 EDA 服务器。</p><div class="dialog-actions"><button type="button" class="button secondary" data-action="connector-close">稍后再连</button><button type="button" class="button primary" data-action="connector-authorize">确认授权连接</button></div>`;
    return;
  }
  if (connectorState.phase === 'not_installed' && ['codex', 'ssh', 'ssh_setup'].includes(connectorState.afterConnect)) {
    const zipUrl = `${demoRepository}/archive/refs/heads/${escape(demoSource().branch)}.zip`;
    const needLabel = connectorState.afterConnect === 'codex'
      ? '连接本机 AI Agent（Codex / Gemini / Claude Code 等）'
      : '读取本机 ~/.ssh/config 并接入 EDA 服务器';
    box.innerHTML = `<div class="remote-connect-card">
      <h3>安装一次 SpiceOwl 本机连接器（免管理员）</h3>
      <p class="subtle-note">${escape(needLabel)}需要先安装轻量本机连接器（仅 3.4 MB，之后永远留在本网页操作，无需再敲命令）：</p>
      ${connectorState.note ? `<p class="error-text" style="margin:6px 0">${escape(connectorState.note)}</p>` : ''}
      <div class="public-feature-grid" style="margin:10px 0">
        <article><strong>Windows：</strong>解压后双击 <code>Install SpiceOwl Connector.bat</code>（首次如遇 SmartScreen 拦截，点「更多信息 → 仍要运行」）。</article>
        <article><strong>macOS：</strong>解压后双击 <code>Install SpiceOwl Connector.command</code>（自动配置后台常驻）。</article>
      </div>
      <div class="dialog-actions">
        <a class="button primary" href="${zipUrl}" target="_blank" rel="noopener noreferrer">下载安装包 (.zip)</a>
        <button type="button" class="button secondary" data-action="connector-wake-legacy">我已安装，重新检测 / 唤起</button>
        <button type="button" class="button secondary" data-action="connector-close">取消</button>
      </div>
    </div>
    <details class="remote-connect-legacy" style="margin-top:10px">
      <summary>已有远程 SpiceOwl Server？免装本机助手直接登录</summary>
      <div style="margin-top:10px">${renderRemoteConnectFormHtml({bridgeMode: false})}</div>
    </details>`;
    return;
  }
  box.innerHTML = renderRemoteConnectFormHtml({bridgeMode: hasLocalTunnelBridge()});
}

async function startConnectorFlow({openModal = true, wakeLegacy = false} = {}) {
  const dlg = $('#connector-dialog');
  if (connectorState.connected) {
    connectorState.phase = 'connected';
    if (hasLocalTunnelBridge()) {
      await loadRemoteConnectContext(false);
    }
    renderConnectorDialog();
    if (openModal && dlg && !dlg.open) dlg.showModal();
    return;
  }
  if (hasLocalTunnelBridge() && !wakeLegacy) {
    await loadRemoteConnectContext(true);
    connectorState.phase = 'remote_login';
    renderConnectorDialog();
    if (openModal && dlg && !dlg.open) dlg.showModal();
    return;
  }
  connectorState.serverError = '';
  connectorState.note = '';
  connectorState.directOpenHintUrl = '';
  connectorState.localHelperDetected = false;
  connectorState.localHelperBaseUrl = '';
  connectorState.remoteDetected = false;
  connectorState.phase = 'probing';
  renderConnectorDialog();
  if (openModal && dlg && !dlg.open) dlg.showModal();
  const wantsLocalPair = wakeLegacy || ['codex', 'ssh', 'ssh_setup'].includes(connectorState.afterConnect);
  let found = await discoverConnectorHealth(connectorState.baseUrl, 900);
  if (found) {
    connectorState.version = found.health.version || '';
    connectorState.capabilities = found.health.capabilities && typeof found.health.capabilities === 'object' ? found.health.capabilities : null;
    if (found.health.auth_required) {
      connectorState.baseUrl = found.baseUrl;
      connectorState.serverUrlInput = found.baseUrl;
      connectorState.remoteDetected = true;
      connectorState.phase = 'remote_login';
    } else if (wantsLocalPair) {
      connectorState.baseUrl = found.baseUrl;
      connectorState.phase = 'ready_to_pair';
    } else {
      // Do NOT hijack the remote Token login dialog with a blocking local-connector screen!
      connectorState.localHelperDetected = true;
      connectorState.localHelperBaseUrl = found.baseUrl;
      connectorState.phase = 'remote_login';
    }
    renderConnectorDialog();
    return;
  }
  if (wantsLocalPair) {
    connectorState.phase = 'waking';
    renderConnectorDialog();
    triggerConnectorUriScheme();
    const deadline = Date.now() + 4000;
    while (Date.now() < deadline) {
      await new Promise(r => setTimeout(r, 500));
      found = await discoverConnectorHealth(connectorState.baseUrl, 800);
      if (found) {
        connectorState.baseUrl = found.baseUrl;
        connectorState.version = found.health.version || '';
        connectorState.capabilities = found.health.capabilities && typeof found.health.capabilities === 'object' ? found.health.capabilities : null;
        if (found.health.auth_required) {
          connectorState.serverUrlInput = found.baseUrl;
          connectorState.remoteDetected = true;
          connectorState.phase = 'remote_login';
        } else {
          connectorState.localHelperDetected = true;
          connectorState.localHelperBaseUrl = found.baseUrl;
          connectorState.phase = 'ready_to_pair';
        }
        renderConnectorDialog();
        return;
      }
    }
    connectorState.note = '未检测到本机 SpiceOwl Connector（已尝试通过 spiceowl://start 唤醒）。若尚未安装，请先下载安装包并双击安装脚本；若已安装，请确认系统未拦截端口或重新运行安装脚本。';
  }
  connectorState.phase = 'not_installed';
  renderConnectorDialog();
}

function openConnectorAuthorizationPopup() {
  const url = `${connectorState.baseUrl}/connect?origin=${encodeURIComponent(location.origin)}`;
  const popup = window.open(url, 'spiceowl_connector_pair', 'width=520,height=520,resizable=yes,scrollbars=yes');
  if (!popup) {
    toast('浏览器拦截了授权确认窗，请允许弹出窗口后重试。');
  }
}

function showConnectorUpgradeDialog(note = '') {
  connectorState.phase = 'upgrade_required';
  connectorState.note = note;
  renderConnectorDialog();
  const dlg = $('#connector-dialog');
  if (dlg && !dlg.open) dlg.showModal();
}

function openSshSetupWizard(alias = '') {
  const liveConnector = isConnectorLive();
  const base = liveConnector ? connectorState.baseUrl : '';
  const authTok = (liveConnector && connectorState.mode === 'remote_server')
    ? connectorState.token
    : (serverAuthState.required ? serverAuthState.token : '');
  const tokenParam = authTok ? `&token=${encodeURIComponent(authTok)}` : '';
  if (liveConnector && connectorState.capabilities?.ssh_setup !== true) {
    void (async () => {
      const health = await probeConnectorHealth(connectorState.baseUrl, 1200);
      if (health?.capabilities?.ssh_setup === true) {
        connectorState.version = health.version || connectorState.version;
        connectorState.capabilities = health.capabilities;
        const extra = alias ? `&alias=${encodeURIComponent(alias)}` : '';
        const url = `${base}/ssh/setup?origin=${encodeURIComponent(location.origin)}${extra}${tokenParam}`;
        const popup = window.open(url, 'spiceowl_ssh_setup', 'width=940,height=740,resizable=yes,scrollbars=yes');
        if (!popup) toast('浏览器拦截了 SSH 配置向导窗口，请允许弹出窗口后重试。');
        return;
      }
      showConnectorUpgradeDialog('当前运行的本机 SpiceOwl Connector 尚未包含 SSH 配置向导（/ssh/setup），需要升级到最新版连接器。');
    })();
    return;
  }
  const extra = alias ? `&alias=${encodeURIComponent(alias)}` : '';
  const url = `${base}/ssh/setup?origin=${encodeURIComponent(location.origin)}${extra}${tokenParam}`;
  const popup = window.open(url, 'spiceowl_ssh_setup', 'width=940,height=740,resizable=yes,scrollbars=yes');
  if (!popup) {
    toast('浏览器拦截了 SSH 配置向导窗口，请允许弹出窗口后重试。');
  }
}

async function quickConnectSshAlias(aliasName, {silentOnFail = false} = {}) {
  if (!aliasName || wizardState.busy) return null;
  wizardState.busy = true;
  wizardState.lastDiag = null;
  render();
  try {
    const res = await api('/api/wizard/quick-connect', {method: 'POST', body: {alias: aliasName}});
    wizardState.lastDiag = res.diagnosis || null;
    wizardState.lastProbe = res.probe || null;
    hostLiveState.loaded = false;
    await refresh();
    await refreshWizard();
    if (res.host?.host_id) {
      wizardDraft.selected_host_id = res.host.host_id;
    }
    if (res.ok && res.host) {
      toast(`🟢 ${aliasName} 已自动验证并加入服务器池！`);
    } else if (!silentOnFail) {
      const failStep = (res.diagnosis?.steps || []).find(s => !s.ok);
      toast(failStep ? `${aliasName}：${failStep.detail}` : `${aliasName} 尚未连通，可在配置向导中一键修复。`);
    }
    return res;
  } catch (error) {
    if (!silentOnFail) toast(error.message);
    return null;
  } finally {
    wizardState.busy = false;
    render();
  }
}

async function disconnectSshAlias(aliasName) {
  if (!aliasName || wizardState.busy) return null;
  wizardState.busy = true;
  render();
  try {
    const res = await api('/api/wizard/disconnect', {method: 'POST', body: {alias: aliasName}});
    wizardState.lastDiag = null;
    wizardState.lastProbe = null;
    hostLiveState.loaded = false;
    hostLiveState.byId.delete(aliasName);
    await Promise.all([refresh(), refreshWizard()]);
    toast(`已断开 ${aliasName}（本机 SSH 配置已保留，再次点击可重新连接）。`);
    return res;
  } catch (error) {
    toast(error.message);
    return null;
  } finally {
    wizardState.busy = false;
    render();
  }
}

window.addEventListener('message', async event => {
  const msg = event.data;
  if (msg && msg.type === 'spiceowl.ssh.updated') {
    const expectedOrigin = isHostedPages() ? connectorState.baseUrl : location.origin;
    if (event.origin !== expectedOrigin) return;
    if (!isPublicDemo()) {
      wizardState.loaded = false;
      hostLiveState.loaded = false;
      await Promise.all([refresh(), refreshWizard()]);
      if (msg.diagnosis_ok && msg.selected_alias && !msg.auto_connected && !msg.live_sync) {
        await quickConnectSshAlias(msg.selected_alias, {silentOnFail: true});
      } else {
        render();
        if (!msg.live_sync) {
          toast(msg.auto_connected
            ? '🟢 已自动连接新配置好的服务器！'
            : msg.selected_alias
            ? `🟢 已同步 SSH 配置（${msg.selected_alias}），点击即可连接。`
            : '🟢 已同步本机最新 SSH 服务器配置！');
        }
      }
    }
    return;
  }
  if (!isHostedPages()) return;
  const expectedOrigin = connectorState.localHelperBaseUrl || connectorState.baseUrl;
  if (event.origin !== connectorState.baseUrl && event.origin !== expectedOrigin) return;
  if (!msg || msg.type !== 'spiceowl.connector.authorized' || typeof msg.token !== 'string' || !msg.token) return;
  const bridgeOrigin = event.origin;
  const bridgeCaps = msg.capabilities && typeof msg.capabilities === 'object' ? msg.capabilities : connectorState.capabilities;
  saveLocalBridge(bridgeOrigin, msg.token, msg.version || connectorState.version, bridgeCaps);
  if (connectorState.afterConnect === 'remote_connect') {
    connectorState.afterConnect = '';
    connectorState.phase = 'remote_login';
    connectorState.serverError = '';
    await loadRemoteConnectContext(true);
    renderConnectorDialog();
    const dlg = $('#connector-dialog');
    if (dlg && !dlg.open) dlg.showModal();
    toast('🟢 网页跳板机自动打洞已启用，已载入你的服务器配置！');
    return;
  }
  connectorState.connected = true;
  connectorState.mode = 'local';
  connectorState.baseUrl = bridgeOrigin;
  connectorState.token = msg.token;
  connectorState.version = msg.version || connectorState.version;
  if (bridgeCaps) connectorState.capabilities = bridgeCaps;
  connectorState.phase = 'connected';
  try {
    sessionStorage.setItem(CONNECTOR_STORAGE_KEY, JSON.stringify({baseUrl: connectorState.baseUrl, token: connectorState.token, mode: 'local'}));
  } catch {}
  const dlg = $('#connector-dialog');
  if (dlg?.open) dlg.close();
  directState.loaded = false;
  resetWatchScriptState();
  wizardState.loaded = false;
  live.loaded = false;
  codexPanelState.loaded = false;
  try {
    const intent = connectorState.afterConnect;
    connectorState.afterConnect = '';
    await refresh();
    if (!isPublicDemo()) {
      await refreshWizard();
      if (isStandaloneAgent()) {
        await refreshCodexStatus();
        await loadAgentBackends({force: true});
        if (intent === 'codex' && !codexPanelState.status?.connected) {
          try {
            await api('/api/codex/connect', {method: 'POST', body: buildAgentConnectPayload()});
            await refreshCodexStatus();
            toast(`🟢 本机连接器与 ${activeAgentLabel()} 已全部连好！`);
          } catch (codexErr) {
            toast(`🟢 本机连接器已连好；${activeAgentLabel()} 连接未完成：` + codexErr.message);
          }
          render();
          return;
        }
      }
    }
    render();
    if (intent === 'ssh_setup') {
      toast('🟢 本机连接器已连好，正在打开本机 SSH 图形化配置向导…');
      openSshSetupWizard();
      return;
    }
    toast(intent === 'ssh'
      ? '🟢 本机连接器已连好，已自动识别你的 ~/.ssh/config 服务器列表！'
      : '🟢 已连接到本机 SpiceOwl Connector！现在可直接在当前网页使用真实 SSH 与本机 Agent。');
  } catch (error) {
    disconnectConnector();
    render();
    toast('连接器授权后同步失败：' + error.message);
  }
});

function publicDemoChrome() {
  const hosted = isHostedPages();
  const liveConn = isConnectorLive();
  const preview = isPublicDemo();
  const remoteLoggedIn = !hosted && serverAuthState.required && serverAuthState.authenticated;
  document.body.classList.toggle('public-demo', preview);
  document.title = 'SpiceOwl · Simulation workspace';
  if ($('#public-demo-banner')) $('#public-demo-banner').hidden = !preview;
  if ($('#public-github-link')) $('#public-github-link').hidden = !hosted;
  const connBtn = $('#connector-trigger');
  if (connBtn) {
    if (hosted) {
      connBtn.hidden = false;
      connBtn.dataset.action = 'connector-open';
      connBtn.classList.toggle('is-live', liveConn);
      const liveText = connectorState.mode === 'remote_server' ? '服务器已连接' : '本机已连接';
      connBtn.innerHTML = `<i class="conn-dot" aria-hidden="true"></i><span>${liveConn ? liveText : '连接服务器'}</span>`;
    } else if (remoteLoggedIn) {
      connBtn.hidden = false;
      connBtn.dataset.action = 'server-logout';
      connBtn.classList.add('is-live');
      connBtn.innerHTML = '<i class="conn-dot" aria-hidden="true"></i><span>已登录 · 退出</span>';
    } else {
      connBtn.hidden = true;
      connBtn.dataset.action = 'connector-open';
      connBtn.classList.remove('is-live');
    }
  }
  if (!hosted) {
    if (serverAuthState.required) {
      if ($('#workspace-scope')) $('#workspace-scope').textContent = serverAuthState.authenticated ? 'SpiceOwl Server · Live' : 'SpiceOwl Server · 未登录';
      if ($('.local-tag')) $('.local-tag').textContent = serverAuthState.authenticated ? 'SERVER' : 'LOCKED';
    }
    return;
  }
  const wsLabel = $('.workspace-label');
  if (wsLabel) wsLabel.classList.toggle('is-offline', !liveConn);
  $('#workspace-scope').textContent = liveConn
    ? (connectorState.mode === 'remote_server' ? 'SpiceOwl Server · Live' : 'Local Connector · Live')
    : 'SpiceOwl Web · 未连接';
  $('.local-tag').textContent = liveConn ? 'LIVE' : 'OFFLINE';
  $('.breadcrumb').textContent = 'SpiceOwl';
  $('.page-footer span').textContent = liveConn
    ? (connectorState.mode === 'remote_server' ? 'Connected to SpiceOwl Server · Remote execution' : 'Connected to local SpiceOwl Connector · Explicit SSH checks')
    : 'SpiceOwl Web · Connect SpiceOwl Server for live simulations';
  const metadata = window.SpiceOwlDemo?.metadata || {};
  const commit = /^[a-f0-9]{7,40}$/i.test(metadata.commit || '') ? metadata.commit.slice(0, 8) : 'unversioned';
  const date = typeof metadata.build_date === 'string' && /^\d{4}-\d{2}-\d{2}/.test(metadata.build_date) ? metadata.build_date.slice(0, 10) : 'date unavailable';
  if ($('#demo-build')) $('#demo-build').textContent = `${commit} · ${date}`;
  if (typeof window.SpiceOwlDemo?.request !== 'function' && $('[data-action="demo-reset"]')) $('[data-action="demo-reset"]').disabled = true;
  if ($('#demo-storage-notice')) {
    $('#demo-storage-notice').textContent = (state.demo_storage || window.SpiceOwlDemo?.storage_mode) === 'memory'
      ? '仅存于内存 (memory; resets on refresh)'
      : '使用服务器连接码或 Token 接入远程 EDA 算力';
  }
  const connMuted = $('#connection-dialog .muted');
  if (connMuted && preview) connMuted.textContent = '在浏览器内安全演练不同 AI 故障场景。不会连接任何外部 API，也无需填写密钥。';
}

function publicDirectPage() {
  return heading('DIRECT EXECUTION PREVIEW', '不依赖网关，直接驱动 SSH / LSF / Slurm 仿真。', '公共演示页面不连接 SSH 或集群调度器；在本地运行 SpiceOwl 即可直接使用。') + `<section class="panel public-info" data-public-demo-info="direct"><div class="panel-body"><span class="chip">LOCAL WORKFLOW</span><h2>三步在本地控制台完成直连仿真</h2><div class="public-feature-grid"><article><h3>1. 选主机或集群</h3><p>在 Simulation hosts 注册 OpenSSH 别名后，可按 CPU/内存自动选机，或指定 LSF / Slurm 登录节点。</p></article><article><h3>2. 冻结并提交</h3><p>Prepare 仅在本地冻结网表与校验和；Stage 写入隔离目录；Launch 具备原子防重发占位，断线不盲目重提。</p></article><article><h3>3. 盯守与五维报告</h3><p>支持后台 Watch、精准 Cancel、安全收集日志与波形，自动输出五维 Spectre 报告与 SOA/OOM 证据。</p></article></div><div class="public-info-links"><a class="button primary" href="#local">Run locally</a><a class="button secondary" href="./workflow.html">Explore workflow</a></div></div></section>`;
}

async function refreshWizard() {
  if (isPublicDemo() || wizardState.loading) return;
  wizardState.loading = true;
  try {
    const data = await api('/api/wizard/status');
    wizardState.status = data;
    wizardState.error = null;
    const aliases = data.ssh_aliases || [];
    if (!wizardDraft.ssh_target && aliases.length) {
      applySshAliasToDraft(aliases[0]);
    }
    const hosts = data.workspace?.hosts || [];
    if (!wizardDraft.selected_host_id && hosts.length) {
      wizardDraft.selected_host_id = hosts[0].host_id;
    }
    if (wizardState.firstSim?.run?.run_id) {
      try {
        const d = await api(`/api/direct/runs/${encodeURIComponent(wizardState.firstSim.run.run_id)}`);
        wizardState.firstSim = {...wizardState.firstSim, run: d.run, report: d.report || null};
      } catch { /* Keep previous snapshot if removed */ }
    } else if (data.workspace?.first_sim_runs?.length) {
      wizardState.firstSim = {run: data.workspace.first_sim_runs[0], template_id: 'saved'};
    }
  } catch (error) {
    wizardState.error = error.message;
  } finally {
    wizardState.loaded = true;
    wizardState.loading = false;
    if (!location.hash || location.hash === '#quickstart') render();
  }
}

function applySshAliasToDraft(aliasObj) {
  if (!aliasObj) return;
  wizardDraft.alias_pick = aliasObj.alias;
  wizardDraft.ssh_target = aliasObj.alias;
  wizardDraft.host_id = aliasObj.alias.replace(/[^A-Za-z0-9_-]/g, '-');
  wizardDraft.label = `EDA Server (${aliasObj.alias})`;
  if (aliasObj.hostname) wizardDraft.expected_host = aliasObj.hostname.split('.')[0];
  if (aliasObj.user) wizardDraft.expected_user = aliasObj.user;
}

function quickstartPage() {
  const pub = isPublicDemo();
  const isRemoteServerView = !pub && (state?.server_mode === true || connectorState.mode === 'remote_server');
  const codexConnected = !pub && Boolean(codexPanelState.status?.connected);
  const st = wizardState.status;
  const aliases = st?.ssh_aliases || [];
  const hosts = st?.workspace?.hosts || state.hosts || [];
  const localHostIdSet = new Set(st?.workspace?.local_host_ids || []);
  const isAliasVerified = a => {
    if (a.verified === true) return true;
    const norm = String(a.alias || '').replace(/[^A-Za-z0-9_-]/g, '-');
    return hosts.some(h => h.last_probe?.identity?.verified && (
      h.host_id === a.alias
      || h.host_id === norm
      || (a.registered_host_id && h.host_id === a.registered_host_id)
    ));
  };
  const verifiedAliasCount = pub ? 0 : aliases.filter(isAliasVerified).length;
  const verifiedHosts = pub ? [] : hosts.filter(h => h.last_probe?.identity?.verified);
  const localVerifiedHosts = verifiedHosts.filter(h => localHostIdSet.has(h.host_id) || String(h.label || '').includes('本机算力'));
  const totalVerifiedHosts = Math.max(verifiedAliasCount, verifiedHosts.length);

  const codexNeedsRecovery = !pub && Boolean(codexPanelState.status?.recovery_required);
  const codexStatusTag = codexConnected
    ? '<span class="home-status-tag ready">● 已连接</span>'
    : codexNeedsRecovery
    ? '<span class="home-status-tag amber">● 上次会话中断待解锁</span>'
    : pub
    ? '<span class="home-status-tag">网页一键授权</span>'
    : '<span class="home-status-tag">待连接</span>';

  const agentLabel = activeAgentLabel();
  const selBackendId = effectiveAgentBackendId();
  const selBackendMeta = agentBackendMeta(selBackendId);
  const isMcpMode = !pub && codexPanelState.connectMode === 'mcp';
  const homeBackendPicker = (!pub && !codexNeedsRecovery && codexPanelState.backends.length > 0 && (!codexConnected || isMcpMode))
    ? `<div class="home-agent-picker"><select id="home-agent-backend" aria-label="选择本机 AI Agent" ${codexPanelState.busy || codexPanelState.mcpBusy ? 'disabled' : ''}>${renderAgentBackendOptions(selBackendId)}</select>${renderAgentProtocolToggle()}${!isMcpMode && selBackendMeta && !selBackendMeta.installed && selBackendMeta.install_hint ? `<small class="subtle-note">未检测到本机 CLI，可先安装：<code>${escape(selBackendMeta.install_hint)}</code></small>` : ''}</div>`
    : (!pub && codexConnected && !codexNeedsRecovery ? renderAgentProtocolToggle() : '');

  const recSnap = codexNeedsRecovery ? codexPanelState.recoverySnapshot : null;
  const recTools = (recSnap?.unresolved_approvals || []).map(a => a?.params?.tool || a?.method).filter(Boolean);
  const codexBtn = isMcpMode
    ? renderMcpModePanel({compact: true})
    : codexConnected
    ? '<a class="button primary" href="#direct">打开 Agent 仿真助手 →</a>'
    : codexNeedsRecovery
    ? `<div class="home-recovery-box">${recSnap
        ? `<p class="subtle-note">挂起记录：${recTools.length ? `未完成审批 <code>${escape(recTools.join(', '))}</code>` : `受影响请求 ${recSnap.interrupted_requests.length} 条`}（未自动重放）。</p>${recSnap.has_possible_side_effects ? `<label class="direct-check-row" style="margin:6px 0"><input id="codex-rec-confirm" type="checkbox" ${codexPanelState.recoveryConfirmed ? 'checked' : ''}> 我已核对远端无重复任务，确认归档旧会话</label>` : ''}<button type="button" class="button primary" data-action="codex-reconcile" data-reconnect="1" ${codexPanelState.busy || (recSnap.has_possible_side_effects && !codexPanelState.recoveryConfirmed) ? 'disabled' : ''}>归档旧会话并重新连接</button>`
        : `<button type="button" class="button primary" data-action="codex-inspect-recovery" ${codexPanelState.busy ? 'disabled' : ''}>检查中断详情并解锁</button>`}</div>`
    : `<button type="button" class="button primary" data-action="home-connect-codex" ${codexPanelState.busy ? 'disabled' : ''}>${codexPanelState.busy ? `正在连接 ${escape(agentLabel)}…` : `一键连接 ${escape(agentLabel)}`}</button>`;

  const isEmbeddedCircuitGit = isCircuitGitEmbedded() || (!pub && state.agent_channel?.mode === 'embedded_in_circuitgit');

  const agentSection = isRemoteServerView ? `
    <section class="home-section" aria-label="服务端守夜与外部 Agent 接入">
      <div class="home-section-head">
        <h2><span class="home-step-num">1</span> 服务端夜间守夜与 AI Agent 接入</h2>
        <span class="home-status-tag ready">● L1 确定性守夜 24h 在线（合盖不断）</span>
      </div>
      <div class="home-agent-grid">
        <article class="home-agent-card featured is-connected">
          <div>
            <div class="home-agent-top"><span class="home-agent-icon" aria-hidden="true">☾</span><span class="home-status-tag ready">● 服务端常驻</span></div>
            <h3>夜间自治守夜（无需联网）</h3>
            <p>当前 SpiceOwl Server 常驻在 EDA 算力机上：电脑合盖后照常盯守队列，遇 OOM 自动扩容重提、FlexLM 退避并自动回收波形。</p>
          </div>
          <a class="button primary" href="#direct">进入仿真与夜间值守 →</a>
        </article>
        <article class="home-agent-card">
          <div>
            <div class="home-agent-top"><span class="home-agent-icon" aria-hidden="true">✧</span><span class="home-status-tag">复用个人订阅</span></div>
            <h3>本机 Codex / Claude 接入</h3>
            <p>算力机保持离线安全；在你个人电脑的 Codex / Claude Code 中用轻量命令 <code>spiceowl remote api GET /api/direct/runs</code> 即可按标准 API 读取状态并复用订阅。</p>
          </div>
          <a class="button secondary" href="#overview">查看仿真总览与报告 →</a>
        </article>
      </div>
    </section>` : isEmbeddedCircuitGit ? `
    <section class="home-section" aria-label="ChipDock 统一 AI 助手" data-agent-channel="circuitgit" data-agent-mode="embedded_in_circuitgit">
      <div class="home-section-head">
        <h2><span class="home-step-num">1</span> ChipDock 统一 AI 助手</h2>
        <span class="home-status-tag ready">● 单一 AI 通道 · 不重复启动第二个 Agent</span>
      </div>
      <div class="home-agent-grid">
        <article class="home-agent-card featured is-connected">
          <div>
            <div class="home-agent-top"><span class="home-agent-icon" aria-hidden="true">◉</span><span class="home-status-tag ready">● 由 ChipDock 统一承载</span></div>
            <h3>ChipDock 统一 AI（ACP / MCP）</h3>
            <p>所有 AI 对话（Codex · Claude · Gemini · DeepSeek · Cursor · OpenCode · Kimi）与仿真工具调用均通过 ChipDock 唯一 AI 窗口与统一 MCP 入口完成，SpiceOwl 专注算力池、仿真执行、波形与夜间守夜。</p>
          </div>
          <div class="direct-actions">
            ${isCircuitGitEmbedded()
              ? '<button type="button" class="button primary" data-action="circuitgit-ask-agent" data-prompt="请结合当前 SpiceOwl 仿真上下文，协助我检查服务器池、配置并提交仿真。">✧ 在 ChipDock AI 中继续</button>'
              : `<a class="button primary" href="${circuitGitEntry}" target="_blank" rel="noopener noreferrer">前往 ChipDock ↗</a>`}
            <a class="button secondary" href="#direct">进入仿真与夜间值守 →</a>
          </div>
        </article>
      </div>
    </section>` : `
    <section class="home-section" aria-label="连接 AI Agent">
      <div class="home-section-head">
        <h2><span class="home-step-num">1</span> 连接你的 AI Agent</h2>
        <span class="home-status-tag ${codexConnected ? 'ready' : ''}">${codexConnected ? `● ${escape(agentLabel)} 已就绪，可接收夜间异常交接` : codexNeedsRecovery ? '上次重启/断线有未决请求，先归档解锁即可恢复连接' : '支持 Codex 原生与 Gemini / Claude / Kimi 等 ACP Agent，复用本机订阅'}</span>
      </div>
      <div class="home-agent-grid">
        <article class="home-agent-card featured ${codexConnected ? 'is-connected' : ''}">
          <div>
            <div class="home-agent-top"><span class="home-agent-icon" aria-hidden="true">✧</span>${codexStatusTag}</div>
            <h3>${escape(pub ? 'Codex / Gemini (ACP)' : agentLabel)}</h3>
            <p>${codexNeedsRecovery ? '上次连接器重启或断线时有一条未完成的 Agent 请求被安全挂起（防止自动重放），归档解锁后即可重新连接。' : '直接复用本机已登录的 Codex 或 ACP Agent（Gemini、Claude Code、Kimi、OpenCode 等），零 API Key 手填并自动挂载 SpiceOwl 仿真工具。'}</p>
            ${homeBackendPicker}
          </div>
          ${codexBtn}
        </article>
        <article class="home-agent-card">
          <div>
            <div class="home-agent-top"><span class="home-agent-icon" aria-hidden="true">◉</span><span class="home-status-tag">协同模式</span></div>
            <h3>ChipDock</h3>
            <p>与原理图和 Git 共用同一条 Agent 对话窗口，不重复启动第二个助手。</p>
          </div>
          <a class="button secondary" href="${circuitGitEntry}" target="_blank" rel="noopener noreferrer">前往 ChipDock ↗</a>
        </article>
      </div>
    </section>`;

  let serverInner = '';
  if (pub) {
    serverInner = `
      <div class="home-server-row">
        <div class="home-server-copy">
          <h3>连接你的 EDA 仿真服务器</h3>
          <p>无需手写配置文件或复杂表单。连上本机连接器后，已有 SSH 别名点一下即通；新服务器在向导里只需填地址和用户名。</p>
        </div>
        <div class="direct-actions">
          <button type="button" class="button primary" data-action="home-connect-ssh">一键识别我的 SSH 服务器</button>
          <button type="button" class="button secondary" data-action="open-ssh-setup-wizard">新增服务器向导 ↗</button>
        </div>
      </div>`;
  } else {
    const jumpTargets = new Set(aliases.flatMap(a => String(a.proxy_jump || '').split(',').map(s => s.trim()).filter(Boolean)));
    const orderedAliases = [
      ...aliases.filter(a => !jumpTargets.has(a.alias) || isAliasVerified(a)),
      ...aliases.filter(a => jumpTargets.has(a.alias) && !isAliasVerified(a)),
    ];
    const aliasChips = orderedAliases.map(a => {
      const isOk = isAliasVerified(a);
      const isJumpOnly = !isOk && jumpTargets.has(a.alias);
      const tip = isOk
        ? '已连接 · 再次点击断开连接（保留本机 SSH 配置）'
        : isJumpOnly
        ? '跳板机节点（供目标机中转）· 如需直接连接也可点击'
        : '未连接 · 点击立即验证并连接';
      const subText = (isJumpOnly ? '跳板机 · ' : '') + (a.hostname ? `${a.user ? a.user + '@' : ''}${a.hostname}` : '');
      return `<button type="button" class="home-alias-btn ${isOk ? 'verified' : (isJumpOnly ? 'is-jump' : '')}" data-action="home-quick-ssh" data-alias="${escape(a.alias)}" data-verified="${isOk ? '1' : '0'}" title="${escape(tip)}" ${wizardState.busy ? 'disabled' : ''}><span>${isOk ? '✓ ' : ''}${escape(a.alias)}</span>${subText ? `<small>${escape(subText)}</small>` : ''}</button>`;
    }).join('');
    const diagFailed = wizardState.lastDiag && !wizardState.lastDiag.ok;
    const failedStep = diagFailed ? (wizardState.lastDiag.steps || []).find(s => !s.ok) : null;
    const probeHost = wizardState.lastProbe?.identity?.hostname || wizardState.lastProbe?.identity?.actual_host || wizardState.lastDiag?.remote?.hostname || '';
    const probeUser = wizardState.lastProbe?.identity?.username || wizardState.lastProbe?.identity?.actual_user || wizardState.lastDiag?.remote?.username || '';
    const statusBanner = wizardState.lastProbe?.identity?.verified && !wizardState.lastProbe?.error
      ? `<div class="wf-mode-banner exact">${chip('SSH 已连通 ✓', 'green')}<span>${probeHost || probeUser ? `主机 <code>${escape(probeHost || '—')}</code> · 用户 <code>${escape(probeUser || '—')}</code>` : '已通过身份与连通性验证'}</span></div>`
      : diagFailed
      ? `<div class="wf-mode-banner preview">${chip('需要配置', 'amber')}<span>${escape(failedStep?.detail || '尚未连通，请在配置向导中完成指纹或免密设置。')}</span><button type="button" class="button primary small" data-action="open-ssh-setup-wizard" data-alias="${escape(wizardState.lastDiag.alias || '')}">在向导中一键修复 ↗</button></div>`
      : wizardState.lastProbe?.error
      ? `<div class="wf-mode-banner preview">${chip('未通过', 'red')}<span>${escape(wizardState.lastProbe.error.message || '请核对 SSH 别名与免密配置。')}</span></div>`
      : '';
    const localHostChips = localVerifiedHosts.map(h => {
      const toolKinds = (h.tools || []).map(t => t.kind).filter(Boolean);
      const toolText = toolKinds.length ? `本机直跑 · ${toolKinds.join('/')}` : '本机直跑 · 零 SSH';
      return `<a class="home-alias-btn verified" href="#direct" title="当前服务端所在算力机已自动纳管，点击直接进入仿真"><span>✓ ${escape(h.label || h.host_id)}</span><small>${escape(toolText)}</small></a>`;
    }).join('');
    const hasAnyReady = aliases.length > 0 || localVerifiedHosts.length > 0;
    serverInner = wizardState.loading && !wizardState.loaded && !hasAnyReady
      ? `<div class="home-server-row"><div class="home-server-copy"><h3>正在识别 EDA 仿真服务器…</h3><p>正在读取当前算力机与已保存的服务器列表。</p></div></div>`
      : hasAnyReady
      ? `
      <div class="home-server-row">
        <div class="home-server-copy">
          <h3>${totalVerifiedHosts ? `已就绪 ${totalVerifiedHosts} 台 EDA 服务器` : `已发现 ${aliases.length} 个 SSH 服务器，点一下直接连通`}</h3>
          <p>${localVerifiedHosts.length ? '当前服务器已作为本机算力节点自动纳管（零 SSH 直接浏览电路库、跑仿真、读波形）；如需顺带纳管同机房其他服务器，点右侧添加内网 SSH。' : (verifiedAliasCount ? '绿色为已连接，再点一下可断开连接（保留 SSH 配置）；未连接点一下即连，新增或编辑点右侧配置向导。' : '点击下方任意服务器即可自动识别主机与仿真器并完成连通（无需填写复杂表单）。')}</p>
        </div>
        <div class="direct-actions">
          <button type="button" class="button primary small" data-action="open-ssh-setup-wizard">+ 添加其他服务器 (SSH) ↗</button>
          <button type="button" class="button secondary small" data-action="wizard-refresh" ${wizardState.loading ? 'disabled' : ''}>刷新</button>
          <a class="button secondary small" href="#hosts">服务器池 →</a>
        </div>
      </div>
      <div class="home-alias-list">${localHostChips}${aliasChips}</div>
      ${statusBanner}
      <details class="home-advanced" ${wizardState.firstSim?.run ? 'open' : ''}>
        <summary>进阶：跑一条零 PDK 烟雾仿真测试 / 高级手动配置</summary>
        ${renderLocalEdaOnboardingPanel()}
      </details>`
      : `
      <div class="home-server-row">
        <div class="home-server-copy">
          <h3>还没有配置 SSH 服务器</h3>
          <p>打开图形化向导，只需填服务器地址和用户名（可选跳板机），密钥、指纹和连通校验全自动搞定。</p>
        </div>
        <div class="direct-actions">
          <button type="button" class="button primary" data-action="open-ssh-setup-wizard">+ 打开 SSH 配置向导 ↗</button>
          <button type="button" class="button secondary small" data-action="wizard-refresh" ${wizardState.loading ? 'disabled' : ''}>刷新</button>
        </div>
      </div>
      ${statusBanner}`;
  }

  const serverSection = `
    <section class="home-section" aria-label="连接 EDA 服务器">
      <div class="home-section-head">
        <h2><span class="home-step-num">2</span> ${isRemoteServerView ? '已纳管的 EDA 仿真服务器池' : '连接你的 EDA 仿真服务器'}</h2>
        <span class="home-status-tag ${totalVerifiedHosts ? 'ready' : ''}">${totalVerifiedHosts ? `● ${totalVerifiedHosts} 台已验证` : '复用本机 OpenSSH · 零密钥上云'}</span>
      </div>
      <div class="home-server-card">${serverInner}</div>
    </section>`;

  const nextStepSection = `
    <section class="home-section" aria-label="下一步">
      <div class="home-section-head">
        <h2><span class="home-step-num">3</span> 下一步</h2>
        <span class="home-status-tag ${totalVerifiedHosts ? 'ready' : ''}">${totalVerifiedHosts ? `已就绪 ${totalVerifiedHosts} 台服务器` : '连接服务器后即可查看实时资源'}</span>
      </div>
      <div class="home-next-card">
        <div class="home-server-copy">
          <h3>查看服务器池资源情况</h3>
          <p>${totalVerifiedHosts ? `前往下一页查看当前已就绪的 ${totalVerifiedHosts} 台服务器的 CPU、内存、磁盘占用，以及正在运行的仿真情况。` : '前往下一页查看所有已连接服务器的 CPU、内存、磁盘占用，以及当前正在运行的仿真情况。'}</p>
        </div>
        <a class="button primary" href="#hosts" data-action="home-next-hosts">查看服务器池资源 →</a>
      </div>
    </section>`;

  const cliEntrySection = pub ? `
    <details class="home-advanced" style="margin-top:14px" data-cli-quickstart="1">
      <summary>只想用命令行（纯 CLI 轻量化入口 · 不开网页 · 无后台常驻）</summary>
      <div style="padding-top:10px">
        <p class="subtle-note" style="margin:0 0 8px">SpiceOwl 是零第三方依赖的 Python 3.11+ CLI 包，可直接一行安装到用户 <code>PATH</code>，无需连接器与浏览器：</p>
        <pre class="public-command" style="margin:8px 0"># macOS / Linux
curl -fsSL https://raw.githubusercontent.com/spiceowl-dev/spiceowl/${escape(demoSource().branch)}/scripts/install-cli.sh | sh

# Windows PowerShell
irm https://raw.githubusercontent.com/spiceowl-dev/spiceowl/${escape(demoSource().branch)}/scripts/install-cli.ps1 | iex

# 初始化并一键运行仿真（Ctrl-C 仅退出前台监控，绝不杀远端任务）
spiceowl init
spiceowl direct run --netlist ./tb.scs --host &lt;host_id&gt;</pre>
        <div class="direct-actions">
          <a class="button secondary small" href="#local">查看完整 CLI 与连接器安装说明 →</a>
          <a class="button secondary small" href="${demoDocument('docs/cli-guide.md')}" target="_blank" rel="noopener noreferrer">纯 CLI 指南 ↗</a>
        </div>
      </div>
    </details>` : '';

  return `
    <div class="home-shell">
      <header class="home-hero">
        <div class="home-hero-kicker">🦉 SPICEOWL · AGENT SIMULATION MANAGER</div>
        <h1>你去休息，仿真我盯。</h1>
        <p>只需在当前网页完成两步授权连接：接入你的 AI Agent 和 EDA 服务器，其余的排队盯守、查资源与重提全部交给它们。</p>
      </header>
      ${wizardState.error ? `<p class="error-text" role="alert">${escape(wizardState.error)}</p>` : ''}
      ${agentSection}
      ${serverSection}
      ${nextStepSection}
      ${cliEntrySection}
    </div>`;
}

