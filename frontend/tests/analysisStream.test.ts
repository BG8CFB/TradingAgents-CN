import assert from 'node:assert/strict'
import test from 'node:test'
import {
  AnalysisStreamAccumulator,
  createFragmentRecord,
  type StreamFrameLike,
} from '../src/stores/analysisStream.ts'

function frame(
  seq: unknown,
  event_type: string,
  agent_key = 'market',
  payload?: Record<string, unknown>,
): StreamFrameLike {
  return { seq, event_type, agent_key, payload }
}

test('断线清空残片但保留游标，重连后旧片段不复活', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(1, 'text_delta', 'market', { text: '甲' }))
  stream.apply(frame(2, 'thinking_delta', 'market', { text: '想' }))
  stream.clearFragments()
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '' })

  assert.equal(stream.apply(frame(1, 'text_delta', 'market', { text: '旧' })), null)
  assert.equal(stream.apply(frame(2, 'thinking_delta', 'market', { text: '旧想' })), null)
  assert.deepEqual(stream.apply(frame(3, 'text_delta', 'market', { text: '乙' })), {
    agentKey: 'market',
    text: '乙',
  })
  assert.deepEqual(stream.getFragments('market'), { text: '乙', thinking: '' })
})

test('同节点同通道按递增序号拼接，重复与过序帧被丢弃', () => {
  const stream = new AnalysisStreamAccumulator()
  assert.deepEqual(stream.apply(frame(2, 'text_delta', 'market', { text: 'A' })), {
    agentKey: 'market',
    text: 'A',
  })
  assert.equal(stream.apply(frame(2, 'text_delta', 'market', { text: '重复' })), null)
  assert.equal(stream.apply(frame(1, 'text_delta', 'market', { text: '过序' })), null)
  assert.deepEqual(stream.apply(frame(4, 'text_delta', 'market', { text: 'B' })), {
    agentKey: 'market',
    text: 'AB',
  })
  assert.deepEqual(stream.apply(frame(3, 'thinking_delta', 'market', { text: 'T' })), {
    agentKey: 'market',
    thinking: 'T',
  })
  assert.equal(stream.apply(frame(3, 'thinking_delta', 'market', { text: '重复' })), null)
  assert.deepEqual(stream.apply(frame(5, 'thinking_delta', 'market', { text: 'U' })), {
    agentKey: 'market',
    thinking: 'TU',
  })
  assert.deepEqual(stream.apply(frame(6, 'text_delta', 'market', {})), { agentKey: 'market' })
  assert.equal(stream.apply(frame(6, 'text_delta', 'market', { text: '迟到' })), null)
  assert.deepEqual(stream.getFragments('market'), { text: 'AB', thinking: 'TU' })
})

test('较新终止帧按通道清空，旧终止帧不清新片段', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(5, 'text_delta', 'market', { text: '正文' }))
  stream.apply(frame(6, 'thinking_delta', 'market', { text: '思考' }))

  assert.equal(stream.apply(frame(4, 'llm_response', 'market')), null)
  assert.equal(stream.apply(frame(5, 'llm_response', 'market')), null)
  assert.deepEqual(stream.getFragments('market'), { text: '正文', thinking: '思考' })

  assert.deepEqual(stream.apply(frame(7, 'llm_response', 'market')), {
    agentKey: 'market',
    text: '',
  })
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '思考' })

  assert.equal(stream.apply(frame(6, 'thinking', 'market')), null)
  assert.deepEqual(stream.apply(frame(8, 'thinking', 'market')), {
    agentKey: 'market',
    thinking: '',
  })
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '' })
})

test('agent_end 分别比较通道游标，旧终止不清更晚输出', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(10, 'text_delta', 'market', { text: '新正文' }))
  stream.apply(frame(8, 'thinking_delta', 'market', { text: '旧思考' }))
  assert.deepEqual(stream.apply(frame(9, 'agent_end', 'market')), {
    agentKey: 'market',
    thinking: '',
  })
  assert.deepEqual(stream.getFragments('market'), { text: '新正文', thinking: '' })
  assert.equal(stream.apply(frame(9, 'agent_end', 'market')), null)
  assert.equal(stream.apply(frame(8, 'text_delta', 'market', { text: '旧' })), null)
})

test('终止后的过期片段不复活，更晚一轮可继续拼接', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(10, 'text_delta', 'market', { text: '一' }))
  stream.apply(frame(11, 'llm_response', 'market'))
  assert.equal(stream.apply(frame(10, 'text_delta', 'market', { text: '过期' })), null)
  assert.equal(stream.apply(frame(9, 'text_delta', 'market', { text: '更旧' })), null)
  assert.deepEqual(stream.apply(frame(12, 'text_delta', 'market', { text: '二' })), {
    agentKey: 'market',
    text: '二',
  })
  assert.equal(stream.apply(frame(11, 'llm_response', 'market')), null)
  assert.deepEqual(stream.getFragments('market'), { text: '二', thinking: '' })
})

test('历史补帧与生命周期沿用同一终止规则', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(20, 'text_delta', 'market', { text: '实时新' }))
  stream.apply(frame(21, 'thinking_delta', 'market', { text: '实时想' }))
  assert.equal(stream.apply(frame(19, 'agent_end', 'market')), null)
  assert.equal(stream.apply(frame(18, 'text_delta', 'market', { text: '历史' })), null)
  assert.equal(stream.apply(frame(19, 'thinking', 'market')), null)
  assert.deepEqual(stream.getFragments('market'), { text: '实时新', thinking: '实时想' })

  assert.deepEqual(stream.apply(frame(22, 'llm_response', 'market')), {
    agentKey: 'market',
    text: '',
  })
  assert.deepEqual(stream.apply(frame(23, 'agent_end', 'market')), {
    agentKey: 'market',
    thinking: '',
  })
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '' })
})

test('跨节点独立且支持特殊原型名 agent_key', () => {
  const stream = new AnalysisStreamAccumulator()
  const keys = ['__proto__', 'constructor', 'hasOwnProperty', 'toString', 'market']
  for (const key of keys) {
    assert.deepEqual(stream.apply(frame(7, 'text_delta', key, { text: key })), {
      agentKey: key,
      text: key,
    })
  }
  assert.deepEqual(stream.apply(frame(8, 'agent_end', '__proto__')), {
    agentKey: '__proto__',
    text: '',
  })
  for (const key of keys.slice(1)) {
    assert.deepEqual(stream.getFragments(key), { text: key, thinking: '' })
  }
  assert.deepEqual(stream.getFragments('__proto__'), { text: '', thinking: '' })
  assert.deepEqual(stream.getFragments('unknown'), { text: '', thinking: '' })
  assert.equal(Object.prototype.hasOwnProperty.call(Object.prototype, 'text'), false)
})

test('特殊 agent_key 写入残片记录不污染原型', () => {
  const record = createFragmentRecord()
  record['__proto__'] = 'proto-text'
  record['constructor'] = 'ctor-text'
  assert.equal(Object.getPrototypeOf(record), null)
  assert.equal(record['__proto__'], 'proto-text')
  assert.equal(record['constructor'], 'ctor-text')
  assert.equal(Object.prototype.hasOwnProperty.call(record, '__proto__'), true)
  delete record['__proto__']
  assert.equal(record['__proto__'], undefined)
  assert.equal(({} as Record<string, unknown>).text, undefined)
})

test('reset 清空残片与游标，新任务可从低序号重新拼接', () => {
  const stream = new AnalysisStreamAccumulator()
  stream.apply(frame(100, 'text_delta', 'market', { text: '旧任务' }))
  stream.apply(frame(101, 'thinking_delta', 'market', { text: '旧想法' }))
  stream.reset()
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '' })
  assert.deepEqual(stream.apply(frame(1, 'text_delta', 'market', { text: '新任务' })), {
    agentKey: 'market',
    text: '新任务',
  })
  assert.deepEqual(stream.apply(frame(2, 'thinking_delta', 'market', { text: '新想法' })), {
    agentKey: 'market',
    thinking: '新想法',
  })
})

test('拒绝无效序号、非法节点键与非流式帧类型', () => {
  const stream = new AnalysisStreamAccumulator()
  const invalidSeqs: unknown[] = [
    -1,
    1.5,
    Number.NaN,
    Number.POSITIVE_INFINITY,
    Number.MAX_SAFE_INTEGER + 1,
    undefined,
    '3',
    null,
  ]
  for (const seq of invalidSeqs) {
    assert.equal(
      stream.apply({ agent_key: 'market', event_type: 'text_delta', seq, payload: { text: 'x' } }),
      null,
    )
  }
  assert.equal(stream.apply({ agent_key: '', event_type: 'text_delta', seq: 1 }), null)
  assert.equal(stream.apply({ agent_key: 7, event_type: 'text_delta', seq: 1 }), null)
  assert.equal(stream.apply({ agent_key: 'market', event_type: 'tool_call', seq: 1 }), null)
  assert.equal(stream.apply(null), null)
  assert.deepEqual(stream.getFragments('market'), { text: '', thinking: '' })
  assert.deepEqual(
    stream.apply({ agent_key: 'market', event_type: 'text_delta', seq: 0, payload: { text: '零' } }),
    { agentKey: 'market', text: '零' },
  )

  const protectedStream = new AnalysisStreamAccumulator()
  protectedStream.apply(frame(2, 'text_delta', 'market', { text: '保留' }))
  for (const seq of invalidSeqs) {
    assert.equal(protectedStream.apply({ agent_key: 'market', event_type: 'agent_end', seq }), null)
  }
  assert.deepEqual(protectedStream.getFragments('market'), { text: '保留', thinking: '' })
})
