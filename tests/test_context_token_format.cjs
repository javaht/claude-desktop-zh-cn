const assert = require('node:assert/strict');
const fs = require('node:fs');

// 只执行仓库生成的格式化片段，不加载客户端文件。
const [sidebar, popup, overflow, popupOverflow, row, chart] = JSON.parse(fs.readFileSync(0, 'utf8'));
const compact = { notation: 'compact', maximumFractionDigits: 1, useGrouping: true };
const bidi = (_, text) => text;
for (const locale of ['zh-CN', 'zh-TW', 'zh-HK', 'fr-FR']) {
  const intl = {
    locale,
    formatNumber: (value, options) => new Intl.NumberFormat(locale, options).format(value),
    formatMessage: ({ id }, { over }) => (assert.equal(id, 'rjBdvy5scH'), over),
  };
  const counts = new Function('D', 'ne', row.slice(row.indexOf('let __claudeZhContextNumber')) + ';return N;')(() => intl, compact);
  const chartValue = new Function('A', 'ne', 'return ' + chart.split('),Y=')[0])(intl, compact);
  for (const [value, expected] of [[9946, null], [10000, '10K'], [117000, '117K'], [500000, '500K'], [1000000, '1M'], [1250000, '1.3M']]) {
    const text = locale === 'fr-FR' || expected === null ? intl.formatNumber(value, compact) : expected;
    assert.equal(counts({ value }), text);
    assert.equal(chartValue(value), text);
    for (const [snippet, name] of [[overflow, 'z'], [popupOverflow, 'ge']]) {
      const format = new Function('T', 'N', 'E', 'J', snippet + ';return ' + name)(bidi, compact, bidi, compact);
      assert.equal(format(intl, value), text);
    }
  }
  for (const snippet of [sidebar, popup]) {
    const summary = new Function('e', 'Ie', 'Nt', 'E', 'J', 't', 'n', 'r',
      snippet + ';return {summary:a(t)+" / "+a(n),contextPct:Math.round(t/n*100)};');
    const expected = locale === 'fr-FR'
      ? `${intl.formatNumber(117000, compact)} / ${intl.formatNumber(500000, compact)}` : '117K / 500K';
    assert.deepEqual(summary(intl, bidi, compact, bidi, compact, 117000, 500000, false), { summary: expected, contextPct: 23 });
  }
}
console.log('PASS: 上下文汇总、明细和超额数字格式');
