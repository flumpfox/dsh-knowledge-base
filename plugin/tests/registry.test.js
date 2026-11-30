import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  blankSource, kindLockedFor, locationLockedFor, mergeHits, normalizeRegistry, normalizeSource,
  slugify, sourceIdsFor, sourcesFor, uniqueId, urlLockedFor,
} from '../lib/registry.js'

test('source ids are safe, unique, and derived from the name', () => {
  assert.equal(slugify('PROJ wiki'), 'proj-wiki')
  assert.equal(slugify('  Вики 3A  '), '3a', 'non-latin letters are dropped, not transliterated')
  assert.equal(slugify('Вики'), 'source', 'a name with no latin or digits still yields an id')
  assert.equal(slugify(''), 'source')
  assert.equal(uniqueId('proj', []), 'proj')
  assert.equal(uniqueId('proj', ['proj']), 'proj-2')
  assert.equal(uniqueId('proj', ['proj', 'proj-2']), 'proj-3')
})

test('one source keeps every field the Host and the page use', () => {
  const source = normalizeSource({
    id: 'proj',
    name: '  PROJ  ',
    source: 'weird',
    auth: 'nope',
    spaces: ['A', 2],
    spacesAll: 'yes',
    schedule: { incrementalDays: 0, fullDays: '9999' },
    root: 'C:/kb/proj',
    extra: 'ignored',
  })
  assert.equal(source.id, 'proj')
  assert.equal(source.name, 'PROJ')
  assert.equal(source.source, 'api', 'unknown kinds fall back to the first allowed one')
  assert.equal(source.auth, 'bearer')
  assert.deepEqual(source.spaces, ['A', '2'])
  assert.equal(source.spacesAll, true)
  assert.deepEqual(source.schedule, { incrementalDays: 1, fullDays: 3650 })
  assert.equal(source.root, 'C:/kb/proj')
  assert.equal('extra' in source, false)
  assert.equal(source.taskId, '')
  assert.equal(source.type, 'confluence')
})

test('a v1 single connection becomes the default source and keeps its root', () => {
  const registry = normalizeRegistry(null, {
    home: 'C:/Users/x/.dsh/kb',
    legacyV1: {
      name: 'PROJ export',
      source: 'file',
      filePath: 'C:/exports/proj.zip',
      spacesAll: true,
      lastSuccess: '2026-11-18T10:00:00.000Z',
      locale: 'ru',
    },
  })
  assert.equal(registry.version, 2)
  assert.equal(registry.sources.length, 1)
  const [source] = registry.sources
  assert.equal(source.id, 'proj-export')
  assert.equal(source.source, 'file')
  assert.equal(source.filePath, 'C:/exports/proj.zip')
  assert.equal(source.spacesAll, true)
  assert.equal(source.lastSuccess, '2026-11-18T10:00:00.000Z')
  assert.equal(source.locale, 'ru')
  assert.equal(source.root, 'C:/Users/x/.dsh/kb/proj-export', 'the migrated source keeps its articles under the home')
  assert.equal(registry.defaultId, 'proj-export')
})

test('a missing registry yields no sources: the first one is created by the user', () => {
  const registry = normalizeRegistry(null, { home: 'C:/kb' })
  assert.deepEqual(registry.sources, [])
  assert.equal(registry.defaultId, '')
})

test('a stored default that no longer exists falls back to the first source', () => {
  const registry = normalizeRegistry({
    defaultId: 'gone',
    sources: [blankSource('a'), blankSource('b')],
  }, { home: 'C:/kb' })
  assert.equal(registry.defaultId, 'a')
  assert.deepEqual(registry.sources.map(source => source.root), ['C:/kb/a', 'C:/kb/b'])
})

test('workspace sets resolve to known sources and fall back to the default', () => {
  const registry = normalizeRegistry({
    defaultId: 'a',
    sources: [blankSource('a'), blankSource('b'), blankSource('c')],
    workspaces: { ws1: ['c', 'gone', 'b'], ws2: [], ws3: ['gone'] },
  }, { home: 'C:/kb' })

  assert.deepEqual(registry.workspaces, { ws1: ['c', 'b'] }, 'unknown ids are dropped')
  assert.deepEqual(sourceIdsFor(registry, 'ws1'), ['c', 'b'])
  assert.deepEqual(sourceIdsFor(registry, 'ws2'), ['a'], 'an empty set means the default')
  assert.deepEqual(sourceIdsFor(registry, 'ws3'), ['a'], 'a set of only unknown ids means the default')
  assert.deepEqual(sourceIdsFor(registry, 'unknown'), ['a'])
  assert.deepEqual(sourceIdsFor(registry, ''), ['a'])
})

test('a tool call can restrict itself to one source', () => {
  const registry = normalizeRegistry({
    defaultId: 'a',
    sources: [blankSource('a', 'Alpha'), blankSource('b', 'Beta')],
    workspaces: { ws1: ['b'] },
  }, { home: 'C:/kb' })

  assert.deepEqual(sourcesFor(registry, { workspaceId: 'ws1' }).map(source => source.id), ['b'])
  assert.deepEqual(sourcesFor(registry, { workspaceId: 'ws1', only: 'a' }).map(source => source.id), ['a'])
  assert.deepEqual(sourcesFor(registry, { only: 'gone' }), [], 'an unknown id matches nothing')
})

test('merged results interleave sources instead of letting one base bury another', () => {
  const a = { hits: [{ id: 'a1' }, { id: 'a2' }, { id: 'a3' }] }
  const b = { hits: [{ id: 'b1' }] }
  assert.deepEqual(mergeHits([a, b], 10).map(hit => hit.id), ['a1', 'b1', 'a2', 'a3'])
  assert.deepEqual(mergeHits([a, b], 2).map(hit => hit.id), ['a1', 'b1'])
  assert.deepEqual(mergeHits([], 5), [])
  assert.deepEqual(mergeHits([{ hits: [] }, { hits: [] }], 5), [])
})

test('a base URL is frozen by an import and permanently by an imported base', () => {
  const fresh = normalizeSource(blankSource('a', 'Alpha'))
  assert.equal(urlLockedFor(fresh), false, 'a new source may be pointed anywhere')

  const imported = normalizeSource({ ...blankSource('b', 'Beta'), lastSuccess: '2026-01-01T00:00:00Z' })
  assert.equal(urlLockedFor(imported), true, 'data exists, so the URL describes it')

  const cleared = normalizeSource({ ...imported, lastSuccess: '', lastFull: '' })
  assert.equal(urlLockedFor(cleared), false, 'clearing the files of an ordinary source unlocks it')

  const portable = normalizeSource({ ...blankSource('c', 'Gamma'), imported: true, lastSuccess: '' })
  assert.equal(urlLockedFor(portable), true, 'an archive keeps its origin even when cleared')
  const fileSource = normalizeSource({
    ...blankSource('d', 'Delta'), source: 'file', lastSuccess: '2026-01-01T00:00:00Z',
  })
  assert.equal(urlLockedFor(fileSource), false, 'a file source has no URL to freeze')
  assert.equal(normalizeSource({ imported: 'yes' }).imported, true, 'the flag survives storage')
  assert.equal(normalizeSource({}).imported, false, 'and defaults to false')
})

test('a kind is kept, Jira is always an API source, and the kind freezes with data', () => {
  const jira = normalizeSource({
    ...blankSource('ops', 'Ops'), type: 'jira', source: 'file', jql: 'project = OPS',
  })
  assert.equal(jira.type, 'jira')
  assert.equal(jira.source, 'api', 'Jira has no export archive to import')
  assert.equal(jira.jql, 'project = OPS')

  const unknown = normalizeSource({ ...blankSource('x', 'X'), type: 'notion' })
  assert.equal(unknown.type, 'confluence', 'an unknown kind falls back, never crashes')

  assert.equal(kindLockedFor(normalizeSource(blankSource('a', 'A'))), false, 'a fresh source is free')
  assert.equal(kindLockedFor(normalizeSource({ ...blankSource('b', 'B'), lastSuccess: '2026-01-01T00:00:00Z' })),
    true, 'data exists, so the kind describes it')
  assert.equal(kindLockedFor(normalizeSource({ ...blankSource('c', 'C'), imported: true })), true,
    'an imported base keeps its kind even when cleared')
  assert.equal(kindLockedFor(normalizeSource({
    ...blankSource('d', 'D'), source: 'file', lastSuccess: '',
  })), false)
})

test('a Rocket.Chat source is a server source with one auth mode and a public user id', () => {
  const chat = normalizeSource({
    ...blankSource('chat', 'Team chat'),
    type: 'rocketchat',
    source: 'file',
    auth: 'basic',
    userId: 'u_alice',
    baseUrl: 'https://chat.example.local',
    spaces: ['ROOMops0000000001'],
    spacesAll: false,
  })
  assert.equal(chat.type, 'rocketchat')
  assert.equal(chat.source, 'api', 'a chat is read from its server, never from an archive')
  assert.equal(chat.auth, 'bearer', 'there is no basic mode to drift into')
  assert.equal(chat.userId, 'u_alice')
  assert.deepEqual(chat.spaces, ['ROOMops0000000001'])

  // The id is a plain string in storage even when a page or a hand-edited file
  // sent a number.
  assert.equal(normalizeSource({ ...blankSource('x', 'X'), type: 'rocketchat', userId: 42 }).userId, '42')
  // An unknown kind still falls back instead of reaching the engine.
  assert.equal(normalizeSource({ ...blankSource('y', 'Y'), type: 'slack' }).type, 'confluence')
})

test('a source remembers whether it ignores the TLS certificate', () => {
  const open = normalizeSource({ ...blankSource('a', 'A'), insecure: true })
  assert.equal(open.insecure, true)
  assert.equal(normalizeSource({ ...blankSource('b', 'B') }).insecure, false)
  // A hand-edited registry stores it as text; a truthy value still means on.
  assert.equal(normalizeSource({ ...blankSource('c', 'C'), insecure: 'yes' }).insecure, true)
})

test('an existing registry with no sources stays empty', () => {
  // A user may delete every source; the file must not resurrect a default one.
  const empty = normalizeRegistry({ version: 2, defaultId: '', sources: [], workspaces: {} },
    { home: 'C:/kb' })
  assert.deepEqual(empty.sources, [])
  assert.equal(empty.defaultId, '')
  assert.deepEqual(sourceIdsFor(empty, ''), [])

  // A missing registry is the same empty state: nothing is seeded.
  const missing = normalizeRegistry(null, { home: 'C:/kb' })
  assert.deepEqual(missing.sources, [])
  assert.equal(missing.defaultId, '')
})

test('service names are not used as source ids', () => {
  assert.equal(uniqueId('exports', []), 'exports-source')
  assert.equal(uniqueId('knowledge-sources', []), 'knowledge-sources-source')
  assert.equal(uniqueId('exports', ['exports-source']), 'exports-source-2')
})

test('an Obsidian source keeps its transport, folder and repository', () => {
  const folder = normalizeSource({
    ...blankSource('notes', 'Notes'),
    type: 'obsidian',
    source: 'api',
    vaultPath: 'C:\\vaults\\notes',
    auth: 'basic',
    baseUrl: 'https://ignored.example.local',
  })
  assert.equal(folder.type, 'obsidian')
  assert.equal(folder.source, 'folder', 'an Obsidian source is a folder when no repo is set')
  assert.equal(folder.auth, 'bearer', 'an Obsidian source has no basic mode')
  assert.equal(folder.vaultPath, 'C:\\vaults\\notes')
  assert.equal(folder.baseUrl, 'https://ignored.example.local', 'fields of other kinds are kept, not used')

  const repo = normalizeSource({
    ...blankSource('repo', 'Repo'),
    type: 'obsidian',
    source: 'git',
    gitUrl: 'https://github.com/owner/vault.git',
    gitRef: 'main',
    gitSubdir: 'notes',
  })
  assert.equal(repo.source, 'git')
  assert.equal(repo.gitRef, 'main')
  assert.equal(repo.gitSubdir, 'notes')

  const basicRepo = normalizeSource({
    ...blankSource('repo-basic', 'Repo basic'),
    type: 'obsidian',
    source: 'git',
    gitUrl: 'https://github.com/owner/vault.git',
    auth: 'basic',
  })
  assert.equal(basicRepo.auth, 'basic', 'a repository keeps its login/password mode')
  const basicFolder = normalizeSource({
    ...blankSource('folder-basic', 'Folder basic'),
    type: 'obsidian',
    source: 'folder',
    vaultPath: 'C:\\vaults\\notes',
    auth: 'basic',
  })
  assert.equal(basicFolder.auth, 'bearer', 'a folder has no credentials to save')

  const inferred = normalizeSource({ ...blankSource('x', 'X'), type: 'obsidian', gitUrl: 'git@host:o/r.git' })
  assert.equal(inferred.source, 'git', 'a repository address means a git source')

  // A Confluence source may still come from a file; a Jira one may not.
  assert.equal(normalizeSource({ ...blankSource('c'), type: 'confluence', source: 'folder' }).source, 'api')
  assert.equal(normalizeSource({ ...blankSource('j'), type: 'jira', source: 'git' }).source, 'api')
})

test('an Obsidian location is frozen by an import and permanently by an archive', () => {
  const fresh = normalizeSource({ ...blankSource('n'), type: 'obsidian', source: 'folder' })
  assert.equal(locationLockedFor(fresh), false)
  assert.equal(locationLockedFor({ ...fresh, lastSuccess: '2026-01-01T00:00:00Z' }), true)
  assert.equal(locationLockedFor({ ...fresh, imported: true, lastSuccess: '' }), true,
    'an imported base keeps its origin even when cleared')
  // The lock is about provenance, not about the kind: a file source has none.
  assert.equal(locationLockedFor({ ...blankSource('f'), source: 'file', lastSuccess: '' }), false)
})
