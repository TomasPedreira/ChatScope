export async function goToPage(page, target) {
  if (target.startsWith('settings-')) {
    if (!await page.locator('#settings-menu').evaluate(element => element.open))
      await page.locator('#settings-menu > summary').click();
    await page.locator('#nav-' + target).click();
  } else if (target.startsWith('production-')) {
    await page.locator('#nav-production').click();
    if (target === 'production-results') await page.locator('#nav-results').click();
    if (target === 'production-review') await page.locator('#nav-moment-review').click();
  } else {
    await page.locator('#nav-analysis').click();
  }
  await page.waitForFunction(value => document.body.dataset.page === value, target);
}

export async function openExamples(page) {
  if (!await page.locator('.source-examples').evaluate(element => element.open))
    await page.locator('.source-examples > summary').click();
}
