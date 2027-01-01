/* 長篇助手。報價與付費分開操作，模型建議只經 textContent 或 textarea 寫入。 */
(function () {
  'use strict';
  const byId = id => document.getElementById(id);
  const messages = byId('story-messages').dataset;
  const http = window.Texere.http;
  const workspace = window.Texere.workspace;
  const studio = byId('studio-data');
  const csrf = studio ? JSON.parse(studio.textContent).csrf : document.querySelector('#story-review [name=csrfmiddlewaretoken]').value;
  const send = http.createClient({csrf});
  const fmt = (key, args) => messages[key].replace(/\{(\w+)\}/g, (match, name) => args[name] ?? match);
  const usage = data => fmt('input', {...data, chars: data.input_chars.toLocaleString()});

  async function request(url, data) {
    const result = await http.readJSON(await send('POST', url, data).catch(() => { throw new Error(messages.failed); }));
    if (!result.ok || !Object.keys(result.data).length) throw new Error(http.errorOf(result, messages.failed));
    return result.data;
  }

  async function save() {
    if (!workspace || workspace.isBusy() || !await workspace.flush()) throw new Error(messages.unsaved);
  }

  function mountAssistant(form, build, display) {
    const status = form.querySelector('[role=status]');
    const confirm = form.querySelector('[data-confirm-story]');
    const dialog = form.closest('dialog');
    let quote = null;
    let pending = false;

    function reset() {
      quote = null;
      status.textContent = '';
      confirm.hidden = true;
      if (dialog) dialog.querySelector('[data-suggestion]').hidden = true;
    }
    function lock(active) {
      pending = active;
      form.setAttribute('aria-busy', String(active));
      (dialog || form).querySelectorAll('button,select,input:not([type=hidden])').forEach(el => { el.disabled = active; });
    }
    if (dialog) dialog.addEventListener('cancel', event => { if (pending) event.preventDefault(); });
    form.addEventListener('input', reset);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (pending) return;
      reset();
      lock(true);
      status.textContent = messages.loading;
      try {
        const {url, payload} = await build();
        const result = await request(url, payload);
        if (!result.quote) throw new Error(messages.failed);
        quote = {url, payload: {...payload, quote: result.quote}};
        status.textContent = usage(result) + '\n' + fmt('quote', {n: result.estimate}) +
          '\n' + window.Texere.generationTime(result.target, result.ms_per_char, messages);
        confirm.hidden = false;
      } catch (error) {
        status.textContent = error.message;
      } finally {
        lock(false);
        if (quote) confirm.focus();
      }
    });
    confirm.addEventListener('click', async () => {
      if (!quote || pending) return;
      lock(true);
      status.textContent = messages.waiting;
      confirm.hidden = true;
      try {
        const result = await request(quote.url, quote.payload);
        if (typeof result.cost !== 'number') throw new Error(messages.failed);
        status.textContent = fmt('paid', result);
        if (workspace) workspace.setBalance(result.balance);
        display(result);
      } catch (error) {
        status.textContent = error.message;
      } finally {
        quote = null;
        lock(false);
      }
    });
    return reset;
  }

  const review = byId('story-review');
  if (review) {
    mountAssistant(review, () => ({
      url: review.elements.chapter.value, payload: {action: 'review'},
    }), () => {
      const target = new URL(location.href);
      target.searchParams.set('chapter', review.elements.chapter.selectedOptions[0].dataset.chapterId);
      target.hash = 'story-report';
      history.replaceState(null, '', target.href);
      location.reload();
    });
    return;
  }

  const preview = byId('story-preview');
  const rewrite = byId('story-rewrite');
  const form = byId('story-edit-form');
  const editor = byId('content-editor');
  document.querySelectorAll('[data-close-story]').forEach(button => {
    button.addEventListener('click', () => button.closest('dialog').close());
  });
  let sequence = 0;
  document.querySelectorAll('[data-story-preview]').forEach(button => {
    button.addEventListener('click', async () => {
      const attempt = ++sequence;
      const status = preview.querySelector('[role=status]');
      const details = preview.querySelector('[data-preview-details]');
      details.hidden = true;
      status.textContent = messages.loading;
      preview.showModal();
      try {
        await save();
        const data = await request(preview.dataset.url, workspace.generationPayload());
        if (attempt !== sequence) return;
        status.textContent = usage(data) + (data.configured ? '' : '\n' + messages.key);
        const chars = data.target + (data.cost.notes ? workspace.characterNotesChars : 0) +
          (data.cost.recap ? workspace.recapChars : 0);
        details.querySelector('[data-cost]').textContent = fmt('preview', {...data, ...data.cost}) +
          '\n' + window.Texere.generationTime(chars, data.ms_per_char, messages);
        details.querySelector('[data-smart-preview]').hidden = !data.smart;
        details.querySelectorAll('[data-source]').forEach(box => {
          const rows = data[box.dataset.source] || [];
          box.textContent = rows.map(row => typeof row === 'string' ? row :
            (row.title || messages.none) + ' · ' + row.chars + ' ' + messages.unit).join('\n') || messages.none;
        });
        details.hidden = false;
      } catch (error) {
        if (attempt === sequence) status.textContent = error.message;
      }
    });
  });

  let selection, suggestion;
  const resetEdit = mountAssistant(form, async () => {
    await save();
    if (selection.body !== editor.value) throw new Error(messages.changed);
    return {url: rewrite.dataset.url, payload: {
      action: 'edit', mode: form.elements.mode.value, tone: form.elements.tone.value,
      text: selection.text, offset: Array.from(selection.body.slice(0, selection.start)).length,
    }};
  }, result => {
    suggestion = result.text;
    window.Texere.revisions.renderChanges(form.querySelector('[data-diff]'), selection.text, suggestion);
    form.querySelector('[data-suggestion]').hidden = false;
    form.querySelector('[data-diff]').scrollIntoView({block: 'nearest'});
  });
  form.elements.mode.addEventListener('change', () => {
    const tone = form.elements.mode.value === 'tone';
    form.querySelector('[data-tone]').hidden = !tone;
    form.elements.tone.required = tone;
  });
  byId('story-edit').addEventListener('click', () => {
    resetEdit();
    const start = editor.selectionStart, end = editor.selectionEnd;
    const text = editor.value.slice(start, end);
    const valid = !editor.hidden && !!text.trim() && Array.from(text).length <= 3000;
    selection = {start, end, text, body: editor.value};
    suggestion = '';
    rewrite.querySelector('[data-edit-tip]').hidden = valid;
    form.hidden = !valid;
    form.querySelector('[data-before]').textContent = valid ? text : '';
    rewrite.showModal();
  });
  byId('story-apply').addEventListener('click', async () => {
    if (!suggestion || editor.value !== selection.body || editor.hidden || workspace.isBusy()) {
      form.querySelector('[role=status]').textContent = messages.changed;
      return;
    }
    editor.setRangeText(suggestion, selection.start, selection.end, 'select');
    editor.dispatchEvent(new Event('input', {bubbles: true}));
    suggestion = '';
    rewrite.close();
    editor.focus();
    await workspace.flush();
  });
})();
