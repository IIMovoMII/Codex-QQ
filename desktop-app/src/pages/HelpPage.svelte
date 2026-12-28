<script lang="ts">
  import { onMount } from 'svelte';
  import { observedTime } from '../app/time';
  import { capabilities } from '../app/capabilities';
  import { app } from '../app/state.svelte';
  import { helpArticles } from '../preview/fixtures';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import Pill from '../components/Pill.svelte';
  import Segmented from '../components/Segmented.svelte';
  import QuoteGuide from '../components/QuoteGuide.svelte';
  let { onopen, onconfirm }: { onopen: (page: 'settings' | 'qq' | 'codex', sub?: string) => void; onconfirm: (kind: string) => void } = $props();
  const tab = $derived(app.subroute || 'guide');
  let articleId = $state(helpArticles[0].id);
  let search = $state('');
  let checkedAt = $state('');
  const link = $derived(capabilities(app.snapshot, app.loaded));
  let checking = $state(false);
  let level = $state('all');
  let component = $state('all');
  const visibleArticles = $derived(helpArticles.filter(article => `${article.title} ${article.summary} ${article.paragraphs.join(' ')}`.toLowerCase().includes(search.trim().toLowerCase())));
  const activeArticle = $derived(visibleArticles.find(article => article.id === articleId) ?? visibleArticles[0]);
  const diagnosticRows = $derived([
    { title: '助手运行', detail: '检查任务监听和常驻进程', tone: app.snapshot.runtime === 'ready' ? 'success' : 'warning',
      state: app.snapshot.runtime === 'ready' ? '运行中' : app.snapshot.runtime === 'stopped' ? '已停止' : '待核对', open: () => app.navigate('overview') },
    { title: 'QQ 机器人', detail: '连接、授权身份与测试消息', tone: link.qq.tone, state: link.qq.label, open: () => onopen('qq') },
    { title: '提醒发送', detail: '本机发送接口和 QQ 连接', tone: link.push.tone, state: link.push.label, open: () => app.navigate('notifications', 'review') },
    { title: 'Codex 连接', detail: '引用回复和运行中排队', tone: link.codex.tone, state: link.codex.label, open: () => onopen('codex') },
    ...(app.snapshot.hooks === 'unknown' ? [] : [{ title: '提醒钩子', detail: '补充完成和待办事件', tone: link.hooks ? 'warning' : 'success',
      state: link.hooks === 'trust' ? '需在 Codex 信任' : link.hooks === 'install' ? '未安装或未启用' : '已安装并启用', open: () => onopen('codex') }]),
    { title: 'Windows 自启', detail: '登录启动和系统设置', tone: app.snapshot.startupVerified ? 'success' : 'neutral',
      state: !app.loaded ? '待核对' : app.snapshot.startupVerified ? '已验证登录' : !app.snapshot.startup ? '未开启'
        : app.snapshot.startupConfiguredVerified && app.snapshot.startupEnabled ? '待登录验证' : '待核对', open: () => onopen('settings','general') },
  ]);
  const visibleLogs = $derived((app.preview ? [
    { time: '10:43:02', level: 'INFO', component: 'assistant', text: '状态快照更新完成（示例数据）' },
    { time: '10:42:20', level: 'WARN', component: 'delivery', text: '通知提交结果未确认；未自动重发' },
    { time: '10:42:05', level: 'INFO', component: 'delivery', text: '通知投递阶段已记录（示例数据）' },
    { time: '10:41:48', level: 'INFO', component: 'qq', text: '连接检查完成（未发送 QQ 消息）' },
    { time: '10:40:11', level: 'INFO', component: 'codex', text: '本地能力状态已刷新（示例数据）' },
  ] : app.logs).filter(row => (level === 'all' || row.level.toLowerCase() === level) && (component === 'all' || row.component === component)));
  async function runChecks() {
    if (checking) return;
    checking = true;
    checkedAt = '';
    try {
      const ok = await app.run('run_checks', () => { app.checks = { codexHome: true }; });
      if (!ok) {
        app.notify('本机检查未完成，请重新核对连接。', true);
        return;
      }
      checkedAt = app.snapshot.observedAt;
      app.notify(app.preview ? '仅刷新示例数据，未检查本机。' : '本机检查完成');
    } finally { checking = false; }
  }
  async function copySummary() {
    const text = app.preview ? 'Codex QQ 助手 · 设计预览' : JSON.stringify({ observedAt: app.snapshot.observedAt, runtime: app.snapshot.runtime, codex: app.snapshot.codex, qq: app.snapshot.qq, checks: app.checks }, null, 2);
    try { await navigator.clipboard.writeText(text); app.notify('已复制脱敏诊断摘要'); }
    catch { app.notify('无法写入剪贴板，请稍后重试。', true); }
  }
  onMount(() => {
    if (helpArticles.some(article => article.id === app.helpSection)) articleId = app.helpSection;
    app.helpSection = '';
  });
  $effect(() => {
    if (tab === 'logs' && !app.preview) void app.refreshLogs();
  });
  function iconFor(name: string) { return name === 'sparkles' ? 'sparkles' : name === 'link' ? 'link' : name === 'list' ? 'list' : name === 'circle-help' ? 'help' : name === 'users' ? 'users' : 'refresh'; }
</script>

<div class="page">
  <PageHeader title="帮助与诊断" subtitle="查找使用说明、检查本机连接或导出脱敏日志">
    {#if tab === 'diagnostics'}<Button variant="primary" icon="activity" loading={checking} onclick={() => void runChecks()}>{checking ? '正在检查' : '运行检查'}</Button>
    {:else if tab === 'logs'}<Button variant="primary" icon="file" onclick={() => onconfirm('export')}>{app.preview ? '预览诊断包' : '保存诊断包…'}</Button>{/if}
  </PageHeader>
  <Segmented label="帮助内容" value={tab} onchange={value => app.navigate('help', value)} options={[{value:'diagnostics',label:'连接诊断'},{value:'logs',label:'日志与导出'},{value:'guide',label:'使用帮助'}]}/>

  {#if app.error}<div class="error-banner" role="alert"><Icon name="error" size={18}/>{app.error}</div>{/if}
  {#if tab === 'guide'}
    <div class="help-search"><label class="visually-hidden" for="help-search">搜索帮助内容</label><div class="search-field"><Icon name="search" size={17}/><input id="help-search" type="search" bind:value={search} placeholder="搜索使用说明" /></div></div>
    {#if !activeArticle}<section class="surface"><div class="empty-state"><h3>没有找到相关说明</h3><p>试试“引用”“绑定”或“更新”。</p></div></section>
    {:else}
      <div class="help-layout">
        <nav class="help-nav surface" aria-label="帮助目录">
          {#each visibleArticles as article}<button class:active={article.id === activeArticle.id} aria-current={article.id === activeArticle.id ? 'page' : undefined} onclick={() => articleId = article.id}><Icon name={iconFor(article.icon)} size={17}/>{article.title}</button>{/each}
        </nav>
        <article class="surface panel help-article">
          <div class="row">
            <span class="settings-icon"><Icon name={iconFor(activeArticle.icon)} size={19}/></span>
            <h2>{activeArticle.title}</h2>
          </div>
          <p class="article-summary">{activeArticle.summary}</p>
          {#each activeArticle.paragraphs as paragraph}<p>{paragraph}</p>{/each}
          {#if activeArticle.id === 'reference' || activeArticle.id === 'start'}<QuoteGuide/>{/if}
          {#if activeArticle.id === 'startup'}<Button onclick={() => onopen('settings', 'general')}>打开通用设置</Button>
          {:else if activeArticle.id === 'groups'}<Button onclick={() => onopen('qq')}>打开 QQ 机器人</Button>
          {:else}<Button icon="message" onclick={() => app.navigate('commands', activeArticle.id === 'start' ? 'find' : activeArticle.id === 'reference' ? 'reply' : activeArticle.id)}>查看 QQ 操作示例</Button>{/if}
        </article>
      </div>
    {/if}
  {:else if tab === 'diagnostics'}
    <section class="diagnostic-overview surface">
      <div class="row">
        <span class="settings-icon"><Icon name="activity" size={18}/></span>
        <div><strong>{checkedAt ? '上次检查 · ' + observedTime(checkedAt, true) : '连接与运行状态'}</strong>
          <p class="muted small">{checkedAt ? app.checks.codexHome ? '已找到 Codex 目录' : '未找到 Codex 目录，请在电脑上检查安装。' : '点击下方项目查看详情。运行检查不会发送 QQ 消息。'}</p>
        </div>
        <span class="spacer"></span><Pill tone={app.preview ? 'warning' : 'info'}>{app.preview ? '示例数据' : '本机'}</Pill>
      </div>
    </section>
    <div class="surface diagnostic-list">
      {#each diagnosticRows as row}
        <button class="diagnostic-row" onclick={row.open}>
          <span class="status-dot {row.tone}"></span>
          <span><strong>{row.title}</strong><span class="muted small">{row.detail}</span></span>
          <span class="small diagnostic-state">{row.state}</span><Icon name="right" size={16} class="muted"/>
        </button>
      {/each}
    </div>
    <div class="settings-foot">
      <Button icon="copy" onclick={() => void copySummary()}>复制脱敏摘要</Button>
      <Button variant="ghost" icon="file" onclick={() => app.navigate('help','logs')}>查看日志</Button>
    </div>
  {:else}
    <div class="log-filters filter-row">
      <label class="visually-hidden" for="log-component">日志组件</label><select id="log-component" bind:value={component}><option value="all">全部组件</option><option value="assistant">助手</option><option value="delivery">通知</option><option value="qq">QQ</option><option value="codex">Codex</option></select>
      <label class="visually-hidden" for="log-level">日志级别</label><select id="log-level" bind:value={level}><option value="all">全部级别</option><option value="info">INFO</option><option value="warn">WARN</option><option value="error">ERROR</option></select>
      <span class="muted small">最近记录 · 最多显示 100 条</span><span class="spacer"></span><Button variant="secondary" icon="folder" onclick={() => void app.run('open_known_folder', undefined, { folder: 'logs' })}>打开日志文件夹</Button>
    </div>
    <div class="surface log-list">
      {#each visibleLogs as row}<div class="log-row"><span class="mono muted log-time">{row.time}</span><Pill tone={row.level === 'WARN' ? 'warning' : row.level === 'ERROR' ? 'danger' : 'neutral'}>{row.level}</Pill><span class="log-component">{row.component}</span><span class="log-text">{row.text}</span></div>{/each}
      {#if !app.logsLoaded}<div class="empty-state"><h3>日志读取尚未确认</h3><p>重新打开此页核对，或打开日志文件夹查看本机记录。</p></div>
      {:else if visibleLogs.length === 0}<div class="empty-state"><h3>没有匹配的日志</h3><p>调整筛选条件查看其他记录。</p></div>{/if}
    </div>
    <div class="note-banner log-disclaimer"><Icon name="lock" size={17}/><span>仅显示已分类的助手运行记录，不含 QQ 正文、凭据或对话历史。</span></div>
  {/if}
</div>

<style>
  .help-search { width: min(100%, 490px); margin: 18px 0; }
  .help-layout { display: grid; grid-template-columns: minmax(186px, .35fr) minmax(0, 1fr); gap: 16px; align-items: start; }
  .help-nav { display: grid; padding: 8px; gap: 3px; }
  .help-nav button { display: flex; align-items: center; gap: 10px; min-height: 43px; padding: 0 12px; border: 0; border-radius: 14px; background: transparent; color: var(--ink-soft); text-align: left; font-size: 14px; }
  .help-nav button:hover { background: var(--glass-raised); }
  .help-nav button.active { background: var(--blue-wash); color: var(--blue-dark); font-weight: 620; }
  .help-article p { margin-top: 10px; color: var(--ink-soft); font-size: 14px; line-height: 1.8; }
  .help-article .article-summary { color: var(--muted); margin-bottom: 12px; padding-bottom: 14px; border-bottom: 1px solid var(--line); }
  .help-article > :global(.button) { margin-top: 18px; }
  .diagnostic-overview { padding: 16px var(--inset); margin-top: 18px; }
  .diagnostic-row { width: 100%; text-align: left; background: transparent; border: 0; }
  .diagnostic-row:hover { background: var(--blue-wash); }
  .diagnostic-row strong { display: block; }
  .diagnostic-list { padding: 4px var(--inset); margin-top: 14px; }
  .diagnostic-row { display: grid; grid-template-columns: 11px minmax(0, 1fr) auto auto; align-items: center; gap: 13px; min-height: 62px; padding: 9px 0; }
  .diagnostic-row + .diagnostic-row, .log-row + .log-row { border-top: 1px solid var(--line); }
  .diagnostic-state { color: var(--ink-soft); text-align: right; }
  .settings-foot { display: flex; gap: 10px; margin-top: 14px; flex-wrap: wrap; }
  .spacer { flex: 1; }
  .log-list { padding: 3px var(--inset); }
  .log-row { display: grid; grid-template-columns: minmax(76px, auto) 68px 85px minmax(0, 1fr); align-items: center; gap: 10px; min-height: 52px; padding: 10px 0; font-size: 14px; }
  .log-time { font-size: 13px; font-variant-numeric: tabular-nums; }
  .log-component { color: var(--muted); }
  .log-text { color: var(--ink-soft); }
  .log-disclaimer { margin-top: 15px; align-items: center; }
  .log-disclaimer span { flex: 1; }
  @media (max-width: 950px) {
    .help-layout { grid-template-columns: minmax(0, 1fr); gap: 12px; }
    .help-nav { grid-template-columns: repeat(3, minmax(0, 1fr)); }
    .help-nav button { justify-content: center; }
  }
  @media (max-width: 640px) {
    .help-search { margin: 12px 0; }
    .help-nav { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .help-nav button { font-size: 13px; min-height: 37px; padding: 0 4px; gap: 6px; }
    .diagnostic-row { gap: 8px; }
    .diagnostic-state { max-width: 98px; }
    .diagnostic-overview .row { flex-wrap: wrap; }
    .log-filters select { flex: 1; }
    .log-filters > span { width: 100%; }
    .log-filters .spacer { display: none; }
    .log-row { grid-template-columns: 1fr auto auto; gap: 7px; font-size: 13px; }
    .log-text { grid-column: 1 / -1; }
    .log-disclaimer { flex-wrap: wrap; }
    .log-disclaimer span { flex-basis: 80%; }
  }
</style>
