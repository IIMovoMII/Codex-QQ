export type Page = 'commands' | 'overview' | 'qq' | 'codex' | 'notifications' | 'settings' | 'updates' | 'help' | 'setup' | 'recovery' | 'gallery';
export type Scenario = 'limited' | 'verified' | 'ready' | 'offline' | 'stopped' | 'unknown' | 'empty' | 'unconfigured';
export type Theme = 'light' | 'dark' | 'system';
export type Tone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';
export type DeliveryState = 'sent' | 'pending' | 'unknown' | 'failed' | 'terminated';
export interface Preferences {
  version: 1;
  theme: Theme;
  transparency: boolean;
  motion: boolean;
  quality: 'auto' | 'fine' | 'light';
  startupView: 'overview' | 'tray';
  checkUpdates: boolean;
  automaticUpdates: boolean;
}
export interface Snapshot {
  revision: number;
  observedAt: string;
  runtime: 'ready' | 'stopped' | 'unknown';
  codex: 'ready' | 'limited' | 'offline' | 'unknown';
  qq: 'ready' | 'offline' | 'unknown';
  qqApi?: string;
  configured: boolean;
  configurationIssue?: boolean;
  appId: string;
  sandbox: boolean;
  identity: string;
  groupsEnabled?: boolean | null;
  hooks: 'ready' | 'untrusted' | 'missing' | 'unknown';
  hooksInstalled?: boolean | null;
  hooksEnabled?: boolean | null;
  hooksTrust?: 'confirmed' | 'untrusted' | 'unknown';
  startup: boolean;
  startupEnabled?: boolean;
  startupVerified: boolean;
  startupConfiguredVerified?: boolean;
  receivedByUser: boolean;
  testSubmitted?: boolean;
  appDataPath?: string;
  qqDataPath?: string;
  installPath?: string;
  migrationRequired?: boolean;
}
export interface Delivery {
  id: string;
  time: string;
  ageDays: number;
  event: 'complete' | 'attention' | 'error';
  title: string;
  target: string;
  state: DeliveryState;
  holdReason?: 'original_binding' | 'missing_binding';
  timeline?: { time: string; label: string; icon: string }[];
}
export interface DeliveryPage {
  deliveries: Delivery[];
  counts?: Record<'all' | 'review' | 'pending' | 'sent' | 'terminated', number>;
  available?: number;
  total?: number;
  loading?: boolean;
  hasMore?: boolean;
}
export interface UpdateGuard {
  allowed: boolean;
  reason?: string;
  count?: number;
  uncertain?: number;
  projects?: string[];
}
export interface UpdateStorage {
  retainedBytes: number;
  reclaimableBytes: number;
  cleanedBytes: number;
  protected: number;
}
export interface CommandResult {
  operationId: string;
  status: 'confirmed' | 'unknown';
  preview: boolean;
  errorCode?: string;
  data?: Partial<DeliveryPage> & {
    snapshot?: Snapshot;
    preferences?: Partial<Preferences> & { revision?: number };
    checks?: Record<string, boolean>;
    setup?: SetupState;
    logs?: { time: string; level: string; component: string; text: string }[];
    exportPath?: string;
    update?: { status: string; version?: string; currentVersion?: string; notes?: string; bytes?: number; packageId?: string; guard?: UpdateGuard };
    guard?: UpdateGuard;
    storage?: UpdateStorage;
  };
}
export interface SetupState { phase: 'new' | 'pairing' | 'configured' | 'recover'; step: number; ready: boolean; rebind?: boolean; appId?: string; sandbox?: boolean }
export type Command =
  | 'get_snapshot' | 'check_connections' | 'start_runtime' | 'stop_runtime' | 'restart_runtime'
  | 'set_startup' | 'repair_startup' | 'patch_preferences' | 'install_hooks' | 'commit_config_change'
  | 'complete_binding' | 'send_test_message' | 'record_user_confirmation'
  | 'prepare_files' | 'begin_rebind' | 'begin_pairing' | 'edit_pairing' | 'pause_pairing' | 'cancel_pairing' | 'recover_setup'
  | 'run_checks' | 'check_update' | 'download_update' | 'cancel_update' | 'apply_update' | 'get_update_guard' | 'get_update_storage' | 'clean_update_storage' | 'discard_update' | 'get_setup_state' | 'robot_ready' | 'get_operation' | 'advance_setup'
  | 'list_notifications' | 'list_logs' | 'export_diagnostics' | 'open_codex' | 'open_known_folder' | 'open_allowed_url';

export const deliveryLabels: Record<DeliveryState, string> = {
  sent: '已送出', pending: '待投递', unknown: '结果未确认', failed: '发送失败', terminated: '已终止',
};
export const deliveryTones: Record<DeliveryState, Tone> = {
  sent: 'success', pending: 'info', unknown: 'warning', failed: 'danger', terminated: 'neutral',
};
