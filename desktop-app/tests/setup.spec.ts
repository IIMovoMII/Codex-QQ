import { expect, test, type Page } from '@playwright/test';

// Simulate only the native IPC boundary. Never submit credentials or messages to QQ.
async function firstLaunch(page: Page, failure: 'save' | 'disconnect' | 'waiting' | 'runtime' | 'none' = 'none') {
  await page.addInitScript(failure => {
    let step = 0;
    let rebind = false;
    let attempts = 0;
    const snapshot = {
      revision: 1, observedAt: new Date().toISOString(), configured: false,
      runtime: 'unknown', codex: 'offline', qq: 'unknown', qqApi: 'not_used',
      appId: '', sandbox: false, identity: '', hooks: 'missing', startup: false,
      startupVerified: false, testSubmitted: false, receivedByUser: false,
    };
    const setup = () => ({ step, rebind, ready: step === 4, phase: step < 3 ? 'new' : step < 5 ? 'pairing' : 'configured' });
    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {
      transformCallback: () => 1,
      invoke: async (endpoint: string, args: { request?: { requestId: string; command: string; params: Record<string, unknown> } }) => {
        if (endpoint === 'app_snapshot') return { snapshot: { ...snapshot }, preferences: { checkUpdates: false } };
        if (endpoint.startsWith('plugin:event|') || endpoint === 'app_appearance') return 1;
        const req = args?.request;
        if (!req) throw new Error('missing request');
        const reply = (data: object) => ({ operationId: req.requestId, status: 'confirmed', preview: false, data });
        const fail = (errorCode: string) => ({ operationId: req.requestId, status: 'unknown', preview: false, errorCode });
        switch (req.command) {
          case 'get_setup_state':
            if (failure === 'waiting' && step === 4) step = 3;
            return reply({ setup: setup() });
          case 'list_notifications': return reply({ deliveries: [], total: 0 });
          case 'begin_rebind': rebind = true; step = 4; break;
          case 'cancel_pairing': rebind = false; step = 8; break;
          case 'prepare_files': step = 1; break;
          case 'robot_ready':
          case 'edit_pairing': step = 2; break;
          case 'begin_pairing':
            if (failure === 'save' && attempts++ === 0) return fail('setup_step_failed_check_diagnostics');
            if (step === 2 && !req.params.appSecret) throw new Error('no credentials');
            if (step === 3 && Object.keys(req.params).length) throw new Error('unexpected credential replay');
            step = 4; break;
          case 'complete_binding':
            if (failure === 'disconnect') { step = 3; return fail('setup_step_failed_check_diagnostics'); }
            if (!req.params.confirmed || req.params.openId !== 'example_owner') throw new Error('unexpected binding');
            step = 5;
            Object.assign(snapshot, { configured: true, appId: '12345678', identity: '•••• wner', qq: 'offline' });
            break;
          case 'pause_pairing': if (step === 4) step = 3; break;
          case 'start_runtime':
            Object.assign(snapshot, { runtime: 'ready', qqApi: 'ready' });
            return reply({ snapshot: { ...snapshot } });
          case 'restart_runtime':
            snapshot.qq = 'ready';
            return reply({ snapshot: { ...snapshot } });
          case 'advance_setup':
            if (failure === 'runtime' && snapshot.qq !== 'ready') return fail('formal_qq_connection_pending');
            step = Number(req.params.step);
            if (step === 6) snapshot.qq = 'ready';
            break;
          case 'install_hooks': return fail('codex_config_missing');
          case 'send_test_message': snapshot.testSubmitted = true; return reply({});
          case 'get_snapshot': return reply({ snapshot: { ...snapshot } });
          case 'record_user_confirmation':
            snapshot.receivedByUser = snapshot.testSubmitted && req.params.received === true;
            return reply({ snapshot: { ...snapshot } });
          default: throw new Error('unexpected command ' + req.command);
        }
        return reply({ setup: setup(), snapshot: { ...snapshot } });
      },
    };
  }, failure);
  await page.goto('/');
  await page.getByRole('button', { name: '检查并准备' }).click();
  await page.getByRole('button', { name: '我已准备好' }).click();
  await page.getByLabel('机器人 AppID', { exact: true }).fill('12345678');
  await page.getByLabel('AppSecret', { exact: true }).fill('example-only');
  await page.getByRole('button', { name: '保存并连接' }).click();
}

test('unsaved credentials return to an empty password field without claiming saved progress', async ({ page }) => {
  await firstLaunch(page, 'save');
  await expect(page.getByRole('alert')).toContainText('未能保存');
  await expect(page.getByLabel('AppSecret', { exact: true })).toHaveValue('');
  await expect(page.getByRole('button', { name: '重新连接' })).toHaveCount(0);
  await page.getByLabel('AppSecret', { exact: true }).fill('corrected-example');
  await page.getByRole('button', { name: '保存并连接' }).click();
  await expect(page.getByLabel('机器人返回的 OpenID')).toBeVisible();
});

test('lost pairing connection requires reconnect and a fresh authorization', async ({ page }) => {
  await firstLaunch(page, 'disconnect');
  await page.getByLabel('机器人返回的 OpenID').fill('example_owner');
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: '确认绑定' }).click();
  await expect(page.getByRole('alert')).toContainText('重新连接');
  await expect(page.getByText('本次 QQ 连接已就绪')).toHaveCount(0);
  await page.getByRole('button', { name: '重新连接' }).click();
  await expect(page.getByRole('checkbox')).not.toBeChecked();
  await expect(page.getByLabel('机器人返回的 OpenID')).toHaveValue('');
});

test('disconnect while waiting for a private reply does not require an OpenID to retry', async ({ page }) => {
  await firstLaunch(page, 'waiting');
  await expect(page.getByLabel('机器人返回的 OpenID')).toBeVisible();
  await expect(page.getByRole('button', { name: '重新连接' })).toBeVisible({ timeout: 8000 });
  await expect(page.getByText('本次 QQ 连接已就绪')).toHaveCount(0);
});

test('editing a connected robot clears consent, OpenID and the previous secret', async ({ page }) => {
  await firstLaunch(page);
  await page.getByLabel('机器人返回的 OpenID').fill('example_owner');
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: '返回修改凭据' }).click();
  await expect(page.getByLabel('AppSecret', { exact: true })).toHaveValue('');
  await page.getByLabel('AppSecret', { exact: true }).fill('replacement-example');
  await page.getByRole('button', { name: '保存并连接' }).click();
  await expect(page.getByLabel('机器人返回的 OpenID')).toHaveValue('');
  await expect(page.getByRole('checkbox')).not.toBeChecked();
});

test('formal gateway timeout offers an explicit restart without rebinding', async ({ page }) => {
  await firstLaunch(page, 'runtime');
  await page.getByLabel('机器人返回的 OpenID').fill('example_owner');
  await page.getByRole('checkbox').check();
  await page.getByRole('button', { name: '确认绑定' }).click();
  await page.getByRole('button', { name: '启动助手' }).click();
  await expect(page.getByRole('alert')).toContainText('绑定已保留');
  await page.getByRole('button', { name: '重启助手并重试' }).click();
  await expect(page.getByRole('heading', { name: '设置任务提醒' })).toBeVisible();
});

test('first use resumes after binding, skips unavailable hooks and verifies the test receipt', async ({ page }) => {
  await page.setViewportSize({ width: 720, height: 440 });
  await firstLaunch(page);
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  await page.getByLabel('机器人返回的 OpenID').fill('123456789');
  await button('确认绑定').click();
  await expect(page.getByRole('alert')).toContainText('不是 QQ 号');
  await page.getByLabel('机器人返回的 OpenID').fill('example_owner');
  await button('确认绑定').click();
  await expect(page.getByRole('alert')).toContainText('本人授权');
  await page.getByRole('checkbox').check();
  await button('确认绑定').click();
  await expect(button('启动助手')).toBeVisible();
  await page.locator('.setup-footer').getByRole('button', { name: '稍后继续' }).click();
  await button('继续配置').click();
  await button('启动助手').click();
  await button('安装提醒钩子').click();
  await expect(page.getByRole('alert')).toContainText('稍后设置提醒');
  await button('稍后设置提醒').click();
  await expect(page.getByRole('switch', { name: '登录 Windows 后启动' })).not.toBeChecked();
  await button('发送测试消息…').click();
  await page.getByRole('dialog').getByRole('button', { name: '发送测试消息' }).click();
  await expect(page.getByText('手机实收已确认', { exact: true })).toHaveCount(0);
  await button('我已在手机收到').click();
  await expect(page.getByText('手机实收已确认', { exact: true })).toBeVisible();
  await button('进入概览').click();
  await expect(page.getByRole('heading', { name: '概览', exact: true })).toBeVisible();
  await expect(button('继续配置')).toHaveCount(0);
});

test('postponing a new identity keeps the listener profile and requires fresh consent', async ({ page }) => {
  await firstLaunch(page);
  const button = (name: string) => page.getByRole('button', { name, exact: true });
  await page.getByLabel('机器人返回的 OpenID').fill('example_owner');
  await page.getByRole('checkbox').check();
  await button('确认绑定').click();
  const leave = () => page.locator('.setup-footer').getByText('稍后继续').click();
  await leave();
  await button('连接与授权').click();
  await button('更换绑定…').click();
  await button('进入绑定核验').click();
  await page.getByLabel('机器人返回的 OpenID').fill('other_owner');
  await page.getByRole('checkbox').check();
  await leave();
  await button('继续换绑').click();
  await button('重新连接').click();
  await expect(page.getByLabel('机器人返回的 OpenID')).toHaveValue('');
  await expect(page.getByRole('checkbox')).not.toBeChecked();
  await button('返回修改凭据').click();
  await expect(button('上一步')).toHaveCount(0);
  await button('放弃换绑…').click();
  await button('放弃换绑').click();
  await button('连接与授权').click();
  await expect(page.getByText('12345678', { exact: true })).toBeVisible();
  await expect(button('更换绑定…')).toBeVisible();
});
