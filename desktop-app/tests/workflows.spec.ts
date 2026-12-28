import { expect, test } from '@playwright/test';

test('overview metrics lead to matching records and filters count only the active scope', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('button', { name: '已终止 1 条' })).toBeVisible();
  await page.getByRole('button', { name: '待核对 2 条' }).click();
  await expect(page).toHaveURL(/notifications\/review$/);
  const records = page.locator('.delivery-table tbody tr');
  await expect(records).toHaveCount(2);
  await page.getByLabel('待核对类型').selectOption('failed');
  await expect(records).toHaveCount(1);
  await expect(records.first()).toContainText('发送失败');
  await page.getByRole('button', { name: '清除筛选' }).click();
  await page.getByLabel('时间范围').selectOption('1');
  await page.getByLabel('事件类型').selectOption('error');
  await expect(records).toHaveCount(1);
  await expect(records.first()).toContainText('任务出错');
  await expect(records.first()).toContainText('已送出');
  const filters = page.getByRole('group', { name: '通知筛选' });
  await expect(filters.getByRole('button', { name: /待核对/ })).toHaveText(/待核对\s*0/);
  await records.first().press('Enter');
  await page.getByRole('button', { name: '如何引用这条提醒' }).click();
  await expect(page).toHaveURL(/commands\/reply$/);
});

test('a delivered attention notice opens the pending request instructions from overview', async ({ page }) => {
  const pageErrors: string[] = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.goto('/');
  await page.locator('.notice-row').filter({ hasText: '需要处理' }).click();
  await page.getByRole('dialog').getByRole('button', { name: '如何查看待办' }).click();
  await expect(page).toHaveURL(/commands\/questions$/);
  await expect(page.getByRole('heading', { name: '问题与审批' })).toBeVisible();
  expect(pageErrors).toEqual([]);
});

test('command examples identify the exact message to quote and support history', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '查排队结果' }).click();
  await expect(page.getByRole('article')).toContainText('引用带队列编号的发送回执');
  await page.getByRole('button', { name: /问题与审批/ }).click();
  await expect(page.getByRole('article')).toContainText('请回电脑处理');
  await page.goBack();
  await expect(page.getByRole('heading', { name: '查看队列' })).toBeVisible();
  await page.getByRole('button', { name: /找回对话/ }).click();
  await expect(page.getByRole('article')).toContainText('引用对话列表');
  await expect(page.getByRole('article')).toContainText('引用所选对话的回执');
});

test('preview separates simulated submission, manual confirmation and connection loss', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '发送测试消息…' }).click();
  await page.getByRole('dialog').getByRole('button', { name: '发送测试消息' }).click();
  await expect(page.getByText('请确认手机实收', { exact: true })).toBeVisible();
  await page.getByRole('button', { name: '模拟手机收到' }).click();
  await expect(page.getByText('手机实收已确认', { exact: true })).toBeVisible();
  await page.goto('/?scenario=offline');
  await expect(page.getByRole('heading', { name: 'QQ 已离线' })).toBeVisible();
  await expect(page.getByRole('button', { name: '发送测试消息…' })).toHaveCount(0);
  await page.getByRole('button', { name: '检查机器人' }).click();
  await expect(page.getByRole('button', { name: '发送测试消息…' })).toBeDisabled();
  await page.getByRole('button', { name: 'Codex 连接' }).click();
  await expect(page.getByText('QQ 离线', { exact: true })).toHaveCount(3);
});

test('connection management includes identity and group guidance, diagnostics link to setup', async ({ page }) => {
  await page.goto('/');
  await page.getByRole('button', { name: '连接与授权' }).click();
  await page.getByRole('button', { name: '授权说明' }).click();
  await expect(page.getByRole('heading', { name: '群聊与身份' })).toBeVisible();
  await page.getByRole('button', { name: '连接诊断' }).click();
  await page.getByRole('button', { name: '运行检查' }).click();
  await expect(page.getByText('已找到 Codex 目录')).toBeVisible();
  await page.getByRole('button', { name: /Windows 自启/ }).click();
  await expect(page.getByRole('switch', { name: '登录 Windows 后启动' })).toBeVisible();
  await page.getByRole('button', { name: '更新', exact: true }).click();
  await expect(page.getByRole('button', { name: '检查更新' })).toBeVisible();
  await expect(page.getByRole('button', { name: '设置', exact: true })).toHaveAttribute('aria-current', 'page');
});
