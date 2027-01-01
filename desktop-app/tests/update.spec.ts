import { test, expect } from '@playwright/test';

for (const mode of ['idle', 'cancel', 'discard', 'changed', 'clean', 'auto']) {
  test('update storage and idle checks — ' + mode, async ({ page }) => {
    await page.clock.install();
    await page.addInitScript(mode => {
      const globals = window as unknown as Record<string, unknown>;
      const calls: string[] = [];
      globals.calls = calls;
      let checks = 0;
      let cleaned = false;
      const snapshot = { revision: 1, observedAt: '', runtime: 'ready', codex: 'ready',
        qq: 'ready', configured: true, appId: '', identity: '', sandbox: true,
        hooks: 'missing', startup: false, startupVerified: false, receivedByUser: false };
      globals.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        invoke: async (method: string, args: {request?: {command: string, params: Record<string,string>}}) => {
          if (method === 'app_snapshot') return {snapshot, preferences: { checkUpdates: false, automaticUpdates: mode === 'auto' }};
          const command = args?.request?.command;
          if (!command) return 1;
          calls.push(command);
          const ok = (data: unknown) => ({preview: false, operationId: 'mock', status: 'confirmed', data});
          const verified = {status: 'verified', version: '2.0.0', packageId: 'pkg', bytes: 1048576};
          const blocked = {allowed: false, reason: 'task_active', count: 2, projects: ['Example']};
          if (command === 'get_setup_state') return ok({setup: {step: 8, ready: true}});
          if (command === 'list_notifications') return ok({deliveries: []});
          if (command === 'check_connections') return ok({snapshot});
          if (command === 'check_update') return ok({update: ++checks === 1 ? {...verified, status: 'available', bytes: 0} : {...verified, packageId: 'changed'}});
          if (command === 'download_update') return ok({update: verified});
          if (command === 'get_update_guard') {
            if (mode === 'cancel') await new Promise(resolve => setTimeout(resolve, 8000));
            return ok({guard: globals.idle || mode === 'cancel' ? {allowed: true} : blocked});
          }
          if (command === 'apply_update') {
            calls.push(String(args.request?.params.packageId));
            return ok({update: globals.idle ? {status: 'installing'} : {status: 'waiting', guard: blocked}});
          }
          if (command === 'clean_update_storage') cleaned = true;
          return ok({storage: {retainedBytes: 2097152, reclaimableBytes: cleaned ? 0 : 3145728,
            cleanedBytes: cleaned ? 3145728 : 0, protected: 0}});
        }
      };
    }, mode);
    await page.goto('/#/updates');
    const button = (name: string) => page.getByRole('button', {name, exact: true});
    if (mode !== 'auto') {
      await button('检查更新').click();
      await button('下载更新').click();
    }
    await expect(button('释放下载')).toBeVisible();
    if (mode === 'clean') {
      await button('清理旧文件…').click();
      await button('确认清理').click();
      await expect(page.getByText(/回退副本 2.0 MiB.*可清理 0 B/)).toBeVisible();
      await expect(button('释放下载')).toBeVisible();
      return;
    }
    if (mode !== 'auto') {
      await button('仅本次空闲时安装…').click();
      await button('开始等待').click();
      await expect(button('取消等待')).toBeVisible();
    }
    if (mode === 'cancel') await button('取消等待').click();
    else await expect(page.getByText(/2 个任务正在运行（Example）/)).toBeVisible();
    if (mode === 'discard') await button('释放下载').click();
    if (mode === 'changed') await button('检查更新').click();
    await page.evaluate(() => { (window as unknown as Record<string, unknown>).idle = true; });
    await page.clock.runFor(91000);
    const install = ['idle', 'auto'].includes(mode);
    if (install) await expect(button('正在安装')).toBeDisabled();
    else await expect(button('取消等待')).toHaveCount(0);
    const calls = await page.evaluate(() => (window as unknown as {calls: string[]}).calls);
    expect(calls.filter(x => x === 'apply_update')).toHaveLength(install ? 1 : 0);
    expect(calls.filter(x => x === 'pkg')).toHaveLength(install ? 1 : 0);
    expect(calls.filter(x => x === 'download_update')).toHaveLength(1);
    expect(calls).not.toContain('patch_preferences');
  });
}
