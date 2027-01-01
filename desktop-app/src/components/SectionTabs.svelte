<script lang="ts">
  import { app } from '../app/state.svelte';
  import Segmented from './Segmented.svelte';

  let { group }: { group: 'settings' | 'connections' } = $props();
  const connectionTabs = [{ value: 'qq', label: 'QQ 机器人' }, { value: 'codex', label: 'Codex 连接' }];
  const settingsTabs = [
    { value: 'general', label: '通用' }, { value: 'appearance', label: '外观' },
    { value: 'replies', label: '消息' }, { value: 'data', label: '数据与隐私' }, { value: 'updates', label: '更新' },
  ];
  function switchTab(value: string) {
    if (group === 'connections') app.navigate(value === 'codex' ? 'codex' : 'qq');
    else if (value === 'updates') app.navigate('updates');
    else app.navigate('settings', value);
  }
</script>

{#if group === 'connections'}
  <Segmented label="连接分类" value={app.page} onchange={switchTab} options={connectionTabs}/>
{:else}
  <Segmented label="设置分类" value={app.page === 'updates' ? 'updates' : app.subroute || 'general'} onchange={switchTab} options={settingsTabs}/>
{/if}
