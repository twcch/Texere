/* Run via smoke.py --mobile with local, disposable data. */
'use strict';
const assert = require('node:assert/strict');
const { chromium, webkit, devices } = require('playwright');
const baseURL = process.env.SMOKE_BASE;
const screenshots = process.env.SMOKE_SHOTS;
async function run(type, model) {
  const browser = await type.launch(type===chromium ? {channel:process.env.SMOKE_CHANNEL || undefined} : {});
  const context = await browser.newContext({...devices[model], baseURL, reducedMotion: 'reduce'});
  await context.route('**/*', route => {
    if(route.request().url().startsWith(baseURL+'/')) return route.continue();
    if (route.request().url().startsWith('https://fonts.googleapis.com/')) {
      return route.fulfill({contentType:'text/css', body:''});
    }
    errors.push('external ' + route.request().url());
    return route.abort();
  });
  const errors = [];
  context.on('response', res => {
    if (res.status() >= 400) errors.push(res.status() + ' ' + res.url());
  });
  context.on('weberror', event => errors.push(event.error().message));
  context.on('console', message => {
    if (message.type() === 'error' || message.type() === 'warning') errors.push(message.text().slice(0, 180));
  });
  const page = await context.newPage();
  page.setDefaultTimeout(6000);
  const selector = s => page.locator(s).first();
  const shot = async label => {
    assert((await page.title()).trim());
    assert(page.url().startsWith(baseURL + '/'));
    assert((await page.locator('body').innerText()).trim());
    assert.deepEqual(errors, []);
    if (screenshots) await page.screenshot({path:screenshots+'/'+model.split(' ')[0]+'-'+label+'.png', scale:'css'});
    assert((await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth))<=1);
    console.log('PASS', model, label);
  };
  try {
    await page.goto('/login/');
    await page.fill('[name=username]','writer');
    await page.fill('[name=password]',process.env.SMOKE_PASSWORD);
    await page.click('.auth-panel [type=submit]');
    await page.waitForURL(url => !url.pathname.startsWith('/login/'));
    await page.goto('/my/books/'+process.env.SMOKE_BOOK+'/?tab=write&view=content');
    if (!await page.isVisible('#studio-sync')) await page.click('label:has([name=chapter-view][value=content])');
    assert.match(await page.innerText('#generation-eta'), /分鐘/);
    await selector('#studio-focus').scrollIntoViewIfNeeded();
    await shot('tools');
    const other = await context.newPage();
    other.setDefaultTimeout(6000);
    await other.goto(page.url());
    await other.click('#studio-focus');
    const saved = other.waitForResponse(r=>r.request().method()==='PATCH');
    await other.fill('#content-editor', '第一行 '+model+'\n相同行\n第三行 '+model);
    await other.click('#studio-focus-save');
    assert((await saved).ok());
    await other.close();
    await page.click('#studio-sync');
    await selector('#studio-sync-note[data-state=updated]').waitFor();
    assert.match(await page.inputValue('#content-editor'), /第一行/);
    await shot('sync');
    await page.click('#studio-focus');
    await shot('focus');
    await page.evaluate(()=>{
      Object.defineProperty(visualViewport, 'height', {configurable:true,value:370});
      visualViewport.dispatchEvent(new Event('resize'));
    });
    await selector('.has-writing-keyboard').waitFor();
    const editorFits = () => page.waitForFunction(() => {
      const rect = document.getElementById('content-editor').getBoundingClientRect();
      return rect.bottom <= visualViewport.height + visualViewport.offsetTop + 1;
    });
    await editorFits();
    const saved2 = page.waitForResponse(r=>r.request().method()==='PATCH');
    await page.fill('#content-editor', '首行 '+model+'\n相同行\n尾行 '+model);
    await editorFits();
    await shot('keyboard');
    const editor = await selector('#content-editor').boundingBox();
    assert(editor.height<=300);
    await page.evaluate(()=>{
      delete visualViewport.height;
      visualViewport.dispatchEvent(new Event('resize'));
    });
    await page.click('#studio-focus-save');
    assert((await saved2).ok());
    await page.reload();
    await selector('.is-writing').waitFor();
    await page.click('#studio-focus-exit');
    await page.click('#chapter-revisions-btn');
    const revisions = page.locator('[data-revision-id]');
    await revisions.nth(1).click();
    await page.click('[data-revision-compare]');
    await selector('[data-revision-next]').waitFor();
    await page.click('[data-revision-next]');
    assert.equal(await selector('[data-revision-step]').innerText(),'2 / 2');
    await shot('changes');
    const target = await revisions.nth(2).getAttribute('data-revision-id');
    await page.selectOption('[data-revision-target]',target);
    await selector('[data-revision-explain]').waitFor();
    assert.equal(await page.isVisible('[data-revision-restore]'),false);
    await shot('pair');
    await page.click('[data-revision-compare]');
    await selector('[data-revision-restore]').waitFor();
    await page.click('[data-revision-close]');

    const book = process.env.SMOKE_BOOK;
    await page.goto('/my/books/'+book+'/story/?section=stats');
    await page.click('a[href*="month="]');
    await selector('.calendar-heading').evaluate(node => node.scrollIntoView({block:'start'}));
    assert((await page.locator('.story-calendar time').count()) >= 28);
    await shot('month');
    await page.goto('/my/books/'+book+'/story/?section=cast');
    const person = selector('.cast-network a:not([aria-current])');
    const name = await person.getAttribute('aria-label');
    await person.click();
    await page.waitForURL(url => url.searchParams.has('person'));
    assert.equal(await selector('.cast-network a[aria-current]').getAttribute('aria-label'), name);
    await shot('map');
    await page.goto('/');
    await page.click('[data-album-open]');
    await page.click('[data-step="1"]');
    await selector('[data-print=festival][aria-pressed=true]').waitFor();
    const print = selector('.album-print');
    await print.dispatchEvent('pointerdown', {pointerType:'touch', pointerId:5, isPrimary:true, clientX:245, clientY:72});
    await print.dispatchEvent('pointerup', {pointerType:'touch', pointerId:5, isPrimary:true, clientX:72, clientY:68});
    await selector('[data-print=sakura][aria-pressed=true]').waitFor();
    await shot('album');
    await page.click('#travel-album button[type=submit]');
    const stops = page.locator('.feature-stops button');
    assert.equal(await stops.count(), 2);
    await stops.nth(1).click();
    assert.equal(await stops.nth(1).getAttribute('aria-pressed'), 'true');
    assert.equal(await page.locator('.home-feature .btn-primary').evaluate(link => link.href),
      await page.locator('#home-updated .book-card-read').nth(1).evaluate(link => link.href));
    await shot('feature-stage');
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.click('[data-ticket-open]');
    const ticketMotion = () => selector('#reading-ticket').evaluate(dialog => getComputedStyle(dialog).animationName);
    assert.equal(await ticketMotion(), 'none');
    const ticketTitle = () => page.innerText('[data-ticket-title]');
    const initialPick = await ticketTitle();
    await page.click('[data-ticket-redraw]');
    assert.notEqual(await ticketTitle(), initialPick);
    await page.click('[data-ticket-redraw]');
    assert.equal(await ticketTitle(), initialPick);
    await shot('reading-ticket');
    await page.click('#reading-ticket button[type=submit]');
    await page.emulateMedia({reducedMotion: 'no-preference'});
    await page.click('[data-ticket-open]');
    assert.equal(await ticketMotion(), 'ticket-enter');
    await page.click('#reading-ticket button[type=submit]');
    await page.emulateMedia({reducedMotion: 'reduce'});
    await page.click('#home-preferences summary');
    const genre = selector('#home-preferences input[name=genres]');
    await genre.check();
    const chosen = await genre.inputValue();
    await page.click('#home-preferences button[type=submit]');
    await page.waitForURL(url => url.pathname === '/');
    await selector('#home-preferences input[value="'+chosen+'"][name=genres]:checked').waitFor({state:'attached'});
    await selector('#home-preferences').scrollIntoViewIfNeeded();
    await shot('preferences');

    await page.goto('/books/');
    await page.click('button[data-layout=shelf]');
    await selector('#shelf-results[data-layout=shelf]').waitFor();
    await shot('wood-shelf');
    await page.click('button[data-layout=list]');
    if (!await page.isVisible('#discovery-scope')) await page.click('[data-discovery-filters] summary');
    await page.selectOption('#discovery-scope','title');
    await page.selectOption('#discovery-sort','personal');
    await page.fill('#shelf-search','島嶼');
    await page.click('.discovery-form button[type=submit]');
    await page.waitForURL(url => url.searchParams.get('scope') === 'title');
    await selector('.book-card-title-link').waitFor();
    assert.equal(await page.inputValue('#discovery-sort'),'personal');
    await shot('explore');
    await page.click('[data-ticket-open]');
    assert.equal(await ticketTitle(), '島嶼來信');
    assert(!await page.isVisible('[data-ticket-redraw]'));
    const destination = await selector('#shelf-results .book-card-read').evaluate(link => link.href);
    await page.click('[data-ticket-read]');
    await page.waitForURL(destination);
    await selector('.reading-paper').waitFor();
    await page.goto('/books/'+book+'/chapters/1/');
    await page.click('[data-reader-settings-toggle]');
    await page.selectOption('#reader-tone','sage');
    await page.selectOption('#reader-typeface','rounded');
    await page.reload();
    await selector('[data-reader-tone=sage] .reading-paper').waitFor();
    assert.equal(await page.inputValue('#reader-typeface'),'rounded');
    await selector('.reading-paper').scrollIntoViewIfNeeded();
    await shot('reader');
    await selector('[data-reading-sync-status][data-state=saved]').waitFor({state:'attached'});
    const finish = page.waitForResponse(r => r.url().endsWith('/progress/') && r.request().method() === 'PUT');
    await page.click('[data-reading-finish]');
    assert((await finish).ok());
    await selector('[data-reading-sync-status][data-state=saved]').waitFor({state:'attached'});
    await page.goto('/my/reading/?tab=calendar');
    await selector('.reading-calendar').waitFor();
    await selector('.reading-days a').waitFor();
    await selector('.reading-days a').click();
    await selector('.reading-day li a').waitFor();
    await selector('.reading-calendar').evaluate(node => node.scrollIntoView({block:'start'}));
    await shot('reading-days');
    await page.goto('/my/tasks/');
    await page.click('a[href="?filter=returned"]');
    await selector('.generation-task summary').click();
    await selector('.generation-task details[open] small').waitFor();
    assert.match(await page.innerText('.generation-task'), /島嶼來信/);
    assert.match(await page.innerText('.generation-task h2'), /部分退回/);
    await shot('tasks');
    await page.goto('/my/inbox/');
    await selector('.inbox-entry [name=from]').waitFor();
    assert.match(await page.innerText('.inbox-entry'), /燈塔日記/);
    await shot('updates');
    // The profiles share the fixture account. Clear this page once both have seen the new chapters.
    if (type === webkit) {
      await page.click('.inbox-batch button');
      await selector('.inbox-entries .empty-state').waitFor();
      assert.deepEqual(errors, []);
    }
  } catch(e) {
    console.error(model, page.url(), errors);
    if (screenshots) await page.screenshot({path:screenshots+'/'+model.split(' ')[0]+'-error.png', scale:'css'});
    throw e;
  } finally { await browser.close(); }
}
(async () => {for(const [browser,model] of [[chromium,'Pixel 7'], [webkit,'iPhone 13']]) {
  try { await run(browser,model); } catch (e) { console.error(e); process.exitCode=1; }
}})();
