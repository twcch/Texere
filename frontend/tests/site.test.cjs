'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const source = fs.readFileSync(require('node:path').join(__dirname, '../static/js/site.js'), 'utf8');

function node(document) {
  const handlers = {};
  return {
    hidden: true, dataset: {}, attributes: {},
    addEventListener(type, callback) { (handlers[type] ||= []).push(callback); },
    dispatch(type, event = {}) {
      const e = { target: this, preventDefault() { this.prevented = true; }, stopPropagation() { this.stopped = true; }, ...event };
      for (const callback of handlers[type] || []) callback(e);
      return e;
    },
    setAttribute(name, value) { this.attributes[name] = value; },
    focus() { document.activeElement = this; },
    getClientRects() { return [{}]; },
    hasAttribute(name) { return name in this.attributes; },
  };
}

test('insufficient credit dialog traps Tab, closes with Escape and restores the initiating control', () => {
  const document = {}, window = {};
  const dialog = node(document), cancel = node(document), topup = node(document), trigger = node(document);
  const body = { dataset: { template: '可用 {balance}' } };
  dialog.querySelectorAll = () => [cancel, topup];
  document.getElementById = id => id === 'insufficient-dialog' ? dialog : body;
  document.querySelector = () => null;
  trigger.focus();
  vm.runInNewContext(source, { window, document });
  window.showInsufficientDialog(42);
  assert.equal(document.activeElement, cancel);
  assert.equal(body.textContent, '可用 42');
  const reverseTab = dialog.dispatch('keydown', { key: 'Tab', shiftKey: true });
  assert.equal(reverseTab.prevented, true);
  assert.equal(reverseTab.stopped, true, 'Tab must not reach another dialog behind the active one');
  assert.equal(document.activeElement, topup);
  assert.equal(dialog.dispatch('keydown', { key: 'Tab' }).prevented, true);
  assert.equal(document.activeElement, cancel);
  dialog.dispatch('keydown', { key: 'Escape' });
  assert.equal(dialog.hidden, true);
  assert.equal(document.activeElement, trigger);
});

test('mobile navigation exposes its state and closes on Escape, outside clicks and keyboard departure', () => {
  const document = {}, window = {}, timers = [];
  Object.assign(document, node(document));
  const nav = node(document), trigger = node(document), links = node(document), outside = node(document);
  const firstLink = node(document);
  links.querySelector = () => firstLink;
  trigger.closest = () => nav;
  nav.querySelector = () => links;
  nav.contains = target => [nav, trigger, links, firstLink].includes(target);
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-nav-toggle]' ? trigger : null;
  vm.runInNewContext(source, { window, document, setTimeout: callback => timers.push(callback) });
  assert.equal(trigger.hidden, false);
  assert.equal(nav.dataset.enhanced, 'true');
  trigger.dispatch('click');
  assert.equal(trigger.attributes['aria-expanded'], 'true');
  assert.equal(document.activeElement, firstLink);
  nav.dispatch('keydown', { key: 'Escape' });
  assert.equal(trigger.attributes['aria-expanded'], 'false');
  assert.equal(document.activeElement, trigger);
  trigger.dispatch('click');
  document.dispatch('click', { target: outside });
  assert.equal(nav.dataset.expanded, 'false');
  trigger.dispatch('click');
  outside.focus();
  nav.dispatch('focusout');
  timers.forEach(callback => callback());
  assert.equal(nav.dataset.expanded, 'false');
  trigger.dispatch('click');
  nav.dispatch('click', { target: { closest: () => ({}) } });
  assert.equal(nav.dataset.expanded, 'false', 'opening a toolbar panel must dismiss mobile destinations');
});

test('icon search focuses on opening, closes with Escape and keeps its entered query', () => {
  const document = {}, window = {};
  Object.assign(document, node(document));
  const search = node(document), trigger = node(document), input = node(document);
  search.querySelector = selector => selector === 'summary' ? trigger : input;
  search.contains = target => [search, trigger, input].includes(target);
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-nav-search-disclosure]' ? search : null;
  vm.runInNewContext(source, { window, document });
  input.value = '星河';
  search.open = true;
  search.dispatch('toggle');
  assert.equal(document.activeElement, input);
  const escape = search.dispatch('keydown', { key: 'Escape', target: input });
  assert.equal(escape.prevented, true);
  assert.equal(escape.stopped, true);
  assert.equal(search.open, false);
  assert.equal(document.activeElement, trigger);
  assert.equal(input.value, '星河');
});

test('icon search closes on outside clicks and keyboard departure without stealing outside focus', () => {
  const document = {}, window = {}, timers = [];
  Object.assign(document, node(document));
  const search = node(document), trigger = node(document), input = node(document), outside = node(document);
  search.querySelector = selector => selector === 'summary' ? trigger : input;
  search.contains = target => [search, trigger, input].includes(target);
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-nav-search-disclosure]' ? search : null;
  vm.runInNewContext(source, { window, document, setTimeout: callback => timers.push(callback) });
  search.open = true;
  document.dispatch('click', { target: input });
  assert.equal(search.open, true);
  outside.focus();
  document.dispatch('click', { target: outside });
  assert.equal(search.open, false);
  assert.equal(document.activeElement, outside);
  search.open = true;
  search.dispatch('focusout');
  timers.forEach(callback => callback());
  assert.equal(search.open, false);
  assert.equal(document.activeElement, outside);
});

test('account menu Escape closes only the inner menu and arrow keys enter its links', () => {
  const document = {}, window = {};
  Object.assign(document, node(document));
  const menu = node(document), trigger = node(document), panel = node(document);
  const hiddenBalance = node(document), first = node(document), last = node(document);
  hiddenBalance.getClientRects = () => [];
  menu.querySelector = selector => selector === '[data-nav-menu-trigger]' ? trigger : panel;
  menu.contains = target => [menu, trigger, panel, first, last].includes(target);
  panel.querySelectorAll = () => [hiddenBalance, first, last];
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-nav-menu]' ? menu : null;
  vm.runInNewContext(source, { window, document });
  menu.dispatch('keydown', { key: 'ArrowDown', target: trigger });
  assert.equal(panel.hidden, false);
  assert.equal(document.activeElement, first);
  const escape = menu.dispatch('keydown', { key: 'Escape', target: first });
  assert.equal(escape.stopped, true, 'Escape must not close the surrounding mobile navigation');
  assert.equal(panel.hidden, true);
  assert.equal(document.activeElement, trigger);
  menu.dispatch('keydown', { key: 'ArrowUp', target: trigger });
  assert.equal(document.activeElement, last);
});

test('icon account menu controls native disclosure state and closes when keyboard focus leaves', () => {
  const document = {}, window = {}, timers = [];
  Object.assign(document, node(document));
  const menu = node(document), trigger = node(document), panel = node(document), outside = node(document);
  menu.querySelector = selector => selector === '[data-nav-menu-trigger]' ? trigger : panel;
  menu.contains = target => [menu, trigger, panel].includes(target);
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-nav-menu]' ? menu : null;
  vm.runInNewContext(source, { window, document, setTimeout: callback => timers.push(callback) });
  const click = trigger.dispatch('click');
  assert.equal(click.prevented, true, 'native summary must not toggle a second time after JS');
  assert.notEqual(click.stopped, true, 'other toolbar panels must still receive the outside click');
  assert.equal(menu.open, true);
  assert.equal(panel.hidden, false);
  outside.focus();
  menu.dispatch('focusout');
  timers.forEach(callback => callback());
  assert.equal(menu.open, false);
  assert.equal(panel.hidden, true);
  assert.equal(document.activeElement, outside);
});

test('back-to-top is absent from keyboard navigation until visible and respects reduced motion', () => {
  const document = {}, window = node(document);
  const button = node(document), classes = new Set();
  button.classList = { toggle(name, enabled) { enabled ? classes.add(name) : classes.delete(name); } };
  document.getElementById = () => null;
  document.querySelector = selector => selector === '[data-back-to-top]' ? button : null;
  window.pageYOffset = 0;
  window.requestAnimationFrame = callback => callback();
  window.matchMedia = () => ({ matches: true });
  window.scrollTo = options => { window.scrolled = options; };
  vm.runInNewContext(source, { window, document });
  assert.equal(button.tabIndex, -1);
  assert.equal(button.attributes['aria-hidden'], 'true');
  window.pageYOffset = 600;
  window.dispatch('scroll');
  assert.equal(button.tabIndex, 0);
  assert.equal(button.attributes['aria-hidden'], 'false');
  assert.equal(classes.has('is-visible'), true);
  button.dispatch('click');
  assert.equal(window.scrolled.top, 0);
  assert.equal(window.scrolled.behavior, 'auto');
  window.pageYOffset = 0;
  window.dispatch('scroll');
  assert.equal(button.tabIndex, -1);
});
