<script lang="ts">
  import { app, formatSize } from '../app/state.svelte';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import SectionTabs from '../components/SectionTabs.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import Toggle from '../components/Toggle.svelte';
  let { onconfirm, onopen }: { onconfirm: (kind: string) => void; onopen: (page: 'help' | 'overview', sub?: string) => void } = $props();
  import { onMount } from 'svelte';
  import packageInfo from '../../package.json';
  const status = $derived(app.update.status);
  const progress = $derived(app.update.progress);
  const version = $derived(app.update.version);
  const notes = $derived(app.update.notes.replace(/^#+\s+Codex QQ 助手[^\n]*\n*/i, '').replace(/^- /gm, '• ').trim());
  const reason = $derived.by(() => {
    const guard = app.blocker;
    if (!guard) return '';
    const count = guard.count || '';
    const projects = guard.projects?.length ? '（' + guard.projects.join('、') + '）' : '';
    switch (guard.reason) {
      case 'task_active': return '有 ' + count + ' 个任务正在运行' + projects + '。' + (guard.uncertain ? '另有 ' + guard.uncertain + ' 个对话状态待确认。' : '');
      case 'task_queued': return 'Codex 还有 ' + count + ' 条排队消息，请等队列处理完毕。';
      case 'delivery_unknown': return '无法读取待发通知，请检查助手数据目录的访问权限后再试。';
      case 'delivery_pending': return '还有 ' + count + ' 条通知待发送，请检查 QQ 连接。';
      case 'configuration_pending': return '配置或绑定尚未完成，请先完成设置或恢复。';
      case 'runtime_busy': return '另一个助手实例或 QQ 网关尚未退出，请核对运行状态后再试。';
      case 'runtime_stopping': return '助手正在停止监听，请等监听结束后再试。';
      case 'update_pending': return '上次安装结果尚未确认。请核对助手版本和安装器状态，安装器退出后重新打开助手。';
      case 'operation_pending': return '上次操作的结果尚未确认。请核对配置和绑定，退出并重新打开助手。';
      case 'task_limit': return '待核对的对话超过 200 个。请等任务和队列处理完毕，正常退出 Codex Desktop 后再试。';
      case 'task_timeout': return '检查任务超时，请稍后重试。';
      default: return '暂时无法确认 Codex 是否空闲，请检查连接后再试。';
    }
  });
  const needsReview = $derived(['update_pending', 'operation_pending'].includes(app.blocker?.reason ?? ''));
  const lastCheck = $derived(app.update.lastCheck);
  const requestId = $derived(app.update.operationId);
  const currentVersion = packageInfo.version;
  const canApply = $derived(status === 'verified');
  const knownCheckFailure = $derived(!app.update.unknownFailure && status === 'failure'
    && ['update_feed_unavailable','update_configuration_invalid','update_source_invalid'].includes(app.update.errorCode));
  const failureMessage = $derived(({ update_feed_unavailable:'暂时无法获取更新信息，请检查网络后重新检查。',
    update_configuration_invalid:'更新配置无效，请查看诊断或修复安装。',
    update_source_invalid:'更新来源未通过校验，请核对官方发行页面与诊断。' } as Record<string,string>)[app.update.errorCode] || '本次更新检查未完成，请稍后重新检查。');
  const statusLabel = $derived(({ discarding:'正在释放下载',unchecked:'尚未检查更新',latest:'已是最新版本',checking:'正在检查更新',available:'发现新版本',downloading:'正在下载更新',verified:'签名已验证',installing:'正在安装',failure:knownCheckFailure ? '检查更新失败' : '更新结果未确认' } as Record<string,string>)[status]);
  async function check() {
    await app.checkAppUpdate();
  }
  async function download() {
    await app.downloadAppUpdate();
  }
  async function copyVersion() {
    try {
    await navigator.clipboard.writeText('Codex QQ 助手 v' + currentVersion + (app.preview ? ' · 设计预览' : ' · Windows x64'));
    app.notify('版本信息已复制');
    } catch { app.notify('无法访问剪贴板，请重试'); }
  }
  onMount(() => {
    let dispose: (() => void) | undefined;
    let ended = false;
    if (!app.preview) {
      void app.loadStorage();
      void import('@tauri-apps/api/event').then(({ listen }) => listen<{received:number;total?:number}>('update-progress', e => {
        app.update.progress = e.payload.total ? Math.round(e.payload.received / e.payload.total * 100) : 0;
      })).then(fn => { if (ended) fn(); else dispose = fn; });
    }
    return () => { ended = true; dispose?.(); };
  });
</script>

<div class="page">
  <PageHeader title="设置" subtitle="检查助手更新，配套网关随应用发布">
    <Button variant="primary" icon="refresh" disabled={status === 'downloading' || status === 'installing'} loading={status === 'checking'} onclick={() => void check()}>{status === 'checking' ? '正在检查' : '检查更新'}</Button>
  </PageHeader>
  <SectionTabs group="settings"/>
  {#if app.error}<div class="error-banner" role="alert"><Icon name="error" size={17}/>{app.error}</div>{/if}
  <section class="update-hero surface page-section">
    <span class="update-art"><Icon name="package" size={34}/></span>
    <div class="update-meta"><div class="row"><Pill tone={status === 'latest' ? 'success' : status === 'failure' ? 'danger' : 'info'}>{statusLabel}</Pill><span class="muted small">稳定版渠道</span></div><h2>Codex QQ 助手 <span class="version">v{currentVersion}{app.preview ? " · 设计预览" : ""}</span></h2><p class="muted small">最近检查：{lastCheck}</p></div>
    <div class="update-versions"><span>配套网关</span><strong>随应用固定版本发布</strong><button class="text-button" onclick={() => onopen('help', 'diagnostics')}>组件详情 <Icon name="right" size={15}/></button></div>
  </section>

  {#if status === 'available' || status === 'downloading' || status === 'verified' || status === 'installing' || status === 'failure'}
    <section class="page-section update-panel surface">
      <div class="spread"><div><h2>{status === 'failure' ? (knownCheckFailure ? '检查更新失败' : '更新没有完成') : 'Codex QQ 助手 v' + version}</h2><p class="muted small" style="margin-top:5px">{status === 'failure' ? (knownCheckFailure ? failureMessage : '请核对助手版本和监听状态，再查看诊断。') : status === 'verified' ? '安装只会重启助手，保留绑定和设置。' : '完整变更见下方发布说明。'}</p></div><Pill tone={status === 'failure' ? 'danger' : status === 'verified' ? 'success' : 'info'}>{status === 'verified' ? '签名与文件已校验' : status === 'failure' ? (knownCheckFailure ? '未开始安装' : '结果未确认') : '应用更新'}</Pill></div>
      {#if status === 'downloading'}<div class="download-state"><div class="spread"><span>下载应用更新</span><span class="muted">{progress}%</span></div><div class="progress-track" role="progressbar" aria-label="下载应用更新" aria-valuenow={progress}><div class="progress-fill" style="width:{progress}%"></div></div></div>{/if}
      {#if status === 'verified'}
        <div class="note-banner" role="status"><Icon name="info" size={17}/>
          <div>
            {#if reason}<strong>暂未开始安装</strong>　{reason}{/if}
            {#if needsReview}<p>已保留验签包。清理旧文件无法解除等待。</p>
            {:else if app.waitingFor}<p>正在等待空闲，约每分钟复查一次。仅本次生效，退出助手或重新检查更新会取消等待。</p>
            {:else if app.preferences.automaticUpdates && app.autoSave === 'idle'}<p>已开启自动更新，助手将在确认空闲后重启安装。</p>
            {:else if reason}<p>已保留验签包。可直接重试，或选择空闲时安装。</p>
            {:else}{app.preview ? '设计预览不安装更新。' : '安装前会核对任务、排队消息、通知和配置。状态不明时暂停安装。'}{/if}
          </div>
        </div>
      {/if}
      {#if status === 'failure'}<div class="error-banner"><Icon name="info" size={17}/><span>{knownCheckFailure ? '本次没有下载或安装更新，助手可以继续使用。' : '结果未知时先核对操作状态，不会自动重新下载。'}{requestId ? ` 操作编号：${requestId}` : ''}</span></div>{/if}
      <div class="update-actions">
        {#if status === 'available'}<Button variant="primary" icon="download" onclick={() => void download()}>下载更新</Button>
        {:else if status === 'verified'}
          {#if app.waitingFor}<Button variant="secondary" onclick={() => app.cancelWait()}>取消等待</Button>
          {:else if !app.preferences.automaticUpdates && app.autoSave !== 'saving' && app.packageId}<Button variant="secondary" icon="refresh" onclick={() => onconfirm('wait-update')}>仅本次空闲时安装…</Button>{/if}
          <Button variant="primary" icon="refresh" disabled={!canApply} onclick={() => onconfirm('apply-update')}>{canApply ? '重启助手并安装…' : '等待可安全安装'}</Button>
        {:else if status === 'failure'}<Button variant="secondary" onclick={() => onopen('help', 'diagnostics')}>查看诊断</Button>
        {:else if status === 'downloading'}<Button variant="secondary" onclick={() => void app.cancelAppUpdate()}>取消下载</Button>
        {:else}<Button variant="secondary" disabled>正在安装</Button>{/if}
        {#if status === 'available' || status === 'verified'}<Button variant="ghost" onclick={() => onopen('overview')}>稍后处理</Button>{/if}
      </div>
    </section>
  {/if}

  <section class="page-section">
    <div class="section-heading"><h2>更新占用</h2>
      {#if !app.preview}<button class="text-button" disabled={app.storageBusy || status === 'installing'} onclick={() => void app.loadStorage()}>刷新占用</button>{/if}
    </div>
    <div class="surface update-panel">
      <div class="spread"><div><strong>本次下载 · 内存</strong>
        <p class="muted">{status === 'downloading' ? '下载中' : status === 'installing' ? '安装中' : status === 'failure' ? '请重新检查更新以确认' : formatSize(app.downloadBytes)}　退出助手后释放，关闭窗口时仍保留。</p></div>
        {#if canApply}<Button variant="secondary" onclick={() => void app.discardUpdate()}>释放下载</Button>{/if}
      </div>
      <div class="divider"></div>
      <div class="spread"><div><strong>安装文件 · 磁盘</strong>
        {#if app.storage}
          <p class="muted">回退副本 {formatSize(app.storage.retainedBytes)}　可清理 {formatSize(app.storage.reclaimableBytes)}</p>
          <p class="muted">安装成功后自动整理旧副本，保留最近可用的一份。{app.storage.protected ? '有文件正在使用或归属待确认，已跳过。' : ''}</p>
        {:else}<p class="muted">{app.preview ? '设计预览不读取磁盘。' : app.storageBusy ? '正在核对安装文件…' : '暂时无法核对占用，请刷新重试。'}</p>{/if}
      </div>
      <Button variant="secondary" disabled={!app.storage?.reclaimableBytes || app.storageBusy || status === 'installing'} onclick={() => onconfirm('clean-update')}>清理旧文件…</Button></div>
    </div>
  </section>

  <section class="page-section">
    <div class="section-heading"><h2>发布说明</h2><button class="text-button" onclick={() => void app.run('open_allowed_url', () => {}, { url: 'https://github.com/IIMovoMII/Codex-QQ/releases' })}>在浏览器查看 <Icon name="external" size={15}/></button></div>
    <div class="surface release-notes"><article><h3>Codex QQ 助手 v{notes && version ? version : currentVersion}</h3><p class="muted small">{notes || '检查更新后会在这里显示远端版本说明。'}</p></article><div class="divider"></div><div class="spread"><span class="muted small">{app.preview ? '预览版本不代表已发布资产。' : 'Windows x64 · Tauri / WebView2'}</span><Button variant="ghost" icon="copy" onclick={() => void copyVersion()}>复制版本信息</Button></div></div>
  </section>

  <section class="page-section">
    <div class="section-heading"><h2>更新偏好</h2></div>
    <div class="surface settings-list update-settings">
      <div class="settings-row"><span class="settings-icon"><Icon name="refresh" size={17}/></span><div class="settings-copy"><strong>启动时检查更新</strong><span>检查失败不会影响助手启动</span></div><Toggle checked={app.preferences.checkUpdates} label="启动时检查更新" onchange={(v) => app.preference('checkUpdates', v)}/></div>
      <div class="settings-row"><span class="settings-icon"><Icon name="download" size={17}/></span><div class="settings-copy"><strong>自动下载并在空闲时安装</strong><span>
          {#if app.autoSave === 'saving'}正在保存，暂不自动下载或安装。
          {:else if app.autoSave === 'unconfirmed'}本次自动更新已暂停，请核对偏好后重新设置。
          {:else}默认关闭。有活动任务、待发通知或状态未知时等待。{/if}
        </span></div><Toggle disabled={app.autoSave === 'saving' || status === 'installing'} checked={app.preferences.automaticUpdates} label="自动下载并在空闲时安装" onchange={(v) => app.preference('automaticUpdates', v)}/></div>
    </div>
  </section>
</div>

<style>
  .update-hero { display: grid; grid-template-columns: auto 1fr minmax(175px, .4fr); align-items: center; gap: 20px; padding: 26px var(--inset); background: linear-gradient(122deg, var(--glass-raised), var(--glass)); }
  .update-art { display: grid; width: 66px; height: 66px; place-items: center; border-radius: 20px; background: linear-gradient(145deg, #67e5f6, #237fff 68%, #6d68ee); color: white; box-shadow: var(--shadow-contact), inset 0 2px 3px var(--shine); }
  .update-meta { display: grid; gap: 7px; min-width: 0; }
  .update-meta .row { flex-wrap: wrap; gap: 6px; }
  .update-meta h2 { font-size: 21px; }
  .version { display: inline-block; color: var(--muted); font-size: 14px; font-weight: 540; }
  .update-versions { display: grid; justify-items: start; gap: 4px; padding-left: 20px; border-left: 1px solid var(--line); color: var(--muted); font-size: 13px; }
  .update-versions strong { color: var(--ink-soft); font-size: 14px; }
  .update-versions .text-button { margin-left: -6px; }
  .update-panel, .release-notes { display: grid; gap: 15px; padding: var(--inset); }
  .update-panel .spread { align-items: start; flex-wrap: wrap; gap: 10px; }
  .update-panel .spread > div { flex: 1 1 230px; min-width: 0; }
  .note-banner, .release-notes { overflow-wrap: anywhere; }
  .update-panel :global(.pill) { flex: none; }
  .download-state { display: grid; gap: 9px; font-size: 14px; }
  .update-actions { display: flex; gap: 8px; flex-wrap: wrap; justify-content: flex-end; }
  .release-notes p, .update-panel p { white-space: pre-line; line-height: 1.75; margin-top: 6px; font-size: 14px; }
  @media (max-width: 640px) {
    .update-hero { grid-template-columns: 46px minmax(0, 1fr); gap: 12px; padding: var(--inset); }
    .update-art { width: 46px; height: 46px; border-radius: 15px; }
    .update-art :global(svg) { width: 25px; }
    .update-meta h2 { font-size: 17px; }
    .update-versions { grid-column: 1 / -1; grid-template-columns: 1fr auto; align-items: center; padding: 10px 0 0; border-left: 0; border-top: 1px solid var(--line); }
    .update-versions .text-button { grid-column: 2; grid-row: 1 / 3; }
    .update-panel > .spread, .release-notes .spread { flex-wrap: wrap; gap: 8px; }
    .update-actions :global(.button) { flex: 1; }
  }
</style>
