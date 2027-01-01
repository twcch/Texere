/* 沒有近期速度時以每秒 25 字概估。區間供規劃，不參與點數計費。 */
(function (root) {
  'use strict';
  function estimate(chars, speed, messages) {
    const observed = Number.isFinite(speed) && speed > 0;
    const minutes = Math.max(1, chars) * (observed ? speed : 40) / 60000;
    const low = Math.max(1, Math.floor(minutes * .7));
    const high = Math.max(low + 1, Math.ceil(minutes * 1.5));
    const args = {low, high, source: observed ? messages.history : messages.baseline};
    return messages.eta.replace(/\{(low|high|source)\}/g, (_, key) => args[key]);
  }
  if (typeof module === 'object' && module.exports) module.exports = estimate;
  else (root.Texere = root.Texere || {}).generationTime = estimate;
})(globalThis);
