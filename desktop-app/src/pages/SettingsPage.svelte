<script lang="ts">
  import { app } from '../app/state.svelte';
  import { execute } from '../bridge/client';
  import type { Preferences } from '../bridge/contracts';
  import Button from '../components/Button.svelte';
  import Icon from '../components/Icon.svelte';
  import PageHeader from '../components/PageHeader.svelte';
  import SectionTabs from '../components/SectionTabs.svelte';
  import Segmented from '../components/Segmented.svelte';
  import Toggle from '../components/Toggle.svelte';
  let { onconfirm, onopen }: { onconfirm: (kind: string) => void; onopen: (page: 'recovery' | 'help', sub?: string) => void } = $props();
  const tab = $derived(app.subroute || 'general');
  let startupBusy = $state(false);
  let startupRepairOpen = $state(false);

  async function setStartup(value: boolean) {
    if (startupBusy) return;
    startupBusy = true;
    try {
      const result = await execute('set_startup', { enabled: value });
      if (result.status !== 'confirmed') { app.notify('自启项修改结果尚未确认，请先重新核对。'); return; }
      if (result.preview) {
        app.snapshot.startup = value;
        app.snapshot.startupEnabled = value;
        app.snapshot.startupConfiguredVerified = value;
        app.snapshot.startupVerified = false;
      } else if (result.data?.snapshot) app.applySnapshot(result.data.snapshot);
      else { app.notify('未读取到新的自启状态，请重新核对。', true); return; }
      app.notify(result.preview ? '预览已更新；没有修改 Windows 自启项。' : '已重新读取自启配置。');
    } catch { app.notify('无法核对 Windows 实际启动项。', true); }
    finally { startupBusy = false; }
  }

  async function refreshStartup() {
    try {
      const result = await execute('get_snapshot');
      if (result.status !== 'confirmed') { app.notify('系统自启状态尚未确认。', true); return; }
      if (result.preview) app.notify('预览不会读取 Windows 自启状态。');
      else if (result.data?.snapshot) {
        app.applySnapshot(result.data.snapshot);
        app.notify('已重新读取 Windows 启动状态。');
      } else app.notify('系统自启状态回执缺少快照。', true);
    } catch { app.notify('无法读取 Windows 登录启动状态。', true); }
  }
</script>

<div class="page">
  <PageHeader title="设置" subtitle="管理启动方式、界面外观、QQ 回复和本机数据" />
  <SectionTabs group="settings"/>

  {#if tab === 'replies'}
    <section class="page-section">
      <div class="section-heading"><h2>任务完成回复</h2><span class="muted small">对新通知生效</span></div>
      <div class="surface settings-list">
        <div class="settings-row"><span class="settings-icon"><Icon name="bell" size={18}/></span>
          <div class="settings-copy"><strong>消息格式</strong><span>智能模式保留可复制的文字，长代码和块级公式转为图片</span></div>
          <Segmented label="消息格式" value={app.preferences.replyFormat} onchange={(v) => app.preference('replyFormat', v as Preferences['replyFormat'])}
            options={[{value:'auto',label:'智能'},{value:'markdown',label:'Markdown'},{value:'image',label:'图片'},{value:'plain',label:'纯文本'}]}/>
        </div>
        {#if app.preferences.replyFormat === 'auto'}
          <div class="settings-row"><span class="settings-icon"><Icon name="layers" size={18}/></span>
            <div class="settings-copy"><strong>超过 5,000 字符</strong><span>仅摘要会省略正文，完整回复可在电脑查看</span></div>
            <Segmented label="长消息处理" value={app.preferences.longReply} onchange={(v) => app.preference('longReply', v as Preferences['longReply'])}
              options={[{value:'image',label:'转图片'},{value:'split',label:'分段'},{value:'summary',label:'仅摘要'}]}/>
          </div>
        {/if}
        {#if ['auto','image'].includes(app.preferences.replyFormat)}
          <div class="settings-row"><span class="settings-icon"><Icon name="monitor" size={18}/></span>
            <div class="settings-copy"><strong>图片主题</strong><span>跟随系统时使用电脑的明暗设置</span></div>
            <Segmented label="图片主题" value={app.preferences.imageTheme} onchange={(v) => app.preference('imageTheme', v as Preferences['imageTheme'])} options={[...tabsTheme]}/>
          </div>
        {/if}
      </div>
      <p class="muted small settings-foot">图片由本机 Edge 离线生成。渲染失败或超过 8 页时，将改用文字分段发送。</p>
    </section>
    <section class="page-section">
      <div class="section-heading"><h2>识别同一轮回复</h2></div>
      <div class="surface settings-list">
        <div class="settings-row"><span class="settings-icon"><Icon name="check" size={18}/></span>
          <div class="settings-copy"><strong>K7PM-F3A · 2/3</strong><span>K7PM 代表对话，F3A 代表本轮任务，2/3 表示第 2 页。引用任意一页即可继续。</span></div>
        </div>
      </div>
    </section>
  {:else if tab === 'appearance'}
    <section class="page-section">
      <div class="section-heading"><h2>主题</h2></div>
      <div class="theme-choices" role="group" aria-label="选择主题">
        {#each tabsTheme as theme}
          {@const selected = app.preferences.theme === theme.value}
          <button class="theme-choice surface" aria-pressed={selected} onclick={() => app.preference('theme', theme.value)}>
            <span class="theme-preview {theme.value}" aria-hidden="true">
              <span class="mini-window">
                <span class="mini-sidebar"><i></i><i></i><i></i></span>
                <span class="mini-content"><i></i><i></i><i></i></span>
              </span>
            </span>
            <span class="theme-caption">
              <Icon name={theme.icon} size={17}/>{theme.label}
              <span class="theme-check">{#if selected}<Icon name="check" size={14} stroke={2.5}/>{/if}</span>
            </span>
          </button>
        {/each}
      </div>
    </section>

    <section class="page-section">
      <div class="section-heading"><h2>材质与动效</h2><span class="muted small">即时预览</span></div>
      <div class="surface settings-list">
        <div class="settings-row"><span class="settings-icon"><Icon name="layers" size={18}/></span><div class="settings-copy"><strong>透明效果</strong><span>为导航与浮层呈现通透的玻璃层次</span></div><Toggle checked={app.preferences.transparency} label="透明效果" onchange={(v) => app.preference('transparency', v)}/></div>
        <div class="settings-row"><span class="settings-icon"><Icon name="sparkles" size={18}/></span><div class="settings-copy"><strong>动态效果</strong><span>使用平滑转场与细腻的交互反馈</span></div><Toggle checked={app.preferences.motion} label="动态效果" onchange={(v) => app.preference('motion', v)}/></div>
        <div class="settings-row quality-row"><span class="settings-icon"><Icon name="monitor" size={18}/></span><div class="settings-copy"><strong>效果质量</strong><span>自动选择适合当前设备的材质复杂度</span></div><Segmented label="效果质量" value={app.preferences.quality} onchange={(v) => app.preference('quality', v as Preferences['quality'])} options={qualityOptions}/></div>
      </div>
      <div class="settings-foot"><Button variant="secondary" icon="reset" onclick={() => app.resetAppearance()}>恢复外观默认值</Button><span class="muted small">系统减少动态效果与高对比度设置优先。</span></div>
    </section>

  {:else if tab === 'general'}
    <section class="page-section">
      <div class="section-heading"><h2>启动与窗口</h2></div>
      <div class="surface settings-list">
        <div class="settings-row"><span class="settings-icon"><Icon name="power" size={18}/></span><div class="settings-copy"><strong>登录 Windows 后启动</strong><span>关闭窗口时助手仍会在托盘运行</span></div><Toggle checked={app.snapshot.startup} label="登录 Windows 后启动" disabled={startupBusy || !app.loaded} onchange={(value) => void setStartup(value)}/></div>
        <div class="settings-row"><span class="settings-icon"><Icon name="laptop" size={18}/></span><div class="settings-copy"><strong>手动启动时显示</strong><span>登录自启仍只驻留托盘</span></div><Segmented label="手动启动行为" value={app.preferences.startupView} onchange={(v) => app.preference('startupView', v as Preferences['startupView'])} options={[{value:'overview',label:'打开概览'},{value:'tray',label:'驻留托盘'}]}/></div>
      </div>
    </section>
    <section class="page-section">
      <div class="section-heading"><h2>Windows 自启核对</h2><Button variant="ghost" icon="refresh" onclick={() => void refreshStartup()}>重新核对</Button></div>
      <div class="surface settings-list">
        <div class="settings-row">
          <span class="settings-icon"><Icon name="file" size={18}/></span>
          <div class="settings-copy"><strong>启动命令</strong><span>检查启动项是否指向当前助手</span></div>
          <span class="muted small">{!app.loaded ? '待核对' : !app.snapshot.startup ? '未配置' : app.snapshot.startupConfiguredVerified ? '已核对' : '待核对'}</span>
        </div>
        <div class="settings-row">
          <span class="settings-icon"><Icon name="shield" size={18}/></span>
          <div class="settings-copy"><strong>Windows 启用状态</strong><span>系统是否允许登录时启动</span></div>
          <span class="muted small">{!app.loaded || app.snapshot.startupEnabled == null ? '待核对' : app.snapshot.startupEnabled ? 'Windows 已启用' : 'Windows 未启用'}</span>
        </div>
        <div class="settings-row">
          <span class="settings-icon"><Icon name="activity" size={18}/></span>
          <div class="settings-copy"><strong>登录后的实际运行</strong><span>正常登录后，检查助手是否自动启动并连接 QQ</span></div>
          <span class="muted small">{!app.loaded ? '待核对' : app.snapshot.startupVerified ? '已验证登录' : app.snapshot.startup ? '待登录验证' : '未启用'}</span>
        </div>
      </div>
      <div class="settings-foot"><Button variant="secondary" onclick={() => startupRepairOpen = true}>修复本应用启动项…</Button><Button variant="ghost" onclick={() => onconfirm('reset-window')}>重置窗口布局</Button></div>
      {#if startupRepairOpen}<div class="inline-warning"><Icon name="info" size={17}/><span>修复前会核验启动项是否属于 Codex-QQ，并与当前可执行文件路径比较。</span><Button variant="secondary" onclick={() => startupRepairOpen = false}>取消</Button><Button variant="primary" onclick={() => { startupRepairOpen = false; onconfirm('repair-startup'); }}>继续核验</Button></div>{/if}
    </section>
    {#if app.update.status === 'available' || app.update.status === 'verified'}
      <div class="page-section note-banner"><Icon name="download" size={18}/><span>有新版本可用</span><Button onclick={() => app.navigate('updates')}>查看更新</Button></div>
    {/if}

  {:else}
    <section class="page-section">
      <div class="section-heading"><h2>本机数据</h2><span class="muted small">{app.preview ? '示例路径' : '当前本机路径'}</span></div>
      <div class="surface path-list">
        {#each [{icon:'package',title:'应用程序',path:app.snapshot.installPath || '%LOCALAPPDATA%\\Programs\\CodexQQ'},{icon:'folder',title:'助手数据',path:app.snapshot.appDataPath || '%LOCALAPPDATA%\\CodexDesktopWeixin'},{icon:'folder',title:'QQ 网关数据',path:app.snapshot.qqDataPath || '%LOCALAPPDATA%\\CodexCC'}] as item}
          <div class="path-row"><span class="settings-icon"><Icon name={item.icon} size={17}/></span><div><strong>{item.title}</strong><p class="mono muted">{item.path}</p></div><Button variant="ghost" icon="copy" aria-label="复制{item.title}路径" onclick={() => void navigator.clipboard.writeText(item.path).then(() => app.notify('路径已复制')).catch(() => app.notify('无法复制路径', true))}></Button><Button variant="ghost" icon="folder" aria-label="打开{item.title}文件夹" onclick={() => void app.run('open_known_folder', undefined, { folder: item.title === '应用程序' ? 'install' : item.title === '助手数据' ? 'app' : 'qq' })}></Button></div>
        {/each}
      </div>
    </section>
    <section class="page-section surface settings-list">
      <div class="settings-row">
        <span class="settings-icon"><Icon name="package" size={18}/></span>
        <div class="settings-copy"><strong>安装迁移与恢复</strong><span>核对安装路径、网关和旧版配置</span></div>
        <Button onclick={() => onopen('recovery')}>查看迁移</Button>
      </div>
    </section>
    <section class="page-section">
      <div class="section-heading"><h2>保留与隐私</h2></div>
      <div class="surface settings-list">
        <div class="settings-row"><span class="settings-icon"><Icon name="bell" size={17}/></span><div class="settings-copy"><strong>通知记录</strong><span>按助手现行保留策略维护；不在设置页重试或清空</span></div><span class="muted small">自动管理</span></div>
        <div class="settings-row"><span class="settings-icon"><Icon name="lock" size={17}/></span><div class="settings-copy"><strong>诊断内容</strong><span>导出前预览并脱敏；不会自动上传</span></div><Button variant="secondary" onclick={() => onopen('help', 'diagnostics')}>查看诊断</Button></div>
      </div>
    </section>
  {/if}
</div>

<script lang="ts" module>
  const tabsTheme = [
    { value: 'light', label: '浅色', icon: 'sun' },
    { value: 'dark', label: '深色', icon: 'moon' },
    { value: 'system', label: '跟随系统', icon: 'laptop' },
  ] as const;
  const qualityOptions = [{ value: 'auto', label: '自动' }, { value: 'fine', label: '精致' }, { value: 'light', label: '轻盈' }];
</script>

<style>
  .theme-choices { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; }
  .theme-choice { display: grid; gap: 11px; padding: 8px; border-radius: 19px; transition: background 160ms, box-shadow 160ms; }
  .theme-choice:hover { background: var(--surface-strong); }
  .theme-choice[aria-pressed="true"] { border-color: var(--blue); box-shadow: 0 0 0 2px var(--blue), 0 5px 17px var(--blue-wash); }
  .theme-preview { position: relative; display: grid; place-items: center; height: clamp(96px, 9vw, 132px); overflow: hidden; border-radius: 13px; background: linear-gradient(130deg, #9fcfff, #e8f4ff 45%, #d0c2ff); }
  .theme-preview.dark { background: linear-gradient(130deg, #23488b, #273958 45%, #48367d); }
  .theme-preview.system { background: linear-gradient(105deg, #add7ff, #e5efff 49.9%, #273958 50%, #48367d); }
  .mini-window { display: grid; grid-template-columns: 28% 1fr; width: 74%; height: 74%; border: 1px solid rgb(255 255 255 / 50%); border-radius: 10px; background: rgb(255 255 255 / 68%); box-shadow: 0 6px 12px rgb(6 23 62 / 17%); }
  .dark .mini-window { background: rgb(21 25 36 / 77%); border-color: rgb(255 255 255 / 22%); }
  .system .mini-window { background: linear-gradient(105deg, rgb(255 255 255 / 70%) 49.9%, rgb(21 25 36 / 77%) 50%); }
  .mini-sidebar, .mini-content { display: grid; grid-template-rows: 18% 18% 18%; gap: 12%; padding: 10px 14%; }
  .mini-sidebar { border-right: 1px solid rgb(120 151 208 / 20%); }
  .mini-content { padding-inline: 10%; grid-template-rows: 13% 38% 24%; }
  i { border-radius: 4px; background: rgb(133 157 202 / 20%); }
  .mini-content i:first-child { width: 43%; background: rgb(122 143 190 / 40%); }
  .mini-sidebar i:first-child { background: #187efa; }
  .mini-content i:nth-child(2) { background: linear-gradient(120deg, rgb(87 181 253 / 35%), rgb(82 211 195 / 33%)); }
  .theme-caption { display: flex; gap: 8px; align-items: center; padding: 0 6px 5px; font-size: 14px; font-weight: 600; }
  .theme-check { display: grid; place-items: center; margin-left: auto; height: 20px; width: 20px; border: 1px solid var(--line-strong); border-radius: 50%; }
  [aria-pressed="true"] .theme-check { border-color: transparent; background: var(--blue-fill); color: white; }
  .settings-foot, .inline-warning { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; margin-top: 15px; }
  .path-list { padding: 3px var(--inset); }
  .path-row { display: grid; grid-template-columns: auto minmax(0, 1fr) auto auto; align-items: center; gap: 10px; min-height: 70px; padding: 11px 0; }
  .path-row + .path-row { border-top: 1px solid var(--line); }
  .path-row p { margin-top: 2px; font-size: 13px; }
  .inline-warning { padding: 13px 16px; border-radius: 16px; background: var(--warning-wash); font-size: 13px; }
  .inline-warning span { flex: 1; min-width: 200px; }
  @media (max-width: 640px) {
    .theme-choices { gap: 9px; }
    .theme-choice { position: relative; border-radius: 14px; padding: 5px; gap: 6px; }
    .theme-preview { height: 70px; border-radius: 10px; }
    .mini-window { width: 84%; }
    .theme-caption { justify-content: center; font-size: 12px; gap: 4px; padding: 0 0 3px; }
    .theme-caption > :global(svg) { width: 14px; }
    .theme-check { position: absolute; top: 8px; right: 8px; }
    [aria-pressed="false"] .theme-check { display: none; }
    .settings-foot { gap: 7px; }
    .settings-foot > span { flex-basis: 100%; }
    .path-row { gap: 4px; }
    .path-row p { font-size: 12px; }
    .settings-row > .muted { max-width: 105px; text-align: right; }
  }
</style>
