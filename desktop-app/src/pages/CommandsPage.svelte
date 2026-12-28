<script lang="ts">
  import { app } from '../app/state.svelte';
  import { capabilities } from '../app/capabilities';
  import { examples } from '../app/commands';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import QuoteGuide from '../components/QuoteGuide.svelte';

  const active = $derived(examples.find(item => item.id === app.subroute) || examples[0]);
  const sequence = $derived(active.id === 'find' || active.id === 'create' || active.id === 'questions');
  const link = $derived(capabilities(app.snapshot, app.loaded));
  async function copy(message: string) {
    try {
      await navigator.clipboard.writeText(message);
      app.notify('已复制示例，请在 QQ 中核对目标后发送。');
    } catch { app.notify('无法写入剪贴板，请手动选中示例复制。', true); }
  }
</script>

<div class="page">
  <PageHeader title="QQ 指令" subtitle="在 QQ 私聊机器人时使用。复制示例不会发送消息。">
    <Button icon="link" onclick={() => app.navigate('codex')}>查看连接</Button>
  </PageHeader>
  {#if link.reply.tone !== 'success'}
    <div class="note-banner"><Icon name="warning" size={18}/>引用回复{link.reply.label}。恢复连接后请重新选择对话，离线指令不会补执行。</div>
  {/if}
  <div class="guide">
    <nav class="topics surface" aria-label="指令场景">
      {#each examples as example}
        <button aria-current={active.id === example.id ? 'page' : undefined} onclick={() => app.navigate('commands', example.id)}>
          <Icon name={example.icon} size={19}/>
          <span>{example.name}<small>{example.hint}</small></span>
        </button>
      {/each}
    </nav>
    <article class="surface">
      <div class="section-heading"><h2>{active.name}</h2><Pill tone="info">操作示例</Pill></div>
      {#if !sequence}<p>按需要选择一条，分别引用对应的消息。</p>{/if}
      <ol>
        {#each active.steps as step, i}
          <li>
            <span class="index">{#if sequence}{i + 1}{:else}<Icon name="message" size={14}/>{/if}</span>
            <div>
              <div class="context">{step.quote ? '引用' + step.quote : '直接私聊机器人'}</div>
              <div class="sample">
                <strong>{step.message}</strong>
                <button class="icon-button" aria-label="复制示例 {step.message}" title="复制示例" onclick={() => void copy(step.message)}><Icon name="copy" size={17}/></button>
              </div>
              <p>{step.result}</p>
            </div>
          </li>
        {/each}
      </ol>
      <div class="note-banner"><Icon name="info" size={17}/><span>{active.note}</span></div>
      <details><summary>手机和电脑上怎么引用？</summary><QuoteGuide/></details>
    </article>
  </div>
</div>

<style>
  .guide { display: grid; grid-template-columns: clamp(210px, 27%, 290px) minmax(0, 1fr); gap: 18px; align-items: start; }
  .page > .note-banner { margin-bottom: 16px; }
  .topics { padding: 9px; display: grid; gap: 3px; }
  .topics button { display: flex; align-items: center; gap: 11px; padding: 13px; text-align: left; border: 0; border-radius: 15px; background: transparent; font-weight: 600; }
  .topics button:hover { background: var(--surface-strong); }
  .topics button[aria-current] { background: var(--blue-wash); color: var(--blue-dark); }
  .topics small { display: block; margin-top: 3px; font-size: 12px; font-weight: 400; color: var(--muted); }
  article { padding: var(--inset); }
  ol { padding: 0; list-style: none; margin: 16px 0; }
  li { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 12px; align-items: start; }
  li + li { margin-top: 19px; }
  .index { display: grid; place-items: center; width: 25px; height: 25px; background: var(--blue-wash); color: var(--blue-dark); font-size: 13px; font-weight: 650; border-radius: 50%; }
  .context { font-size: 14px; line-height: 25px; font-weight: 600; }
  .sample { margin: 7px 0; display: flex; background: var(--glass-raised); justify-content: space-between; align-items: center; border-radius: 13px; padding: 4px 7px 4px 14px; border: 1px solid var(--line); }
  .sample strong { user-select: text; font-size: 15px; }
  .sample button { color: var(--blue-dark); flex: none; }
  p, details { font-size: 14px; line-height: 1.7; color: var(--muted); }
  summary { cursor: pointer; color: var(--blue-dark); margin-top: 16px; }
  @media(max-width: 955px) {
    .guide { grid-template-columns: 1fr; gap: 13px; }
    .topics { padding: 6px; grid-template-columns: repeat(3,minmax(0,1fr)); }
    .topics button { justify-content: center; padding: 9px 2px; font-size: 13px; gap: 6px; border-radius: 12px; }
    .topics small { display: none; }
  }
  @media(max-width: 510px) { .topics :global(svg) { display: none; } li { gap: 8px; } }
</style>
