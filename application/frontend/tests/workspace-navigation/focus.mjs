import assert from 'node:assert/strict';

const groups = [
  ['评估主流程', ['新建扫描', '扫描进度', '扫描概览', '项目评估', '合规报告', '报告归档与导出']],
  ['证据与风险', ['风险中心', '资源清单', '资源关系图', '整改任务', '扫描差异']],
  ['辅助工具', ['项目智询', '扫描历史', '规则与 SPDX', '基准实证']],
];

export async function verifyDrawerKeyboard(page, overviewUrl) {
  await page.setViewportSize({ width: 320, height: 844 });
  await page.goto(overviewUrl);
  await page.getByRole('heading', { name: /扫描概览/, level: 1 }).waitFor();
  const trigger = page.getByRole('button', { name: '打开导航' });
  const drawer = page.getByRole('dialog', { name: '工作台导航' });
  const active = () => page.evaluate(() => document.activeElement?.getAttribute('aria-label'));
  await trigger.focus();
  await page.keyboard.press('Enter');
  await drawer.waitFor();

  for (const [group, expected] of groups) {
    const labels = await drawer.getByRole('group', { name: group, exact: true }).getByRole('button').evaluateAll(
      elements => elements.map(element => element.getAttribute('aria-label')),
    );
    assert.deepEqual(labels, expected);
  }
  assert.equal(await drawer.getByRole('button', { name: '扫描概览' }).getAttribute('aria-current'), 'page');
  await drawer.getByRole('button', { name: '关闭面板' }).focus();
  for (const name of groups.flatMap(([, labels]) => labels)) {
    await page.keyboard.press('Tab');
    assert.equal(await active(), name);
  }
  await page.keyboard.press('Escape');
  await drawer.waitFor({ state: 'hidden' });
  assert.equal(await active(), '打开导航');

  await page.keyboard.press('Enter');
  await drawer.getByRole('button', { name: '扫描历史' }).focus();
  await page.keyboard.press('Enter');
  const history = page.getByRole('heading', { name: '扫描历史', level: 1 });
  await history.waitFor();
  await drawer.waitFor({ state: 'hidden' });
  await page.waitForFunction(() => document.activeElement === document.querySelector('#workspace-main h1'));
  return { groups: groups.length, items: groups.flatMap(([, labels]) => labels).length, escapeReturn: true, pageHeading: true };
}
