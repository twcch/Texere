'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../static/js/discovery.js'), 'utf8');

function fixture({narrow, genres = null}) {
  const panel = {open: true};
  const media = {
    matches: narrow,
    addEventListener(type, callback) {
      assert.equal(type, 'change');
      this.change = callback;
    },
  };
  vm.runInNewContext(source, {
    window: {matchMedia: () => media},
    document: {querySelector: selector => selector === '[data-discovery-filters]' ? panel : genres},
  });
  return {panel, resize(matches) { media.matches = matches; media.change(); }};
}

test('filters open when the viewport grows past the mobile disclosure', () => {
  const {panel, resize} = fixture({narrow: true});
  assert.equal(panel.open, false);
  resize(false);
  assert.equal(panel.open, true);
  resize(true);
  assert.equal(panel.open, true, 'a reader editing filters can keep using them after rotation');
});

test('desktop filters start visible and the selected genre scrolls into view within the row', () => {
  const genres = {
    scrollLeft: 10, clientWidth: 320, scrollWidth: 560,
    getBoundingClientRect: () => ({left: 20}),
    querySelector: () => ({offsetWidth: 80, getBoundingClientRect: () => ({left: 360})}),
  };
  const {panel} = fixture({narrow: false, genres});
  assert.equal(panel.open, true);
  assert.equal(genres.scrollLeft, 230);
});
