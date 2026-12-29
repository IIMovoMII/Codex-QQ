<script lang="ts">
  import { app } from '../app/state.svelte';
  import { capabilities } from '../app/capabilities';
  import Button from './Button.svelte';
  import Icon from './Icon.svelte';

  let { onconfirm, compact = false }: { onconfirm: (kind: string) => void; compact?: boolean } = $props();
  const canTest = $derived(capabilities(app.snapshot, app.loaded).canTest);
  const received = $derived(!app.receiptUncertain && app.snapshot.receivedByUser);
  const awaiting = $derived(!app.receiptUncertain && app.snapshot.testSubmitted && !received);

  async function confirmReceipt() {
    const ok = await app.run('record_user_confirmation', () => { app.snapshot.receivedByUser = true; }, { received: true });
    if (!ok) {
      app.receiptUncertain = true;
      return;
    }
    app.notify(app.preview ? '已模拟手机确认，未向 QQ 发送消息。' : '已记录你的手机实收确认。');
  }
</script>

<div class="phone-test" class:compact>
  <span class="settings-icon" class:confirmed={received}><Icon name={received ? 'checks' : 'phone'} size={19}/></span>
  <div>
    <strong>{app.receiptUncertain ? '测试结果待核对' : received ? '手机实收已确认' : awaiting ? '请确认手机实收' : '验证手机收信'}</strong>
    <p class="muted small">
      {#if app.receiptUncertain}先查看 QQ 聊天记录，再刷新本机状态。
      {:else if awaiting}{app.preview ? '示例消息已提交，可模拟确认。' : '手机收到“Codex-QQ 连接测试”后再确认。'}
      {:else if received}{app.preview ? '仅模拟本次确认。' : '仅代表你已收到上次测试消息。'}
      {:else if canTest}向配置的通知会话发送一条测试消息。
      {:else}请先检查助手和 QQ 连接。{/if}
    </p>
  </div>
  {#if app.receiptUncertain || (app.page === 'setup' && !canTest && !awaiting && !received)}
    <Button onclick={() => void app.refresh()} loading={app.pending.includes('check_connections')}>刷新状态</Button>
  {:else if awaiting}
    <Button variant="primary" loading={app.pending.includes('record_user_confirmation')} onclick={confirmReceipt}>{app.preview ? '模拟手机收到' : '我已在手机收到'}</Button>
  {:else if !received || !compact}
    <Button icon="send" disabled={!canTest || app.pending.includes('send_test_message')} onclick={() => onconfirm('test-message')}>发送测试消息…</Button>
  {/if}
  {#if awaiting && !compact}
    <button class="text-button" disabled={!canTest || app.pending.length > 0} onclick={() => onconfirm('test-message')}>另发一条测试消息…</button>
  {/if}
</div>

<style>
  .phone-test { display: grid; grid-template-columns: auto 1fr auto; align-items: center; gap: 8px 12px; }
  .confirmed { color: var(--success); background: var(--success-wash); }
  .phone-test .text-button { grid-column: 3; justify-self: end; }
  .compact { font-size: 14px; }
  .compact > div { display: flex; align-items: baseline; flex-wrap: wrap; gap: 3px 12px; }
  @media(max-width: 580px) {
    .phone-test { grid-template-columns: auto minmax(0, 1fr); gap: 6px 10px; }
    .phone-test :global(.button), .phone-test .text-button { grid-column: 2; justify-self: start; }
    .compact p { display: none; }
    .compact { grid-template-columns: 1fr auto; }
    .compact > span { display: none; }
    .compact :global(.button) { grid-column: auto; }
  }
</style>
