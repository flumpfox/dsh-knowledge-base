/**
 * Integration checks for the Host half: real HTTP routes, the real kb.py engine,
 * and the Confluence mock from engine/tests.
 *
 * The page is served by the DSH Host in production, so the test reproduces that
 * shape: one `webServer.register()` call captured into a plain node:http server,
 * a fake credential store, and an optional fake schedule service.
 */
import assert from 'node:assert/strict'
import { before, after, test } from 'node:test'
import { execFileSync, spawn } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import http from 'node:http'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { credentialKeyFor, registerSettingsUi } from '../server.js'
import { cardLocale } from '../index.js'
import { findPython } from '../../tools/lib/python.mjs'
const HERE = dirname(fileURLToPath(import.meta.url))
const PLUGIN = resolve(HERE, '..')
const REPO = resolve(PLUGIN, '..')
const ENGINE = join(REPO, 'engine', 'kb.py')
const MOCK = join(REPO, 'engine', 'tests', 'mock_confluence.py')
const JIRA_MOCK = join(REPO, 'engine', 'tests', 'mock_jira.py')
const ROCKETCHAT_MOCK = join(REPO, 'engine', 'tests', 'mock_rocketchat.py')
const FIXTURE = join(REPO, 'engine', 'tests', 'make_fixture.py')

const PYTHON = process.env.KB_PYTHON || findPython()
assert.ok(PYTHON, 'Python 3 is required to run the integration tests (set KB_PYTHON)')

const TOKEN = 'test-token'
const delay = ms => new Promise(done => setTimeout(done, ms))

/** Run one test against its own registry and bases, then restore the shared one. */
async function withHome(name, run) {
  const previous = process.env.KB_DIR
  process.env.KB_DIR = join(work, name)
  mkdirSync(process.env.KB_DIR, { recursive: true })
  try {
    return await run()
  } finally {
    process.env.KB_DIR = previous
  }
}

let work
let fixture
let mock
let mockUrl
let jiraMock
let jiraUrl
let chatMock
let chatUrl
let chatTlsMock
let chatTlsUrl
const bodies = []

/** Start the Confluence mock with extra arguments and return its base URL. */
async function startMock(extra = []) {
  const proc = spawn(PYTHON, [MOCK, '--port', '0', ...extra], { stdio: ['ignore', 'pipe', 'ignore'] })
  const first = await new Promise(done => proc.stdout.once('data', chunk => done(String(chunk))))
  return {
    url: `http://127.0.0.1:${/PORT=(\d+)/.exec(first)[1]}`,
    stop: () => proc.kill(),
  }
}

/** The same for the Jira mock, which serves API 2 and refuses JQL it cannot honour. */
async function startJiraMock(extra = []) {
  const proc = spawn(PYTHON, [JIRA_MOCK, '--port', '0', ...extra], { stdio: ['ignore', 'pipe', 'ignore'] })
  const first = await new Promise(done => proc.stdout.once('data', chunk => done(String(chunk))))
  return {
    url: `http://127.0.0.1:${/PORT=(\d+)/.exec(first)[1]}`,
    stop: () => proc.kill(),
  }
}

/** Rocket.Chat: channels, a private group, a hidden thread reply and a file upload. */
async function startChatMock(extra = [], secure = false) {
  const proc = spawn(PYTHON, [ROCKETCHAT_MOCK, '--port', '0', ...extra], { stdio: ['ignore', 'pipe', 'ignore'] })
  const first = await new Promise(done => proc.stdout.once('data', chunk => done(String(chunk))))
  return {
    url: `${secure ? 'https' : 'http'}://127.0.0.1:${/PORT=(\d+)/.exec(first)[1]}`,
    stop: () => proc.kill(),
  }
}

/**
 * A self-signed certificate for 127.0.0.1, or null when openssl is unavailable.
 * Generated at run time: a committed test key is still a private key.
 */
function makeSelfSigned(dir) {
  mkdirSync(dir, { recursive: true })
  const cert = join(dir, 'tls-cert.pem')
  const key = join(dir, 'tls-key.pem')
  const candidates = [
    process.env.OPENSSL,
    'openssl',
    'C:\\Program Files\\Git\\usr\\bin\\openssl.exe',
    '/usr/bin/openssl',
    '/usr/local/bin/openssl',
  ].filter(Boolean)
  for (const openssl of candidates) {
    try {
      execFileSync(openssl, ['req', '-x509', '-newkey', 'rsa:2048', '-nodes',
        '-keyout', key, '-out', cert, '-days', '1',
        '-subj', '/CN=127.0.0.1', '-addext', 'subjectAltName=IP:127.0.0.1'],
      { stdio: 'ignore' })
      if (existsSync(cert) && existsSync(key)) return { cert, key }
    } catch {
      /* try the next candidate */
    }
  }
  return null
}

function request(url, { method = 'GET', body, headers = {} } = {}) {
  return fetch(url, {
    method,
    headers: {
      accept: 'application/json',
      ...(body === undefined ? {} : { 'content-type': 'application/json' }),
      ...headers,
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).then(async response => {
    const text = await response.text()
    bodies.push(text)
    let data = null
    try {
      data = JSON.parse(text)
    } catch {
      data = null
    }
    return { status: response.status, text, data }
  })
}

/** The product seeds nothing; tests start with one source so legacy routes have a target. */
function seedRegistry() {
  const home = process.env.KB_DIR
  const file = join(home, 'knowledge-sources.json')
  if (existsSync(file)) return
  mkdirSync(home, { recursive: true })
  const source = {
    id: 'default', name: 'default', type: 'confluence', source: 'api', auth: 'bearer',
    baseUrl: '', filePath: '', spaces: [], spacesAll: false, root: join(home, 'default'),
    schedule: { incrementalDays: 7, fullDays: 30 }, lastSuccess: '', lastFull: '',
    lastError: '', lastRun: null, taskId: '', locale: 'en', imported: false,
  }
  writeFileSync(file, JSON.stringify({
    version: 2, defaultId: 'default', sources: [source], workspaces: {},
  }, null, 2))
}

/** Boot one plugin instance behind a real HTTP listener. */
async function boot({ withSchedule = false, records = new Map(), workspaces = null } = {}) {
  seedRegistry()
  const calls = []
  let handler = null
  const cleanups = []
  const services = {
    webServer: {
      register: route => {
        handler = route.handler
        return () => { handler = null }
      },
    },
    workspaceRegistry: workspaces || {
      list: () => [],
      resolveByPath: async () => undefined,
    },
    credentials: {
      async readRecord(key) {
        return records.get(key)
      },
      async modifyRecord(key, mutate) {
        const next = await mutate(records.get(key))
        if (next === undefined) records.delete(key)
        else records.set(key, next)
        return next
      },
      async deleteRecord(key) {
        records.delete(key)
      },
    },
  }
  if (withSchedule) {
    services.schedule = {
      async create(input) {
        calls.push({ op: 'create', input })
        return { id: 'task-1', ...input }
      },
      async edit(input) {
        calls.push({ op: 'edit', input })
        return { id: input.id, active: input.patch?.active ?? true }
      },
    }
  }
  const ctx = {
    get: name => services[name],
    effect: fn => {
      const cleanup = fn()
      cleanups.push(cleanup)
      return cleanup
    },
    logger: { warn: () => {} },
  }
  registerSettingsUi(ctx)
  assert.ok(handler, 'the plugin must register its route prefix')
  const server = http.createServer((req, res) => handler(req, res))
  await new Promise(done => server.listen(0, '127.0.0.1', done))
  const base = `http://127.0.0.1:${server.address().port}`
  return {
    base,
    calls,
    records,
    call: (path, options = {}) => request(base + '/x-knowledge-base' + path, {
      ...options,
      headers: {
        ...(options.method && options.method !== 'GET' ? { origin: base } : {}),
        ...(options.headers || {}),
      },
    }),
    async close() {
      for (const cleanup of cleanups) {
        if (typeof cleanup === 'function') cleanup()
      }
      server.closeAllConnections?.()
      await new Promise(done => server.close(done))
    },
  }
}

async function waitForJob(plugin, predicate, { path = '/job', timeoutMs = 40_000 } = {}) {
  const deadline = Date.now() + timeoutMs
  let last = null
  while (Date.now() < deadline) {
    const response = await plugin.call(path)
    last = response.data
    if (predicate(last)) return last
    await delay(120)
  }
  throw new Error('the job did not settle: ' + JSON.stringify(last))
}

before(async () => {
  work = mkdtempSync(join(tmpdir(), 'confluence-kb-test-'))
  process.env.KB_DIR = join(work, 'home')
  process.env.KB_ENGINE = ENGINE
  process.env.KB_PYTHON = PYTHON
  mkdirSync(process.env.KB_DIR, { recursive: true })
  fixture = join(work, 'fixture.zip')
  execFileSync(PYTHON, [FIXTURE, fixture], { stdio: 'ignore' })

  mock = await startMock(['--delay', '0.25'])
  mockUrl = mock.url
  jiraMock = await startJiraMock()
  jiraUrl = jiraMock.url
  chatMock = await startChatMock()
  chatUrl = chatMock.url
  const tls = makeSelfSigned(join(work, 'tls'))
  if (tls) {
    chatTlsMock = await startChatMock(['--tls-cert', tls.cert, '--tls-key', tls.key], true)
    chatTlsUrl = chatTlsMock.url
  }
})

after(async () => {
  mock?.stop()
  jiraMock?.stop()
  chatMock?.stop()
  chatTlsMock?.stop()
  if (work) rmSync(work, { recursive: true, force: true })
})

test('the plugin refuses a write that comes from another site', async () => {
  const plugin = await boot()
  try {
    const denied = await request(plugin.base + '/x-knowledge-base/config', {
      method: 'POST',
      body: { source: 'api' },
      headers: { origin: 'http://evil.example' },
    })
    assert.equal(denied.status, 403)
    assert.equal(denied.data.error, 'error.crossOrigin')
    const afterDenial = await plugin.call('/state')
    assert.equal(afterDenial.data.lastRejectedWrite.reason, 'foreign-origin')
    assert.equal(afterDenial.data.lastRejectedWrite.origin, 'http://evil.example')

    // A sandboxed document sends Origin: null; that is not this app either.
    const sandboxed = await request(plugin.base + '/x-knowledge-base/config', {
      method: 'POST',
      body: { source: 'api' },
      headers: { origin: 'null' },
    })
    assert.equal(sandboxed.status, 403)

    // DSH's own fence: no browser markers means the desktop shell or a local
    // tool, both of which are already trusted by the platform.
    const shell = await request(plugin.base + '/x-knowledge-base/config', {
      method: 'POST',
      body: { source: 'api' },
    })
    assert.equal(shell.status, 200, shell.text)

    // The loopback alias of the same listener is still this app.
    const alias = await request(plugin.base.replace('127.0.0.1', 'localhost') + '/x-knowledge-base/config', {
      method: 'POST',
      body: { source: 'api' },
      headers: { origin: plugin.base.replace('127.0.0.1', 'localhost') },
    })
    assert.equal(alias.status, 200, alias.text)
  } finally {
    await plugin.close()
  }
})

test('an empty profile reports no token and no articles', async () => {
  const plugin = await boot()
  try {
    const state = await plugin.call('/state')
    assert.equal(state.status, 200)
    assert.equal(state.data.ok, true)
    assert.equal(state.data.source, 'api')
    assert.equal(state.data.tokenConfigured, false)
    assert.equal(state.data.articleCount, 0)
    assert.equal(state.data.job.state, 'idle')
  } finally {
    await plugin.close()
  }
})

test('a credential key is always exactly two valid segments', () => {
  // The provider refuses anything else when it loads its file, and one bad key
  // takes the whole application down at startup — not just this plugin.
  const valid = /^[a-z][a-z0-9-]*$/
  for (const id of ['default', 'core', 'my-source', 'a1', '123', 'a b', 'a/b', '']) {
    const key = credentialKeyFor(id)
    const parts = key.split('/')
    assert.equal(parts.length, 2, `${key} must have two segments`)
    assert.equal(parts[0], 'knowledge-base-tools')
    assert.match(parts[1], valid, `${key} must be a valid key`)
  }
  assert.equal(credentialKeyFor('default'), 'knowledge-base-tools/default')
  assert.equal(credentialKeyFor('123'), credentialKeyFor('123'), 'the fallback is stable')
  assert.notEqual(credentialKeyFor('123'), credentialKeyFor('124'), 'the fallback is per source')
})

test('one valid credential record per source, whatever the auth kind', async () => {
  await withHome('credentials', async () => {
    const plugin = await boot()
    try {
      const saved = await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
      assert.equal(saved.status, 200)
      const keys = [...plugin.records.keys()]
      assert.equal(keys.length, 1, 'one record per source')
      assert.equal(keys[0], 'knowledge-base-tools/default')
      assert.equal(keys[0].split('/').length, 2)
      assert.equal(plugin.records.get(keys[0]).kind, 'grant')
      assert.equal(plugin.records.get(keys[0]).payload.auth, 'token')

      const basic = await plugin.call('/basic', { method: 'POST', body: { user: 'u', password: 'p' } })
      assert.equal(basic.status, 200)
      assert.equal([...plugin.records.keys()].length, 1, 'the same record is replaced')
      assert.equal(plugin.records.get(keys[0]).payload.auth, 'basic')

      const state = await plugin.call('/state')
      assert.equal(state.data.tokenConfigured, false)
      assert.equal(state.data.basicConfigured, true)
      assert.equal(state.data.basicUser, 'u')

      const cleared = await plugin.call('/basic', { method: 'POST', body: { user: '', password: '' } })
      assert.equal(cleared.status, 200)
      assert.equal(plugin.records.size, 0, 'clearing deletes the record')
    } finally {
      await plugin.close()
    }
  })
})

test('a source with an id that is not a valid key segment gets a hash slot', async () => {
  await withHome('credentials-slot', async () => {
    const plugin = await boot()
    try {
      const created = await plugin.call('/sources', { method: 'POST', body: { id: '123', name: 'Digits' } })
      assert.equal(created.status, 200)
      await plugin.call('/sources/123/token', { method: 'POST', body: { token: 'abc' } })
      const keys = [...plugin.records.keys()]
      assert.equal(keys.length, 1)
      assert.match(keys[0], /^knowledge-base-tools\/s-[0-9a-f]{16}$/)
      assert.equal(keys[0].split('/').length, 2)
    } finally {
      await plugin.close()
    }
  })
})

test('deleting a source deletes its credential', async () => {
  await withHome('credentials-delete', async () => {
    const plugin = await boot()
    try {
      const created = await plugin.call('/sources', { method: 'POST', body: { id: 'second', name: 'Second' } })
      assert.equal(created.status, 200)
      await plugin.call('/sources/second/token', { method: 'POST', body: { token: 'abc' } })
      assert.ok(plugin.records.has('knowledge-base-tools/second'))
      const deleted = await plugin.call('/sources/second/delete', { method: 'POST' })
      assert.equal(deleted.status, 200)
      assert.equal(plugin.records.has('knowledge-base-tools/second'), false)
    } finally {
      await plugin.close()
    }
  })
})

test('the token is stored in the credential store and never returned', async () => {
  const plugin = await boot()
  try {
    const saved = await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
    assert.equal(saved.status, 200)
    assert.equal(saved.data.tokenConfigured, true)
    assert.equal([...plugin.records.values()].some(record => record.payload?.token === TOKEN), true)

    const state = await plugin.call('/state')
    assert.equal(state.data.tokenConfigured, true)
    assert.ok(!state.text.includes(TOKEN), 'the state payload must not carry the token')

    const config = await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', baseUrl: mockUrl, spaces: ['DBA'], spacesAll: false, incrementalDays: 7, fullDays: 30 },
    })
    assert.equal(config.status, 200)
    assert.ok(!config.text.includes(TOKEN))
    const after = await plugin.call('/state')
    assert.ok(!after.text.includes(TOKEN))
    for (const body of bodies) {
      assert.ok(!body.includes(TOKEN), 'no response may echo the token')
    }
  } finally {
    await plugin.close()
  }
})

test('a typed token is tested as typed and a refusal is named as a refusal', async () => {
  const plugin = await boot()
  try {
    const state = await plugin.call('/state')
    assert.equal(state.data.credentialsAvailable, true)
    assert.equal(state.data.tokenConfigured, false)

    const anon = await plugin.call('/test', { method: 'POST', body: { source: 'api', baseUrl: mockUrl } })
    assert.equal(anon.status, 400)
    assert.equal(anon.data.error, 'error.tokenMissing')

    const typed = await plugin.call('/test', {
      method: 'POST', body: { source: 'api', baseUrl: mockUrl, token: TOKEN },
    })
    assert.equal(typed.status, 200)
    assert.equal(typed.data.spaces.length, 2)

    const wrong = await plugin.call('/test', {
      method: 'POST', body: { source: 'api', baseUrl: mockUrl, token: 'not-the-token' },
    })
    assert.equal(wrong.status, 400)
    assert.equal(wrong.data.error, 'error.connection.denied')
  } finally {
    await plugin.close()
  }
})

test('basic auth signs in with a user and password', async () => {
  const basic = await startMock(['--user', 'tester', '--password', 's3cret'])
  // Its own knowledge base: this test imports, and the other API tests must not
  // see those pages as already present.
  const previousHome = process.env.KB_DIR
  process.env.KB_DIR = join(work, 'basic')
  mkdirSync(process.env.KB_DIR, { recursive: true })
  const plugin = await boot()
  try {
    const missing = await plugin.call('/test', {
      method: 'POST', body: { source: 'api', auth: 'basic', baseUrl: basic.url },
    })
    assert.equal(missing.status, 400)
    assert.equal(missing.data.error, 'error.basicMissing')

    const typed = await plugin.call('/test', {
      method: 'POST',
      body: { source: 'api', auth: 'basic', baseUrl: basic.url, user: 'tester', password: 's3cret' },
    })
    assert.equal(typed.status, 200, JSON.stringify(typed.data))
    assert.equal(typed.data.spaces.length, 2)
    assert.equal(typed.data.identity.username, 'tester')

    const saved = await plugin.call('/basic', {
      method: 'POST', body: { user: 'tester', password: 's3cret' },
    })
    assert.equal(saved.data.basicConfigured, true)
    assert.equal(saved.data.basicUser, 'tester')

    const state = await plugin.call('/state')
    assert.equal(state.data.basicConfigured, true)
    assert.equal(state.data.basicUser, 'tester')
    assert.ok(!state.text.includes('s3cret'), 'the password must not travel back')

    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', auth: 'basic', baseUrl: basic.url, spacesAll: true },
    })
    const spaces = await plugin.call('/spaces')
    assert.equal(spaces.status, 200)
    assert.equal(spaces.data.spaces.length, 2)

    // The import must reach kb.py with Basic credentials in the right place:
    // `--user` belongs to `fetch`, not to the top-level parser.
    const started = await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
    assert.equal(started.status, 200, JSON.stringify(started.data))
    const job = await waitForJob(plugin,
      value => value.state !== 'running' && value.task && value.task.state !== 'pending')
    assert.equal(job.state, 'done', `${JSON.stringify(job.error)} :: ${job.lines.join(' | ')}`)
    assert.equal(job.stats.added, 3)
  } finally {
    await plugin.close()
    basic.stop()
    process.env.KB_DIR = previousHome
  }
})

test('a server that ignores the credentials is reported as anonymous, not as zero spaces', async () => {
  // Confluence Server 8.5 ignores "Authorization: Bearer" and answers 200 with an
  // empty space list; that must surface as a stated authentication failure.
  const ignoring = await startMock(['--ignore-authorization'])
  const plugin = await boot()
  try {
    await plugin.call('/token', { method: 'POST', body: { token: 'ignored-token' } })
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', auth: 'bearer', baseUrl: ignoring.url, spacesAll: true },
    })

    const tested = await plugin.call('/test', {
      method: 'POST', body: { source: 'api', auth: 'bearer', baseUrl: ignoring.url, token: 'ignored-token' },
    })
    assert.notEqual(tested.status, 200)
    assert.equal(tested.data.error, 'error.authRejected')

    const imported = await plugin.call('/import', { method: 'POST', body: { full: true } })
    assert.equal(imported.status, 400)
    assert.equal(imported.data.error, 'error.authRejected')
    const job = await plugin.call('/job')
    assert.notEqual(job.data.state, 'running', 'a refused import must not start')
  } finally {
    await plugin.close()
    ignoring.stop()
  }
})

test('the API source lists spaces and the file source is validated', async () => {
  const plugin = await boot()
  try {
    await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', baseUrl: mockUrl, spacesAll: true, incrementalDays: 7, fullDays: 30 },
    })

    const checked = await plugin.call('/test', { method: 'POST', body: { source: 'api', baseUrl: mockUrl } })
    assert.equal(checked.status, 200)
    assert.deepEqual(checked.data.spaces.map(space => space.key).sort(), ['DBA', 'OPS'])

    const spaces = await plugin.call('/spaces')
    assert.equal(spaces.status, 200)
    assert.equal(spaces.data.spaces.length, 2)

    const file = await plugin.call('/test', { method: 'POST', body: { source: 'file', filePath: fixture } })
    assert.equal(file.status, 200)
    assert.equal(file.data.pages, 3)
    assert.ok(file.data.bytes > 0)

    const bogus = await plugin.call('/test', {
      method: 'POST', body: { source: 'file', filePath: join(work, 'absent.zip') },
    })
    assert.equal(bogus.status, 400)
    assert.equal(bogus.data.error, 'error.fileMissing')
  } finally {
    await plugin.close()
  }
})

test('a file import reports progress, stats, and the Automation task record', async () => {
  const plugin = await boot({ withSchedule: true })
  try {
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'file', filePath: fixture, spacesAll: true, locale: 'en' },
    })
    const started = await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
    assert.equal(started.status, 200)
    assert.equal(started.data.job.state, 'running')

    const job = await waitForJob(plugin, value => value.state !== 'running' && value.task && value.task.state !== 'pending')
    assert.equal(job.state, 'done', JSON.stringify(job.error))
    assert.equal(job.stats.added, 3)
    assert.equal(job.progress.total, 3)
    assert.equal(job.progress.done, 3)
    assert.ok(job.durationMs >= 0)
    assert.equal(job.task.state, 'created')

    const create = plugin.calls.find(call => call.op === 'create')
    assert.ok(create, 'the report must create an Automation task')
    assert.match(create.input.title, /import report/)
    assert.match(create.input.prompt, /Added: 3/)
    assert.match(create.input.prompt, /Source: Export file/)
    assert.match(create.input.prompt, /Mode: full/)
    // The Host validates the local time shape, so pin it: an HH:mm value is rejected
    // with "Local at requires date YYYY-MM-DD and time HH:mm:ss".
    assert.equal(create.input.timing.kind, 'at')
    assert.equal(create.input.timing.at.date, '2099-12-31')
    assert.match(create.input.timing.at.time, /^\d{2}:\d{2}:\d{2}$/)
    assert.equal(typeof create.input.timing.at.time_zone, 'string')
    const pause = plugin.calls.find(call => call.op === 'edit')
    assert.equal(pause.input.patch.active, false, 'the record must never fire')

    const state = await plugin.call('/state')
    assert.equal(state.data.taskId, 'task-1')
    assert.equal(state.data.lastRun.state, 'done')
    assert.equal(state.data.lastRun.stats.added, 3)
    assert.ok(state.data.articleCount > 0)
    assert.ok(existsSync(join(process.env.KB_DIR, 'default', 'kb.sqlite')))
  } finally {
    await plugin.close()
  }
})

test('without a schedule service the report is reported as missing', async () => {
  const plugin = await boot()
  try {
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'file', filePath: fixture, spacesAll: true, locale: 'en' },
    })
    await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
    const job = await waitForJob(plugin, value => value.state !== 'running' && value.task && value.task.state !== 'pending')
    assert.equal(job.state, 'done')
    assert.equal(job.task.state, 'unavailable')
    assert.equal(job.task.code, 'task.unavailable')
  } finally {
    await plugin.close()
  }
})

test('an API import reports progress per space', async () => {
  const plugin = await boot()
  try {
    await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', baseUrl: mockUrl, spacesAll: true, locale: 'ru' },
    })
    const started = await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'ru' } })
    assert.equal(started.status, 200, started.text)
    const job = await waitForJob(plugin,
      value => value.state !== 'running' && value.task && value.task.state !== 'pending')
    assert.equal(job.state, 'done', `${JSON.stringify(job.error)} :: ${job.lines.join(' | ')}`)
    assert.equal(job.progress.total, 4, 'DBA has three pages and OPS one')
    assert.equal(job.progress.done, 4)
    assert.match(job.progress.space, /^(DBA|OPS)$/)
    assert.equal(job.stats.added, 3, 'the empty page is skipped by the engine')
  } finally {
    await plugin.close()
  }
})

test('an import can be stopped, and a second one cannot start', async () => {
  const plugin = await boot()
  try {
    await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
    await plugin.call('/config', {
      method: 'POST',
      body: { source: 'api', baseUrl: mockUrl, spacesAll: true, locale: 'en' },
    })
    await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
    const second = await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
    assert.equal(second.status, 400)
    assert.equal(second.data.error, 'import.busy')

    const stopped = await plugin.call('/cancel', { method: 'POST', body: {} })
    assert.equal(stopped.status, 200)
    const job = await waitForJob(plugin, value => value.state !== 'running' && value.task && value.task.state !== 'pending')
    assert.equal(job.state, 'cancelled')
    assert.equal(job.error.code, 'error.cancelled')
  } finally {
    await plugin.close()
  }
})

test('the page can read the dictionaries and nothing outside them', async () => {
  const plugin = await boot()
  try {
    const english = await plugin.call('/locale/en.json')
    assert.equal(english.status, 200)
    const dictionary = JSON.parse(english.text)
    assert.equal(typeof dictionary['nav.label'], 'string')
    assert.equal(typeof dictionary['section.title'], 'string')
    assert.equal(typeof dictionary.meta.title, 'string')

    const russian = await plugin.call('/locale/ru.json')
    assert.equal(russian.status, 200)
    const ru = JSON.parse(russian.text)
    const missing = Object.keys(dictionary).filter(key => key !== 'meta' && typeof ru[key] !== 'string')
    assert.deepEqual(missing, [], 'both languages must carry the same keys')
    assert.equal(ru.meta.detail, 'docs/DETAIL.ru.md')

    const traveller = await plugin.call('/locale/../../package.json')
    assert.equal(traveller.status, 404)
  } finally {
    await plugin.close()
  }
})

test('the saved token survives a reload and can be deleted', async () => {
  const records = new Map()
  const plugin = await boot({ records })
  try {
    await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
  } finally {
    await plugin.close()
  }
  const again = await boot({ records })
  try {
    const state = await again.call('/state')
    assert.equal(state.data.tokenConfigured, true)
    const cleared = await again.call('/token', { method: 'POST', body: { token: '' } })
    assert.equal(cleared.data.tokenConfigured, false)
    const after = await again.call('/state')
    assert.equal(after.data.tokenConfigured, false)
  } finally {
    await again.close()
  }
})

test('a second source gets its own base and never touches the first', async () => {
  await withHome('multi', async () => {
    const plugin = await boot()
    try {
      // The default source imports the fixture into its own base.
      await plugin.call('/config', {
        method: 'POST',
        body: { source: 'file', filePath: fixture, spacesAll: true, name: 'First' },
      })
      await plugin.call('/import', { method: 'POST', body: { full: true, locale: 'en' } })
      const firstJob = await waitForJob(plugin,
        value => value.state !== 'running' && value.task && value.task.state !== 'pending')
      assert.equal(firstJob.state, 'done', firstJob.lines.join(' | '))
      const firstManifest = join(process.env.KB_DIR, 'default', 'MANIFEST.jsonl')
      const firstBytes = readFileSync(firstManifest)
      assert.equal(firstBytes.toString().trim().split('\n').length, 3)

      // A second source points at the same archive: its own base, its own pages.
      const created = await plugin.call('/sources', { method: 'POST', body: { name: 'Second' } })
      assert.equal(created.status, 200)
      const secondId = created.data.id
      assert.equal(secondId, 'second')
      const saved = await plugin.call(`/sources/${secondId}`, {
        method: 'POST',
        body: {
          name: 'Second', source: 'file', filePath: fixture, spacesAll: true,
          incrementalDays: 7, fullDays: 30, locale: 'en',
        },
      })
      assert.equal(saved.status, 200, saved.text)
      const secondRoot = saved.data.source.root
      assert.notEqual(secondRoot, join(process.env.KB_DIR, 'default'), 'each source owns a separate base')
      assert.equal(saved.data.source.isDefault, false)

      const started = await plugin.call(`/sources/${secondId}/import`, {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const secondJob = await waitForJob(plugin,
        value => value.state !== 'running' && value.task && value.task.state !== 'pending',
        { path: `/sources/${secondId}/job` })
      assert.equal(secondJob.state, 'done', secondJob.lines.join(' | '))
      assert.equal(secondJob.stats.added, 3)
      assert.ok(existsSync(join(secondRoot, 'kb.sqlite')))
      assert.ok(existsSync(join(secondRoot, 'MANIFEST.jsonl')))

      // The first base is byte-identical: another source's import never touches it.
      assert.deepEqual(readFileSync(firstManifest), firstBytes,
        'an import of another source must not rewrite this base')

      const list = await plugin.call('/sources')
      assert.equal(list.data.sources.length, 2)
      assert.deepEqual(list.data.sources.map(row => row.name).sort(), ['First', 'Second'])
      assert.equal(list.data.sources.find(row => row.id === secondId).articleCount, 3)
      assert.equal(list.data.sources.find(row => row.isDefault).name, 'First')
    } finally {
      await plugin.close()
    }
  })
})

test('the default source and per-workspace sets are stored', async () => {
  const workspaces = [
    { id: 'ws-docs', title: 'Documentation', defaultEnvironmentId: 'env-docs' },
    { id: 'ws-ops', title: 'Operations', defaultEnvironmentId: 'env-ops' },
  ]
  const directories = { 'env-docs': 'C:\\work\\docs', 'env-ops': 'C:\\work\\ops' }
  await withHome('workspaces', async () => {
    const plugin = await boot({
      workspaces: {
        list: () => workspaces,
        environments: { mainDirectory: id => directories[id] || '' },
        resolveByPath: async path => workspaces.find(row => directories[row.defaultEnvironmentId] === path),
      },
    })
    try {
      const created = await plugin.call('/sources', { method: 'POST', body: { name: 'Second' } })
      const secondId = created.data.id
      const first = (await plugin.call('/sources')).data.sources.find(row => row.isDefault)

      const made = await plugin.call('/default', { method: 'POST', body: { id: secondId } })
      assert.equal(made.status, 200)
      assert.equal(made.data.defaultId, secondId)

      const bound = await plugin.call('/workspaces', {
        method: 'POST',
        body: { workspaceId: 'ws-docs', sources: [first.id, secondId] },
      })
      assert.equal(bound.status, 200, bound.text)
      await plugin.call('/workspaces', {
        method: 'POST',
        body: { workspaceId: 'ws-ops', sources: [secondId] },
      })
      const listed = await plugin.call('/sources')
      const docs = listed.data.workspaces.find(row => row.id === 'ws-docs')
      const ops = listed.data.workspaces.find(row => row.id === 'ws-ops')
      assert.deepEqual(docs.sources, [first.id, secondId])
      assert.deepEqual(ops.sources, [secondId])
      assert.equal(listed.data.defaultId, secondId)

      // Clearing a set leaves the workspace on the default source.
      await plugin.call('/workspaces', { method: 'POST', body: { workspaceId: 'ws-ops', sources: [] } })
      const cleared = await plugin.call('/sources')
      assert.deepEqual(cleared.data.workspaces.find(row => row.id === 'ws-ops').sources, [])
    } finally {
      await plugin.close()
    }
  })
})

test('the last source can be deleted, and deletion removes its base', async () => {
  await withHome('deletion', async () => {
    const plugin = await boot()
    try {
      const listed = await plugin.call('/sources')
      const only = listed.data.sources[0]
      // A file in the base proves deletion removes the files, not just the row.
      mkdirSync(join(only.root, 'dba'), { recursive: true })
      writeFileSync(join(only.root, 'dba', 'kept--1.md'), '# stale article\n', 'utf8')

      const created = await plugin.call('/sources', { method: 'POST', body: { name: 'Spare' } })
      const spareId = created.data.id
      const removed = await plugin.call(`/sources/${spareId}/delete`, { method: 'POST', body: {} })
      assert.equal(removed.status, 200)
      const after = await plugin.call('/sources')
      assert.deepEqual(after.data.sources.map(row => row.id), [only.id])
      const missing = await plugin.call(`/sources/${spareId}/state`)
      assert.equal(missing.status, 404)
      assert.equal(missing.data.error, 'error.sourceMissing')

      // The only source goes too, and takes its base with it.
      const last = await plugin.call(`/sources/${only.id}/delete`, { method: 'POST', body: {} })
      assert.equal(last.status, 200)
      assert.equal(existsSync(join(only.root, 'dba', 'kept--1.md')), false)
      const empty = await plugin.call('/sources')
      assert.deepEqual(empty.data.sources, [])
      assert.equal(empty.data.defaultId, '')
      // An empty registry stays empty: it is a real state, not a missing file.
      const again = await plugin.call('/sources')
      assert.deepEqual(again.data.sources, [])
      const legacy = await plugin.call('/state')
      assert.equal(legacy.status, 409)
      assert.equal(legacy.data.error, 'error.noSources')
    } finally {
      await plugin.close()
    }
  })
})

test('deleting the base files keeps the source and unlocks the base URL', async () => {
  await withHome('clear', async () => {
    const plugin = await boot()
    try {
      const created = await plugin.call('/sources', {
        method: 'POST',
        body: { name: 'Clear me', source: 'api', baseUrl: 'http://kb.example.local' },
      })
      const id = created.data.id
      const root = created.data.source.root
      mkdirSync(join(root, 'dba'), { recursive: true })
      writeFileSync(join(root, 'dba', 'gone--7.md'), '# article\n', 'utf8')
      const saved = await plugin.call(`/sources/${id}/token`, { method: 'POST', body: { token: TOKEN } })
      assert.equal(saved.status, 200)

      const cleared = await plugin.call(`/sources/${id}/clear`, { method: 'POST', body: {} })
      assert.equal(cleared.status, 200)
      assert.equal(cleared.data.source.articleCount, 0)
      assert.equal(existsSync(join(root, 'dba', 'gone--7.md')), false)
      // The connection settings and the credentials survive; the data does not.
      assert.equal(cleared.data.source.baseUrl, 'http://kb.example.local')
      assert.equal(cleared.data.source.tokenConfigured, true)
      // The URL was never locked by a successful import, so it stays editable.
      assert.equal(cleared.data.source.urlLocked, false)
      const renamed = await plugin.call(`/sources/${id}`, {
        method: 'POST',
        body: { baseUrl: 'http://kb2.example.local' },
      })
      assert.equal(renamed.status, 200)
      assert.equal(renamed.data.source.baseUrl, 'http://kb2.example.local')
    } finally {
      await plugin.close()
    }
  })
})

test('the export dialog refuses a bad name, a missing folder and an existing file', async () => {
  await withHome('export-validation', async () => {
    const plugin = await boot()
    try {
      const created = await plugin.call('/sources', {
        method: 'POST',
        body: { name: 'Export me', source: 'api', baseUrl: 'http://kb.example.local' },
      })
      const id = created.data.id
      mkdirSync(join(created.data.source.root, 'dba'), { recursive: true })
      writeFileSync(join(created.data.source.root, 'dba', 'one--1.md'), '# one\n', 'utf8')

      const noName = await plugin.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: work, fileName: '' },
      })
      assert.equal(noName.status, 400)
      assert.equal(noName.data.error, 'error.exportName')

      const badName = await plugin.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: work, fileName: 'a/b.zip' },
      })
      assert.equal(badName.data.error, 'error.exportName')

      const noDir = await plugin.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: join(work, 'does-not-exist'), fileName: 'x.zip' },
      })
      assert.equal(noDir.data.error, 'error.exportDirectory')

      writeFileSync(join(work, 'exists.zip'), 'x', 'utf8')
      const clash = await plugin.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: work, fileName: 'exists.zip' },
      })
      assert.equal(clash.data.error, 'error.exportExists')

      // Revealing is only ever the finished export's own path, never a client path.
      // Checked while the source has no finished export, before the overwrite run.
      const noExport = await plugin.call(`/sources/${id}/export/reveal`, { method: 'POST', body: {} })
      assert.equal(noExport.status, 400)
      assert.equal(noExport.data.error, 'error.revealMissing')

      // The page asks; answering "Replace" allows the overwrite.
      const replaced = await plugin.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: work, fileName: 'exists.zip', overwrite: true },
      })
      assert.equal(replaced.status, 200, replaced.text)
      const replacedJob = await waitForJob(plugin,
        job => job.state === 'done' || job.state === 'error',
        { path: `/sources/${id}/export/job`, timeoutMs: 60_000 })
      assert.equal(replacedJob.state, 'done', JSON.stringify(replacedJob.error))
      assert.ok(readFileSync(join(work, 'exists.zip')).length > 10, 'a real archive replaced the file')
      const replacedCheck = execFileSync(PYTHON,
        [ENGINE, 'unpack', '--archive', join(work, 'exists.zip'), '--check', '--json'],
        { encoding: 'utf8' }).trim().split('\n').pop()
      assert.equal(JSON.parse(replacedCheck).ok, true)

      // Without the Host picker the page still works: it falls back to the field.
      const noPicker = await plugin.call('/pick-folder', { method: 'POST', body: {} })
      assert.equal(noPicker.status, 400)
      assert.equal(noPicker.data.error, 'error.noPicker')
    } finally {
      await plugin.close()
    }
  })
})

test('a base exported here imports elsewhere and stays bound to its URL', async () => {
  await withHome('archive-one', async () => {
    const source = await boot()
    const exportPath = join(work, 'archive-one.zip')
    try {
      const created = await source.call('/sources', {
        method: 'POST',
        body: { name: 'Archive me', source: 'api', baseUrl: mockUrl, spacesAll: true },
      })
      const id = created.data.id
      await source.call(`/sources/${id}/token`, { method: 'POST', body: { token: TOKEN } })
      const started = await source.call(`/sources/${id}/import`, { method: 'POST', body: { full: true } })
      assert.equal(started.status, 200)
      const done = await waitForJob(source, job => job.state === 'done', {
        path: `/sources/${id}/job`, timeoutMs: 60_000,
      })
      assert.ok(done.stats, 'the import must produce stats')

      const plan = await source.call(`/sources/${id}/export`)
      assert.equal(plan.status, 200, plan.text)
      assert.equal(plan.data.ok, true)
      assert.match(plan.data.fileName, /\.zip$/)
      assert.equal(typeof plan.data.directory, 'string')

      const startedExport = await source.call(`/sources/${id}/export`, {
        method: 'POST', body: { directory: work, fileName: 'archive-one.zip' },
      })
      assert.equal(startedExport.status, 200, startedExport.text)
      assert.equal(startedExport.data.job.state, 'running')
      const packed = await waitForJob(source,
        job => job.state === 'done' || job.state === 'error',
        { path: `/sources/${id}/export/job`, timeoutMs: 60_000 })
      assert.equal(packed.state, 'done', JSON.stringify(packed.error))
      assert.equal(packed.path, exportPath)
      assert.equal(existsSync(exportPath), true)
      assert.equal(packed.articles > 0, true)

      // The archive names its origin but carries no secret.
      const checked = execFileSync(PYTHON, [ENGINE, 'unpack', '--archive', exportPath, '--check', '--json'],
        { encoding: 'utf8' }).trim().split('\n').pop()
      const meta = JSON.parse(checked)
      assert.equal(meta.ok, true)
      assert.equal(meta.source.baseUrl, mockUrl)
      assert.equal(meta.articles > 0, true)
      for (const secret of [TOKEN, 'password', 'token']) {
        assert.equal(JSON.stringify(meta.source).includes(secret), false, `metadata leaked ${secret}`)
      }
    } finally {
      await source.close()
    }

    // A fresh home, as if on another machine.
    const previous = process.env.KB_DIR
    process.env.KB_DIR = join(work, 'archive-two')
    mkdirSync(process.env.KB_DIR, { recursive: true })
    const target = await boot()
    try {
      const imported = await target.call('/import-base', {
        method: 'POST', body: { filePath: exportPath },
      })
      assert.equal(imported.status, 200, imported.text)
      const fresh = imported.data
      assert.equal(fresh.source.baseUrl, mockUrl)
      assert.equal(fresh.source.imported, true)
      assert.equal(fresh.source.urlLocked, true)
      assert.equal(fresh.articles > 0, true)
      assert.equal(existsSync(fresh.source.root), true)

      // The URL is frozen: another server needs a new source.
      const repointed = await target.call(`/sources/${fresh.id}`, {
        method: 'POST', body: { baseUrl: 'http://other.example.local' },
      })
      assert.equal(repointed.status, 400)
      assert.equal(repointed.data.error, 'error.baseUrlLocked')
      const same = await target.call(`/sources/${fresh.id}`, {
        method: 'POST', body: { baseUrl: mockUrl, name: 'Renamed' },
      })
      assert.equal(same.status, 200)
      assert.equal(same.data.source.name, 'Renamed')

      // Updating is still possible: different credentials, same server.
      await target.call(`/sources/${fresh.id}/token`, { method: 'POST', body: { token: TOKEN } })
      const started = await target.call(`/sources/${fresh.id}/import`, {
        method: 'POST', body: { full: true },
      })
      assert.equal(started.status, 200, started.text)
      const done = await waitForJob(target, job => job.state === 'done', {
        path: `/sources/${fresh.id}/job`, timeoutMs: 60_000,
      })
      assert.ok(done.stats, 'the imported base must still update from Confluence')
    } finally {
      await target.close()
      process.env.KB_DIR = previous
    }
  })
})

test('every locale key the page asks for exists in both dictionaries', () => {
  const english = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'en.json'), 'utf8'))
  const russian = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'ru.json'), 'utf8'))
  const source = readFileSync(join(PLUGIN, 'client.js'), 'utf8')
  const staticKeys = new Set()
  // t('literal') is the only way the page names copy; template/free-form calls are dynamic.
  for (const match of source.matchAll(/\bt\('([a-zA-Z][\w.]*)'/g)) staticKeys.add(match[1])
  // Families the page builds at render time.
  for (const key of [
    'source.api', 'source.file', 'mode.incremental', 'mode.full',
    'state.idle', 'state.running', 'state.done', 'state.error', 'state.cancelled',
    'error.connection.denied', 'error.connection.http', 'error.internal', 'error.noSpaces',
    'error.url.empty', 'error.tokenMissing', 'error.filePathMissing',
    'task.failed', 'task.rejected', 'task.pauseRejected', 'task.unavailable',
  ]) staticKeys.add(key)
  const missing = [...staticKeys].filter(key =>
    typeof english[key] !== 'string' || typeof russian[key] !== 'string')
  assert.deepEqual(missing, [], `missing locale keys: ${missing.join(', ')}`)
  assert.ok(staticKeys.size > 40, `expected the page to name many keys, found ${staticKeys.size}`)
})

test('every locale key the Host emits exists in both dictionaries', () => {
  const english = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'en.json'), 'utf8'))
  const russian = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'ru.json'), 'utf8'))
  // The Host formats its own copy (the Automation task title and report) and
  // returns error codes instead of prose; every one of those names a key here.
  const hostKeys = [
    'error.crossOrigin', 'error.internal', 'error.notFound', 'error.credentials',
    'error.tokenMissing', 'error.noSpaces', 'error.noScope', 'error.kindLocked',
    'error.filePathMissing', 'error.fileMissing',
    'error.fileEmpty', 'error.fileNotZip', 'error.fileNoPages', 'error.fileUnreadable',
    'error.url.empty', 'error.url.invalid', 'error.url.scheme', 'error.connection',
    'error.connection.denied', 'error.connection.http', 'error.exit', 'error.spawn',
    'error.cancelled', 'error.stateWrite', 'import.busy', 'import.notRunning',
    'error.authRejected',
    'task.title', 'task.unavailable', 'task.rejected', 'task.failed', 'task.pauseRejected',
    'task.card.heading', 'task.card.source', 'task.card.type', 'task.card.target', 'task.card.mode',
    'task.card.started', 'task.card.duration', 'task.card.added', 'task.card.changed',
    'task.card.deprecated', 'task.card.revived', 'task.card.skipped', 'task.card.result',
    'task.card.error',
    'task.card.purpose',
    'task.result.success', 'task.result.failed', 'task.result.cancelled',
    'tool.search.title', 'tool.read.title', 'tool.review.title', 'tool.status.title',
    'duration.seconds', 'duration.minutes', 'source.api', 'source.file',
    'type.confluence', 'type.jira',
    'mode.incremental', 'mode.full',
  ]
  const missing = hostKeys.filter(key => typeof english[key] !== 'string' || typeof russian[key] !== 'string')
  assert.deepEqual(missing, [], `locale files are missing: ${missing.join(', ')}`)

  const englishKeys = Object.keys(english).filter(key => key !== 'meta').sort()
  const russianKeys = Object.keys(russian).filter(key => key !== 'meta').sort()
  assert.deepEqual(russianKeys, englishKeys, 'both locales must carry the same keys')
})

test('a tool card speaks the language of the source it targets', () => {
  const registry = {
    defaultId: 'primary',
    sources: [
      { id: 'primary', locale: 'ru' },
      { id: 'secondary', locale: 'en' },
      { id: 'plain', locale: '' },
    ],
  }
  assert.equal(cardLocale({}, registry), 'ru')
  assert.equal(cardLocale({ source: 'secondary' }, registry), 'en')
  // An unknown id falls back to the default source, and an unknown language to English.
  assert.equal(cardLocale({ source: 'gone' }, registry), 'ru')
  assert.equal(cardLocale({}, { defaultId: 'plain', sources: registry.sources }), 'en')
})

test('a Jira source checks the connection and imports issues into its own base', async () => {
  await withHome('jira', async () => {
    const plugin = await boot({ withSchedule: true })
    try {
      const checked = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: { type: 'jira', source: 'api', baseUrl: jiraUrl, token: TOKEN },
      })
      assert.equal(checked.status, 200, checked.text)
      assert.equal(checked.data.type, 'jira')
      assert.deepEqual(checked.data.spaces.map(space => space.key).sort(), ['DBA', 'OPS'])
      assert.equal(checked.data.identity.username, 'API token user')

      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      const saved = await plugin.call('/sources/default', {
        method: 'POST',
        body: { name: 'Ops issues', type: 'jira', source: 'api', baseUrl: jiraUrl, spaces: ['OPS'], spacesAll: false },
      })
      assert.equal(saved.status, 200, saved.text)
      assert.equal(saved.data.source.type, 'jira')
      assert.equal(saved.data.source.source, 'api')
      assert.equal(saved.data.source.kindLocked, false)

      const started = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const job = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.type, 'jira')
      assert.equal(job.stats.added, 3, JSON.stringify(job.stats))
      assert.equal(job.stats.deprecated, 0)

      const state = await plugin.call('/sources/default/state')
      assert.equal(state.data.articleCount, 3)
      assert.equal(state.data.kindLocked, true, 'a base with articles freezes its kind')

      const base = join(process.env.KB_DIR, 'default')
      const manifest = readFileSync(join(base, 'MANIFEST.jsonl'), 'utf8')
        .split('\n').filter(Boolean).map(line => JSON.parse(line))
      const row = manifest.find(entry => entry.id === 'OPS-101')
      assert.ok(row, 'the issue key is the article id')
      assert.equal(row.space, 'Operations')
      assert.equal(row.source_url, `${jiraUrl}/browse/OPS-101`)
      const text = readFileSync(join(base, row.path), 'utf8')
      assert.match(text, /## Description/)
      assert.match(text, /followers follow/, 'comments are part of the article')
      assert.ok(existsSync(join(base, 'attachments', 'OPS-101', 'topology.png')))
      assert.equal(existsSync(join(base, 'raw')), false, 'a Jira pull leaves no export cache')

      // The report is a record of the run, and it names the kind of source.
      const created = plugin.calls.filter(call => call.op === 'create')
      assert.equal(created.length, 1, 'one Automation task per source')
      assert.match(created[0].input.title, /Ops issues/)
      assert.match(created[0].input.prompt, /Source kind: Jira/)
    } finally {
      await plugin.close()
    }
  })
})

test('a Jira source imports by JQL alone and survives an incremental pass', async () => {
  await withHome('jira-jql', async () => {
    const plugin = await boot()
    try {
      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      const saved = await plugin.call('/sources/default', {
        method: 'POST',
        body: {
          name: 'Open issues', type: 'jira', source: 'api', baseUrl: jiraUrl,
          spaces: [], spacesAll: false, jql: 'status = "Open"',
        },
      })
      assert.equal(saved.status, 200, saved.text)
      assert.equal(saved.data.source.jql, 'status = "Open"')

      await plugin.call('/sources/default/import', { method: 'POST', body: { full: true, locale: 'en' } })
      const job = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.stats.added, 1, 'the query selects one issue')

      // An incremental pass reads part of the source: nothing may be tombstoned.
      await plugin.call('/sources/default/import', { method: 'POST', body: { full: false, locale: 'en' } })
      const again = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(again.state, 'done', JSON.stringify(again.error))
      assert.equal(again.stats.deprecated, 0)
      const state = await plugin.call('/sources/default/state')
      assert.equal(state.data.articleCount, 1)
    } finally {
      await plugin.close()
    }
  })
})

test('a Jira import without projects or a JQL is refused, and the kind stays locked', async () => {
  await withHome('jira-guard', async () => {
    const plugin = await boot()
    try {
      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      await plugin.call('/sources/default', {
        method: 'POST',
        body: { name: 'Scopeless', type: 'jira', source: 'api', baseUrl: jiraUrl, spaces: [], spacesAll: false, jql: '' },
      })
      const refused = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(refused.status, 400)
      assert.equal(refused.data.error, 'error.noScope')

      const wrongToken = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: { type: 'jira', source: 'api', baseUrl: jiraUrl, token: 'not-the-token' },
      })
      assert.equal(wrongToken.status, 400)
      assert.equal(wrongToken.data.error, 'error.authRejected')

      // Import with a scope, then try to turn the base into a Confluence one.
      await plugin.call('/sources/default', {
        method: 'POST',
        body: { spaces: ['OPS'], spacesAll: false },
      })
      await plugin.call('/sources/default/import', { method: 'POST', body: { full: true, locale: 'en' } })
      const job = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(job.state, 'done', JSON.stringify(job.error))

      const retyped = await plugin.call('/sources/default', { method: 'POST', body: { type: 'confluence' } })
      assert.equal(retyped.status, 400)
      assert.equal(retyped.data.error, 'error.kindLocked')

      // Clearing the base frees the kind, exactly as it frees the base URL.
      const cleared = await plugin.call('/sources/default/clear', { method: 'POST', body: {} })
      assert.equal(cleared.status, 200, cleared.text)
      const now = await plugin.call('/sources/default', { method: 'POST', body: { type: 'confluence' } })
      assert.equal(now.status, 200, now.text)
      assert.equal(now.data.source.type, 'confluence')
    } finally {
      await plugin.close()
    }
  })
})

test('a Rocket.Chat source imports threads and channel-days into its own base', async () => {
  await withHome('rocketchat', async () => {
    const plugin = await boot({ withSchedule: true })
    try {
      // The token is a secret and travels in its own field; the user id is public
      // registry data, so the page sends it with the form.
      const checked = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: { type: 'rocketchat', source: 'api', baseUrl: chatUrl, userId: 'u_alice', token: TOKEN },
      })
      assert.equal(checked.status, 200, checked.text)
      assert.equal(checked.data.type, 'rocketchat')
      assert.deepEqual(checked.data.spaces.map(row => row.key).sort(),
        ['ROOMdba0000000002', 'ROOMempty000000003', 'ROOMops0000000001'])
      assert.deepEqual(checked.data.spaces.map(row => row.name).sort(),
        ['#archive', '#dba-team', '#ops'])
      assert.equal(checked.data.identity.username, 'alice')

      // The token belongs to one account: a mismatched id is a refusal, not an
      // empty channel list.
      const wrongUser = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: { type: 'rocketchat', source: 'api', baseUrl: chatUrl, userId: 'u_bob', token: TOKEN },
      })
      assert.equal(wrongUser.status, 400)
      assert.equal(wrongUser.data.error, 'error.authRejected')

      // The token and the user id are one credential: a token alone cannot be
      // tested, and saying so is better than a mysterious 401.
      const tokenOnly = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: { type: 'rocketchat', source: 'api', baseUrl: chatUrl, token: TOKEN },
      })
      assert.equal(tokenOnly.status, 400)
      assert.equal(tokenOnly.data.error, 'error.rcMissing')

      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      const saved = await plugin.call('/sources/default', {
        method: 'POST',
        body: {
          name: 'Team chat', type: 'rocketchat', source: 'api', auth: 'basic',
          baseUrl: chatUrl, userId: 'u_alice',
          spaces: ['ROOMops0000000001', 'ROOMdba0000000002'], spacesAll: false,
        },
      })
      assert.equal(saved.status, 200, saved.text)
      assert.equal(saved.data.source.type, 'rocketchat')
      assert.equal(saved.data.source.source, 'api')
      assert.equal(saved.data.source.auth, 'bearer', 'Rocket.Chat has one auth mode')
      assert.equal(saved.data.source.userId, 'u_alice')
      assert.deepEqual([...saved.data.source.spaces].sort(), ['ROOMdba0000000002', 'ROOMops0000000001'])

      const containers = await plugin.call('/sources/default/spaces')
      assert.equal(containers.status, 200, containers.text)
      assert.equal(containers.data.spaces.length, 3)

      const started = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const job = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.type, 'rocketchat')
      assert.equal(job.stats.added, 7, JSON.stringify(job.stats))

      const state = await plugin.call('/sources/default/state')
      assert.equal(state.data.articleCount, 7)
      assert.equal(state.data.kindLocked, true, 'a base with articles freezes its kind')

      const base = join(process.env.KB_DIR, 'default')
      const manifest = readFileSync(join(base, 'MANIFEST.jsonl'), 'utf8')
        .split('\n').filter(Boolean).map(line => JSON.parse(line))
      const thread = manifest.find(entry => entry.id === 'mOpsThread1')
      assert.ok(thread, 'a thread is keyed by its opening message')
      assert.equal(thread.space, '#ops')
      assert.equal(thread.source_url, `${chatUrl}/channel/ops?msg=mOpsThread1`)
      assert.match(readFileSync(join(base, thread.path), 'utf8'), /На pg02 тоже\?/,
        'a reply hidden from the channel history comes from the thread endpoint')
      const day = manifest.find(entry => entry.id === 'ROOMops0000000001-2026-11-21')
      assert.ok(day, 'a channel-day is an article')
      assert.match(readFileSync(join(base, day.path), 'utf8'),
        /file-upload\/fileOps1\/schema\.png/, 'an upload stays a link to the server')
      assert.equal(existsSync(join(base, 'raw')), false, 'a chat pull leaves no export cache')

      // An incremental pass reads part of the source: nothing may be tombstoned.
      await plugin.call('/sources/default/import', { method: 'POST', body: { full: false, locale: 'en' } })
      const again = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(again.state, 'done', JSON.stringify(again.error))
      assert.equal(again.stats.deprecated, 0)

      const created = plugin.calls.filter(call => call.op === 'create')
      assert.ok(created.length >= 1, 'one Automation task per source')
      assert.match(created[created.length - 1].input.prompt, /Source kind: Rocket\.Chat/)

      // The kind is frozen by the data, exactly like a Confluence base URL.
      const retyped = await plugin.call('/sources/default', { method: 'POST', body: { type: 'confluence' } })
      assert.equal(retyped.status, 400)
      assert.equal(retyped.data.error, 'error.kindLocked')

      // A chat import with no channels chosen is refused before the engine runs.
      await plugin.call('/sources/default', { method: 'POST', body: { spaces: [], spacesAll: false } })
      const refused = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(refused.status, 400)
      assert.equal(refused.data.error, 'error.rcNoChannels')
    } finally {
      await plugin.close()
    }
  })
})

test('a chat server with a self-signed certificate needs the TLS switch', async t => {
  // `before` starts the TLS mock, so the decision is made here, not at load time.
  if (!chatTlsUrl) {
    t.skip('openssl is not available, so no test certificate can be made')
    return
  }
  await withHome('rocketchat-tls', async () => {
    const plugin = await boot()
    try {
      // Without the switch the check fails on the certificate, and says so.
      const refused = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: {
          type: 'rocketchat', source: 'api', baseUrl: chatTlsUrl,
          userId: 'u_alice', token: TOKEN,
        },
      })
      assert.equal(refused.status, 400)
      assert.equal(refused.data.error, 'error.connection.http')

      const accepted = await plugin.call('/sources/default/test', {
        method: 'POST',
        body: {
          type: 'rocketchat', source: 'api', baseUrl: chatTlsUrl,
          userId: 'u_alice', token: TOKEN, insecure: true,
        },
      })
      assert.equal(accepted.status, 200, accepted.text)
      assert.equal(accepted.data.spaces.length, 3)

      // The switch is saved with the source, so the import follows the same policy.
      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      const saved = await plugin.call('/sources/default', {
        method: 'POST',
        body: {
          name: 'TLS chat', type: 'rocketchat', source: 'api', baseUrl: chatTlsUrl,
          userId: 'u_alice', insecure: true,
          spaces: ['ROOMops0000000001'], spacesAll: false,
        },
      })
      assert.equal(saved.status, 200, saved.text)
      assert.equal(saved.data.source.insecure, true)

      const started = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const job = await waitForJob(plugin, current => current.state !== 'running')
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.stats.added, 5, JSON.stringify(job.stats))
    } finally {
      await plugin.close()
    }
  })
})

test('a Jira source and a Confluence source keep their own server and credentials', async () => {
  await withHome('two-kinds', async () => {
    const wikiServer = await startMock(['--token', 'wiki-token'])
    const issuesServer = await startJiraMock(['--token', 'issues-token'])
    const plugin = await boot()
    try {
      // Two sources, two servers, two credentials.
      await plugin.call('/sources', { method: 'POST', body: { id: 'wiki', name: 'Wiki' } })
      const wikiSaved = await plugin.call('/sources/wiki', {
        method: 'POST',
        body: {
          type: 'confluence', source: 'api', auth: 'bearer', baseUrl: wikiServer.url,
          spaces: ['DBA'], spacesAll: false,
        },
      })
      assert.equal(wikiSaved.status, 200, wikiSaved.text)
      await plugin.call('/sources/wiki/token', { method: 'POST', body: { token: 'wiki-token' } })

      await plugin.call('/sources', { method: 'POST', body: { id: 'issues', name: 'Issues' } })
      const issuesSaved = await plugin.call('/sources/issues', {
        method: 'POST',
        body: {
          type: 'jira', source: 'api', auth: 'bearer', baseUrl: issuesServer.url,
          spaces: ['OPS'], spacesAll: false,
        },
      })
      assert.equal(issuesSaved.status, 200, issuesSaved.text)
      await plugin.call('/sources/issues/token', { method: 'POST', body: { token: 'issues-token' } })

      // One credential record per source, and each holds its own token.
      assert.deepEqual([...plugin.records.keys()].sort(),
        ['knowledge-base-tools/issues', 'knowledge-base-tools/wiki'])
      assert.equal(plugin.records.get('knowledge-base-tools/wiki').payload.token, 'wiki-token')
      assert.equal(plugin.records.get('knowledge-base-tools/issues').payload.token, 'issues-token')

      // Each source reports its own kind, server and base directory.
      const wikiState = await plugin.call('/sources/wiki/state')
      const issuesState = await plugin.call('/sources/issues/state')
      assert.equal(wikiState.data.type, 'confluence')
      assert.equal(wikiState.data.baseUrl, wikiServer.url)
      assert.equal(issuesState.data.type, 'jira')
      assert.equal(issuesState.data.baseUrl, issuesServer.url)
      assert.notEqual(wikiState.data.root, issuesState.data.root)

      // The container list comes from the source's own API and its own token:
      // Confluence answers space types, Jira answers project types.
      const wikiSpaces = await plugin.call('/sources/wiki/spaces')
      const issuesSpaces = await plugin.call('/sources/issues/spaces')
      assert.equal(wikiSpaces.status, 200, wikiSpaces.text)
      assert.equal(issuesSpaces.status, 200, issuesSpaces.text)
      assert.deepEqual([...new Set(wikiSpaces.data.spaces.map(space => space.type))].sort(), ['global'])
      assert.deepEqual([...new Set(issuesSpaces.data.spaces.map(space => space.type))].sort(),
        ['service_desk', 'software'])

      // A token of one server is refused by the other, and the refusal names it.
      const crossed = await plugin.call('/sources/issues/test', {
        method: 'POST',
        body: { type: 'jira', source: 'api', baseUrl: issuesServer.url, token: 'wiki-token' },
      })
      assert.equal(crossed.status, 400)
      assert.equal(crossed.data.error, 'error.authRejected')

      // Both import, each into its own base, each with its own ids.
      await plugin.call('/sources/wiki/import', { method: 'POST', body: { full: true, locale: 'en' } })
      const wikiJob = await waitForJob(plugin, job => job.state !== 'running',
        { path: '/sources/wiki/job' })
      assert.equal(wikiJob.state, 'done', JSON.stringify(wikiJob.error))
      assert.equal(wikiJob.type, 'confluence')
      assert.equal(wikiJob.stats.added, 2)

      await plugin.call('/sources/issues/import', { method: 'POST', body: { full: true, locale: 'en' } })
      const issuesJob = await waitForJob(plugin, job => job.state !== 'running',
        { path: '/sources/issues/job' })
      assert.equal(issuesJob.state, 'done', JSON.stringify(issuesJob.error))
      assert.equal(issuesJob.type, 'jira')
      assert.equal(issuesJob.stats.added, 3)

      const ids = name => readFileSync(join(process.env.KB_DIR, name, 'MANIFEST.jsonl'), 'utf8')
        .split('\n').filter(Boolean).map(line => JSON.parse(line).id).sort()
      assert.deepEqual(ids('wiki'), ['1001', '1002'])
      assert.deepEqual(ids('issues'), ['OPS-101', 'OPS-102', 'OPS-103'])

      // Deleting one source leaves the other's base and credential intact.
      await plugin.call('/sources/wiki/delete', { method: 'POST' })
      assert.equal(existsSync(join(process.env.KB_DIR, 'wiki')), false)
      assert.ok(existsSync(join(process.env.KB_DIR, 'issues', 'kb.sqlite')))
      assert.deepEqual([...plugin.records.keys()], ['knowledge-base-tools/issues'])
      const survivor = await plugin.call('/sources/issues/state')
      assert.equal(survivor.data.articleCount, 3)
    } finally {
      await plugin.close()
      wikiServer.stop()
      issuesServer.stop()
    }
  })
})

test('the connection test falls back to saved credentials when the form fields are empty', async () => {
  await withHome('saved-credentials', async () => {
    const plugin = await boot()
    try {
      // The page sends its form state, and a stored secret is not in that state:
      // the field is an empty string, not a missing key.
      await plugin.call('/token', { method: 'POST', body: { token: TOKEN } })
      const bearer = await plugin.call('/test', {
        method: 'POST',
        body: { source: 'api', type: 'confluence', baseUrl: mockUrl, auth: 'bearer', token: '' },
      })
      assert.equal(bearer.status, 200, bearer.text)
      assert.equal(bearer.data.spaces.length, 2)

      const basic = await startMock(['--user', 'tester', '--password', 's3cret'])
      try {
        await plugin.call('/basic', { method: 'POST', body: { user: 'tester', password: 's3cret' } })
        const checked = await plugin.call('/test', {
          method: 'POST',
          body: {
            source: 'api', type: 'confluence', baseUrl: basic.url, auth: 'basic',
            user: 'tester', password: '',
          },
        })
        assert.equal(checked.status, 200, checked.text)
        assert.equal(checked.data.identity.username, 'tester')
      } finally {
        basic.stop()
      }
    } finally {
      await plugin.close()
    }
  })
})

test('the phase the engine announces reaches the page, and every phase has a label', async () => {
  const english = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'en.json'), 'utf8'))
  const russian = JSON.parse(readFileSync(join(PLUGIN, 'locale', 'ru.json'), 'utf8'))
  for (const name of ['listing', 'writing', 'indexing']) {
    assert.equal(typeof english[`phase.${name}`], 'string', `en phase.${name}`)
    assert.equal(typeof russian[`phase.${name}`], 'string', `ru phase.${name}`)
  }

  await withHome('phase', async () => {
    // A slow server, so the stage can be observed while the run is going: the
    // phase describes a running engine and is cleared when the run settles.
    const slow = await startJiraMock(['--delay', '1'])
    const plugin = await boot()
    try {
      // Its own source: the job map lives in the module, so a source id reused
      // from another test would answer with that test's finished job.
      await plugin.call('/sources', { method: 'POST', body: { id: 'phases', name: 'Phases' } })
      await plugin.call('/sources/phases/token', { method: 'POST', body: { token: TOKEN } })
      await plugin.call('/sources/phases', {
        method: 'POST',
        body: {
          type: 'jira', source: 'api', baseUrl: slow.url, spaces: ['OPS'], spacesAll: false,
        },
      })
      const idle = await plugin.call('/sources/phases/state')
      assert.equal(idle.data.job.phase, '')

      await plugin.call('/sources/phases/import', { method: 'POST', body: { full: true, locale: 'en' } })
      let observed = ''
      const deadline = Date.now() + 20_000
      while (Date.now() < deadline) {
        const current = (await plugin.call('/sources/phases/job')).data
        if (current.phase) {
          observed = current.phase
          break
        }
        if (current.state !== 'running') break
        await delay(100)
      }
      assert.ok(['listing', 'writing', 'indexing'].includes(observed),
        `the stage must be visible while the run goes, saw ${JSON.stringify(observed)}`)

      const job = await waitForJob(plugin, current => current.state !== 'running',
        { path: '/sources/phases/job', timeoutMs: 60_000 })
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.ok(job.lines.includes('PHASE writing'), JSON.stringify(job.lines))
      assert.ok(job.lines.includes('PHASE indexing'), JSON.stringify(job.lines))
      assert.equal(job.phase, '', 'a finished job has no stage')
    } finally {
      await plugin.close()
      slow.stop()
    }
  })
})

test('an Obsidian folder is checked, imported, and its location is frozen', async () => {
  await withHome('obsidian-folder', async () => {
    const plugin = await boot()
    try {
      const vault = join(work, 'vault-routes')
      mkdirSync(join(vault, 'Notes'), { recursive: true })
      writeFileSync(join(vault, 'Notes', 'Alpha.md'), '# Alpha\n\nSee [[Beta]].\n')
      writeFileSync(join(vault, 'Beta.md'), '# Beta\n\nBack.\n')

      const created = await plugin.call('/sources', {
        method: 'POST',
        body: { id: 'notes', name: 'Notes', type: 'obsidian', source: 'folder', vaultPath: vault },
      })
      assert.equal(created.status, 200, created.text)
      const initial = await plugin.call('/sources/notes/state')
      assert.equal(initial.data.type, 'obsidian')
      assert.equal(initial.data.source, 'folder')
      assert.equal(initial.data.locationLocked, false)

      const checked = await plugin.call('/sources/notes/test', {
        method: 'POST', body: { type: 'obsidian', source: 'folder', vaultPath: vault },
      })
      assert.equal(checked.status, 200, checked.text)
      assert.equal(checked.data.notes, 2)
      assert.deepEqual(checked.data.spaces.map(row => row.key).sort(),
        ['Notes', 'vault-routes'], 'the vault folder name is the space of root notes')
      const spaces = await plugin.call('/sources/notes/spaces')
      assert.equal(spaces.status, 200, spaces.text)
      assert.equal(spaces.data.spaces.length, 2)

      const started = await plugin.call('/sources/notes/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const job = await waitForJob(plugin, current => current.state !== 'running',
        { path: '/sources/notes/job' })
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.stats.added, 2)

      const after = await plugin.call('/sources/notes/state')
      assert.equal(after.data.articleCount, 2)
      assert.equal(after.data.locationLocked, true, 'articles record where they came from')
      const locked = await plugin.call('/sources/notes', {
        method: 'POST', body: { vaultPath: join(work, 'another-vault') },
      })
      assert.equal(locked.status, 400, locked.text)
      assert.equal(locked.data.error, 'error.locationLocked')

      // Clearing the base releases the location, exactly like a base URL.
      const cleared = await plugin.call('/sources/notes/clear', { method: 'POST', body: {} })
      assert.equal(cleared.status, 200, cleared.text)
      assert.equal(cleared.data.source.locationLocked, false)
    } finally {
      await plugin.close()
    }
  })
})

test('an Obsidian repository is checked and imported through the Host', async () => {
  const git = 'git'
  let available = true
  try {
    execFileSync(git, ['--version'], { stdio: 'ignore' })
  } catch {
    available = false
  }
  if (!available) {
    console.log('skip: git is not installed')
    return
  }
  await withHome('obsidian-git', async () => {
    const plugin = await boot()
    try {
      const repo = join(work, 'repo-routes')
      mkdirSync(join(repo, 'Notes'), { recursive: true })
      writeFileSync(join(repo, 'Root.md'), '# Root\n')
      writeFileSync(join(repo, 'Notes', 'Child.md'), '# Child\n')
      const run = (...args) => execFileSync(git, args, { cwd: repo, stdio: 'ignore' })
      run('init', '-q')
      run('branch', '-M', 'main')
      run('add', '-A')
      run('-c', 'user.name=test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'init')

      await plugin.call('/sources', {
        method: 'POST',
        body: {
          id: 'repo', name: 'Repo', type: 'obsidian', source: 'git',
          gitUrl: repo, gitRef: 'main', gitSubdir: '',
        },
      })
      const checked = await plugin.call('/sources/repo/test', {
        method: 'POST', body: { type: 'obsidian', source: 'git', gitUrl: repo, gitRef: 'main' },
      })
      assert.equal(checked.status, 200, checked.text)
      assert.ok(checked.data.branches.includes('main'), checked.text)

      // A repository accepts a token or a login/password pair; the pair is kept
      // like any other basic credential and reaches git through the environment.
      const savedBasic = await plugin.call('/sources/repo/basic', {
        method: 'POST', body: { user: 'alice', password: 's3cret' },
      })
      assert.equal(savedBasic.status, 200, savedBasic.text)
      assert.equal(savedBasic.data.basicConfigured, true)
      const switched = await plugin.call('/sources/repo', { method: 'POST', body: { auth: 'basic' } })
      assert.equal(switched.status, 200, switched.text)
      const checkedBasic = await plugin.call('/sources/repo/test', {
        method: 'POST',
        body: { type: 'obsidian', source: 'git', gitUrl: repo, gitRef: 'main', auth: 'basic' },
      })
      assert.equal(checkedBasic.status, 200, checkedBasic.text)
      const basicState = await plugin.call('/sources/repo/state')
      assert.equal(basicState.data.auth, 'basic')
      assert.equal(basicState.data.basicConfigured, true)
      assert.equal(basicState.data.tokenConfigured, false)

      const started = await plugin.call('/sources/repo/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const job = await waitForJob(plugin, current => current.state !== 'running',
        { path: '/sources/repo/job' })
      assert.equal(job.state, 'done', JSON.stringify(job.error))
      assert.equal(job.stats.added, 2)
      const after = await plugin.call('/sources/repo/state')
      assert.equal(after.data.locationLocked, true)

      // A git mirror carries read-only object files; deleting the source must
      // still remove its base, not leave a mirror in the knowledge-base home.
      const removed = await plugin.call('/sources/repo/delete', { method: 'POST', body: {} })
      assert.equal(removed.status, 200, removed.text)
      assert.equal(existsSync(join(process.env.KB_DIR, 'repo')), false,
        'deleting a git source removes its base and mirror')
    } finally {
      await plugin.close()
    }
  })
})

test('a Jira import can be stopped and leaves no stop marker behind', async () => {
  await withHome('jira-stop', async () => {
    const slow = await startJiraMock(['--delay', '1'])
    const plugin = await boot()
    try {
      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      await plugin.call('/sources/default', {
        method: 'POST',
        body: {
          type: 'jira', source: 'api', baseUrl: slow.url, spaces: ['OPS'], spacesAll: false,
        },
      })
      const started = await plugin.call('/sources/default/import', {
        method: 'POST', body: { full: true, locale: 'en' },
      })
      assert.equal(started.status, 200, started.text)
      const stopping = await plugin.call('/sources/default/cancel', { method: 'POST', body: {} })
      assert.equal(stopping.status, 200, stopping.text)
      assert.equal(stopping.data.job.cancelling, true)

      const job = await waitForJob(plugin, current => current.state !== 'running', { timeoutMs: 60_000 })
      assert.equal(job.state, 'cancelled', JSON.stringify(job.error))
      // Assert the cancel itself, not how far the run got: where the stop lands
      // depends on the machine, and a timing-based count is a flaky assertion.
      // A graceful stop must never end as a killed process: `-1` is what a signal
      // death reports, and that is the regression this case exists for. 3 is the
      // engine's own "cancelled" exit, 0 a run that finished before the stop landed.
      assert.notEqual(job.exitCode, -1, 'a graceful stop must not be a killed process')
      assert.ok([0, 3].includes(job.exitCode), `expected a clean exit, got ${job.exitCode}`)
      assert.equal(job.stats.deprecated, 0, 'a stopped run tombstones nothing')
      assert.equal(existsSync(join(process.env.KB_DIR, 'default', '.cancel')), false,
        'the stop request must not survive the run')
    } finally {
      await plugin.close()
      slow.stop()
    }
  })
})

test('the source save route stores the schedule the page sends', async () => {
  await withHome('schedule-save', async () => {
    const plugin = await boot()
    try {
      const created = await plugin.call('/sources', {
        method: 'POST',
        body: {
          id: 'vault', name: 'Vault', type: 'obsidian', source: 'folder',
          vaultPath: 'C:\\vaults\\notes',
        },
      })
      assert.equal(created.status, 200, created.text)
      const nested = await plugin.call('/sources/vault', {
        method: 'POST', body: { schedule: { incrementalDays: 3, fullDays: 9 } },
      })
      assert.equal(nested.status, 200, nested.text)
      assert.deepEqual(nested.data.source.schedule, { incrementalDays: 3, fullDays: 9 })
      // An older client sends the same counts at the top level.
      const flat = await plugin.call('/sources/vault', {
        method: 'POST', body: { incrementalDays: 1, fullDays: 2 },
      })
      assert.equal(flat.status, 200, flat.text)
      assert.deepEqual(flat.data.source.schedule, { incrementalDays: 1, fullDays: 2 })
    } finally {
      await plugin.close()
    }
  })
})

test('two simultaneous import requests start only one run', async () => {
  await withHome('import-race', async () => {
    const slow = await startMock(['--delay', '1'])
    const plugin = await boot()
    try {
      await plugin.call('/sources/default/token', { method: 'POST', body: { token: TOKEN } })
      const configured = await plugin.call('/sources/default', {
        method: 'POST',
        body: { type: 'confluence', source: 'api', baseUrl: slow.url, spacesAll: true },
      })
      assert.equal(configured.status, 200, configured.text)
      const [first, second] = await Promise.all([
        plugin.call('/sources/default/import', { method: 'POST', body: { full: true } }),
        plugin.call('/sources/default/import', { method: 'POST', body: { full: true } }),
      ])
      const statuses = [first.status, second.status].sort()
      assert.deepEqual(statuses, [200, 400], `${first.text} / ${second.text}`)
      const refused = first.status === 400 ? first : second
      assert.equal(refused.data.error, 'import.busy')
      await waitForJob(plugin, current => current.state !== 'running', { timeoutMs: 60_000 })
    } finally {
      await plugin.close()
      slow.stop()
    }
  })
})
