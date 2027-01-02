<script lang="ts">
  import { app } from '../app/state.svelte';
  import { deliveryLabels, deliveryTones } from '../bridge/contracts';
  import Button from '../components/Button.svelte';
  import EmptyState from '../components/EmptyState.svelte';
  import Icon from '../components/Icon.svelte';
  import DeliveryDetail from '../components/DeliveryDetail.svelte';
  import { notificationPage } from '../app/notifications.svelte';
  import { eventIcon, toneFor } from '../components/delivery';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import Segmented from '../components/Segmented.svelte';
  let selectedId = $state('');
  const category = $derived(['review', 'pending', 'sent', 'terminated', 'unknown', 'failed'].includes(app.subroute) ? app.subroute : 'all');
  let timeframe = $state('7');
  let eventFilter = $state('all');
  const pageSize = 8;
  // A browser back/forward navigation can also change the category.
  let offset = $derived.by(() => { category; return 0; });
  const history = notificationPage(() => ({
    days: timeframe === 'all' ? 0 : Number(timeframe), event: eventFilter, category, offset, limit: pageSize,
  }));
  $effect(() => {
    if (offset && !history.loading && !history.failed && offset >= history.total) offset = 0;
  });
  const selected = $derived(history.rows.find(item => item.id === selectedId));
  const counts = $derived(history.counts);
  const group = $derived(['failed','unknown'].includes(category) ? 'review' : category);
  const categories = $derived([
    { value: 'all', label: '全部', count: counts?.all },
    { value: 'review', label: '待核对', count: counts?.review },
    { value: 'pending', label: '待投递', count: counts?.pending },
    { value: 'sent', label: '已送出', count: counts?.sent },
    { value: 'terminated', label: '已终止', count: counts?.terminated },
  ]);

  function choose(value: string) {
    offset = 0;
    app.navigate('notifications', value === 'all' ? '' : value);
  }
  function reset() { timeframe = '7'; eventFilter = 'all'; choose('all'); }
</script>

<div class="page">
  <PageHeader title="通知记录" subtitle="查看 Codex 事件发往 QQ 后的投递结果">
    <Button icon="refresh" onclick={history.refresh} loading={history.loading}>刷新记录</Button>
  </PageHeader>
  <div class="buckets">
    <Segmented label="通知筛选" value={group} onchange={choose} options={categories}/>
  </div>
  <div class="filter-row">
    <label class="visually-hidden" for="time-filter">时间范围</label>
    <select id="time-filter" bind:value={timeframe} onchange={() => offset = 0}><option value="7">最近 7 天</option><option value="1">最近 24 小时</option><option value="all">全部时间</option></select>
    <label class="visually-hidden" for="event-filter">事件类型</label>
    <select id="event-filter" bind:value={eventFilter} onchange={() => offset = 0}><option value="all">全部事件</option><option value="complete">任务完成</option><option value="attention">需要处理</option><option value="error">任务出错</option></select>
    {#if group === 'review'}
      <label class="visually-hidden" for="delivery-filter">待核对类型</label>
      <select id="delivery-filter" value={category} onchange={e => choose(e.currentTarget.value)}>
        <option value="review">全部待核对</option><option value="unknown">结果未确认</option><option value="failed">发送失败</option>
      </select>
    {/if}
    {#if category !== 'all' || timeframe !== '7' || eventFilter !== 'all'}<Button variant="ghost" onclick={reset}>清除筛选</Button>{/if}
    <span class="spacer"></span>
    <span class="muted small" role="status">{history.reading ? '正在读取通知记录…' : '已送出表示平台已确认发送'}</span>
  </div>
  {#if group === 'review'}
    <div class="note-banner review"><Icon name="info" size={17}/>先按时间核对 QQ 聊天，再查看投递详情和连接诊断。结果未确认时请勿重复发送。</div>
  {/if}
  {#if history.failed}
    <section class="surface"><EmptyState icon="bell" title="通知状态待读取" description="无法核对投递记录。请刷新记录或检查本机服务。">
      <Button onclick={() => app.navigate('help','diagnostics')}>查看诊断</Button>
    </EmptyState></section>
  {:else if history.reading && !history.rows.length}
    <section class="surface"><EmptyState icon="bell" title="正在查找匹配的通知…" description="读取完成后将显示筛选结果。"/></section>
  {:else if !history.rows.length}
    <section class="surface"><EmptyState icon="inbox" title={history.empty ? '还没有通知' : '没有匹配的通知'} description={history.empty ? '收到任务事件后，投递记录会显示在这里。' : '请调整时间范围或事件类型，查看其他记录。'} /></section>
  {:else}
    <div class="table-wrap surface">
      <table class="delivery-table"><thead><tr><th scope="col">时间</th><th scope="col">Codex 事件</th><th scope="col">接收会话</th><th scope="col">QQ 投递</th><th scope="col"><span class="visually-hidden">查看详情</span></th></tr></thead>
        <tbody>
          {#each history.rows as item (item.id)}
            <tr class:selected={selectedId === item.id} tabindex="0" aria-label="{item.time}，{item.title}，{deliveryLabels[item.state]}" onclick={() => selectedId = item.id} onkeydown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); selectedId = item.id; } }}>
              <td class="time-cell">{item.time}</td><td><span class="event-cell"><Icon name={eventIcon(item.event)} size={18} class={toneFor(item)}/>{item.title}</span></td><td class="row-target">{item.target}</td><td><Pill tone={deliveryTones[item.state]}>{deliveryLabels[item.state]}</Pill></td><td><Icon name="right" size={17}/></td>
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {/if}
  {#if !history.reading && !history.failed && (history.total || offset)}
    <div class="list-footer">
      <span>{history.rows.length ? (offset + 1) + '–' + (offset + history.rows.length) + ' / ' : '共 '}{history.total} 条</span>
      <div class="row">
        {#if offset}<Button onclick={() => offset = Math.max(0, offset - pageSize)}>上一页</Button>{/if}
        {#if offset + pageSize < history.total}<Button onclick={() => offset += pageSize}>下一页</Button>{/if}
      </div>
    </div>
  {/if}
  {#if selected}<DeliveryDetail record={selected} onclose={() => selectedId = ''}/>{/if}
</div>

<style>
  .spacer { flex: 1; }
  .review { margin-bottom: 14px; }
  .buckets :global(.segmented) { width: 100%; }
  .buckets :global(button) { flex: 1; }
  @media(max-width: 700px) {
    .buckets :global(.segmented) { display: grid; grid-template-columns: repeat(5, minmax(0,1fr)); }
    .buckets :global(.segmented > button) { flex-direction: column-reverse; padding-inline: 0; font-size: 12px; gap: 1px; }
  }
  .list-footer { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 15px; padding: 14px 4px; color: var(--muted); font-size: 13px; }
  .table-wrap { overflow: hidden; }
  .delivery-table { width: 100%; border-collapse: collapse; text-align: left; }
  th, td { height: 60px; padding: 9px var(--inset); border-bottom: 1px solid var(--line); }
  th { height: 44px; color: var(--muted); font-size: 13px; font-weight: 600; background: var(--glass); }
  tr:last-child td { border-bottom: 0; }
  tbody tr { cursor: pointer; transition: background 140ms; }
  tbody tr:hover, tr.selected { background: var(--blue-wash); }
  tr:focus-visible { outline: 3px solid var(--blue); outline-offset: -3px; }
  td:last-child { width: 40px; padding-left: 0; text-align: right; color: var(--faint); }
  .time-cell { color: var(--muted); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .event-cell { display: flex; align-items: center; gap: 9px; white-space: nowrap; font-weight: 580; }
  .row-target { color: var(--ink-soft); }
  @media (max-width: 940px) {
    .filter-row > .muted { width: 100%; }
    th, td { padding-inline: 12px; }
  }
  @media (max-width: 640px) {
    .list-footer { font-size: 12px; }
    .filter-row { gap: 7px; margin: 12px 0; }
    .filter-row select { flex: 1 1 28%; padding: 5px; font-size: 12px; }
    .delivery-table, tbody { display: block; }
    thead { position: absolute; clip-path: inset(50%); width: 1px; height: 1px; overflow: hidden; }
    tbody tr { display: grid; grid-template-columns: 1fr auto 15px; gap: 3px 7px; padding: 12px var(--inset); align-items: center; }
    tbody tr + tr { border-top: 1px solid var(--line); }
    td, td:last-child { width: auto; height: auto; padding: 0; border: 0; }
    td:nth-child(2) { grid-area: 1 / 1; }
    .time-cell { grid-area: 2 / 1; margin-left: 27px; font-size: 12px; }
    .row-target { grid-area: 2 / 2; text-align: right; font-size: 12px; }
    td:nth-child(4) { grid-area: 1 / 2; justify-self: end; }
    td:last-child { grid-area: 1 / 3 / 3; }
  }
</style>
