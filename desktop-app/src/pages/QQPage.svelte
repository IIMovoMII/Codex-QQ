<script lang="ts">
  import { onMount } from 'svelte';
  import { app } from '../app/state.svelte';
  import { capabilities } from '../app/capabilities';
  import { observedTime } from '../app/time';
  import PhoneTest from '../components/PhoneTest.svelte';
  import SectionTabs from '../components/SectionTabs.svelte';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import Overlay from '../components/Overlay.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import Toggle from '../components/Toggle.svelte';
  let { onconfirm, onopen }: { onconfirm: (kind: string) => void; onopen: (page: 'setup' | 'help', sub?: string) => void } = $props();
  let editing = $state(false);
  const link = $derived(capabilities(app.snapshot, app.loaded));
  function showGroupHelp() {
    app.helpSection = 'groups';
    onopen('help', 'guide');
  }
  let appId = $state(app.snapshot.appId);
  let secret = $state('');
  let replaceSecret = $state(false);
  let sandbox = $state(app.snapshot.sandbox);
  let appIdError = $state('');
  let saving = $state(false);
  const changingRobot = $derived(appId.trim() !== app.snapshot.appId);
  onMount(() => {
    const clear = () => { secret = ''; replaceSecret = false; editing = false; };
    window.addEventListener('app-window-hidden', clear);
    return () => window.removeEventListener('app-window-hidden', clear);
  });

  function openEditor() {
    appId = app.snapshot.appId;
    sandbox = app.snapshot.sandbox;
    appIdError = '';
    editing = true;
  }

  function closeEditor() {
    if (saving) return;
    editing = false;
    replaceSecret = false;
    secret = '';
    appIdError = '';
  }

  async function save() {
    if (saving) return;
    app.error = '';
    appIdError = '';
    if (!/^\d{5,30}$/.test(appId.trim())) { appIdError = '请输入有效的机器人 AppID。'; return; }
    if ((replaceSecret || changingRobot) && secret.trim().length < 8) { appIdError = '请填写新机器人的 AppSecret，至少需要 8 个字符。'; return; }
    const rebind = changingRobot;
    saving = true;
    try {
      const params = { appId: appId.trim(), sandbox, replaceSecret, ...(replaceSecret || rebind ? { appSecret: secret.trim() } : {}) };
      secret = '';
      const ok = rebind ? await app.beginRebind(params) : await app.run('commit_config_change', () => {
        app.snapshot.sandbox = sandbox;
        app.snapshot.receivedByUser = false;
        app.snapshot.testSubmitted = false;
      }, params);
      if (!ok) return;
      editing = false; replaceSecret = false;
      if (rebind) { onopen('setup'); return; }
      app.notify(app.preview ? '设计预览已更新示例配置，没有连接 QQ。' : '机器人配置已保存');
    } finally { saving = false; }
  }
  async function copy(text: string) {
    try { await navigator.clipboard.writeText(text); app.notify('已复制到剪贴板'); }
    catch { app.notify(text); }
  }
</script>

<div class="page">
  <PageHeader title="连接与授权" subtitle="最近检查 · {observedTime(app.snapshot.observedAt)}">
    <Button icon="refresh" onclick={() => void app.refresh()} loading={app.pending.includes('check_connections')}>检查连接</Button>
  </PageHeader>
  <SectionTabs group="connections"/>

  {#if !app.loaded}
    <section class="surface page-section empty-state"><h2>连接信息待核对</h2><p>请先重新检查本机服务。</p></section>
  {:else if app.snapshot.configurationIssue}
    <section class="surface page-section empty-state">
      <h2>原有 QQ 配置待核对</h2>
      <p>无法确认机器人、项目或接收会话。请检查助手数据目录中的 settings.json 和对应的网关配置，保留原文件。</p>
      <Button onclick={() => onopen('help', 'diagnostics')}>查看诊断</Button>
    </section>
  {:else if !app.snapshot.configured}
    <section class="surface page-section empty-state">
      <span class="empty-icon"><Icon name="bot" size={30}/></span>
      <h2>尚未配置 QQ 机器人</h2><p>准备好机器人 AppID、AppSecret 和测试 QQ 后，按向导完成私聊绑定。</p>
      <Button variant="primary" icon="arrow" onclick={() => onopen('setup')}>开始配置</Button>
    </section>
  {:else}
    {#if app.setup.rebind}
      <div class="note-banner page-section rebind-actions">
        <Icon name="info" size={18}/><span>已保留换绑进度。下方显示当前绑定。</span>
        <Button variant="primary" onclick={() => onopen('setup')}>继续换绑</Button>
        <Button variant="ghost" loading={app.pending.includes('cancel_pairing')} onclick={() => onconfirm('discard-rebind')}>放弃换绑…</Button>
      </div>
    {/if}
    <section class="surface page-section account">
      <div class="bot">
        <span class="bot-mark"><Icon name="bot" size={31}/></span>
        <div>
          <div class="row"><h2>QQ 机器人</h2><Pill tone={link.qq.tone}>{link.qq.label}</Pill></div>
          <p class="muted small">{app.snapshot.sandbox ? '平台沙箱' : '正式环境'}　AppID <span class="mono">{app.snapshot.appId || '待核对'}</span></p>
        </div>
        {#if !app.setup.rebind}<Button disabled={app.pending.includes('begin_rebind')} onclick={openEditor}>编辑配置</Button>{/if}
      </div>
      <div class="test"><PhoneTest {onconfirm}/></div>
    </section>

    <section class="page-section">
      <div class="section-heading"><h2>谁能通过 QQ 操作这台电脑</h2></div>
      <div class="surface access">
        <div class="access-row">
          <span class="settings-icon"><Icon name="user" size={18}/></span>
          <div><strong>本人私聊</strong><p class="small muted">OpenID　{app.snapshot.identity || '尚未核实'}</p></div>
          <div class="row">
            {#if app.snapshot.identity}<Button variant="ghost" icon="copy" aria-label="复制脱敏身份" title="复制脱敏身份" onclick={() => void copy(app.snapshot.identity)}/>{/if}
            {#if !app.setup.rebind}
              <Button loading={app.pending.includes('begin_rebind')} onclick={() => onconfirm('rebind')}>更换绑定…</Button>
            {/if}
          </div>
        </div>
        <div class="access-row">
          <span class="settings-icon"><Icon name="users" size={18}/></span>
          <div>
            <div class="row"><strong>群聊授权</strong><Pill>{app.snapshot.groupsEnabled === true ? '已限定群和成员' : app.snapshot.groupsEnabled === false ? '未开启' : '待核对'}</Pill></div>
            <p class="small muted">群内回复对全群可见，独立任务提醒仍发到原通知会话。</p>
          </div>
          <button class="text-button" onclick={showGroupHelp}>授权说明 <Icon name="right" size={16}/></button>
        </div>
      </div>
    </section>
    <div class="qq-links">
      <a href="https://q.qq.com/" target="_blank" rel="noreferrer">QQ 开放平台 <Icon name="external" size={15}/></a>
      <button class="text-button" onclick={() => onopen('help', 'diagnostics')}>收不到提醒？检查连接 <Icon name="right" size={16}/></button>
    </div>
  {/if}

  {#if app.error && !editing}<div class="error-banner" role="alert"><Icon name="error" size={18}/>{app.error}</div>{/if}
  {#if editing}
    <Overlay title="编辑机器人配置" onclose={closeEditor} busy={saving}>
      {#if app.error}<div class="error-banner" role="alert">{app.error}</div>{/if}
      <form class="form-grid" onsubmit={(event) => { event.preventDefault(); void save(); }}>
        <div class="field"><label for="qq-app-id">机器人 AppID</label><input id="qq-app-id" bind:value={appId} inputmode="numeric" autocomplete="off" aria-invalid={!!appIdError}/>{#if appIdError}<span class="field-error">{appIdError}</span>{:else}<small>用于连接已配置的 QQ 机器人。</small>{/if}</div>
        <div class="settings-row editor-setting"><span class="settings-icon"><Icon name="globe" size={17}/></span><div class="settings-copy"><strong>使用沙箱环境</strong><span>切换后需要重新检查连接。</span></div><Toggle checked={sandbox} label="使用沙箱环境" onchange={(value) => sandbox = value}/></div>
        <div class="credential-line"><div class="settings-icon"><Icon name="lock" size={17}/></div><div><strong>AppSecret</strong><p class="muted small">已配置，不会回填或显示现有密钥。</p></div><button type="button" class="text-button" onclick={() => { replaceSecret = !replaceSecret; secret = ''; }}>{replaceSecret ? '取消更换' : '替换密钥'}</button></div>
        {#if replaceSecret || changingRobot}<div class="field"><label for="qq-secret">新的 AppSecret</label><input id="qq-secret" type="password" bind:value={secret} autocomplete="new-password"/><small>密钥只保存在本机配置中，提交后清空输入框。</small></div>{/if}
        <div class="note-banner"><Icon name="info" size={18}/><span>{app.preview ? '当前窗口是设计预览；保存只更新示例字段。' : '保存时会短暂暂停监听。验证通过后才会更新配置。'}</span></div>
      </form>
        {#if changingRobot}<div class="note-banner"><Icon name="info" size={18}/><span>请在新机器人返回 OpenID 后确认身份。稍后继续或放弃换绑都会保留原绑定。</span></div>{/if}
      {#snippet footer()}<Button variant="secondary" disabled={saving} onclick={closeEditor}>取消</Button><Button variant="primary" loading={saving} onclick={() => void save()}>{changingRobot ? '连接新机器人并重新绑定…' : '验证并保存'}</Button>{/snippet}
    </Overlay>
  {/if}
</div>

<style>
  .rebind-actions { display: flex; flex-wrap: wrap; align-items: center; }
  .rebind-actions > span { flex: 1 1 200px; }
  .account, .access { padding: 0 var(--inset); }
  .bot, .access-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 10px 14px; padding-block: 18px; }
  .bot-mark { display: grid; width: 54px; height: 54px; place-items: center; background: linear-gradient(150deg,#47d5e5,#0875e7); color: white; border-radius: 18px; box-shadow: var(--shadow-contact); }
  .test, .access-row + .access-row { border-top: 1px solid var(--line); }
  .test { padding-block: 16px; }
  p { margin-top: 4px; }
  .row { flex-wrap: wrap; }
  .qq-links, a { display: flex; align-items: center; gap: 5px; flex-wrap: wrap; font-size: 14px; }
  .qq-links { margin: 12px 4px; justify-content: space-between; }
  .credential-line { display: grid; grid-template-columns: auto minmax(0,1fr) auto; align-items: center; gap: 10px; }
  .editor-setting { padding-inline: 0; }
  .error-banner { margin-block: 12px; }
  @media (max-width: 580px) {
    .bot, .access-row { grid-template-columns: auto minmax(0, 1fr); gap: 6px 10px; padding-block: 14px; }
    .bot > :global(.button), .access-row > :last-child { grid-column: 2; justify-self: start; }
    .bot-mark { width: 40px; height: 40px; border-radius: 13px; }
    .credential-line { grid-template-columns: 1fr auto; }
    .credential-line .settings-icon { display: none; }
  }
</style>
