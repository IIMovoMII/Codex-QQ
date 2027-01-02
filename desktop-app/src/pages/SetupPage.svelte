<script lang="ts">
  import { onMount } from 'svelte';
  import { app } from '../app/state.svelte';
  import { execute, runtimeStopMessage, readSetup } from '../bridge/client';
  import type { Command, SetupState } from '../bridge/contracts';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import Toggle from '../components/Toggle.svelte';
  import PhoneTest from '../components/PhoneTest.svelte';
  let { onconfirm, onopen }: { onconfirm: (kind: string) => void; onopen: (page: 'overview' | 'help') => void } = $props();
  function initialStep() {
    if (app.preview && !app.setup.rebind) return 0;
    if (app.setup.phase === 'configured' && app.setup.step < 8 && app.snapshot.runtime !== 'ready') return 5;
    return Math.min(app.setup.step, 7);
  }
  let step = $state(initialStep());
  let appId = $state('');
  let secret = $state('');
  let revealSecret = $state(false);
  let openId = $state('');
  let permission = $state(false);
  let sandbox = $state(false);
  let busy = $state(false);
  let error = $state('');
  let retryRuntime = $state(false);
  let pairingUnverified = $state(false);
  let revealHelp = $state(false);
  let autoStart = $state(app.snapshot.startup);
  let content: HTMLDivElement;
  $effect(() => {
    const current = step;
    const frame = requestAnimationFrame(() => {
      if (step === current && content) {
        content.closest('.main-scroll')?.scrollTo(0, 0);
        content.focus({ preventScroll: true });
      }
    });
    return () => cancelAnimationFrame(frame);
  });
  const target = $derived(app.setup.appId ? 'AppID ' + app.setup.appId + (app.setup.sandbox ? ' · 沙箱' : ' · 正式环境') : '');
  const groups = $derived(app.setup.rebind ? ['连接机器人', '确认身份'] : ['准备', '机器人', '连接', '绑定', '完成']);
  const currentGroup = $derived(app.setup.rebind ? Number(step === 4) : step === 0 ? 0 : step === 1 ? 1 : step <= 3 ? 2 : step === 4 ? 3 : 4);
  const labels = ['检查并准备', '我已准备好', '保存并连接', '重新连接', '确认绑定', '启动助手', '安装提醒钩子', '进入概览'];

  function applyStep(setup: SetupState) {
    app.setup = setup;
    pairingUnverified = false;
    step = Math.min(setup.step, 7);
    if (step !== 4) {
      openId = '';
      permission = false;
      revealHelp = false;
    }
  }

  function pairingFailure(setup: SetupState) {
    applyStep(setup);
    if (setup.phase === 'new') return '未能保存凭据。请检查数据目录是否可写、是否已有配置，再重新填写密钥。';
    if (setup.phase === 'pairing' && !setup.ready) return 'QQ 连接未就绪。请核对网络、凭据和沙箱设置，再重新连接。';
    if (setup.phase === 'configured') return '已读取到绑定记录，请先核对授权身份。';
    return '未能确认绑定进度，请稍后继续并检查本机诊断。';
  }

  // While the user is in QQ waiting for an OpenID, a disconnect must be
  // recoverable without first entering an identity. Never auto-reconnect.
  $effect(() => {
    if (app.preview || step !== 4 || busy) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function checkPairing() {
      try {
        const setup = await readSetup();
        if (!active) return;
        pairingUnverified = false;
        if (!setup.ready) error = pairingFailure(setup);
      } catch {
        if (active) pairingUnverified = true;
      }
      if (active) timer = setTimeout(checkPairing, 5000);
    }
    timer = setTimeout(checkPairing, 5000);
    return () => { active = false; clearTimeout(timer); };
  });

  async function perform(command: Command, params: Record<string, unknown> = {}) {
    if (busy || app.pending.includes('cancel_pairing') || app.pending.includes('pause_pairing')) return false;
    busy = true; error = ''; app.error = '';
    try {
      const result = await execute(command, params);
      if (result.status !== 'confirmed') {
        const stopMessage = runtimeStopMessage(result.errorCode);
        if (result.errorCode === 'listener_restore_failed') {
          await app.checkBindingAfterStop();
        } else if (stopMessage) {
          error = stopMessage;
        } else if (result.errorCode === 'setup_step_failed_check_diagnostics' &&
            (command === 'begin_pairing' || command === 'complete_binding')) {
          error = pairingFailure(await readSetup());
        } else if (result.errorCode === 'rebind_config_changed_preserved') {
          applyStep(await readSetup());
          error = '原配置已变化，换绑未提交。请放弃本次换绑，核对当前配置后重新开始。';
        } else if (result.errorCode === 'formal_qq_connection_pending') {
          retryRuntime = true;
          error = '正式 QQ 连接超时，绑定已保留。请检查网络后重启助手和 QQ 网关。';
        } else if (result.errorCode === 'codex_config_missing') {
          error = '未找到 Codex 配置文件。请先打开 Codex Desktop 完成初始化，或选择“稍后设置提醒”。';
        } else if (result.errorCode === 'runtime_not_ready' || result.errorCode === 'runtime_start_failed') {
          step = 5;
          error = '助手尚未就绪。请检查运行状态后再启动，原绑定已保留。';
        } else if (command === 'prepare_files') {
          error = '准备未完成。请检查安装文件、磁盘空间和数据目录写入权限。';
        } else {
          error = '操作尚未确认（' + result.operationId + '）。请先核对结果，不要重复提交。';
        }
        return false;
      }
      if (result.data?.snapshot) app.applySnapshot(result.data.snapshot);
      if (result.data?.setup) applyStep(result.data.setup);
      return true;
    } catch {
      error = '无法确认本机服务结果。重新打开后将读取已保存进度；不要重复提交。';
      return false;
    } finally { busy = false; }
  }
  async function forward() {
    if (busy) return;
    if (step === 0) { if (await perform('prepare_files') && app.preview) step = 1; }
    else if (step === 1) { if (await perform('robot_ready') && app.preview) step = 2; }
    else if (step === 2 || step === 3) {
      if (step === 2 && (!/^\d{5,30}$/.test(appId.trim()) || secret.trim().length < 8)) {
        error = '请输入有效的机器人 AppID 和 AppSecret。'; return;
      }
      const params = step === 2 ? { appId: appId.trim(), appSecret: secret.trim(), sandbox } : {};
      secret = ''; revealSecret = false;
      step = 3;
      const ok = await perform('begin_pairing', params);
      if (ok && app.preview) {
        if (app.setup.rebind) app.setup = { ...app.setup, step: 4, ready: true, appId: params.appId || app.setup.appId };
        step = 4;
      }
    } else if (step === 4) {
      if (!/^[A-Za-z0-9_-]{8,128}$/.test(openId.trim()) || /^\d+$/.test(openId.trim()) || !permission) {
        error = '请填机器人返回的 OpenID（不是 QQ 号），并确认本人授权。'; return;
      }
      if (await perform('complete_binding', { openId: openId.trim(), confirmed: permission })) {
        openId = '';
        if (app.preview && app.setup.rebind) {
          app.snapshot.appId = app.setup.appId || app.snapshot.appId;
          app.snapshot.sandbox = app.setup.sandbox ?? app.snapshot.sandbox;
          app.snapshot.identity = '•••• 示例';
          app.snapshot.groupsEnabled = false;
          app.snapshot.testSubmitted = false;
          app.snapshot.receivedByUser = false;
          app.setup = { phase: 'configured', step: 8, ready: false };
          onopen('overview');
        } else if (app.preview) {
          app.snapshot.configured = true;
          app.snapshot.appId = appId.trim();
          app.snapshot.runtime = 'stopped';
          app.snapshot.hooks = 'missing';
          app.snapshot.sandbox = sandbox;
          app.snapshot.testSubmitted = false;
          app.snapshot.receivedByUser = false;
          step = 5;
        }
        else if (app.setup.step === 8) {
          onopen('overview');
          app.notify('已更换 QQ 绑定，请在连接与授权中验证手机收信。');
        }
      }
    } else if (step === 5) {
      if (await perform(retryRuntime ? 'restart_runtime' : 'start_runtime')) {
        retryRuntime = false;
        if (app.preview) { app.snapshot.runtime = 'ready'; app.snapshot.qq = 'ready'; app.snapshot.qqApi = 'ready'; step = 6; }
        else await perform('advance_setup', { step: 6 });
      }
    } else if (step === 6) {
      if (await perform('install_hooks')) {
        if (app.preview) { app.snapshot.hooks = 'ready'; step = 7; }
        else await perform('advance_setup', { step: 7 });
      }
    } else {
      if (autoStart !== app.snapshot.startup && !(await perform('set_startup', { enabled: autoStart }))) return;
      if (app.preview) {
        app.snapshot.startup = autoStart;
        app.snapshot.startupEnabled = autoStart;
        app.snapshot.startupConfiguredVerified = autoStart;
      }
      if (app.preview || await perform('advance_setup', { step: 8 })) onopen('overview');
    }
  }
  async function later() {
    if (busy) return;
    clearFields();
    busy = true;
    await app.leaveSetup();
    busy = false;
    if (app.error) error = app.error;
  }
  async function skipHooks() {
    if (app.preview) { app.snapshot.hooks = 'missing'; step = 7; }
    else await perform('advance_setup', { step: 7 });
  }
  function back() { if (!busy && step <= 2 && step > 0) { step--; error = ''; } }
  onMount(() => {
    window.addEventListener('app-window-hidden', clearFields);
    return () => window.removeEventListener('app-window-hidden', clearFields);
  });
  function clearFields() {
    secret = ''; openId = ''; revealSecret = false; permission = false;
  }
  async function editCredentials() {
    clearFields();
    if (app.preview) {
      if (app.setup.rebind) app.setup = { phase: 'new', step: 2, ready: false, rebind: true };
      step = 2;
    }
    else await perform('edit_pairing');
  }
  async function copy() {
    try { await navigator.clipboard.writeText('绑定'); app.notify('已复制绑定指令'); }
    catch { app.notify('请在 QQ 私聊机器人发送：绑定'); }
  }
</script>

<div class="page setup-page">
  <PageHeader title={app.setup.rebind ? '更换 QQ 绑定' : '首次配置'} subtitle={app.setup.rebind ? '确认新身份后才会更换绑定。稍后继续将恢复原来的监听状态。' : '配置进度保存在本机，可稍后继续。'}>
    <Button variant="ghost" icon="close" disabled={busy} aria-label="稍后继续" onclick={() => void later()}></Button>
  </PageHeader>
  <ol class="progress-steps" class:rebind={app.setup.rebind} aria-label="配置进度">
    {#each groups as group, i}
      <li class="step" class:current={i === currentGroup} class:done={i < currentGroup} aria-current={i === currentGroup ? 'step' : undefined}>
        <span class="step-count">{#if i < currentGroup}<Icon name="check" size={14}/>{:else}{i + 1}{/if}</span>{group}
      </li>
    {/each}
  </ol>
  <div class="setup-content" bind:this={content} tabindex="-1">
    <div class="setup-icon"><Icon name={step === 4 ? 'user' : step === 7 ? 'success' : 'bot'} size={32}/></div>
    {#if step === 0}
      <h2 class="setup-title">用 QQ 收提醒、接着做任务</h2>
      <p class="setup-subtitle">准备好本人 QQ 和一台运行 Codex 的 Windows 电脑。没有机器人也可以从下一步开始。</p>
      <div class="surface phase-list">
        <div class="phase-row"><Icon name="bot"/><span>创建或选择 QQ 机器人</span><Pill tone="info">QQ 开放平台</Pill></div>
        <div class="phase-row"><Icon name="user"/><span>私聊机器人，绑定自己的 QQ</span><Pill>本人授权</Pill></div>
        <div class="phase-row"><Icon name="phone"/><span>启动助手，测试手机收信</span><Pill>可稍后验证</Pill></div>
        <div class="phase-row"><Icon name="code"/><span>Codex 本机连接</span><Pill tone={app.snapshot.codex === 'ready' ? 'success' : 'warning'}>{app.snapshot.codex === 'ready' ? '已连接' : app.snapshot.codex === 'limited' ? '控制受限' : '可稍后连接'}</Pill></div>
      </div>
    {:else if step === 1}
      <h2 class="setup-title">准备你的 QQ 机器人</h2>
      <p class="setup-subtitle">还没有机器人？跟着下面三步完成。</p>
      <div class="surface credential-form">
        <h3>1 · 创建机器人</h3><p class="muted">打开 QQ 开放平台，登录控制台并创建机器人，按平台要求完成认证。</p>
        <a class="text-link" href="https://q.qq.com/" target="_blank" rel="noreferrer">打开 QQ 开放平台 ↗</a>
        <h3>2 · 找到 AppID 与 AppSecret</h3><p class="muted">在“开发设置 / 开发管理”中查看机器人 AppID，生成或查看 AppSecret。</p>
        <h3>3 · 添加自己的测试 QQ</h3><p class="muted">在沙箱或服务范围中加入本人 QQ，开启私信测试。平台登录、实名与验证码需要你本人完成。</p>
        <div class="note-banner"><Icon name="lock" size={17}/><span>AppSecret 是机器人密钥，不是 QQ 密码。仅在下一页本机填写，不要发到聊天或 GitHub。</span></div>
      </div>
    {:else if step === 2}
      <h2 class="setup-title">连接你的机器人</h2><p class="setup-subtitle">{app.preview ? '预览只需虚构的示例值，请勿输入真实密钥。' : '凭据只通过本机配置服务保存。'}</p>
      <div class="surface credential-form">
        <label for="setup-app-id">机器人 AppID</label><input class="text-input" id="setup-app-id" bind:value={appId} inputmode="numeric" autocomplete="off" placeholder="输入机器人 AppID"/>
        <label for="setup-secret">AppSecret</label><input class="text-input" id="setup-secret" type={revealSecret ? 'text' : 'password'} bind:value={secret} autocomplete="new-password" placeholder="仅在本机输入密钥"/><button class="text-button" onclick={() => revealSecret = !revealSecret}>{revealSecret ? '隐藏本次输入' : '显示本次输入'}</button>
        <label class="checkbox-row"><input type="checkbox" bind:checked={sandbox}/><span>使用沙箱环境</span></label>
        <small>AppID 不是普通 QQ 号。密钥提交后清除页面字段；已有有效配置不会被覆盖。</small>
      </div>
    {:else if step === 3 && app.setup.rebind && app.setup.phase === 'recover'}
      <h2 class="setup-title">换绑进度待核对</h2>
      <p class="setup-subtitle">请先核对当前身份。如需重新绑定，请放弃本次进度后再开始。</p>
    {:else if step === 3}
      <h2 class="setup-title">{busy ? '正在连接 QQ' : '继续 QQ 连接'}</h2>
      <p class="setup-subtitle">{target || '等待本次连接完成认证。'}{app.setup.rebind ? '　重新连接时将暂停原监听。' : ''}</p>
      <div class="surface phase-list"><div class="phase-row"><Icon name={busy ? 'loader' : 'link'} class={busy ? 'spin' : ''}/><span>{busy ? '认证连接，等待本次 QQ READY（最多 45 秒）' : '已保存的配置可以继续连接，无需再次填写密钥'}</span><Pill tone="warning">待核对</Pill></div></div>
      <Button variant="ghost" disabled={busy} onclick={() => void editCredentials()}>返回修改凭据</Button>
    {:else if step === 4}
      <h2 class="setup-title">绑定你的 QQ</h2><p class="setup-subtitle">{app.setup.rebind ? '确认后仅授权这个 QQ 身份，原群聊授权将关闭。' : '只允许你指定的 QQ 身份控制这台电脑。'}</p>
      <div class="surface binding-status">
        <span class="status-dot {pairingUnverified ? 'warning' : 'success'}"></span>
        <span>{target ? target + '　' : ''}{pairingUnverified ? '暂时无法核对 QQ 连接，正在重新检查' : '本次 QQ 连接已就绪'}</span>
        <button class="text-button" disabled={busy} onclick={() => void editCredentials()}>返回修改凭据</button>
      </div>
      <section class="surface bind-card"><span class="bind-number">1</span><div><h3>用自己的 QQ 私聊机器人</h3><p>发送下面的指令，获取你的身份标识。</p><div class="command-field"><strong>绑定</strong><Button variant="ghost" icon="copy" onclick={() => void copy()}>复制指令</Button></div></div></section>
      <section class="surface bind-card"><span class="bind-number">2</span><div><h3>填写机器人返回的 OpenID</h3><label class="visually-hidden" for="openid">机器人返回的 OpenID</label><input id="openid" bind:value={openId} autocomplete="off" spellcheck="false" placeholder="粘贴机器人返回的 OpenID"/><small>填写 OpenID，而非 QQ 号码。</small><label class="checkbox-row"><input type="checkbox" bind:checked={permission}/><span>只允许这个 QQ 身份控制本机</span></label><button class="binding-help" aria-expanded={revealHelp} onclick={() => revealHelp = !revealHelp}>找不到 OpenID？ <Icon name={revealHelp ? 'down' : 'right'} size={16}/></button>{#if revealHelp}<p class="help-inline">确认在本人 QQ 私聊已配置的机器人发送“绑定”，并已添加测试成员。不要填写 QQ 号或引用他人的身份。</p>{/if}</div></section>
    {:else if step === 5}
      <h2 class="setup-title">启动正式助手</h2><p class="setup-subtitle">绑定已保存。接下来启动监听与正式 QQ 连接。</p>
      <div class="surface phase-list"><div class="phase-row"><Icon name="user"/><span>授权身份 · {app.snapshot.identity || '已保存'}</span></div><div class="phase-row"><Icon name="activity"/><span>正式助手</span><Pill tone={app.snapshot.runtime === 'ready' ? 'success' : 'warning'}>{app.snapshot.runtime === 'ready' ? '运行中' : '待启动'}</Pill></div></div>
    {:else if step === 6}
      <h2 class="setup-title">设置任务提醒</h2><p class="setup-subtitle">在 Codex 完成任务或需要你参与时接收提醒。</p>
      <div class="surface hook-preview"><strong>将要变更</strong><div class="preview-line"><Icon name="check" size={16}/>合并本程序的提醒钩子</div><div class="preview-line"><Icon name="check" size={16}/>启用 Codex hooks 功能</div><p class="muted">其他设置保留。安装后如 Codex 提示命令信任，请在电脑上核对。</p></div>
      <Button variant="ghost" disabled={busy} onclick={() => void skipHooks()}>稍后设置提醒</Button>
    {:else}
      <h2 class="setup-title">验证收信，试一次引用回复</h2>
      <p class="setup-subtitle">可以稍后在“连接与授权”中验证收信。</p>
      <section class="surface credential-form">
        <PhoneTest {onconfirm}/>
        {#if app.error}<div role="alert" class="error-banner">{app.error}</div>{/if}
      </section>
      <section class="surface credential-form">
        <h3>用自己的 QQ 私聊机器人</h3>
        <p>发送“对话”，长按或右键引用返回的列表，回复序号。再引用选中对话的回执，发送“设置”查看当前状态。</p>
        <small>每次操作都要引用目标。进入概览后，打开“QQ 指令”可以查看更多示例。</small>
      </section>
      <div class="surface finish-autostart"><Toggle checked={autoStart} label="登录 Windows 后启动" onchange={(v) => autoStart = v}/><span>登录 Windows 后启动</span><small>点击“进入概览”时保存；实际登录效果另行核对。</small></div>
    {/if}
  </div>
  <footer class="setup-footer glass">
    {#if error || (app.error && step !== 7)}
      <div class="error-banner" role="alert"><Icon name="error" size={17}/>{error || app.error}</div>
    {/if}
    <div class="setup-footer-actions">
      <Button variant="ghost" disabled={busy} onclick={() => void later()}>稍后继续</Button>
      {#if busy}<span class="muted small" role="status">正在处理，请等待确认…</span>{/if}
      <div class="row">
        {#if app.setup.rebind}<Button disabled={busy || app.pending.includes('cancel_pairing')} onclick={() => onconfirm('discard-rebind')}>放弃换绑…</Button>
        {:else if step > 0 && step < 3}<Button disabled={busy} onclick={back}>上一步</Button>{/if}
        {#if !app.setup.rebind || app.setup.phase !== 'recover'}
          <Button variant="primary" loading={busy} disabled={step === 4 && pairingUnverified} onclick={() => void forward()}>
            {step === 5 && retryRuntime ? '重启助手并重试' : labels[step]}
          </Button>
        {/if}
      </div>
    </div>
  </footer>
</div>

<style>
  .setup-page { display: flex; flex-direction: column; min-height: 100%; gap: 18px; padding-bottom: 16px; }
  .setup-page :global(.page-header) { margin-bottom: 0; }
  .progress-steps, .setup-content, .setup-footer { width: min(740px, 100%); margin-inline: auto; }
  .progress-steps { display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 5px; margin-block: 0; padding: 5px; list-style: none; border: 1px solid var(--rim); border-radius: 28px; background: var(--glass); backdrop-filter: var(--blur); }
  .progress-steps.rebind { grid-template-columns: 1fr 1fr; }
  .step { display: flex; align-items: center; justify-content: center; gap: 8px; min-height: 38px; padding: 3px; border-radius: 22px; color: var(--muted); font-size: 14px; font-weight: 550; }
  .step-count { display: grid; place-items: center; width: 22px; height: 22px; border: 1px solid currentColor; border-radius: 50%; font-size: 12px; }
  .step.current { background: var(--blue-fill); color: white; box-shadow: var(--shadow-contact); }
  .step.done { color: var(--success); }
  .setup-content { flex: 1; outline: none; }
  .setup-icon { margin: 4px auto 12px; }
  .setup-title { font-size: 26px; font-weight: 700; letter-spacing: -.02em; text-align: center; }
  .setup-subtitle { margin: 6px 0 20px; text-align: center; font-size: 14px; color: var(--muted); }
  .phase-list { padding: 4px var(--inset); }
  .phase-row { display: grid; grid-template-columns: 24px minmax(0, 1fr) auto; align-items: center; gap: 12px; min-height: 59px; padding: 12px 0; }
  .phase-row + .phase-row { border-top: 1px solid var(--line); }
  .phase-row > :global(svg), .preview-line > :global(svg) { color: var(--blue-dark); }
  .credential-form { display: grid; gap: 11px; padding: var(--inset); }
  .credential-form h3:not(:first-child) { margin-top: 6px; }
  .credential-form p { line-height: 1.7; font-size: 14px; }
  .credential-form small { color: var(--muted); }
  .credential-form .text-button { justify-self: end; }
  .binding-status { display: flex; align-items: center; gap: 12px; padding: 14px var(--inset); }
  .binding-status .text-button { margin-left: auto; flex-shrink: 0; }
  .bind-card { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 15px; padding: var(--inset); margin-top: 12px; }
  .bind-card h3 { margin-bottom: 7px; }
  .bind-card p, .bind-card small { color: var(--muted); margin-bottom: 10px; }
  .bind-number { display: grid; place-items: center; width: 32px; height: 32px; border-radius: 50%; background: var(--blue-wash); color: var(--blue-dark); font-weight: 700; }
  .command-field { display: flex; justify-content: space-between; align-items: center; background: var(--blue-wash); padding: 6px 10px 6px 16px; border-radius: 14px; }
  .bind-card input:not([type]) { margin: 5px 0; }
  .bind-card .checkbox-row { margin-top: 12px; }
  .binding-help { display: flex; align-items: center; gap: 8px; margin-top: 10px; min-height: 34px; border: 0; background: transparent; color: var(--blue-dark); padding: 0; font-size: 14px; }
  .help-inline { margin-top: 7px; }
  .hook-preview { display: grid; gap: 15px; padding: var(--inset); }
  .preview-line { display: flex; align-items: center; gap: 8px; }
  .finish-autostart { display: grid; grid-template-columns: auto 1fr; align-items: center; gap: 4px 14px; padding: var(--inset); margin-top: 12px; }
  .finish-autostart :global(.toggle) { grid-row: span 2; }
  .finish-autostart small { color: var(--muted); }
  .setup-footer { position: sticky; bottom: 10px; z-index: 2; padding: 11px 13px; }
  .setup-footer .error-banner { margin-bottom: 10px; }
  .setup-footer-actions { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
  @media (max-height: 640px) {
    .setup-page { gap: 12px; }
    .setup-page :global(.page-header p), .setup-icon { display: none; }
    .setup-subtitle { margin-bottom: 12px; }
    .phase-row { min-height: 46px; padding-block: 8px; }
    .setup-title { font-size: 22px; }
    .setup-footer { padding-block: 7px; }
  }
  @media (max-width: 640px) {
    .setup-page { gap: 14px; }
    .progress-steps { gap: 2px; border-radius: 20px; }
    .step { flex-direction: column; gap: 2px; border-radius: 15px; padding: 6px 1px; font-size: 12px; }
    .step-count { width: 19px; height: 19px; font-size: 11px; }
    .setup-title { font-size: 22px; }
    .setup-subtitle { font-size: 13px; }
    .phase-row { gap: 7px; grid-template-columns: 22px minmax(0, 1fr) minmax(0, auto); }
    .phase-row :global(.pill) { max-width: 100px; }
    .bind-card { gap: 9px; }
    .bind-number { width: 25px; height: 25px; }
    .setup-footer { padding: 8px; }
    .setup-footer-actions { flex-wrap: wrap; }
    .setup-footer-actions .muted { order: -1; flex-basis: 100%; text-align: center; }
    .setup-footer .row { gap: 5px; }
    .setup-footer :global(.button) { padding-inline: 9px; }
  }
</style>
