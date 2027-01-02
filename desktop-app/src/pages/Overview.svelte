<script lang="ts">
  import { app } from '../app/state.svelte';
  import { observedTime } from '../app/time';
  import { deliveryLabels, deliveryTones, type Page } from '../bridge/contracts';
  import DeliveryDetail from '../components/DeliveryDetail.svelte';
  import { summary, capabilities } from '../app/capabilities';
  import PhoneTest from '../components/PhoneTest.svelte';
  import { notificationPage } from '../app/notifications.svelte';
  import { eventIcon, toneFor } from '../components/delivery';
  import StatusGlass from '../components/StatusGlass.svelte';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  let { onconfirm, onopen }: { onconfirm: (kind: string) => void; onopen: (page: Page, sub?: string) => void } = $props();
  let selectedId = $state('');
  const history = notificationPage(() => ({ days: 7, event: 'all', category: 'all', offset: 0, limit: 3 }));
  const selected = $derived(history.rows.find(item => item.id === selectedId));
  let menuOpen = $state(false);
  let menuAnchor: HTMLDivElement;

  function dismissMenu(event: Event) {
    if (menuOpen && !menuAnchor?.contains(event.target as Node)) menuOpen = false;
  }
  function escapeMenu(event: KeyboardEvent) {
    if (event.key === 'Escape' && menuOpen) {
      menuOpen = false;
      menuAnchor.querySelector('button')?.focus();
    }
  }
  const overview = $derived(summary(app.snapshot, app.loaded, !!app.error));
  const resumeSetup = $derived(app.loaded && app.snapshot.configured && !app.snapshot.migrationRequired
    && !app.setup.rebind && app.setup.phase === 'configured' && app.setup.step < 8);
  const link = $derived(capabilities(app.snapshot, app.loaded));
  const counts = $derived(history.counts);
  const metrics = $derived(!counts ? [] : [
    { label: '待核对', value: counts.review, filter: 'review', tone: 'warning' },
    { label: '待投递', value: counts.pending, filter: 'pending', tone: 'info' },
    { label: '已送出', value: counts.sent, filter: 'sent', tone: 'success' },
    { label: '已终止', value: counts.terminated, filter: 'terminated', tone: 'neutral' },
  ]);
  function resolveStatus() {
    switch (overview.target) {
      case 'start': return onconfirm('start');
      case 'open': return void app.run('open_codex');
      case 'diagnostics': return onopen('help', 'diagnostics');
      case 'setup': return onopen('setup');
      case 'recovery': return onopen('recovery');
      case 'qq': return onopen('qq');
      case 'codex': return onopen('codex');
    }
  }
</script>

<svelte:window onpointerdown={dismissMenu} onfocusin={dismissMenu} onkeydown={escapeMenu}/>

<div class="page overview-page">
  <PageHeader title="概览" subtitle="最近检查 · {observedTime(app.snapshot.observedAt)}">
    <Button icon="refresh" onclick={() => void app.refresh()} loading={app.pending.includes('check_connections')}>重新检查</Button>
    <div class="menu-anchor" bind:this={menuAnchor}>
      <Button variant="secondary" icon="more" aria-label="更多应用操作" aria-expanded={menuOpen} onclick={() => menuOpen = !menuOpen}></Button>
      {#if menuOpen}
        <div class="menu-popover">
          {#if app.loaded && app.snapshot.configured && !app.snapshot.migrationRequired && app.snapshot.runtime === 'ready'}
            <button onclick={() => { menuOpen = false; onconfirm('restart'); }}><Icon name="refresh" size={16}/>重启助手…</button>
            <button onclick={() => { menuOpen = false; onconfirm('stop'); }}><Icon name="power" size={16}/>停止助手…</button>
          {/if}
          <button onclick={() => onopen('help', 'diagnostics')}><Icon name="activity" size={16}/>连接诊断</button>
          <button onclick={() => { menuOpen = false; void app.run('open_codex'); }}><Icon name="external" size={16}/>打开 Codex</button>
          <hr class="divider" />
          <button class="danger-text" onclick={() => { menuOpen = false; onconfirm('exit'); }}><Icon name="logout" size={16} />退出应用…</button>
        </div>
      {/if}
    </div>
  </PageHeader>

  {#if app.error}<div class="error-banner" role="alert"><Icon name="error" size={18}/>{app.error}</div>{/if}
  <section class="surface bridge-panel" aria-label="助手状态">
    <div class="bridge-header">
      <div class="headline">
        <span class="status-dot {overview.tone}"></span>
        <h2>{overview.title}</h2>
        <span class="muted small">{overview.detail}</span>
      </div>
      {#if resumeSetup}
        <Button variant="primary" onclick={() => onopen('setup')}>继续配置</Button>
      {:else if overview.action}
        <Button variant="primary" onclick={resolveStatus}>{overview.action}</Button>
      {:else}
        <button class="text-button" onclick={() => onopen('help','diagnostics')}>连接诊断 <Icon name="right" size={14}/></button>
      {/if}
    </div>
    <StatusGlass/>
    {#if app.setup.rebind && !app.snapshot.migrationRequired}
      <div class="rebind-draft">
        <span>换绑尚未完成，当前仍使用原绑定。</span>
        <Button variant="secondary" onclick={() => onopen('setup')}>继续换绑</Button>
      </div>
    {/if}
    {#if app.loaded && app.snapshot.configured && (link.canTest || app.receiptUncertain || app.snapshot.testSubmitted)}
      <div class="test-slot"><PhoneTest compact {onconfirm}/></div>
    {/if}
    {#if app.loaded && app.snapshot.configured && link.hooks}
      <button class="hook-tip" onclick={() => onopen('codex')}>
        <Icon name="triangle" size={16}/>{link.hooks === 'trust' ? '请在 Codex 中核对提醒钩子的信任状态' : '可安装提醒钩子，补充任务完成和待办提醒'}
        <Icon name="right" size={15}/>
      </button>
    {/if}
  </section>

  <div class="work-grid">
    <section class="surface history">
      <div class="section-heading">
        <div class="row"><h2>最近通知</h2><span class="small muted">{history.reading ? '近 7 天 · 仍在读取' : '近 7 天'}</span></div>
        <button class="text-button" onclick={() => onopen('notifications')}>查看全部 <Icon name="right" size={15}/></button>
      </div>
      {#if history.reading && !history.rows.length}
        <div class="empty-compact" role="status"><Icon name="loader" class="spin"/>正在读取最近通知…</div>
      {:else if history.failed}
        <div class="empty-compact"><Icon name="inbox"/><p>通知记录尚未核实</p><button class="text-button" onclick={() => onopen('notifications')}>查看通知记录</button></div>
      {:else if !history.rows.length}
        <div class="empty-compact"><Icon name="inbox" size={30}/><p>近 7 天没有通知</p><span>任务完成、出错或需要处理时，提醒会显示在这里。</span></div>
      {:else}
        {#if counts}
          <div class="metrics">
            {#each metrics as item}
              <button onclick={() => onopen('notifications', item.filter)} aria-label="{item.label} {item.value} 条">
                <span><i class="status-dot {item.tone}"></i>{item.label}</span><b>{item.value}</b>
              </button>
            {/each}
          </div>
        {/if}
        {#each history.rows as item (item.id)}
          <button class="notice-row" onclick={() => selectedId = item.id}>
            <Icon name={eventIcon(item.event)} class={toneFor(item)} size={19}/>
            <strong>{item.title}</strong><time>{item.time}</time>
            <Pill tone={deliveryTones[item.state]}>{deliveryLabels[item.state]}</Pill>
            <Icon name="right" size={15} class="muted"/>
          </button>
        {/each}
      {/if}
    </section>
    <section class="surface quick">
      <div class="section-heading"><h2>从 QQ 继续对话</h2><span class="small muted">示例</span></div>
      <div class="chat">
        <div class="incoming"><Icon name="bot" size={20}/><span>Codex 任务已完成</span></div>
        <div class="outgoing"><small>引用 · 任务已完成</small>再检查一下刚才的改动</div>
      </div>
      <p>每次都引用对应的提醒或对话回执。任务运行时，新正文会进入待发送队列。</p>
      <div class="quick-links">
        <button class="text-button" onclick={() => onopen('commands','find')}>找旧对话 <Icon name="right" size={15}/></button>
        <button class="text-button" onclick={() => onopen('commands','queue')}>查排队结果 <Icon name="right" size={15}/></button>
      </div>
    </section>
  </div>
  {#if selected}<DeliveryDetail record={selected} onclose={() => selectedId = ''}/>{/if}
</div>

<style>
  .rebind-draft { display: flex; align-items: center; flex-wrap: wrap; justify-content: space-between; gap: 8px; padding-top: 14px; color: var(--ink-soft); font-size: 14px; }
  .menu-anchor { position: relative; z-index: 3; }
  .menu-popover { position: absolute; top: calc(100% + 8px); right: 0; width: 185px; padding: 6px; border-radius: 17px; background: var(--glass-raised); box-shadow: var(--shadow-float); }
  .menu-popover button { display: flex; align-items: center; gap: 10px; width: 100%; min-height: 38px; padding: 0 11px; border: 0; border-radius: 11px; background: transparent; text-align: left; font-size: 14px; }
  .menu-popover button:hover { background: var(--blue-wash); }
  .menu-popover .danger-text { color: var(--danger); }
  .menu-popover .divider { margin: 5px 4px; }

  .bridge-panel { padding: 0 var(--inset) 14px; background: linear-gradient(112deg, var(--glass-raised), var(--surface) 62%, var(--glass)), radial-gradient(ellipse 37% 120% at 0 28%, var(--lavender), transparent), radial-gradient(ellipse 41% 110% at 100% 71%, var(--aqua), transparent); }
  .bridge-header, .headline, .quick-links, .hook-tip { display: flex; align-items: center; gap: 10px; }
  .bridge-header { justify-content: space-between; padding-block: 14px 10px; border-bottom: 1px solid var(--line); margin-bottom: 7px; }
  .headline { flex-wrap: wrap; gap: 3px 12px; }
  .headline h2 { font-size: 20px; }
  .headline .status-dot { margin-left: 4px; }
  .bridge-panel :global(.bridge) { padding-block: 12px; }
  .test-slot { margin-top: 6px; padding-top: 12px; border-top: 1px solid var(--line); }
  .hook-tip { margin-top: 8px; padding: 6px; font-size: 13px; border: 0; border-radius: 10px; background: transparent; color: var(--warning); text-align: left; }
  .hook-tip:hover { background: var(--warning-wash); }
  .work-grid { display: grid; grid-template-columns: minmax(0, 1.38fr) minmax(304px, 1fr); gap: 18px; margin-top: 18px; }
  .history, .quick { padding: 16px var(--inset) 12px; }
  .section-heading { min-height: 32px; gap: 6px; }
  .metrics { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); padding: 6px; margin-bottom: 9px; background: var(--glass); border: 1px solid var(--line); border-radius: 16px; }
  .metrics button { display: flex; flex-direction: column-reverse; justify-content: center; gap: 2px; align-items: center; background: none; border: none; border-radius: 11px; padding: 8px 0; }
  .metrics button:hover, .notice-row:hover { background: var(--surface-strong); }
  .metrics button span { display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--ink-soft); }
  .metrics i { width: 6px; height: 6px; box-shadow: none; }
  .metrics b { font-size: 21px; line-height: 1.25; font-variant-numeric: tabular-nums; }
  .metrics button:focus-visible { outline-offset: -2px; }
  .notice-row { display: grid; grid-template-columns: 20px auto 1fr auto 15px; gap: 10px; align-items: center; border: 0; background: none; width: 100%; min-height: 57px; text-align: left; padding: 9px 5px; }
  .notice-row + .notice-row { border-top: 1px solid var(--line); }
  .notice-row strong { font-size: 14px; }
  time { color: var(--muted); font-variant-numeric: tabular-nums; font-size: 13px; }
  .empty-compact { display: grid; justify-items: center; align-content: center; gap: 9px; min-height: 190px; color: var(--muted); font-size: 14px; text-align: center; }
  .quick { display: flex; flex-direction: column; }
  .chat { display: grid; gap: 9px; font-size: 14px; }
  .incoming { display: flex; gap: 8px; align-items: center; color: var(--blue-dark); }
  .incoming span { border-radius: 14px 14px 14px 4px; padding: 9px 14px; background: var(--surface-strong); color: var(--ink); }
  .outgoing { display: grid; gap: 5px; justify-self: end; padding: 9px 15px; border-radius: 16px 16px 4px 16px; color: white; background: var(--blue-fill); }
  .outgoing small { border-left: 2px solid rgb(255 255 255 / 64%); padding-left: 7px; font-size: 12px; }
  .quick p { margin-block: 13px 8px; line-height: 1.7; font-size: 13px; color: var(--muted); }
  .quick-links { margin: auto 0 0 -5px; gap: 3px 10px; flex-wrap: wrap; }
  @media (max-width: 1040px) {
    .work-grid { gap: 13px; margin-top: 14px; grid-template-columns: minmax(0,1.3fr) minmax(275px,1fr); }
      .metrics button span { gap: 5px; }
  }
  @media (min-width: 701px) and (max-width: 970px), (max-width: 460px) {
    .notice-row { grid-template-columns: 20px 1fr auto 15px; gap: 0 8px; }
    .notice-row > :global(svg), .notice-row :global(.pill) { grid-row: span 2; }
    time { grid-area: 2 / 2; font-size: 12px; }
    .metrics button span { font-size: 12px; }
    .section-heading .row { flex-wrap: wrap; gap: 2px 7px; }
  }
  @media(max-width: 700px) {
    .work-grid { grid-template-columns: 1fr; }
    .headline .small { flex-basis: 100%; }
    .headline h2 { font-size: 17px; }
    .bridge-panel :global(.bridge) { padding-block: 7px; }
    .bridge-header { padding-block: 11px 8px; }
    .history, .quick { padding-top: 12px; }
    .section-heading { margin-bottom: 6px; }
  }
</style>
