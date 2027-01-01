import { execute, isNative, readSetup, readSnapshot } from '../bridge/client';
import type { UpdateGuard, UpdateStorage, Command, Page, Preferences, Scenario, Snapshot, SetupState } from '../bridge/contracts';
import { applyNativeTheme } from '../bridge/client';
import { deliveriesFor, snapshotFor } from '../preview/fixtures';

export const defaultPreferences: Preferences = {
  version: 1, theme: 'light', transparency: true, motion: true, quality: 'auto',
  replyFormat: 'auto', longReply: 'image', imageTheme: 'system',
  startupView: 'overview', checkUpdates: true, automaticUpdates: false,
};
const storageKey = 'codex-qq.ui.preferences.v1';
function readPreferences(): Preferences {
  try {
    const raw = JSON.parse(localStorage.getItem(storageKey) || '{}');
    const p = { ...defaultPreferences };
    if (['light', 'dark', 'system'].includes(raw.theme)) p.theme = raw.theme;
    if (['auto', 'fine', 'light'].includes(raw.quality)) p.quality = raw.quality;
    if (['auto', 'markdown', 'image', 'plain'].includes(raw.replyFormat)) p.replyFormat = raw.replyFormat;
    if (['image', 'split', 'summary'].includes(raw.longReply)) p.longReply = raw.longReply;
    if (['light', 'dark', 'system'].includes(raw.imageTheme)) p.imageTheme = raw.imageTheme;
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

class AppState {
  page = $state<Page>('overview');
  subroute = $state('');
  preferences = $state<Preferences>(isNative ? { ...defaultPreferences } : readPreferences());
  scenario = $state<Scenario>(initialScenario);
  snapshot = $state<Snapshot>(isNative ? { ...nativeInitial } : snapshotFor(initialScenario));
  deliveries = $state(isNative ? [] : deliveriesFor(initialScenario));
  loaded = $state(!isNative);
  setup = $state<SetupState>({ phase: 'new', step: 0, ready: false });
  checks = $state<Record<string, boolean>>({});
  deliveryTotal = $state(isNative ? 0 : deliveriesFor(initialScenario).length);
  loadingDeliveries = $state(false);
  receiptUncertain = $state(false);
  deliveriesLoaded = $state(!isNative);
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
  private toastTimer: ReturnType<typeof setTimeout> | undefined;

  setScenario(scenario: Scenario) {
    if (isNative) return;
    this.scenario = scenario;
    this.snapshot = snapshotFor(scenario);
    this.deliveries = deliveriesFor(scenario);
    this.deliveryTotal = this.deliveries.length;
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
      if (key in value) (this.preferences as unknown as Record<string, unknown>)[key] = value[key];
    }
    this.preferencesRevision = value.revision ?? this.preferencesRevision;
  }
  private invalidateConnections(command: Command) {
    if (isNative && (command === 'check_connections' || command === 'run_checks')) {
      this.checks = {};
      this.snapshot = { ...this.snapshot, runtime: 'unknown', codex: 'unknown', qq: 'unknown', qqApi: 'unknown' };
    }
  }
  async initialize() {
    if (!isNative) return;
    try {
      const value = await readSnapshot();
      this.applySnapshot(value.snapshot);
      this.applyPreferences(value.preferences);
      void applyNativeTheme(this.preferences.theme).catch(() => {});
      this.deliveries = [];
      this.setup = await readSetup();
      this.loaded = true;
      await this.refreshDeliveries();
    } catch (error) {
      this.loaded = false;
      this.deliveriesLoaded = false;
      this.error = typeof error === 'string' ? error : '本机服务无法读取，请退出助手后重新打开；必要时修复安装。';
      this.snapshot = { ...nativeInitial };
      this.deliveries = [];
      this.notify('无法读取本机助手状态；页面当前只显示待核对状态。', true);
    }
  }
  preference<K extends keyof Preferences>(key: K, value: Preferences[K]) {
    if (key === 'automaticUpdates') {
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
      const result = await execute('patch_preferences', { [key]: value, expectedRevision: this.preferencesRevision });
      if (result.status === 'confirmed' && result.data?.preferences) this.applyPreferences(result.data.preferences);
      else {
        await this.initialize();
        this.notify('偏好保存尚未确认，请重新核对。', true);
      }
      if (key === 'theme') void applyNativeTheme(this.preferences.theme).catch(() => this.notify('外观已保存，原生标题栏暂未更新。', true));
    }).catch(() => {
      this.notify('偏好未能保存到本机。', true);
      return this.initialize();
    });
  }
  async run(command: Command, apply: () => void = () => {}, params: Record<string, unknown> = {}) {
    if (this.pending.includes(command)) return false;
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
        if (value?.status === 'waiting' || result.errorCode === 'update_wait_for_idle') {
          this.update.status = 'verified';
          this.blocker = value?.guard || { allowed: false };
          return false;
        }
        this.cancelWait();
        this.blocker = undefined;
        if (result.status !== 'confirmed') this.update.status = 'failure';
      }
      const missingSnapshot = !result.preview && (
        (command === 'check_connections' && !result.data?.snapshot) ||
        (command === 'run_checks' && (!result.data?.snapshot || !result.data.checks)) ||
        (command === 'record_user_confirmation' && !result.data?.snapshot?.receivedByUser)
      );
      if (result.status !== 'confirmed' || missingSnapshot) {
        this.invalidateConnections(command);
        if (result.errorCode === 'codex_config_missing') {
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
      if (!result.preview && result.data?.preferences) {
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
  async refresh(quiet = false) {
    if (!this.loaded && isNative) {
      this.error = '';
      await this.initialize();
      if (this.loaded && this.snapshot.migrationRequired) this.navigate('recovery');
      else if (this.loaded && (!this.snapshot.configured || this.setup.step < 8)) this.navigate('setup');
      return;
    }
    const ok = await this.run('check_connections');
    if (ok && isNative && !(quiet && this.page === 'notifications' && this.deliveries.length > 200)) {
      await this.refreshDeliveries();
    }
    if (ok && !quiet) this.notify(this.preview ? '示例状态已重新核对' : '连接检查完成');
  }
  async refreshDeliveries(more = false) {
    if (!isNative || this.loadingDeliveries) return;
    this.loadingDeliveries = true;
    try {
      const result = await execute('list_notifications', { offset: more ? this.deliveries.length : 0, limit: 200 });
      const rows = result.data?.deliveries;
      if (result.status !== 'confirmed' || !Array.isArray(rows)) {
        this.deliveriesLoaded = false;
        return;
      }
      // Polling can overlap the page boundary when a new notification arrives.
      const merged = new Map((more ? this.deliveries : []).map(item => [item.id, item]));
      for (const item of rows) merged.set(item.id, item);
      this.deliveries = [...merged.values()];
      this.deliveryTotal = result.data?.total ?? this.deliveries.length;
      this.deliveriesLoaded = true;
    } catch { this.deliveriesLoaded = false; }
    finally { this.loadingDeliveries = false; }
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
      if (result.status !== 'confirmed' || !value) { this.update.status = 'failure'; return; }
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
      this.update.status = result.status === 'confirmed' ? 'verified' : result.errorCode === 'update_download_cancelled' ? 'available' : 'failure';
      if (this.update.status === 'verified') {
        this.packageId = result.data?.update?.packageId || this.packageId;
        this.downloadBytes = result.data?.update?.bytes || 0;
        this.update.progress = 100;
      } else this.paused = true;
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
    if (!isNative || !this.packageId || this.update.status !== 'verified' || this.preferences.automaticUpdates) return;
    this.waitingFor = this.packageId;
    this.nextIdleCheck = 0;
    void this.automaticUpdateTick();
  }
  private canPoll() {
    return this.loaded && this.snapshot.configured && !this.snapshot.migrationRequired
      && this.page !== 'setup' && !this.pending.length && !this.updateBusy;
  }
  async automaticUpdateTick() {
    if (!isNative || this.polling || this.paused || !this.canPoll()) return;
    this.polling = true;
    try {
      if ((this.preferences.checkUpdates || this.preferences.automaticUpdates)
          && this.update.status === 'unchecked' && Date.now() >= this.nextUpdateCheck) await this.checkAppUpdate();
      if (this.preferences.automaticUpdates && this.update.status === 'available') await this.downloadAppUpdate();
      const enabled = () => this.preferences.automaticUpdates || (!!this.waitingFor && this.waitingFor === this.packageId);
      if (!enabled() || this.update.status !== 'verified' || !this.packageId || Date.now() < this.nextIdleCheck) return;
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
