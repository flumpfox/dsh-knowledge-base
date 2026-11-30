/**
 * Settings section for the knowledge bases.
 *
 * Plain ESM registered into the Settings navigation (`settings.section`) after
 * Plugins. One page edits every configured source: the source list on top, the
 * editor for the selected one, and the workspace sets below. All copy comes from
 * `locale/*.json`: this module registers those dictionaries with the locale
 * service and renders through the slot's `t`, so a language switch retranslates
 * the section without a reload.
 *
 * Every request goes to the Host half under /x-knowledge-base on the same
 * origin; tokens and passwords never travel back to the browser.
 */
window.__ModuleLoader__.load({
  id: '@flumpfox/dsh-knowledge-base',
  factory(require) {
    const React = require('react')
    const h = React.createElement

    const NS = 'knowledge-base'
    const API = '/x-knowledge-base'
    const KINDS = ['confluence', 'jira', 'obsidian', 'rocketchat']
    const SOURCES = ['api', 'file', 'folder', 'git']
    /** How each kind can arrive: Obsidian has no server and Confluence has no repo. */
    const TYPE_SOURCES = {
      confluence: ['api', 'file'],
      jira: [],
      obsidian: ['folder', 'git'],
      rocketchat: [],
    }
    const AUTH_MODES = ['bearer', 'basic']
    // The stages the engine announces; a bar that reached its total while the
    // engine still writes articles is the difference between "working" and "hung".
    const PHASES = ['listing', 'writing', 'indexing']
    const LANGUAGES = ['en', 'ru']
    const NOTICE_MS = 9000

    // ---------------------------------------------------------------------
    // host access
    // ---------------------------------------------------------------------

    class ApiError extends Error {
      constructor(code, params, detail, status) {
        super(code || 'error.internal')
        this.code = code || 'error.internal'
        this.params = params || {}
        this.detail = detail || ''
        this.status = status || 0
      }
    }

    async function call(path, options) {
      const response = await fetch(API + path, {
        headers: { 'content-type': 'application/json', accept: 'application/json' },
        ...options,
      })
      let data = {}
      try {
        data = await response.json()
      } catch {
        /* a non-JSON answer is still a valid failure */
      }
      if (!response.ok || data.ok === false) {
        throw new ApiError(
          data.error || (response.ok ? 'error.internal' : 'error.connection'),
          data.params,
          data.params && data.params.detail,
          response.status,
        )
      }
      return data
    }

    /** Locale keys resolve to themselves when missing; fall back to a generic error. */
    function translateError(t, error) {
      const key = error && error.code ? error.code : 'error.internal'
      const text = t(key, (error && error.params) || {})
      return {
        text: text === key ? t('error.internal') : text,
        detail: (error && error.detail) || (error && error.params && error.params.detail) || '',
      }
    }

    function formatDateTime(value, locale) {
      const parsed = Date.parse(String(value || ''))
      if (Number.isNaN(parsed)) return String(value || '')
      try {
        return new Intl.DateTimeFormat(locale || 'en', { dateStyle: 'short', timeStyle: 'short' }).format(parsed)
      } catch {
        return new Date(parsed).toISOString().slice(0, 16).replace('T', ' ')
      }
    }

    function formatDuration(milliseconds, t) {
      const seconds = Math.max(0, Math.round(Number(milliseconds || 0) / 1000))
      if (!Number.isFinite(seconds)) return ''
      if (seconds < 60) return t('duration.seconds', { seconds })
      return t('duration.minutes', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 })
    }

    function formatBytes(bytes, t) {
      const value = Number(bytes)
      if (!Number.isFinite(value) || value <= 0) return ''
      if (value < 1024) return `${value} ${t('size.bytes')}`
      if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} ${t('size.kb')}`
      return `${(value / (1024 * 1024)).toFixed(1)} ${t('size.mb')}`
    }

    // ---------------------------------------------------------------------
    // styles: host theme tokens only, no palette of our own
    // ---------------------------------------------------------------------

    const CSS = `
.ckb { display: flex; flex-direction: column; gap: 26px; max-width: 760px; color: var(--dsw-alias-label-primary); }
.ckb h2 { margin: 0; font-size: 18px; font-weight: 600; line-height: 26px; }
.ckb-intro { margin: 6px 0 0; font-size: 13px; line-height: 1.5; color: var(--dsw-alias-label-tertiary); overflow-wrap: anywhere; }
.ckb-block { display: flex; flex-direction: column; gap: 10px; }
.ckb-block + .ckb-block { border-top: 0.5px solid var(--dsw-alias-border-l1); padding-top: 22px; }
.ckb-title { margin: 0; font-size: 14px; font-weight: 500; line-height: 20px; }
.ckb-hint { margin: 0; font-size: 12px; line-height: 1.5; color: var(--dsw-alias-label-tertiary); overflow-wrap: anywhere; }
.ckb-panel { display: flex; flex-direction: column; padding: 0 16px; border-radius: var(--dsw-radius-md, 12px); background: var(--dsw-alias-settings-card-fill, var(--dsw-alias-bg-layer-2)); border: 0.5px solid var(--dsw-alias-settings-card-stroke, var(--dsw-alias-border-l1)); }
.ckb-field { display: flex; flex-direction: column; gap: 6px; padding: 12px 0; }
.ckb-panel > .ckb-field + .ckb-field { border-top: 0.5px solid var(--dsw-alias-border-l2); }
.ckb-label { font-size: 13px; font-weight: 500; line-height: 1.5; }
.ckb-input { width: 100%; box-sizing: border-box; height: 34px; padding: 0 10px; border: 0.5px solid var(--dsw-alias-border-l4, var(--dsw-alias-border-l2)); border-radius: var(--dsw-radius-sm, 8px); background: var(--dsw-alias-bg-layer-3, var(--dsw-alias-bg-layer-1)); font: inherit; font-size: 13px; line-height: 1.5; color: var(--dsw-alias-label-primary); }
.ckb-input:focus-visible { outline: var(--dsw-focus-ring-width, 2px) solid var(--dsw-focus-ring-color, var(--dsw-alias-state-business-primary)); outline-offset: 1px; border-color: var(--dsw-alias-state-business-primary); }
.ckb-input:disabled { color: var(--dsw-alias-label-tertiary); cursor: default; }
.ckb-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.ckb-grow { flex: 1 1 220px; min-width: 0; }
.ckb-btn { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 30px; padding: 0 14px; border: 0.5px solid var(--dsw-alias-border-l4, var(--dsw-alias-border-l2)); border-radius: var(--dsw-radius-sm, 8px); background: var(--dsw-alias-bg-layer-3, var(--dsw-alias-bg-layer-1)); font: inherit; font-size: 13px; font-weight: 500; line-height: 1; color: var(--dsw-alias-label-primary); cursor: pointer; white-space: nowrap; }
.ckb-btn:focus-visible { outline: var(--dsw-focus-ring-width, 2px) solid var(--dsw-focus-ring-color, var(--dsw-alias-state-business-primary)); outline-offset: 2px; }
@media (hover: hover) { .ckb-btn:hover:not(:disabled) { background: var(--dsw-alias-interactive-bg-hover, var(--dsw-alias-bg-layer-2)); } }
.ckb-btn:disabled { opacity: 0.5; cursor: default; }
.ckb-btn[data-kind="primary"] { border-color: transparent; background: var(--dsw-alias-state-business-primary, var(--dsw-alias-brand-primary)); color: var(--dsw-alias-label-on-color, #fff); }
@media (hover: hover) { .ckb-btn[data-kind="primary"]:hover:not(:disabled) { background: var(--dsw-alias-state-business-primary, var(--dsw-alias-brand-primary)); opacity: 0.9; } }
.ckb-btn[data-kind="quiet"] { border-color: transparent; background: transparent; color: var(--dsw-alias-label-secondary); }
.ckb-btn[data-kind="danger"] { border-color: transparent; background: var(--dsw-alias-state-error-primary, #c0392b); color: var(--dsw-alias-label-on-color, #fff); }
@media (hover: hover) { .ckb-btn[data-kind="danger"]:hover:not(:disabled) { opacity: 0.9; } }
.ckb-danger { color: var(--dsw-alias-state-error-primary, #c0392b); }
.ckb-dialog { display: flex; flex-direction: column; gap: 10px; padding: 12px 14px; border: 0.5px solid var(--dsw-alias-border-l2); border-radius: var(--dsw-radius-md, 12px); background: var(--dsw-alias-bg-layer-2, var(--dsw-alias-bg-layer-1)); }
.ckb-dialog h4 { margin: 0; font-size: 13px; font-weight: 600; line-height: 1.5; }
.ckb-export-result { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 0; font-size: 12px; line-height: 1.6; overflow-wrap: anywhere; color: var(--dsw-alias-label-secondary); }
.ckb-export-result > span { flex: 1 1 240px; min-width: 0; }
.ckb-choices { display: flex; flex-wrap: wrap; gap: 18px; margin: 0; padding: 0; border: 0; }
.ckb-choice { display: inline-flex; align-items: center; gap: 8px; font-size: 13px; line-height: 20px; }
.ckb-choice input { margin: 0; accent-color: var(--dsw-alias-state-business-primary, var(--dsw-alias-brand-primary)); }
.ckb-list { display: flex; flex-direction: column; gap: 2px; max-height: 260px; overflow-y: auto; margin: 0; padding: 6px 10px; border: 0.5px solid var(--dsw-alias-border-l1); border-radius: var(--dsw-radius-md, 12px); background: var(--dsw-alias-bg-layer-1); }
.ckb-item { display: flex; align-items: baseline; gap: 8px; padding: 3px 0; font-size: 13px; line-height: 20px; cursor: pointer; }
.ckb-item input { margin: 0 0 0 1px; accent-color: var(--dsw-alias-state-business-primary, var(--dsw-alias-brand-primary)); }
.ckb-key { flex: none; max-width: 40%; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--dsw-alias-label-tertiary); font-variant-numeric: tabular-nums; }
.ckb-name { flex: 1 1 auto; min-width: 0; overflow-wrap: anywhere; }
.ckb-count { flex: none; font-size: 12px; color: var(--dsw-alias-label-tertiary); font-variant-numeric: tabular-nums; }
.ckb-bar { position: relative; height: 6px; border-radius: 3px; background: var(--dsw-alias-bg-layer-2); overflow: hidden; }
.ckb-bar > span { display: block; height: 100%; border-radius: 3px; background: var(--dsw-alias-state-business-primary, var(--dsw-alias-brand-primary)); transition: width 240ms ease-out; }
.ckb-bar[data-unknown="true"] > span { width: 30% !important; opacity: 0.45; }
.ckb-progress-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px; font-size: 13px; }
.ckb-progress-num { font-variant-numeric: tabular-nums; font-weight: 500; }
.ckb-status { display: flex; flex-direction: column; gap: 4px; font-size: 12px; line-height: 1.5; }
.ckb-status[data-tone="ok"] { color: var(--dsw-alias-state-success-primary); }
.ckb-status[data-tone="warn"] { color: var(--dsw-alias-state-warn-primary); }
.ckb-status[data-tone="error"] { color: var(--dsw-alias-state-error-primary); }
.ckb-status[data-tone="idle"] { color: var(--dsw-alias-label-tertiary); }
.ckb-detail { font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: 11px; line-height: 1.5; color: var(--dsw-alias-label-tertiary); overflow-wrap: anywhere; }
.ckb-log { margin: 0; border-radius: var(--dsw-radius-md, 12px); background: var(--dsw-alias-bg-layer-2); }
.ckb-log > summary { padding: 8px 12px; font-size: 12px; line-height: 1.6; color: var(--dsw-alias-label-secondary); cursor: pointer; }
.ckb-log > summary:focus-visible { outline: var(--dsw-focus-ring-width, 2px) solid var(--dsw-focus-ring-color, var(--dsw-alias-state-business-primary)); outline-offset: -2px; border-radius: var(--dsw-radius-md, 12px); }
.ckb-log-body { padding: 0 12px 10px; }
.ckb-log-text { margin: 6px 0 0; max-height: 220px; overflow: auto; font-family: ui-monospace, "Cascadia Mono", Consolas, monospace; font-size: 11px; line-height: 1.6; white-space: pre-wrap; overflow-wrap: anywhere; color: var(--dsw-alias-label-secondary); }
.ckb-meta { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; line-height: 1.5; color: var(--dsw-alias-label-tertiary); }
.ckb-inline { display: flex; flex-wrap: wrap; align-items: baseline; gap: 10px; }
.ckb-num { width: 96px; }
.ckb-badge { flex: none; padding: 0 6px; border-radius: 999px; border: 0.5px solid var(--dsw-alias-border-l2); font-size: 11px; line-height: 16px; color: var(--dsw-alias-label-tertiary); }
.ckb-ws { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 14px; padding: 8px 0; border-top: 0.5px solid var(--dsw-alias-border-l1); }
.ckb-ws-path { font-size: 11px; color: var(--dsw-alias-label-tertiary); overflow-wrap: anywhere; }
.ckb-sr { position: absolute; width: 1px; height: 1px; margin: -1px; padding: 0; border: 0; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
@media (max-width: 640px) { .ckb-num { width: 100%; } .ckb-item { flex-wrap: wrap; } }
`

    // ---------------------------------------------------------------------
    // small building blocks
    // ---------------------------------------------------------------------

    function Field({ id, label, hint, children }) {
      return h('div', { className: 'ckb-field' },
        h('label', { className: 'ckb-label', htmlFor: id }, label),
        children,
        hint ? h('p', { className: 'ckb-hint', id: `${id}-hint` }, hint) : null)
    }

    function Bar({ progress, label }) {
      const unknown = progress.percent === null
      return h('div', {
        className: 'ckb-bar',
        role: 'progressbar',
        'aria-label': label,
        'aria-valuemin': 0,
        'aria-valuemax': 100,
        ...(unknown ? {} : { 'aria-valuenow': progress.percent }),
        'aria-valuetext': unknown ? `${progress.done}` : `${progress.percent}%`,
        'data-unknown': unknown ? 'true' : 'false',
      }, h('span', { style: { width: `${unknown ? 30 : progress.percent}%` } }))
    }

    /** The space list in its own memo boundary: the clock tick must not redraw 300 rows. */
    const SpaceList = React.memo(function SpaceList({
      rows, selected, running, disabled, label, onToggle, t,
    }) {
      const chosen = React.useMemo(() => new Set(selected), [selected])
      return h('div', { className: 'ckb-list', role: 'group', 'aria-label': label },
        rows.map(space => h('label', { key: space.key, className: 'ckb-item' },
          h('input', {
            type: 'checkbox',
            checked: chosen.has(space.key),
            disabled: running || disabled,
            onChange: () => onToggle(space.key),
          }),
          h('span', { className: 'ckb-key', title: space.key }, space.key),
          h('span', { className: 'ckb-name' }, space.name || space.key),
          space.messages
            ? h('span', { className: 'ckb-count' }, t('spaces.messages', { count: space.messages }))
            : space.pages ? h('span', { className: 'ckb-count' }, t('spaces.pages', { count: space.pages })) : null)))
    })

    // ---------------------------------------------------------------------
    // the section
    // ---------------------------------------------------------------------

    function Section(props) {
      const t = props.t || ((key, params) => {
        const dict = fallbackDictionary || {}
        const template = dict[key] || key
        return params
          ? String(template).replace(/\{(\w+)\}/g, (match, name) => (name in params ? String(params[name]) : match))
          : template
      })

      // registry
      const [list, setList] = React.useState([])
      const [defaultId, setDefaultId] = React.useState('')
      const [workspaces, setWorkspaces] = React.useState([])
      const [selectedId, setSelectedId] = React.useState('')
      // selected source
      const [state, setState] = React.useState(null)
      const [name, setName] = React.useState('')
      const [type, setType] = React.useState('confluence')
      const [source, setSource] = React.useState('api')
      const [auth, setAuth] = React.useState('bearer')
      const [baseUrl, setBaseUrl] = React.useState('')
      const [filePath, setFilePath] = React.useState('')
      const [vaultPath, setVaultPath] = React.useState('')
      const [gitUrl, setGitUrl] = React.useState('')
      const [gitRef, setGitRef] = React.useState('')
      const [gitSubdir, setGitSubdir] = React.useState('')
      const [jql, setJql] = React.useState('')
      // A source server with an expired or self-signed certificate: an explicit
      // choice, shown with its warning, not a silent fallback.
      const [insecure, setInsecure] = React.useState(false)
      // Rocket.Chat signs in with a personal access token and the id of the user
      // it belongs to; the id is stored with the source, the token is a secret.
      const [userId, setUserId] = React.useState('')
      const [token, setToken] = React.useState('')
      const [user, setUser] = React.useState('')
      const [password, setPassword] = React.useState('')
      const [spaces, setSpaces] = React.useState([])
      const [selected, setSelected] = React.useState([])
      const [spacesAll, setSpacesAll] = React.useState(false)
      const [filter, setFilter] = React.useState('')
      const [incrementalDays, setIncrementalDays] = React.useState(7)
      const [fullDays, setFullDays] = React.useState(30)
      const [job, setJob] = React.useState(null)
      const [busy, setBusy] = React.useState('')
      const [notice, setNotice] = React.useState(null)
      // The answer of the connection check, shown next to the button that asked:
      // a message at the top of the page is too far from the action to explain it.
      const [checkResult, setCheckResult] = React.useState(null)
      const [announce, setAnnounce] = React.useState('')
      const [clock, setClock] = React.useState(() => Date.now())
      const [loaded, setLoaded] = React.useState(false)
      const [loadError, setLoadError] = React.useState(null)
      const [failures, setFailures] = React.useState(0)
      const [importPath, setImportPath] = React.useState('')
      const [confirmAction, setConfirmAction] = React.useState('')
      const [exportOpen, setExportOpen] = React.useState(false)
      const [exportDir, setExportDir] = React.useState('')
      const [exportName, setExportName] = React.useState('')
      const [exportJob, setExportJob] = React.useState(null)
      const [exportConflict, setExportConflict] = React.useState(null)
      const [picking, setPicking] = React.useState(false)
      const [pickingVault, setPickingVault] = React.useState(false)
      const [createOpen, setCreateOpen] = React.useState(false)
      const [newName, setNewName] = React.useState('')
      const [newId, setNewId] = React.useState('')
      const importRef = React.useRef(null)
      const stopRef = React.useRef(null)

      const running = Boolean(job && job.state === 'running')
      const locale = currentLocale()
      const ids = {
        baseUrl: React.useId(), token: React.useId(), filePath: React.useId(),
        vaultPath: React.useId(), gitUrl: React.useId(), gitRef: React.useId(),
        gitSubdir: React.useId(),
        filter: React.useId(), incremental: React.useId(), full: React.useId(),
        source: React.useId(), title: React.useId(), auth: React.useId(),
        user: React.useId(), password: React.useId(), name: React.useId(),
        kind: React.useId(), jql: React.useId(), userId: React.useId(),
        pick: React.useId(), importPath: React.useId(),
        exportTitle: React.useId(), exportDir: React.useId(), exportName: React.useId(),
        createTitle: React.useId(), createName: React.useId(), createId: React.useId(),
        exportConflictTitle: React.useId(),
      }
      const selectedSource = list.find(row => row.id === selectedId)
      const sourcePath = `/sources/${encodeURIComponent(selectedId)}`

      const applySource = React.useCallback(data => {
        setState(data)
        setCheckResult(null)
        setName(data.name || '')
        setType(KINDS.includes(data.type) ? data.type : 'confluence')
        setSource(SOURCES.includes(data.source) ? data.source : 'api')
        // A vault folder has no credentials; a repository takes a token or a
        // login and password pair, whichever the source was saved with.
        setAuth(data.type === 'obsidian'
          ? (data.source === 'folder' ? 'bearer'
            : (AUTH_MODES.includes(data.auth) ? data.auth : 'bearer'))
          : (AUTH_MODES.includes(data.auth) ? data.auth : 'bearer'))
        setBaseUrl(data.baseUrl || '')
        setFilePath(data.filePath || '')
        setVaultPath(data.vaultPath || '')
        setGitUrl(data.gitUrl || '')
        setGitRef(data.gitRef || '')
        setGitSubdir(data.gitSubdir || '')
        setJql(data.jql || '')
        setInsecure(Boolean(data.insecure))
        setUserId(data.userId || '')
        setUser(data.basicUser || '')
        setPassword('')
        setToken('')
        setSelected(Array.isArray(data.spaces) ? data.spaces : [])
        setSpacesAll(Boolean(data.spacesAll))
        setIncrementalDays(data.schedule?.incrementalDays ?? 7)
        setFullDays(data.schedule?.fullDays ?? 30)
        if (data.job) setJob(data.job)
      }, [])

      const loadList = React.useCallback(async () => {
        const data = await call('/sources')
        setList(data.sources || [])
        setDefaultId(data.defaultId || '')
        setWorkspaces(data.workspaces || [])
        return data
      }, [])

      /** Suggested export path and the last export job of the selected source. */
      const loadExportInfo = React.useCallback(async (id) => {
        if (!id) {
          setExportOpen(false)
          setExportJob(null)
          return
        }
        try {
          const data = await call(`/sources/${encodeURIComponent(id)}/export`)
          setExportDir(data.directory || '')
          setExportName(data.fileName || '')
          setExportJob(data.job && data.job.state !== 'idle' ? data.job : null)
        } catch {
          /* the export panel simply starts empty; the dialog still asks */
        }
      }, [])

      /**
       * The containers of one source's server: spaces for Confluence, projects
       * for Jira.
       *
       * This list belongs to the source, not to the page: two sources are two
       * servers, and showing the previous one's spaces next to a new server is
       * how a selection from one wiki ends up saved into another. It is loaded
       * from the saved credentials so switching back does not require pressing
       * "Check connection" again; without credentials or with an unreachable
       * server the list stays empty and the hint under the picker explains it.
       */
      const containersFor = React.useRef('')
      const loadContainers = React.useCallback(async id => {
        if (!id) return
        containersFor.current = id
        try {
          const data = await call(`/sources/${encodeURIComponent(id)}/spaces`)
          if (containersFor.current !== id) return
          setSpaces(Array.isArray(data.spaces) ? data.spaces : [])
        } catch {
          if (containersFor.current !== id) return
          setSpaces([])
        }
      }, [])

      const loadSource = React.useCallback(async (id) => {
        if (!id) return
        applySource(await call(`/sources/${encodeURIComponent(id)}/state`))
        setExportOpen(false)
        await loadExportInfo(id)
        void loadContainers(id)
      }, [applySource, loadExportInfo, loadContainers])

      const boot = React.useCallback(async () => {
        try {
          const data = await loadList()
          const first = data.sources.find(row => row.id === data.defaultId) || data.sources[0]
          if (first) {
            setSelectedId(first.id)
            await loadSource(first.id)
          }
          setLoadError(null)
        } catch (error) {
          setLoadError(translateError(t, error))
          setFailures(count => count + 1)
        } finally {
          setLoaded(true)
        }
      }, [loadList, loadSource, t])

      React.useEffect(() => { void boot() }, [boot])

      // The Host half may still be starting (or being reinstalled) when this
      // page mounts. While the registry cannot be read, keep asking with
      // backoff instead of leaving a dead error panel.
      React.useEffect(() => {
        if (!loadError || failures === 0 || failures > 12) return undefined
        const timer = setTimeout(() => { void boot() }, 5000)
        return () => clearTimeout(timer)
      }, [loadError, failures, boot])

      // A notice belongs to the action that produced it; leave it long enough to
      // read, then let the next status take over.
      React.useEffect(() => {
        if (!notice) return undefined
        const timer = setTimeout(() => setNotice(null), NOTICE_MS)
        return () => clearTimeout(timer)
      }, [notice])

      // Poll the selected source's job while an import runs.
      React.useEffect(() => {
        if (!running || !selectedId) return undefined
        const timer = setInterval(async () => {
          setClock(Date.now())
          try {
            setJob(await call(`${sourcePath}/job`))
          } catch {
            /* a transient poll failure is not worth a banner */
          }
        }, 900)
        return () => clearInterval(timer)
      }, [running, selectedId, sourcePath])

      // Poll the export job while the archive is being packed.
      React.useEffect(() => {
        if (exportJob?.state !== 'running' || !selectedId) return undefined
        const timer = setInterval(async () => {
          try {
            setExportJob(await call(`${sourcePath}/export/job`))
          } catch {
            /* a transient poll failure is not worth a banner */
          }
        }, 700)
        return () => clearInterval(timer)
      }, [exportJob?.state, selectedId, sourcePath])

      // Announce the outcome once: the panel keeps the path visible anyway.
      React.useEffect(() => {
        if (!exportJob) return
        if (exportJob.state === 'done') {
          setAnnounce(t('base.exported', {
            path: exportJob.path,
            count: exportJob.articles ?? 0,
            size: formatBytes(exportJob.bytes ?? 0, t) || '',
          }))
        } else if (exportJob.state === 'cancelled') {
          setAnnounce(t('base.exportCancelled'))
        }
      }, [exportJob?.state])

      // Moving between Import and Stop replaces the focused node; hand focus to
      // the counterpart so the keyboard user never lands on <body>.
      React.useEffect(() => {
        if (!job) return
        const active = document.activeElement
        if (job.state === 'running') {
          if (active === importRef.current) stopRef.current?.focus()
        } else if (active === stopRef.current) {
          importRef.current?.focus()
        }
      }, [job?.state])

      // A finished run changes counts, the last-run panel and the locked fields;
      // without this refresh Export/Clear stay disabled and a just-frozen
      // location still looks editable until the page is reloaded. The form is
      // safe to replace: startImport saved it before the engine started.
      const settledJob = Boolean(job && job.state !== 'running' && job.state !== 'idle')
      React.useEffect(() => {
        if (!settledJob || !selectedId) return
        void loadSource(selectedId)
        void loadList()
      }, [settledJob, job?.finishedAt, selectedId])

      const run = async (action, task) => {
        setBusy(action)
        setNotice(null)
        try {
          await task()
        } catch (error) {
          setNotice({ tone: 'error', ...translateError(t, error) })
        } finally {
          setBusy('')
        }
      }

      const payload = () => ({
        name,
        type,
        source: type === 'jira' || type === 'rocketchat' ? 'api' : source,
        auth,
        baseUrl,
        filePath,
        vaultPath,
        gitUrl,
        gitRef,
        gitSubdir,
        jql,
        userId,
        insecure,
        spaces: selected,
        spacesAll,
        // The save route reads `schedule`; the flat names stay for older Hosts
        // and for the legacy /config shim.
        schedule: { incrementalDays, fullDays },
        incrementalDays,
        fullDays,
        locale,
      })

      const saveSettings = () => run('save', async () => {
        const data = await call(sourcePath, { method: 'POST', body: JSON.stringify(payload()) })
        applySource(data.source)
        await loadList()
        setNotice({ tone: 'ok', text: t('notice.saved') })
      })

      const saveCredential = () => run('credential', async () => {
        const answer = auth === 'bearer'
          ? await call(`${sourcePath}/token`, { method: 'POST', body: JSON.stringify({ token }) })
          : await call(`${sourcePath}/basic`, { method: 'POST', body: JSON.stringify({ user, password }) })
        setToken('')
        setPassword('')
        // Saving a secret updates only the credential flags. Reloading the whole
        // source here would discard every unsaved edit in the form — a new kind,
        // a repository address, a vault path — and the page would jump back to
        // the saved Confluence defaults right after "Save credentials".
        setState(previous => {
          if (!previous) return previous
          // One credential record per source, so saving one mode clears the
          // other flag: the page must not claim a token that the record no
          // longer holds.
          if (auth === 'bearer') {
            return {
              ...previous,
              tokenConfigured: Boolean(answer.tokenConfigured),
              basicConfigured: false,
              basicUser: '',
            }
          }
          return {
            ...previous,
            basicConfigured: Boolean(answer.basicConfigured),
            basicUser: String(answer.basicUser || user || ''),
            tokenConfigured: false,
          }
        })
        setNotice({
          tone: 'ok',
          text: auth === 'bearer'
            ? t('token.saved')
            : t('status.basicSaved', { user: answer.basicUser || user }),
        })
      })

      const deleteCredential = () => run('credential', async () => {
        await call(`${sourcePath}/${auth === 'bearer' ? 'token' : 'basic'}`, {
          method: 'POST',
          body: JSON.stringify(auth === 'bearer' ? { token: '' } : { user: '', password: '' }),
        })
        setToken('')
        setPassword('')
        // Same rule as saving: drop the flags, keep the form as the user left it.
        setState(previous => previous
          ? { ...previous, tokenConfigured: false, basicConfigured: false, basicUser: '' }
          : previous)
        setNotice({
          tone: 'ok',
          text: auth === 'bearer' ? t('token.deleted') : t('status.basicDeleted'),
        })
      })

      const checkSource = () => run('check', async () => {
        const obsidian = type === 'obsidian'
        const rocketchat = type === 'rocketchat'
        const remote = type === 'jira' || rocketchat || (type === 'confluence' && source === 'api')
        setCheckResult(null)
        try {
          // Only what the user typed travels. A stored secret is not in the form,
          // so its field is empty, and sending "" would read as "nothing saved".
          let body
          if (obsidian) {
            body = source === 'git'
              ? { source: 'git', type, auth, gitUrl, gitRef, gitSubdir }
              : { source: 'folder', type, vaultPath }
          } else {
            body = remote
              ? { source: 'api', type, auth, baseUrl, jql, insecure }
              : { source, type, filePath }
          }
          if (obsidian && source === 'git') {
            if (auth === 'bearer' && token.trim()) body.token = token.trim()
            if (auth === 'basic') {
              if (user.trim()) body.user = user.trim()
              if (password) body.password = password
            }
          }
          if (remote) {
            if (token.trim()) body.token = token.trim()
            if (user.trim()) body.user = user.trim()
            if (password) body.password = password
            // The user id is not a secret; it is the other half of the token pair.
            if (rocketchat) body.userId = userId.trim()
          }
          const data = await call(`${sourcePath}/test`, { method: 'POST', body: JSON.stringify(body) })
          setSpaces(data.spaces || [])
          const spacesCount = (data.spaces || []).length
          setCheckResult({
            tone: 'ok',
            text: obsidian
              ? (source === 'git'
                ? t('test.gitOk', {
                  branches: (data.branches || []).length,
                  tags: (data.tags || []).length,
                  ref: data.defaultRef || '',
                })
                : (spacesCount
                  ? t('test.vaultOk', { notes: data.notes || 0, spaces: spacesCount })
                  : t('test.vaultOkNoSpaces', { notes: data.notes || 0 })))
              : rocketchat
                ? (data.identity?.username
                  ? t('test.rcOkAs', { user: data.identity.username, count: spacesCount })
                  : t('test.rcOk', { count: spacesCount }))
                : remote
                  ? (data.identity?.username
                    ? t('test.connectionOkAs', { user: data.identity.username, count: spacesCount })
                    : t('test.connectionOk', { count: spacesCount }))
                  : (spacesCount
                    ? t('test.fileOk', {
                      pages: data.pages, spaces: spacesCount, size: formatBytes(data.bytes, t) || '—',
                    })
                    : t('test.fileOkNoSpaces', { pages: data.pages, size: formatBytes(data.bytes, t) || '—' })),
          })
        } catch (error) {
          // The answer belongs under the button that asked the question.
          setCheckResult({ tone: 'error', ...translateError(t, error) })
        }
      })

      const startImport = full => run('import', async () => {
        // Import what is on screen: the Host reads its saved profile, so the form
        // is committed first.
        await call(sourcePath, { method: 'POST', body: JSON.stringify(payload()) })
        const data = await call(`${sourcePath}/import`, {
          method: 'POST',
          body: JSON.stringify({ full, locale }),
        })
        setJob(data.job)
        setClock(Date.now())
      })

      const stopImport = () => run('stop', async () => {
        const data = await call(`${sourcePath}/cancel`, { method: 'POST', body: JSON.stringify({}) })
        setJob(data.job)
      })

      const openCreate = () => {
        setCreateOpen(true)
        setNewName('')
        setNewId('')
        setNotice(null)
      }

      const createSource = () => run('registry', async () => {
        const id = newId.trim().toLowerCase()
        if (!/^[a-z][a-z0-9-]*$/.test(id)) {
          setNotice({ tone: 'error', text: t('sources.badId') })
          return
        }
        const data = await call('/sources', {
          method: 'POST',
          body: JSON.stringify({ id, name: newName.trim() || id }),
        })
        setCreateOpen(false)
        const fresh = await loadList()
        setSelectedId(data.id)
        await loadSource(data.id)
        setNotice({
          tone: 'ok',
          text: t('sources.created', { name: fresh.sources.find(row => row.id === data.id)?.name || data.id }),
        })
      })

      const deleteSource = () => run('registry', async () => {
        await call(`${sourcePath}/delete`, { method: 'POST', body: JSON.stringify({}) })
        setConfirmAction('')
        const fresh = await loadList()
        const next = fresh.sources.find(row => row.id === fresh.defaultId) || fresh.sources[0]
        setSelectedId(next ? next.id : '')
        if (next) await loadSource(next.id)
        else setState(null)
        setNotice({ tone: 'ok', text: t('sources.deleted', { name: name || selectedId }) })
      })

      const clearBase = () => run('clear', async () => {
        const data = await call(`${sourcePath}/clear`, { method: 'POST', body: JSON.stringify({}) })
        setConfirmAction('')
        applySource(data.source)
        await loadList()
        setNotice({ tone: 'ok', text: t('notice.cleared') })
      })

      const openExport = () => run('exportPlan', async () => {
        const data = await call(`${sourcePath}/export`)
        setExportDir(data.directory || '')
        setExportName(data.fileName || '')
        if (data.job && data.job.state !== 'idle') setExportJob(data.job)
        setConfirmAction('')
        setExportConflict(null)
        setExportOpen(true)
      })

      const pickExportDir = () => run('pickFolder', async () => {
        setPicking(true)
        try {
          const data = await call('/pick-folder', { method: 'POST', body: JSON.stringify({}) })
          if (data.path) {
            setExportDir(data.path)
            setExportConflict(null)
          }
        } finally {
          setPicking(false)
        }
      })

      /** Pick the Obsidian folder: the same native dialog the export panel uses. */
      const pickVault = () => run('pickVault', async () => {
        setPickingVault(true)
        try {
          const data = await call('/pick-folder', { method: 'POST', body: JSON.stringify({}) })
          if (data.path) {
            setVaultPath(data.path)
            setSpaces([])
            setCheckResult(null)
          }
        } finally {
          setPickingVault(false)
        }
      })

      const startExportAction = (overwrite = false) => run('export', async () => {
        try {
          const data = await call(`${sourcePath}/export`, {
            method: 'POST',
            body: JSON.stringify({ directory: exportDir, fileName: exportName, overwrite }),
          })
          setExportJob(data.job)
          setExportOpen(false)
          setExportConflict(null)
        } catch (error) {
          // The target exists: ask before replacing it instead of failing.
          if (error?.code === 'error.exportExists') {
            setExportConflict({ fileName: exportName })
            return
          }
          throw error
        }
      })

      const confirmOverwrite = () => startExportAction(true)

      const cancelExportAction = () => run('exportCancel', async () => {
        const data = await call(`${sourcePath}/export/cancel`, {
          method: 'POST',
          body: JSON.stringify({}),
        })
        setExportJob(data.job)
      })

      const revealExport = () => run('reveal', async () => {
        await call(`${sourcePath}/export/reveal`, { method: 'POST', body: JSON.stringify({}) })
      })

      const importBaseArchive = () => run('importBase', async () => {
        const data = await call('/import-base', {
          method: 'POST',
          body: JSON.stringify({ filePath: importPath }),
        })
        setImportPath('')
        await loadList()
        setSelectedId(data.id)
        await loadSource(data.id)
        setNotice({
          tone: 'ok',
          text: t('notice.imported', { name: data.name || data.id, count: data.articles ?? 0 }),
        })
      })

      const makeDefault = () => run('registry', async () => {
        await call('/default', { method: 'POST', body: JSON.stringify({ id: selectedId }) })
        const fresh = await loadList()
        setDefaultId(fresh.defaultId)
        setNotice({ tone: 'ok', text: t('sources.defaultSet', { name }) })
      })

      const toggleWorkspaceSource = (workspaceId, sourceId, checked) => run('workspaces', async () => {
        const workspace = workspaces.find(row => row.id === workspaceId)
        const current = workspace?.sources || []
        const next = checked
          ? [...new Set([...current, sourceId])]
          : current.filter(id => id !== sourceId)
        const data = await call('/workspaces', {
          method: 'POST',
          body: JSON.stringify({ workspaceId, sources: next }),
        })
        setWorkspaces(data.workspaces || [])
        setNotice({ tone: 'ok', text: t('workspace.saved') })
      })

      const selectSource = id => {
        setSelectedId(id)
        // The picker belongs to the source that was selected a moment ago.
        setSpaces([])
        setFilter('')
        setCheckResult(null)
        setNotice(null)
        setConfirmAction('')
        void run('select', () => loadSource(id))
      }

      const toggleSpace = React.useCallback((key) => {
        setSelected(current => (current.includes(key)
          ? current.filter(item => item !== key)
          : [...current, key]))
      }, [])

      const filtered = React.useMemo(() => {
        const needle = filter.trim().toLowerCase()
        if (!needle) return spaces
        return spaces.filter(space =>
          String(space.key || '').toLowerCase().includes(needle)
          || String(space.name || '').toLowerCase().includes(needle))
      }, [spaces, filter])

      const selectAllFiltered = () => {
        const keys = filtered.map(space => space.key)
        const next = [...new Set([...selected, ...keys])]
        setSelected(next)
        setAnnounce(t('spaces.selected', { selected: next.length, total: spaces.length }))
      }

      const clearSelection = () => {
        setSelected([])
        setAnnounce(t('spaces.selectedOnly', { selected: 0 }))
      }

      if (!loaded) {
        return h('div', { className: 'ckb' },
          h('p', { className: 'ckb-hint' }, t('section.loading')))
      }
      /** Path + button for importing a portable base archive. */
      const importRow = extra => h('div', { className: 'ckb-row' },
        h('label', { className: 'ckb-sr', htmlFor: ids.importPath }, t('sources.importPath')),
        h('input', {
          id: ids.importPath, className: 'ckb-input ckb-grow', type: 'text', value: importPath,
          placeholder: t('sources.importPathPlaceholder'), autoComplete: 'off', spellCheck: false,
          disabled: Boolean(busy),
          onChange: event => setImportPath(event.target.value),
        }),
        h('button', {
          type: 'button', className: 'ckb-btn', ...extra,
          disabled: Boolean(busy) || !importPath.trim(), onClick: importBaseArchive,
        }, t('sources.importButton')))

      /** Name + id form: the id decides the folder, the routes and the credential slot. */
      const createDialog = () => (createOpen ? h('div', {
        className: 'ckb-dialog', role: 'dialog', 'aria-modal': 'false',
        'aria-labelledby': ids.createTitle,
        onKeyDown: event => {
          if (event.key === 'Escape') {
            event.stopPropagation()
            setCreateOpen(false)
          }
        },
      },
      h('h4', { id: ids.createTitle }, t('sources.createTitle')),
      h(Field, { id: ids.createName, label: t('sources.createName'), hint: t('sources.createNameHint') },
        h('input', {
          id: ids.createName, className: 'ckb-input', type: 'text', value: newName,
          autoComplete: 'off', autoFocus: true, disabled: Boolean(busy),
          'aria-describedby': `${ids.createName}-hint`,
          onChange: event => setNewName(event.target.value),
        })),
      h(Field, { id: ids.createId, label: t('sources.createId'), hint: t('sources.createIdHint') },
        h('input', {
          id: ids.createId, className: 'ckb-input', type: 'text', value: newId,
          autoComplete: 'off', spellCheck: false, placeholder: t('sources.createIdPlaceholder'),
          disabled: Boolean(busy),
          'aria-describedby': `${ids.createId}-hint`,
          onChange: event => setNewId(event.target.value.toLowerCase()),
          onKeyDown: event => {
            if (event.key === 'Enter') {
              event.preventDefault()
              createSource()
            }
          },
        })),
      h('div', { className: 'ckb-row' },
        h('button', {
          type: 'button', className: 'ckb-btn', 'data-kind': 'primary',
          disabled: Boolean(busy) || !/^[a-z][a-z0-9-]*$/.test(newId.trim()),
          onClick: createSource,
        }, t('sources.create')),
        h('button', {
          type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
          disabled: Boolean(busy), onClick: () => setCreateOpen(false),
        }, t('action.cancel'))))
        : null)
      const busyLabel = busy === 'check' ? t('test.checking')
        : busy === 'import' ? t('job.starting')
          : busy === 'importBase' ? t('sources.importing')
            : busy === 'export' ? t('base.exportStarting')
              : busy === 'exportCancel' ? t('base.exportCancelling')
                : busy === 'pickFolder' ? t('base.exportPicking')
                  : busy === 'clear' ? t('sources.clearing')
                    : busy === 'stop' ? t('job.stopping')
                      : busy === 'registry' ? t('sources.working') : ''
      if (!state) {
        if (list.length === 0 && !loadError) {
          return h('div', { className: 'ckb', role: 'region', 'aria-labelledby': ids.title },
            h('div', null,
              h('h2', { id: ids.title }, t('section.title')),
              h('p', { className: 'ckb-intro' }, t('sources.emptyIntro'))),
            notice
              ? h('div', {
                className: 'ckb-status', 'data-tone': notice.tone, role: 'status', 'aria-live': 'polite',
              },
              h('span', null, notice.text),
              notice.detail ? h('span', { className: 'ckb-detail' }, notice.detail) : null)
              : null,
            h('div', { className: 'ckb-block' },
              h('h3', { className: 'ckb-title' }, t('sources.title')),
              h('p', { className: 'ckb-hint' }, t('sources.emptyHint')),
              h('div', { className: 'ckb-row' },
                h('button', {
                  type: 'button', className: 'ckb-btn', 'data-kind': 'primary',
                  disabled: Boolean(busy), onClick: openCreate,
                }, t('sources.new'))),
              h('p', { className: 'ckb-hint' }, t('sources.importHint')),
              importRow(),
              createDialog()),
            busyLabel ? h('p', { className: 'ckb-hint', role: 'status', 'aria-live': 'polite' }, busyLabel) : null,
            h('style', null, CSS))
        }
        const failure = loadError || { text: t('section.loadFailed'), detail: '' }
        return h('div', { className: 'ckb' },
          h('h2', { id: ids.title }, t('section.title')),
          h('div', { className: 'ckb-status', 'data-tone': 'error', role: 'alert' },
            h('span', null, failure.text),
            failure.detail ? h('span', { className: 'ckb-detail' }, failure.detail) : null),
          h('button', {
            type: 'button', className: 'ckb-btn', onClick: () => { void boot() },
          }, t('action.reload')),
          h('style', null, CSS))
      }

      const storageLine = t('section.intro', {
        root: state.root || '—',
        count: state.articleCount ?? 0,
      })
      const selectedTotal = new Set(selected).size
      // A Jira or Rocket.Chat source is always a server source; an Obsidian source
      // is a folder or a repository, and both are local in the sense that they
      // have no server identity to sign in to.
      const obsidian = type === 'obsidian'
      const rocketchat = type === 'rocketchat'
      const folder = obsidian && source === 'folder'
      const git = obsidian && source === 'git'
      const remote = type === 'jira' || rocketchat || (type === 'confluence' && source === 'api')
      const kindLocked = Boolean(state.kindLocked)
      const locationLocked = obsidian && Boolean(state.locationLocked)
      const savedCredential = auth === 'bearer' ? Boolean(state.tokenConfigured) : Boolean(state.basicConfigured)
      // A Rocket.Chat token is useless without the user id it was issued for, and
      // that id is saved with the source rather than with the secret.
      const rcUser = userId.trim()
      const rcUserSaved = Boolean(rcUser)
      // Jira needs a scope of its own: a project selection or a query.
      const scoped = type === 'jira'
        ? (spacesAll || selectedTotal > 0 || Boolean(jql.trim()))
        : obsidian ? true : (spacesAll || selectedTotal > 0 || spaces.length === 0)
      const locationReady = remote ? Boolean(baseUrl.trim())
        : folder ? Boolean(vaultPath.trim())
          : git ? Boolean(gitUrl.trim())
            : Boolean(filePath.trim())
      const typedCredential = auth === 'bearer'
        ? Boolean(token.trim()) : Boolean(user.trim() && password)
      const canCheck = remote
        ? (locationReady && (savedCredential || typedCredential) && (!rocketchat || rcUserSaved))
        : locationReady
      // Why the check button is disabled, said where the button is.
      const cannotCheckBy = canCheck ? ''
        : remote
          ? (!baseUrl.trim() ? 'error.url.empty'
            : (rocketchat && !rcUserSaved) ? 'error.rcUserMissing'
              : (auth === 'bearer' ? 'error.tokenMissing' : 'error.basicMissing'))
          : folder ? 'error.vaultPathMissing'
            : git ? 'error.gitUrlEmpty'
              : 'error.filePathMissing'
      const canImport = running ? false : (remote
        ? Boolean(baseUrl.trim()) && savedCredential && scoped && (!rocketchat || rcUserSaved)
        : folder ? Boolean(vaultPath.trim()) && scoped
          : git ? Boolean(gitUrl.trim())
            : Boolean(filePath.trim()) && scoped)
      const blockedBy = canImport || running ? ''
        : remote
          ? (!baseUrl.trim() ? 'error.url.empty'
            : (rocketchat && !rcUserSaved) ? 'error.rcUserMissing'
              : !savedCredential ? (auth === 'bearer' ? 'error.tokenMissing' : 'error.basicMissing')
                : type === 'jira' ? 'error.noScope'
                  : rocketchat ? 'error.rcNoChannels' : 'error.noSpaces')
          : folder ? 'error.vaultPathMissing'
            : git ? 'error.gitUrlEmpty'
              : !filePath.trim() ? 'error.filePathMissing' : 'error.noSpaces'

      const progress = job?.progress || { done: 0, total: 0, space: '', percent: null }
      const jobLabel = !job || job.state === 'idle'
        ? t('job.idle')
        : job.state === 'running'
          ? (job.cancelling
            ? t('job.stopping')
            : (progress.total > 0
              ? t('job.running', { done: progress.done, total: progress.total })
              : t('job.runningUnknown', { done: progress.done })))
          : job.state === 'done' ? t('job.done')
            : job.state === 'cancelled' ? t('job.cancelled') : t('job.failed')
      const errorText = job?.error ? translateError(t, job.error) : null
      const phaseLabel = running && PHASES.includes(job?.phase) ? t(`phase.${job.phase}`) : ''
      const taskView = (() => {
        if (!job?.task) return null
        if (job.task.state === 'created') return { tone: 'ok', text: t('task.created') }
        if (job.task.state === 'updated') return { tone: 'ok', text: t('task.updated') }
        if (job.task.state === 'pending') return { tone: 'idle', text: t('task.pending') }
        switch (job.task.code) {
          case 'task.unavailable': return { tone: 'warn', text: t('task.unavailable') }
          case 'task.rejected': return { tone: 'warn', text: t('task.rejected') }
          case 'task.pauseRejected': return { tone: 'warn', text: t('task.pauseRejected') }
          default: return { tone: 'warn', text: t('task.failed') }
        }
      })()

      const elapsedRaw = running ? clock - Date.parse(job.startedAt || '') : (job?.durationMs || 0)
      const elapsed = Number.isFinite(elapsedRaw) ? Math.max(0, elapsedRaw) : 0

      return h('div', { className: 'ckb', role: 'region', 'aria-labelledby': ids.title, 'aria-busy': busy ? 'true' : 'false' },

        h('div', null,
          h('h2', { id: ids.title }, t('section.title')),
          h('p', { className: 'ckb-intro' }, storageLine)),

        // ---- action feedback, directly under the page heading -------------
        notice
          ? h('div', {
            className: 'ckb-status', 'data-tone': notice.tone, role: 'status', 'aria-live': 'polite',
          },
          h('span', null, notice.text),
          notice.detail ? h('span', { className: 'ckb-detail' }, notice.detail) : null)
          : h('div', { className: 'ckb-sr', role: 'status', 'aria-live': 'polite' }, announce),

        // ---- source list --------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('div', { className: 'ckb-inline' },
            h('h3', { className: 'ckb-title' }, t('sources.title')),
            h('span', { className: 'ckb-count' }, t('sources.count', { count: list.length }))),
          h('p', { className: 'ckb-hint' }, t('sources.hint')),
          h('label', { className: 'ckb-sr', htmlFor: ids.pick }, t('sources.title')),
          h('select', {
            id: ids.pick,
            className: 'ckb-input',
            value: selectedId,
            disabled: Boolean(busy) || running,
            onChange: event => selectSource(event.target.value),
          }, list.map(row => h('option', { key: row.id, value: row.id },
            `${row.name} · ${t(`type.${row.type || 'confluence'}`)} · ${t(`source.${row.source}`)} · `
            + `${t('sources.articles', { count: row.articleCount })}`
            + (row.id === defaultId ? ` · ${t('sources.defaultBadge')}` : '')))),
          h('div', { className: 'ckb-meta' },
            h('span', { className: 'ckb-key', title: state.root }, state.id),
            state.isDefault ? h('span', { className: 'ckb-badge' }, t('sources.defaultBadge')) : null,
            h('span', null, state.root)),
          h('div', { className: 'ckb-row' },
            h('button', {
              type: 'button', className: 'ckb-btn', disabled: Boolean(busy) || running,
              onClick: openCreate,
            }, t('sources.new')),
            h('button', {
              type: 'button', className: 'ckb-btn', disabled: Boolean(busy) || running,
              onClick: makeDefault,
            }, t('sources.makeDefault')),
            confirmAction === 'delete'
              ? [
                h('button', {
                  key: 'yes', type: 'button', className: 'ckb-btn', 'data-kind': 'danger',
                  disabled: Boolean(busy) || running, onClick: deleteSource,
                }, t('sources.deleteYes')),
                h('button', {
                  key: 'no', type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                  disabled: Boolean(busy), onClick: () => setConfirmAction(''),
                }, t('action.cancel')),
              ]
              : h('button', {
                key: 'delete', type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                disabled: Boolean(busy) || running,
                onClick: () => setConfirmAction('delete'),
              }, t('sources.delete'))),
          confirmAction === 'delete'
            ? h('p', { className: 'ckb-hint ckb-danger' }, t('sources.deleteHint'))
            : null,
          h('p', { className: 'ckb-hint' }, t('sources.importHint')),
          importRow(),
          createDialog()),
        busyLabel ? h('p', { className: 'ckb-hint', role: 'status', 'aria-live': 'polite' }, busyLabel) : null,

        // ---- one source ---------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('sources.editor', { name: name || selectedId })),
          h(Field, { id: ids.name, label: t('field.name'), hint: t('field.nameHint') },
            h('input', {
              id: ids.name, className: 'ckb-input', type: 'text', value: name,
              placeholder: t('field.namePlaceholder'), autoComplete: 'off', disabled: running,
              'aria-describedby': `${ids.name}-hint`,
              onChange: event => setName(event.target.value),
            })),

          h('fieldset', { className: 'ckb-block', style: { border: 0, padding: 0, margin: 0 } },
            h('legend', { className: 'ckb-title', style: { padding: 0 } }, t('type.legend')),
            h('div', { className: 'ckb-choices' },
              KINDS.map(value => h('label', { key: value, className: 'ckb-choice', htmlFor: `${ids.kind}-${value}` },
                h('input', {
                  id: `${ids.kind}-${value}`, type: 'radio', name: ids.kind, value,
                  checked: type === value, disabled: running || Boolean(busy) || kindLocked,
                  onChange: () => {
                    setType(value)
                    // The transport and the containers belong to the kind.
                    if (value === 'jira') setSource('api')
                    else if (value === 'obsidian') {
                      setSource('folder')
                      setAuth('bearer')
                      // A vault with no subfolders is imported whole; a fresh
                      // Obsidian source starts that way until folders are picked.
                      setSpacesAll(true)
                    } else if (value === 'rocketchat') {
                      // Rocket.Chat has one transport and one way in: a personal
                      // access token. Channels are a choice, never "whatever".
                      setSource('api')
                      setAuth('bearer')
                      setSpacesAll(false)
                    } else setSource('api')
                    setSpaces([])
                    setSelected([])
                    setFilter('')
                    setCheckResult(null)
                  },
                }),
                t(`type.${value}`)))),
            h('p', { className: 'ckb-hint' },
              (kindLocked ? `${t('type.locked')} ` : '')
              + t(type === 'jira' ? 'type.jiraHint'
                : type === 'obsidian' ? 'type.obsidianHint'
                  : type === 'rocketchat' ? 'type.rocketchatHint' : 'type.confluenceHint'))),

          type === 'jira' || type === 'rocketchat' ? null : h('fieldset', { className: 'ckb-block', style: { border: 0, padding: 0, margin: 0 } },
            h('legend', { className: 'ckb-title', style: { padding: 0 } }, t('source.legend')),
            h('div', { className: 'ckb-choices' },
              (TYPE_SOURCES[type] || SOURCES).map(value => h('label', { key: value, className: 'ckb-choice', htmlFor: `${ids.source}-${value}` },
                h('input', {
                  id: `${ids.source}-${value}`, type: 'radio', name: ids.source, value,
                  checked: source === value, disabled: running || Boolean(busy),
                  onChange: () => {
                    setSource(value)
                    setSpaces([])
                    setSelected([])
                    setCheckResult(null)
                  },
                }),
                t(`source.${value}`)))),
            h('p', { className: 'ckb-hint' }, t(`source.${source}Hint`))),

          h('div', { className: 'ckb-panel' },
            obsidian
              ? (folder ? [
                h(Field, {
                  key: 'vault',
                  id: ids.vaultPath,
                  label: t('field.vaultPath'),
                  hint: locationLocked
                    ? (state.imported ? t('field.locationImported') : t('field.locationLocked'))
                    : t('field.vaultPathHint'),
                },
                h('div', { className: 'ckb-row' },
                  h('input', {
                    id: ids.vaultPath, className: 'ckb-input ckb-grow', type: 'text', value: vaultPath,
                    placeholder: t('field.vaultPathPlaceholder'),
                    autoComplete: 'off', spellCheck: false, disabled: running,
                    readOnly: locationLocked,
                    'aria-describedby': `${ids.vaultPath}-hint`,
                    onChange: event => {
                      setVaultPath(event.target.value)
                      // Another folder holds other top-level folders: the list on
                      // screen describes the previous one.
                      if (spaces.length) setSpaces([])
                      setCheckResult(null)
                    },
                  }),
                  h('button', {
                    type: 'button', className: 'ckb-btn',
                    disabled: running || pickingVault || locationLocked,
                    onClick: pickVault,
                  }, pickingVault ? t('field.picking') : t('field.browse')))),
              ] : [
                h(Field, {
                  key: 'gitUrl',
                  id: ids.gitUrl,
                  label: t('field.gitUrl'),
                  hint: locationLocked
                    ? (state.imported ? t('field.locationImported') : t('field.locationLocked'))
                    : t('field.gitUrlHint'),
                },
                h('input', {
                  id: ids.gitUrl, className: 'ckb-input', type: 'text', value: gitUrl,
                  placeholder: t('field.gitUrlPlaceholder'),
                  autoComplete: 'off', spellCheck: false, disabled: running,
                  readOnly: locationLocked,
                  'aria-describedby': `${ids.gitUrl}-hint`,
                  onChange: event => {
                    setGitUrl(event.target.value)
                    setCheckResult(null)
                  },
                })),
                /^http:\/\//i.test(gitUrl.trim())
                  ? h('p', { className: 'ckb-hint ckb-danger' }, t('field.gitHttpInsecure'))
                  : null,
                h(Field, {
                  key: 'gitRef', id: ids.gitRef, label: t('field.gitRef'), hint: t('field.gitRefHint'),
                },
                h('input', {
                  id: ids.gitRef, className: 'ckb-input', type: 'text', value: gitRef,
                  placeholder: t('field.gitRefPlaceholder'),
                  autoComplete: 'off', spellCheck: false, disabled: running, readOnly: locationLocked,
                  'aria-describedby': `${ids.gitRef}-hint`,
                  onChange: event => {
                    setGitRef(event.target.value)
                    setCheckResult(null)
                  },
                })),
                h(Field, {
                  key: 'gitSubdir', id: ids.gitSubdir, label: t('field.gitSubdir'),
                  hint: t('field.gitSubdirHint'),
                },
                h('input', {
                  id: ids.gitSubdir, className: 'ckb-input', type: 'text', value: gitSubdir,
                  placeholder: t('field.gitSubdirPlaceholder'),
                  autoComplete: 'off', spellCheck: false, disabled: running, readOnly: locationLocked,
                  'aria-describedby': `${ids.gitSubdir}-hint`,
                  onChange: event => {
                    setGitSubdir(event.target.value)
                    setCheckResult(null)
                  },
                })),
                h('fieldset', { key: 'gitAuth', className: 'ckb-field', style: { border: 0, margin: 0 } },
                  h('legend', { className: 'ckb-label', style: { padding: 0 } }, t('auth.legend')),
                  h('div', { className: 'ckb-choices' },
                    AUTH_MODES.map(mode => h('label', { key: mode, className: 'ckb-choice', htmlFor: `${ids.auth}-${mode}` },
                      h('input', {
                        id: `${ids.auth}-${mode}`, type: 'radio', name: ids.auth, value: mode,
                        checked: auth === mode, disabled: running || Boolean(busy),
                        onChange: () => {
                          setAuth(mode)
                          setCheckResult(null)
                        },
                      }),
                      t(`auth.${mode}`)))),
                  h('p', { className: 'ckb-hint' },
                    t(auth === 'bearer' ? 'auth.gitBearerHint' : 'auth.gitBasicHint'))),
                auth === 'bearer'
                  ? h(Field, {
                    key: 'gitToken', id: ids.token, label: t('field.token'),
                    hint: t('field.gitTokenHint'),
                  },
                  h('div', { className: 'ckb-row' },
                    h('input', {
                      id: ids.token, className: 'ckb-input ckb-grow', type: 'password',
                      value: token, autoComplete: 'off',
                      placeholder: state.tokenConfigured ? t('field.tokenStored') : t('field.tokenEmpty'),
                      disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                      'aria-describedby': `${ids.token}-hint`,
                      onChange: event => {
                        setToken(event.target.value)
                        setCheckResult(null)
                      },
                    }),
                    h('button', {
                      type: 'button', className: 'ckb-btn', onClick: saveCredential,
                      disabled: running || busy === 'credential' || !token.trim() || state.credentialsAvailable === false,
                    }, t('field.tokenSave')),
                    h('button', {
                      type: 'button', className: 'ckb-btn', 'data-kind': 'quiet', onClick: deleteCredential,
                      disabled: running || busy === 'credential' || !state.tokenConfigured || state.credentialsAvailable === false,
                    }, t('field.tokenDelete'))),
                  state.credentialsAvailable === false ? t('error.credentials') : null)
                  : h(Field, {
                    key: 'gitBasic', id: ids.user, label: t('field.user'), hint: t('field.passwordHint'),
                  },
                  h('div', { className: 'ckb-row' },
                    h('input', {
                      id: ids.user, className: 'ckb-input ckb-grow', type: 'text',
                      value: user, autoComplete: 'username', spellCheck: false,
                      placeholder: state.basicUser || t('field.userPlaceholder'),
                      disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                      'aria-describedby': `${ids.user}-hint`,
                      onChange: event => {
                        setUser(event.target.value)
                        setCheckResult(null)
                      },
                    }),
                    h('input', {
                      id: ids.password, className: 'ckb-input ckb-grow', type: 'password',
                      value: password, autoComplete: 'current-password',
                      placeholder: state.basicConfigured ? t('field.passwordStored') : t('field.password'),
                      disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                      'aria-label': t('field.password'),
                      onChange: event => {
                        setPassword(event.target.value)
                        setCheckResult(null)
                      },
                    }),
                    h('button', {
                      type: 'button', className: 'ckb-btn', onClick: saveCredential,
                      disabled: running || busy === 'credential' || !user.trim() || !password
                        || state.credentialsAvailable === false,
                    }, t('action.saveCredentials')),
                    h('button', {
                      type: 'button', className: 'ckb-btn', 'data-kind': 'quiet', onClick: deleteCredential,
                      disabled: running || busy === 'credential' || !state.basicConfigured || state.credentialsAvailable === false,
                    }, t('action.deleteCredentials'))),
                  state.credentialsAvailable === false ? t('error.credentials') : null),
              ])
              : remote ? [
              h(Field, {
                key: 'url',
                id: ids.baseUrl,
                label: t('field.baseUrl'),
                hint: state.urlLocked
                  ? (state.imported ? t('field.baseUrlImported') : t('field.baseUrlLocked'))
                  : t(rocketchat ? 'field.rcBaseUrlHint' : 'field.baseUrlHint'),
              },
              h('input', {
                id: ids.baseUrl, className: 'ckb-input', type: 'url', inputMode: 'url',
                value: baseUrl,
                placeholder: t(rocketchat ? 'field.rcBaseUrlPlaceholder' : 'field.baseUrlPlaceholder'),
                autoComplete: 'off', spellCheck: false, disabled: running,
                readOnly: Boolean(state.urlLocked),
                'aria-describedby': `${ids.baseUrl}-hint`,
                onChange: event => {
                  setBaseUrl(event.target.value)
                  // A different address is a different server: its spaces or
                  // projects are not the ones on screen.
                  if (spaces.length) setSpaces([])
                  setCheckResult(null)
                },
              })),
              h('div', { key: 'insecure', className: 'ckb-field' },
                h('label', { className: 'ckb-choice' },
                  h('input', {
                    type: 'checkbox', checked: insecure, disabled: running,
                    onChange: event => {
                      setInsecure(event.target.checked)
                      setCheckResult(null)
                    },
                  }),
                  t('field.insecure')),
                h('p', { className: 'ckb-hint' + (insecure ? ' ckb-danger' : '') },
                  t(insecure ? 'field.insecureOn' : 'field.insecureHint'))),
              rocketchat
                ? [
                  h(Field, {
                    key: 'rcUser',
                    id: ids.userId,
                    label: t('field.rcUser'),
                    hint: t('field.rcUserHint'),
                  },
                  h('div', { className: 'ckb-row' },
                    h('input', {
                      id: ids.userId, className: 'ckb-input ckb-grow', type: 'text',
                      value: userId, autoComplete: 'off', spellCheck: false,
                      placeholder: t('field.rcUserPlaceholder'),
                      disabled: running, 'aria-describedby': `${ids.userId}-hint`,
                      onChange: event => {
                        setUserId(event.target.value)
                        setCheckResult(null)
                      },
                    }))),
                  h(Field, {
                    key: 'rcToken', id: ids.token, label: t('field.token'),
                    hint: t('field.rcTokenHint'),
                  },
                  h('div', { className: 'ckb-row' },
                    h('input', {
                      id: ids.token, className: 'ckb-input ckb-grow', type: 'password',
                      value: token, autoComplete: 'off',
                      placeholder: state.tokenConfigured ? t('field.tokenStored') : t('field.tokenEmpty'),
                      disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                      'aria-describedby': `${ids.token}-hint`,
                      onChange: event => {
                        setToken(event.target.value)
                        setCheckResult(null)
                      },
                    }),
                    h('button', {
                      type: 'button', className: 'ckb-btn', onClick: saveCredential,
                      disabled: running || busy === 'credential' || !token.trim() || state.credentialsAvailable === false,
                    }, t('field.tokenSave')),
                    h('button', {
                      type: 'button', className: 'ckb-btn', 'data-kind': 'quiet', onClick: deleteCredential,
                      disabled: running || busy === 'credential' || !state.tokenConfigured || state.credentialsAvailable === false,
                    }, t('field.tokenDelete'))),
                  state.credentialsAvailable === false ? t('error.credentials') : null),
                ]
                : [
                  h('fieldset', { key: 'auth', className: 'ckb-field', style: { border: 0, margin: 0 } },
                    h('legend', { className: 'ckb-label', style: { padding: 0 } }, t('auth.legend')),
                    h('div', { className: 'ckb-choices' },
                      AUTH_MODES.map(mode => h('label', { key: mode, className: 'ckb-choice', htmlFor: `${ids.auth}-${mode}` },
                        h('input', {
                          id: `${ids.auth}-${mode}`, type: 'radio', name: ids.auth, value: mode,
                          checked: auth === mode, disabled: running || Boolean(busy),
                          onChange: () => {
                            setAuth(mode)
                            setCheckResult(null)
                          },
                        }),
                        t(`auth.${mode}`)))),
                    h('p', { className: 'ckb-hint' }, t(auth === 'bearer' ? 'auth.bearerHint' : 'auth.basicHint'))),

                  auth === 'bearer'
                    ? h(Field, { key: 'token', id: ids.token, label: t('field.token'), hint: t('field.tokenHint') },
                      h('div', { className: 'ckb-row' },
                        h('input', {
                          id: ids.token, className: 'ckb-input ckb-grow', type: 'password',
                          value: token, autoComplete: 'off',
                          placeholder: state.tokenConfigured ? t('field.tokenStored') : t('field.tokenEmpty'),
                          disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                          'aria-describedby': `${ids.token}-hint`,
                          onChange: event => {
                            setToken(event.target.value)
                            setCheckResult(null)
                          },
                        }),
                        h('button', {
                          type: 'button', className: 'ckb-btn', onClick: saveCredential,
                          disabled: running || busy === 'credential' || !token.trim() || state.credentialsAvailable === false,
                        }, t('field.tokenSave')),
                        h('button', {
                          type: 'button', className: 'ckb-btn', 'data-kind': 'quiet', onClick: deleteCredential,
                          disabled: running || busy === 'credential' || !state.tokenConfigured || state.credentialsAvailable === false,
                        }, t('field.tokenDelete'))),
                      state.credentialsAvailable === false ? t('error.credentials') : null)
                    : h(Field, { key: 'basic', id: ids.user, label: t('field.user'), hint: t('field.passwordHint') },
                      h('div', { className: 'ckb-row' },
                        h('input', {
                          id: ids.user, className: 'ckb-input ckb-grow', type: 'text',
                          value: user, autoComplete: 'username', spellCheck: false,
                          placeholder: state.basicUser || t('field.userPlaceholder'),
                          disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                          'aria-describedby': `${ids.user}-hint`,
                          onChange: event => {
                            setUser(event.target.value)
                            setCheckResult(null)
                          },
                        }),
                        h('input', {
                          id: ids.password, className: 'ckb-input ckb-grow', type: 'password',
                          value: password, autoComplete: 'current-password',
                          placeholder: state.basicConfigured ? t('field.passwordStored') : t('field.password'),
                          disabled: running || busy === 'credential' || state.credentialsAvailable === false,
                          'aria-label': t('field.password'),
                          onChange: event => {
                            setPassword(event.target.value)
                            setCheckResult(null)
                          },
                        }),
                        h('button', {
                          type: 'button', className: 'ckb-btn', onClick: saveCredential,
                          disabled: running || busy === 'credential' || !user.trim() || !password
                            || state.credentialsAvailable === false,
                        }, t('action.saveCredentials')),
                        h('button', {
                          type: 'button', className: 'ckb-btn', 'data-kind': 'quiet', onClick: deleteCredential,
                          disabled: running || busy === 'credential' || !state.basicConfigured || state.credentialsAvailable === false,
                        }, t('action.deleteCredentials'))),
                      state.credentialsAvailable === false ? t('error.credentials') : null),
                ],
              type === 'jira'
                ? h(Field, { key: 'jql', id: ids.jql, label: t('field.jql'), hint: t('field.jqlHint') },
                  h('input', {
                    id: ids.jql, className: 'ckb-input', type: 'text', value: jql,
                    placeholder: t('field.jqlPlaceholder'), autoComplete: 'off', spellCheck: false,
                    disabled: running, 'aria-describedby': `${ids.jql}-hint`,
                    onChange: event => setJql(event.target.value),
                  }))
                : null
            ] : [
              h(Field, { key: 'file', id: ids.filePath, label: t('field.filePath'), hint: t('field.filePathHint') },
                h('input', {
                  id: ids.filePath, className: 'ckb-input', type: 'text', value: filePath,
                  placeholder: t('field.filePathPlaceholder'),
                  autoComplete: 'off', spellCheck: false, disabled: running,
                  'aria-describedby': `${ids.filePath}-hint`,
                  onChange: event => {
                    setFilePath(event.target.value)
                    // Another archive carries other spaces; the checked list is
                    // about the file that was inspected, not this one.
                    if (spaces.length) setSpaces([])
                    setCheckResult(null)
                  },
                }))
            ]),

          h('div', { className: 'ckb-row' },
            h('button', {
              type: 'button', className: 'ckb-btn', disabled: Boolean(busy) || running || !canCheck,
              onClick: checkSource,
            }, remote ? t('action.checkConnection')
              : folder ? t('action.checkFolder')
                : git ? t('action.checkGit') : t('action.checkFile')),
            h('button', {
              type: 'button', className: 'ckb-btn', disabled: Boolean(busy) || running,
              onClick: saveSettings,
            }, t('action.save'))),

          // The answer stands under the button that asked for it: success, a
          // refusal, or the reason the button is disabled at all.
          checkResult
            ? h('div', {
              className: 'ckb-status',
              'data-tone': checkResult.tone,
              role: checkResult.tone === 'error' ? 'alert' : 'status',
              'aria-live': 'polite',
            },
            h('span', null, checkResult.text),
            checkResult.detail ? h('span', { className: 'ckb-detail' }, checkResult.detail) : null)
            : (cannotCheckBy ? h('p', { className: 'ckb-hint' }, t(cannotCheckBy)) : null)),

        // ---- spaces -------------------------------------------------------
        git
          ? h('div', { className: 'ckb-block' },
            h('h3', { className: 'ckb-title' }, t('spaces.titleVault')),
            h('p', { className: 'ckb-hint' }, t('spaces.gitAllHint')))
          : h('div', { className: 'ckb-block' },
            h('div', { className: 'ckb-inline' },
              h('h3', { className: 'ckb-title' }, t(type === 'jira' ? 'spaces.titleJira'
                : rocketchat ? 'spaces.titleChannels'
                  : folder ? 'spaces.titleVault' : 'spaces.title')),
              h('span', { className: 'ckb-count' }, spaces.length
                ? t('spaces.selected', { selected: selectedTotal, total: spaces.length })
                : t('spaces.selectedOnly', { selected: selectedTotal }))),
            h('label', { className: 'ckb-choice' },
              h('input', {
                type: 'checkbox', checked: spacesAll, disabled: running,
                onChange: event => setSpacesAll(event.target.checked),
              }),
              t(type === 'jira' ? 'spaces.allJira'
                : rocketchat ? 'spaces.allChannels'
                  : folder ? 'spaces.allVault' : 'spaces.all')),
            spacesAll
              ? h('p', { className: 'ckb-hint' }, t(type === 'jira' ? 'spaces.allHintJira'
                : rocketchat ? 'spaces.allHintChannels'
                  : folder ? 'spaces.allHintVault' : 'spaces.allHint'))
              : null,
            !remote && spaces.length === 0
              ? h('p', { className: 'ckb-hint' }, t(folder ? 'spaces.vaultNoFolders' : 'spaces.fileAllHint'))
              : null,

            h('div', { className: 'ckb-row' },
              h('label', { className: 'ckb-sr', htmlFor: ids.filter }, t('spaces.filter')),
              h('input', {
                id: ids.filter, className: 'ckb-input ckb-grow', type: 'search',
                value: filter, placeholder: t('spaces.filter'), 'aria-label': t('spaces.filter'),
                disabled: spaces.length === 0,
                onChange: event => setFilter(event.target.value),
              }),
              h('button', {
                type: 'button', className: 'ckb-btn',
                disabled: spaces.length === 0 || running || filtered.length === 0,
                onClick: selectAllFiltered,
              }, t('spaces.selectAll')),
              h('button', {
                type: 'button', className: 'ckb-btn',
                disabled: selectedTotal === 0 || running, onClick: clearSelection,
              }, t('spaces.clear'))),

            spaces.length === 0
              ? (!remote ? null : h('p', { className: 'ckb-hint' }, t(type === 'jira' ? 'spaces.emptyJira'
                : rocketchat ? 'spaces.emptyChannels' : 'spaces.emptyBoth')))
              : filtered.length === 0
                ? h('p', { className: 'ckb-hint' }, t('spaces.filteredEmpty'))
                : h(SpaceList, {
                  rows: filtered,
                  selected,
                  running,
                  disabled: spacesAll,
                  label: t('aria.spaces'),
                  onToggle: toggleSpace,
                  t,
                })),

        // ---- schedule -----------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('schedule.title')),
          h('p', { className: 'ckb-hint' }, t('schedule.hint')),
          obsidian
            ? h('p', { className: 'ckb-hint' }, t('schedule.vaultHint'))
            : rocketchat
              ? h('p', { className: 'ckb-hint' }, t('schedule.chatHint'))
              : (!remote ? h('p', { className: 'ckb-hint' }, t('schedule.fileHint')) : null),
          h('div', { className: 'ckb-row' },
            h('label', { className: 'ckb-choice', htmlFor: ids.incremental },
              t(obsidian ? 'schedule.everyDays' : 'schedule.incremental')),
            h('input', {
              id: ids.incremental, className: 'ckb-input ckb-num', type: 'number', min: 1, max: 3650,
              value: incrementalDays, disabled: running,
              onChange: event => setIncrementalDays(Number(event.target.value) || 7),
            })),
          obsidian ? null : h('div', { className: 'ckb-row' },
            h('label', { className: 'ckb-choice', htmlFor: ids.full }, t('schedule.full')),
            h('input', {
              id: ids.full, className: 'ckb-input ckb-num', type: 'number', min: 1, max: 3650,
              value: fullDays, disabled: running,
              onChange: event => setFullDays(Number(event.target.value) || 30),
            })),
          h('p', { className: 'ckb-hint' }, state.nextRun
            ? t('schedule.dueNow', { mode: t(`mode.${state.nextRun}`) })
            : t('schedule.nothingDue'))),

        // ---- import -------------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('job.title')),
          h('div', { className: 'ckb-row' },
            h('button', {
              ref: importRef,
              type: 'button', className: 'ckb-btn', 'data-kind': 'primary',
              disabled: !canImport || Boolean(busy),
              onClick: () => startImport(false),
            }, remote ? t('action.importIncremental')
              : obsidian ? t('action.importVault') : t('action.importFile')),
            remote
              ? h('button', {
                type: 'button', className: 'ckb-btn',
                disabled: !canImport || Boolean(busy), onClick: () => startImport(true),
              }, t('action.importFull'))
              : null,
            running
              ? h('button', {
                ref: stopRef,
                type: 'button', className: 'ckb-btn', onClick: stopImport, disabled: busy === 'stop',
              }, t('action.stop'))
              : null),
          blockedBy ? h('p', { className: 'ckb-hint' }, t(blockedBy)) : null,

          h('div', { className: 'ckb-progress-head' },
            h('span', { className: 'ckb-progress-num' }, jobLabel),
            phaseLabel ? h('span', { className: 'ckb-hint' }, phaseLabel) : null,
            running && progress.space
              ? h('span', { className: 'ckb-hint' }, t('job.space', { space: progress.space }))
              : null,
            job?.startedAt
              ? h('span', { className: 'ckb-hint' }, t('job.elapsed', { duration: formatDuration(elapsed, t) }))
              : null),
          running || progress.total > 0
            ? h(Bar, { progress, label: t('aria.progress') })
            : null,
          running ? h('p', { className: 'ckb-hint' }, progress.total > 0
            ? t('job.running', { done: progress.done, total: progress.total })
            : t('job.runningUnknown', { done: progress.done })) : null,

          errorText || taskView
            ? h('div', {
              className: 'ckb-status',
              'data-tone': errorText ? 'error' : taskView.tone,
              role: 'status', 'aria-live': 'polite',
            },
            errorText ? h('span', null, errorText.text) : null,
            errorText && errorText.detail ? h('span', { className: 'ckb-detail' }, errorText.detail) : null,
            taskView ? h('span', null, taskView.text) : null,
            job?.task?.code === 'task.failed' && job?.task?.detail
              ? h('span', { className: 'ckb-detail' }, job.task.detail)
              : null)
            : null,

          job?.stats
            ? h('p', { className: 'ckb-hint' }, t('last.counts', {
              added: job.stats.added, changed: job.stats.changed,
              deprecated: job.stats.deprecated, skipped: job.stats.skipped,
            }))
            : null),

        // ---- last run -----------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('last.title')),
          state.lastRun
            ? h('div', { className: 'ckb-meta' },
              h('span', null, t('last.line', {
                when: formatDateTime(state.lastRun.finishedAt, locale),
                mode: t(`mode.${state.lastRun.mode || 'full'}`),
                state: t(`state.${state.lastRun.state || 'done'}`),
              })),
              state.lastRun.stats
                ? h('span', null, t('last.counts', {
                  added: state.lastRun.stats.added, changed: state.lastRun.stats.changed,
                  deprecated: state.lastRun.stats.deprecated, skipped: state.lastRun.stats.skipped,
                }))
                : null,
              state.lastRun.error
                ? h('span', { className: 'ckb-status', 'data-tone': 'error' },
                  t('last.error', { error: translateError(t, state.lastRun.error).text }))
                : null)
            : h('p', { className: 'ckb-hint' }, t('last.none')),
          state.lastRun
            ? h('p', { className: 'ckb-hint' }, state.taskId
              ? t('last.taskSaved', { title: t('task.title', {
                source: name || selectedId,
                date: formatDateTime(state.lastRun.finishedAt, locale),
              }) })
              : t('last.taskMissing'))
            : null),

        // ---- workspaces ---------------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('workspace.title')),
          h('p', { className: 'ckb-hint' }, t('workspace.hint')),
          h('p', { className: 'ckb-hint' }, t('workspace.defaultHint', {
            name: list.find(row => row.id === defaultId)?.name || defaultId,
          })),
          workspaces.length === 0
            ? h('p', { className: 'ckb-hint' }, t('workspace.empty'))
            : workspaces.map(workspace => h('div', { key: workspace.id, className: 'ckb-ws' },
              h('div', { className: 'ckb-grow' },
                h('div', { className: 'ckb-name' }, workspace.title),
                h('div', { className: 'ckb-ws-path' }, workspace.path)),
              h('div', { className: 'ckb-row' },
                list.map(row => h('label', { key: row.id, className: 'ckb-choice' },
                  h('input', {
                    type: 'checkbox',
                    checked: (workspace.sources || []).includes(row.id),
                    disabled: Boolean(busy) || running,
                    onChange: event => toggleWorkspaceSource(workspace.id, row.id, event.target.checked),
                  }),
                  row.name)))))),

        // ---- the base itself ----------------------------------------------
        h('div', { className: 'ckb-block' },
          h('h3', { className: 'ckb-title' }, t('base.title')),
          h('p', { className: 'ckb-hint' }, t('base.count', { count: state.articleCount ?? 0 })),

          exportOpen
            ? h('div', {
              className: 'ckb-dialog',
              role: 'group',
              'aria-labelledby': ids.exportTitle,
              onKeyDown: event => {
                if (event.key === 'Escape') {
                  event.stopPropagation()
                  setExportOpen(false)
                  setExportConflict(null)
                }
              },
            },
            h('h4', { id: ids.exportTitle }, t('base.exportTitle')),
            h(Field, {
              id: ids.exportDir, label: t('base.exportFolder'), hint: t('base.exportFolderHint'),
            },
            h('div', { className: 'ckb-row' },
              h('input', {
                id: ids.exportDir, className: 'ckb-input ckb-grow', type: 'text', value: exportDir,
                autoComplete: 'off', spellCheck: false, disabled: Boolean(busy) || picking,
                'aria-describedby': `${ids.exportDir}-hint`,
                onChange: event => {
                  setExportDir(event.target.value)
                  setExportConflict(null)
                },
              }),
              h('button', {
                type: 'button', className: 'ckb-btn', disabled: Boolean(busy) || picking,
                onClick: pickExportDir,
              }, picking ? t('base.exportPicking') : t('base.exportBrowse')))),
            h(Field, {
              id: ids.exportName, label: t('base.exportName'), hint: t('base.exportNameHint'),
            },
            h('input', {
              id: ids.exportName, className: 'ckb-input', type: 'text', value: exportName,
              autoComplete: 'off', spellCheck: false, autoFocus: true,
              disabled: Boolean(busy),
              'aria-describedby': `${ids.exportName}-hint`,
              onChange: event => {
                setExportName(event.target.value)
                setExportConflict(null)
              },
              onKeyDown: event => {
                if (event.key === 'Enter') {
                  event.preventDefault()
                  startExportAction()
                }
              },
            })),
            h('div', { className: 'ckb-row' },
              h('button', {
                type: 'button', className: 'ckb-btn', 'data-kind': 'primary',
                disabled: Boolean(busy) || !exportDir.trim() || !exportName.trim(),
                onClick: () => startExportAction(),
              }, t('base.exportSave')),
              h('button', {
                type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                disabled: Boolean(busy),
                onClick: () => {
                  setExportOpen(false)
                  setExportConflict(null)
                },
              }, t('action.cancel'))))
            : null,

          exportConflict
            ? h('div', {
              className: 'ckb-dialog',
              role: 'dialog',
              'aria-modal': 'false',
              'aria-labelledby': ids.exportConflictTitle,
            },
            h('h4', { id: ids.exportConflictTitle }, t('base.exportConflictTitle')),
            h('p', { className: 'ckb-hint' }, t('base.exportConflict', { name: exportConflict.fileName })),
            h('div', { className: 'ckb-row' },
              h('button', {
                type: 'button', className: 'ckb-btn', 'data-kind': 'danger',
                disabled: Boolean(busy), onClick: confirmOverwrite,
              }, t('base.exportReplace')),
              h('button', {
                type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                disabled: Boolean(busy), autoFocus: true,
                onClick: () => setExportConflict(null),
              }, t('action.cancel'))))
            : null,

          exportJob?.state === 'running'
            ? h('div', { className: 'ckb-progress', role: 'status', 'aria-live': 'polite' },
              h('div', { className: 'ckb-progress-head' },
                h('span', { className: 'ckb-progress-num' },
                  (exportJob.progress?.total ?? 0) > 0
                    ? t('base.exporting', {
                      done: formatBytes(exportJob.progress.done, t) || '0',
                      total: formatBytes(exportJob.progress.total, t) || '0',
                    })
                    : t('base.exportPreparing')),
                exportJob.progress?.percent != null
                  ? h('span', null, `${exportJob.progress.percent}%`)
                  : null,
                h('button', {
                  type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                  disabled: busy === 'exportCancel', onClick: cancelExportAction,
                }, t('base.exportCancel'))),
              h(Bar, {
                progress: exportJob.progress || { percent: null, done: 0, total: 0 },
                label: t('base.exportProgress'),
              }))
            : null,

          exportJob && exportJob.state !== 'running' && exportJob.state !== 'idle'
            ? h('div', {
              className: exportJob.state === 'done' ? 'ckb-export-result' : 'ckb-export-result ckb-danger',
              role: 'status',
            },
            h('span', null, exportJob.state === 'done'
              ? t('base.exported', {
                path: exportJob.path,
                count: exportJob.articles ?? 0,
                size: formatBytes(exportJob.bytes ?? 0, t) || '',
              })
              : exportJob.state === 'cancelled'
                ? t('base.exportCancelled')
                : translateError(t, exportJob.error || { code: 'error.exportFailed' }).text),
            exportJob.state === 'done'
              ? h('button', {
                type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                disabled: busy === 'reveal', onClick: revealExport,
              }, t('base.reveal'))
              : null)
            : null,

          h('div', { className: 'ckb-row' },
            h('button', {
              type: 'button', className: 'ckb-btn',
              disabled: Boolean(busy) || running || exportJob?.state === 'running'
                || !((state.articleCount ?? 0) > 0),
              onClick: openExport,
            }, t('base.export')),
            confirmAction === 'clear'
              ? [
                h('button', {
                  key: 'yes', type: 'button', className: 'ckb-btn', 'data-kind': 'danger',
                  disabled: Boolean(busy) || running || !((state.articleCount ?? 0) > 0),
                  onClick: clearBase,
                }, t('base.clearYes')),
                h('button', {
                  key: 'no', type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                  disabled: Boolean(busy), onClick: () => setConfirmAction(''),
                }, t('action.cancel')),
              ]
              : h('button', {
                key: 'clear', type: 'button', className: 'ckb-btn', 'data-kind': 'quiet',
                disabled: Boolean(busy) || running || !((state.articleCount ?? 0) > 0),
                onClick: () => setConfirmAction('clear'),
              }, t('base.clear'))),
          confirmAction === 'clear'
            ? h('p', { className: 'ckb-hint ckb-danger' }, t('base.clearHint'))
            : h('p', { className: 'ckb-hint' }, t('base.exportHint'))),

        // ---- engine output ------------------------------------------------
        h('details', { className: 'ckb-log' },
          h('summary', null, t('log.title')),
          h('div', { className: 'ckb-log-body' },
            h('p', { className: 'ckb-hint' }, t('log.hint')),
            job && job.state !== 'idle'
              ? h('p', { className: 'ckb-hint' },
                [jobLabel, taskView?.text, errorText?.text].filter(Boolean).join(' · '))
              : null,
            job?.lines?.length
              ? h('pre', { className: 'ckb-log-text' }, job.lines.join('\n'))
              : h('p', { className: 'ckb-hint' }, t('log.empty')))),

        h('style', null, CSS))
    }

    // The dictionaries and the active locale come from `apply`; the component
    // reads them through these module-scope handles so a slot remount keeps them.
    let fallbackDictionary = null
    let localeService = null

    function currentLocale() {
      try {
        return localeService?.getSnapshot?.().active || 'en'
      } catch {
        return 'en'
      }
    }

    async function loadDictionary(language, deadline) {
      for (let attempt = 0; attempt < 3; attempt += 1) {
        if (Date.now() > deadline) return null
        try {
          const controller = typeof AbortController === 'function' ? new AbortController() : null
          const timer = controller ? setTimeout(() => controller.abort(), 2500) : null
          const response = await fetch(`${API}/locale/${language}.json`, {
            headers: { accept: 'application/json' },
            signal: controller ? controller.signal : undefined,
          })
          if (timer) clearTimeout(timer)
          if (!response.ok) throw new Error(`HTTP ${response.status}`)
          const raw = await response.json()
          const flat = {}
          for (const [key, value] of Object.entries(raw)) {
            if (typeof value === 'string') flat[key] = value
          }
          return flat
        } catch {
          await new Promise(resolve => setTimeout(resolve, 250 * (attempt + 1)))
        }
      }
      return null
    }

    /** Load every dictionary the plugin ships, within one deadline. */
    async function loadDictionaries(deadline) {
      const dictionaries = {}
      for (const language of LANGUAGES) {
        const dict = await loadDictionary(language, deadline)
        if (dict && Object.keys(dict).length) dictionaries[language] = dict
      }
      return dictionaries
    }

    return {
      inject: ['slots', 'locale'],
      async apply(ctx) {
        localeService = ctx.locale
        // Bounded so a slow Host route cannot keep the Settings entry from
        // appearing; the retry below repairs the labels if it was too slow.
        const initial = await loadDictionaries(Date.now() + 6000)
        fallbackDictionary = initial.en || initial.ru || {}
        const missing = LANGUAGES.filter(language => !initial[language])
        if (missing.length) {
          ctx.logger?.warn?.(`knowledge-base: locale dictionaries not yet available (${missing.join(', ')})`)
        }

        // One owner for every dictionary registration: the first batch plus
        // whatever a retry brings later. A registration bumps the locale
        // revision, so the navigation label repairs itself without a reload.
        ctx.effect(() => {
          const registered = new Set()
          const disposers = []
          const add = dictionaries => {
            for (const [language, dict] of Object.entries(dictionaries)) {
              if (registered.has(language) || !dict || Object.keys(dict).length === 0) continue
              registered.add(language)
              disposers.push(ctx.locale.register(NS, language, dict))
            }
            if (!fallbackDictionary || Object.keys(fallbackDictionary).length === 0) {
              fallbackDictionary = dictionaries.en || dictionaries.ru || {}
            }
          }
          add(initial)

          let timer = null
          let attempts = 0
          if (LANGUAGES.some(language => !registered.has(language))) {
            // The page can load while the Host half is still starting or being
            // reinstalled. Keep asking for a while instead of staying on keys.
            timer = setInterval(async () => {
              attempts += 1
              const again = await loadDictionaries(Date.now() + 4000)
              const fresh = {}
              for (const language of LANGUAGES) {
                if (!registered.has(language) && again[language]) fresh[language] = again[language]
              }
              if (Object.keys(fresh).length) add(fresh)
              if (LANGUAGES.every(language => registered.has(language)) || attempts >= 20) {
                clearInterval(timer)
                timer = null
              }
            }, 4000)
          }

          return () => {
            if (timer !== null) clearInterval(timer)
            disposers.forEach(dispose => dispose())
          }
        }, 'knowledge-base: dictionaries')

        const t = ctx.locale.bind(NS)
        ctx.slots.inject('settings.section', () => ctx.slots.register({
          name: 'settings.section',
          id: 'knowledge-base',
          order: 20,
          locale: NS,
          label: () => t('nav.label'),
        }, Section))
      },
    }
  },
})
