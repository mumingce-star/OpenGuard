import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import ts from 'typescript';
import { runtime } from './runtime.mjs';

const phrases = /并不代表|并不等于|并不表示|不代表|不等于|不表示|现在还不能说明|不能说明|不能据此|不能视为|不能仅凭|不可视为|不视为|互不等同|尚未建立|暂不能确认|不能证明|不证明|尚不能/g;
const inventedClaims = /已核验通过|可放心商用|无任何风险|禁止商用|已违规|义务已履行/g;
const frozenDiff = 'services/scanDiff.ts';
const printer = ts.createPrinter({ removeComments: true });

function enumerateSources(prefix = '') {
  return readdirSync(new URL('../src/' + prefix, import.meta.url), { withFileTypes: true })
    .flatMap(entry => {
      const name = prefix + entry.name;
      if (entry.isDirectory()) return enumerateSources(name + '/');
      return entry.isFile() && /\.tsx?$/.test(name) ? [name] : [];
    });
}

function sourceWithoutComments(name, code) {
  const syntax = ts.createSourceFile(name, code, ts.ScriptTarget.Latest, true);
  assert.equal(syntax.parseDiagnostics.length, 0, name);
  const literalValues = [];
  function visit(item) {
    if (ts.isStringLiteralLike(item)) literalValues.push(item.text);
    ts.forEachChild(item, visit);
  }
  visit(syntax);
  return { printed: printer.printFile(syntax), literalValues };
}

const sources = enumerateSources().map(name => {
  const code = readFileSync(new URL('../src/' + name, import.meta.url), 'utf8');
  return { name, ...sourceWithoutComments(name, code) };
});

function findPhrases(entries, expression) {
  return entries.flatMap(({name, printed, literalValues}) => {
    const matches = new Set([printed, ...literalValues].flatMap(value => value.match(expression) ?? []));
    return Array.from(matches, wording => name + ' · ' + wording);
  });
}

test('the 19 defensive phrases stay out of the editable workbench source', () => {
  assert.equal(phrases.source.split('|').length, 19);
  assert.ok(sources.some(entry => entry.name === frozenDiff), 'the only exemption exists');
  assert.deepEqual(findPhrases(sources.filter(entry => entry.name !== frozenDiff), phrases), []);
});

test('comment omission still catches JSX text and escaped string copy', () => {
  const testSource = String.raw  `const usage = <span>不等于</span>; const phrase = '\u4e0d代表'; // 尚不能`;
  const checked = { name: 'sample.tsx', ...sourceWithoutComments('sample.tsx', testSource) };
  assert.deepEqual(findPhrases([checked], phrases), ['sample.tsx · 不等于', 'sample.tsx · 不代表']);
});

test('workbench source avoids unsupported permission, violation and fulfillment conclusions', () => {
  assert.deepEqual(findPhrases(sources, inventedClaims), []);
});

test('central legal statements and the Report V2 1.2 root wording remain exact', () => {
  const notice = /不构成法律意见/g;
  const governed = sources.filter(({printed}) => printed.match(notice)?.length);
  const owners = {
    'components/LicenseCompatibilityPanel.tsx': 'OpenGuard 不构成法律意见',
    'pages/Report.tsx': 'OpenGuard 不构成法律意见',
    'services/model.ts': '不构成法律意见',
    'services/rulesWorkbench.ts': 'OpenGuard 不构成法律意见',
  };
  assert.deepEqual(governed.map(entry => entry.name).sort(), Object.keys(owners).sort());
  for (const {name, printed} of governed) {
    assert.equal(printed.match(notice)?.length, 1, name);
    assert.ok(printed.includes(owners[name]), name);
  }
  const report = sources.find(entry => entry.name === 'pages/ReportV2.tsx');
  assert.ok(report?.literalValues.includes('此归档未记录已核验的根许可证原件'));
});

test('the filter toolbar preserves search glyph space and the Resources shortcut inset', () => {
  const sheet = readFileSync(new URL('../src/styles/workspace-v3.css', import.meta.url), 'utf8');
  const shorthand = '& .og-filters .og-field :is(input, select)';
  const generalInset = /& \.og-filters \.og-field \.og-search-control > input,\s*& \.og-v3-resources \.og-search-control > input\s*\{\s*padding-left:\s*(\d+)px/;
  const shortcutInset = /& \.og-filters \.og-field \.og-search-control:has\(> kbd\) > input\s*\{\s*padding-right:\s*(\d+)px/;
  const glyphRule = generalInset.exec(sheet);
  const shortcutRule = shortcutInset.exec(sheet);
  assert.ok(sheet.includes(shorthand));
  assert.ok(glyphRule && glyphRule.index > sheet.lastIndexOf(shorthand));
  assert.ok(Number(glyphRule[1]) >= 38);
  assert.ok(shortcutRule && shortcutRule.index > glyphRule.index);
  assert.ok(Number(shortcutRule[1]) >= 38);
});

test('current and saved backend summaries keep their facts and exact findings', () => {
  const { presentProjectSummary } = runtime().load('services/assessmentPresentation.ts');
  const current = [
    '本次扫描未记录根目录许可证文件，建议核对许可证存放位置和扫描范围。',
    '本次扫描未记录组件，建议检查依赖清单和扫描范围。',
    '本次扫描未记录 AI 资产，建议核对模型、数据、素材和 API 清单。',
  ];
  const legacy = [
    '本次结果尚未建立根目录许可文件观察。',
    '本次未记录组件。',
    '本次未识别到AI资产记录。',
  ];
  const reasoning = '授权或用途证据仍有缺口。请优先核对待确认项。';
  const convert = lines => presentProjectSummary(lines.join('\n') + '\n\n' + reasoning);
  for (const lines of [current, legacy]) {
    const shown = convert(lines);
    assert.equal(shown.conclusion, reasoning);
    assert.deepEqual(Array.from(shown.facts, row => row.label), ['许可证线索', '组件声明', 'AI 资产']);
    assert.match(shown.facts[0].note, /核对许可证的存放位置和扫描范围/);
  }
  const found = convert(['组件共2条：直接依赖声明2条。分类依据为声明字段和扫描位置，交付前请核对实际文件清单。']);
  assert.equal(found.facts[0].detail, '直接依赖声明2条');
});
