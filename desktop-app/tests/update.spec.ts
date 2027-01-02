import { test, expect } from '@playwright/test';

for (const mode of ['idle', 'cancel', 'discard', 'changed', 'clean', 'auto', 'save', 'failed-save', 'failed-disable', 'invalid',
  'slow-guard', 'disable-in-flight', 'stale-refresh', 'mismatched-save', 'missing-download', 'changed-download', 'missing-install', 'late-delivery', 'bad-wait', 'runtime-busy', 'unknown-wait', 'previous-install', 'previous-operation']) {
  test('update storage and idle checks — ' + mode, async ({ page }) => {
    await page.clock.install();
    await page.addInitScript(mode => {
      const globals = window as unknown as Record<string, unknown>;
      const calls: string[] = [];
      globals.calls = calls;
      let checks = 0;
      let cleaned = false;
      const initiallyEnabled = ['auto', 'failed-disable', 'slow-guard', 'disable-in-flight', 'stale-refresh', 'unknown-wait'].includes(mode);
      const prefs = {checkUpdates: false, automaticUpdates: mode === 'invalid' ? 'false' : initiallyEnabled, revision: 0};
      if (['slow-guard', 'disable-in-flight', 'missing-install', 'unknown-wait'].includes(mode)) globals.idle = true;
      const snapshot = { revision: 1, observedAt: '', runtime: 'ready', codex: 'ready',
        qq: 'ready', configured: true, appId: '', identity: '', sandbox: true,
        hooks: 'missing', startup: false, startupVerified: false, receivedByUser: false };
      globals.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        invoke: async (method: string, args: {request?: {command: string, params: Record<string,string>}}) => {
          if (method === 'app_snapshot') return {snapshot, preferences: {...prefs}};
          const command = args?.request?.command;
          if (!command) return 1;
          calls.push(command);
          const ok = (data: unknown) => ({preview: false, operationId: 'mock', status: 'confirmed', data});
          const verified = {status: 'verified', version: '2.0.0', packageId: 'pkg', bytes: 1048576};
          const blocked = {allowed: false, reason: 'task_active', count: 2, projects: ['Example']};
          if (command === 'patch_preferences') {
            if (mode === 'stale-refresh' || mode === 'disable-in-flight') {
              prefs.automaticUpdates = false;
              prefs.revision++;
              return ok({preferences: {...prefs}});
            }
            await new Promise<void>(resolve => { globals.finishSave = resolve; });
            if (mode === 'mismatched-save') return ok({preferences: {automaticUpdates: false, revision: 1}});
            if (mode === 'save') {
              prefs.automaticUpdates = true;
              prefs.revision++;
              return ok({preferences: {...prefs}});
            }
            return {preview: false, operationId: 'mock', status: 'unknown', errorCode: 'preferences_unreadable'};
          }
          if (command === 'get_setup_state') return ok({setup: {step: 8, ready: true}});
          if (command === 'list_notifications') return ok({deliveries: []});
          if (command === 'check_connections') {
            const preferences = {...prefs};
            if (mode === 'stale-refresh' && !globals.finishRefresh) {
              await new Promise<void>(resolve => { globals.finishRefresh = resolve; });
            }
            return ok({snapshot, preferences});
          }
          if (command === 'check_update') return ok({update: ++checks === 1 ? {...verified, status: 'available', bytes: 0} : {...verified, packageId: 'changed'}});
          if (command === 'download_update') {
            if (mode === 'missing-download') return ok({});
            if (mode === 'changed-download') return ok({update: {...verified, packageId: 'other'}});
            return ok({update: verified});
          }
          if (command === 'get_update_guard') {
            if (mode === 'cancel') await new Promise(resolve => setTimeout(resolve, 8000));
            if (mode === 'slow-guard' || mode === 'disable-in-flight') {
              await new Promise<void>(resolve => { globals.finishGuard = resolve; });
            }
            return ok({guard: globals.idle || mode === 'cancel' ? {allowed: true} : blocked});
          }
          if (command === 'apply_update') {
            calls.push(String(args.request?.params.packageId));
            if (mode === 'missing-install') return ok({});
            if (mode === 'unknown-wait') {
              return {preview: false, operationId: 'mock', status: 'unknown', errorCode: 'update_wait_for_idle',
                data: {update: {status: 'waiting', guard: blocked}}};
            }
            if (mode === 'bad-wait') return ok({update: {status: 'waiting', guard: {allowed: true}}});
            if (mode === 'previous-install' || mode === 'previous-operation') {
              return ok({ update: { status: 'waiting', guard: {
                allowed: false, reason: mode === 'previous-install' ? 'update_pending' : 'operation_pending'
              } } });
            }
            if (mode === 'runtime-busy') return ok({update: {status: 'waiting', guard: {allowed: false, reason: 'runtime_busy'}}});
            if (mode === 'late-delivery' && !globals.idle) {
              return ok({update: {status: 'waiting', guard: {allowed: false, reason: 'delivery_pending', count: 1}}});
            }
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
    const toggle = page.getByRole('switch', { name: '自动下载并在空闲时安装' });
    const commands = () => page.evaluate(() => (window as unknown as { calls: string[] }).calls);
    const release = (name: string) => page.evaluate(key => (window as unknown as Record<string, () => void>)[key](), name);
    if (mode === 'slow-guard' || mode === 'disable-in-flight') {
      await expect.poll(commands).toContain('get_update_guard');
      if (mode === 'disable-in-flight') {
        await toggle.click();
        await expect(toggle).toBeEnabled();
        await expect(toggle).not.toBeChecked();
      }
      await page.clock.runFor(31000);
      expect(await commands()).not.toContain('check_connections');
      await release('finishGuard');
      if (mode === 'slow-guard') {
        await expect.poll(commands).toContain('apply_update');
        await expect(button('正在安装')).toBeDisabled();
      }
      await page.clock.runFor(91000);
      const calls = await commands();
      expect(calls.filter(x => x === 'get_update_guard')).toHaveLength(1);
      expect(calls.filter(x => x === 'apply_update')).toHaveLength(mode === 'slow-guard' ? 1 : 0);
      if (mode === 'disable-in-flight') expect(calls).toContain('check_connections');
      return;
    }
    if (mode === 'stale-refresh') {
      await expect(page.getByText(/2 个任务正在运行/)).toBeVisible();
      await page.clock.runFor(16000);
      await expect.poll(commands).toContain('check_connections');
      await toggle.click();
      await expect(toggle).toBeEnabled();
      await expect(toggle).not.toBeChecked();
      await release('finishRefresh');
      await expect(toggle).not.toBeChecked();
      await page.evaluate(() => { (window as unknown as Record<string, unknown>).idle = true; });
      await page.clock.runFor(91000);
      expect(await commands()).not.toContain('list_notifications');
      expect(await commands()).not.toContain('apply_update');
      return;
    }
    if (mode === 'unknown-wait') {
      await expect(page.getByText('更新结果未确认', {exact: true})).toBeVisible();
      await page.clock.runFor(125000);
      expect((await commands()).filter(x => x === 'apply_update')).toHaveLength(1);
      expect((await commands()).filter(x => x === 'download_update')).toHaveLength(1);
      return;
    }
    if (['runtime-busy', 'late-delivery', 'bad-wait', 'previous-install', 'previous-operation'].includes(mode)) {
      await button('检查更新').click();
      await button('下载更新').click();
      const install = async () => {
        await button('重启助手并安装…').click();
        await button('重启并安装').click();
      };
      await install();
      if (mode === 'bad-wait') {
        await expect(page.getByText('更新结果未确认', {exact: true})).toBeVisible();
        await expect(button('重启助手并安装…')).toHaveCount(0);
        return;
      }
      if (mode === 'previous-install' || mode === 'previous-operation') {
        await expect(page.getByText(mode === 'previous-install' ? /上次安装结果尚未确认/ : /上次操作的结果尚未确认/)).toBeVisible();
        await expect(page.getByText(/清理旧文件无法解除等待/)).toBeVisible();
        await expect(button('释放下载')).toBeVisible();
        await page.clock.runFor(91000);
        expect((await commands()).filter(x => x === 'apply_update')).toHaveLength(1);
        return;
      }
      await expect(page.getByText(mode === 'runtime-busy' ? /另一个助手实例/ : /还有 1 条通知待发送/)).toBeVisible();
      await expect(button('释放下载')).toBeVisible();
      if (mode === 'late-delivery') {
        await page.evaluate(() => { (window as unknown as Record<string, unknown>).idle = true; });
        await install();
        await expect(button('正在安装')).toBeDisabled();
        expect((await commands()).filter(x => x === 'pkg')).toHaveLength(2);
      }
      expect((await commands()).filter(x => x === 'download_update')).toHaveLength(1);
      return;
    }
    if (['missing-download', 'changed-download', 'missing-install'].includes(mode)) {
      await button('检查更新').click();
      await button('下载更新').click();
      if (mode === 'missing-install') {
        await button('重启助手并安装…').click();
        await button('重启并安装').click();
      }
      await expect(page.getByText('更新结果未确认', {exact: true})).toBeVisible({timeout: 3000});
      await expect(button('重启助手并安装…')).toHaveCount(0);
      await page.clock.runFor(91000);
      expect((await commands()).filter(x => x === 'apply_update')).toHaveLength(mode === 'missing-install' ? 1 : 0);
      return;
    }
    if (mode === 'invalid') {
      await expect(toggle).toBeVisible();
      await page.clock.runFor(31000);
      expect(await commands()).not.toContain('download_update');
      await expect(toggle).not.toBeChecked();
      return;
    }
    if (['save', 'failed-save', 'failed-disable', 'mismatched-save'].includes(mode)) {
      if (mode === 'failed-disable') await expect(button('释放下载')).toBeVisible();
      else {
        await button('检查更新').click();
        await expect(button('下载更新')).toBeVisible();
      }
      await toggle.click();
      await expect.poll(commands).toContain('patch_preferences');
      await page.evaluate(() => { (window as unknown as Record<string, unknown>).idle = true; });
      await page.clock.runFor(76000);
      expect((await commands()).filter(x => x === 'download_update')).toHaveLength(mode === 'failed-disable' ? 1 : 0);
      expect(await commands()).not.toContain('apply_update');
      await expect(toggle).toBeDisabled();
      await release('finishSave');
      await expect(toggle).toBeEnabled();
      if (mode !== 'save') await expect(page.getByText('本次自动更新已暂停，请核对偏好后重新设置。')).toBeVisible();
      await page.clock.runFor(91000);
      if (mode === 'save') await expect(button('正在安装')).toBeDisabled();
      const expected = mode === 'save' ? 1 : 0;
      expect((await commands()).filter(x => x === 'apply_update')).toHaveLength(expected);
      expect((await commands()).filter(x => x === 'download_update')).toHaveLength(['failed-save', 'mismatched-save'].includes(mode) ? 0 : 1);
      return;
    }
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
