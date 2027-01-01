'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const http = require('../static/js/http.js');
const stream = require('../static/js/stream.js');
const autosave = require('../static/js/autosave.js');
const bookExport = require('../static/js/book-export.js');

function element() {
  const handlers = new Map();
  return {
    dataset: {}, textContent: '', innerHTML: '', value: '', hidden: true, disabled: false,
    offsetParent: {},
    style: {}, children: [], attributes: {},
    classList: { add() {}, remove() {}, toggle() {}, contains() { return false; } },
    addEventListener(type, callback) {
      handlers.set(type, [...(handlers.get(type) || []), callback]);
    },
    dispatch(type, event = {}) {
      for (const callback of handlers.get(type) || []) callback.call(this, { target: this, ...event });
    },
    focus() { this.focused = true; },
    setAttribute(name, value) { this.attributes[name] = value; },
    getAttribute(name) { return this.attributes[name] || null; },
    hasAttribute(name) { return Object.hasOwn(this.attributes, name); },
    removeAttribute(name) { delete this.attributes[name]; },
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; },
    querySelectorAll(selector) { return this.children.filter(child => selector === '.' + child.className); },
    appendChild(child) { this.children.push(child); child.parent = this; },
    replaceChildren(...children) {
      for (const child of this.children) child.parent = null;
      this.children = [];
      for (const child of children) this.appendChild(child);
    },
    get lastElementChild() { return this.children.at(-1) || null; },
    insertAdjacentElement(position, other) { return other; },
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); },
  };
}

function pageHarness(page, {
  transport, texts = {}, saved = true, chapterList = null, workspace = false,
  entityKind = null, realAutosave = false, exportEnabled = false,
  chapterStatus = 'draft', chapters = null, promptEnabled = false, snapshotFields = [],
  hasChapterCharacters = false, balance = 100, characterRole = 'main', rememberVisits = false,
  titleParts = { bookTitle: '測試作品', chapterDisplayNo: 'Chapter 1', siteName: 'Site' },
  // 編輯體驗測試的選用替身：共用模組、分頁儲存、可中止的請求、手動計時器、額外設定與單選群組。
  assistModule = true, duplicateModule = true, storage = null, abort = false, manualTimers = false,
  config = {}, extraUrls = {}, radios = {},
  // 發布對話框：載入真正的 chapter-publication.js，對話框內的控制項以替身元素對應。
  publication = false,
  // 子選單分頁與瀏覽全文的目錄：由測試提供替身。
  tabs = [], bookToc = null,
  // 「出現的章節」：表單只帶已勾選的章節 id，完整清單在新增用的範本裡。
  pickedChapters = null,
} = {}) {
  const ids = new Map();
  function node(id) {
    if (!ids.has(id)) ids.set(id, element());
    return ids.get(id);
  }
  const dialog = node('book-duplicate-dialog');
  Object.assign(dialog.dataset, {
    bodyText: '另存《{title}》', busyText: '自訂處理狀態', errorText: '自訂連線錯誤',
    saveErrorText: '自訂儲存錯誤', generatingText: '自訂生成中提示',
  });
  const panel = element(), confirm = element(), cancel = element(), error = element();
  confirm.textContent = '自訂複製按鈕';
  dialog.querySelector = selector => ({
    '[role="dialog"]': panel, '[data-duplicate-confirm]': confirm,
    '[data-duplicate-cancel]': cancel, '[data-duplicate-error]': error,
  })[selector] || null;
  dialog.contains = target => [dialog, panel, confirm, cancel, error].includes(target);
  const button = node('duplicate-book-btn');
  Object.assign(button.dataset, { duplicateUrl: '/api/books/1/duplicate/', bookTitle: '測試作品' });
  button.closest = selector => selector === '[data-book-duplicate]' ? button : null;
  const list = element(), hint = element(), model = element();
  Object.assign(list.dataset, { savingText: '自訂儲存中', savedText: '自訂已儲存', errorText: '自訂排序錯誤' });
  model.value = '1';
  Object.assign(model.dataset, { rate: '3', name: 'Test model' });
  node('book-title').value = titleParts.bookTitle;
  node('current-no').textContent = titleParts.chapterDisplayNo;
  const promptGlobal = element(), promptChapter = element();
  const promptGlobalButton = element(), promptChapterButton = element();
  let composerOptions, composerDescriptor, ideaOptions, ideaDescriptor;
  [promptGlobal, promptChapter].forEach((block, index) => {
    const rows = element();
    block.querySelector = selector => selector === '[data-detail-ai]'
      ? [promptGlobalButton, promptChapterButton][index]
      : selector === '[data-detail-rows]' ? rows : null;
  });
  let entity;
  if (entityKind) {
    const kind = entityKind;
    const forms = element(), form = element(), items = element(), item = element();
    const fieldNames = ['name', 'summary', 'profile'].concat(kind === 'character' ? ['ai_notes'] : []);
    const fields = Object.fromEntries(fieldNames.map(name => {
      const field = element();
      field.dataset.field = name;
      field.value = name === 'name' ? '原名稱' : '';
      return [name, field];
    }));
    form.dataset[kind + 'Form'] = item.dataset[kind + 'Item'] = '1';
    if (kind === 'character') form.dataset.characterRole = characterRole;
    items.dataset[kind + 'List'] = kind === 'character' ? 'main' : 'prop';
    forms.appendChild(form);
    items.appendChild(item);
    const remove = element(), note = element(), block = element(), picks = element(), choice = element();
    const aiButton = element(), aiRows = element();
    block.querySelector = selector => ({ '[data-detail-ai]': aiButton, '[data-detail-rows]': aiRows })[selector] || null;
    choice.value = '7';
    choice.checked = true;
    choice.hasAttribute = name => name === 'data-chapter-pick';
    picks.querySelectorAll = selector => selector === '[data-chapter-pick]' ? [choice] : [];
    form.querySelector = selector => fields[(selector.match(/^\[data-field="(\w+)"\]$/) || [])[1]] || ({
      ['[data-' + kind + '-delete]']: remove,
      ['[data-' + kind + '-note]']: note,
      ['[data-detail-block="' + kind + '"]']: block,
      '[data-chapter-picks]': picks,
    })[selector] || null;
    form.querySelectorAll = selector => selector.startsWith('[data-field=') ? Object.values(fields) : [];
    forms.querySelectorAll = selector => selector === '[data-' + kind + '-form]'
      || selector === '[data-' + kind + '-form="1"]' ? forms.children : [];
    if (pickedChapters !== null) {
      const source = { querySelectorAll: () => [], cloneNode: () => {
        const boxes = ['7', '8', '9'].map(value => ({ value, defaultChecked: true }));
        return { boxes, querySelectorAll: () => boxes };
      } };
      const slot = element(), find = form.querySelector;
      slot.dataset.chapterPicksSelected = pickedChapters;
      slot.parentNode = { replaceChild(list) { form.filledPicks = list.boxes; } };
      form.querySelector = selector => selector === '[data-chapter-picks-selected]' ? slot : find(selector);
      node(kind + '-form-template').content = { querySelector: () => source, querySelectorAll: () => [] };
    }
    const itemName = element(), itemSummary = element();
    item.querySelector = selector => ({
      ['[data-' + kind + '-name]']: itemName,
      ['[data-' + kind + '-sub]']: itemSummary,
    })[selector] || null;
    const deleteDialog = node(kind + '-delete-dialog'), deleteBody = element();
    deleteDialog.querySelector = () => deleteBody;
    entity = {
      forms, form, fields, items, item, note, block, picks, choice, aiButton,
      remove() {
        remove.dispatch('click');
        deleteDialog.dispatch('click', {
          target: { hasAttribute: name => name === 'data-' + kind + '-delete-confirm' },
        });
      },
      queryAll(selector) {
        if (selector === '[data-' + kind + '-forms]') return [forms];
        if (selector === '[data-' + kind + '-list]') return [items];
        if (selector === '[data-' + kind + '-form]' || selector === '[data-' + kind + '-form="1"]') return forms.children;
        if (selector === '[data-' + kind + '-item]' || selector === '[data-' + kind + '-item="1"]') return items.children;
        return [];
      },
    };
  }
  const workspaceGrid = element(), workspaceShell = element();
  const visitTabs = rememberVisits ? ['write', 'characters'].map(tab => {
    const link = element(); link.dataset.tabLink = tab; link.setAttribute('href', '/workspace/?tab=' + tab); return link;
  }) : tabs;
  const exportForm = exportEnabled ? element() : null;
  const exportHooks = { prepare: null };
  const exportButton = element(), exportError = element(), downloads = [], blobs = [];
  const exportDisclosure = element(), exportTrigger = element();
  exportDisclosure.open = false;
  if (exportForm) {
    Object.assign(exportForm.dataset, {
      busyText: '準備中', errorText: '下載失敗', saveErrorText: '尚未儲存', generatingText: '生成中不可下載',
    });
    exportForm.setAttribute('action', '/my/books/1/export/');
    exportForm.closest = selector => selector === '[data-export-disclosure]' ? exportDisclosure : null;
    exportForm.querySelector = selector => ({
      '[data-export-submit]': exportButton, '[data-export-error]': exportError,
      'select[name="format"]': node('book-export-format'),
    })[selector];
    exportDisclosure.querySelector = selector => selector === 'summary' ? exportTrigger : null;
    exportDisclosure.contains = target => {
      for (let current = target; current; current = current.parent) {
        if ([exportDisclosure, exportTrigger, exportForm, exportButton,
          exportError, node('book-export-format')].includes(current)) return true;
      }
      return false;
    };
    exportButton.textContent = '下載稿件';
    node('book-export-format').value = 'txt';
  }
  let publicationParts = null;
  if (publication) {
    const publicationDialog = node('chapter-publication-dialog');
    Object.assign(publicationDialog.dataset, {
      loading: '載入中', failed: '發布失敗', saveFailed: '先儲存', busy: '生成中', empty: '沒有內容',
      success: '已發布此版本', unchanged: '此稿件已發布', ready: '確認發布', submitting: '正在發布',
      scheduled: '已排程於 {at}', scheduleCancelled: '已取消排程',
    });
    publicationParts = Object.fromEntries(['confirm', 'submit', 'status', 'title', 'content', 'schedule-at',
      'schedule', 'cancel-schedule', 'scheduled', 'close'].map(name => [name, element()]));
    publicationDialog.querySelector = selector =>
      publicationParts[(selector.match(/^\[data-publication-([\w-]+)\]$/) || [])[1]] || null;
  }
  workspaceGrid.dataset.tab = 'write';
  node('workspace-save-status').parentElement = element();
  node('studio-data').textContent = JSON.stringify({
    csrf: 'test-token', userId: 123, bookId: 1, aiInstructionLimit: 12000,
    workspaceVisitUrl: rememberVisits ? '/api/books/1/workspace-visit/' : null,
    chapterStatus, defaultChars: 2000, chapterId: 7, balance,
    hasChapterCharacters, characterAiNotesEstimateChars: 1000,
    ...titleParts,
    chapterWords: 0, chapters: chapters || (workspace ? [{ id: 7, url: '/current-chapter/' }] : []),
    ...config,
    urls: { ...extraUrls, book: '/api/books/1/', duplicate_book: button.dataset.duplicateUrl,
      chapter: '/api/books/1/chapters/7/',
      bookPromptSuggestions: '/api/books/1/prompt-suggestions/',
      promptSuggestions: '/api/books/1/chapters/7/prompt-suggestions/',
      promptIdeas: '/api/books/1/prompt-ideas/',
      character: '/api/books/1/characters/{id}/', prop: '/api/books/1/props/{id}/',
      characterProfileSuggestions: '/characters/{id}/suggest/', propProfileSuggestions: '/props/{id}/suggest/',
      generations: '/api/books/1/generations/', chapterOrder: '/api/books/1/order/' },
    texts: {
      estimateValue: '預計扣除 {n} 點；再確認 {n} 點', rateUnit: '點／千字',
      generateBtn: '生成 {cost} 點', regen: '重寫 {cost} 點',
      generationCostEstimate: '上限 {total} 點，正文 {body}、註記 {notes}',
      generationCosts: '實扣 {total} 點，正文 {body}、註記 {notes}',
      characterAiNotesCostHint: '註記最多 {n} 點', characterAiNotesNoCost: '不執行註記模型',
      generatingNote: '正在由 {model} 撰寫，使用 {model}', generatingBtn: '自訂生成中',
      errGenerate: '自訂生成錯誤', errStream: '自訂串流錯誤',
      characterDeleteBody: '刪除 {name}', propDeleteBody: '刪除 {name}',
      aiTargetGlobal: '全局 · {title}', aiTargetChapter: '{number} · {title}',
      aiTargetCharacter: '角色 · {name}', aiTargetProp: '物件 · {name}',
      statusGenerating: '生成中', statusDone: '已完成', wordsSuffix: '字', ...texts,
    },
  });
  const documentEvents = element();
  const windowEvents = element();
  const document = {
    title: titleParts.bookTitle + '・' + titleParts.chapterDisplayNo + ' — ' + titleParts.siteName,
    body: element(),
    createElement(tag) {
      const created = element();
      if (tag === 'a') {
        created.closest = selector => selector === 'a[href]' ? created : null;
        created.click = () => {
          downloads.push({ href: created.href, filename: created.download });
          documentEvents.dispatch('click', { target: created });
        };
      }
      return created;
    },
    getElementById: id => page === 'library' && id !== 'book-duplicate-dialog' && id !== 'book-duplicate-body' ? null : node(id),
    querySelector(selector) {
      return ({
        '[data-book-list]': list, '[data-book-order-hint]': hint,
        'input[name="model"]:checked': model,
        '[data-chapter-list]': chapterList,
        '[data-current-ch-no]': node('current-no'),
        '.studio-grid': workspace ? workspaceGrid : null,
        '.workspace-shell': workspace ? workspaceShell : null,
        '[data-book-export]': exportForm, '[data-book-toc]': bookToc,
        '[data-tab-panel="settings"] [data-detail-block="global"]': promptEnabled ? promptGlobal : null,
        '[data-view-panel="prompt"] [data-detail-block="chapter"]': promptEnabled ? promptChapter : null,
      })[selector] || (entity && entity.queryAll(selector)[0]) || null;
    },
    querySelectorAll: selector => selector === '[data-tab-link]' ? visitTabs
      : selector.includes('[data-detail-label-input]') ? snapshotFields
      : radios[(selector.match(/^input\[name="([\w-]+)"\]$/) || [])[1]]
        ? radios[(selector.match(/^input\[name="([\w-]+)"\]$/) || [])[1]]
      : selector === 'input[name="model"]' ? [model]
      : entity ? entity.queryAll(selector) : [],
    addEventListener: (...args) => documentEvents.addEventListener(...args),
  };
  for (const target of [exportTrigger, exportButton, node('book-export-format')]) {
    target.focus = function () { this.focused = true; document.activeElement = this; };
  }
  for (const target of [exportButton, node('book-export-format')]) {
    let disabled = false;
    Object.defineProperty(target, 'disabled', {
      get: () => disabled,
      set(value) {
        disabled = value;
        if (value && document.activeElement === target) document.activeElement = document.body;
      },
    });
  }
  const requests = [];
  const pendingTimers = [];
  let reloads = 0;
  let coordinatorOptions, coordinator;
  const timers = new Map();
  let nextTimer = 0;
  let nextUuid = 0;
  const window = {
    showInsufficientDialog(value) { this.insufficientBalance = value; },
    crypto: { randomUUID() { return '11111111-1111-4111-8111-' + String(++nextUuid).padStart(12, '0'); } },
    location: { href: '/original/', reload() { reloads += 1; } },
    ...(storage ? { sessionStorage: {
      getItem: key => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => { storage.set(key, String(value)); },
      removeItem: key => { storage.delete(key); },
    } } : {}),
    ...(abort ? { AbortController } : {}),
    addEventListener: (...args) => windowEvents.addEventListener(...args),
    URL: { createObjectURL(blob) { blobs.push(blob); return 'blob:manuscript'; }, revokeObjectURL() {} },
    Texere: {
      bookExport: exportHooks,
      ...(duplicateModule ? { bookDuplicate: require('../static/js/book-duplicate.js') } : {}),
      // 此整合測試替身只保留排序儲存介面；可存取控制與回滾由獨立行為測試覆蓋。
      studioAccessibility: {
        bindLabels() {},
        bindOrder(container, selector, save) {
          if (container) container.drop = () => save(Array.from(container.querySelectorAll(selector)));
        },
      },
      promptComposer: { create(options) {
        composerOptions = options;
        return {
          open(descriptor) { composerDescriptor = descriptor; options.onOpen(descriptor); },
          isBusy() { return false; }, getText() { return node('ai-fill-input').value; },
          insertText(text) { node('ai-fill-input').value += '\n\n' + text; return { ok: true }; },
        };
      } },
      ideaPanel: { create(options) {
        ideaOptions = options;
        return { open(descriptor) { ideaDescriptor = descriptor; }, close() {}, setBusy() {} };
      } },
      http: {
        ...http,
        createClient: options => http.createClient({
          ...options,
          fetch(url, init) {
            requests.push({ url, init });
            return transport ? transport(url, init) : Promise.resolve(new Response('{}'));
          },
        }),
      },
      autosave: {
        inOrder: autosave.inOrder,
        createCoordinator(request, options) {
          coordinatorOptions = options;
          if (entity || realAutosave) {
            coordinator = autosave.createCoordinator(request, {
              ...options,
              setTimeout(callback) { const id = ++nextTimer; timers.set(id, callback); return id; },
              clearTimeout(id) { timers.delete(id); },
            });
            return coordinator;
          }
          return { request, flush: () => Promise.resolve(saved),
            debounce(key, callback) { callback(); }, cancel() {} };
        },
      },
      ...(assistModule ? { formAssist: require('../static/js/form-assist.js') } : {}),
      ...(publication ? { chapterPublication: require('../static/js/chapter-publication.js') } : {}),
      stream,
      details: { createEditor: options => ({
        bind(binding) {
          if (entity && binding.block === entity.block) {
            entity.editDetails = rows => options.debounce(binding.key, () => binding.save(rows));
          }
        },
        regrow() {}, rows() { return []; },
      }) },
    },
    makeSortable(container, selector, callback) { container.drop = callback; },
  };
  if (publication) node('chapter-publication-dialog').ownerDocument = document;
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js', page + '.js'), 'utf8'), {
    window, document, URL, history: undefined,
    setTimeout(callback, delay) { if (manualTimers) pendingTimers.push({ callback, delay }); },
    clearTimeout() {},
  });
  // 和瀏覽器一樣，共用的 book-export.js 在頁面腳本之後掛上匯出面板，下載前呼叫工作台設定的 prepare。
  if (exportForm) {
    exportForm.ownerDocument = document;
    bookExport.mount(exportForm, {
      prepare: form => (exportHooks.prepare ? exportHooks.prepare(form) : ''),
      request: window.Texere.http.createClient({}),
      window,
    });
  }
  function openDuplicate() {
    if (page === 'library') list.dispatch('click', { target: button });
    else button.dispatch('click');
  }
  return { node, dialog, confirm, cancel, error, list, hint, model, window, document, requests, openDuplicate,
    promptGlobalButton, promptChapterButton, visitTabs,
    promptOptions: () => composerOptions, promptDescriptor: () => composerDescriptor,
    ideaOptions: () => ideaOptions, ideaDescriptor: () => ideaDescriptor,
    submitPrompt: text => composerOptions.onSubmit(text, composerDescriptor),
    entity, flush: () => coordinator.flush(),
    exportForm, exportButton, exportError, exportDisclosure, exportTrigger, downloads, blobs,
    request: (...args) => coordinator.request(...args),
    runTimers: () => Array.from(timers.values()).forEach(callback => callback()),
    emitSaveState: state => coordinatorOptions.onStateChange(state),
    dispatchDocument: (event, details) => documentEvents.dispatch(event, details),
    dispatchWindow: (event, details) => windowEvents.dispatch(event, details),
    retrySuccess: (url, payload, data) => coordinatorOptions.onRetrySuccess('PATCH', url, payload, new Response(JSON.stringify(data))),
    publicationPart: name => publicationParts[name],
    pendingTimers, reloads: () => reloads };
}

const settled = () => new Promise(setImmediate);

test('ideas integration pins retries, waits for saved settings and sends separate new refresh UUIDs', async () => {
  const page = pageHarness('studio', {
    promptEnabled: true,
    transport: () => Promise.resolve(new Response(JSON.stringify({ status: 'ready',
      ideas: [], balance: 87, cost: 13, cached: true, context_version: 'a'.repeat(64),
    }), { status: 200 })),
  });
  page.promptChapterButton.dispatch('click');
  const options = page.ideaOptions(), descriptor = page.ideaDescriptor();
  const first = options.newRequestKey(), second = options.newRequestKey();
  assert.notEqual(first, second);
  assert.match(first, /^[0-9a-f-]{36}$/);
  const result = await options.request({ descriptor, prompt: '原先要求😀\n',
    requestKey: first, attemptKey: second, contextVersion: 'b'.repeat(64) });
  assert.equal(result.ok, true);
  assert.equal(result.contextVersion, 'a'.repeat(64));
  assert.equal(result.cached, true);
  const request = page.requests.find(r => r.url.endsWith('/prompt-ideas/'));
  assert.equal(request.init.method, 'POST');
  assert.equal(request.init.headers['X-CSRFToken'], 'test-token');
  assert.deepEqual(JSON.parse(request.init.body), {
    scope: 'chapter', resource_id: 7, instruction: '原先要求😀\n',
    request_key: first, attempt_key: second, context_version: 'b'.repeat(64),
  });
  const unsaved = pageHarness('studio', { promptEnabled: true, saved: false,
    texts: { saveFailed: '還有未儲存設定' } });
  unsaved.promptGlobalButton.dispatch('click');
  const failed = await unsaved.ideaOptions().request({ descriptor: unsaved.ideaDescriptor(),
    prompt: '原稿', requestKey: 'auto' });
  assert.equal(failed.error, '還有未儲存設定');
  assert.equal(unsaved.requests.length, 0);
});

test('a pending ideas request does not block final fill or change its author instruction', async () => {
  let finishIdeas;
  const page = pageHarness('studio', { promptEnabled: true, realAutosave: true,
    transport: url => url.endsWith('/prompt-ideas/') ? new Promise(resolve => { finishIdeas = resolve; })
      : Promise.resolve(new Response(JSON.stringify({ details: [], supplement: '完成', balance: 80, note: '完成' }), { status: 201 })),
  });
  page.promptChapterButton.dispatch('click');
  const pending = page.ideaOptions().request({ descriptor: page.ideaDescriptor(), prompt: '', requestKey: 'auto' });
  await settled();
  const filled = await page.submitPrompt('作者先寫好的構想\n保留原稿');
  assert.equal(filled.ok, true);
  const request = page.requests.find(r => r.url.endsWith('/prompt-suggestions/'));
  assert.equal(JSON.parse(request.init.body).instruction, '作者先寫好的構想\n保留原稿');
  finishIdeas(new Response(JSON.stringify({ status: 'ready', ideas: [], balance: 75, cost: 5 }), { status: 201 }));
  await pending;
});

test('changing only a detail label produces a new story snapshot for stale ideas detection', () => {
  const label = element(); label.value = '舊欄位';
  const page = pageHarness('studio', { promptEnabled: true, snapshotFields: [label] });
  page.promptGlobalButton.dispatch('click');
  const snapshot = page.ideaDescriptor().snapshotKey;
  label.value = '新欄位';
  page.promptGlobalButton.dispatch('click');
  assert.notEqual(page.ideaDescriptor().snapshotKey, snapshot);
});

test('all four prompt-fill controls identify the correct draft and preserve full instructions', async () => {
  for (const kind of ['global', 'chapter', 'character', 'prop']) {
    const page = pageHarness('studio', {
      promptEnabled: true,
      entityKind: ['character', 'prop'].includes(kind) ? kind : null,
      transport: () => Promise.resolve(new Response(JSON.stringify({
        details: [], supplement: '補完內容', balance: 90, note: '完成',
      }), { status: 201 })),
    });
    page.node('chapter-title').textContent = '章節名稱';
    const button = kind === 'global' ? page.promptGlobalButton
      : kind === 'chapter' ? page.promptChapterButton : page.entity.aiButton;
    button.dispatch('click');
    const descriptor = page.promptDescriptor();
    assert.equal(descriptor.key, kind === 'global' ? 'global' : kind + ':' + (kind === 'chapter' ? 7 : 1));
    assert.equal(descriptor.scope, kind);
    assert.equal(descriptor.resourceId, kind === 'chapter' ? 7 : 1);
    assert.equal(page.ideaDescriptor(), descriptor);
    assert.ok(descriptor.context.includes(kind === 'global' ? '測試作品' : kind === 'chapter' ? '章節名稱' : '原名稱'));
    assert.equal(page.promptOptions().userId, 123);
    assert.equal(page.promptOptions().bookId, 1);
    assert.equal(page.promptOptions().maxChars, 12000);
    const instruction = '\n' + '想法😀\n'.repeat(1800) + '  ';
    const result = await page.submitPrompt(instruction);
    assert.equal(result.ok, true);
    const request = page.requests.find(item => item.init.method === 'POST');
    assert.equal(JSON.parse(request.init.body).instruction, instruction);
    assert.equal(request.url, descriptor.target.url);
  }
});

test('prompt-fill waits for earlier autosaves and blocks submission when a save fails', async () => {
  for (const saved of [true, false]) {
    const page = pageHarness('studio', { promptEnabled: true, saved,
      texts: { saveFailed: '請先儲存設定' },
      transport: () => Promise.resolve(new Response(JSON.stringify({ details: [], balance: 90 }))),
    });
    page.promptChapterButton.dispatch('click');
    const result = await page.submitPrompt('完整要求');
    assert.equal(result.ok, saved);
    assert.equal(page.requests.filter(item => item.init.method === 'POST').length, saved ? 1 : 0);
    if (!saved) assert.equal(result.error, '請先儲存設定');
  }
});

test('an in-flight settings save completes before any paid prompt-fill POST starts', async () => {
  let resolveSave;
  const pendingSave = new Promise(resolve => { resolveSave = resolve; });
  const page = pageHarness('studio', { promptEnabled: true, realAutosave: true,
    transport: (url, init) => init.method === 'PATCH' ? pendingSave : Promise.resolve(
      new Response(JSON.stringify({ details: [], balance: 90 })),
    ),
  });
  page.request('PATCH', '/api/books/1/chapters/7/', { prompt: '先前的編輯' });
  page.promptChapterButton.dispatch('click');
  const submission = page.submitPrompt('補完最新設定');
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH']);
  resolveSave(new Response('{}'));
  assert.equal((await submission).ok, true);
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH', 'POST']);
});

test('credit and provider failures return inline errors without treating the prompt as consumed', async () => {
  for (const status of [402, 502]) {
    const page = pageHarness('studio', { promptEnabled: true, transport: () => Promise.resolve(
      new Response(JSON.stringify({ error: { message: '保留草稿再重試', balance: 0 } }), { status }),
    ) });
    page.promptChapterButton.dispatch('click');
    const result = await page.submitPrompt('不要丟失這段構想');
    assert.equal(result.ok, false);
    assert.equal(result.error, '保留草稿再重試');
  }
});

test('a paid successful prompt fill is consumed even when updating the screen fails', async () => {
  const page = pageHarness('studio', { promptEnabled: true,
    texts: { aiFillReload: '已存好，請重新整理讀取結果' },
    transport: () => Promise.resolve(new Response(JSON.stringify({
      details: [{ label: '情節', value: '已儲存的補完結果' }], balance: 90,
    }), { status: 201 })),
  });
  page.promptChapterButton.dispatch('click');
  // 測試替身不提供 createRow，模擬 DOM 套用失敗。
  const result = await page.submitPrompt('已成功的構想');
  assert.equal(result.ok, true);
  assert.equal(page.node('suggest-note').textContent, '已存好，請重新整理讀取結果');
  assert.equal(page.node('suggest-note').hidden, false);
  assert.equal(page.requests.length, 1);
});

test('chapter deletion keeps its confirmation open during the pending request and releases it after failure', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', {
    transport: (url, init) => init.method === 'DELETE' ? pending : Promise.resolve(new Response('{}')),
  });
  const dialog = page.node('delete-dialog');
  page.node('delete-chapter-btn').dispatch('click');
  page.node('delete-confirm-btn').dispatch('click');
  await settled();
  page.dispatchDocument('keydown', { key: 'Escape' });
  assert.equal(dialog.hidden, false);
  assert.equal(page.node('delete-confirm-btn').disabled, true);
  finish(new Response('{}', { status: 503 }));
  await settled();
  assert.equal(dialog.hidden, true);
  assert.equal(page.node('delete-confirm-btn').disabled, false);
});

test('the balance dialog fills repeated placeholders in configured copy and preserves blank copy', () => {
  const dialog = element(), body = element();
  const window = {};
  const document = {
    getElementById: id => id === 'insufficient-dialog' ? dialog : body,
    querySelector: () => null,
  };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/site.js'), 'utf8'), { window, document });
  body.dataset.template = '目前 {balance} 點，可用 {balance} 點';
  window.showInsufficientDialog(73);
  assert.equal(body.textContent, '目前 73 點，可用 73 點');
  assert.equal(dialog.hidden, false);
  body.dataset.template = '';
  window.showInsufficientDialog(73);
  assert.equal(body.textContent, '');
});

test('studio applies configured estimate templates on load and model changes, including an empty template', async () => {
  const page = pageHarness('studio');
  assert.equal(page.node('est-line').textContent, '預計扣除 6 點；再確認 6 點');
  page.model.dataset.rate = '5';
  page.model.dispatch('change');
  await settled();
  assert.equal(page.node('est-line').textContent, '預計扣除 10 點；再確認 10 點');
  const blank = pageHarness('studio', { texts: { estimateValue: '' } });
  assert.equal(blank.node('est-line').textContent, '');
});

test('generation estimate includes one notes cap only for an appearing role and updates after selection and deletion', async () => {
  const page = pageHarness('studio', { entityKind: 'character' });
  assert.equal(page.node('est-line').textContent, '預計扣除 9 點；再確認 9 點');
  assert.equal(page.node('generation-estimate-breakdown').textContent, '上限 9 點，正文 6、註記 3');
  page.entity.choice.value = '8';
  page.entity.picks.dispatch('change', { target: page.entity.choice });
  assert.equal(page.node('est-line').textContent, '預計扣除 6 點；再確認 6 點');
  assert.equal(page.node('character-ai-notes-cost-hint').textContent, '不執行註記模型');
  page.entity.choice.checked = false;
  page.entity.picks.dispatch('change', { target: page.entity.choice });
  assert.equal(page.node('est-line').textContent, '預計扣除 9 點；再確認 9 點');
  page.entity.remove();
  await settled();
  assert.equal(page.node('est-line').textContent, '預計扣除 6 點；再確認 6 點');
  const lead = pageHarness('studio', { entityKind: 'character', characterRole: 'lead' });
  lead.entity.choice.value = '8';
  lead.entity.picks.dispatch('change', { target: lead.entity.choice });
  assert.equal(lead.node('est-line').textContent, '預計扣除 9 點；再確認 9 點');
});

test('generation waits for saved settings and lets the server decide credit eligibility despite a stale local balance', async () => {
  let finishSave;
  const page = pageHarness('studio', { realAutosave: true, balance: 0, transport: (url, init) => init.method === 'PATCH'
    ? new Promise(resolve => { finishSave = resolve; })
    : Promise.resolve(new Response(JSON.stringify({ error: { code: 'insufficient_credits', balance: 7 } }), {
      status: 402, headers: { 'Content-Type': 'application/json' },
    })) });
  page.request('PATCH', '/api/books/1/', { global_prompt: '新設定' });
  page.node('generate-btn').dispatch('click');
  page.node('generate-btn').dispatch('click');
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH']);
  finishSave(new Response('{}'));
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH', 'POST']);
  assert.equal(page.window.insufficientBalance, 7);
});

test('SSE completion and partial failure display total and separate body and notes costs while preserving original copy rules', async () => {
  for (const failure of [false, true]) {
    const event = failure
      ? { error: '模型中斷，片段已付費', status: 'done', cost: 2, chapter_cost: 2, character_ai_notes_cost: 0, balance: 98 }
      : { done: true, words: 3, model: 'Test model', cost: 8, chapter_cost: 5, character_ai_notes_cost: 3, balance: 92 };
    const page = pageHarness('studio', { transport: () => Promise.resolve(eventResponse([event])) });
    page.node('chapter-content').innerHTML = '<p>原稿</p>';
    page.node('generate-btn').dispatch('click');
    await settled();
    assert.equal(page.node('generation-cost-status').hidden, false);
    assert.equal(page.node('generation-cost-status').textContent, failure ? '實扣 2 點，正文 2、註記 0' : '實扣 8 點，正文 5、註記 3');
    if (failure) assert.equal(page.node('chapter-content').innerHTML, '<p>原稿</p>');
  }
  const blank = pageHarness('studio', { texts: { generationCosts: '' }, transport: () => Promise.resolve(eventResponse([
    { done: true, words: 3, model: 'Test model', cost: 5, chapter_cost: 5, character_ai_notes_cost: 0, balance: 95 },
  ])) });
  blank.node('generate-btn').dispatch('click');
  await settled();
  assert.equal(blank.node('generation-cost-status').textContent, '');
});

test('library order status uses configured text without replacing intentionally blank values', async () => {
  for (const blank of [false, true]) {
    const page = pageHarness('library');
    if (blank) Object.assign(page.list.dataset, { savingText: '', savedText: '' });
    page.list.drop([]);
    assert.equal(page.hint.textContent, blank ? '' : '自訂儲存中');
    await settled();
    assert.equal(page.hint.textContent, blank ? '' : '自訂已儲存');
  }
});

test('library order errors preserve configured blank text for HTTP and network failures', async () => {
  for (const network of [false, true]) {
    const page = pageHarness('library', {
      transport: () => network ? Promise.reject(new TypeError('Failed to fetch'))
        : Promise.resolve(new Response('{}', { status: 500 })),
    });
    page.list.dataset.errorText = '';
    page.list.drop([]);
    await settled();
    assert.equal(page.hint.textContent, '');
  }
});

for (const name of ['library', 'studio']) {
  test(name + ' duplicate uses configurable failure text and never exposes raw browser errors', async () => {
    const scenarios = [
      { transport: () => Promise.reject(new TypeError('Failed to fetch')), expected: '自訂連線錯誤' },
      { transport: () => Promise.resolve(new Response('<html>Forbidden</html>', { status: 403 })), expected: '自訂連線錯誤' },
      { transport: () => Promise.resolve(new Response('{"error":{"message":"伺服器自訂文案"}}', { status: 400 })), expected: '伺服器自訂文案' },
      { transport: () => Promise.resolve(new Response('{"error":{"message":""}}', { status: 400 })), expected: '' },
    ];
    for (const scenario of scenarios) {
      const page = pageHarness(name, scenario);
      page.openDuplicate();
      assert.equal(page.node('book-duplicate-body').textContent, '另存《測試作品》');
      page.confirm.dispatch('click');
      assert.equal(page.confirm.textContent, '自訂處理狀態');
      await settled();
      assert.equal(page.error.textContent, scenario.expected);
      assert.equal(page.error.hidden, false);
      assert.equal(page.confirm.disabled, false);
      assert.equal(page.cancel.disabled, false);
      assert.equal(page.confirm.textContent, '自訂複製按鈕');
      assert.equal(page.window.location.href, '/original/');
    }
  });

  test(name + ' duplicate still navigates to the created book on success', async () => {
    const page = pageHarness(name, {
      transport: () => Promise.resolve(new Response('{"url":"/books/copy/"}', { status: 201 })),
    });
    page.openDuplicate();
    page.confirm.dispatch('click');
    await settled();
    assert.equal(page.window.location.href, '/books/copy/');
  });
}

test('an older page that lacks the duplicate module still saves edits and the shelf order', async () => {
  // 部署途中或切回上一版時，舊頁面會配到新腳本；少一個模組不能讓整頁停擺、修改默默消失。
  const studio = pageHarness('studio', { duplicateModule: false });
  studio.node('book-title').value = '改過的書名';
  studio.node('book-title').dispatch('input');
  await settled();
  const write = studio.requests.find(request => request.init.method === 'PATCH');
  assert.equal(write.url, '/api/books/1/');
  assert.equal(JSON.parse(write.init.body).title, '改過的書名');
  const library = pageHarness('library', { duplicateModule: false });
  library.list.drop([]);
  await settled();
  assert.equal(library.hint.textContent, '自訂已儲存');
});

test('studio blocks duplication when autosave fails and shows the configured save message', async () => {
  const page = pageHarness('studio', { saved: false });
  page.openDuplicate();
  page.confirm.dispatch('click');
  await settled();
  assert.equal(page.error.textContent, '自訂儲存錯誤');
  assert.equal(page.confirm.disabled, false);
  assert.equal(page.requests.length, 0);
});

function eventResponse(events) {
  return new Response(events.map(event => 'data: ' + JSON.stringify(event) + '\n\n').join(''), {
    headers: { 'Content-Type': 'text/event-stream' },
  });
}

test('studio preserves blank JSON and SSE error messages while restoring the previous chapter', async () => {
  for (const sse of [false, true]) {
    const page = pageHarness('studio', {
      transport: () => Promise.resolve(sse
        ? eventResponse([{ error: '', status: 'done' }])
        : new Response('{"error":{"message":""}}', { status: 400, headers: { 'Content-Type': 'application/json' } })),
    });
    page.node('chapter-content').innerHTML = '<p>原有內容</p>';
    page.node('chapter-meta').textContent = '原有資訊';
    page.node('generate-btn').dispatch('click');
    await settled();
    assert.equal(page.node('gen-error').textContent, '');
    assert.equal(page.node('chapter-content').innerHTML, '<p>原有內容</p>');
    assert.equal(page.node('chapter-meta').textContent, '原有資訊');
    assert.equal(page.node('generate-btn').disabled, false);
    assert.equal(page.node('edit-content-btn').disabled, false);
  }
});

test('a repetition stop replaces the streamed loop with the draft the server kept', async () => {
  const page = pageHarness('studio', {
    transport: () => Promise.resolve(eventResponse([
      { delta: '保留的前文' },
      { delta: '嗯啊嗯啊嗯啊嗯啊' },
      { error: '模型一直重複同一段文字，已自動停止。', status: 'draft', content: '保留的前文嗯啊',
        cost: 1, chapter_cost: 1, character_ai_notes_cost: 0, balance: 99 },
    ])),
  });
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  assert.equal(page.node('gen-error').textContent, '模型一直重複同一段文字，已自動停止。');
  // 畫面與編輯器都要換成伺服器保存的草稿，之後編輯才不會把重複的文字存回去。
  assert.equal(page.node('content-editor').value, '保留的前文嗯啊');
  assert.equal(page.node('generate-btn').disabled, false);
});

test('streamed paragraphs that did not change keep their elements, and a shorter kept draft drops the rest', async () => {
  let stream;
  const page = pageHarness('studio', { transport: () => Promise.resolve(new Response(new ReadableStream({
    start(controller) { stream = controller; },
  }), { headers: { 'Content-Type': 'text/event-stream' } })) });
  const send = event => { stream.enqueue(new TextEncoder().encode('data: ' + JSON.stringify(event) + '\n\n')); };
  page.window.requestAnimationFrame = callback => { queueMicrotask(callback); return 1; };
  const content = page.node('chapter-content');
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  send({ delta: '第一段\n\n第二' });
  await settled(); await settled();
  const [first, second] = content.children;
  assert.deepEqual(content.children.map(p => p.textContent), ['第一段', '第二']);
  send({ delta: '段\n第三段' });
  await settled(); await settled();
  assert.deepEqual(content.children.map(p => p.textContent), ['第一段', '第二段', '第三段']);
  assert.equal(content.children[0], first, 'a finished paragraph keeps its element, so a text selection in it survives');
  assert.equal(content.children[1], second);
  assert.deepEqual(content.children.map(p => p.dataset.paraIndex), ['0', '1', '2']);
  send({ error: '已自動停止', status: 'draft', content: '第一段', balance: 99 });
  await settled(); await settled();
  assert.deepEqual(content.children.map(p => p.textContent), ['第一段']);
  assert.equal(page.node('content-editor').value, '第一段');
});

test('streaming 500 paragraphs never rescans previous paragraphs or copies each partial draft to the editor', async () => {
  const deltas = Array.from({ length: 500 }, (_, i) => ({ delta: '第' + i + '段：海風吹過港口。今天我們去看燈塔。\n' }));
  const page = pageHarness('studio', {
    transport: () => Promise.resolve(eventResponse([...deltas, { done: true, words: 2500, model: 'demo' }])),
  });
  let reads = 0, writes = 0, value = '';
  const create = page.document.createElement;
  page.document.createElement = tag => {
    const el = create(tag);
    if (tag === 'p') {
      let text = '';
      Object.defineProperty(el, 'textContent', {
        get() { reads += 1; return text; }, set(v) { text = v; },
      });
    }
    return el;
  };
  Object.defineProperty(page.node('content-editor'), 'value', {
    get() { return value; }, set(v) { writes += 1; value = v; },
  });
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  assert.equal(page.node('chapter-content').children.length, deltas.length);
  assert.equal(reads, 0);
  assert.equal(writes, 1);
  assert.equal(value, deltas.map(event => event.delta).join(''));
});

test('streaming preserves split indentation and inline spaces, skips blank lines and ignores late deltas', async () => {
  const chunks = ['  ', '\n', ' \t', '甲', '  ', '乙\n\n', '　', '\n', '<p>末尾', '👀'];
  const page = pageHarness('studio', {
    transport: () => Promise.resolve(eventResponse([
      ...chunks.map(delta => ({ delta })), { done: true, words: 9, model: 'demo' }, { delta: '多餘文字' },
    ])),
  });
  const create = page.document.createElement;
  page.document.createElement = tag => {
    const el = create(tag);
    if (tag === 'p') el.firstChild = { appendData(text) { el.textContent += text; } };
    return el;
  };
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  const paragraphs = page.node('chapter-content').children;
  assert.deepEqual(paragraphs.map(p => p.textContent), [' \t甲  乙', '<p>末尾👀']);
  assert.deepEqual(paragraphs.map(p => p.dataset.paraIndex), ['0', '1']);
  assert.equal(page.node('content-editor').value, chunks.join(''));
});

test('a pending paint cannot overwrite a corrected server draft after the stream ends', async () => {
  const page = pageHarness('studio', {
    transport: () => Promise.resolve(eventResponse([
      { delta: '前段' }, { delta: '\n捨棄' }, { error: '已停止', status: 'draft', content: '前段' },
    ])),
  });
  const frames = [];
  page.window.requestAnimationFrame = cb => frames.push(cb);
  const writes = [];
  Object.defineProperty(page.node('content-editor'), 'value', {
    get() { return writes.at(-1) || ''; }, set(text) { writes.push(text); },
  });
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  assert.equal(frames.length, 1);
  frames.forEach(cb => cb());
  assert.deepEqual(page.node('chapter-content').children.map(p => p.textContent), ['前段']);
  assert.deepEqual(writes, ['前段']);
});

test('studio status updates distinguish blank copy from a missing message and format the fallback', async () => {
  for (const blank of [false, true]) {
    const event = { ai_notes_updating: true };
    if (blank) event.message = '';
    const page = pageHarness('studio', {
      transport: () => Promise.resolve(eventResponse([event, { done: true, words: 3, model: 'Test model', balance: 94 }])),
    });
    page.model.dataset.name = '$&/$`/$\'';
    page.node('generate-btn').dispatch('click');
    await settled();
    assert.equal(page.node('gen-status-text').textContent, blank ? '' : '正在由 $&/$`/$\' 撰寫，使用 $&/$`/$\'');
    assert.equal(page.node('generate-btn').disabled, false);
  }
});

test('studio rebuilds titles from independent values despite repeated chapter labels, separators, blank labels and dollars', async () => {
  const literal = '$&/$`/$\'';
  const cases = [
    { bookTitle: 'Chapter 1 的旅程', chapterDisplayNo: 'Chapter 1', siteName: 'Site', nextNo: 'Chapter 2' },
    { bookTitle: '書・第二冊', chapterDisplayNo: '第 1 章', siteName: '綴・章', nextNo: '' },
    { bookTitle: '空章號', chapterDisplayNo: '', siteName: '', nextNo: '新章' },
    { bookTitle: literal, chapterDisplayNo: literal, siteName: literal, nextNo: literal + '・2' },
  ];
  for (const titleParts of cases) {
    const renamed = titleParts.bookTitle + '・改名' + literal;
    const chapterList = element();
    const page = pageHarness('studio', {
      chapterList, titleParts,
      transport: url => Promise.resolve(new Response(JSON.stringify(url.endsWith('/order/')
        ? { chapters: [{ id: 7, display_no: titleParts.nextNo }] } : { title: renamed }))),
    });
    chapterList.drop();
    await settled();
    assert.equal(page.document.title, titleParts.bookTitle + '・' + titleParts.nextNo + ' — ' + titleParts.siteName);
    assert.equal(page.node('current-no').textContent, titleParts.nextNo);
    page.node('book-title').value = renamed;
    page.node('book-title').dispatch('input');
    await settled();
    assert.equal(page.document.title, renamed + '・' + titleParts.nextNo + ' — ' + titleParts.siteName);
    chapterList.drop();
    await settled();
    assert.equal(page.document.title, renamed + '・' + titleParts.nextNo + ' — ' + titleParts.siteName);
  }
});

test('duplicate copy fills repeated placeholders literally for both entry points', () => {
  const title = '<b>$&/$`/$\'</b>';
  for (const name of ['library', 'studio']) {
    const page = pageHarness(name);
    page.dialog.dataset.bodyText = '{title} → {title}';
    page.node('book-title').value = title;
    page.node('duplicate-book-btn').dataset.bookTitle = title;
    page.openDuplicate();
    assert.equal(page.node('book-duplicate-body').textContent, title + ' → ' + title);
  }
});

function chatHarness(response, { title = '' } = {}) {
  const nodes = new Map();
  function node(selector) {
    if (!nodes.has(selector)) nodes.set(selector, element());
    return nodes.get(selector);
  }
  const panel = node('panel'), launcher = node('launcher'), balance = element();
  panel.querySelector = node;
  const document = {
    body: element(), createElement: element, addEventListener() {},
    querySelector: selector => selector === '[data-chat-panel]' ? panel : launcher,
    querySelectorAll: () => [balance],
    getElementById: () => ({ textContent: JSON.stringify({
      title: '自訂對話標題', errNetwork: '自訂對話連線錯誤', thinking: '自訂思考中',
      send: '自訂送出', stop: '自訂停止', bookDetached: '', bookEmpty: '',
    }) }),
  };
  const window = { Texere: {
    stream,
    http: { ...http, createClient: options => http.createClient({ ...options,
      fetch: url => Promise.resolve(url.endsWith('/messages/') ? response()
        : new Response(JSON.stringify({ conversation: { id: 1, title } }))),
    }) },
  } };
  vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/chat.js'), 'utf8'), {
    document, window, AbortController,
  });
  function send() {
    node('[data-chat-input]').value = '尚待回覆的內容';
    node('[data-chat-form]').dispatch('submit', { preventDefault() {} });
  }
  return { node, balance, send };
}

test('chat preserves blank JSON and SSE errors, restores input and releases streaming controls', async () => {
  for (const sse of [false, true]) {
    const page = chatHarness(() => sse
      ? eventResponse([{ error: '', restore: '尚待回覆的內容', balance: 77 }])
      : new Response('{"error":{"message":""}}', { status: 400, headers: { 'Content-Type': 'application/json' } }));
    page.send();
    await settled();
    assert.equal(page.node('[data-chat-title]').textContent, '');
    assert.equal(page.node('[data-chat-note]').textContent, '');
    assert.equal(page.node('[data-chat-input]').value, '尚待回覆的內容');
    assert.equal(page.node('[data-chat-send]').dataset.streaming, 'false');
    assert.equal(page.node('[data-chat-model]').disabled, false);
    assert.equal(page.node('[data-chat-log]').children.length, 1);
    if (sse) assert.equal(page.balance.textContent, '77');
  }
});

test('chat keeps settled partial output and balance when an SSE error has blank copy', async () => {
  const page = chatHarness(() => eventResponse([{
    error: '', message: { role: 'assistant', content: '已保留的部分回覆', cost: 0 }, balance: 91,
  }]));
  page.send();
  await settled();
  const turn = page.node('[data-chat-log]').children[1];
  assert.equal(turn.children[0].textContent, '已保留的部分回覆');
  assert.equal(turn.dataset.pending, 'false');
  assert.equal(page.balance.textContent, '91');
  assert.equal(page.node('[data-chat-note]').textContent, '');
});

test('chat applies an explicitly blank title on a successful stream completion', async () => {
  const page = chatHarness(() => eventResponse([{
    done: true, title: '', message: { role: 'assistant', content: '完成回覆', cost: 0 }, balance: 90,
  }]), { title: '原對話標題' });
  page.send();
  await settled();
  assert.equal(page.node('[data-chat-title]').textContent, '');
  assert.equal(page.node('[data-chat-send]').dataset.streaming, 'false');
});

test('mobile chapter navigation waits for saved changes and remains on the chapter after a failed save', async () => {
  for (const saved of [true, false]) {
    const page = pageHarness('studio', { workspace: true, saved, texts: { saveFailed: '尚未存妥，請重試' } });
    const picker = page.node('workspace-chapter-select');
    picker.value = '/next-chapter/';
    picker.dispatch('change');
    assert.equal(page.window.location.href, '/original/');
    assert.equal(picker.disabled, true);
    await settled();
    assert.equal(page.window.location.href, saved ? '/next-chapter/' : '/original/');
    if (!saved) {
      assert.equal(picker.disabled, false);
      assert.equal(picker.value, '/current-chapter/');
      assert.equal(page.node('gen-error').textContent, '尚未存妥，請重試');
    }
  }
});

test('workspace saving status uses real coordinator state and exposes retry only for failed changes', async () => {
  const page = pageHarness('studio', { texts: {
    saveReady: '可編輯', savePending: '準備存', saveSaving: '儲存中', saveSaved: '已存妥', saveFailed: '請重試',
  } });
  const status = page.node('workspace-save-status'), retry = page.node('workspace-save-retry');
  for (const [state, label, visible] of [
    [{ queued: 0, pending: 0, failed: 0 }, '可編輯', false],
    [{ queued: 1, pending: 0, failed: 0 }, '準備存', false],
    [{ queued: 0, pending: 1, failed: 0 }, '儲存中', false],
    [{ queued: 0, pending: 0, failed: 1 }, '請重試', true],
    [{ queued: 0, pending: 0, failed: 0 }, '已存妥', false],
  ]) {
    page.emitSaveState(state);
    assert.equal(status.textContent, label);
    assert.equal(retry.hidden, !visible);
  }
  retry.dispatch('click');
  assert.equal(retry.disabled, true);
  await settled();
  assert.equal(retry.disabled, false);
});

test('retry updates chapter status, title and book metadata from the saved response', async () => {
  const page = pageHarness('studio', { texts: {
    contentSaved: '已儲存 {n} 字', public: '已公開', private: '私人', finished: '完結', serial: '連載',
  } });
  page.node('content-editor').value = '最新內文';
  await page.retrySuccess('/api/books/1/chapters/7/', { content: '最新內文', title: '新章名' }, {
    id: 7, title: '新章名', status: 'done', word_count: 120,
  });
  assert.equal(page.node('chapter-title').textContent, '新章名');
  assert.equal(page.node('chapter-meta').textContent, '已完成 · 120 字');
  assert.equal(page.node('content-save-note').textContent, '已儲存 120 字');
  assert.equal(page.node('generate-btn').textContent, '重寫 6 點');
  await page.retrySuccess('/api/books/1/', { title: '新書名', is_public: true }, {
    id: 1, title: '新書名', is_public: true, is_finished: false, genre: '奇幻',
  });
  assert.equal(page.document.title, '新書名・Chapter 1 — Site');
  assert.equal(page.node('pub-tag').textContent, '已公開');
  assert.equal(page.node('fin-tag').textContent, '連載');
  assert.equal(page.node('genre-tag').textContent, '奇幻');
});

test('chapter choices are filled in from the shared list with exactly the saved chapters checked', () => {
  const checked = (kind, picked) => pageHarness('studio', { entityKind: kind, pickedChapters: picked })
    .entity.form.filledPicks.filter(box => box.defaultChecked).map(box => box.value);
  for (const kind of ['character', 'prop']) {
    assert.deepEqual(checked(kind, '7 9'), ['7', '9'], 'a wrong tick would be saved back on the next change');
    assert.deepEqual(checked(kind, ''), []);
  }
});

test('renaming or reordering a chapter relabels its pick boxes, including the form template for new entries', async () => {
  const pick = value => {
    const label = { textContent: '舊章名' };
    return { value, label, closest: () => ({ querySelector: () => label }) };
  };
  const shown = [pick('7'), pick('8')], template = [pick('7')], page = pageHarness('studio');
  const queryAll = page.document.querySelectorAll;
  page.document.querySelectorAll = selector => selector === '[data-chapter-pick]' ? shown : queryAll(selector);
  page.node('prop-form-template').content = { querySelectorAll: () => template };
  await page.retrySuccess('/api/books/1/chapters/7/', { title: '新章名' }, {
    id: 7, title: '新章名', status: 'done', word_count: 3,
  });
  assert.deepEqual([...shown, ...template].map(box => box.label.textContent),
    ['Chapter 1〈新章名〉', '舊章名', 'Chapter 1〈新章名〉']);
});

test('an empty book title remains invalid despite other saves and blocks chapter navigation without discarding input', async () => {
  const page = pageHarness('studio', { workspace: true, texts: {
    bookTitleRequired: '請填寫書名。', saveFailed: '請先完成儲存', saveSaved: '已存妥',
  } });
  const title = page.node('book-title');
  title.value = '   ';
  title.dispatch('input');
  page.emitSaveState({ queued: 0, pending: 0, failed: 0 });
  assert.equal(title.attributes['aria-invalid'], 'true');
  assert.equal(page.node('workspace-save-status').textContent, '請填寫書名。');
  assert.equal(page.requests.length, 0);
  const picker = page.node('workspace-chapter-select');
  picker.value = '/next-chapter/';
  picker.dispatch('change');
  await settled();
  assert.equal(page.window.location.href, '/original/');
  assert.equal(title.value, '   ');
  assert.equal(picker.value, '/current-chapter/');
  title.value = '有效書名';
  title.dispatch('input');
  await settled();
  assert.equal(title.attributes['aria-invalid'], 'false');
  assert.equal(page.requests.length, 1);
  picker.value = '/next-chapter/';
  picker.dispatch('change');
  await settled();
  assert.equal(page.window.location.href, '/next-chapter/');
});

test('the studio duplicate focus trap does not capture Tab or Escape from a different modal', () => {
  const page = pageHarness('studio');
  page.openDuplicate();
  page.document.activeElement = page.cancel;
  let prevented = false;
  for (const key of ['Tab', 'Escape']) {
    page.dispatchDocument('keydown', { target: element(), key, preventDefault() { prevented = true; } });
    assert.equal(page.dialog.hidden, false);
    assert.equal(prevented, false);
  }
  page.dispatchDocument('keydown', { target: page.cancel, key: 'Tab', preventDefault() { prevented = true; } });
  assert.equal(prevented, true);
  assert.equal(page.confirm.focused, true);
});

for (const kind of ['character', 'prop']) {
  test('deleting a ' + kind + ' cancels its queued fields, details and chapter choices while saving other edits', async () => {
    let deleted = false;
    const page = pageHarness('studio', {
      entityKind: kind,
      transport(url, init) {
        if (init.method === 'DELETE') deleted = true;
        const missing = deleted && init.method === 'PATCH' && url.includes('/' + kind + 's/');
        return Promise.resolve(new Response('{}', { status: missing ? 404 : 200 }));
      },
    });
    for (const field of Object.values(page.entity.fields)) {
      field.value = '未送出的修改';
      field.dispatch('input');
    }
    page.entity.editDetails([{ label: '動機', value: '保留文字' }]);
    page.entity.picks.dispatch('change', { target: page.entity.choice });
    page.node('book-title').value = '仍要儲存的書名';
    page.node('book-title').dispatch('input');
    page.entity.remove();
    await settled();
    assert.equal(page.entity.forms.children.length, 0);
    assert.equal(await page.flush(), true);
    assert.deepEqual(page.requests.map(({ url, init }) => [init.method, url]), [
      ['DELETE', '/api/books/1/' + kind + 's/1/'],
      ['PATCH', '/api/books/1/'],
    ]);
  });

  test('a failed ' + kind + ' deletion preserves queued edits for both HTTP and network failures', async () => {
    for (const networkFailure of [false, true]) {
      const page = pageHarness('studio', {
        entityKind: kind,
        transport(url, init) {
          if (init.method === 'DELETE') return networkFailure ? Promise.reject(new TypeError('offline'))
            : Promise.resolve(new Response('{}', { status: 409 }));
          return Promise.resolve(new Response('{}'));
        },
      });
      page.entity.fields.name.value = '刪除失敗後仍須保留';
      page.entity.fields.name.dispatch('input');
      page.entity.editDetails([{ label: '動機', value: '作者內容' }]);
      page.entity.picks.dispatch('change', { target: page.entity.choice });
      page.entity.remove();
      await settled();
      assert.equal(page.entity.forms.children.length, 1);
      assert.equal(await page.flush(), true);
      assert.deepEqual(page.requests.filter(({ init }) => init.method === 'PATCH').map(({ init }) => JSON.parse(init.body)), [
        { name: '刪除失敗後仍須保留' },
        { prompt_details: [{ label: '動機', value: '作者內容' }] },
        { chapter_ids: [7] },
      ]);
    }
  });
}

test('deleting a character cancels AI-note saves still waiting for the preceding write', async () => {
  let releaseFirst, writes = 0;
  const first = new Promise(resolve => { releaseFirst = resolve; });
  const page = pageHarness('studio', {
    entityKind: 'character',
    transport(url, init) {
      if (init.method === 'DELETE') return Promise.resolve(new Response('{}'));
      writes += 1;
      return writes === 1 ? first : Promise.resolve(new Response('{}', { status: 404 }));
    },
  });
  const field = page.entity.fields.ai_notes;
  field.value = '先前註記';
  field.dispatch('input');
  page.runTimers();
  await settled();
  field.value = '仍在排隊的最新註記';
  field.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(writes, 1);
  page.entity.remove();
  await settled();
  releaseFirst(new Response('{}', { status: 404 }));
  await settled();
  assert.equal(await page.flush(), true);
  assert.equal(writes, 1, 'a queued AI-note write must not target the deleted character');
});

function navigationEvent(href = '/account/', attributes = {}) {
  const link = element();
  link.setAttribute('href', href);
  Object.entries(attributes).forEach(([name, value]) => link.setAttribute(name, value));
  return { target: { closest: selector => selector === 'a[href]' ? link : null },
    prevented: false, preventDefault() { this.prevented = true; } };
}

test('general navigation flushes queued manuscript edits before leaving the studio', async () => {
  let finish;
  const saving = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', { realAutosave: true, transport: () => saving });
  page.node('content-editor').value = '尚在 debounce 排程中的正文';
  page.node('content-editor').dispatch('input');
  const event = navigationEvent();
  page.dispatchDocument('click', event);
  await settled();
  assert.equal(page.requests.length, 1);
  // 同一分頁的正文儲存帶著本次載入的編修工作階段，伺服器據此合併版本。
  assert.deepEqual(JSON.parse(page.requests[0].init.body), {
    content: '尚在 debounce 排程中的正文', edit_session: '11111111-1111-4111-8111-000000000001',
  });
  assert.equal(page.window.location.href, '/original/');
  finish(new Response(JSON.stringify({ status: 'done', word_count: 10 })));
  await settled();
  assert.equal(page.window.location.href, '/account/');
});

test('failed normal edits keep general navigation on the page until their retry succeeds', async () => {
  let succeeds = false;
  const page = pageHarness('studio', { realAutosave: true, texts: { saveFailed: '先存好再離開' },
    transport: () => Promise.resolve(new Response('{}', { status: succeeds ? 200 : 503 })) });
  await page.request('PATCH', '/some-field/', { prompt: '未存提示' });
  page.dispatchDocument('click', navigationEvent());
  await settled();
  assert.equal(page.window.location.href, '/original/');
  assert.equal(page.node('gen-error').textContent, '先存好再離開');
  succeeds = true;
  page.dispatchDocument('click', navigationEvent());
  await settled();
  assert.equal(page.window.location.href, '/account/');
});

test('reload warns for queued, pending and failed normal edits and stops warning after save', () => {
  const page = pageHarness('studio');
  for (const state of [{ queued: 1, pending: 0, failed: 0 }, { queued: 0, pending: 1, failed: 0 },
    { queued: 0, pending: 0, failed: 1 }, { queued: 0, pending: 0, failed: 0 }]) {
    page.emitSaveState(state);
    let prevented = false;
    page.dispatchWindow('beforeunload', { preventDefault() { prevented = true; } });
    assert.equal(prevented, Boolean(state.queued || state.pending || state.failed));
  }
});

test('general navigation preserves tabs, anchors, downloads and new-window interactions', () => {
  const page = pageHarness('studio');
  page.emitSaveState({ queued: 1, pending: 0, failed: 0 });
  for (const [href, attributes, extra] of [
    ['#chapter', {}, {}], ['/tab/', { 'data-tab-link': 'write' }, {}],
    ['/file/', { download: 'manuscript.txt' }, {}], ['/elsewhere/', { target: '_blank' }, {}],
    ['/elsewhere/', {}, { ctrlKey: true }], ['/elsewhere/', {}, { metaKey: true }],
  ]) {
    let prevented = false;
    page.dispatchDocument('click', { ...navigationEvent(href, attributes), ...extra,
      preventDefault() { prevented = true; } });
    assert.equal(prevented, false);
  }
});

test('export closes on Escape and restores focus to its trigger', () => {
  const page = pageHarness('studio', { exportEnabled: true });
  page.exportDisclosure.open = true;
  page.node('book-export-format').focus();
  let prevented = false, stopped = false;
  page.exportDisclosure.dispatch('keydown', {
    target: page.node('book-export-format'), key: 'Escape',
    preventDefault() { prevented = true; }, stopPropagation() { stopped = true; },
  });
  assert.equal(page.exportDisclosure.open, false);
  assert.equal(page.document.activeElement, page.exportTrigger);
  assert.equal(prevented, true);
  assert.equal(stopped, true);
});

test('export stays open for internal interactions and dismisses without stealing outside focus', () => {
  const page = pageHarness('studio', { exportEnabled: true });
  const format = page.node('book-export-format'), editor = page.node('content-editor');
  page.exportDisclosure.open = true;
  format.focus();
  page.dispatchDocument('click', { target: format });
  page.exportDisclosure.dispatch('focusout', { relatedTarget: page.exportButton });
  assert.equal(page.exportDisclosure.open, true);

  page.document.activeElement = editor;
  page.dispatchDocument('click', { target: editor });
  assert.equal(page.exportDisclosure.open, false);
  assert.equal(page.document.activeElement, editor);
  assert.equal(page.exportTrigger.focused, undefined);

  page.exportDisclosure.open = true;
  page.exportDisclosure.dispatch('focusout', { relatedTarget: editor });
  assert.equal(page.exportDisclosure.open, false);
  assert.equal(page.document.activeElement, editor);
  assert.equal(page.exportTrigger.focused, undefined);
});

test('export reopens to show a late failure after dismissal without stealing editor focus', async () => {
  let finish;
  const response = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', { exportEnabled: true, transport: () => response });
  page.exportDisclosure.open = true;
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.equal(page.exportButton.disabled, true);
  const editor = page.node('content-editor');
  page.document.activeElement = editor;
  page.dispatchDocument('click', { target: editor });
  assert.equal(page.exportDisclosure.open, false);

  finish(new Response(JSON.stringify({ error: { message: '另一章正在生成' } }), { status: 409 }));
  await settled();
  assert.equal(page.exportDisclosure.open, true);
  assert.equal(page.exportError.hidden, false);
  assert.equal(page.exportError.textContent, '另一章正在生成');
  assert.equal(page.document.activeElement, editor);
  assert.equal(page.exportButton.disabled, false);
  assert.equal(page.node('book-export-format').disabled, false);
  assert.equal(page.downloads.length, 0);
});

test('export waits for the latest save, downloads the selected attachment and closes with focus restored', async () => {
  let finish;
  const saving = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', { realAutosave: true, exportEnabled: true,
    transport(url, init) {
      if (init.method === 'PATCH') return saving;
      return Promise.resolve(new Response('最新內文\n\n', { headers: {
        'Content-Disposition': "attachment; filename*=utf-8''" + encodeURIComponent('星河-稿件.md'),
      } }));
    } });
  page.node('book-export-format').value = 'md';
  page.node('content-editor').value = '最新內文';
  page.node('content-editor').dispatch('input');
  page.exportDisclosure.open = true;
  page.exportButton.focus();
  page.exportForm.dispatch('submit', { preventDefault() {} });
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.equal(page.requests.length, 1);
  assert.equal(page.exportButton.disabled, true);
  assert.equal(page.exportDisclosure.open, true);
  assert.equal(page.downloads.length, 0);
  finish(new Response(JSON.stringify({ status: 'done', word_count: 4 })));
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH', 'GET']);
  assert.equal(page.requests[1].url, '/my/books/1/export/?format=md');
  assert.deepEqual(page.downloads, [{ href: 'blob:manuscript', filename: '星河-稿件.md' }]);
  assert.equal(await page.blobs[0].text(), '最新內文\n\n');
  assert.equal(page.exportButton.disabled, false);
  assert.equal(page.exportDisclosure.open, false);
  assert.equal(page.document.activeElement, page.exportTrigger);
  assert.equal(page.window.location.href, '/original/');
});

test('export preserves input and avoids downloading when autosave fails', async () => {
  const page = pageHarness('studio', { exportEnabled: true, saved: false });
  page.node('content-editor').value = '不可遺失的原稿';
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.equal(page.requests.length, 0);
  assert.equal(page.exportError.textContent, '尚未儲存');
  assert.equal(page.exportDisclosure.open, true);
  assert.equal(page.node('content-editor').value, '不可遺失的原稿');
  assert.equal(page.exportButton.disabled, false);
});

test('export waits for sequential manuscript saves and downloads the latest editor text', async () => {
  let stored = '', finishFirst, finishLatest;
  const page = pageHarness('studio', { realAutosave: true, exportEnabled: true,
    transport(url, init) {
      if (init.method === 'PATCH') {
        const content = JSON.parse(init.body).content;
        return new Promise(resolve => {
          const finish = () => {
            stored = content;
            resolve(new Response(JSON.stringify({ status: 'done', word_count: content.length })));
          };
          if (content === '舊稿') finishFirst = finish;
          else finishLatest = finish;
        });
      }
      return Promise.resolve(new Response(stored, { headers: {
        'Content-Disposition': 'attachment; filename="manuscript.txt"',
      } }));
    } });
  const editor = page.node('content-editor');
  editor.value = '舊稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  editor.value = '最新原稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(page.requests.length, 1, 'the latest write must wait for the earlier write');
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.equal(page.downloads.length, 0);
  finishFirst();
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH', 'PATCH']);
  assert.equal(page.downloads.length, 0, 'export must also wait for the queued latest write');
  finishLatest();
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['PATCH', 'PATCH', 'GET']);
  assert.equal(await page.blobs[0].text(), '最新原稿');
  assert.equal(editor.value, '最新原稿');
  assert.equal(page.exportError.hidden, true);
});

test('successful export preserves focus moved outside while the download is pending', async () => {
  let finish;
  const page = pageHarness('studio', { exportEnabled: true,
    transport: () => new Promise(resolve => { finish = resolve; }) });
  page.exportDisclosure.open = true;
  page.exportButton.focus();
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  const editor = page.node('content-editor');
  page.document.activeElement = editor;
  page.dispatchDocument('click', { target: editor });
  finish(new Response('原稿', { headers: { 'Content-Disposition': 'attachment; filename="manuscript.txt"' } }));
  await settled();
  assert.equal(page.downloads.length, 1);
  assert.equal(page.exportDisclosure.open, false);
  assert.equal(page.document.activeElement, editor);
});

test('studio keeps later overlapping settings and order writes behind earlier successful saves', async () => {
  for (const [method, url, older, newer] of [
    ['PATCH', '/api/books/1/', { global_prompt: '先前設定' }, { global_prompt: '最新設定', blurb: '新增簡介' }],
    ['PUT', '/api/books/1/order/', { ids: [7, 8, 9] }, { ids: [9, 7, 8] }],
  ]) {
    let releaseFirst, stored;
    const page = pageHarness('studio', { realAutosave: true,
      transport(target, init) {
        const payload = JSON.parse(init.body);
        if (!releaseFirst) return new Promise(resolve => {
          releaseFirst = () => { stored = payload; resolve(new Response('{}')); };
        });
        stored = payload;
        return Promise.resolve(new Response('{}'));
      } });
    const first = page.request(method, url, older);
    await settled();
    const latest = page.request(method, url, newer);
    let finished = false;
    const flush = page.flush().then(value => { finished = true; return value; });
    await settled();
    assert.equal(page.requests.length, 1, 'a later save must wait before reaching the server');
    assert.equal(finished, false);
    releaseFirst();
    await Promise.all([first, latest]);
    assert.equal(await flush, true);
    assert.deepEqual(stored, newer);
    assert.deepEqual(page.requests.map(item => JSON.parse(item.init.body)), [older, newer]);
  }
});

test('studio saves independent resources concurrently while flushing waits for all of them', async () => {
  let releaseBook;
  const page = pageHarness('studio', { realAutosave: true,
    transport(url) {
      return url === '/api/books/1/' ? new Promise(resolve => { releaseBook = resolve; })
        : Promise.resolve(new Response('{}'));
    } });
  const book = page.request('PATCH', '/api/books/1/', { global_prompt: '作品設定' });
  await settled();
  await page.request('PATCH', '/api/books/1/chapters/7/', { prompt: '章節設定' });
  assert.equal(page.requests.length, 2, 'one resource cannot block another resource');
  let finished = false;
  const flush = page.flush().then(value => { finished = true; return value; });
  await settled();
  assert.equal(finished, false);
  releaseBook(new Response('{}'));
  await book;
  assert.equal(await flush, true);
});

test('character AI-note queues and ordinary character edits finish in order without blocking flush', async () => {
  let releaseFirst;
  const page = pageHarness('studio', { entityKind: 'character',
    transport() {
      if (!releaseFirst) return new Promise(resolve => { releaseFirst = resolve; });
      return Promise.resolve(new Response('{}'));
    } });
  const fields = page.entity.fields;
  fields.ai_notes.value = '先前註記';
  fields.ai_notes.dispatch('input');
  page.runTimers();
  await settled();
  fields.name.value = '最新名稱';
  fields.name.dispatch('input');
  fields.ai_notes.value = '最新註記';
  fields.ai_notes.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(page.requests.length, 1);
  const flush = page.flush();
  releaseFirst(new Response('{}'));
  assert.equal(await flush, true);
  assert.deepEqual(page.requests.map(item => JSON.parse(item.init.body)), [
    { ai_notes: '先前註記' }, { name: '最新名稱' }, { ai_notes: '最新註記' },
  ]);
});

test('new manuscript text waits for an older retry and export includes the new text', async () => {
  let stored = '', writes = 0, finishRetry, finishLatest;
  const page = pageHarness('studio', { realAutosave: true, exportEnabled: true,
    transport(url, init) {
      if (init.method === 'PATCH') {
        const content = JSON.parse(init.body).content;
        if (++writes === 1) return Promise.resolve(new Response('{}', { status: 503 }));
        return new Promise(resolve => {
          const finish = () => {
            stored = content;
            resolve(new Response(JSON.stringify({ status: 'done', word_count: content.length })));
          };
          if (content === '失敗的舊稿') finishRetry = finish;
          else finishLatest = finish;
        });
      }
      return Promise.resolve(new Response(stored, { headers: {
        'Content-Disposition': 'attachment; filename="manuscript.txt"',
      } }));
    } });
  const editor = page.node('content-editor');
  editor.value = '失敗的舊稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.equal(writes, 2);
  editor.value = '重試期間的新稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(writes, 2, 'the latest text must wait for the in-flight retry');
  assert.equal(page.downloads.length, 0);
  finishRetry();
  await settled();
  assert.equal(writes, 3);
  assert.equal(page.downloads.length, 0);
  finishLatest();
  await settled();
  assert.equal(await page.blobs[0].text(), '重試期間的新稿');
  assert.equal(editor.value, '重試期間的新稿');
  assert.equal(page.exportError.hidden, true);
});

test('delayed old save responses and retries cannot replace the latest manuscript status', async () => {
  let finishOldJSON;
  const page = pageHarness('studio', { realAutosave: true,
    texts: { contentSaved: '已儲存 {n} 字', contentSaving: '儲存中' },
    transport(url, init) {
      const content = JSON.parse(init.body).content;
      const response = new Response(JSON.stringify({ status: 'done', word_count: 4 }));
      if (content === '舊稿') response.json = () => new Promise(resolve => { finishOldJSON = resolve; });
      return Promise.resolve(response);
    } });
  const editor = page.node('content-editor');
  editor.value = '舊稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  editor.value = '最新原稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(page.node('chapter-meta').textContent, '已完成 · 4 字');
  finishOldJSON({ status: 'draft', word_count: 0 });
  await settled();
  await page.retrySuccess('/api/books/1/chapters/7/', { content: '舊稿' }, { status: 'draft', word_count: 0 });
  assert.equal(page.node('chapter-meta').textContent, '已完成 · 4 字');
  assert.equal(page.node('content-save-note').textContent, '已儲存 4 字');
  assert.equal(editor.value, '最新原稿');
});

test('a failed latest manuscript write blocks export and retries only that latest text', async () => {
  const page = pageHarness('studio', { realAutosave: true, exportEnabled: true,
    transport(url, init) {
      const content = JSON.parse(init.body).content;
      return Promise.resolve(new Response(JSON.stringify({ status: 'done', word_count: 2 }), {
        status: content === '舊稿' ? 200 : 503,
      }));
    } });
  const editor = page.node('content-editor');
  editor.value = '舊稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  editor.value = '最新原稿';
  editor.dispatch('input');
  page.runTimers();
  await settled();
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.deepEqual(page.requests.map(item => JSON.parse(item.init.body).content), ['舊稿', '最新原稿', '最新原稿']);
  assert.equal(page.downloads.length, 0);
  assert.equal(page.exportError.textContent, '尚未儲存');
  assert.equal(page.exportButton.disabled, false);
  assert.equal(editor.value, '最新原稿');
});

test('export refuses an active generation before making any request', async () => {
  const page = pageHarness('studio', { exportEnabled: true, transport: () => new Promise(() => {}) });
  page.node('generate-btn').dispatch('click');
  await settled();
  page.exportForm.dispatch('submit', { preventDefault() {} });
  assert.deepEqual(page.requests.map(item => item.init.method), ['POST']);
  assert.equal(page.exportError.textContent, '生成中不可下載');
});

test('export checks the server when chapter generation snapshots from another tab are stale', async () => {
  const page = pageHarness('studio', {
    exportEnabled: true, chapterStatus: 'generating', chapters: [{ id: 7, status: 'generating' }, { id: 8, status: 'generating' }],
    transport: () => Promise.resolve(new Response('已完成稿件', { headers: {
      'Content-Disposition': 'attachment; filename="manuscript.txt"',
    } })),
  });
  page.exportForm.dispatch('submit', { preventDefault() {} });
  await settled();
  assert.deepEqual(page.requests.map(item => item.init.method), ['GET']);
  assert.equal(page.downloads.length, 1);
  assert.equal(await page.blobs[0].text(), '已完成稿件');
  assert.equal(page.exportError.hidden, true);
});

test('export displays server conflicts, network failures and unexpected HTML without downloading them', async () => {
  for (const transport of [
    () => Promise.resolve(new Response(JSON.stringify({ error: { message: '另一章正在生成' } }), { status: 409 })),
    () => Promise.reject(new TypeError('offline')),
    () => Promise.resolve(new Response('<html>登入頁</html>')),
  ]) {
    const page = pageHarness('studio', { exportEnabled: true, transport });
    page.exportForm.dispatch('submit', { preventDefault() {} });
    await settled();
    assert.equal(page.downloads.length, 0);
    assert.equal(page.exportError.hidden, false);
    assert.ok(['另一章正在生成', '下載失敗'].includes(page.exportError.textContent));
    assert.equal(page.exportButton.disabled, false);
    assert.equal(page.window.location.href, '/original/');
  }
});


test('workspace visits are ordered and normal navigation waits for the latest tab without writing drafts', async () => {
  let finish;
  const first = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', { workspace: true, rememberVisits: true,
    transport: (url, init) => JSON.parse(init.body).tab === 'write' ? first : Promise.resolve(new Response('{}')) });
  await settled();
  page.visitTabs[1].dispatch('click', { preventDefault() {} });
  page.dispatchDocument('click', navigationEvent('/'));
  await settled();
  assert.equal(page.requests.length, 1);
  assert.equal(page.window.location.href, '/original/');
  finish(new Response('{}'));
  await settled();
  assert.deepEqual(page.requests.map(row => JSON.parse(row.init.body)), [
    { chapter_id: 7, tab: 'write' }, { chapter_id: 7, tab: 'characters' },
  ]);
  assert.ok(page.requests.every(row => row.init.keepalive && row.init.method === 'POST'));
  assert.equal(page.window.location.href, '/');
});

test('workspace metadata failure does not prevent leaving successfully saved manuscript work', async () => {
  const page = pageHarness('studio', { workspace: true, rememberVisits: true,
    transport: () => Promise.reject(new Error('offline')) });
  page.dispatchDocument('click', navigationEvent('/'));
  await settled();
  assert.equal(page.window.location.href, '/');
});

/* ── 編輯體驗：軟上限、工作階段、發布狀態、黏性編輯、快捷鍵、單選還原、停止生成與對話框焦點 ── */

const EDIT_TEXTS = {
  fieldOverLimit: '超過 {limit} 字，尚未儲存', saveFailed: '尚未存妥', saveSaved: '已存妥',
  publishUnpublished: '未發布', publishPublished: '已發布', publishChanged: '有未發布修改',
  publishMarkerChanged: '待發布', publishMarkerNew: '未發布', settingReverted: '設定已還原',
  genStopping: '停止中 {n}', genStoppedPartial: '保留 {n} 字', genStopBilling: '依實際計費',
  contentWordCount: '目前 {n} 字',
};

test('an over-limit chapter prompt stays on screen, is never sent and blocks navigation until shortened', async () => {
  const page = pageHarness('studio', { workspace: true, realAutosave: true, texts: EDIT_TEXTS,
    config: { limits: { chapterPrompt: 5 } } });
  const prompt = page.node('chapter-prompt');
  prompt.value = '超過五個字的提示';
  prompt.dispatch('input');
  page.runTimers();
  await settled();
  assert.equal(page.requests.length, 0, 'over-limit text must never reach the server, which would truncate it');
  assert.equal(prompt.value, '超過五個字的提示');
  assert.equal(prompt.attributes['aria-invalid'], 'true');
  assert.equal(page.node('workspace-save-status').textContent, '超過 5 字，尚未儲存');
  const picker = page.node('workspace-chapter-select');
  picker.value = '/next-chapter/';
  picker.dispatch('change');
  await settled();
  assert.equal(page.window.location.href, '/original/');
  assert.equal(prompt.focused, true, 'the blocked navigation points the author at the field');
  prompt.value = '五字以內';
  prompt.dispatch('input');
  page.runTimers();
  await settled();
  assert.deepEqual(page.requests.map(r => JSON.parse(r.init.body)), [{ prompt: '五字以內' }]);
});

test('manuscript saves carry the edit session and refresh the unpublished-changes state', async () => {
  const page = pageHarness('studio', { texts: EDIT_TEXTS, config: { chapterPublished: true, chapterUnpublishedChanges: false },
    transport: () => Promise.resolve(new Response(JSON.stringify({
      id: 7, title: '第一章', status: 'done', word_count: 4,
      published_at: '2026-10-20T00:00:00+08:00', has_unpublished_changes: true,
    }))) });
  const state = page.node('chapter-publication-state');
  assert.equal(state.textContent, '已發布');
  page.node('content-editor').value = '改過的正文';
  page.node('content-editor').dispatch('input');
  await settled();
  const body = JSON.parse(page.requests[0].init.body);
  assert.deepEqual(body, { content: '改過的正文', edit_session: '11111111-1111-4111-8111-000000000001' });
  assert.equal(state.textContent, '有未發布修改');
  assert.equal(state.dataset.publication, 'changed');
});

test('the first finished generation marks the chapter as unpublished in the sidebar without a reload', async () => {
  const page = pageHarness('studio', { texts: EDIT_TEXTS, transport: () => Promise.resolve(eventResponse([
    { delta: '完成的正文' }, { done: true, words: 5, model: 'Test model', balance: 90 },
  ])) });
  const marker = element(), find = page.document.querySelector;
  page.document.querySelector = selector => selector === '[data-chapter-item="7"] [data-ch-publication]' ? marker : find(selector);
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  assert.equal(page.node('chapter-publication-state').textContent, '未發布');
  assert.equal(marker.textContent, '未發布');
  assert.equal(marker.hidden, false);
});

test('the whole-book tab loads again after the text was edited or generated', async () => {
  const link = element(); link.dataset.tabLink = 'book';
  const page = pageHarness('studio', { tabs: [link], extraUrls: { bookContent: '/api/books/1/content/' },
    texts: { ...EDIT_TEXTS, bookMeta: '{n} 章', bookEmpty: '尚無內容' },
    transport: url => Promise.resolve(url.endsWith('/generations/')
      ? eventResponse([{ delta: '新內文' }, { done: true, words: 3, model: 'Test model', balance: 90 }])
      : new Response(JSON.stringify(url.endsWith('/content/') ? { done_count: 0, total_words: 0 }
        : { id: 7, title: '第一章', status: 'done', word_count: 4 }))) });
  const loads = () => page.requests.filter(request => request.url.endsWith('/content/')).length;
  const open = async () => { link.dispatch('click', { preventDefault() {} }); await settled(); };
  await open(); await open();
  assert.equal(loads(), 1, 'switching back without a change reuses the loaded text');
  page.node('generate-btn').dispatch('click');
  await open();   // 生成途中看過全文，拿到的還是舊稿
  await settled(); await settled();
  assert.equal(page.node('content-editor').value, '新內文');
  const during = loads();
  await open();
  assert.equal(loads(), during + 1);
  page.node('content-editor').value = '改過的正文';
  page.node('content-editor').dispatch('input');
  await settled();
  await open();
  assert.equal(loads(), during + 2);
});

test('an open whole-book tab follows edits that are saved after switching to it', async () => {
  const link = element(); link.dataset.tabLink = 'book';
  const saved = [], loads = [];
  const page = pageHarness('studio', { workspace: true, realAutosave: true, manualTimers: true, tabs: [link],
    extraUrls: { bookContent: '/api/books/1/content/' },
    texts: { ...EDIT_TEXTS, bookMeta: '{n} 章', bookEmpty: '尚無內容', bookLoading: '載入中' },
    transport(url, init) {
      const list = url.endsWith('/content/') ? loads : saved;
      return new Promise(resolve => list.push({ init, reply: data => resolve(new Response(JSON.stringify(data))) }));
    } });
  const chapter = text => ({ done_count: 1, total_words: 4, chapters: [{ id: 7, display_no: '第一章', title: '章', paragraphs: [text] }] });
  const shown = () => page.node('book-content').children.map(child => child.textContent);
  page.node('content-editor').value = '剛打完的正文';
  page.node('content-editor').dispatch('input');
  link.dispatch('click', { preventDefault() {} });   // 還沒到自動儲存的時間就切過去
  await settled();
  assert.equal(loads.length, 1);
  page.runTimers();
  await settled();
  const [edit] = saved.filter(request => JSON.parse(request.init.body).content);
  edit.reply({ id: 7, title: '章', status: 'done', word_count: 6 });
  await settled();
  assert.equal(loads.length, 2, 'the saved edit reloads the open tab');
  loads[1].reply(chapter('剛打完的正文'));
  await settled();
  loads[0].reply(chapter('上一版正文'));   // 較早的回應晚到，不能蓋掉新的
  await settled();
  assert.deepEqual(shown(), ['第一章　章', '剛打完的正文']);
});

test('reloading an open whole-book tab keeps the chapter being read where it was on screen', async () => {
  const link = element(); link.dataset.tabLink = 'book';
  const paragraphs = { 1: 8, 2: 8, 3: 8 };
  const page = pageHarness('studio', { workspace: true, tabs: [link], extraUrls: { bookContent: '/api/books/1/content/' },
    texts: { ...EDIT_TEXTS, bookMeta: '{n} 章', bookLoading: '載入中' },
    transport: () => Promise.resolve(new Response(JSON.stringify({ done_count: 3, total_words: 9,
      chapters: [1, 2, 3].map(id => ({ id, display_no: '', title: '', paragraphs: Array(paragraphs[id]).fill('文') })) }))) });
  // 版面替身：全文從距頂 400px 開始，章名與段落各高 100px。
  const box = page.node('book-content'), create = page.document.createElement, find = page.document.getElementById;
  let scrolled = 0;
  const heading = id => box.children.find(child => child.id === 'book-ch-' + id);
  page.document.createElement = tag => Object.assign(create(tag), {
    getBoundingClientRect() { return { top: 400 + box.children.indexOf(this) * 100 - scrolled }; },
  });
  page.document.getElementById = id => box.children.find(child => child.id === id) || find(id);
  box.querySelectorAll = () => box.children.filter(child => child.id);
  Object.defineProperty(box, 'textContent', { set() { box.children = []; } });
  page.window.scrollBy = options => { scrolled += options.top; };
  const reload = async lengths => {
    Object.assign(paragraphs, lengths);
    await page.retrySuccess('/api/books/1/chapters/7/', { title: '章' }, { id: 7, title: '章', status: 'done', word_count: 3 });
    await settled(); await settled();
    assert.equal(box.children.length, 3 + [1, 2, 3].reduce((n, id) => n + (paragraphs[id] || 1), 0), 'the new text is shown');
  };
  link.dispatch('click', { preventDefault() {} });
  await settled(); await settled();
  await reload({ 1: 3 });
  assert.equal(scrolled, 0, 'a reader at the top of the page stays there');
  scrolled += heading(3).getBoundingClientRect().top - 186;   // 從目錄跳到第三章：章名停在固定導覽列下方
  await reload({ 2: 2 });
  assert.equal(heading(3).getBoundingClientRect().top, 186, 'the previous chapter got shorter');
  scrolled += 350;
  await reload({ 1: 20 });
  assert.equal(heading(3).getBoundingClientRect().top, 186 - 350, 'an earlier chapter got longer');
  page.window.innerHeight = 900;
  scrolled += heading(3).getBoundingClientRect().top - 300;   // 自己捲到第三章開頭，章名在視窗上半部
  await reload({ 2: 6 });
  assert.equal(heading(3).getBoundingClientRect().top, 300, 'the chapter above the one being started got longer');
  await reload({ 2: 0 });
  scrolled += heading(2).getBoundingClientRect().top - 186;   // 跳到還沒有正文的第二章等新稿，第三章章名就在下面
  await reload({ 2: 6 });
  assert.equal(heading(2).getBoundingClientRect().top, 186, 'the first text of an empty chapter appears in place');
});

test('a reload that lands during a contents jump still ends at the chosen chapter', async () => {
  // 目錄跳章是一兩秒的平滑捲動；重抓剛好在途中畫完時，再捲一次會把它停在半路。
  const link = element(), bookToc = element(), item = element();
  link.dataset.tabLink = 'book'; item.dataset.bookTocItem = '3'; item.closest = () => item;
  let paragraphs = 8;
  const page = pageHarness('studio', { workspace: true, tabs: [link], bookToc, extraUrls: { bookContent: '/api/books/1/content/' },
    texts: { ...EDIT_TEXTS, bookMeta: '{n} 章', bookLoading: '載入中' },
    transport: () => Promise.resolve(new Response(JSON.stringify({ done_count: 3, total_words: 9,
      chapters: [1, 2, 3].map(id => ({ id, display_no: '', title: '', paragraphs: Array(id === 1 ? paragraphs : 8).fill('文') })) }))) });
  const box = page.node('book-content'), create = page.document.createElement, find = page.document.getElementById;
  const jumps = []; let scrolled = 5 * 100, corrections = 0;   // 已捲過第一章的開頭
  page.document.createElement = tag => Object.assign(create(tag), {
    getBoundingClientRect() { return { top: 100 + box.children.indexOf(this) * 100 - scrolled }; },
    scrollIntoView() { jumps.push(this.id); },
  });
  page.document.getElementById = id => box.children.find(child => child.id === id) || find(id);
  box.querySelectorAll = () => box.children.filter(child => child.id);
  Object.defineProperty(box, 'textContent', { set() { box.children = []; } });
  page.window.scrollBy = () => { corrections += 1; };
  const reload = async length => {
    paragraphs = length;
    await page.retrySuccess('/api/books/1/chapters/7/', { title: '章' }, { id: 7, title: '章', status: 'done', word_count: 3 });
    await settled(); await settled();
  };
  link.dispatch('click', { preventDefault() {} });
  await settled(); await settled();
  bookToc.dispatch('click', { target: item, preventDefault() {} });
  scrolled = 14 * 100;   // 捲到第二章中間時重抓完成
  await reload(9);
  assert.deepEqual([jumps, corrections], [['book-ch-3', 'book-ch-3'], 0], 'the jump goes on to its chapter');
  page.dispatchDocument('scrollend');
  await reload(3);
  assert.deepEqual([jumps.length, corrections], [2, 1], 'once it has stopped, only the position is kept');
});

test('a whole-book tab that failed to load says so and tries again on the next visit', async () => {
  const link = element(); link.dataset.tabLink = 'book';
  const replies = [
    new Response('', { status: 500 }),
    new Response('<!doctype html>', { status: 200 }),   // 登入逾時會被導向登入頁
    new Response(JSON.stringify({ done_count: 1, total_words: 2, chapters: [null] })),   // 畫不出來的內容
    new Response(JSON.stringify({ done_count: 0, total_words: 0 })),
  ];
  const page = pageHarness('studio', { tabs: [link], extraUrls: { bookContent: '/api/books/1/content/' },
    texts: { ...EDIT_TEXTS, bookMeta: '{n} 章', bookEmpty: '尚無內容', bookLoading: '載入中', errNetwork: '連線失敗' },
    transport: () => Promise.resolve(replies.shift()) });
  const shown = [];
  for (let visit = 0; visit < 4; visit += 1) {
    link.dispatch('click', { preventDefault() {} });
    await settled(); await settled();
    shown.push(page.node('book-meta').textContent);
  }
  assert.deepEqual(shown, ['連線失敗', '連線失敗', '連線失敗', '0 章']);
});

test('text written by an AI fill updates the length counter and its over-limit state', async () => {
  const page = pageHarness('studio', { promptEnabled: true, texts: EDIT_TEXTS, config: { limits: { chapterPrompt: 5 } },
    transport: () => Promise.resolve(new Response(JSON.stringify({
      details: [], supplement: '補完後超過五個字', balance: 90, note: '完成',
    }), { status: 201 })) });
  const prompt = page.node('chapter-prompt');
  assert.equal(prompt.formAssistCounter.count(), 0);
  page.promptChapterButton.dispatch('click');
  assert.equal((await page.submitPrompt('補完這一章')).ok, true);
  assert.equal(prompt.value, '補完後超過五個字');
  assert.equal(prompt.formAssistCounter.count(), 8);
  assert.equal(prompt.formAssistCounter.isOver(), true);
});

test('a finished publication closes the preview and marks the toolbar state as done until the draft changes', async () => {
  const json = data => Promise.resolve(new Response(JSON.stringify(data)));
  const page = pageHarness('studio', { texts: EDIT_TEXTS, publication: true,
    extraUrls: { publication: '/api/books/1/chapters/7/publication/' },
    transport(url, init) {
      if (url.endsWith('/publication/') && init.method === 'GET') {
        return json({ chapter: { id: 7, title: '第一章', content: '正文', word_count: 2, status: 'done', published_at: null,
          has_unpublished_changes: true, scheduled_publish_at: null, schedule_note: '' },
        expected_token: 'preview-token', can_publish: true });
      }
      if (url.endsWith('/publication/')) {
        return json({ chapter_id: 7, published_at: '2026-11-06T15:00:00+08:00', unchanged: false,
          scheduled_publish_at: null, schedule_note: '' });
      }
      return json({ id: 7, title: '第一章', status: 'done', word_count: 5,
        published_at: '2026-11-06T15:00:00+08:00', has_unpublished_changes: true });
    } });
  const dialog = page.node('chapter-publication-dialog'), trigger = page.node('chapter-publication-btn');
  const state = page.node('chapter-publication-state');
  trigger.dispatch('click');
  for (let i = 0; i < 3; i += 1) await settled();
  assert.equal(dialog.hidden, false);
  page.publicationPart('confirm').checked = true;
  page.publicationPart('confirm').dispatch('change');
  page.publicationPart('submit').dispatch('click');
  for (let i = 0; i < 3; i += 1) await settled();
  assert.equal(page.requests.filter(r => r.init.method === 'POST').length, 1);
  assert.equal(dialog.hidden, true, 'the author sees the dialog finish instead of an unchanged form');
  assert.equal(trigger.focused, true);
  assert.equal(state.textContent, '已發布此版本');
  assert.equal(state.dataset.publication, 'done');
  page.node('content-editor').value = '改過的正文';
  page.node('content-editor').dispatch('input');
  await settled();
  assert.equal(state.textContent, '有未發布修改');
  assert.equal(state.dataset.publication, 'changed', 'a later edit replaces the completion mark with the pending state');
});

test('a confirmed schedule closes the preview and shows the scheduled time beside the publish button', async () => {
  const json = data => Promise.resolve(new Response(JSON.stringify(data)));
  const page = pageHarness('studio', { texts: EDIT_TEXTS, publication: true,
    extraUrls: { publication: '/api/books/1/chapters/7/publication/' },
    transport(url, init) {
      if (init.method === 'GET') {
        return json({ chapter: { id: 7, title: '第一章', content: '正文', word_count: 2, status: 'done', published_at: null,
          has_unpublished_changes: true, scheduled_publish_at: null, schedule_note: '' },
        expected_token: 'preview-token', can_publish: true });
      }
      return json({ chapter_id: 7, scheduled_publish_at: '2030-01-01T09:00:00+08:00', schedule_note: '' });
    } });
  const dialog = page.node('chapter-publication-dialog'), state = page.node('chapter-publication-state');
  page.node('chapter-publication-btn').dispatch('click');
  for (let i = 0; i < 3; i += 1) await settled();
  page.publicationPart('confirm').checked = true;
  page.publicationPart('confirm').dispatch('change');
  page.publicationPart('schedule-at').value = '2030-01-01T09:00';
  page.publicationPart('schedule-at').dispatch('input');
  page.publicationPart('schedule').dispatch('click');
  for (let i = 0; i < 3; i += 1) await settled();
  assert.deepEqual(JSON.parse(page.requests.find(r => r.init.method === 'POST').init.body),
    { action: 'schedule', expected_token: 'preview-token', publish_at: '2030-01-01T09:00' });
  assert.equal(dialog.hidden, true);
  assert.match(state.textContent, /^已排程於 \S/);
  assert.equal(state.dataset.publication, 'done');
});

test('edit mode is remembered per chapter and a double-click puts the caret at that paragraph', async () => {
  const remembered = new Map([['texere:studio-editing:123:7', '1']]);
  const restored = pageHarness('studio', { storage: remembered, texts: EDIT_TEXTS });
  assert.equal(restored.node('content-editor').hidden, false, 'reloading keeps the author in edit mode');

  const storage = new Map();
  const page = pageHarness('studio', { storage, texts: EDIT_TEXTS });
  const editor = page.node('content-editor');
  editor.value = '第一段\n\n  第二段\n第三段';
  let selection = null;
  editor.setSelectionRange = (start, end) => { selection = [start, end]; };
  const paragraph = { dataset: { paraIndex: '1' } };
  page.node('chapter-content').dispatch('dblclick', { target: { closest: () => paragraph } });
  assert.equal(editor.hidden, false);
  assert.deepEqual(selection, [7, 7], 'caret lands after the indentation of the second paragraph');
  assert.equal(storage.get('texere:studio-editing:123:7'), '1');
  assert.equal(page.node('content-editor-count').textContent, '目前 9 字', 'spaces and line breaks are not counted');
});

test('studio does not send half-composed IME input and also commits on blur without compositionend', async () => {
  for (const event of ['compositionend', 'blur']) {
    const page = pageHarness('studio', { realAutosave: true, texts: EDIT_TEXTS });
    const editor = page.node('content-editor');
    editor.value = '午後';
    editor.dispatch('input');
    editor.dispatch('compositionstart');
    editor.value = '午後ㄌ';
    editor.dispatch('input');
    page.runTimers();
    await settled();
    assert.deepEqual(page.requests, []);
    assert.equal(await page.window.Texere.workspace.flush(), false);
    editor.value = '午後雷雨';
    editor.dispatch(event);
    page.runTimers();
    await settled();
    assert.deepEqual(page.requests.map(r => JSON.parse(r.init.body).content), ['午後雷雨']);
  }
});

test('Ctrl or Cmd+S saves immediately instead of opening the browser save dialog, but not while composing', async () => {
  const page = pageHarness('studio', { realAutosave: true, texts: EDIT_TEXTS });
  page.node('chapter-prompt').value = '尚在排程的提示';
  page.node('chapter-prompt').dispatch('input');
  const prevented = [];
  page.dispatchDocument('keydown', { key: 's', ctrlKey: true, isComposing: true, preventDefault() { prevented.push('composing'); } });
  assert.deepEqual(prevented, []);
  page.dispatchDocument('keydown', { key: 'S', metaKey: true, preventDefault() { prevented.push('save'); } });
  await settled();
  assert.deepEqual(prevented, ['save']);
  assert.deepEqual(page.requests.map(r => JSON.parse(r.init.body)), [{ prompt: '尚在排程的提示' }]);
});

test('a failed setting choice reverts to the saved option and is not resent by a later flush', async () => {
  const first = element(), second = element();
  first.value = '1'; second.value = '2';
  first.checked = true;
  const page = pageHarness('studio', { realAutosave: true, texts: EDIT_TEXTS, radios: { genre: [first, second] },
    transport: () => Promise.resolve(new Response('{}', { status: 503 })) });
  first.checked = false; second.checked = true;
  second.dispatch('change');
  await settled();
  assert.equal(first.checked, true);
  assert.equal(second.checked, false);
  assert.equal(page.node('gen-error').textContent, '設定已還原');
  assert.equal(await page.flush(), true, 'the reverted choice is not queued for retry');
  assert.equal(page.requests.length, 1);
});

test('adding a chapter twice while the first request is pending sends one request', async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const page = pageHarness('studio', { transport: () => pending });
  page.node('add-chapter-btn').dispatch('click');
  page.node('mobile-add-chapter-btn').dispatch('click');
  await settled();
  assert.equal(page.requests.filter(r => r.init.method === 'POST').length, 1);
  assert.equal(page.node('add-chapter-btn').disabled, true);
  finish(new Response('{}', { status: 500 }));
  await settled();
  assert.equal(page.node('add-chapter-btn').disabled, false);
});

test('stopping a generation aborts the stream, confirms the server outcome and reloads with a one-time notice', async () => {
  const storage = new Map();
  let streamController;
  const page = pageHarness('studio', {
    abort: true, storage, texts: EDIT_TEXTS, extraUrls: { publication: '/api/books/1/chapters/7/publication/' },
    transport(url, init) {
      if (url.endsWith('/publication/')) {
        return Promise.resolve(new Response(JSON.stringify({ chapter: { status: 'draft', content: '已收到的片段', word_count: 6 } })));
      }
      const body = new ReadableStream({ start(controller) {
        streamController = controller;
        controller.enqueue(new TextEncoder().encode('data: {"delta":"已收到的片段"}\n\n'));
        init.signal.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')));
      } });
      return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
    },
  });
  page.node('generate-btn').dispatch('click');
  await settled(); await settled();
  const stop = page.node('gen-stop-btn');
  assert.equal(stop.hidden, false, 'a running generation offers a stop button');
  assert.ok(streamController);
  stop.dispatch('click');
  for (let i = 0; i < 6; i += 1) await settled();
  const generation = page.requests.find(r => r.url.endsWith('/generations/'));
  assert.equal(generation.init.signal.aborted, true);
  assert.ok(page.requests.some(r => r.url.endsWith('/publication/')), 'the outcome is confirmed with the server');
  assert.deepEqual(JSON.parse(storage.get('texere:studio-notice:123:7')), { kind: 'partial', n: 6 });
  assert.equal(page.reloads(), 1);
});

test('each stop outcome is told apart by what the server kept', async () => {
  const cases = [
    [{ status: 'done', content: '原本的完成稿' }, { kind: 'restored', n: 6 }],
    [{ status: 'done', content: '停止前已完成的新稿' }, { kind: 'completed', n: 9 }],
    [{ status: 'draft', content: '' }, { kind: 'empty', n: 0 }],
    [{ status: 'draft', content: '原本的完成稿' }, { kind: 'empty', n: 6 }],
  ];
  for (const [chapter, notice] of cases) {
    const storage = new Map();
    const page = pageHarness('studio', {
      abort: true, storage, texts: EDIT_TEXTS, extraUrls: { publication: '/api/books/1/chapters/7/publication/' },
      transport(url, init) {
        if (url.endsWith('/publication/')) return Promise.resolve(new Response(JSON.stringify({ chapter })));
        const body = new ReadableStream({ start(controller) {
          controller.enqueue(new TextEncoder().encode('data: {"delta":"片段"}\n\n'));
          init.signal.addEventListener('abort', () => controller.error(new DOMException('Aborted', 'AbortError')));
        } });
        return Promise.resolve(new Response(body, { headers: { 'Content-Type': 'text/event-stream' } }));
      },
    });
    page.node('content-editor').value = '原本的完成稿';
    page.node('generate-btn').dispatch('click');
    await settled(); await settled();
    page.node('gen-stop-btn').dispatch('click');
    for (let i = 0; i < 6; i += 1) await settled();
    assert.deepEqual(JSON.parse(storage.get('texere:studio-notice:123:7')), notice, JSON.stringify(chapter));
    assert.equal(page.reloads(), 1);
  }
});

test('hiding the tab or leaving the page sends scheduled edits without waiting for the debounce', async () => {
  const page = pageHarness('studio', { realAutosave: true, texts: EDIT_TEXTS,
    transport: () => Promise.resolve(new Response(JSON.stringify({
      id: 7, title: '第一章', status: 'draft', word_count: 6, published_at: null, has_unpublished_changes: true,
    }))) });
  const editor = page.node('content-editor');
  editor.value = '切走前的修改';
  editor.dispatch('input');
  await settled();
  assert.equal(page.requests.length, 0, 'the edit is still waiting for the debounce');
  page.document.visibilityState = 'visible';
  page.dispatchDocument('visibilitychange');
  await settled();
  assert.equal(page.requests.length, 0, 'becoming visible sends nothing');
  page.document.visibilityState = 'hidden';
  page.dispatchDocument('visibilitychange');
  for (let i = 0; i < 3; i += 1) await settled();
  assert.equal(page.requests.length, 1);
  assert.equal(JSON.parse(page.requests[0].init.body).content, '切走前的修改');
  editor.value = '關閉前的修改';
  editor.dispatch('input');
  await settled();
  page.dispatchWindow('pagehide');
  for (let i = 0; i < 3; i += 1) await settled();
  assert.equal(page.requests.length, 2);
  assert.equal(JSON.parse(page.requests[1].init.body).content, '關閉前的修改');
  assert.equal(page.requests.every(r => !r.init.keepalive), true, 'manuscripts can exceed the keepalive size limit');
});

test('the stored generation notice is shown once after reloading', () => {
  const storage = new Map([['texere:studio-notice:123:7', JSON.stringify({ kind: 'partial', n: 6 })]]);
  const page = pageHarness('studio', { storage, texts: EDIT_TEXTS });
  assert.equal(page.node('gen-notice').textContent, '保留 6 字 依實際計費');
  assert.equal(page.node('gen-notice').hidden, false);
  assert.equal(storage.has('texere:studio-notice:123:7'), false);
});

test('chapter deletion opens on the safe button and Escape returns focus to the trigger', () => {
  const page = pageHarness('studio', { assistModule: true,
    texts: { ...EDIT_TEXTS, deleteBody: '刪除 {chapter}〈{title}〉', deleteBodyLast: '刪除最後一章' } });
  const dialog = page.node('delete-dialog'), cancel = element(), body = element();
  dialog.querySelector = selector => ({ '[data-delete-cancel]': cancel, '[data-delete-dialog-body]': body })[selector] || null;
  const trigger = page.node('delete-chapter-btn');
  trigger.dispatch('click');
  assert.equal(dialog.hidden, false);
  assert.equal(cancel.focused, true, 'focus starts on cancel, not on the destructive button');
  assert.equal(page.node('delete-confirm-btn').focused, undefined);
  dialog.dispatch('keydown', { key: 'Escape', preventDefault() {}, stopPropagation() {} });
  assert.equal(dialog.hidden, true);
  assert.equal(trigger.focused, true);
});
