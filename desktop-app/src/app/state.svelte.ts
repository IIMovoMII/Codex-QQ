import { applyNativeTheme, execute, runtimeStopMessage, isNative, readSetup, readSnapshot } from '../bridge/client';
import type { UpdateGuard, UpdateStorage, CommandResult, Command, Page, Preferences, Scenario, Snapshot, SetupState } from '../bridge/contracts';
import { snapshotFor } from '../preview/fixtures';

export const defaultPreferences: Preferences = {
  version: 1, theme: 'light', transparency: true, motion: true, quality: 'auto',
  startupView: 'overview', checkUpdates: true, automaticUpdates: false,
};
const storageKey = 'codex-qq.ui.preferences.v1';
function readPreferences(): Preferences {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey) || '{}');
    const p = { ...defaultPreferences };
    if (['light', 'dark', 'system'].includes(raw.theme)) p.theme = raw.theme;
    if (['auto', 'fine', 'light'].includes(raw.quality)) p.quality = raw.quality;
    if (['overview', 'tray'].includes(raw.startupView)) p.startupView = raw.startupView;
    for (const key of ['transparency', 'motion', 'checkUpdates', 'automaticUpdates'] as const) {
      if (typeof raw[key] === 'boolean') p[key] = raw[key];
    }
    return p;
  } catch { return { ...defaultPreferences }; }
}
const scenarios: Scenario[] = ['ready', 'verified', 'limited', 'offline', 'stopped', 'unknown', 'empty', 'unconfigured'];
const candidate = new URLSearchParams(location.search).get('scenario') as Scenario;
const initialScenario = scenarios.includes(candidate) ? candidate : 'ready';
const nativeInitial: Snapshot = { revision: 0, observedAt: '', runtime: 'unknown', codex: 'unknown',
  qq: 'unknown', configured: false, appId: '', sandbox: false, identity: '', hooks: 'unknown',
  startup: false, startupVerified: false, receivedByUser: false };

export function formatSize(bytes: number) {
  if (!bytes) return '0 B';
  return bytes < 1024 ? bytes + ' B' : bytes < 1048576 ? (bytes / 1024).toFixed(1) + ' KiB' : (bytes / 1048576).toFixed(1) + ' MiB';
}

type UpdateInfo = NonNullable<CommandResult['data']>['update'];

function hasPackage(info: UpdateInfo) {
  return typeof info?.version === 'string' && info.version.length > 0
    && typeof info.packageId === 'string' && info.packageId.length > 0;
}

function isVerified(info: UpdateInfo) {
  return info?.status === 'verified' && hasPackage(info)
    && Number.isSafeInteger(info.bytes) && (info.bytes ?? 0) > 0;
}

class AppState {
  page = $state<Page>('overview');
  subroute = $state('');
  preferences = $state<Preferences>(isNative ? { ...defaultPreferences } : readPreferences());
  scenario = $state<Scenario>(initialScenario);
  snapshot = $state<Snapshot>(isNative ? { ...nativeInitial } : snapshotFor(initialScenario));
  notificationRefresh = $state(0);
  loaded = $state(!isNative);
  setup = $state<SetupState>({ phase: 'new', step: 0, ready: false });
  checks = $state<Record<string, boolean>>({});
  receiptUncertain = $state(false);
  logs = $state<{ time: string; level: string; component: string; text: string }[]>([]);
  logsLoaded = $state(!isNative);
  pending = $state<string[]>([]);
  toast = $state('');
  toastWarning = $state(false);
  error = $state('');
  update = $state({ status: 'unchecked', version: '', notes: '', lastCheck: '尚未检查', operationId: '', progress: 0, errorCode: '', unknownFailure: true });
  waitingFor = $state('');
  packageId = $state('');
  downloadBytes = $state(0);
  blocker = $state<UpdateGuard>();
  storage = $state<UpdateStorage>();
  storageBusy = $state(false);
  private paused = false;
  private generation = 0;
  private polling = false;
  private updateBusy = false;
  private nextUpdateCheck = 0;
  private nextIdleCheck = 0;
  helpSection = $state('');
  preview = !isNative;
  preferencesRevision = 0;
  private preferenceWrite = Promise.resolve();
  autoSave = $state<'idle' | 'saving' | 'unconfirmed'>('idle');
  private toastTimer: ReturnType<typeof setTimeout> | undefined;

  setScenario(scenario: Scenario) {
    if (isNative) return;
    this.scenario = scenario;
    this.snapshot = snapshotFor(scenario);
    this.receiptUncertain = false;
    this.error = '';
    if (scenario === 'unconfigured') this.navigate('setup');
  }
  navigate(page: Page, sub = '') {
    if (isNative && page === 'gallery') page = 'overview';
    this.page = page; this.subroute = sub;
    location.hash = `/${page}${sub ? '/' + sub : ''}`;
  }
  notify(text: string, warning = false) {
    this.toast = text;
    this.toastWarning = warning;
    clearTimeout(this.toastTimer);
    this.toastTimer = setTimeout(() => { this.toast = ''; }, 4200);
  }
  applySnapshot(snapshot: Snapshot) {
    this.snapshot = snapshot;
    this.receiptUncertain = false;
    if (!isNative) return;
    this.scenario = snapshot.configured ? 'ready' : 'unconfigured';
  }
  private applyPreferences(value: Partial<Preferences> & { revision?: number }) {
    for (const key of Object.keys(defaultPreferences) as (keyof Preferences)[]) {
      if (!(key in value) || (key === 'automaticUpdates' && this.autoSave === 'saving')) continue;
      if (key === 'automaticUpdates' || key === 'checkUpdates') this.preferences[key] = value[key] === true;
      else (this.preferences as unknown as Record<string, unknown>)[key] = value[key];
    }
    this.preferencesRevision = value.revision ?? this.preferencesRevision;
  }
  private invalidateConnections(command: Command) {
    if (isNative && (command === 'check_connections' || command === 'run_checks')) {
      this.checks = {};
      this.snapshot = { ...this.snapshot, runtime: 'unknown', codex: 'unknown', qq: 'unknown', qqApi: 'unknown' };
    }
  }
  private openRequiredPage() {
    if (this.snapshot.migrationRequired) this.navigate('recovery');
    else if (!this.snapshot.configurationIssue && !this.setup.rebind &&
             (!this.snapshot.configured || this.setup.step < 8)) this.navigate('setup');
    else if (this.page === 'setup') this.navigate('overview');
  }
  async initialize(openPage = false) {
    if (!isNative) return;
    const writes = this.preferenceWrite;
    try {
      const value = await readSnapshot();
      this.applySnapshot(value.snapshot);
      if (writes === this.preferenceWrite) this.applyPreferences(value.preferences);
      void applyNativeTheme(this.preferences.theme).catch(() => {});
      this.setup = await readSetup();
      this.loaded = true;
      if (openPage) this.openRequiredPage();
    } catch (error) {
      this.loaded = false;
      this.error = typeof error === 'string' ? error : '本机服务无法读取，请退出助手后重新打开；必要时修复安装。';
      this.snapshot = { ...nativeInitial };
      this.notify('无法读取本机助手状态；页面当前只显示待核对状态。', true);
    }
  }
  preference<K extends keyof Preferences>(key: K, value: Preferences[K]) {
    const auto = key === 'automaticUpdates';
    if (auto) {
      if (this.autoSave === 'saving') return;
      if (isNative) this.autoSave = 'saving';
      this.cancelWait();
      this.paused = false;
    }
    this.preferences[key] = value;
    if (!isNative) {
      try { localStorage.setItem(storageKey, JSON.stringify(this.preferences)); }
      catch { this.notify('外观已应用，本次未能保存偏好。'); }
      return;
    }
    this.preferenceWrite = this.preferenceWrite.then(async () => {
      const expectedRevision = this.preferencesRevision;
      const result = await execute('patch_preferences', { [key]: value, expectedRevision });
      const saved = result.data?.preferences;
      if (result.status === 'confirmed' && saved && saved[key] === value && saved.revision === expectedRevision + 1) {
        if (auto) this.autoSave = 'idle';
        this.applyPreferences(saved);
      } else {
        if (auto) this.autoSave = 'unconfirmed';
        await this.initialize();
        this.notify(result.errorCode === 'preferences_unreadable'
          ? '无法读取偏好文件，已保留原文件。请检查文件格式和访问权限。'
          : '偏好保存尚未确认，请重新核对。', true);
        return;
      }
      if (key === 'theme') void applyNativeTheme(this.preferences.theme).catch(() => this.notify('外观已保存，原生标题栏暂未更新。', true));
    }).catch(() => {
      if (auto) this.autoSave = 'unconfirmed';
      this.notify('偏好未能保存到本机。', true);
      return this.initialize();
    });
  }
  async run(command: Command, apply: () => void = () => {}, params: Record<string, unknown> = {}) {
    if (this.pending.includes(command)) return false;
    // A refresh that began before a save can still carry the old auto-install flag.
    const writes = this.autoSave === 'saving' ? null : this.preferenceWrite;
    this.pending = [...this.pending, command];
    this.error = '';
    if (command === 'apply_update') {
      this.generation++;
      this.update.status = 'installing';
      params = { packageId: this.packageId };
    }
    try {
      const result = await execute(command, params);
      if (command === 'apply_update') {
        this.update.operationId = result.operationId;
        const value = result.data?.update;
        if (result.status === 'confirmed' && value?.status === 'waiting' && value.guard?.allowed === false) {
          this.update.status = 'verified';
          this.blocker = value.guard;
          return false;
        }
        this.cancelWait();
        this.blocker = undefined;
        if (result.status !== 'confirmed' || value?.status !== 'installing') {
          this.update.status = 'failure';
          return false;
        }
      }
      const missingSnapshot = !result.preview && (
        (command === 'check_connections' && !result.data?.snapshot) ||
        (command === 'run_checks' && (!result.data?.snapshot || !result.data.checks)) ||
        (command === 'record_user_confirmation' && !result.data?.snapshot?.receivedByUser)
      );
      if (result.status !== 'confirmed' || missingSnapshot) {
        this.invalidateConnections(command);
        if (result.errorCode === 'listener_restore_failed') {
          await this.checkBindingAfterStop();
          return false;
        }
        const stopMessage = runtimeStopMessage(result.errorCode);
        if (stopMessage) {
          this.error = stopMessage;
        } else if (result.errorCode === 'binding_candidate_failed_original_preserved') {
          this.error = '未能连接临时机器人，原绑定已保留。请检查网络和机器人配置。';
        } else if (result.errorCode === 'configuration_validation_failed_original_preserved') {
          this.error = '未能保存，请检查机器人密钥、沙箱环境和连接。原配置已保留。';
        } else if (result.errorCode === 'different_robot_requires_explicit_rebinding') {
          this.error = '当前机器人已变化。请重新检查连接后再编辑。';
        } else if (result.errorCode === 'rebind_in_progress') {
          this.error = '请先继续或放弃当前换绑。';
        } else if (result.errorCode === 'codex_config_missing') {
          this.error = '未找到 Codex 配置文件。请先打开 Codex Desktop 完成初始化，再安装提醒钩子。';
        } else {
          this.error = `操作结果尚未确认（${result.operationId}），请先核对。`;
        }
        return false;
      }
      // The native service remains authoritative. Only preview commands mutate fixtures.
      if (result.preview) {
        apply();
        this.snapshot.revision++;
        this.snapshot.observedAt = new Date().toISOString();
      } else if (result.data?.snapshot) {
        this.applySnapshot(result.data.snapshot);
      }
      if (result.data?.setup) this.setup = result.data.setup;
      if (result.data?.checks) this.checks = result.data.checks;
      if (result.data?.exportPath) {
        this.notify('诊断包已保存，可在诊断目录查看。');
        try { await execute('open_known_folder', { folder: 'diagnostics' }); }
        catch { this.notify('诊断包已保存，目录未能自动打开。', true); }
      }
      if (!result.preview && result.data?.preferences && writes === this.preferenceWrite) {
        this.applyPreferences(result.data.preferences);
      }
      return true;
    } catch {
      this.invalidateConnections(command);
      if (command === 'apply_update') { this.cancelWait(); this.update.status = 'failure'; }
      this.error = '当前无法连接本机服务，操作结果尚未确认。请先查看诊断。';
      return false;
    } finally { this.pending = this.pending.filter(item => item !== command); }
  }
  async checkBindingAfterStop() {
    // The binding might already be saved. Read it back before offering any action.
    await this.initialize();
    this.navigate('overview');
    this.error = '未能恢复监听。请先核对当前 QQ 身份和助手状态，再启动助手。';
    this.notify(this.error, true);
  }
  private postponeRebind = false;
  hideSetup() {
    if (this.pending.includes('begin_rebind')) this.postponeRebind = true;
    else if (this.page === 'setup') void this.leaveSetup();
  }
  async beginRebind(params: Record<string, unknown> = {}) {
    if (this.pending.includes('begin_rebind')) return false;
    this.postponeRebind = false;
    const ok = await this.run('begin_rebind', () => {
      this.setup = { phase: 'pairing', step: 4, ready: true, rebind: true, appId: String(params.appId || this.snapshot.appId), sandbox: Boolean(params.sandbox ?? this.snapshot.sandbox) };
    }, params);
    if (!ok) return false;
    if (this.postponeRebind) {
      await this.leaveSetup();
      return false;
    }
    return true;
  }
  async leaveSetup(discard = false) {
    const command = discard ? 'cancel_pairing' : 'pause_pairing';
    const ok = await this.run(command, () => {
      if (discard) this.setup = { phase: 'configured', step: 8, ready: false };
      else if (this.setup.rebind) this.setup = { ...this.setup, ready: false, step: Math.min(3, this.setup.step) };
    });
    if (!ok) {
      this.notify(this.error || '未能核对配置进度，请检查连接和监听状态。', true);
      return;
    }
    this.navigate('overview');
    if (discard) this.notify('已放弃本次换绑，原绑定已保留。');
  }
  async refresh(quiet = false) {
    if (!this.loaded && isNative) {
      this.error = '';
      await this.initialize(true);
      return;
    }
    const ok = await this.run('check_connections');
    if (ok) this.notificationRefresh++;
    if (ok && !quiet) this.notify(this.preview ? '示例状态已重新核对' : '连接检查完成');
  }
  async refreshLogs() {
    if (!isNative) return;
    try {
      const result = await execute('list_logs');
      this.logsLoaded = result.status === 'confirmed' && Array.isArray(result.data?.logs);
      if (this.logsLoaded) this.logs = result.data!.logs!;
    } catch { this.logsLoaded = false; }
  }
  async checkAppUpdate() {
    if (this.updateBusy || ['downloading', 'installing'].includes(this.update.status)) return;
    this.updateBusy = true;
    this.cancelWait();
    this.blocker = undefined;
    this.paused = false;
    this.error = '';
    this.update.status = 'checking';
    this.update.operationId = '';
    this.update.errorCode = '';
    this.update.unknownFailure = true;
    this.update.lastCheck = new Date().toLocaleTimeString('zh-CN');
    this.nextUpdateCheck = Date.now() + 6*60*60*1000;
    try {
      const result = await execute('check_update');
      this.update.operationId = result.operationId;
      this.update.errorCode = result.errorCode || '';
      const value = result.data?.update;
      if (result.status !== 'confirmed' || !value ||
          !(value.status === 'latest' || value.status === 'failure'
            || (value.status === 'available' && hasPackage(value)) || isVerified(value))) {
        this.update.status = 'failure';
        return;
      }
      this.update.unknownFailure = false;
      this.update.status = value.status;
      this.downloadBytes = value.bytes || 0;
      this.packageId = value.packageId || '';
      this.update.version = value.version || '';
      this.update.notes = value.notes || '';
    } catch { this.update.status = 'failure'; }
    finally { this.updateBusy = false; }
  }
  async downloadAppUpdate() {
    if (this.updateBusy || this.update.status !== 'available') return;
    this.paused = false;
    this.updateBusy = true; this.update.status = 'downloading'; this.update.progress = 0;
    this.update.errorCode = ''; this.update.unknownFailure = true;
    try {
      const result = await execute('download_update');
      this.update.operationId = result.operationId;
      const value = result.data?.update;
      if (result.status === 'confirmed' && value && isVerified(value)
          && value.packageId === this.packageId && value.version === this.update.version) {
        this.update.status = 'verified';
        this.downloadBytes = value.bytes!;
        this.update.progress = 100;
      } else {
        this.update.status = result.errorCode === 'update_download_cancelled' ? 'available' : 'failure';
        this.paused = true;
      }
    } catch { this.update.status = 'failure'; }
    finally { this.updateBusy = false; }
  }
  async loadStorage(clean = false) {
    if (!isNative || this.storageBusy || this.update.status === 'installing') return;
    this.storageBusy = true;
    try {
      const reply = await execute(clean ? 'clean_update_storage' : 'get_update_storage');
      this.storage = reply.status === 'confirmed' ? reply.data?.storage : undefined;
      if (clean) this.notify(this.storage ? '已清理 ' + formatSize(this.storage.cleanedBytes) : '清理结果未确认，请重新查看占用。', !this.storage);
    } catch { this.storage = undefined; }
    finally { this.storageBusy = false; }
  }
  async discardUpdate() {
    if (this.update.status !== 'verified' || this.updateBusy) return;
    this.cancelWait();
    this.paused = true;
    this.updateBusy = true;
    this.update.status = 'discarding';
    try {
      const reply = await execute('discard_update');
      if (reply.status !== 'confirmed') throw new Error();
      this.downloadBytes = 0;
      this.update.progress = 0;
      this.blocker = undefined;
      this.update.status = 'available';
      this.notify('本次下载已释放。可随时重新下载。');
    } catch { this.update.status = 'failure'; }
    finally { this.updateBusy = false; }
  }
  cancelWait() {
    this.generation++;
    this.waitingFor = '';
  }
  waitOnce() {
    if (!isNative || !this.packageId || this.update.status !== 'verified' || this.preferences.automaticUpdates || this.autoSave === 'saving') return;
    this.waitingFor = this.packageId;
    this.nextIdleCheck = 0;
    void this.automaticUpdateTick();
  }
  private canPoll() {
    return this.loaded && this.autoSave !== 'saving' && this.snapshot.configured && !this.snapshot.migrationRequired
      && this.page !== 'setup' && !this.pending.length && !this.updateBusy;
  }
  async pollBackground() {
    // A second timer tick must not start a refresh that invalidates an in-flight idle probe.
    if (!isNative || this.polling) return;
    await this.automaticUpdateTick();
    if (this.loaded && !document.hidden && !this.pending.length && this.page !== 'setup'
        && this.update.status !== 'installing') await this.refresh(true);
  }
  async automaticUpdateTick() {
    if (!isNative || this.polling || this.paused || !this.canPoll()) return;
    this.polling = true;
    try {
      // An optimistic switch value cannot authorize a download or installation.
      const automatic = () => this.autoSave === 'idle' && this.preferences.automaticUpdates === true;
      if ((this.preferences.checkUpdates || automatic())
          && this.update.status === 'unchecked' && Date.now() >= this.nextUpdateCheck) await this.checkAppUpdate();
      if (!this.canPoll() || this.paused) return;
      if (automatic() && this.update.status === 'available') await this.downloadAppUpdate();
      const enabled = () => automatic() || (!!this.waitingFor && this.waitingFor === this.packageId);
      if (!this.canPoll() || !enabled() || this.update.status !== 'verified' || !this.packageId || Date.now() < this.nextIdleCheck) return;
      this.nextIdleCheck = Date.now() + 60000;
      const generation = this.generation;
      const result = await execute('get_update_guard');
      // Dropping the package or cancelling while a probe is running invalidates its result.
      if (generation !== this.generation || !enabled() || this.update.status !== 'verified'
          || !this.canPoll() || this.storageBusy) return;
      const guard = result.status === 'confirmed' && result.data?.guard;
      if (!guard || guard.allowed !== true) {
        this.blocker = guard || { allowed: false };
        return;
      }
      await this.run('apply_update');
    } catch {
      if (this.update.status === 'verified') this.blocker = { allowed: false };
    } finally { this.polling = false; }
  }
  async cancelAppUpdate() {
    if (this.update.status !== 'downloading') return;
    try {
      const result = await execute('cancel_update');
      if (result.status !== 'confirmed') this.notify('取消结果未确认，请等待下载结果');
    } catch { this.notify('取消结果未确认，请等待下载结果'); }
  }
  resetAppearance() {
    for (const key of ['theme', 'transparency', 'motion', 'quality'] as const) this.preference(key, defaultPreferences[key] as never);
    this.notify('已恢复默认外观');
  }
}
export const app = new AppState();
