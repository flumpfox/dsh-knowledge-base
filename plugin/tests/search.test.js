/**
 * The bridge between the plugin and the engine's relaxed search.
 *
 * `kb_search` asks the engine only when the strict expression fills fewer hits
 * than asked for, so this file covers exactly that call: a mistyped term comes
 * back corrected with a note, a base without an index is an empty answer rather
 * than an exception, and the engine never rebuilds inside the call.
 */
import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { test } from 'node:test'
import { DatabaseSync } from 'node:sqlite'
import { fileURLToPath } from 'node:url'
import { hitSourceUrl, indexLayout, renderStatus } from '../index.js'
import { engineSearch, logSearchMiss, missLogPath, readSearchMisses, searchMissStats } from '../server.js'
import { findPython } from '../../tools/lib/python.mjs'

// The opt-out switch is a user setting, not a test input: a machine that turns
// the miss log off must still run these cases.
delete process.env.KB_MISS_LOG

const HERE = dirname(fileURLToPath(import.meta.url))
const ROOT = resolve(HERE, '..', '..')
const ENGINE = join(ROOT, 'engine', 'kb.py')
const PYTHON = process.env.KB_PYTHON || findPython()

function article(id, title, space, body) {
  return `---\nid: ${id}\ntitle: ${title}\nspace: ${space}\n`
    + 'source_updated: 2026-01-15\nstatus: current\n---\n\n' + body + '\n'
}

/** A two-article base whose index was built by the checkout's engine. */
function makeBase() {
  const root = mkdtempSync(join(tmpdir(), 'kb-search-'))
  mkdirSync(join(root, 'dba'), { recursive: true })
  writeFileSync(join(root, 'dba', 'failover--101.md'),
    article('101', 'Patroni failover', 'dba',
      'failover переключает лидера между центрами, patroni проверяет кластер.'), 'utf8')
  writeFileSync(join(root, 'dba', 'duty--102.md'),
    article('102', 'Дежурство и эскалация', 'ops',
      'дежурный принимает алерт и открывает runbook.'), 'utf8')
  execFileSync(PYTHON, [ENGINE, '--kb', root, 'index'], { stdio: 'ignore' })
  return root
}

test('a mistyped term comes back corrected, and says so', async () => {
  const root = makeBase()
  try {
    const answer = await engineSearch(root, 'patrni failover', { limit: 3 })
    assert.equal(answer.hits[0]?.id, '101', JSON.stringify(answer.hits))
    assert.match(answer.note, /corrected "patrni" to "patroni"/)
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('the strict answer stays first and the engine call rebuilds nothing', async () => {
  const root = makeBase()
  try {
    const before = statSync(join(root, 'kb.sqlite')).mtimeMs
    const answer = await engineSearch(root, 'patroni failover', { limit: 3 })
    assert.equal(answer.hits[0]?.id, '101')
    assert.equal(statSync(join(root, 'kb.sqlite')).mtimeMs, before, 'the index must not be rebuilt')
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('a base without an index is an empty answer, not a throw', async () => {
  const root = mkdtempSync(join(tmpdir(), 'kb-search-'))
  try {
    assert.deepEqual(await engineSearch(root, 'anything', { limit: 3 }), { hits: [], note: '' })
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('the index layout says whether typo correction can run', () => {
  const root = makeBase()
  try {
    assert.deepEqual(indexLayout(root), { version: 4, relaxed: true })
    const db = new DatabaseSync(join(root, 'kb.sqlite'))
    try {
      db.exec('DROP TABLE vocab')
      db.exec('PRAGMA user_version = 3')
    } finally {
      db.close()
    }
    assert.deepEqual(indexLayout(root), { version: 3, relaxed: false })
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})

test('a status block names a stale index and counts the misses', () => {
  const base = {
    id: 'wiki', name: 'Wiki', kind: 'confluence', root: 'C:/kb/wiki', isDefault: true,
    reachable: true, articles: 3, spaces: ['dba'], statuses: ['current'], lastIngest: '2026-01-15',
    newestSource: '2026-01-15', dueForReview: 0, indexLag: false, indexLayout: 3, relaxed: false,
  }
  const stale = renderStatus({ bases: [base], reached: ['wiki'], misses: 2, missLog: 'C:/kb/search-misses.jsonl' })
  assert.match(stale, /index layout 3: typo correction is off, run kb\.py index/)
  assert.match(stale, /search misses logged: 2 \(C:\/kb\/search-misses\.jsonl\)/)
  const current = renderStatus({
    bases: [{ ...base, indexLayout: 4, relaxed: true }], reached: ['wiki'], misses: 0, missLog: '',
  })
  assert.doesNotMatch(current, /typo correction is off/)
  assert.doesNotMatch(current, /search misses logged/)
})

test('a miss is one JSON line, and the stats count it', () => {
  const home = mkdtempSync(join(tmpdir(), 'kb-misses-'))
  try {
    assert.ok(logSearchMiss({ source: 'wiki', query: 'pgbounser', hits: 0, corrected: false }, home))
    assert.ok(logSearchMiss({ source: 'wiki', query: 'patrni failover', hits: 1, corrected: true }, home))
    const misses = readSearchMisses({ home })
    assert.equal(misses.length, 2)
    assert.equal(misses[1].query, 'patrni failover')
    assert.equal(misses[1].corrected, true)
    assert.match(misses[0].at, /^\d{4}-\d{2}-\d{2}T/)
    assert.deepEqual(searchMissStats(home), { count: 2, lastAt: misses[1].at })
  } finally {
    rmSync(home, { recursive: true, force: true })
  }
})

test('the miss log rotates instead of growing, and a missing home is not fatal', () => {
  const home = mkdtempSync(join(tmpdir(), 'kb-misses-'))
  try {
    assert.ok(logSearchMiss({ query: 'one' }, home, 0))
    assert.ok(logSearchMiss({ query: 'two' }, home, 0))
    assert.ok(existsSync(`${missLogPath(home)}.old`), 'the previous file must be kept as .old')
    assert.equal(readSearchMisses({ home }).at(-1).query, 'two')
    assert.equal(logSearchMiss({ query: 'three' }, join(home, 'absent')), false)
  } finally {
    rmSync(home, { recursive: true, force: true })
  }
})

test('a chat hit links its message from the frontmatter, never a wiki page', () => {
  const root = mkdtempSync(join(tmpdir(), 'kb-hit-'))
  try {
    mkdirSync(join(root, 'ops'), { recursive: true })
    writeFileSync(join(root, 'ops', 'thread--m1.md'),
      '---\nid: m1\ntitle: Thread\nspace: "#ops"\n'
      + 'source_url: "https://chat.example.local/channel/ops?msg=m1"\n'
      + 'source_updated: 2026-01-15\nstatus: current\n---\n\nbody\n', 'utf8')
    const base = { id: 'chat', name: 'Chat', type: 'rocketchat', root, baseUrl: 'https://chat.example.local' }
    assert.equal(hitSourceUrl(base, { id: 'm1', path: 'ops/thread--m1.md' }),
      'https://chat.example.local/channel/ops?msg=m1')
    // Without its file a chat hit has nothing to derive, and an empty value is
    // better than an invented wiki address.
    assert.equal(hitSourceUrl(base, { id: 'm1', path: 'ops/gone.md' }), '')
  } finally {
    rmSync(root, { recursive: true, force: true })
  }
})
