import type { Snapshot, Tone } from '../bridge/contracts';

export type Condition = { label: string; tone: Tone };
const status = (label: string, tone: Tone): Condition => ({ label, tone });

export function capabilities(s: Snapshot, loaded: boolean) {
  const check = status('待核对', 'warning');
  const online = status('已连接', 'success');
  const configured = loaded && s.configured;
  const qq = !loaded || s.configurationIssue ? check : !configured ? status('未配置', 'neutral')
    : s.qq === 'ready' ? online : s.qq === 'offline' ? status('已离线', 'danger') : check;
  const codex = !loaded ? check : s.codex === 'ready' ? online
    : s.codex === 'limited' ? status('控制受限', 'warning')
    : s.codex === 'offline' ? status('未连接', 'neutral') : check;
  const blocked = !loaded || s.configurationIssue ? check : s.migrationRequired ? status('待迁移', 'warning')
    : !configured ? status('待配置', 'neutral')
    : s.runtime === 'stopped' ? status('已停止', 'warning')
    : s.runtime !== 'ready' ? check
    : s.qq === 'offline' ? status('QQ 离线', 'danger')
    : s.qq !== 'ready' ? check : null;
  const apiMissing = s.qqApi !== undefined && s.qqApi !== 'ready';
  const push = blocked ?? (apiMissing ? check : status('通道在线', 'success'));
  const reply = blocked ?? (s.codex === 'ready' ? status('可用', 'success')
    : s.codex === 'limited' ? status('暂不可用', 'warning')
    : s.codex === 'offline' ? status('等待 Codex', 'neutral') : check);
  const hooks = s.hooks === 'unknown' ? null : s.hooks === 'missing' ? 'install'
    : s.hooks === 'untrusted' || s.hooksTrust === 'untrusted' ? 'trust' : null;
  return { qq, codex, push, reply, hooks, canTest: push.tone === 'success' };
}

export function summary(s: Snapshot, loaded: boolean, failed: boolean) {
  function state(title: string, detail: string, tone: Tone, action = '', target = '') {
    return { title, detail, tone, action, target };
  }
  if (!loaded) return failed ? state('状态待核对', '无法读取本机服务，请重新检查。', 'warning', '查看诊断', 'diagnostics')
    : state('正在读取状态', '正在检查本机服务与连接。', 'info');
  if (s.configurationIssue) return state('QQ 配置待核对', '无法确认原有机器人和接收会话。已保留配置文件。', 'warning', '查看诊断', 'diagnostics');
  if (s.migrationRequired) return state('需要迁移', '先核对安装路径和原有绑定。', 'warning', '查看迁移', 'recovery');
  if (!s.configured) return state('尚未绑定 QQ', '连接机器人后，在 QQ 私聊中授权你的身份。', 'info', '继续配置', 'setup');
  if (s.runtime === 'stopped') return state('助手已停止', '启动助手后才能监听任务和接收 QQ 指令。', 'warning', '启动助手', 'start');
  if (s.runtime !== 'ready') return state('状态待核对', '尚未确认助手正在运行。', 'warning', '查看诊断', 'diagnostics');
  if (s.qq === 'offline') return state('QQ 已离线', '请检查机器人连接，离线期间的指令不会补执行。', 'danger', '检查机器人', 'qq');
  if (s.qq !== 'ready') return state('状态待核对', '助手正在运行，QQ 连接还需检查。', 'warning', '查看诊断', 'diagnostics');
  if (s.codex === 'offline') return state('等待 Codex', '连接 Codex Desktop 后才能从 QQ 继续对话。', 'warning', '打开 Codex', 'open');
  if (s.codex === 'limited') return state('Codex 控制受限', '本机控制接口不可用，引用回复和排队暂时停用。', 'warning', '查看连接', 'codex');
  if (s.codex !== 'ready' || (s.qqApi !== undefined && s.qqApi !== 'ready'))
    return state('状态待核对', s.codex !== 'ready' ? '尚未确认 Codex 控制能力。' : '尚未确认 QQ 发送接口。', 'warning', '查看诊断', 'diagnostics');
  return state('已就绪', '助手正在监听本机任务。', 'success');
}
