/**
 * Host half of the knowledge base settings page.
 *
 * Several sources can be configured, each with its own knowledge base, its own
 * schedule and its own import job: one wiki never writes into another's base, so
 * an import can only ever tombstone pages of its own source. One source is the
 * default; a workspace may instead bind an ordered set of sources.
 *
 * Four source kinds drive the same engine:
 *   confluence — a Server / Data Center URL with a token (`Bearer`) or a user
 *                and password (`Basic`), or an HTML export zip on disk;
 *   jira       — a Server / Data Center URL with a token or a user and password,
 *                narrowed by projects or a JQL query;
 *   obsidian   — a local vault folder or a git repository, read whole on every
 *                run; a private repository takes a token or a user and password;
 *   rocketchat — a Rocket.Chat URL with a personal access token and its user id,
 *                narrowed by channels; a thread and a channel-day are articles.
 *
 * `kb.py --progress` prints `PROGRESS <done>/<total> <space>` on stderr; those
 * lines feed `GET …/job`, which the page polls while an import runs.
 */
import { spawn } from 'node:child_process'
import { createHash } from 'node:crypto'
import { appendFileSync, existsSync, mkdirSync, readFileSync, readdirSync, renameSync, rmSync, statSync, writeFileSync, chmodSync } from 'node:fs'
import { request as nodeHttpsRequest } from 'node:https'
import { homedir } from 'node:os'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import {
  ProgressState, clampInt, dueMode, elapsedMs, interpolate, normalizeBaseUrl,
  parseImportSummary, parseInspect, parsePhaseLine, validateBaseUrl, validateGitUrl,
} from './lib/core.js'
import {
  blankSource, kindLockedFor, locationLockedFor, normalizeRegistry, normalizeSource, slugify,
  sourceIdsFor, uniqueId, urlLockedFor,
} from './lib/registry.js'

const PREFIX = '/x-knowledge-base'
const JOB_LINES = 200
const LANGUAGES = new Set(['en', 'ru'])
// Secrets that may sit in the Host's own environment. A child process must get
// only the credentials this run resolved, never an ambient one — especially a
// git token sent to whatever repository address the page happens to hold.
const CREDENTIAL_ENV = [
  'CONFLUENCE_TOKEN', 'CONFLUENCE_PASSWORD', 'JIRA_TOKEN', 'JIRA_PASSWORD',
  'OBSIDIAN_GIT_TOKEN', 'OBSIDIAN_GIT_USER', 'OBSIDIAN_GIT_PASSWORD',
  'ROCKETCHAT_TOKEN', 'ROCKETCHAT_USER_ID',
]
const PLUGIN_DIR = fileURLToPath(new URL('.', import.meta.url))
// One version for the package, the User-Agent and the report header.
function pluginVersion() {
  try {
    return String(JSON.parse(readFileSync(join(PLUGIN_DIR, 'package.json'), 'utf8')).version || '0')
  } catch {
    return '0'
  }
}

// ---------------------------------------------------------------------------
// paths and the source registry
// ---------------------------------------------------------------------------

/** Home of every base and of the registry: `KB_DIR` or `~/.dsh/kb`. */
function kbHome() {
  return process.env.KB_DIR || join(homedir(), '.dsh', 'kb')
}

/** One registry file next to the sources it describes. */
function registryFile() {
  return join(kbHome(), 'knowledge-sources.json')
}

/** Local record of searches that found nothing: one JSON line per call. */
export const MISS_LOG = 'search-misses.jsonl'
/** Rotate instead of growing without bound: this is a signal, not an archive. */
const MISS_LOG_LIMIT = 1_000_000

export function missLogPath(home = kbHome()) {
  return join(home, MISS_LOG)
}

/**
 * Append one line about a search that came back empty, or empty until relaxed.
 *
 * The line carries the query, the sources, the number of hits and the time; never
 * article text. It stays on this machine, and a logging failure never becomes a
 * search failure: the caller gets `false`, the answer is unchanged.
 */
export function logSearchMiss(entry, home = kbHome(), limit = MISS_LOG_LIMIT) {
  // `KB_MISS_LOG=0` turns the record off for a machine where even a local query
  // log is too much.
  if (process.env.KB_MISS_LOG === '0') return false
  try {
    const path = missLogPath(home)
    if (existsSync(path) && statSync(path).size > limit) renameSync(path, `${path}.old`)
    appendFileSync(path, JSON.stringify({ at: new Date().toISOString(), ...entry }) + '\n', 'utf8')
    return true
  } catch {
    return false
  }
}

/** The recorded entries, oldest first; `limit` keeps the newest N. */
export function readSearchMisses({ home = kbHome(), limit = 0 } = {}) {
  try {
    const lines = readFileSync(missLogPath(home), 'utf8').split('\n').filter(Boolean)
    const picked = limit > 0 ? lines.slice(-limit) : lines
    return picked.map(line => {
      try {
        return JSON.parse(line)
      } catch {
        return null
      }
    }).filter(Boolean)
  } catch {
    return []
  }
}

/** How many entries are recorded and when the last one happened. */
export function searchMissStats(home = kbHome()) {
  const misses = readSearchMisses({ home })
  return {
    count: misses.length,
    lastAt: misses.length ? String(misses[misses.length - 1].at || '') : '',
  }
}

function legacyStateFile() {
  return join(kbHome(), 'connection.json')
}

/**
 * The resolved base directory of a source, but only when it really lives under
 * the knowledge-base directory. The registry is a plain file a person can edit,
 * and a wrong value must never turn "delete this base" into "delete C:\\".
 */
function baseInsideKb(root) {
  if (!root) return ''
  const base = resolve(kbHome())
  const target = resolve(root)
  const rel = relative(base, target)
  if (!rel || rel.startsWith('..') || isAbsolute(rel)) return ''
  return target
}

/**
 * Remove a base directory, including a git mirror's read-only object files.
 *
 * `git clone` marks `.git/objects` files read-only on Windows; `rmSync` then
 * fails with EPERM and a deleted source would leave its mirror behind. Clear the
 * attribute and retry per entry before the real removal.
 */
function removeTree(directory) {
  const unlock = target => {
    let entries
    try {
      entries = readdirSync(target, { withFileTypes: true })
    } catch {
      return
    }
    for (const entry of entries) {
      const full = join(target, entry.name)
      try {
        // A directory needs execute to be traversed; 0o666 would make it
        // inaccessible on POSIX, where this cleanup also has to work.
        chmodSync(full, entry.isDirectory() ? 0o777 : 0o666)
      } catch { /* not every entry is writable */ }
      if (entry.isDirectory()) unlock(full)
    }
  }
  try { unlock(directory) } catch { /* the removal below still reports */ }
  rmSync(directory, { recursive: true, force: true, maxRetries: 3, retryDelay: 100 })
}

function loadRegistry() {
  let stored = null
  let legacy = null
  try {
    stored = JSON.parse(readFileSync(registryFile(), 'utf8'))
  } catch {
    stored = null
  }
  if (!stored) {
    try {
      legacy = JSON.parse(readFileSync(legacyStateFile(), 'utf8'))
    } catch {
      legacy = null
    }
  }
  const registry = normalizeRegistry(stored, { home: kbHome(), legacyV1: legacy })
  for (const source of registry.sources) {
    if (!source.root) source.root = join(kbHome(), source.id)
  }
  return registry
}

function saveRegistry(registry) {
  const file = registryFile()
  mkdirSync(dirname(file), { recursive: true })
  const tmp = `${file}.tmp`
  writeFileSync(tmp, JSON.stringify(registry, null, 2) + '\n', 'utf8')
  renameSync(tmp, file)
  return registry
}

function sourceById(registry, id) {
  return registry.sources.find(source => source.id === id)
}

function defaultSource(registry) {
  return sourceById(registry, registry.defaultId) || registry.sources[0]
}

/** Apply a patch to one source and persist the whole registry. */
function patchSource(registry, id, patch) {
  const index = registry.sources.findIndex(source => source.id === id)
  if (index < 0) return null
  registry.sources[index] = normalizeSource({ ...registry.sources[index], ...patch, id }, id)
  saveRegistry(registry)
  return registry.sources[index]
}

// ---------------------------------------------------------------------------
// credentials
// ---------------------------------------------------------------------------

/**
 * The plugin's registered name in the plugin tree, used as the credentials scope.
 *
 * The credential provider insists on exactly `<scope>/<id>`: both segments are
 * lowercase hyphenated identifiers and nothing else. A key with a third segment
 * (`…/<id>/basic`) is rejected when the provider loads its file, which takes the
 * whole application down at startup — not just this plugin.
 */
const CREDENTIAL_SCOPE = 'knowledge-base-tools'
const KEY_SEGMENT = /^[a-z][a-z0-9-]*$/

/**
 * The credentials key for one source: one record per source, never per auth kind.
 *
 * A registry id is normally a valid segment, but `slugify` can produce one that
 * starts with a digit; such an id is replaced by a stable hash slot so the key
 * stays valid without ever colliding with another source's slot.
 */
export function credentialKeyFor(sourceId) {
  const id = String(sourceId ?? '')
  const slot = KEY_SEGMENT.test(id)
    ? id
    : `s-${createHash('sha256').update(id).digest('hex').slice(0, 16)}`
  return `${CREDENTIAL_SCOPE}/${slot}`
}

/** The stored grant for one source, or undefined when nothing is saved. */
async function readCredential(ctx, source) {
  const credentials = ctx.get('credentials')
  if (!credentials) return undefined
  try {
    return await credentials.readRecord(credentialKeyFor(source.id))
  } catch {
    return undefined
  }
}

async function resolveAuth(ctx, source) {
  const credentials = ctx.get('credentials')
  if (!credentials) return { kind: source.auth, configured: false, code: 'error.credentials' }
  const stored = await readCredential(ctx, source)
  const payload = stored?.kind === 'grant' ? stored.payload : undefined
  if (source.auth === 'basic') {
    const user = payload?.auth === 'basic' ? payload.user || '' : ''
    const password = payload?.auth === 'basic' ? payload.password || '' : ''
    return { kind: 'basic', user, password, configured: Boolean(user && password), code: 'error.basicMissing' }
  }
  const token = payload?.auth === 'token' ? payload.token || '' : ''
  // A Rocket.Chat request needs the user id as well; it is public and lives in
  // the registry, not in the credential record.
  const userId = source.type === 'rocketchat' ? String(source.userId || '') : ''
  const configured = Boolean(token) && (source.type !== 'rocketchat' || Boolean(userId))
  return {
    kind: 'bearer', token, userId, configured,
    code: source.type === 'rocketchat' ? 'error.rcMissing' : 'error.tokenMissing',
  }
}

// ---------------------------------------------------------------------------
// locale dictionaries (the plugin's own locale/*.json, shared with the browser)
// ---------------------------------------------------------------------------

const dictCache = new Map()

function loadDictionary(language) {
  const lang = LANGUAGES.has(language) ? language : 'en'
  if (dictCache.has(lang)) return dictCache.get(lang)
  let dict = {}
  try {
    const raw = JSON.parse(readFileSync(join(PLUGIN_DIR, 'locale', `${lang}.json`), 'utf8'))
    for (const [key, value] of Object.entries(raw)) {
      if (typeof value === 'string') dict[key] = value
    }
  } catch {
    dict = {}
  }
  dictCache.set(lang, dict)
  return dict
}

export function translator(language) {
  const primary = loadDictionary(language)
  const fallback = loadDictionary('en')
  return (key, params) => interpolate(primary[key] ?? fallback[key] ?? key, params)
}

// ---------------------------------------------------------------------------
// Confluence REST
// ---------------------------------------------------------------------------

function authHeaders(auth) {
  const headers = { accept: 'application/json', 'user-agent': `dsh-knowledge-base/${pluginVersion()}` }
  if (auth?.userId) {
    // Rocket.Chat: a personal access token is valid only together with the id of
    // the user it was issued for, and both travel in headers, never in a URL.
    headers['x-auth-token'] = auth.token ?? ''
    headers['x-user-id'] = auth.userId
  } else if (auth?.token) {
    headers.authorization = 'Bearer ' + auth.token
  } else if (auth?.user) {
    const pair = Buffer.from(`${auth.user}:${auth.password ?? ''}`, 'utf8').toString('base64')
    headers.authorization = 'Basic ' + pair
  }
  return headers
}

/**
 * One request to a source server, following the source's TLS policy.
 *
 * `fetch` has no per-request switch for certificate verification, so the one
 * case that needs it — an internal server whose certificate is expired or
 * self-signed — goes through `node:https` with `rejectUnauthorized: false`.
 * The result mimics the part of a fetch response this file reads.
 */
function serverFetch(url, { headers = {}, insecure = false } = {}) {
  const target = new URL(url)
  if (!insecure || target.protocol !== 'https:') return fetch(url, { headers })
  return new Promise((resolve, reject) => {
    const request = nodeHttpsRequest(target, {
      method: 'GET',
      headers,
      // Explicit and per request: the rest of the Host keeps full verification.
      rejectUnauthorized: false,
    }, response => {
      const chunks = []
      response.on('data', chunk => chunks.push(chunk))
      response.on('end', () => {
        const body = Buffer.concat(chunks).toString('utf8')
        const status = response.statusCode ?? 0
        resolve({
          ok: status >= 200 && status < 300,
          status,
          text: async () => body,
          json: async () => JSON.parse(body),
        })
      })
    })
    request.on('error', reject)
    request.end()
  })
}

/**
 * Who the server thinks we are. Confluence answers `type: 'anonymous'` when it
 * ignored the credentials, which is the only reliable way to tell "the token is
 * not accepted here" from "this account sees no spaces".
 */
async function whoami(base, auth, insecure = false) {
  try {
    const response = await serverFetch(`${base}/rest/api/user/current`,
      { headers: authHeaders(auth), insecure })
    if (!response.ok) return null
    const payload = await response.json()
    return { type: String(payload?.type || ''), username: String(payload?.username || '') }
  } catch {
    return null
  }
}

/** Jira projects stand where Confluence spaces stand: the container of an article. */
async function fetchProjects(base, auth, insecure = false) {
  const response = await serverFetch(`${base}/rest/api/2/project`,
    { headers: authHeaders(auth), insecure })
  if (!response.ok) {
    const detail = (await response.text().catch(() => '')).slice(0, 200)
    const error = new Error(`Jira answered ${response.status}${detail ? ': ' + detail : ''}`)
    error.code = response.status === 401 || response.status === 403
      ? 'error.connection.denied' : 'error.connection.http'
    error.status = response.status
    throw error
  }
  const payload = await response.json()
  const rows = Array.isArray(payload) ? payload : (payload?.values || payload?.results || [])
  return rows
    .filter(row => row && row.key)
    .map(row => ({
      key: String(row.key),
      name: String(row.name || row.key),
      type: String(row.projectTypeKey || 'project'),
    }))
}

/** The channels a Rocket.Chat account can read: public ones and its own groups. */
async function fetchChannels(base, auth, insecure = false) {
  const out = []
  const seen = new Set()
  for (const [endpoint, key] of [['channels.list', 'channels'], ['groups.list', 'groups']]) {
    let offset = 0
    for (let guard = 0; guard < 100; guard += 1) {
      const response = await serverFetch(
        `${base}/api/v1/${endpoint}?count=100&offset=${offset}`,
        { headers: authHeaders(auth), insecure },
      )
      if (!response.ok) {
        const detail = (await response.text().catch(() => '')).slice(0, 200)
        const error = new Error(`Rocket.Chat answered ${response.status}${detail ? ': ' + detail : ''}`)
        error.code = response.status === 401 || response.status === 403
          ? 'error.authRejected' : 'error.connection.http'
        error.status = response.status
        throw error
      }
      const payload = await response.json().catch(() => ({}))
      const rows = Array.isArray(payload?.[key]) ? payload[key] : []
      let fresh = 0
      for (const row of rows) {
        const id = String(row?._id || '')
        if (!id || seen.has(id)) continue
        seen.add(id)
        out.push({
          key: id,
          name: '#' + String(row.name || id),
          type: endpoint === 'groups.list' ? 'private' : 'channel',
          messages: Number(row.msgs) || 0,
        })
        fresh += 1
      }
      // A server may cap the page size, so a short page is not the end.
      if (!rows.length || !fresh || offset > 100000) break
      offset += rows.length
    }
  }
  return out
}

async function fetchSpaces(base, auth, type = 'confluence', insecure = false) {
  if (type === 'jira') return fetchProjects(base, auth, insecure)
  if (type === 'rocketchat') return fetchChannels(base, auth, insecure)
  const out = []
  let start = 0
  for (let guard = 0; guard < 40; guard += 1) {
    const target = `${base}/rest/api/space?type=global&type=personal&limit=100&start=${start}`
    const response = await serverFetch(target, { headers: authHeaders(auth), insecure })
    if (!response.ok) {
      const detail = (await response.text().catch(() => '')).slice(0, 200)
      const error = new Error(`Confluence answered ${response.status}${detail ? ': ' + detail : ''}`)
      error.code = response.status === 401 || response.status === 403
        ? 'error.connection.denied' : 'error.connection.http'
      error.status = response.status
      throw error
    }
    const payload = await response.json()
    const batch = payload.results || []
    for (const row of batch) out.push({ key: row.key, name: row.name || row.key, type: row.type })
    if (batch.length < 100) break
    start += batch.length
  }
  const seen = new Set()
  return out.filter(space => (seen.has(space.key) ? false : (seen.add(space.key), true)))
}

/** Fail loudly when the server ignored the credentials instead of a silent empty list. */
async function requireIdentity(base, auth, type = 'confluence', insecure = false) {
  if (type === 'rocketchat') {
    // `/me` is the only endpoint that answers for a token pair, and a rejected
    // pair is a 401; there is no anonymous fallback to mistake for "no channels".
    let response
    try {
      response = await serverFetch(`${base}/api/v1/me`,
        { headers: authHeaders(auth), insecure })
    } catch (error) {
      const failure = new Error(`cannot reach ${base}: ${error?.message ?? error}`)
      failure.code = 'error.connection.http'
      throw failure
    }
    const payload = await response.json().catch(() => ({}))
    if (response.status === 401 || response.status === 403 || payload?.success === false) {
      const error = new Error('anonymous')
      error.code = 'error.authRejected'
      throw error
    }
    if (!response.ok) {
      const error = new Error(`Rocket.Chat answered ${response.status}`)
      error.code = 'error.connection.http'
      throw error
    }
    return { type: 'known', username: String(payload?.username || payload?.name || '') }
  }
  if (type === 'jira') {
    // Jira has no anonymous answer to `/myself`: a token it does not accept is a
    // 401, and a 401 is a refusal, not "this account sees no projects".
    let response
    try {
      response = await serverFetch(`${base}/rest/api/2/myself`,
        { headers: authHeaders(auth), insecure })
    } catch (error) {
      const failure = new Error(`cannot reach ${base}: ${error?.message ?? error}`)
      failure.code = 'error.connection.http'
      throw failure
    }
    if (response.status === 401 || response.status === 403) {
      const error = new Error('anonymous')
      error.code = 'error.authRejected'
      throw error
    }
    if (!response.ok) {
      const error = new Error(`Jira answered ${response.status}`)
      error.code = 'error.connection.http'
      throw error
    }
    const payload = await response.json().catch(() => ({}))
    return { type: 'known', username: String(payload?.displayName || payload?.name || '') }
  }
  const identity = await whoami(base, auth, insecure)
  if (identity && identity.type === 'anonymous') {
    const error = new Error('anonymous')
    error.code = 'error.authRejected'
    throw error
  }
  return identity
}

// ---------------------------------------------------------------------------
// engine
// ---------------------------------------------------------------------------

function pythonPath() {
  const runtime = join(process.env.USERPROFILE || homedir(), '.dsh', 'dsh-runtimes',
    'dsh-primary-runtime', 'dependencies', 'python')
  const candidates = [
    process.env.KB_PYTHON,
    join(runtime, 'python.exe'),
    join(runtime, 'bin', 'python3'),
    join(runtime, 'bin', 'python'),
    'python3',
    'python',
  ].filter(Boolean)
  for (const candidate of candidates) {
    const isPath = candidate.includes('/') || candidate.includes('\\')
    if (!isPath || existsSync(candidate)) return candidate
  }
  return process.platform === 'win32' ? 'python' : 'python3'
}

function enginePath() {
  const candidates = [
    process.env.KB_ENGINE,
    join(homedir(), '.dsh', 'skills', 'knowledge-base', 'scripts', 'kb.py'),
    join(PLUGIN_DIR, '..', 'engine', 'kb.py'),
    join(PLUGIN_DIR, 'engine', 'kb.py'),
  ].filter(Boolean)
  for (const candidate of candidates) {
    if (existsSync(candidate)) return candidate
  }
  return candidates[candidates.length - 1]
}

/** Run one engine command and collect its output; never throws on a non-zero exit. */
function runEngine(args, timeoutMs = 600_000, envExtra = {}) {
  return new Promise(resolve => {
    let stdout = ''
    let stderr = ''
    let settled = false
    const done = result => {
      if (settled) return
      settled = true
      resolve(result)
    }
    let child
    try {
      const env = { ...process.env, PYTHONIOENCODING: 'utf-8' }
      for (const key of CREDENTIAL_ENV) delete env[key]
      child = spawn(pythonPath(), [enginePath(), ...args], {
        env: { ...env, ...envExtra },
        windowsHide: true,
      })
    } catch (error) {
      done({ code: -1, stdout, stderr: String(error?.message ?? error) })
      return
    }
    const timer = setTimeout(() => {
      try { child.kill() } catch { /* already gone */ }
      done({ code: -1, stdout, stderr: stderr + '\ntimeout' })
    }, timeoutMs)
    if (typeof timer.unref === 'function') timer.unref()
    child.stdout.on('data', chunk => { stdout += String(chunk) })
    child.stderr.on('data', chunk => { stderr += String(chunk) })
    child.on('error', error => {
      clearTimeout(timer)
      done({ code: -1, stdout, stderr: String(error?.message ?? error) })
    })
    child.on('close', code => {
      clearTimeout(timer)
      done({ code: code ?? -1, stdout, stderr })
    })
  })
}

/** The last JSON object printed by an engine `--json` command. */
function lastEngineJson(stdout) {
  const lines = String(stdout || '').split(/\r?\n/).reverse()
  for (const line of lines) {
    const text = line.trim()
    if (!text.startsWith('{')) continue
    try {
      return JSON.parse(text)
    } catch {
      /* keep looking */
    }
  }
  return null
}

/** Run `kb.py search --fuzzy --json` for one base; an engine failure is an empty answer. */
export async function engineSearch(root, query, { limit = 6, space = '', status = '' } = {}) {
  const args = ['--kb', root, 'search', String(query), '--fuzzy', '--json', '--reuse-index', '-n', String(limit)]
  if (space) args.push('--space', String(space))
  if (status) args.push('--status', String(status))
  // `--reuse-index` matters more than the speed: a tool call must never start a
  // rebuild of a 30k-article base, so a stale or pre-vocabulary index answers
  // strictly instead.
  const result = await runEngine(args, 30_000)
  const parsed = lastEngineJson(result.stdout)
  if (!parsed || !Array.isArray(parsed.hits)) return { hits: [], note: '' }
  return { hits: parsed.hits, note: String(parsed.note || '') }
}

/** Run `kb.py inspect` in whatever shape the source needs; never a secret in argv. */
async function inspectWith(args, fallbackCode, envExtra = {}) {
  const result = await runEngine(['inspect', ...args, '--json'], 120_000, envExtra)
  const parsed = parseInspect(result.stdout)
  return parsed.ok ? parsed : { ...parsed, code: parsed.code || fallbackCode, detail: result.stderr.trim().slice(0, 400) }
}

function inspectArchive(path) {
  if (!path) return { ok: false, code: 'file-missing' }
  return inspectWith(['--zip', path], 'file-unreadable')
}

/** Validate a local Obsidian folder and list its top-level folders as spaces. */
function inspectVault(path) {
  if (!path) return { ok: false, code: 'vault-missing' }
  return inspectWith(['--vault', path], 'vault-unreadable')
}

/**
 * Validate a git remote and list its refs.
 *
 * Credentials travel in the engine's environment: `git` itself must never see a
 * secret in an argument, where a process list or an error message would keep it.
 * A token and a login/password pair are alternatives; the pair wins.
 */
function inspectGit(url, ref = '', auth = {}) {
  if (!url) return { ok: false, code: 'git-url' }
  const args = ['--git', url]
  if (ref) args.push('--ref', String(ref))
  const env = {}
  if (auth.token) env.OBSIDIAN_GIT_TOKEN = auth.token
  if (auth.user) env.OBSIDIAN_GIT_USER = auth.user
  if (auth.password) env.OBSIDIAN_GIT_PASSWORD = auth.password
  return inspectWith(args, 'git-failed', env)
}

// ---------------------------------------------------------------------------
// jobs, one per source
// ---------------------------------------------------------------------------

const jobs = new Map()
const trackers = new Map()
const children = new Map()
// Sources with a start in flight. The job becomes `running` only after the
// credential and identity checks, which await the network; without this claim
// two POSTs (or a POST and the hourly timer) both pass the check and spawn two
// engines against one manifest and one index.
const starting = new Set()
// The file a run watches for a stop request; one per source, next to its base.
const cancelMarkers = new Map()

function idleJob(sourceId) {
  return {
    sourceId,
    state: 'idle',
    source: '',
    type: '',
    // The stage the engine is in: `listing`, `writing` or `indexing`. The bar
    // alone cannot explain a long run, because the expensive part happens after
    // the count reaches its total.
    phase: '',
    mode: '',
    locale: '',
    startedAt: '',
    finishedAt: '',
    durationMs: 0,
    exitCode: null,
    cancelling: false,
    progress: { done: 0, total: 0, space: '', percent: null },
    lines: [],
    // The run's own stdout: two sources may import at the same time, and a shared
    // buffer attributed one run's counters to the other.
    stdout: [],
    error: null,
    task: null,
    stats: null,
  }
}

function jobOf(sourceId) {
  if (!jobs.has(sourceId)) jobs.set(sourceId, idleJob(sourceId))
  return jobs.get(sourceId)
}

function trackerOf(sourceId) {
  if (!trackers.has(sourceId)) trackers.set(sourceId, new ProgressState())
  return trackers.get(sourceId)
}

function record(job, line) {
  const text = String(line).replace(/\s+$/, '')
  if (!text) return
  job.lines.push(text)
  if (job.lines.length > JOB_LINES) job.lines.shift()
}

function publicJob(sourceId) {
  const job = jobOf(sourceId)
  return {
    ...job,
    lines: job.lines.slice(-40),
    durationMs: elapsedMs(job, Date.now()),
    engine: { python: pythonPath(), script: enginePath() },
  }
}

/** Turn the finished run into an Automation task record (or report why not). */
async function publishReport(ctx, source, run, registry) {
  const schedule = ctx.get('schedule')
  if (!schedule) return { state: 'unavailable', code: 'task.unavailable' }
  const t = translator(run.locale ?? source.locale)
  const stats = run.stats ?? {}
  const target = run.type === 'obsidian'
    ? (run.source === 'git' ? source.gitUrl : source.vaultPath)
    : (run.source === 'file' ? source.filePath : source.baseUrl)
  const durationSeconds = Math.max(1, Math.round((run.durationMs || 0) / 1000))
  const duration = durationSeconds >= 60
    ? t('duration.minutes', {
      minutes: Math.floor(durationSeconds / 60), seconds: durationSeconds % 60,
    })
    : t('duration.seconds', { seconds: durationSeconds })
  const result = run.state === 'done'
    ? t('task.result.success')
    : run.state === 'cancelled' ? t('task.result.cancelled') : t('task.result.failed')
  const startLabel = String(run.startedAt || '').slice(0, 16).replace('T', ' ')
  const rows = [
    t('task.card.heading'),
    t('task.card.source', { source: t(`source.${run.source}`) }),
    t('task.card.type', { type: t(`type.${run.type || 'confluence'}`) }),
    t('task.card.base', { name: source.name }),
    t('task.card.target', { target: target || '-' }),
    t('task.card.mode', { mode: t(`mode.${run.mode}`) }),
    t('task.card.started', { when: startLabel || '-' }),
    t('task.card.duration', { duration }),
    t('task.card.added', { count: stats.added ?? 0 }),
    t('task.card.changed', { count: stats.changed ?? 0 }),
    t('task.card.deprecated', { count: stats.deprecated ?? 0 }),
    t('task.card.revived', { count: stats.revived ?? 0 }),
    t('task.card.skipped', { count: stats.skipped ?? 0 }),
    t('task.card.result', { result }),
  ]
  if (run.error) rows.push(t('task.card.error', { error: t(`error.${run.error.code}`, run.error.params) }))
  // The record exists so the run is visible in Automation tasks; it must not
  // read like a reminder that will fire, because the import is the plugin's own.
  rows.push('', t('task.card.purpose'))
  const prompt = rows.join('\n')
  const title = t('task.title', {
    source: source.name,
    date: String(run.finishedAt || '').slice(0, 16).replace('T', ' '),
  })

  try {
    if (source.taskId) {
      const edited = await schedule.edit({
        id: source.taskId,
        action: 'update',
        patch: { title, prompt },
      })
      if (edited && !edited.code) return { state: 'updated', id: source.taskId }
      if (edited?.code !== 'schedule_not_found') return { state: 'failed', code: 'task.rejected' }
    }
    const created = await schedule.create({
      title,
      prompt,
      // A record, not a reminder: one occurrence far in the future, paused right
      // after creation so it can never deliver into a conversation. The Host
      // requires a full local time (HH:mm:ss), not HH:mm.
      timing: {
        kind: 'at',
        at: { date: '2099-12-31', time: '23:59:00', time_zone: hostTimeZone() },
      },
      target: { kind: 'new_once' },
    })
    const id = created?.id
    if (!id) return { state: 'failed', code: 'task.rejected' }
    patchSource(registry, source.id, { taskId: id })
    const paused = await schedule.edit({ id, action: 'update', patch: { active: false } })
    return { state: paused?.code ? 'failed' : 'created', id, code: paused?.code ? 'task.pauseRejected' : '' }
  } catch (error) {
    return { state: 'failed', code: 'task.failed', detail: error instanceof Error ? error.message : String(error) }
  }
}

function hostTimeZone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'
  } catch {
    return 'UTC'
  }
}

/**
 * The engine reports a failure as `error: <code>: <detail>` on stderr. A known
 * code becomes the same localized message "Check" shows; anything else stays an
 * exit code with the number.
 */
function engineErrorCode(stderr) {
  const lines = String(stderr || '').split(/\r?\n/)
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    const match = /^error:\s*([a-z0-9-]+):/.exec(lines[index].trim())
    if (match && INSPECT_CODES[match[1]]) return match[1]
  }
  return ''
}

async function finish(ctx, sourceId, code, spawnError) {
  const job = jobOf(sourceId)
  const registry = loadRegistry()
  const source = sourceById(registry, sourceId)
  const state = job.cancelling ? 'cancelled' : spawnError || code !== 0 ? 'error' : 'done'
  job.exitCode = code
  job.finishedAt = new Date().toISOString()
  job.durationMs = elapsedMs(job, Date.now())
  job.stats = parseImportSummary(job.stdout)
  if (spawnError) {
    job.error = { code: 'error.spawn', params: { detail: spawnError } }
  } else if (state === 'cancelled') {
    job.error = { code: 'error.cancelled', params: {} }
  } else if (code !== 0) {
    const engineCode = engineErrorCode(job.stderr)
    job.error = engineCode
      ? { code: INSPECT_CODES[engineCode], params: {} }
      : { code: 'error.exit', params: { code: String(code) } }
  }
  job.state = state
  // The stage describes a running engine; a finished job keeps the counters only.
  job.phase = ''
  const finishedError = job.error
  try {
    const patch = {
      lastRun: {
        state,
        source: job.source,
        mode: job.mode,
        finishedAt: job.finishedAt,
        durationMs: job.durationMs,
        stats: job.stats,
        error: finishedError,
      },
    }
    if (state === 'done') {
      patch.lastSuccess = job.finishedAt
      if (job.mode === 'full') patch.lastFull = job.finishedAt
      patch.lastError = ''
    } else if (state !== 'cancelled') {
      patch.lastError = finishedError?.code ?? 'error.exit'
    }
    if (source) patchSource(registry, sourceId, patch)
  } catch (error) {
    job.error = { code: 'error.stateWrite', params: { detail: String(error?.message ?? error).slice(0, 200) } }
  }

  job.task = { state: 'pending' }
  job.task = source
    ? await publishReport(ctx, source, {
      state, source: job.source, type: job.type, mode: job.mode,
      startedAt: job.startedAt, finishedAt: job.finishedAt, durationMs: job.durationMs,
      stats: job.stats, error: finishedError, locale: job.locale,
    }, registry)
    : { state: 'failed', code: 'task.failed' }
}

function spawnImport(source, { mode, locale, auth }) {
  const args = [enginePath(), '--kb', source.root]
  const env = { ...process.env, PYTHONIOENCODING: 'utf-8' }
  for (const key of CREDENTIAL_ENV) delete env[key]
  const jira = source.type === 'jira'
  const obsidian = source.type === 'obsidian'
  const rocketchat = source.type === 'rocketchat'
  // A stop request is a file, because Windows has no signal a handler can catch:
  // `kill` there is TerminateProcess, which loses the whole run. The marker is
  // cleared before every start, so a crash cannot poison the next run.
  const cancelFile = join(source.root, '.cancel')
  cancelMarkers.set(source.id, cancelFile)
  try {
    mkdirSync(source.root, { recursive: true })
    rmSync(cancelFile, { force: true })
  } catch {
    /* an unwritable base will fail later with a clearer message */
  }
  // Secrets travel through the environment, never argv (process list, logs); the
  // Basic user name is not a secret and the engine takes it as a `fetch` flag.
  if (rocketchat && auth?.token) {
    env.ROCKETCHAT_TOKEN = auth.token
  } else if (source.source === 'api' && auth?.kind === 'bearer' && auth.token) {
    env[jira ? 'JIRA_TOKEN' : 'CONFLUENCE_TOKEN'] = auth.token
  }
  if (source.source === 'api' && auth?.kind === 'basic' && auth.user) {
    env[jira ? 'JIRA_PASSWORD' : 'CONFLUENCE_PASSWORD'] = auth.password
  }
  if (obsidian && source.source === 'git') {
    // One credential per source: a token or a login/password pair, whichever
    // mode the page saved. Both reach git through the environment only.
    if (auth?.kind === 'basic' && auth.user) {
      env.OBSIDIAN_GIT_USER = auth.user
      env.OBSIDIAN_GIT_PASSWORD = auth.password
    } else if (auth?.token) {
      env.OBSIDIAN_GIT_TOKEN = auth.token
    }
  }

  if (obsidian) {
    if (source.source === 'git') {
      args.push('fetch', '--kind', 'obsidian', '--url', source.gitUrl,
        '--progress', '--cancel-file', cancelFile)
      if (source.gitRef) args.push('--ref', source.gitRef)
      if (source.gitSubdir) args.push('--path', source.gitSubdir)
    } else {
      args.push('import', '--kind', 'obsidian', '--vault', source.vaultPath,
        '--progress', '--cancel-file', cancelFile)
    }
    const spaces = source.spacesAll ? [] : (source.spaces || [])
    if (spaces.length) args.push('--spaces', spaces.join(','))
  } else if (rocketchat) {
    const base = normalizeBaseUrl(source.baseUrl)
    // The user id is not a secret and travels as a flag; the token arrives in
    // ROCKETCHAT_TOKEN above. Channels are ids, so a rename cannot silently
    // repoint the selection at another room.
    args.push('fetch', '--kind', 'rocketchat', '--url', base,
      '--user', String(source.userId || '').trim(),
      '--progress', '--cancel-file', cancelFile)
    const spaces = source.spacesAll ? [] : (source.spaces || [])
    if (spaces.length) args.push('--spaces', spaces.join(','))
    if (mode === 'incremental' && source.lastSuccess) {
      args.push('--since', String(source.lastSuccess).slice(0, 10))
    }
  } else if (source.source === 'api') {
    const base = normalizeBaseUrl(source.baseUrl)
    args.push('fetch', '--url', base, '--progress')
    // Only the Jira path honours the stop marker; a Confluence pull is still ended
    // by the process signal, which is immediate and loses the run in progress.
    if (jira) args.push('--kind', 'jira', '--cancel-file', cancelFile)
    // Fetch's own options, after the subcommand: `--user` before `fetch` is
    // parsed as the subcommand choice and kb.py refuses to start.
    if (auth?.kind === 'basic' && auth.user) args.push('--user', auth.user)
    const spaces = source.spacesAll ? [] : (source.spaces || [])
    if (spaces.length) args.push('--spaces', spaces.join(','))
    if (jira && String(source.jql || '').trim()) args.push('--jql', String(source.jql).trim())
    if (mode === 'incremental' && source.lastSuccess) {
      args.push('--since', String(source.lastSuccess).slice(0, 10))
    }
    if (!jira) {
      // A Confluence pull travels through an export-shaped archive; a Jira pull
      // writes pages straight into the base, so there is nothing to keep.
      mkdirSync(join(source.root, 'raw'), { recursive: true })
      args.push('--save-zip', join(source.root, 'raw', `api-${new Date().toISOString().replace(/[:.]/g, '-')}.zip`))
    }
  } else {
    args.push('import', '--zip', source.filePath, '--progress')
    const spaces = source.spacesAll ? [] : (source.spaces || [])
    if (spaces.length) args.push('--spaces', spaces.join(','))
  }

  // An expired or self-signed certificate is accepted only when the source says
  // so; the flag means the same thing to every REST source.
  if (source.source === 'api' && source.insecure) args.push('--insecure')

  return new Promise((resolve, reject) => {
    const proc = spawn(pythonPath(), args, { env, windowsHide: true })
    children.set(source.id, proc)
    proc.on('error', error => reject(error))
    // A child writes in chunks that need not end on a line boundary: keep the tail
    // and prepend it, or half a `PROGRESS`/summary line is lost and the bar stalls.
    let outTail = ''
    let errTail = ''
    const eat = (chunk, tail, onLine) => {
      const lines = (tail + String(chunk)).split(/\r?\n/)
      const rest = lines.pop()
      for (const line of lines) if (line.trim()) onLine(line)
      return rest
    }
    proc.stdout.on('data', chunk => {
      outTail = eat(chunk, outTail, line => {
        jobOf(source.id).stdout.push(line)
        record(jobOf(source.id), line)
      })
    })
    proc.stderr.on('data', chunk => {
      errTail = eat(chunk, errTail, line => {
        const stage = parsePhaseLine(line)
        if (stage) {
          jobOf(source.id).phase = stage
          record(jobOf(source.id), line)
          return
        }
        if (trackerOf(source.id).push(line)) {
          jobOf(source.id).progress = trackerOf(source.id).snapshot()
          return
        }
        record(jobOf(source.id), line)
      })
    })
    proc.on('close', code => {
      // Flush a summary line a killed child left without its newline.
      if (outTail.trim()) jobOf(source.id).stdout.push(outTail)
      children.delete(source.id)
      cancelMarkers.delete(source.id)
      try { rmSync(cancelFile, { force: true }) } catch { /* best effort */ }
      resolve(code ?? -1)
    })
  })
}

async function startImport(ctx, source, options) {
  if (starting.has(source.id) || jobOf(source.id).state === 'running') {
    const error = new Error('busy')
    error.code = 'import.busy'
    throw error
  }
  starting.add(source.id)
  try {
    return await startImportLocked(ctx, source, options)
  } finally {
    starting.delete(source.id)
  }
}

async function startImportLocked(ctx, source, { full, locale }) {
  let auth = { kind: source.auth, configured: false }
  if (source.type === 'obsidian') {
    if (source.source === 'git') {
      const checked = validateGitUrl(source.gitUrl)
      if (!checked.ok) {
        const error = new Error(checked.code)
        error.code = GIT_URL_CODES[checked.code] || 'error.gitUrlInvalid'
        throw error
      }
      const ref = String(source.gitRef || '')
      const subdir = String(source.gitSubdir || '').replace(/\\/g, '/')
      if (ref.startsWith('-') || /[\u0000-\u001f]/.test(ref)) {
        const error = new Error('git ref')
        error.code = 'error.gitRefInvalid'
        throw error
      }
      if (subdir.startsWith('-') || subdir.split('/').includes('..')) {
        const error = new Error('git path')
        error.code = 'error.gitPathInvalid'
        throw error
      }
      // A public repository needs no token. When one is saved it is handed to
      // git through the environment; only the Host ever sees the secret.
      auth = await resolveAuth(ctx, source)
    } else {
      if (!source.vaultPath) {
        const error = new Error('no folder')
        error.code = 'error.vaultPathMissing'
        throw error
      }
      if (!isAbsolute(source.vaultPath)) {
        // A relative path would resolve against the Host's install directory,
        // not the folder the user picked, and the article's file:// URL would be
        // wrong for ever.
        const error = new Error('relative folder')
        error.code = 'error.pathNotAbsolute'
        throw error
      }
      try {
        if (!statSync(source.vaultPath).isDirectory()) {
          const error = new Error('not a folder')
          error.code = 'error.vaultNotDir'
          throw error
        }
      } catch (error) {
        if (error?.code && String(error.code).startsWith('error.')) throw error
        const missing = new Error('folder missing')
        missing.code = 'error.vaultMissing'
        throw missing
      }
    }
  } else if (source.source === 'api') {
    const checked = validateBaseUrl(source.baseUrl)
    if (!checked.ok) {
      const error = new Error(checked.code)
      error.code = 'error.' + checked.code
      throw error
    }
    auth = await resolveAuth(ctx, source)
    if (!auth.configured) {
      const error = new Error(auth.code)
      error.code = auth.code
      throw error
    }
    // Never start a pull the server will answer anonymously: it would import
    // nothing and report success.
    await requireIdentity(checked.value, auth, source.type, Boolean(source.insecure))
    if (source.type === 'jira') {
      // Without a project selection and without a query the Jira pass would read
      // the whole instance, which is never what "import" should mean.
      const scoped = source.spacesAll || (source.spaces || []).length > 0
        || Boolean(String(source.jql || '').trim())
      if (!scoped) {
        const error = new Error('no scope')
        error.code = 'error.noScope'
        throw error
      }
    } else if (!source.spacesAll && (source.spaces || []).length === 0) {
      const error = new Error('no spaces')
      error.code = source.type === 'rocketchat' ? 'error.rcNoChannels' : 'error.noSpaces'
      throw error
    }
  } else {
    if (!source.filePath) {
      const error = new Error('no file')
      error.code = 'error.filePathMissing'
      throw error
    }
    if (!isAbsolute(source.filePath)) {
      const error = new Error('relative file')
      error.code = 'error.pathNotAbsolute'
      throw error
    }
    if (!existsSync(source.filePath)) {
      const error = new Error('file missing')
      error.code = 'error.fileMissing'
      throw error
    }
  }

  const job = idleJob(source.id)
  job.state = 'running'
  job.source = source.source
  job.type = source.type
  job.phase = ''
  // A file, a vault folder and a repository have no incremental mode: every run
  // reads the whole source, and the diff decides what changed. Calling that run
  // "incremental" in the report would be a lie.
  const wholeSource = source.source === 'file' || source.source === 'folder'
    || source.source === 'git'
  job.mode = wholeSource || full ? 'full' : 'incremental'
  job.locale = LANGUAGES.has(locale) ? locale : source.locale
  job.startedAt = new Date().toISOString()
  jobs.set(source.id, job)
  trackerOf(source.id).reset()

  spawnImport(source, { mode: job.mode, locale: job.locale, auth })
    .then(code => finish(ctx, source.id, code))
    .catch(error => {
      const child = children.get(source.id)
      if (child) {
        try { child.kill() } catch { /* already gone */ }
      }
      return finish(ctx, source.id, -1, error instanceof Error ? error.message : String(error))
    })

  return publicJob(source.id)
}

function cancelImport(sourceId) {
  const job = jobOf(sourceId)
  const child = children.get(sourceId)
  if (job.state !== 'running' || !child) {
    const error = new Error('nothing to cancel')
    error.code = 'import.notRunning'
    throw error
  }
  const marker = cancelMarkers.get(sourceId)
  const firstPress = !job.cancelling
  const graceful = firstPress
    && marker
    && (job.type === 'jira' || job.type === 'obsidian' || job.type === 'rocketchat')
  job.cancelling = true
  if (graceful) {
    // Stop at the next page boundary and keep what is already written, on every
    // platform: the engine watches this marker. A signal is deliberately not sent
    // here. On Windows `kill` is TerminateProcess and would lose the manifest; on
    // POSIX it would race the engine's own handler, and a SIGTERM that lands
    // before the handler is installed kills the process with code null — the run
    // then looks like a crash with -1 instead of a clean cancel with 3.
    try { writeFileSync(marker, new Date().toISOString(), 'utf8') } catch { /* best effort */ }
  } else {
    // A second press means "now": no page boundary, no manifest.
    child.kill('SIGTERM')
  }
  return publicJob(sourceId)
}

// ---------------------------------------------------------------------------
// HTTP helpers and the route table
// ---------------------------------------------------------------------------

function json(res, status, payload) {
  const body = JSON.stringify(payload)
  res.writeHead(status, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
    'content-length': Buffer.byteLength(body),
  })
  res.end(body)
}

function fail(res, code, params = {}, status = 400) {
  return json(res, status, { ok: false, error: code, params })
}

/** Route handlers report a refusal as data; the dispatcher turns it into the response. */
function failure(code, params = {}, status = 400) {
  return { ok: false, error: code, params, status }
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks = []
    req.on('data', chunk => {
      size += chunk.length
      if (size > 128 * 1024) {
        reject(new Error('request body too large'))
        req.destroy()
        return
      }
      chunks.push(chunk)
    })
    req.on('end', () => {
      if (chunks.length === 0) return resolve({})
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8')))
      } catch {
        reject(new Error('invalid JSON body'))
      }
    })
    req.on('error', reject)
  })
}

/**
 * A write may come from this app and nowhere else.
 *
 * DSH's own request fence trusts a request that carries no browser markers at
 * all (`Origin`/`Referer` absent): the desktop shell serves the page from the
 * `dsh-app://` scheme and forwards its requests here without an `Origin`, and a
 * local tool has none either. Everything else is checked against the listener
 * that received the request and the origin the web server advertises, so a page
 * on another site — which always attaches its own `Origin` to a POST — is still
 * refused.
 */
const LOOPBACK = new Set(['127.0.0.1', 'localhost', '::1', '[::1]'])

function sameOrigin(req, advertised) {
  const origin = req.headers.origin
  const referer = req.headers.referer
  const host = req.headers.host || ''
  if (origin === undefined && referer === undefined) {
    return { ok: true, reason: 'no-browser-markers' }
  }
  const candidates = [origin, referer].filter(value => typeof value === 'string' && value !== '')
  for (const raw of candidates) {
    if (raw === 'null') continue
    let url
    try {
      url = new URL(raw)
    } catch {
      continue
    }
    if (url.protocol === 'dsh-app:') return { ok: true, reason: 'desktop-shell' }
    if (url.protocol !== 'http:' && url.protocol !== 'https:') continue
    // A matching Host alone proves nothing: a page on evil.example can rebind
    // that name to 127.0.0.1 and send a matching Origin. Accept the same-host
    // branch only for a loopback listener; a real LAN origin is covered by the
    // advertised address below.
    if (host && url.host === host
      && LOOPBACK.has(String(host).replace(/:\d+$/, ''))) {
      return { ok: true, reason: 'same-host' }
    }
    if (advertised && url.host === advertised) return { ok: true, reason: 'advertised' }
    if (host && LOOPBACK.has(url.hostname) && LOOPBACK.has(String(host).replace(/:\d+$/, ''))) {
      const port = (value) => (/:(\d+)$/.exec(value) || [])[1] || ''
      if (port(url.host) === port(host)) return { ok: true, reason: 'loopback-alias' }
    }
  }
  return {
    ok: false,
    reason: 'foreign-origin',
    origin: String(origin ?? ''),
    referer: String(referer ?? ''),
    host,
  }
}

let lastRejectedWrite = null

function requestOrigin(webServer) {
  try {
    return new URL(webServer.getOrigin()).host
  } catch {
    return ''
  }
}

const INSPECT_CODES = {
  'rc-auth': 'error.rcAuth',
  'rc-http': 'error.rcHttp',
  'rc-empty': 'error.rcEmpty',
  'file-missing': 'error.fileMissing',
  'file-empty': 'error.fileEmpty',
  'file-not-zip': 'error.fileNotZip',
  'file-no-pages': 'error.fileNoPages',
  'file-unreadable': 'error.fileUnreadable',
  'vault-missing': 'error.vaultMissing',
  'vault-not-dir': 'error.vaultNotDir',
  'vault-no-notes': 'error.vaultNoNotes',
  'vault-unreadable': 'error.vaultUnreadable',
  'git-url': 'error.gitUrlEmpty',
  'git-invalid': 'error.gitUrlInvalid',
  'git-scheme': 'error.gitScheme',
  'git-ref-invalid': 'error.gitRefInvalid',
  'git-path-invalid': 'error.gitPathInvalid',
  'git-missing': 'error.gitMissing',
  'git-auth': 'error.gitAuth',
  'git-not-found': 'error.gitNotFound',
  'git-network': 'error.gitNetwork',
  'git-ref-missing': 'error.gitRefMissing',
  'git-failed': 'error.gitFailed',
}

function inspectKey(code, fallback = 'error.fileUnreadable') {
  return INSPECT_CODES[code] ?? fallback
}

/** Codes `validateGitUrl` returns are keys; the page needs one error key each. */
const GIT_URL_CODES = {
  'git.empty': 'error.gitUrlEmpty',
  'git.invalid': 'error.gitUrlInvalid',
  'git.credentials': 'error.gitUrlCredentials',
  'git.scheme': 'error.gitScheme',
}

function fileSummary(path) {
  try {
    const stat = statSync(path)
    return { bytes: stat.size, mtime: stat.mtime.toISOString() }
  } catch {
    return { bytes: 0, mtime: '' }
  }
}

/** Everything the page may see about one source: never a token or password. */
function publicSource(source, registry, extra = {}) {
  return {
    id: source.id,
    name: source.name,
    type: source.type,
    source: source.source,
    auth: source.auth,
    baseUrl: source.baseUrl,
    filePath: source.filePath,
    file: source.filePath ? fileSummary(source.filePath) : null,
    vaultPath: source.vaultPath,
    vault: source.vaultPath ? fileSummary(source.vaultPath) : null,
    gitUrl: source.gitUrl,
    gitRef: source.gitRef,
    gitSubdir: source.gitSubdir,
    // The Rocket.Chat user id belongs with the origin: a base of chat messages
    // records whose view of the channels it holds.
    userId: source.userId,
    spaces: source.spaces,
    spacesAll: source.spacesAll,
    insecure: Boolean(source.insecure),
    jql: source.jql,
    kindLocked: kindLockedFor(source),
    locationLocked: locationLockedFor(source),
    root: source.root,
    schedule: source.schedule,
    lastSuccess: source.lastSuccess,
    lastFull: source.lastFull,
    lastError: source.lastError,
    lastRun: source.lastRun,
    taskId: source.taskId,
    imported: Boolean(source.imported),
    urlLocked: urlLockedFor(source),
    isDefault: source.id === registry.defaultId,
    ...extra,
  }
}

function countArticles(root) {
  let count = 0
  const walk = (dir, depth) => {
    if (depth > 6) return
    let entries
    try {
      entries = readdirSync(dir, { withFileTypes: true })
    } catch {
      return
    }
    for (const entry of entries) {
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        const topLevel = depth === 0
        const ownDir = entry.name === '.git' || entry.name === 'node_modules'
          || (topLevel && (entry.name === 'raw' || entry.name === 'attachments'))
        if (!ownDir) walk(full, depth + 1)
        continue
      }
      if (entry.name.endsWith('.md') && entry.name !== 'INDEX.md' && entry.name !== 'README.md') {
        try {
          if (statSync(full).size > 0) count += 1
        } catch {
          /* unreadable article does not change the count */
        }
      }
    }
  }
  walk(root, 0)
  return count
}

function sourceList(registry) {
  return registry.sources.map(source => ({
    id: source.id,
    name: source.name,
    type: source.type,
    source: source.source,
    auth: source.auth,
    baseUrl: source.baseUrl,
    filePath: source.filePath,
    vaultPath: source.vaultPath,
    gitUrl: source.gitUrl,
    gitRef: source.gitRef,
    userId: source.userId,
    jql: source.jql,
    root: source.root,
    isDefault: source.id === registry.defaultId,
    imported: Boolean(source.imported),
    insecure: Boolean(source.insecure),
    urlLocked: urlLockedFor(source),
    articleCount: countArticles(source.root),
    lastSuccess: source.lastSuccess,
    lastError: source.lastError,
    job: { state: jobOf(source.id).state },
  }))
}

async function credentialFlags(ctx, source) {
  const credentials = ctx.get('credentials')
  let tokenConfigured = false
  let basicConfigured = false
  let basicUser = ''
  const stored = await readCredential(ctx, source)
  const payload = stored?.kind === 'grant' ? stored.payload : undefined
  if (payload?.auth === 'token') tokenConfigured = Boolean(payload.token)
  if (payload?.auth === 'basic') {
    basicConfigured = Boolean(payload.user && payload.password)
    basicUser = basicConfigured ? String(payload.user) : ''
  }
  return { tokenConfigured, basicConfigured, basicUser, credentialsAvailable: Boolean(credentials) }
}

async function stateOf(ctx, source, registry) {
  const flags = await credentialFlags(ctx, source)
  return {
    ok: true,
    ...publicSource(source, registry, {
      ...flags,
      kbRoot: source.root,
      articleCount: countArticles(source.root),
      nextRun: dueMode(source, Date.now()),
      job: publicJob(source.id),
      lastRejectedWrite,
    }),
  }
}

/** Workspaces the page may bind, with the sources each one already uses. */
function workspaceList(ctx, registry) {
  const workspaces = ctx.get('workspaceRegistry')
  let rows = []
  try {
    rows = workspaces?.list?.() || []
  } catch {
    rows = []
  }
  return rows.map(workspace => {
    // DSH 0.4: a workspace owns an environment; its main directory is the
    // first resource of the default environment, not `workspace.path`.
    let directory = ''
    try {
      directory = workspaces?.environments?.mainDirectory?.(workspace.defaultEnvironmentId) || ''
    } catch {
      directory = ''
    }
    return {
      id: String(workspace.id),
      title: String(workspace.title || directory || workspace.id),
      path: String(directory),
      sources: registry.workspaces?.[String(workspace.id)] || [],
    }
  })
}

// ---------------------------------------------------------------------------
// exports shared with the tool half
// ---------------------------------------------------------------------------

/** The current source registry, migrated and with roots resolved. */
export function loadSources() {
  return loadRegistry()
}

/**
 * Workspace owning the calling Agent's directory, or an empty string.
 *
 * The tools use it to pick the workspace's source set. A missing service, a
 * disposed directory, or an unowned directory all simply mean "no binding", and
 * the default source applies.
 */
export async function workspaceIdFor(ctx, agent, signal) {
  if (!agent) return ''
  let directory = ''
  const workingDirectory = ctx.get('workingDirectory')
  if (workingDirectory) {
    try {
      directory = await workingDirectory.ensure(agent, signal)
    } catch {
      directory = ''
    }
  }
  if (!directory) return ''
  const workspaces = ctx.get('workspaceRegistry')
  if (!workspaces?.resolveByPath) return ''
  try {
    const workspace = await workspaces.resolveByPath(directory)
    return workspace ? String(workspace.id) : ''
  } catch {
    return ''
  }
}

// ---------------------------------------------------------------------------
// portable base archives
// ---------------------------------------------------------------------------

function codedError(code, detail = '') {
  const error = new Error(detail || code)
  error.code = code
  if (detail) error.detail = detail
  return error
}

function exportsDirectory() {
  return join(kbHome(), 'exports')
}

/** Characters Windows forbids in a file name; the same rule keeps the path one segment. */
const UNSAFE_EXPORT_NAME = /[<>:"/\\|?*\x00-\x1f]/
const RESERVED_EXPORT_NAME = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])$/i

function defaultExportDirectory() {
  const documents = join(homedir(), 'Documents')
  return existsSync(documents) ? documents : homedir()
}

/** Where the export dialog starts: the user's Documents and a name from the source. */
function exportPlan(source) {
  const base = String(source.name || source.id || 'knowledge-base')
    .replace(UNSAFE_EXPORT_NAME, '-')
    .replace(/\s+/g, ' ')
    .replace(/^[.\s]+|[.\s]+$/g, '')
    .slice(0, 60) || 'knowledge-base'
  return {
    directory: defaultExportDirectory(),
    fileName: `${base}-${new Date().toISOString().slice(0, 10)}.zip`,
  }
}

/** One file name, never a path; `.zip` is added when the user leaves it out. */
function cleanExportName(raw) {
  let name = String(raw ?? '').trim()
  if (!name) throw codedError('error.exportName')
  if (!/\.zip$/i.test(name)) name += '.zip'
  if (UNSAFE_EXPORT_NAME.test(name) || name.length > 120) throw codedError('error.exportName')
  if (name.startsWith('.') || name.endsWith('.') || name.endsWith(' ')) throw codedError('error.exportName')
  if (RESERVED_EXPORT_NAME.test(name.replace(/\.zip$/i, ''))) name = `kb-${name}`
  return name
}

/** An existing absolute directory; the plugin never creates one the user typed. */
function exportDirectory(raw) {
  const value = String(raw ?? '').trim() || defaultExportDirectory()
  if (!isAbsolute(value)) throw codedError('error.exportDirectory')
  const resolved = resolve(value)
  let info
  try {
    info = statSync(resolved)
  } catch {
    throw codedError('error.exportDirectory')
  }
  if (!info.isDirectory()) throw codedError('error.exportDirectory')
  return resolved
}

const exportJobs = new Map()

function idleExportJob(sourceId) {
  return {
    sourceId,
    state: 'idle',
    path: '',
    bytes: 0,
    articles: 0,
    files: 0,
    progress: { done: 0, total: 0, percent: null },
    startedAt: '',
    finishedAt: '',
    cancelling: false,
    settled: false,
    error: null,
  }
}

function exportJobOf(sourceId) {
  if (!exportJobs.has(sourceId)) exportJobs.set(sourceId, idleExportJob(sourceId))
  return exportJobs.get(sourceId)
}

function publicExportJob(sourceId) {
  const { child, ...rest } = exportJobOf(sourceId)
  return rest
}

/** `PACK <done>/<total>` from `kb.py pack --progress`, in bytes. */
function recordExportProgress(job, line) {
  const match = /^PACK (\d+)\/(\d+)$/.exec(String(line).trim())
  if (!match) return false
  const done = Number(match[1])
  const total = Number(match[2])
  job.progress = {
    done,
    total,
    percent: total > 0 ? Math.min(100, Math.round((done / total) * 100)) : null,
  }
  return true
}

/** Pack one base in the background, into the exact path the user chose. */
function startExport(source, body = {}) {
  if (jobOf(source.id).state === 'running') throw codedError('import.busy')
  if (exportJobOf(source.id).state === 'running') throw codedError('error.exportBusy')
  const root = baseInsideKb(source.root)
  if (!root || !existsSync(root)) throw codedError('error.baseMissing')
  const directory = exportDirectory(body.directory)
  const fileName = cleanExportName(body.fileName)
  const out = join(directory, fileName)
  // Replacing an existing archive is allowed only after the page asked the
  // operator; the pack still writes a temporary file and renames on success, so
  // a failed run leaves the old archive untouched.
  if (existsSync(out) && !body.overwrite) throw codedError('error.exportExists', fileName)
  const metaDir = exportsDirectory()
  mkdirSync(metaDir, { recursive: true })
  const stamp = new Date().toISOString().replace(/[:.]/g, '-')
  const metaFile = join(metaDir, `.meta-${process.pid}-${stamp}.json`)
  writeFileSync(metaFile, JSON.stringify(exportMetadata(source)), 'utf8')

  const job = idleExportJob(source.id)
  job.state = 'running'
  job.path = out
  job.startedAt = new Date().toISOString()
  exportJobs.set(source.id, job)

  let stdout = ''
  let stderr = ''
  let child
  try {
    child = spawn(pythonPath(), [
      enginePath(), '--kb', root, 'pack', '--out', out, '--meta', metaFile, '--progress', '--json',
    ], { env: { ...process.env, PYTHONIOENCODING: 'utf-8' }, windowsHide: true })
  } catch (error) {
    finishExport(job, -1, '', String(error?.message ?? error), metaFile, out)
    return publicExportJob(source.id)
  }
  job.child = child
  child.stdout.on('data', chunk => { stdout += String(chunk) })
  child.stderr.on('data', chunk => {
    const text = String(chunk)
    stderr += text
    for (const line of text.split(/\r?\n/)) {
      if (line.trim()) recordExportProgress(job, line)
    }
  })
  child.on('error', error => {
    finishExport(job, -1, stdout, String(error?.message ?? error), metaFile, out)
  })
  child.on('close', code => {
    finishExport(job, code ?? -1, stdout, stderr, metaFile, out)
  })
  return publicExportJob(source.id)
}

function finishExport(job, code, stdout, stderr, metaFile, out) {
  if (job.settled) return
  job.settled = true
  try { rmSync(metaFile, { force: true }) } catch { /* best effort */ }
  const answer = lastEngineJson(stdout)
  job.finishedAt = new Date().toISOString()
  job.child = null
  if (code === 0 && answer?.ok) {
    // A run that finished before the cancel landed is a success, not a
    // cancellation: reporting it cancelled would hide a valid archive.
    job.state = 'done'
    job.bytes = answer.bytes ?? 0
    job.articles = answer.articles ?? 0
    job.files = answer.files ?? 0
    job.progress = { done: 1, total: 1, percent: 100 }
    job.error = null
  } else if (job.cancelling) {
    job.state = 'cancelled'
    job.error = { code: 'error.cancelled', params: {} }
    // Never remove `out` here: the user may have confirmed replacing an older
    // archive, and the engine renames the new file only on success. A cancelled
    // pack must leave the previous archive untouched.
  } else {
    job.state = 'error'
    job.error = {
      code: 'error.exportFailed',
      params: { detail: String(answer?.detail || stderr || '').slice(0, 200) },
    }
  }
  // The engine writes `<name>.tmp` and renames it; a killed run leaves it behind.
  try { rmSync(`${out}.tmp`, { force: true }) } catch { /* best effort */ }
}

function cancelExport(sourceId) {
  const job = exportJobOf(sourceId)
  if (job.state !== 'running' || !job.child) return publicExportJob(sourceId)
  job.cancelling = true
  try { job.child.kill() } catch { /* already gone */ }
  return publicExportJob(sourceId)
}

/**
 * Show the exported archive in the OS file manager, with the file selected.
 *
 * Only a finished export's own path is ever revealed — the route takes no path
 * from the page — so this cannot become a "open anything on disk" primitive.
 * `explorer.exe` reports exit code 1 even on success, so it is never awaited.
 */
function revealExport(source, logger) {
  const job = exportJobOf(source.id)
  if (job.state !== 'done' || !job.path) throw codedError('error.revealMissing')
  const target = resolve(job.path)
  if (!existsSync(target)) throw codedError('error.revealMissing')
  let command
  let args
  let verbatim = false
  if (process.platform === 'win32') {
    command = 'explorer.exe'
    // Explorer wants `/select,"<path>"` as one token; verbatim keeps Node from
    // re-quoting the switch along with the path (or splitting the folder name).
    args = [`/select,"${target}"`]
    verbatim = true
  } else if (process.platform === 'darwin') {
    command = 'open'
    args = ['-R', target]
  } else {
    command = 'xdg-open'
    args = [dirname(target)]
  }
  const child = spawn(command, args, {
    detached: true,
    stdio: 'ignore',
    ...(verbatim ? { windowsVerbatimArguments: true } : {}),
  })
  child.on('error', error => {
    logger?.warn?.(`knowledge-base: could not reveal the export: ${error?.message ?? error}`)
  })
  child.unref()
  return target
}

/** Public metadata of one source: everything worth carrying, no secret. */
function exportMetadata(source) {
  return {
    name: source.name,
    type: source.type,
    source: source.source,
    baseUrl: source.baseUrl,
    vaultPath: source.vaultPath,
    gitUrl: source.gitUrl,
    gitRef: source.gitRef,
    gitSubdir: source.gitSubdir,
    userId: source.userId,
    jql: source.jql,
    spaces: source.spaces,
    spacesAll: Boolean(source.spacesAll),
    insecure: Boolean(source.insecure),
    schedule: source.schedule,
    locale: source.locale,
    lastSuccess: source.lastSuccess,
    lastFull: source.lastFull,
  }
}

const ARCHIVE_CODES = {
  'archive-missing': 'error.importFile',
  'archive-invalid': 'error.importFormat',
  'archive-meta-missing': 'error.importFormat',
  'archive-format': 'error.importFormat',
  'archive-version': 'error.importFormat',
  'archive-meta-invalid': 'error.importFormat',
  'archive-empty': 'error.importFormat',
  'archive-unsafe': 'error.importUnsafe',
}

/** Create a new source from a portable archive the user points at. */
async function importBase(registry, filePath) {
  const path = String(filePath || '').trim()
  if (!path) throw codedError('error.importPath')
  if (!existsSync(path)) throw codedError('error.importFile')
  const checked = await runEngine(['unpack', '--archive', path, '--check', '--json'], 120_000)
  const summary = lastEngineJson(checked.stdout)
  if (!summary?.ok) {
    const code = ARCHIVE_CODES[String(summary?.code || '')] || 'error.importFormat'
    throw codedError(code, String(summary?.detail || '').slice(0, 200))
  }
  const meta = summary.source && typeof summary.source === 'object' ? summary.source : {}
  const name = String(meta.name || '').trim() || 'Imported'
  const id = uniqueId(name, registry.sources.map(source => source.id))
  const root = join(kbHome(), id)
  const type = meta.type === 'jira' ? 'jira'
    : meta.type === 'obsidian' ? 'obsidian'
      : meta.type === 'rocketchat' ? 'rocketchat' : 'confluence'
  const kind = type === 'obsidian'
    ? (meta.source === 'git' ? 'git' : 'folder')
    : (meta.source === 'file' ? 'file' : 'api')
  if (type === 'obsidian' && kind === 'git') {
    // A hand-made archive is still untrusted input: its address must not be a
    // git transport helper, and it is frozen for the rest of the source's life.
    const checked = validateGitUrl(meta.gitUrl || '')
    if (!checked.ok) throw codedError('error.gitUrlInvalid', 'gitUrl')
  }
  let baseUrl = ''
  if (kind === 'api') {
    const url = validateBaseUrl(meta.baseUrl || '')
    if (!url.ok) throw codedError('error.importFormat', 'baseUrl')
    baseUrl = url.value
  }
  const unpacked = await runEngine(['--kb', root, 'unpack', '--archive', path, '--json'])
  const done = lastEngineJson(unpacked.stdout)
  if (!done?.ok) {
    try { removeTree(root) } catch { /* best effort */ }
    throw codedError('error.importFailed', String(done?.detail || unpacked.stderr).slice(0, 200))
  }
  const created = normalizeSource({
    ...blankSource(id, name),
    name,
    type,
    source: kind,
    baseUrl,
    vaultPath: String(meta.vaultPath || ''),
    gitUrl: String(meta.gitUrl || ''),
    gitRef: String(meta.gitRef || ''),
    gitSubdir: String(meta.gitSubdir || ''),
    userId: String(meta.userId || ''),
    jql: String(meta.jql || ''),
    spaces: Array.isArray(meta.spaces) ? meta.spaces.map(String).slice(0, 2000) : [],
    spacesAll: Boolean(meta.spacesAll),
    insecure: Boolean(meta.insecure),
    schedule: meta.schedule && typeof meta.schedule === 'object' ? meta.schedule : {},
    locale: LANGUAGES.has(meta.locale) ? meta.locale : 'en',
    lastSuccess: String(meta.lastSuccess || ''),
    lastFull: String(meta.lastFull || ''),
    // The base arrived with its origin: that origin is part of the content and is
    // frozen from now on.
    imported: true,
    root,
  }, id)
  registry.sources.push(created)
  if (!registry.defaultId) registry.defaultId = id
  saveRegistry(registry)
  return {
    id,
    name,
    articles: done.articles ?? summary.articles ?? 0,
    source: created,
  }
}

// ---------------------------------------------------------------------------
// routes
// ---------------------------------------------------------------------------

export function registerSettingsUi(ctx) {
  const webServer = ctx.get('webServer')
  if (!webServer) {
    // Never fail silently: without the carrier every route 404s and the page
    // shows an error instead of the settings.
    ctx.logger?.warn?.('knowledge-base: the web server is unavailable, so the settings routes are not registered')
    return
  }

  const sourceRoutes = {
    async state(source, registry) {
      return { ok: true, ...(await stateOf(ctx, source, registry)) }
    },
    async test(source, registry, body) {
      // The page tests the kind, the mode and the credentials it is showing, not
      // the saved ones.
      const type = ['jira', 'confluence', 'obsidian', 'rocketchat'].includes(body.type)
        ? body.type : source.type
      if (type === 'obsidian') {
        const kind = (body.source ?? source.source) === 'git' ? 'git' : 'folder'
        if (kind === 'folder') {
          const path = String(body.vaultPath ?? source.vaultPath ?? '').trim()
          const result = await inspectVault(path)
          if (!result.ok) {
            return failure(inspectKey(result.code, 'error.vaultUnreadable'),
              { detail: result.detail || result.message || '' })
          }
          return {
            ok: true,
            source: 'folder',
            type: 'obsidian',
            spaces: (result.spaces || []).map(space => ({ key: space.key, name: space.name, pages: space.pages })),
            notes: result.notes ?? 0,
            pages: result.notes ?? 0,
            bytes: result.bytes ?? 0,
            unsorted: 0,
          }
        }
        const url = String(body.gitUrl ?? source.gitUrl ?? '').trim()
        const checked = validateGitUrl(url)
        if (!checked.ok) return failure(GIT_URL_CODES[checked.code] || 'error.gitUrlInvalid')
        const ref = String(body.gitRef ?? source.gitRef ?? '').trim()
        if (ref.startsWith('-') || /[\u0000-\u001f]/.test(ref)) {
          return failure('error.gitRefInvalid')
        }
        // A typed secret wins; an empty field means "use the stored one", the
        // same rule as the Confluence check. A public repository needs neither.
        const mode = body.auth === 'basic' ? 'basic' : body.auth === 'bearer' ? 'bearer' : source.auth
        const saved = await resolveAuth(ctx, { ...source, auth: mode })
        const typedUser = String(body.user ?? '').trim()
        const typedPassword = String(body.password ?? '')
        const typedToken = String(body.token ?? '').trim()
        const auth = mode === 'basic'
          ? {
            user: typedUser || String(saved.user || '').trim(),
            password: typedPassword || String(saved.password || ''),
          }
          : { token: typedToken || String(saved.token || '').trim() }
        const result = await inspectGit(url, ref, auth)
        if (!result.ok) {
          return failure(inspectKey(result.code, 'error.gitFailed'),
            { detail: result.detail || result.message || '' })
        }
        return {
          ok: true,
          source: 'git',
          type: 'obsidian',
          spaces: [],
          refs: result.refs || [],
          branches: result.branches || [],
          tags: result.tags || [],
          defaultRef: result.defaultRef || '',
          pages: 0,
          bytes: 0,
          unsorted: 0,
        }
      }
      const kind = type === 'jira' || type === 'rocketchat'
        ? 'api' : ((body.source ?? source.source) === 'file' ? 'file' : 'api')
      if (kind === 'file') {
        const path = String(body.filePath ?? source.filePath ?? '').trim()
        const result = await inspectArchive(path)
        if (!result.ok) return failure(inspectKey(result.code), { detail: result.detail || '' })
        return {
          ok: true,
          source: 'file',
          spaces: (result.spaces || []).map(space => ({ key: space.key, name: space.name, pages: space.pages })),
          pages: result.pages ?? 0,
          bytes: result.bytes ?? 0,
          unsorted: result.unsorted ?? 0,
        }
      }
      const checked = validateBaseUrl(body.baseUrl ?? source.baseUrl)
      if (!checked.ok) return failure('error.' + checked.code)
      // A value the user just typed is tested as typed and is not saved here; an
      // empty field means "use the stored secret". `??` is wrong for that: the page
      // sends its form state, and a stored password is never part of it, so the
      // field arrives as an empty string rather than a missing key — which used to
      // answer "save the password first" to a user who had just saved it.
      const mode = body.auth === 'basic' ? 'basic' : body.auth === 'bearer' ? 'bearer' : source.auth
      // The page tests the TLS policy it is showing, exactly like the credentials.
      const insecure = body.insecure === undefined
        ? Boolean(source.insecure) : Boolean(body.insecure)
      const saved = await resolveAuth(ctx, { ...source, auth: mode })
      const typedUser = String(body.user ?? '').trim()
      const typedPassword = String(body.password ?? '')
      const typedToken = String(body.token ?? '').trim()
      const auth = mode === 'basic'
        ? {
          user: typedUser || String(saved.user || '').trim(),
          password: typedPassword || String(saved.password || ''),
        }
        : {
          token: typedToken || String(saved.token || '').trim(),
          // Rocket.Chat: a typed user id is tested as typed, an empty field means
          // the one already saved next to the token.
          userId: type === 'rocketchat'
            ? (String(body.userId ?? '').trim() || String(source.userId || '').trim())
            : undefined,
        }
      const configured = mode === 'basic'
        ? Boolean(auth.user && auth.password)
        : Boolean(auth.token) && (type !== 'rocketchat' || Boolean(auth.userId))
      if (!configured) {
        return failure(mode === 'basic' ? 'error.basicMissing'
          : type === 'rocketchat' ? 'error.rcMissing' : 'error.tokenMissing')
      }
      try {
        const identity = await requireIdentity(checked.value, auth, type, insecure)
        const spaces = await fetchSpaces(checked.value, auth, type, insecure)
        return {
          ok: true,
          source: 'api',
          type,
          spaces,
          pages: 0,
          bytes: 0,
          unsorted: 0,
          identity: { type: identity?.type || '', username: identity?.username || '' },
        }
      } catch (error) {
        return failure(error.code || 'error.connection', { detail: String(error.message || error).slice(0, 300) })
      }
    },
    async spaces(source) {
      if (source.type === 'obsidian') {
        if (source.source === 'git') {
          // A repository's folders are known only after a clone, which is the
          // import itself; an empty list means "the whole vault".
          return { ok: true, source: 'git', type: 'obsidian', spaces: [], pages: 0, bytes: 0 }
        }
        const result = await inspectVault(source.vaultPath)
        if (!result.ok) return failure(inspectKey(result.code, 'error.vaultUnreadable'))
        return {
          ok: true,
          source: 'folder',
          type: 'obsidian',
          spaces: (result.spaces || []).map(space => ({ key: space.key, name: space.name, pages: space.pages })),
          notes: result.notes ?? 0,
          pages: result.notes ?? 0,
          bytes: result.bytes ?? 0,
        }
      }
      if (source.source === 'file') {
        const result = await inspectArchive(source.filePath)
        if (!result.ok) return failure(inspectKey(result.code))
        return {
          ok: true,
          source: 'file',
          spaces: (result.spaces || []).map(space => ({ key: space.key, name: space.name, pages: space.pages })),
          pages: result.pages ?? 0,
          bytes: result.bytes ?? 0,
        }
      }
      const checked = validateBaseUrl(source.baseUrl)
      if (!checked.ok) return failure('error.' + checked.code)
      const auth = await resolveAuth(ctx, source)
      if (!auth.configured) return failure(auth.code)
      try {
        await requireIdentity(checked.value, auth, source.type, Boolean(source.insecure))
        return { ok: true, source: 'api', type: source.type, spaces: await fetchSpaces(checked.value, auth, source.type, Boolean(source.insecure)) }
      } catch (error) {
        return failure(error.code || 'error.connection', { detail: String(error.message || error).slice(0, 300) })
      }
    },
    async import(source, registry, body) {
      const started = await startImport(ctx, source, { full: Boolean(body.full), locale: body.locale })
      return { ok: true, job: started }
    },
    async cancel(source) {
      return { ok: true, job: cancelImport(source.id) }
    },
    async job(source) {
      return { ok: true, ...publicJob(source.id) }
    },
    async token(source, registry, body) {
      const credentials = ctx.get('credentials')
      if (!credentials) return failure('error.credentials')
      const key = credentialKeyFor(source.id)
      const token = String(body?.token || '').trim()
      if (!token) {
        await credentials.deleteRecord(key)
        return { ok: true, tokenConfigured: false }
      }
      await credentials.modifyRecord(key, async () => ({ kind: 'grant', payload: { auth: 'token', token } }))
      return { ok: true, tokenConfigured: true }
    },
    async basic(source, registry, body) {
      const credentials = ctx.get('credentials')
      if (!credentials) return failure('error.credentials')
      const key = credentialKeyFor(source.id)
      const user = String(body?.user || '').trim()
      const password = String(body?.password || '')
      if (!user || !password) {
        await credentials.deleteRecord(key)
        return { ok: true, basicConfigured: false, basicUser: '' }
      }
      await credentials.modifyRecord(key, async () => ({ kind: 'grant', payload: { auth: 'basic', user, password } }))
      return { ok: true, basicConfigured: true, basicUser: user }
    },
  }

  const dispatcher = async (req, res) => {
    const url = new URL(req.url || '/', 'http://placeholder')
    const parts = url.pathname.slice(PREFIX.length).split('/').filter(Boolean)
    const method = req.method || 'GET'
    const isWrite = method !== 'GET' && method !== 'HEAD'

    if (isWrite) {
      const verdict = sameOrigin(req, requestOrigin(webServer))
      if (!verdict.ok) {
        lastRejectedWrite = { at: new Date().toISOString(), method, route: '/' + parts.join('/'), ...verdict }
        return fail(res, 'error.crossOrigin', {}, 403)
      }
    }

    try {
      if (method === 'GET' && parts.length === 2 && parts[0] === 'locale' && /^[a-z]{2}\.json$/.test(parts[1])) {
        const lang = parts[1].slice(0, 2)
        if (!LANGUAGES.has(lang)) return fail(res, 'error.notFound', {}, 404)
        const body = readFileSync(join(PLUGIN_DIR, 'locale', `${lang}.json`), 'utf8')
        res.writeHead(200, {
          'content-type': 'application/json; charset=utf-8',
          'cache-control': 'no-store',
          'content-length': Buffer.byteLength(body),
        })
        return res.end(body)
      }

      const registry = loadRegistry()

      // ---- the registry itself ------------------------------------------
      if (method === 'GET' && parts.length === 1 && parts[0] === 'sources') {
        return json(res, 200, {
          ok: true,
          defaultId: registry.defaultId,
          sources: sourceList(registry),
          workspaces: workspaceList(ctx, registry),
          registryFile: registryFile(),
        })
      }

      if (method === 'POST' && parts.length === 1 && parts[0] === 'sources') {
        const body = await readBody(req)
        const id = uniqueId(body.id || body.name || 'source', registry.sources.map(source => source.id))
        const root = join(kbHome(), id)
        const created = normalizeSource({ ...blankSource(id, body.name || id), ...body, id, root }, id)
        created.root = root
        if (created.type === 'obsidian' && created.source === 'git') {
          const checked = validateGitUrl(created.gitUrl)
          if (!checked.ok) return fail(res, GIT_URL_CODES[checked.code] || 'error.gitUrlInvalid')
        }
        registry.sources.push(created)
        if (!registry.defaultId) registry.defaultId = id
        saveRegistry(registry)
        return json(res, 200, { ok: true, id, source: publicSource(created, registry) })
      }

      if (method === 'POST' && parts.length === 1 && parts[0] === 'default') {
        const body = await readBody(req)
        if (!sourceById(registry, String(body.id))) return fail(res, 'error.sourceMissing')
        registry.defaultId = String(body.id)
        saveRegistry(registry)
        return json(res, 200, { ok: true, defaultId: registry.defaultId })
      }

      if (method === 'POST' && parts.length === 1 && parts[0] === 'pick-folder') {
        const picker = ctx.get('directoryPickerController')
        if (!picker || typeof picker.pick !== 'function') return fail(res, 'error.noPicker')
        try {
          const picked = await picker.pick(AbortSignal.timeout(600_000))
          return json(res, 200, { ok: true, path: picked ?? null })
        } catch (error) {
          return fail(res, 'error.pickerFailed', {
            detail: String(error?.message ?? error).slice(0, 200),
          })
        }
      }

      if (method === 'POST' && parts.length === 1 && parts[0] === 'import-base') {
        const body = await readBody(req)
        const imported = await importBase(registry, body.filePath)
        return json(res, 200, {
          ok: true,
          id: imported.id,
          name: imported.name,
          articles: imported.articles,
          source: await stateOf(ctx, imported.source, registry),
        })
      }

      if (method === 'POST' && parts.length === 1 && parts[0] === 'workspaces') {
        const body = await readBody(req)
        const workspaceId = String(body.workspaceId || '').trim()
        if (!workspaceId) return fail(res, 'error.workspaceMissing')
        const known = new Set(registry.sources.map(source => source.id))
        const chosen = (Array.isArray(body.sources) ? body.sources : [])
          .map(String).filter(id => known.has(id))
        if (chosen.length) registry.workspaces[workspaceId] = [...new Set(chosen)]
        else delete registry.workspaces[workspaceId]
        saveRegistry(registry)
        return json(res, 200, { ok: true, workspaces: workspaceList(ctx, registry) })
      }

      // ---- one source ---------------------------------------------------
      if (parts[0] === 'sources' && parts.length >= 2) {
        const id = parts[1]
        const action = parts[2] || ''
        const source = sourceById(registry, id)
        if (!source) return fail(res, 'error.sourceMissing', {}, 404)

        if (method === 'POST' && action === 'delete') {
          if (jobOf(id).state === 'running') return fail(res, 'import.busy')
          const inside = baseInsideKb(source.root)
          if (!inside) return fail(res, 'error.baseOutside')
          // Remove the files first: a locked base must leave the source in
          // place, so a later create with the same name cannot inherit its
          // manifest and articles.
          try {
            removeTree(inside)
          } catch (error) {
            return fail(res, 'error.deleteFailed', {
              detail: String(error?.message ?? error).slice(0, 200),
            })
          }
          registry.sources = registry.sources.filter(entry => entry.id !== id)
          for (const [workspaceId, ids] of Object.entries(registry.workspaces)) {
            const left = ids.filter(entry => entry !== id)
            if (left.length) registry.workspaces[workspaceId] = left
            else delete registry.workspaces[workspaceId]
          }
          if (registry.defaultId === id) {
            registry.defaultId = registry.sources.length ? registry.sources[0].id : ''
          }
          saveRegistry(registry)
          // The base and its files are already gone; only the credential is left.
          const credentials = ctx.get('credentials')
          if (credentials) {
            try { await credentials.deleteRecord(credentialKeyFor(id)) } catch { /* already gone */ }
          }
          return json(res, 200, { ok: true, defaultId: registry.defaultId })
        }

        if (method === 'POST' && action === 'clear') {
          if (jobOf(id).state === 'running') return fail(res, 'import.busy')
          const inside = baseInsideKb(source.root)
          if (!inside) return fail(res, 'error.baseOutside')
          try {
            removeTree(inside)
          } catch (error) {
            return fail(res, 'error.clearFailed', { detail: String(error?.message ?? error).slice(0, 200) })
          }
          const cleared = patchSource(registry, id, {
            lastSuccess: '', lastFull: '', lastRun: null, lastError: '',
          })
          return json(res, 200, { ok: true, source: await stateOf(ctx, cleared, registry) })
        }

        if (action === 'export') {
          const sub = parts[3] || ''
          if (method === 'GET' && !sub) {
            // A cancelled run leaves nothing to report; opening the plan again
            // starts from idle instead of resurfacing "cancelled" later.
            if (exportJobOf(source.id).state === 'cancelled') exportJobs.delete(source.id)
            return json(res, 200, { ok: true, ...exportPlan(source), job: publicExportJob(source.id) })
          }
          if (method === 'GET' && sub === 'job') {
            return json(res, 200, { ok: true, ...publicExportJob(source.id) })
          }
          if (method === 'POST' && !sub) {
            const body = await readBody(req)
            return json(res, 200, { ok: true, job: startExport(source, body) })
          }
          if (method === 'POST' && sub === 'cancel') {
            return json(res, 200, { ok: true, job: cancelExport(source.id) })
          }
          if (method === 'POST' && sub === 'reveal') {
            return json(res, 200, { ok: true, path: revealExport(source, ctx.logger) })
          }
          return fail(res, 'error.notFound', {}, 404)
        }

        if (method === 'POST' && action === '') {
          const body = await readBody(req)
          if (kindLockedFor(source) && body.type !== undefined && String(body.type) !== source.type) {
            return fail(res, 'error.kindLocked')
          }
          if (urlLockedFor(source) && body.baseUrl !== undefined
            && normalizeBaseUrl(body.baseUrl) !== normalizeBaseUrl(source.baseUrl)) {
            return fail(res, 'error.baseUrlLocked')
          }
          // An Obsidian article records where it came from; repointing the folder
          // or the repository would make the base claim a vault it never read.
          if (source.type === 'obsidian' && locationLockedFor(source)) {
            for (const field of ['vaultPath', 'gitUrl', 'gitRef', 'gitSubdir']) {
              if (body[field] !== undefined
                && String(body[field] ?? '') !== String(source[field] ?? '')) {
                return fail(res, 'error.locationLocked')
              }
            }
          }
          if ((body.type ?? source.type) === 'obsidian'
            && (body.source ?? source.source) === 'git'
            && String(body.gitUrl ?? source.gitUrl ?? '').trim()) {
            const checked = validateGitUrl(body.gitUrl ?? source.gitUrl)
            if (!checked.ok) return fail(res, GIT_URL_CODES[checked.code] || 'error.gitUrlInvalid')
          }
          const updated = normalizeSource({
            ...source,
            ...body,
            // The page sends `schedule`; older clients sent the two day counts
            // at the top level, and the legacy /config route still does.
            schedule: body.schedule && typeof body.schedule === 'object'
              ? body.schedule
              : (body.incrementalDays !== undefined || body.fullDays !== undefined
                ? {
                  incrementalDays: body.incrementalDays ?? source.schedule?.incrementalDays,
                  fullDays: body.fullDays ?? source.schedule?.fullDays,
                }
                : source.schedule),
            id,
            root: source.root,
          }, id)
          const index = registry.sources.findIndex(entry => entry.id === id)
          registry.sources[index] = updated
          if (LANGUAGES.has(body.locale)) updated.locale = body.locale
          saveRegistry(registry)
          return json(res, 200, { ok: true, source: await stateOf(ctx, updated, registry) })
        }

        if (sourceRoutes[action]) {
          if (method === 'GET' && action !== 'state' && action !== 'job' && action !== 'spaces') {
            return fail(res, 'error.notFound', {}, 404)
          }
          const body = action === 'state' || action === 'job' || action === 'spaces' ? {} : await readBody(req)
          const result = await sourceRoutes[action](source, registry, body)
          if (result && result.ok === false) {
            return fail(res, result.error, result.params, result.status || 400)
          }
          return json(res, 200, result)
        }
        return fail(res, 'error.notFound', {}, 404)
      }

      // ---- legacy single-source routes act on the default source --------
      const legacy = parts.length === 1 ? parts[0] : ''
      const source = defaultSource(registry)
      if (!source && legacy) return fail(res, 'error.noSources', {}, 409)
      if (legacy === 'state' && method === 'GET') {
        return json(res, 200, {
          ...(await stateOf(ctx, source, registry)),
          defaultId: registry.defaultId,
          sources: sourceList(registry),
        })
      }
      if (legacy === 'config' && method === 'POST') {
        const body = await readBody(req)
        if (urlLockedFor(source) && body.baseUrl !== undefined
          && normalizeBaseUrl(body.baseUrl) !== normalizeBaseUrl(source.baseUrl)) {
          return fail(res, 'error.baseUrlLocked')
        }
        const checked = validateBaseUrl(body.baseUrl)
        if ((body.source ?? source.source) === 'api' && checked.value && !checked.ok) {
          return fail(res, 'error.' + checked.code)
        }
        // A field the caller did not send keeps its current value: this route is a
        // 1.0.0 compatibility shim, and wiping an unmentioned URL, project list or
        // JQL would quietly empty a source it was only asked to rename.
        const updated = normalizeSource({
          ...source,
          source: body.source === 'file' ? 'file' : body.source === 'api' ? 'api' : source.source,
          auth: body.auth === 'basic' ? 'basic' : body.auth === 'bearer' ? 'bearer' : source.auth,
          baseUrl: checked.value || source.baseUrl,
          filePath: body.filePath === undefined ? source.filePath : String(body.filePath).trim(),
          spaces: Array.isArray(body.spaces) ? body.spaces.map(String).slice(0, 2000) : source.spaces,
          spacesAll: body.spacesAll === undefined ? source.spacesAll : Boolean(body.spacesAll),
          schedule: {
            incrementalDays: clampInt(body.incrementalDays ?? source.schedule?.incrementalDays, 1, 3650, 7),
            fullDays: clampInt(body.fullDays ?? source.schedule?.fullDays, 1, 3650, 30),
          },
          ...(body.name ? { name: String(body.name) } : {}),
          ...(LANGUAGES.has(body.locale) ? { locale: body.locale } : {}),
        }, source.id)
        const index = registry.sources.findIndex(entry => entry.id === source.id)
        registry.sources[index] = updated
        saveRegistry(registry)
        return json(res, 200, { ok: true, state: publicSource(updated, registry) })
      }
      if (legacy && sourceRoutes[legacy] && (method === 'GET'
        ? ['spaces', 'job'].includes(legacy) : true)) {
        const body = method === 'GET' ? {} : await readBody(req)
        const result = await sourceRoutes[legacy](source, registry, body)
        if (result && result.ok === false) return fail(res, result.error, result.params, result.status || 400)
        return json(res, 200, result)
      }

      return fail(res, 'error.notFound', {}, 404)
    } catch (error) {
      const code = error instanceof Error && error.code ? String(error.code) : 'error.internal'
      return fail(res, code, { detail: error instanceof Error ? error.message.slice(0, 300) : String(error) })
    }
  }

  const disposeRoute = webServer.register({ kind: 'prefix', path: PREFIX, handler: dispatcher })

  // Hourly tick: imports run in the Host, not in a chat session, so they keep
  // working with no browser open. Every source keeps its own schedule.
  const timer = setInterval(() => {
    const registry = loadRegistry()
    for (const source of registry.sources) {
      if (jobOf(source.id).state === 'running') continue
      const mode = dueMode(source, Date.now())
      if (!mode) continue
      startImport(ctx, source, { full: mode === 'full', locale: source.locale })
        .catch(error => ctx.logger?.warn?.(`knowledge-base ${source.id}: ${error?.code ?? error}`))
    }
  }, 60 * 60 * 1000)
  if (typeof timer.unref === 'function') timer.unref()

  ctx.effect(() => () => {
    clearInterval(timer)
    for (const child of children.values()) {
      try { child.kill() } catch { /* process already gone */ }
    }
    disposeRoute()
  })
}
