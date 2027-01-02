import { expect, test } from '@playwright/test';

test('held notifications explain the original binding and legacy records separately', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
      qq: 'ready', configured: true, hooks: 'ready', startup: false, receivedByUser: false };
    const record = { event: 'complete', time: '10:20', ageDays: 0, title: '任务完成', state: 'unknown' };
    let firstBatch = true;
    const deliveries = [
      { ...record, id: 'first', target: '原绑定待核对', holdReason: 'original_binding' },
      { ...record, id: 'older', target: '缺少绑定信息', holdReason: 'missing_binding' },
      { ...record, id: 'uncertain', target: '发送结果待核对' },
    ];
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light' } };
        if (command.startsWith('plugin:event|')) return 1;
        if (args?.request?.command === 'list_notifications' && firstBatch) {
          firstBatch = false;
          return { status: 'confirmed', operationId: args.request.requestId, preview: false,
            data: { loading: true, deliveries: deliveries.slice(0, 1) } };
        }
        const data = args?.request?.command === 'list_notifications'
          ? { deliveries, total: deliveries.length } : { setup: { phase: 'configured', ready: true } };
        return { status: 'confirmed', operationId: args?.request?.requestId, preview: false, data };
      },
    };
  });
  await page.goto('/#/notifications/review');
  const rows = page.locator('.delivery-table tbody tr');
  await expect(rows).toHaveCount(3);
  await rows.filter({ hasText: '发送结果待核对' }).click();
  await expect(page.locator('.detail-note')).toContainText('不会自动重发');
  await page.keyboard.press('Escape');
  await rows.filter({ hasText: '原绑定待核对' }).click();
  await expect(page.locator('.detail-note')).toContainText('原绑定与当前接收人一致');
  await page.keyboard.press('Escape');
  await rows.filter({ hasText: '缺少绑定信息' }).click();
  await expect(page.locator('.detail-note')).toContainText('不会自动发送');
});

test('native state failure cannot display preview identity or success', async ({ page }) => {
  await page.addInitScript(() => {
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string) => {
        if (command === 'app_snapshot') throw new Error('service offline');
        if (command.startsWith('plugin:event|')) return 1;
        throw new Error('unavailable');
      },
    };
  });
  await page.goto('/?scenario=ready#/qq');
  await expect(page.getByText('102345678')).toHaveCount(0);
  await expect(page.getByText('已就绪', { exact: true })).toHaveCount(0);
  await expect(page.getByText('demo_openid_A7C9')).toHaveCount(0);
  await page.goto('/?scenario=ready#/gallery');
  await expect(page.getByRole('heading', { name: '组件展厅' })).toHaveCount(0);
});

test('overview opens older review results and page changes keep the selected scope', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { configured: true, runtime: 'ready', qq: 'ready', codex: 'ready', hooks: 'ready', observedAt: new Date().toISOString() };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (endpoint: string, { request }: { request?: { command: string; requestId: string; params: Record<string, string | number> } } = {}) => {
        if (endpoint === 'app_snapshot') return { snapshot, preferences: { checkUpdates: false } };
        if (!request) return 1;
        const reply = (data: object) => ({ status: 'confirmed', preview: false, operationId: request.requestId, data });
        if (request.command !== 'list_notifications') return reply({ setup: { phase: 'configured', step: 8 } });
        const { category, days, offset, limit } = request.params;
        const review = category === 'review';
        const sent = days === 7 ? 201 : 0;
        const total = (review ? 0 : sent) + 9;
        const deliveries = Array.from({length: Math.min(+limit, total - +offset)}, (_, i) => ({
          id: String(+offset + i), time: '10:00', event: 'complete', ageDays: 0, title: '记录 ' + (+offset + i + 1),
          target: '通知会话', state: review ? 'failed' : 'sent',
        }));
        return reply({ deliveries, total, available: 210, counts: { all: sent + 9, sent, review: 9, pending: 0, terminated: 0 } });
      }
    };
  });
  await page.goto('/');
  await page.getByRole('button', { name: '待核对 9 条' }).click();
  const rows = page.locator('.delivery-table tbody tr');
  await expect(rows).toHaveCount(8);
  await expect(rows.first()).toContainText('发送失败');
  await page.getByRole('button', {name: '下一页'}).click();
  await expect(rows).toHaveCount(1);
  await expect(rows.first()).toContainText('记录 9');
  await page.getByLabel('时间范围').selectOption('1');
  await expect(rows).toHaveCount(8);
  await expect(page.getByRole('group', { name: '通知筛选' }).getByRole('button', { name: /已送出/ })).toHaveText(/已送出\s*0/);
});

test('unknown hook trust is informationally silent when its local config is ready', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
      qq: 'ready', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: false,
      hooks: 'ready', hooksInstalled: true, hooksEnabled: true, hooksTrust: 'unknown',
      startup: false, startupVerified: false, receivedByUser: false };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light' } };
        if (command.startsWith('plugin:event|')) return 1;
        if (args?.request?.command === 'get_setup_state') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { setup: { phase: 'configured', step: 8, ready: true } } };
        if (args?.request?.command === 'list_notifications') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { deliveries: [], total: 0 } };
        throw new Error('unavailable');
      },
    };
  });
  await page.goto('/');
  await expect(page.getByText('提醒钩子待处理')).toHaveCount(0);
  await page.getByRole('button', { name: 'Codex 连接', exact: true }).click();
  await expect(page.getByText('已安装并启用')).toBeVisible();
  await expect(page.getByText(/信任.*(待核对|未确认)|需在 Codex 信任/)).toHaveCount(0);
});

test('unreadable hook status is omitted from Codex and diagnostic pages', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
      qq: 'ready', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: false,
      hooks: 'unknown', hooksInstalled: null, hooksEnabled: null, hooksTrust: 'unknown',
      startup: false, startupVerified: false, receivedByUser: false };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light' } };
        if (command.startsWith('plugin:event|')) return 1;
        if (args?.request?.command === 'get_setup_state') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { setup: { phase: 'configured', step: 8, ready: true } } };
        if (args?.request?.command === 'list_notifications') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { deliveries: [], total: 0 } };
        if (args?.request?.command === 'get_diagnostics') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { logs: [] } };
        throw new Error('unavailable');
      },
    };
  });
  await page.goto('/');
  await expect(page.getByText('提醒钩子待处理')).toHaveCount(0);
  await page.getByRole('button', { name: 'Codex 连接', exact: true }).click();
  await expect(page.getByText('提醒钩子')).toHaveCount(0);
  await page.getByRole('button', { name: '帮助与诊断', exact: true }).click();
  await expect(page.getByText('提醒钩子')).toHaveCount(0);
});

test('notification failure preserves the authoritative native snapshot', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'stopped', codex: 'offline',
      qq: 'offline', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: true,
      hooks: 'missing', startup: false, startupVerified: false, receivedByUser: false };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light' } };
        if (command.startsWith('plugin:event|')) return 1;
        if (args?.request?.command === 'get_setup_state') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { setup: { phase: 'configured', step: 8, ready: false } } };
        throw new Error('notification service unavailable');
      },
    };
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'QQ 机器人', exact: true }).click();
  await expect(page.getByText('987654321', { exact: true })).toBeVisible();
  await expect(page.getByText('•••• TST9', { exact: false })).toBeVisible();
  await expect(page.getByText('102345678')).toHaveCount(0);
  await expect(page.getByText('已连接', { exact: true })).toHaveCount(0);
});

test('failed native connection refresh removes stale readiness and retains configured identity', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
      qq: 'ready', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: true,
      hooks: 'missing', startup: false, startupVerified: false, receivedByUser: false };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light' } };
        if (command.startsWith('plugin:event|')) return 1;
        if (args?.request?.command === 'get_setup_state') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { setup: { phase: 'configured', step: 8, ready: true } } };
        if (args?.request?.command === 'list_notifications') return { status: 'confirmed', preview: false,
          operationId: args.request.requestId, data: { deliveries: [], total: 0 } };
        throw new Error('connection service unavailable');
      },
    };
  });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: '已就绪', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '重新检查', exact: true }).click();
  await expect(page.getByRole('heading', { name: '状态待核对', exact: true })).toBeVisible();
  await expect(page.getByRole('heading', { name: '已就绪', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: 'Codex 连接', exact: true })).toContainText('待核对');
  await expect(page.getByRole('button', { name: 'QQ 机器人', exact: true })).toContainText('待核对');
  await page.getByRole('button', { name: 'QQ 机器人', exact: true }).click();
  await expect(page.getByText('987654321', { exact: true })).toBeVisible();
  await expect(page.getByText('•••• TST9', { exact: false })).toBeVisible();
});

test('current Codex tools show a connection while quote control and queuing remain unavailable', async ({ page }) => {
  await page.addInitScript(() => {
    const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'limited',
      qq: 'ready', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: true,
      hooks: 'ready', startup: false, startupVerified: false, receivedByUser: false };
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
        if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, checkUpdates: false } };
        if (command.startsWith('plugin:event|')) return 1;
        const request = args?.request;
        const data = request?.command === 'get_setup_state' ? { setup: { phase: 'configured', step: 8, ready: true } }
          : request?.command === 'list_notifications' ? { deliveries: [], total: 0 }
          : request?.command === 'check_connections' ? { snapshot: { ...snapshot, revision: 2, codex: 'ready' } }
          : null;
        if (data) return { status: 'confirmed', preview: false, operationId: request?.requestId, data };
        throw new Error('unavailable');
      },
    };
  });
  await page.goto('/');
  await expect(page.getByRole('heading', { name: 'Codex 控制受限', exact: true })).toBeVisible();
  await page.getByRole('button', { name: '查看连接', exact: true }).click();
  const connection = page.getByRole('region', { name: 'Codex 与助手连接路径' });
  await expect(connection.getByText('运行中', { exact: true })).toBeVisible();
  await expect(connection.getByText('已连接 · 控制受限', { exact: true })).toBeVisible();
  await expect(page.getByText('暂不可用', { exact: true })).toHaveCount(2);
  await page.getByRole('button', { name: '重新检查', exact: true }).click();
  await expect(connection.getByText('可用', { exact: true })).toBeVisible();
  await expect(page.getByText('暂不可用', { exact: true })).toHaveCount(0);
});

for (const mode of ['definite failure', 'uncertain result', 'wait for idle'] as const) {
  test(`native update handles ${mode} without automatic retry`, async ({ page }) => {
    await page.addInitScript(mode => {
      const globals = window as unknown as Record<string, unknown>;
      const snapshot = { revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
        qq: 'ready', configured: true, appId: '987654321', identity: '•••• TST9', sandbox: true,
        hooks: 'missing', startup: false, startupVerified: false, receivedByUser: false };
      globals.__updateChecks = 0;
      globals.__downloads = 0;
      globals.__installs = 0;
      globals.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        invoke: async (command: string, args: { request?: { command?: string; requestId?: string } }) => {
          if (command === 'app_snapshot') return { snapshot, preferences: { version: 1, theme: 'light', checkUpdates: false } };
          if (command.startsWith('plugin:event|')) return 1;
          const request = args?.request;
          if (request?.command === 'get_setup_state') return { status: 'confirmed', preview: false,
            operationId: request.requestId, data: { setup: { phase: 'configured', step: 8, ready: true } } };
          if (request?.command === 'list_notifications') return { status: 'confirmed', preview: false,
            operationId: request.requestId, data: { deliveries: [], total: 0 } };
          if (command === 'app_update' && request?.command === 'check_update') {
            globals.__updateChecks = Number(globals.__updateChecks) + 1;
            if (mode === 'wait for idle') return { status: 'confirmed', preview: false, operationId: request.requestId,
              data: { update: { status: 'available', version: '2.0.0', packageId: 'pkg' } } };
            const known = mode === 'definite failure';
            return { status: known ? 'confirmed' : 'unknown', preview: false, operationId: request.requestId,
              ...(known ? { errorCode: 'update_feed_unavailable', data: { update: { status: 'failure' } } } : {}) };
          }
          if (command === 'app_update' && request?.command === 'download_update') {
            globals.__downloads = Number(globals.__downloads) + 1;
            return { status: 'confirmed', preview: false, operationId: request.requestId,
              data: { update: { status: 'verified', version: '2.0.0', packageId: 'pkg', bytes: 1024 } } };
          }
          if (command === 'app_update' && request?.command === 'apply_update') {
            globals.__installs = Number(globals.__installs) + 1;
            return { preview: false, operationId: request.requestId, ...(globals.__installs === 1
              ? { status: 'confirmed', data: { update: { status: 'waiting', guard: { allowed: false, reason: 'delivery_pending', count: 1 } } } }
              : { status: 'confirmed', data: { update: { status: 'installing' } } }) };
          }
          throw new Error('unavailable');
        },
      };
    }, mode);
    await page.goto('/#/updates');
    await page.getByRole('button', { name: '检查更新', exact: true }).click();
    await expect(page.getByText('最近检查：尚未检查', { exact: true })).toHaveCount(0);
    if (mode === 'wait for idle') {
      await page.getByRole('button', { name: '下载更新', exact: true }).click();
      const install = async () => {
        await page.getByRole('button', { name: '重启助手并安装…' }).click();
        await page.getByRole('button', { name: '重启并安装', exact: true }).click();
      };
      await install();
      await expect(page.getByText(/暂未开始安装/).first()).toBeVisible();
      await expect(page.getByText('签名已验证', { exact: true })).toBeVisible();
      await expect(page.getByText('更新结果未确认', { exact: true })).toHaveCount(0);
      await install();
      // The UI disables the button before the asynchronous native call is dispatched.
      await expect.poll(() => page.evaluate(() => {
        const globals = window as unknown as Record<string, unknown>;
        return [globals.__downloads, globals.__installs];
      })).toEqual([1, 2]);
      await expect(page.getByRole('button', { name: '重启并安装', exact: true })).toHaveCount(0);
      await expect(page.getByRole('button', { name: '正在安装', exact: true })).toBeDisabled();
    } else if (mode === 'definite failure') {
      await expect(page.getByRole('heading', { name: '检查更新失败', exact: true })).toBeVisible();
      await expect(page.getByText('暂时无法获取更新信息，请检查网络后重新检查。')).toBeVisible();
      await expect(page.getByText('本次没有下载或安装更新，助手可以继续使用。', { exact: false })).toBeVisible();
      await expect(page.getByText('结果未知时先核对操作状态', { exact: false })).toHaveCount(0);
    } else {
      await expect(page.getByText('更新结果未确认', { exact: true })).toBeVisible();
      await expect(page.getByText('结果未知时先核对操作状态', { exact: false })).toBeVisible();
      await expect(page.getByText('本次没有下载或安装更新', { exact: false })).toHaveCount(0);
    }
    await expect(page.getByRole('button', { name: '下载更新', exact: true })).toHaveCount(0);
    expect(await page.evaluate(() => (window as unknown as Record<string, unknown>).__updateChecks)).toBe(1);
  });
}

for (const mode of ['accepted', 'unknown', 'unreadable', 'diagnostics'] as const) {
  test(`read back the scoped receipt and fail closed on missing evidence (${mode})`, async ({ page }) => {
    await page.addInitScript(mode => {
      const snapshot = {
        revision: 1, observedAt: new Date().toISOString(), runtime: 'ready', codex: 'ready',
        qq: 'ready', qqApi: 'ready', configured: true, appId: '987654321', identity: '•••• TST9',
        sandbox: true, hooks: 'ready', startup: true, startupEnabled: true, startupConfiguredVerified: true,
        startupVerified: true, receivedByUser: mode === 'unknown', testSubmitted: mode === 'unknown',
      };
      const globals = window as unknown as Record<string, unknown>;
      const calls: string[] = [];
      globals.testCalls = calls;
      globals.__TAURI_INTERNALS__ = {
        transformCallback: () => 1,
        invoke: async (command: string, args: { request?: { command: string; params: {received?: boolean}; requestId: string } }) => {
          if (command === 'app_snapshot') return { snapshot: { ...snapshot }, preferences: { version: 1, checkUpdates: false } };
          if (command.startsWith('plugin:event|')) return 1;
          const req = args?.request;
          if (!req) throw new Error('unexpected');
          const reply = (data: object) => ({ operationId: req.requestId, status: 'confirmed', preview: false, data });
          if (req.command === 'get_setup_state') return reply({ setup: { phase: 'configured', step: 8, ready: true } });
          if (req.command === 'list_notifications') return reply({ deliveries: [], total: 0 });
          calls.push(req.command);
          if (req.command === 'run_checks') return reply({});
          if (req.command === 'send_test_message') {
            if (mode === 'unknown') return { ...reply({}), status: 'unknown' };
            snapshot.testSubmitted = true;
            snapshot.receivedByUser = false;
            return reply({ testMessage: { accepted: true } });
          }
          if (req.command === 'get_snapshot') return mode === 'unreadable' ? reply({}) : reply({ snapshot: { ...snapshot } });
          if (req.command === 'record_user_confirmation' && req.params.received === true) {
            snapshot.receivedByUser = true;
            return reply({ snapshot: { ...snapshot } });
          }
          throw new Error('unexpected call');
        },
      };
    }, mode);
    await page.goto('/#/qq');
    const calls = () => page.evaluate(() => (window as unknown as { testCalls: string[] }).testCalls);
    const confirm = page.getByRole('button', { name: '我已在手机收到' });
    const received = page.getByText('手机实收已确认', { exact: true });
    await expect(page.getByText('987654321', { exact: true })).toBeVisible();
    if (mode === 'diagnostics') {
      await page.getByRole('button', { name: '帮助与诊断' }).click();
      await page.getByRole('button', { name: '运行检查' }).click();
      await expect(page.getByRole('alert')).toBeVisible();
      await expect(page.locator('.diagnostic-list')).not.toContainText('通道在线');
      await page.getByRole('button', { name: '概览', exact: true }).click();
      await expect(page.getByRole('heading', { name: '状态待核对' })).toBeVisible();
      expect(await calls()).toEqual(['run_checks']);
      return;
    }
    await page.getByRole('button', { name: '发送测试消息…' }).click();
    expect(await calls()).toEqual([]);
    await page.getByRole('dialog').getByRole('button', { name: '发送测试消息' }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(received).toHaveCount(0);
    expect(await calls()).toEqual(mode === 'unknown' ? ['send_test_message'] : ['send_test_message', 'get_snapshot']);
    if (mode !== 'accepted') {
      await expect(page.getByText('测试结果待核对', { exact: true })).toBeVisible();
      await expect(confirm).toHaveCount(0);
      return;
    }
    await confirm.click();
    await expect(received).toBeVisible();
    expect(await calls()).toEqual(['send_test_message', 'get_snapshot', 'record_user_confirmation']);
    await page.getByRole('button', { name: '设置', exact: true }).click();
    await expect(page.getByText('已验证登录', { exact: true })).toBeVisible();
    await expect(page.getByText(/待登录验证|登录效果待验证/)).toHaveCount(0);
  });
}
