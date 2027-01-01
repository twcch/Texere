/* 章節閱讀時間只用正文估算。空稿尚未進入編輯時，改以預設篇幅預覽。 */
(function (root) {
  'use strict';
  const charsPerMinute = 400;

  function mount(doc, countWords, Observer) {
    const note = doc.getElementById('studio-read-time');
    const focus = doc.getElementById('studio-focus-time');
    const editor = doc.getElementById('content-editor');
    const count = doc.getElementById('content-editor-count');
    const generating = doc.getElementById('gen-indicator');
    const meta = doc.getElementById('chapter-meta');
    if (!note || !focus || !editor || !count || !generating || !meta) return;
    const label = note.querySelector('span');
    const copy = note.dataset;

    function update() {
      if (!generating.hidden) {
        note.hidden = focus.hidden = true;
        return;
      }
      // 編輯時沿用工作台每個影格算好的字數，避免每次按鍵重新掃描長稿。
      const digits = !editor.hidden && count.dataset.words && count.dataset.words.replace(/\D/g, '');
      const words = digits ? Number(digits) : countWords(editor.value);
      const chars = words || (editor.hidden ? Number(copy.defaultChars) : 0);
      const minutes = Math.ceil(chars / charsPerMinute);
      const template = words ? copy.text : copy.draftText;
      const text = minutes > 0 && template ? template.replace(/\{n\}/g, minutes) : '';
      if (note.hidden !== !text) note.hidden = focus.hidden = !text;
      if (label.textContent !== text) label.textContent = focus.textContent = text;
      const hint = (words ? copy.hint : copy.draftHint) || '';
      if (note.title !== hint) note.title = focus.title = hint;
    }

    const observer = new Observer(update);
    observer.observe(count, { attributes: true, attributeFilter: ['data-words', 'hidden'] });
    observer.observe(generating, { attributes: true, attributeFilter: ['hidden'] });
    observer.observe(meta, { childList: true });
    update();
  }

  if (typeof module === 'object' && module.exports) module.exports = mount;
  else mount(root.document, root.Texere.formAssist.countWords, root.MutationObserver);
})(globalThis);
