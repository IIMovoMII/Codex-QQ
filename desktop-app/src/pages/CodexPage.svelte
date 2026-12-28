<script lang="ts">
  import { app } from '../app/state.svelte';
  import { observedTime } from '../app/time';
  import { capabilities } from '../app/capabilities';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import SectionTabs from '../components/SectionTabs.svelte';
  import Pill from '../components/Pill.svelte';

  let { onconfirm }: { onconfirm: (kind: string) => void } = $props();
  const link = $derived(capabilities(app.snapshot, app.loaded));
  const features = $derived([
    { title: '任务提醒', description: '将完成、出错和需要处理的事件发往通知会话。', icon: 'bell', condition: link.push },
    { title: '引用回复', description: '引用目标提醒或回执，向对应的对话发送正文。', icon: 'message', condition: link.reply },
    { title: '运行中排队', description: '目标忙时加入原生队列。引用发送回执发“状态”核对进度。', icon: 'list', condition: link.reply },
  ]);
  const running = $derived(app.snapshot.codex === 'ready' || app.snapshot.codex === 'limited');
</script>

<div class="page">
  <PageHeader title="连接与授权" subtitle="最近检查 · {observedTime(app.snapshot.observedAt)}">
    <Button icon="refresh" onclick={() => void app.refresh()} loading={app.pending.includes('check_connections')}>重新检查</Button>
  </PageHeader>
  <SectionTabs group="connections"/>
  {#if app.error}<div class="error-banner" role="alert"><Icon name="error" size={18}/>{app.error}</div>{/if}

  <section class="surface page-section machine" aria-label="Codex 与助手连接路径">
    <span class="machine-icon"><Icon name="code" size={30}/></span>
    <div>
      <div class="row">
        <h2>Codex 连接</h2>
        <Pill tone={link.codex.tone}>{app.snapshot.codex === 'limited' ? '已连接 · 控制受限' : running ? '可用' : link.codex.label}</Pill>
      </div>
      <p class="muted small">Codex Desktop　<span>{running ? '运行中' : app.snapshot.codex === 'offline' ? '未运行' : '待核对'}</span></p>
    </div>
    <Button icon="external" onclick={() => void app.run('open_codex')}>打开 Codex</Button>
  </section>

  <section class="page-section">
    <div class="section-heading"><h2>QQ 能做什么</h2><button class="text-button" onclick={() => app.navigate('commands','reply')}>查看指令 <Icon name="right" size={16}/></button></div>
    <div class="surface capabilities">
      {#each features as feature}
        <div class="capability">
          <span class="settings-icon"><Icon name={feature.icon} size={18}/></span>
          <div><strong>{feature.title}</strong><p class="muted small">{feature.description}</p></div>
          <Pill tone={feature.condition.tone}>{feature.condition.label}</Pill>
        </div>
      {/each}
    </div>
  </section>
  {#if app.loaded && app.snapshot.hooks !== 'unknown'}
    <section class="page-section surface hook">
      <span class="settings-icon"><Icon name="shield" size={18}/></span>
      <div>
        <div class="row"><h2>提醒钩子</h2>
          <Pill tone={link.hooks ? 'warning' : 'success'}>{link.hooks === 'install' ? '未安装或未启用' : link.hooks === 'trust' ? '需在 Codex 信任' : '已安装并启用'}</Pill>
        </div>
        <p class="muted small">补充任务完成和需要你参与时的提醒。</p>
      </div>
      {#if link.hooks === 'install'}<Button onclick={() => onconfirm('install-hooks')}>安装提醒钩子…</Button>
      {:else if link.hooks === 'trust'}<Button onclick={() => onconfirm('trust-hooks')}>打开 Codex 处理</Button>{/if}
    </section>
  {/if}
  <p class="muted small foot">异步问题、登录验证和额外授权请在电脑上处理。</p>
</div>

<style>
  .machine, .hook, .capability { display: grid; grid-template-columns: auto minmax(0,1fr) auto; align-items: center; gap: 10px 14px; padding: 16px var(--inset); }
  .machine-icon { display: grid; place-items: center; width: 54px; height: 54px; border-radius: 18px; background: linear-gradient(140deg,#ae9aff,#6855db); color: white; }
  .capabilities { padding-inline: var(--inset); }
  .capability { padding: 13px 0; }
  .capability + .capability { border-top: 1px solid var(--line); }
  .row { flex-wrap: wrap; }
  p { margin-top: 3px; }
  .foot { margin: 14px 4px; }
  @media(max-width: 580px) {
    .machine, .hook { grid-template-columns: auto minmax(0, 1fr); }
    .machine > :global(.button), .hook > :global(.button) { grid-column: 2; justify-self: start; }
    .capability { gap: 8px; }
    .capability .settings-icon { display: none; }
    .capability { grid-template-columns: 1fr auto; }
  }
</style>
