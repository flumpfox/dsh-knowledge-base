/**
 * Checks for `tools/check-skill.mjs`.
 *
 * The point of that script is a machine-specific copy, so every case works on a
 * temporary mirror of the repository — the script itself, `engine/kb.py` and
 * `skill/` — and never on the checkout. Two reasons: the default directory is the
 * developer's own ~/.dsh/skills, and `--sync` writes into the tree it runs from,
 * so a test against the real checkout would repair the defect it is meant to
 * detect (and leave the working tree dirty).
 */
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { spawnSync } from 'node:child_process'
import {
  appendFileSync, copyFileSync, cpSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync,
  unlinkSync,
} from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const HERE = dirname(fileURLToPath(import.meta.url))
const REPO = resolve(HERE, '..', '..')

let work
test.beforeEach(() => {
  work = mkdtempSync(join(tmpdir(), 'check-skill-'))
})
test.afterEach(() => {
  if (work) rmSync(work, { recursive: true, force: true })
})

/** A miniature repository: the script, the engine and the skill it compares. */
function mirrorRepo() {
  const root = join(work, 'repo')
  mkdirSync(join(root, 'tools'), { recursive: true })
  mkdirSync(join(root, 'engine'), { recursive: true })
  copyFileSync(join(REPO, 'tools', 'check-skill.mjs'), join(root, 'tools', 'check-skill.mjs'))
  copyFileSync(join(REPO, 'engine', 'kb.py'), join(root, 'engine', 'kb.py'))
  cpSync(join(REPO, 'skill'), join(root, 'skill'), { recursive: true })
  return {
    root,
    script: join(root, 'tools', 'check-skill.mjs'),
    engine: join(root, 'engine', 'kb.py'),
    twin: join(root, 'skill', 'scripts', 'kb.py'),
  }
}

/** An installed copy of that repository's skill. */
function mirrorSkill(repo) {
  const target = join(work, 'skills', 'knowledge-base')
  cpSync(join(repo.root, 'skill'), target, { recursive: true })
  return target
}

function run(script, ...args) {
  const result = spawnSync(process.execPath, [script, ...args], { encoding: 'utf8' })
  return { code: result.status, out: `${result.stdout}${result.stderr}` }
}

test('an exact copy of the skill passes and counts its files', () => {
  const repo = mirrorRepo()
  const result = run(repo.script, '--skill-dir', mirrorSkill(repo))
  assert.equal(result.code, 0, result.out)
  assert.match(result.out, /OK: \d+ file\(s\) match this checkout/)
})

test('a machine without the skill is not a failure', () => {
  // CI is such a machine: nothing is installed, so nothing can be stale.
  const repo = mirrorRepo()
  const result = run(repo.script, '--skill-dir', join(work, 'absent'))
  assert.equal(result.code, 0, result.out)
  assert.match(result.out, /not installed/)
  assert.match(result.out, /nothing to compare/)
})

test('an older engine copy is named with the fix', () => {
  const repo = mirrorRepo()
  const target = mirrorSkill(repo)
  appendFileSync(join(target, 'scripts', 'kb.py'), '\n# a local edit that never reached the engine\n', 'utf8')
  const result = run(repo.script, '--skill-dir', target)
  assert.equal(result.code, 1, result.out)
  assert.match(result.out, /stale\s+scripts\/kb\.py/)
  assert.match(result.out, /differs from skill\/scripts\/kb\.py/)
  assert.match(result.out, /--sync/)
})

test('a file the installation never received is reported as missing', () => {
  const repo = mirrorRepo()
  const target = mirrorSkill(repo)
  unlinkSync(join(target, 'SKILL.ru.md'))
  const result = run(repo.script, '--skill-dir', target)
  assert.equal(result.code, 1, result.out)
  assert.match(result.out, /missing\s+SKILL\.ru\.md/)
})

test('--sync repairs the copy and the next check is green', () => {
  const repo = mirrorRepo()
  const target = mirrorSkill(repo)
  appendFileSync(join(target, 'scripts', 'kb.py'), '\nstale\n', 'utf8')
  unlinkSync(join(target, 'SKILL.md'))

  const synced = run(repo.script, '--sync', '--skill-dir', target)
  assert.equal(synced.code, 0, synced.out)
  assert.deepEqual(readFileSync(join(target, 'scripts', 'kb.py')), readFileSync(repo.engine),
    'the installed engine is byte-identical to the checkout engine')
  assert.ok(existsSync(join(target, 'SKILL.md')), 'a missing skill file is restored')

  const again = run(repo.script, '--skill-dir', target)
  assert.equal(again.code, 0, again.out)
})

test('--sync fixes the in-repo twin first, without touching this checkout', () => {
  const repo = mirrorRepo()
  // The mirror starts consistent; make the twin stale and let --sync repair it.
  appendFileSync(repo.twin, '\n# stale twin\n', 'utf8')
  const result = run(repo.script, '--sync', '--skill-dir', mirrorSkill(repo))
  assert.equal(result.code, 0, result.out)
  assert.deepEqual(readFileSync(repo.twin), readFileSync(repo.engine))
  assert.deepEqual(readFileSync(join(REPO, 'skill', 'scripts', 'kb.py')),
    readFileSync(join(REPO, 'engine', 'kb.py')), 'the real checkout was not rewritten')
})

test('--json is one line with the differences and no colours', () => {
  const repo = mirrorRepo()
  const target = mirrorSkill(repo)
  appendFileSync(join(target, 'SYNTAX.md'), 'ignored extra file\n', 'utf8')
  const clean = run(repo.script, '--json', '--skill-dir', target)
  const parsed = JSON.parse(clean.out.trim())
  assert.equal(parsed.ok, true, clean.out)
  assert.equal(parsed.installed, true)
  assert.deepEqual(parsed.differences, [])
  assert.ok(parsed.files > 0)

  unlinkSync(join(target, 'SKILL.md'))
  const dirty = JSON.parse(run(repo.script, '--json', '--skill-dir', target).out.trim())
  assert.equal(dirty.ok, false)
  assert.deepEqual(dirty.differences.map(row => row.status), ['missing'])
})

test('an unknown argument is a usage error, not a silent pass', () => {
  const repo = mirrorRepo()
  const result = run(repo.script, '--nope')
  assert.equal(result.code, 2, result.out)
  assert.match(result.out, /unknown argument/)
})
