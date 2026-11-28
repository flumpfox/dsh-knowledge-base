#!/usr/bin/env node
/**
 * Does the plugin run the engine from this repository?
 *
 * `plugin/server.js` resolves the engine by trying, in order, `KB_ENGINE`,
 * `~/.dsh/skills/knowledge-base/scripts/kb.py`, then the copy in this checkout.
 * The installed skill therefore wins on any machine where it exists, and it is a
 * copy: after an engine change the plugin keeps running the old one, silently,
 * until someone remembers to copy it. The engine's own suite compares the two
 * in-repo twins (`engine/kb.py` and `skill/scripts/kb.py`) and knows nothing about
 * the installed copy, which is exactly the one that runs.
 *
 *   node tools/check-skill.mjs                 compare, exit 1 on any difference
 *   node tools/check-skill.mjs --sync          copy this checkout's skill over it
 *   node tools/check-skill.mjs --skill-dir DIR compare against another directory
 *   node tools/check-skill.mjs --json          one machine-readable line
 *
 * A machine without the skill installed is not a failure (CI is such a machine):
 * the run says so and exits 0. The skill directory can also come from
 * `KB_SKILL_DIR`.
 */
import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const SKILL = join(ROOT, 'skill')
const ENGINE = join(ROOT, 'engine', 'kb.py')

function defaultSkillDir() {
  return process.env.KB_SKILL_DIR || join(homedir(), '.dsh', 'skills', 'knowledge-base')
}

function parseArgs(argv) {
  const options = { sync: false, json: false, dir: '' }
  for (let index = 0; index < argv.length; index += 1) {
    const arg = argv[index]
    if (arg === '--sync') options.sync = true
    else if (arg === '--json') options.json = true
    else if (arg === '--skill-dir') {
      options.dir = String(argv[index + 1] || '')
      index += 1
    } else if (arg === '--help' || arg === '-h') {
      options.help = true
    } else {
      options.error = `unknown argument: ${arg}`
    }
  }
  return options
}

/** Every file of this checkout's skill tree, as POSIX-style relative paths. */
function repoFiles() {
  const out = []
  const walk = (dir, prefix) => {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const rel = prefix ? `${prefix}/${entry.name}` : entry.name
      if (entry.isDirectory()) walk(join(dir, entry.name), rel)
      else out.push(rel)
    }
  }
  walk(SKILL, '')
  return out.sort()
}

function readIfFile(path) {
  try {
    if (!statSync(path).isFile()) return null
    return readFileSync(path)
  } catch {
    return null
  }
}

/**
 * The rows to report: first the twin inside the checkout, then every skill file
 * against the installed copy. A row is `{ name, status, detail }`.
 */
function compare(skillDir) {
  const rows = []
  const twin = readIfFile(join(SKILL, 'scripts', 'kb.py'))
  const engine = readIfFile(ENGINE)
  if (!engine) {
    rows.push({ name: 'engine/kb.py', status: 'missing', detail: 'the engine is not in this checkout' })
  } else if (!twin) {
    rows.push({ name: 'skill/scripts/kb.py', status: 'missing', detail: 'copy engine/kb.py here' })
  } else if (!engine.equals(twin)) {
    rows.push({
      name: 'skill/scripts/kb.py',
      status: 'stale',
      detail: `differs from engine/kb.py (${twin.length} vs ${engine.length} bytes)`,
    })
  }

  if (!existsSync(skillDir)) {
    return { rows, installed: false, skillDir }
  }

  for (const rel of repoFiles()) {
    const wanted = readIfFile(join(SKILL, rel))
    const installed = readIfFile(join(skillDir, rel))
    if (!installed) {
      rows.push({ name: rel, status: 'missing', detail: `not installed in ${skillDir}` })
    } else if (!wanted.equals(installed)) {
      rows.push({
        name: rel,
        status: 'stale',
        detail: `differs from skill/${rel} (${installed.length} vs ${wanted.length} bytes)`,
      })
    }
  }
  return { rows, installed: true, skillDir }
}

/** Copy this checkout's skill tree into the installed directory. */
function sync(skillDir) {
  // The installed engine is a copy of the twin, and the twin is a copy of the
  // engine: repairing the checkout first means one command fixes both hops.
  copyFileSync(ENGINE, join(SKILL, 'scripts', 'kb.py'))
  for (const rel of repoFiles()) {
    const target = join(skillDir, ...rel.split('/'))
    mkdirSync(dirname(target), { recursive: true })
    copyFileSync(join(SKILL, ...rel.split('/')), target)
  }
}

function report(result, asJson) {
  if (asJson) {
    console.log(JSON.stringify({
      ok: result.rows.length === 0,
      installed: result.installed,
      skillDir: result.skillDir,
      files: repoFiles().length,
      differences: result.rows,
    }, null, 0))
    return
  }
  const where = result.installed ? result.skillDir : `${result.skillDir} (not installed)`
  console.log(`check-skill: ${where}`)
  if (!result.installed) {
    console.log('  the skill is not installed here, so nothing is running from a copy: nothing to compare.')
  }
  if (result.rows.length === 0) {
    console.log(`  OK: ${repoFiles().length} file(s) match this checkout.`)
    return
  }
  for (const row of result.rows) console.log(`  ${row.status.padEnd(7)} ${row.name}: ${row.detail}`)
  console.log('  fix: node tools/check-skill.mjs --sync')
}

const options = parseArgs(process.argv.slice(2))
if (options.help) {
  console.log('usage: node tools/check-skill.mjs [--sync] [--skill-dir DIR] [--json]')
  process.exit(0)
}
if (options.error) {
  console.error(`check-skill: ${options.error}`)
  process.exit(2)
}

const skillDir = resolve(options.dir || defaultSkillDir())
if (options.sync) {
  if (!existsSync(join(SKILL, 'SKILL.md'))) {
    console.error(`check-skill: no skill tree at ${SKILL}`)
    process.exit(2)
  }
  try {
    sync(skillDir)
  } catch (error) {
    console.error(`check-skill: cannot write ${relative(process.cwd(), skillDir) || skillDir}: ${error?.message ?? error}`)
    process.exit(2)
  }
}

const result = compare(skillDir)
report(result, options.json)
process.exit(result.rows.length === 0 ? 0 : 1)
