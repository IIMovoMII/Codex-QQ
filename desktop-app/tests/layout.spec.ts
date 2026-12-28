import { expect, test } from '@playwright/test';

test('the default window shows recent deliveries and direct access to a test confirmation', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto('/');
  const last = page.locator('.notice-row').last();
  await expect(last).toBeInViewport({ ratio: 1 });
  const send = page.getByRole('button', { name: '发送测试消息…' });
  await expect(send).toBeInViewport({ ratio: 1 });
  await send.click();
  const dialog = page.getByRole('dialog', { name: '发送 QQ 测试消息' });
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button', { name: '取消' }).click();
  await expect(dialog).toBeHidden();
  await page.getByRole('button', { name: 'QQ 机器人', exact: true }).click();
  await expect(send).toBeInViewport({ ratio: 1 });
});

test('delivery details stay operable in short windows and open the diagnostics tab', async ({ page }) => {
  await page.setViewportSize({ width: 720, height: 440 });
  await page.goto('/');
  const row = page.locator('.notice-row').first();
  await row.press('Enter');
  const dialog = page.getByRole('dialog', { name: '通知详情' });
  const diagnoses = dialog.getByRole('button', { name: '查看相关诊断' });
  await expect(dialog.getByText('结果未确认', { exact: true })).toBeVisible();
  await expect(diagnoses).toBeInViewport({ ratio: 1 });
  await page.keyboard.press('Escape');
  await expect(row).toBeFocused();
  await row.click();
  await diagnoses.click();
  await expect(page.getByRole('button', { name: '连接诊断', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await expect(page.getByRole('button', { name: '运行检查' })).toBeInViewport();
});

test('glass, motion and live system colors respect appearance preferences', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' });
  await page.setViewportSize({ width: 1280, height: 820 });
  await page.goto('/');
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await page.getByRole('button', { name: '外观', exact: true }).click();
  const themes = page.getByRole('group', { name: '选择主题' });
  await themes.getByRole('button', { name: '跟随系统' }).click();
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'dark');
  await page.emulateMedia({ colorScheme: 'light' });
  await expect(page.locator('html')).toHaveCSS('color-scheme', 'light');
  const material = page.locator('.sidebar');
  await expect(material).toHaveCSS('backdrop-filter', /blur/);
  await page.getByRole('switch', { name: '透明效果' }).click();
  await expect(material).toHaveCSS('backdrop-filter', 'none');
  await expect(page.locator('.glass-light')).toBeHidden();
  await page.getByRole('switch', { name: '透明效果' }).click();
  await page.getByRole('switch', { name: '动态效果' }).click();
  await expect(page.locator('.page')).toHaveCSS('animation-name', 'none');
  await expect(page.locator('.glass-light')).toBeHidden();
  await page.getByRole('switch', { name: '动态效果' }).click();
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await expect(page.locator('.page')).toHaveCSS('animation-name', 'none');
  await expect(page.locator('.glass-light')).toBeHidden();
  await page.getByRole('button', { name: '概览', exact: true }).click();
  await expect(page.locator('.app-titlebar')).toBeInViewport({ ratio: 1 });
  await expect(page.locator('.main-scroll')).toHaveJSProperty('scrollTop', 0);
});

test('narrow navigation, filters, forms and notification rows fit the main scroll area', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.goto('/');
  for (const route of ['overview', 'commands/find', 'commands/queue', 'qq', 'codex', 'notifications', 'notifications/review', 'settings/general', 'settings/appearance',
    'settings/data', 'updates', 'help/guide', 'help/logs', 'help/diagnostics', 'recovery', 'gallery', 'setup']) {
    await page.goto('/#/' + route);
    await expect(page.locator('.page h1')).toBeVisible();
    for (const width of [360, 720, 821]) {
      await page.setViewportSize({ width, height: 540 });
      const overflow = await page.locator('main, aside, .table-wrap, .segmented').evaluateAll(
        elements => elements.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.className)
      );
      expect(overflow, route + ' at ' + width).toEqual([]);
    }
  }
});

test('setup validation and navigation remain visible above the bottom edge', async ({ page }) => {
  await page.setViewportSize({ width: 720, height: 440 });
  await page.goto('/?scenario=unconfigured');
  await page.getByRole('button', { name: '检查并准备' }).click();
  await page.getByRole('button', { name: '我已准备好' }).click();
  const save = page.getByRole('button', { name: '保存并连接' });
  await save.click();
  await expect(page.getByRole('alert')).toBeInViewport({ ratio: 1 });
  await expect(save).toBeInViewport({ ratio: 1 });
  await expect(page.getByLabel('AppSecret', { exact: true })).toHaveAttribute('type', 'password');
});

test('search results and browser navigation keep the matching help article visible', async ({ page }) => {
  await page.goto('/#/help/guide');
  await page.getByLabel('搜索帮助内容').fill('群聊');
  await expect(page.getByRole('heading', { name: '群聊与身份' })).toBeVisible();
  await page.getByRole('button', { name: '日志与导出' }).click();
  await expect(page.getByLabel('日志组件')).toBeVisible();
  await page.goBack();
  await expect(page.getByRole('heading', { name: '群聊与身份' })).toBeVisible();
});

test('changing the sandbox switch alone never submits the QQ form', async ({ page }) => {
  await page.goto('/#/qq');
  await page.getByRole('button', { name: '编辑配置' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('button', { name: '替换密钥' }).click();
  await dialog.getByRole('switch', { name: '使用沙箱环境' }).click();
  await expect(dialog.getByLabel('机器人 AppID')).toHaveAttribute('aria-invalid', 'false');
  await dialog.getByRole('button', { name: '取消', exact: true }).click();
  await page.getByRole('button', { name: '编辑配置' }).click();
  await expect(dialog.getByRole('switch', { name: '使用沙箱环境' })).toHaveAttribute('aria-checked', 'false');
  await expect(dialog.getByLabel('新的 AppSecret')).toHaveCount(0);
});
