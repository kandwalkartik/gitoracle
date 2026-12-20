// Run with Node 22.7+ using node --test tests/dashboard.test.mjs
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import test from 'node:test'
import { indexGraph, project } from '../dashboard/graph.js'

const sample = new URL('../dashboard/sample.json', import.meta.url)
const { report } = JSON.parse(readFileSync(sample, 'utf8'))
const graph = indexGraph(report)

test('each sample node opens evidence for the represented change, path or test', () => {
  const { columns, links } = project(graph, '', false)
  assert.deepEqual(columns.map(col => col.length), [3, 3, 4])
  assert.equal(links.length, 7)
  for (const n of columns[0]) {
    assert.ok(report.changes.some(c => c.symbol === n.id))
  }
  for (const n of columns[1]) {
    const [kind, index] = n.detail.split(':')
    assert.equal(kind, 'findings')
    assert.equal(report.findings[index].subject, n.id)
  }
  for (const n of columns[2]) {
    const [kind, index] = n.detail.split(':')
    assert.equal(kind, 'tests')
    assert.equal(report.test_impact.test_cases[index].test_id, n.id)
  }
})

test('focus limits the roots and keeps paths for a removed symbol', () => {
  const removed = report.changes.find(c => c.kind === 'REMOVED').symbol
  const { columns } = project(graph, removed, true)
  assert.deepEqual(columns[0].map(n => n.id), [removed])
  assert.ok(columns.flat().some(n => n.id.endsWith('test_refund')))
  for (const path of graph.byRoot.get(removed)) {
    assert.ok(report.findings[Number(path.detail.split(':')[1])].base_evidence.length)
  }
})

test('dependency paths still display without matching tests', () => {
  const plain = indexGraph({ ...report, test_impact: { test_cases: [] } })
  const { columns, links } = project(plain, '', false)
  assert.ok(links.length > 0)
  assert.ok(columns.every(col => col.length <= 4))
  assert.ok(columns.flat().every(node => node.description !== 'Test'))
})

test('an unchanged comparison has no invented nodes or edges', () => {
  const empty = indexGraph({ changes: [], findings: [], test_impact: { test_cases: [] } })
  const { nodes, links } = project(empty, '', false)
  assert.deepEqual(nodes, [])
  assert.deepEqual(links, [])
})
