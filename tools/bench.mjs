#!/usr/bin/env node
/**
 * Run the retrieval stand with the Python this repository would use.
 *
 *   node tools/bench.mjs --kb ~/.dsh/kb/fuzzy-jira
 *   node tools/bench.mjs --kb ... --save engine/tests/_work/fuzzy-jira.json
 *   node tools/bench.mjs --kb ... --cases engine/tests/_work/fuzzy-jira.json
 *
 * The stand itself lives in engine/tests/fuzzy_bench.py; this wrapper only picks
 * the interpreter, so the same `KB_PYTHON` override works for tests and benches.
 */
import { spawnSync } from 'node:child_process'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { findPython } from './lib/python.mjs'

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const python = process.env.KB_PYTHON || findPython()

if (!python) {
  console.error('Python was not found. Set KB_PYTHON or install Python 3 (the DSH runtime ships one).')
  process.exit(1)
}

const result = spawnSync(python, [join(ROOT, 'engine', 'tests', 'fuzzy_bench.py'), ...process.argv.slice(2)], {
  cwd: ROOT,
  stdio: 'inherit',
})
if (result.error) {
  console.error(`bench: ${result.error.message}`)
  process.exit(1)
}
process.exit(result.status ?? 1)
