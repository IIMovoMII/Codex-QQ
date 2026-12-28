<script lang="ts">
  import { app } from '../app/state.svelte';
  import { deliveryLabels, deliveryTones, type Delivery } from '../bridge/contracts';
  import { eventIcon, guidance, toneFor } from './delivery';
  import Button from './Button.svelte';
  import Icon from './Icon.svelte';
  import Overlay from './Overlay.svelte';
  import Pill from './Pill.svelte';

  let { record, onclose }: { record: Delivery; onclose: () => void } = $props();
  let copyMessage = $state('');
  async function copySummary() {
    const text = `事件：${record.title}\n时间：${record.time}\n目标：${record.target}\n状态：${deliveryLabels[record.state]}`;
    try {
      await navigator.clipboard.writeText(text);
      copyMessage = '已复制脱敏摘要';
    } catch {
      copyMessage = '无法自动复制，请手动选取摘要。' + text.replace(/\n/g, ' · ');
    }
  }
</script>

<Overlay drawer title="通知详情" {onclose}>
  <div class="detail-summary">
    <div class="detail-summary-head"><div class="detail-event-icon {toneFor(record)}"><Icon name={eventIcon(record.event)} size={25}/></div><div><h2>{record.title}</h2><p class="muted" style="margin-top:3px">{record.time}</p><div class="row" style="margin-top:8px"><Icon name="user" size={16}/><span class="muted small">{record.target}</span></div></div></div>
    <Pill tone={deliveryTones[record.state]}>{deliveryLabels[record.state]}</Pill>
  </div>
  <div class="timeline" aria-label="投递阶段">
    {#each record.timeline || [] as phase}<div class="timeline-row"><span class="timeline-marker"><Icon name={phase.icon} size={14}/></span><span class="timeline-time">{phase.time}</span><span class="timeline-label">{phase.label}</span></div>{/each}
    {#if !record.timeline?.length}<p class="muted">没有可核实的阶段记录。</p>{/if}
  </div>
  <div class="detail-note"><Icon name="info" size={17}/><span>{guidance(record)}</span></div>
  {#if record.state === 'sent'}
    <Button variant="ghost" icon="message" onclick={() => {
      const target = record.event === 'attention' ? 'questions' : 'reply';
      onclose();
      app.navigate('commands', target);
    }}>{record.event === 'attention' ? '如何查看待办' : '如何引用这条提醒'}</Button>
  {/if}
  <p class="muted small" aria-live="polite">{copyMessage}</p>
  {#snippet footer()}
    <Button icon="copy" onclick={() => void copySummary()}>复制脱敏摘要</Button>
    <Button variant="primary" icon="activity" onclick={() => { onclose(); app.navigate('help', 'diagnostics'); }}>查看相关诊断</Button>
  {/snippet}
</Overlay>

<style>
  .detail-summary { display: grid; gap: 10px; padding: 18px; border: 1px solid var(--rim); border-radius: 18px; background: var(--surface); }
  .detail-summary-head { display: grid; grid-template-columns: 42px minmax(0, 1fr); gap: 12px; }
  .detail-summary :global(.pill) { margin-left: 54px; }
  .detail-event-icon { display: grid; width: 42px; height: 42px; place-items: center; border-radius: 14px; background: color-mix(in srgb, currentColor 11%, transparent); }
  .timeline { margin: 18px 2px; }
  .timeline-row { position: relative; display: grid; grid-template-columns: 28px max-content minmax(0, 1fr); align-items: center; gap: 10px; min-height: 56px; }
  .timeline-row::before { position: absolute; top: 0; bottom: 0; left: 13px; width: 1px; background: var(--line-strong); content: ""; }
  .timeline-row:first-child::before { top: 50%; }
  .timeline-row:last-child::before { bottom: 50%; }
  .timeline-marker { position: relative; display: grid; width: 28px; height: 28px; place-items: center; border: 1px solid var(--line); border-radius: 50%; background: var(--solid); color: var(--blue-dark); }
  .timeline-time { color: var(--muted); font-size: 12px; font-variant-numeric: tabular-nums; white-space: nowrap; }
  .timeline-label { font-size: 14px; }
  .detail-note { display: flex; gap: 9px; padding: 16px 3px; border-top: 1px solid var(--line); color: var(--muted); font-size: 13px; }
  @media (max-width: 400px) { .timeline-row { gap: 7px; } .timeline-label { font-size: 13px; } }
</style>
