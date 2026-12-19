import test from 'node:test'
import assert from 'node:assert/strict'
import {
  parseInjectedExperiences,
  parseModelExperienceRefs,
  resolveReportExperiences,
} from '../src/utils/reportExperiences.ts'

test('实际注入：保留台账快照，缺版本记 null，缺摘要标 missingEvidence', () => {
  const items = parseInjectedExperiences([
    { entry_id: 'e1', summary: '经验一', version: 3 },
    { entry_id: 'e2', summary: '经验二' },
    { entry_id: 'e3', version: 2 },
    { entry_id: 'e4', summary: '', version: 0 },
  ])
  assert.deepEqual(items, [
    { entry_id: 'e1', text: '经验一', version: 3, source: 'injected', missingEvidence: false },
    { entry_id: 'e2', text: '经验二', version: null, source: 'injected', missingEvidence: false },
    { entry_id: 'e3', text: '', version: 2, source: 'injected', missingEvidence: true },
    { entry_id: 'e4', text: '', version: null, source: 'injected', missingEvidence: true },
  ])
})

test('实际注入：重复 entry_id 去重，并优先补全缺失摘要与版本', () => {
  const items = parseInjectedExperiences([
    { entry_id: 'dup', summary: '', version: null },
    { entry_id: 'dup', summary: '补全后的摘要', version: 2 },
    { entry_id: 'dup', summary: '重复摘要', version: 4 },
    { entry_id: 'a1', summary: '同文' },
    { entry_id: 'a2', summary: '同文' },
  ])
  assert.equal(items.length, 3)
  assert.deepEqual(items[0], {
    entry_id: 'dup',
    text: '补全后的摘要',
    version: 2,
    source: 'injected',
    missingEvidence: false,
  })
  assert.deepEqual(
    items.slice(1).map((item) => item.entry_id),
    ['a1', 'a2'],
  )
})

test('实际注入：非法结构与非法字段被跳过或归一', () => {
  assert.deepEqual(parseInjectedExperiences(undefined), [])
  assert.deepEqual(parseInjectedExperiences({}), [])
  assert.deepEqual(parseInjectedExperiences('bad'), [])
  const items = parseInjectedExperiences([
    null,
    1,
    ['x'],
    {},
    { entry_id: '', summary: '   ' },
    { entry_id: 'ok', summary: { nested: true }, version: '2' },
    { entry_id: 7, summary: '数字 ID', version: Number.NaN },
    { entry_id: 'neg', summary: '负版本', version: -1 },
  ])
  assert.deepEqual(items, [
    { entry_id: 'ok', text: '', version: null, source: 'injected', missingEvidence: true },
    { entry_id: '7', text: '数字 ID', version: null, source: 'injected', missingEvidence: false },
    { entry_id: 'neg', text: '负版本', version: null, source: 'injected', missingEvidence: false },
  ])
})

test('模型自述：兼容字符串与对象字段，并与注入台账同文去重', () => {
  const injected = parseInjectedExperiences([
    { entry_id: 'e1', summary: '已注入经验', version: 1 },
  ])
  const items = parseModelExperienceRefs(
    [
      '  模型字符串经验  ',
      '已注入经验',
      { entry_id: 'm1', lesson: '课程字段' },
      { entry_id: 'm2', title: '标题字段' },
      { entry_id: 'm3', summary: '摘要字段' },
      { entry_id: 'm4', rule: '规则字段' },
      { entry_id: 'm5', summary: '已注入经验' },
      { entry_id: 'm6', summary: { detail: '对象摘要' } },
    ],
    injected,
  )
  assert.deepEqual(
    items.map((item) => [item.entry_id, item.text]),
    [
      ['', '  模型字符串经验  '],
      ['m1', '课程字段'],
      ['m2', '标题字段'],
      ['m3', '摘要字段'],
      ['m4', '规则字段'],
      ['m5', '已注入经验'],
      ['m6', '{"detail":"对象摘要"}'],
    ],
  )
  assert.ok(items.every((item) => item.version === null && item.source === 'model'))
})

test('跨组按编号和摘要核对，不把缺证据的服务端回填行当成模型自述', () => {
  const result = resolveReportExperiences({
    injected_experiences: [
      { entry_id: 'missing', summary: '', version: 2 },
      { entry_id: 'verified', summary: '已核对', version: 1.5 },
    ],
    experience_refs: [
      { entry_id: 'missing', summary: '' },
      { entry_id: 'verified', summary: '已核对' },
      { entry_id: 'different', summary: '已核对' },
      { entry_id: 'verified', summary: '补充解读' },
    ],
  })
  assert.deepEqual(result.model.map(({ entry_id, text }) => [entry_id, text]), [
    ['different', '已核对'],
    ['verified', '补充解读'],
  ])
  assert.equal(result.injected[1].version, null)
})

test('模型自述：同文不同 ID 不误删，完全重复条目去重', () => {
  const items = parseModelExperienceRefs(
    [
      { entry_id: 'id-a', summary: '同一结论' },
      { entry_id: 'id-b', summary: '同一结论' },
      { entry_id: 'id-a', summary: '同一结论' },
      '匿名相同摘要',
      '匿名相同摘要',
      { entry_id: 'id-c', summary: '同一结论' },
    ],
    [],
  )
  assert.deepEqual(
    items.map((item) => [item.entry_id, item.text]),
    [
      ['id-a', '同一结论'],
      ['id-b', '同一结论'],
      ['', '匿名相同摘要'],
      ['id-c', '同一结论'],
    ],
  )
})

test('模型自述：非法结构跳过，仅有 ID 的对象保留占位', () => {
  assert.deepEqual(parseModelExperienceRefs(undefined, []), [])
  assert.deepEqual(parseModelExperienceRefs({ raw: [] }, []), [])
  const items = parseModelExperienceRefs(
    [
      null,
      12,
      ['数组'],
      {},
      '   ',
      { entry_id: 'only-id' },
      { entry_id: '', summary: '   ' },
      { entry_id: 'name', summary: 123 },
    ],
    [],
  )
  assert.deepEqual(
    items.map((item) => [item.entry_id, item.text]),
    [
      ['only-id', ''],
      ['name', '123'],
    ],
  )
})

test('resolveReportExperiences 同时解析两组并整体兜底非法摘要', () => {
  assert.deepEqual(resolveReportExperiences(null), { injected: [], model: [] })
  assert.deepEqual(resolveReportExperiences(['bad']), { injected: [], model: [] })
  const result = resolveReportExperiences({
    injected_experiences: [{ entry_id: 'e1', summary: '台账事实', version: 2 }],
    experience_refs: ['台账事实', { entry_id: 'm1', summary: '模型补充' }],
  })
  assert.deepEqual(result.injected, [
    { entry_id: 'e1', text: '台账事实', version: 2, source: 'injected', missingEvidence: false },
  ])
  assert.deepEqual(result.model, [
    { entry_id: 'm1', text: '模型补充', version: null, source: 'model' },
  ])
})
