// Omnia Tasks — a task manager page for Hermes Desktop. Local only, or two-way Todoist sync.
// Backend: ../dashboard/plugin_api.py -> ../dashboard/omnia_tasks (SQLite store + Todoist Sync API v1).
// Not created by, affiliated with, or supported by Doist.
import { PALETTE_AREA, ROUTES_AREA, SIDEBAR_NAV_AREA, haptic, host, queryClient, useQuery, useValue } from '@hermes/plugin-sdk'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { jsxs } from 'react/jsx-runtime'

const ID = 'omnia-tasks'
const PATH = '/omnia-tasks'
// Cached data belongs to one agent on one connection: another agent's tasks must never show here.
const scopeNow = () => `${host.state.connectionId.get() || ''}|${host.state.profile.get() || ''}`
const qk = (...parts) => [ID, scopeNow(), ...parts]
const LS_VIEW = `${ID}:view`
const LS_COLLAPSED = `${ID}:collapsed`

// ------------------------------------------------------------------ element helper
function h(type, props, ...children) {
  const { key, ...rest } = props || {}
  // Children keep their position (nothing is flattened or dropped): React then keeps an open editor
  // and its text when the list beside it changes.
  return jsxs(type, children.length ? { ...rest, children } : rest, key)
}

// ------------------------------------------------------------------ colors (the color names the Todoist API uses)
const PROJECT_COLORS = {
  berry_red: '#b8256f', red: '#db4035', orange: '#ff9933', yellow: '#fad000', olive_green: '#afb83b',
  lime_green: '#7ecc49', green: '#299438', mint_green: '#6accbc', teal: '#158fad', sky_blue: '#14aaf5',
  light_blue: '#96c3eb', blue: '#4073ff', grape: '#884dff', violet: '#af38eb', lavender: '#eb96eb',
  magenta: '#e05194', salmon: '#ff8d85', charcoal: '#808080', grey: '#b8b8b8', taupe: '#ccac93',
}
const colorOf = (name) => PROJECT_COLORS[name] || PROJECT_COLORS.charcoal

let darkCache = null
function isDark() {
  if (darkCache !== null) return darkCache
  try {
    const bg = getComputedStyle(document.body).backgroundColor.match(/\d+(\.\d+)?/g)
    if (bg && bg.length >= 3) {
      const [r, g, b] = bg.map(Number)
      darkCache = (0.299 * r + 0.587 * g + 0.114 * b) < 128
      return darkCache
    }
  } catch {}
  darkCache = true
  return darkCache
}
const tone = (light, dark) => (isDark() ? dark : light)
const PRIORITY = {
  4: { label: 'Priority 1', short: 'P1', color: () => tone('#d1453b', '#ff7066') },
  3: { label: 'Priority 2', short: 'P2', color: () => tone('#eb8909', '#ff9a14') },
  2: { label: 'Priority 3', short: 'P3', color: () => tone('#246fe0', '#5297ff') },
  1: { label: 'Priority 4', short: 'P4', color: () => 'var(--ui-text-tertiary)' },
}
const DUE_COLORS = {
  overdue: () => tone('#d1453b', '#ff7066'), today: () => tone('#058527', '#25b84c'),
  tomorrow: () => tone('#ad6200', '#ff9a14'), week: () => tone('#692ec2', '#a970ff'),
  later: () => 'var(--ui-text-tertiary)',
}

// ------------------------------------------------------------------ styles
// Theme surfaces that exist in the Hermes app (--ui-bg-editor / --ui-bg-elevated are opaque theme colors).
const BG_RAW = 'var(--ui-bg-editor, var(--ui-surface-background, #1e1e1e))'
const BG = BG_RAW
const ELEV = 'var(--ui-bg-elevated, var(--popover-surface, var(--ui-bg-editor, #262626)))'

const S = {
  muted: { color: 'var(--ui-text-tertiary)', fontSize: 12 },
  faint: { color: 'var(--ui-text-quaternary)' },
  border: '1px solid var(--ui-stroke-secondary)',
  hover: 'var(--ui-row-hover-background, var(--chrome-action-hover))',
  panel: { background: ELEV, border: '1px solid var(--ui-stroke-secondary)', borderRadius: 10,
    boxShadow: '0 12px 40px rgba(0,0,0,0.28)', color: 'var(--ui-text-primary)' },
  input: { width: '100%', boxSizing: 'border-box', border: 'none', outline: 'none', background: 'transparent',
    color: 'var(--ui-text-primary)', font: 'inherit' },
  chip: { display: 'inline-flex', alignItems: 'center', gap: 4, border: '1px solid var(--ui-stroke-secondary)',
    borderRadius: 5, padding: '3px 7px', fontSize: 12, color: 'var(--ui-text-secondary)', background: 'transparent',
    cursor: 'pointer', font: 'inherit', lineHeight: '16px' },
  btn: { border: 'none', borderRadius: 5, padding: '6px 12px', fontSize: 13, fontWeight: 600, cursor: 'pointer', font: 'inherit' },
  iconBtn: { border: 'none', background: 'transparent', color: 'var(--ui-text-tertiary)', cursor: 'pointer',
    borderRadius: 4, width: 26, height: 26, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', padding: 0 },
}
const primaryBtn = (disabled) => ({ ...S.btn, background: 'var(--ui-accent)', color: BG,
  opacity: disabled ? 0.45 : 1, cursor: disabled ? 'default' : 'pointer' })
const secondaryBtn = { ...S.btn, background: 'var(--ui-bg-secondary, var(--chrome-action-hover))', color: 'var(--ui-text-primary)' }

// ------------------------------------------------------------------ icons (inline SVG)
const svg = (d, size = 16, extra = {}) => h('svg', { width: size, height: size, viewBox: '0 0 24 24', fill: 'none',
  stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round', strokeLinejoin: 'round', style: { flex: 'none' }, ...extra },
  ...d.map((p, i) => typeof p === 'string' ? h('path', { key: i, d: p }) : h(p.t, { key: i, ...p.a })))
const I = {
  plus: (s) => svg(['M12 5v14', 'M5 12h14'], s),
  search: (s) => svg([{ t: 'circle', a: { cx: 11, cy: 11, r: 7 } }, 'M20 20l-3.5-3.5'], s),
  inbox: (s) => svg(['M4 13l2.5-7h11L20 13', 'M4 13v5h16v-5', 'M4 13h4l1.5 2.5h5L16 13h4'], s),
  calendar: (s) => svg([{ t: 'rect', a: { x: 4, y: 5, width: 16, height: 15, rx: 2 } }, 'M4 10h16', 'M9 3v4', 'M15 3v4'], s),
  upcoming: (s) => svg([{ t: 'rect', a: { x: 4, y: 5, width: 16, height: 15, rx: 2 } }, 'M4 10h16', 'M8 14h2', 'M12 14h2', 'M8 17h2'], s),
  grid: (s) => svg([{ t: 'rect', a: { x: 4, y: 4, width: 6.5, height: 6.5, rx: 1.5 } }, { t: 'rect', a: { x: 13.5, y: 4, width: 6.5, height: 6.5, rx: 1.5 } }, { t: 'rect', a: { x: 4, y: 13.5, width: 6.5, height: 6.5, rx: 1.5 } }, { t: 'rect', a: { x: 13.5, y: 13.5, width: 6.5, height: 6.5, rx: 1.5 } }], s),
  flag: (s, fill) => svg(['M5 21V4', 'M5 4h11l-2 4 2 4H5'], s, fill ? { fill } : {}),
  tag: (s) => svg(['M3 12V4h8l9 9-8 8z', { t: 'circle', a: { cx: 7.5, cy: 8, r: 1.2 } }], s),
  comment: (s) => svg(['M4 5h16v11H9l-5 4z'], s),
  sub: (s) => svg(['M6 4v9a3 3 0 0 0 3 3h9', 'M15 13l3 3-3 3'], s),
  repeat: (s) => svg(['M4 9a6 6 0 0 1 10.5-4L17 7', 'M17 3v4h-4', 'M20 15a6 6 0 0 1-10.5 4L7 17', 'M7 21v-4h4'], s),
  chevron: (s, open) => svg(['M9 6l6 6-6 6'], s, { style: { flex: 'none', transform: open ? 'rotate(90deg)' : 'none', transition: 'transform .12s' } }),
  more: (s) => svg([{ t: 'circle', a: { cx: 5, cy: 12, r: 1 } }, { t: 'circle', a: { cx: 12, cy: 12, r: 1 } }, { t: 'circle', a: { cx: 19, cy: 12, r: 1 } }], s),
  close: (s) => svg(['M6 6l12 12', 'M18 6L6 18'], s),
  edit: (s) => svg(['M4 20h4L19 9l-4-4L4 16z'], s),
  trash: (s) => svg(['M4 7h16', 'M10 11v6', 'M14 11v6', 'M6 7l1 13h10l1-13', 'M9 7V4h6v3'], s),
  sync: (s) => svg(['M20 11a8 8 0 0 0-14.6-4.5L4 8', 'M4 3v5h5', 'M4 13a8 8 0 0 0 14.6 4.5L20 16', 'M20 21v-5h-5'], s),
  check: (s) => svg(['M5 12.5l4.5 4.5L19 7.5'], s),
  gear: (s) => svg([{ t: 'circle', a: { cx: 12, cy: 12, r: 3 } }, 'M12 2.8v2.4', 'M12 18.8v2.4', 'M2.8 12h2.4', 'M18.8 12h2.4', 'M5.5 5.5l1.7 1.7', 'M16.8 16.8l1.7 1.7', 'M5.5 18.5l1.7-1.7', 'M16.8 7.2l1.7-1.7'], s),
  checkCircle: (s) => svg([{ t: 'circle', a: { cx: 12, cy: 12, r: 8.5 } }, 'M8.5 12.2l2.4 2.4 4.8-5'], s),
  alarm: (s) => svg([{ t: 'circle', a: { cx: 12, cy: 13, r: 7 } }, 'M12 9.5V13l2.2 1.6', 'M4.5 5.5L7 3.5', 'M19.5 5.5L17 3.5'], s),
  clip: (s) => svg(['M20 11.5l-7.8 7.8a5 5 0 0 1-7.1-7.1L13 4.4a3.4 3.4 0 0 1 4.8 4.8l-7.7 7.7a1.7 1.7 0 0 1-2.4-2.4l7-7'], s),
  person: (s) => svg([{ t: 'circle', a: { cx: 12, cy: 8.5, r: 3.5 } }, 'M5 20a7 7 0 0 1 14 0'], s),
  board: (s) => svg([{ t: 'rect', a: { x: 4, y: 4, width: 4.5, height: 16, rx: 1.2 } }, { t: 'rect', a: { x: 10, y: 4, width: 4.5, height: 11, rx: 1.2 } }, { t: 'rect', a: { x: 16, y: 4, width: 4, height: 13, rx: 1.2 } }], s),
  listIcon: (s) => svg(['M9 6h11', 'M9 12h11', 'M9 18h11', { t: 'circle', a: { cx: 5, cy: 6, r: 1 } }, { t: 'circle', a: { cx: 5, cy: 12, r: 1 } }, { t: 'circle', a: { cx: 5, cy: 18, r: 1 } }], s),
  hash: (s, color) => svg(['M9 4L7 20', 'M17 4l-2 16', 'M4 9h16', 'M3.5 15h16'], s, color ? { style: { flex: 'none', color } } : {}),
  at: (s, color) => svg([{ t: 'circle', a: { cx: 12, cy: 12, r: 3.5 } }, 'M15.5 12v1.5a2.5 2.5 0 0 0 5 0V12a8.5 8.5 0 1 0-3.5 6.9'], s, color ? { style: { flex: 'none', color } } : {}),
  filter: (s, color) => svg(['M4 5h16l-6 8v6l-4-2v-4z'], s, color ? { style: { flex: 'none', color } } : {}),
  section: (s) => svg(['M4 7h16', 'M4 12h10', 'M4 17h16'], s),
  up: (s) => svg(['M6 15l6-6 6 6'], s),
  down: (s) => svg(['M6 9l6 6 6-6'], s),
}

// ------------------------------------------------------------------ dates
const pad = (n) => String(n).padStart(2, '0')
const isoDay = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x }
const todayDate = () => { const d = new Date(); d.setHours(0, 0, 0, 0); return d }
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
let WEEK_START = 1 // JS getDay() index of the account's first weekday (Todoist start_day % 7)
const WEEKDAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']

function dueParts(item) {
  const raw = item?.due?.date
  if (!raw) return null
  let date, hasTime = false
  if (raw.endsWith('Z')) { date = new Date(raw); hasTime = true }
  else if (raw.includes('T')) { const [d, t] = raw.split('T'); const [y, m, dd] = d.split('-').map(Number); const [hh, mm] = t.split(':').map(Number); date = new Date(y, m - 1, dd, hh, mm); hasTime = true }
  else { const [y, m, dd] = raw.split('-').map(Number); date = new Date(y, m - 1, dd) }
  const day = new Date(date); day.setHours(0, 0, 0, 0)
  return { date, day, hasTime, key: isoDay(day) }
}
function fmtTime(d) {
  let hh = d.getHours(); const mm = d.getMinutes(); const ap = hh >= 12 ? 'PM' : 'AM'; hh = hh % 12 || 12
  return `${hh}:${pad(mm)} ${ap}`
}
function dueInfo(item) {
  const p = dueParts(item)
  if (!p) return null
  const t = todayDate(); const diff = Math.round((p.day - t) / 86400000)
  const now = new Date()
  let text, kind
  if (diff === 0) { text = 'Today'; kind = 'today' }
  else if (diff === 1) { text = 'Tomorrow'; kind = 'tomorrow' }
  else if (diff === -1) { text = 'Yesterday'; kind = 'overdue' }
  else if (diff > 1 && diff < 7) { text = WEEKDAYS[p.day.getDay()]; kind = 'week' }
  else { text = `${MONTHS[p.day.getMonth()]} ${p.day.getDate()}${p.day.getFullYear() !== t.getFullYear() ? ' ' + p.day.getFullYear() : ''}`; kind = diff < 0 ? 'overdue' : 'later' }
  if (p.hasTime) { text += ` ${fmtTime(p.date)}`; if (diff === 0 && p.date < now) kind = 'overdue' }
  if (diff < 0) kind = 'overdue'
  return { text, kind, color: DUE_COLORS[kind](), recurring: !!item.due.is_recurring, diff, ...p }
}
const isOverdue = (item) => { const d = dueInfo(item); return !!d && d.kind === 'overdue' }
const dayHeading = (d) => {
  const diff = Math.round((d - todayDate()) / 86400000)
  const base = `${MONTHS[d.getMonth()]} ${d.getDate()}`
  return diff === 0 ? `${base} · Today · ${WEEKDAYS[d.getDay()]}` : diff === 1 ? `${base} · Tomorrow · ${WEEKDAYS[d.getDay()]}` : `${base} · ${WEEKDAYS[d.getDay()]}`
}

// ------------------------------------------------------------------ data access
let ctxRef = null
const rest = (path, opts) => ctxRef.rest(path, opts)
function setState(state, key = qk('state')) { if (state) queryClient.setQueryData(key, (old) => ({ ...(old || {}), ...state })) }
function refreshSoon(key) {
  ;[900, 2500, 6000].forEach((ms) => setTimeout(() => queryClient.invalidateQueries({ queryKey: key }), ms))
}
// Which mode the tasks on screen belong to, so the backend can refuse a change meant for the other one.
const shownMode = () => { const st = queryClient.getQueryData(qk('state')); return st?.mode || st?.sync?.mode }
async function send(commands, { quiet } = {}) {
  // Resolves to the response, or null after telling the user why the change was refused.
  const key = qk('state'), lists = [qk('filter'), qk('completed')], mode = shownMode()
  try {
    let res = null
    for (let i = 0; i < commands.length; i += 200) { // the backend takes 200 per request
      res = await rest('/commands', { method: 'POST', body: { commands: commands.slice(i, i + 200), mode } })
      setState(res.state, key)
    }
    lists.forEach((queryKey) => queryClient.invalidateQueries({ queryKey }))
    refreshSoon(key)
    return res
  } catch (err) {
    if (!quiet) host.notify({ kind: 'error', message: `Omnia Tasks: ${errText(err)}` })
    queryClient.invalidateQueries({ queryKey: key })
    return null
  }
}
// Hermes sends each request to the agent in use, and answers this when that agent does not have the plugin.
const notOnThisAgent = (err) => /\b404\b.*"Plugin not found"/s.test(String(err?.message || err))
const OFF_TITLE = "Omnia Tasks isn't switched on for this agent"
// Host errors read `422: {"detail":"..."}`; show only the sentence.
function errText(err) {
  if (notOnThisAgent(err)) return `${OFF_TITLE}.`
  const raw = String(err?.message || err)
  const at = raw.indexOf('{')
  if (at >= 0) { try { const d = JSON.parse(raw.slice(at)).detail; if (typeof d === 'string' && d) return d } catch {} }
  return raw
}
const resolveId = (state, id) => (state?.sync?.temp_id_mapping || {})[id] || id

// Module-level event bus (palette → page)
const bus = new Set()
const emit = (evt) => bus.forEach((fn) => fn(evt))

function readLS(key, fallback) { try { const v = localStorage.getItem(key); return v ? JSON.parse(v) : fallback } catch { return fallback } }
function writeLS(key, v) { try { localStorage.setItem(key, JSON.stringify(v)) } catch {} }

// ------------------------------------------------------------------ derived model
function buildModel(state) {
  // `_key` survives the swap from a temporary id to Todoist's real one, so open editors are not remounted.
  const mapping = state?.sync?.temp_id_mapping || {}
  const temp = new Map(Object.entries(mapping).map(([t, real]) => [real, t]))
  const keyed = (row) => ({ ...row, _key: temp.get(row.id) || row.id })
  const real = (id) => mapping[id] || id
  const keyOf = (id) => temp.get(id) || id
  const items = (state?.items || []).filter((i) => !i.is_deleted).map(keyed)
  const active = items.filter((i) => !i.checked)
  const projects = (state?.projects || []).filter((p) => !p.is_deleted && !p.is_archived).map(keyed)
  const byProject = new Map(projects.map((p) => [p.id, p]))
  const sections = (state?.sections || []).filter((s) => !s.is_deleted && !s.is_archived).map(keyed)
  const bySection = new Map(sections.map((s) => [s.id, s]))
  const labels = [...(state?.labels || [])].filter((l) => !l.is_deleted).map(keyed).sort((a, b) => (a.item_order ?? 0) - (b.item_order ?? 0))
  const filters = [...(state?.filters || [])].filter((f) => !f.is_deleted).map(keyed).sort((a, b) => (a.item_order ?? 0) - (b.item_order ?? 0))
  const byItem = new Map(items.map((i) => [i.id, i]))
  const children = new Map()
  for (const i of items) if (i.parent_id) { if (!children.has(i.parent_id)) children.set(i.parent_id, []); children.get(i.parent_id).push(i) }
  for (const list of children.values()) list.sort((a, b) => (a.child_order ?? 0) - (b.child_order ?? 0))
  const notesByItem = new Map()
  for (const n of state?.notes || []) { if (!notesByItem.has(n.item_id)) notesByItem.set(n.item_id, []); notesByItem.get(n.item_id).push(n) }
  for (const list of notesByItem.values()) list.sort((a, b) => String(a.posted_at).localeCompare(String(b.posted_at)))
  const remindersByItem = new Map()
  for (const r of state?.reminders || []) { if (r.is_deleted) continue; if (!remindersByItem.has(r.item_id)) remindersByItem.set(r.item_id, []); remindersByItem.get(r.item_id).push(r) }
  const collabById = new Map((state?.collaborators || []).map((c) => [String(c.id), c]))
  const collabsByProject = new Map()
  for (const cs of state?.collaborator_states || []) {
    if (cs.state && cs.state !== 'active') continue
    const u = collabById.get(String(cs.user_id))
    if (!u) continue
    if (!collabsByProject.has(cs.project_id)) collabsByProject.set(cs.project_id, [])
    collabsByProject.get(cs.project_id).push(u)
  }
  const inboxId = state?.user?.inbox_project_id || projects.find((p) => p.inbox_project)?.id
  const projChildren = new Map()
  for (const p of projects) { const k = p.parent_id || 'root'; if (!projChildren.has(k)) projChildren.set(k, []); projChildren.get(k).push(p) }
  for (const list of projChildren.values()) list.sort((a, b) => (a.child_order ?? 0) - (b.child_order ?? 0))
  const projectOrder = new Map()
  let n = 0
  const walk = (k, depth) => { for (const p of projChildren.get(k) || []) { projectOrder.set(p.id, { order: n++, depth }); walk(p.id, depth + 1) } }
  if (inboxId) projectOrder.set(inboxId, { order: -1, depth: 0 })
  walk('root', 0)
  const countByProject = new Map()
  for (const i of active) countByProject.set(i.project_id, (countByProject.get(i.project_id) || 0) + 1)
  const today = isoDay(todayDate())
  const todayCount = active.filter((i) => { const d = dueInfo(i); return d && (d.key <= today) }).length
  return { real, keyOf, items, active, projects, byProject, sections, bySection, labels, filters, byItem, children, notesByItem,
    inboxId, projChildren, projectOrder, countByProject, todayCount, remindersByItem, collabById, collabsByProject, local: isLocal(state) }
}

const smartSort = (model) => (a, b) => {
  const da = dueParts(a), db = dueParts(b)
  if (da && db && da.key !== db.key) return da.key < db.key ? -1 : 1
  if (da?.hasTime !== db?.hasTime) return da?.hasTime ? -1 : 1
  if (da?.hasTime && db?.hasTime && +da.date !== +db.date) return da.date - db.date
  if ((b.priority || 1) !== (a.priority || 1)) return (b.priority || 1) - (a.priority || 1)
  const pa = model.projectOrder.get(a.project_id)?.order ?? 999, pb = model.projectOrder.get(b.project_id)?.order ?? 999
  if (pa !== pb) return pa - pb
  return (a.child_order ?? 0) - (b.child_order ?? 0)
}

// ------------------------------------------------------------------ small UI pieces
function useOutside(ref, onOut, active = true) {
  useEffect(() => {
    if (!active) return
    const fn = (e) => { if (ref.current && !ref.current.contains(e.target)) onOut() }
    const t = setTimeout(() => document.addEventListener('mousedown', fn), 0)
    return () => { clearTimeout(t); document.removeEventListener('mousedown', fn) }
  }, [active, onOut])
}

function Popover({ anchor, onClose, children, width = 260 }) {
  const ref = useRef(null)
  const [pos, setPos] = useState(null)
  useOutside(ref, onClose)
  useLayoutEffect(() => {
    if (!anchor) return
    const r = anchor.getBoundingClientRect()
    const vh = window.innerHeight, vw = window.innerWidth
    const left = Math.max(8, Math.min(r.left, vw - width - 8))
    const below = r.bottom + 4
    setPos(vh - below < 320 ? { left, bottom: vh - r.top + 4 } : { left, top: below })
  }, [anchor, width])
  useEffect(() => {
    const k = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onClose() } }
    window.addEventListener('keydown', k, true)
    return () => window.removeEventListener('keydown', k, true)
  }, [onClose])
  if (!pos) return null
  return h('div', { ref, style: { ...S.panel, position: 'fixed', zIndex: 1000, width, maxHeight: 360, overflow: 'auto', padding: 4, fontSize: 13, ...pos },
    onMouseDown: (e) => e.stopPropagation() }, children)
}

function MenuItem({ icon, label, right, onClick, danger, active }) {
  const [hov, setHov] = useState(false)
  return h('button', { type: 'button', onClick, onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false),
    style: { display: 'flex', alignItems: 'center', gap: 9, width: '100%', border: 'none', textAlign: 'left', padding: '6px 8px', borderRadius: 5,
      background: hov ? S.hover : 'transparent', color: danger ? DUE_COLORS.overdue() : 'var(--ui-text-primary)', cursor: 'pointer', font: 'inherit', fontSize: 13 } },
  icon, h('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, label),
  active ? h('span', { style: { color: 'var(--ui-accent)' } }, I.check(14)) : null, right ? h('span', { style: S.muted }, right) : null)
}

function Checkbox({ priority = 1, checked, onToggle, size = 18, disabled }) {
  const [hov, setHov] = useState(false)
  const color = PRIORITY[priority]?.color() || PRIORITY[1].color()
  const filled = priority > 1
  return h('button', { type: 'button', disabled, 'aria-label': disabled ? 'Completed' : checked ? 'Mark incomplete' : 'Complete task',
    onClick: (e) => { e.stopPropagation(); onToggle() }, onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false),
    style: { flex: 'none', width: size, height: size, borderRadius: '50%', border: `${priority > 1 ? 2 : 1.5}px solid ${color}`, padding: 0,
      marginTop: 2, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', justifyContent: 'center', color,
      background: checked ? color : filled ? `color-mix(in srgb, ${color} 14%, transparent)` : 'transparent' } },
  (hov || checked) ? h('span', { style: { color: checked ? BG : color, display: 'inline-flex' } }, I.check(size - 6)) : null)
}

function renderMarkdown(text) {
  const out = []
  const re = /\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)|(https?:\/\/[^\s)]+)|\*\*([^*]+)\*\*|\*([^*]+)\*|`([^`]+)`/g
  let last = 0, m, k = 0
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index))
    if (m[1]) out.push(h('a', { key: k++, href: m[2], target: '_blank', rel: 'noreferrer', onClick: (e) => e.stopPropagation(), style: { color: 'inherit', textDecoration: 'underline' } }, m[1]))
    else if (m[3]) out.push(h('a', { key: k++, href: m[3], target: '_blank', rel: 'noreferrer', onClick: (e) => e.stopPropagation(), style: { color: 'inherit', textDecoration: 'underline' } }, m[3]))
    else if (m[4]) out.push(h('strong', { key: k++ }, m[4]))
    else if (m[5]) out.push(h('em', { key: k++ }, m[5]))
    else if (m[6]) out.push(h('code', { key: k++, style: { fontSize: '0.92em', padding: '0 3px', borderRadius: 3, background: 'var(--ui-bg-secondary, var(--chrome-action-hover))' } }, m[6]))
    last = re.lastIndex
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

// ------------------------------------------------------------------ pickers
const QUICK_DATES = () => {
  const t = todayDate()
  const sat = addDays(t, ((6 - t.getDay()) + 7) % 7 || 7)
  const mon = addDays(t, ((1 - t.getDay()) + 7) % 7 || 7)
  return [
    { label: 'Today', string: 'today', right: WEEKDAYS[t.getDay()].slice(0, 3), color: DUE_COLORS.today(), icon: I.calendar },
    { label: 'Tomorrow', string: 'tomorrow', right: WEEKDAYS[addDays(t, 1).getDay()].slice(0, 3), color: DUE_COLORS.tomorrow(), icon: I.calendar },
    { label: 'This weekend', string: 'saturday', right: `${WEEKDAYS[sat.getDay()].slice(0, 3)} ${MONTHS[sat.getMonth()]} ${sat.getDate()}`, color: DUE_COLORS.week(), icon: I.calendar },
    { label: 'Next week', string: 'next monday', right: `${WEEKDAYS[mon.getDay()].slice(0, 3)} ${MONTHS[mon.getMonth()]} ${mon.getDate()}`, color: DUE_COLORS.week(), icon: I.upcoming },
    { label: 'No date', string: null, color: 'var(--ui-text-tertiary)', icon: I.close },
  ]
}

function DatePicker({ anchor, onClose, onPick, current, local }) {
  const [text, setText] = useState('')
  const [preview, setPreview] = useState(null)
  const [month, setMonth] = useState(() => { const d = todayDate(); d.setDate(1); return d })
  useEffect(() => {
    if (!text.trim()) { setPreview(null); return }
    const t = setTimeout(() => rest('/parse', { method: 'POST', body: { text: `x ${text}` } }).then((r) => setPreview(r.due ? { ...r.due, string: r.due_string } : false)).catch(() => setPreview(false)), 120)
    return () => clearTimeout(t)
  }, [text])
  const t0 = todayDate()
  const first = new Date(month); const startPad = (first.getDay() - WEEK_START + 7) % 7
  const days = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate()
  const cells = [...Array(startPad).fill(null), ...Array.from({ length: days }, (_, i) => new Date(month.getFullYear(), month.getMonth(), i + 1))]
  return h(Popover, { anchor, onClose, width: 270 },
    h('div', { style: { padding: '6px 8px 8px', borderBottom: S.border, marginBottom: 4 } },
      h('input', { autoFocus: true, value: text, placeholder: current ? current : 'Type a date', onChange: (e) => setText(e.target.value),
        onKeyDown: (e) => { if (e.key === 'Enter' && text.trim()) { e.preventDefault(); onPick(text.trim()); onClose() } },
        style: { ...S.input, fontSize: 13 } }),
      preview ? h('div', { style: { ...S.muted, marginTop: 4 } }, `${preview.datetime ? preview.datetime.replace('T', ' ').slice(0, 16) : preview.date}${preview.is_recurring ? ' · repeats' : ''}`) : preview === false ? h('div', { style: { ...S.muted, marginTop: 4 } }, local ? 'Not a date Omnia Tasks understands' : 'Todoist will interpret this on sync') : null),
    QUICK_DATES().map((q) => h(MenuItem, { key: q.label, icon: h('span', { style: { color: q.color, display: 'inline-flex' } }, q.icon(16)), label: q.label, right: q.right,
      onClick: () => { onPick(q.string); onClose() } })),
    h('div', { style: { borderTop: S.border, marginTop: 4, padding: '8px 6px 4px' } },
      h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 6, fontWeight: 600, fontSize: 13 } },
        `${MONTHS[month.getMonth()]} ${month.getFullYear()}`,
        h('span', null,
          h('button', { type: 'button', style: S.iconBtn, onClick: () => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1)) }, h('span', { style: { transform: 'rotate(180deg)', display: 'inline-flex' } }, I.chevron(14))),
          h('button', { type: 'button', style: S.iconBtn, onClick: () => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1)) }, I.chevron(14)))),
      h('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(7, 1fr)', gap: 2, textAlign: 'center', fontSize: 11 } },
        Array.from({ length: 7 }, (_, i) => 'SMTWTFS'[(WEEK_START + i) % 7]).map((d, i) => h('div', { key: 'h' + i, style: S.faint }, d)),
        cells.map((d, i) => d ? h('button', { key: i, type: 'button', disabled: d < t0, onClick: () => { onPick(isoDay(d)); onClose() },
          style: { border: 'none', borderRadius: '50%', width: 28, height: 28, margin: '0 auto', font: 'inherit', fontSize: 12, cursor: d < t0 ? 'default' : 'pointer',
            background: isoDay(d) === isoDay(t0) ? 'var(--ui-accent)' : 'transparent',
            color: isoDay(d) === isoDay(t0) ? BG : d < t0 ? 'var(--ui-text-quaternary)' : 'var(--ui-text-primary)' } }, d.getDate()) : h('div', { key: i })))))
}

function PriorityPicker({ anchor, onClose, value, onPick }) {
  return h(Popover, { anchor, onClose, width: 180 },
    [4, 3, 2, 1].map((p) => h(MenuItem, { key: p, active: value === p, icon: h('span', { style: { color: PRIORITY[p].color(), display: 'inline-flex' } }, I.flag(16, p > 1 ? PRIORITY[p].color() : undefined)),
      label: PRIORITY[p].label, onClick: () => { onPick(p); onClose() } })))
}

function LabelPicker({ anchor, onClose, model, value, onChange }) {
  const [q, setQ] = useState('')
  const names = model.labels.map((l) => l.name)
  const shown = names.filter((n) => n.toLowerCase().includes(q.toLowerCase()))
  const exact = names.some((n) => n.toLowerCase() === q.trim().toLowerCase())
  const toggle = (n) => onChange(value.includes(n) ? value.filter((x) => x !== n) : [...value, n])
  const creating = useRef(false)
  const create = async () => { // the label first, then the task that uses it
    const name = q.trim()
    if (creating.current) return
    creating.current = true
    try { if (await send([{ type: 'label_add', args: { name } }])) { toggle(name); setQ('') } } finally { creating.current = false }
  }
  return h(Popover, { anchor, onClose, width: 230 },
    h('div', { style: { padding: '6px 8px', borderBottom: S.border, marginBottom: 4 } },
      h('input', { autoFocus: true, value: q, placeholder: 'Type a label', onChange: (e) => setQ(e.target.value), style: { ...S.input, fontSize: 13 },
        onKeyDown: (e) => {
          if (e.key !== 'Enter' || !q.trim()) return
          e.preventDefault()
          const hit = names.find((x) => x.toLowerCase() === q.trim().toLowerCase())
          if (hit) toggle(hit)
          else if (shown.length === 1) toggle(shown[0])
          else { create(); return }
          setQ('')
        } })),
    shown.map((n) => { const l = model.labels.find((x) => x.name === n); return h(MenuItem, { key: n, active: value.includes(n), icon: I.tag(15), label: h('span', { style: { color: colorOf(l?.color) === PROJECT_COLORS.charcoal ? 'inherit' : colorOf(l?.color) } }, n), onClick: () => toggle(n) }) }),
    q.trim() && !exact ? h(MenuItem, { icon: I.plus(15), label: `Create "${q.trim()}"`, onClick: create }) : null,
    !shown.length && !q ? h('div', { style: { ...S.muted, padding: 8 } }, 'No labels yet') : null)
}

function ProjectPicker({ anchor, onClose, model, value, onPick }) {
  const [q, setQ] = useState('')
  const rows = []
  const inbox = model.byProject.get(model.inboxId)
  if (inbox) rows.push({ p: inbox, depth: 0 })
  const walk = (k, depth) => { for (const p of model.projChildren.get(k) || []) { if (p.id !== model.inboxId) rows.push({ p, depth }); walk(p.id, depth + 1) } }
  walk('root', 0)
  const ql = q.toLowerCase()
  return h(Popover, { anchor, onClose, width: 280 },
    h('div', { style: { padding: '6px 8px', borderBottom: S.border, marginBottom: 4 } },
      h('input', { autoFocus: true, value: q, placeholder: 'Type a project name', onChange: (e) => setQ(e.target.value), style: { ...S.input, fontSize: 13 } })),
    rows.filter((r) => !ql || r.p.name.toLowerCase().includes(ql)).flatMap((r) => [
      h(MenuItem, { key: r.p.id, active: value?.project_id === r.p.id && !value?.section_id,
        icon: h('span', { style: { paddingLeft: ql ? 0 : r.depth * 14, display: 'inline-flex' } }, r.p.id === model.inboxId ? I.inbox(15) : I.hash(15, colorOf(r.p.color))),
        label: r.p.name, onClick: () => { onPick({ project_id: r.p.id, section_id: null }); onClose() } }),
      ...model.sections.filter((s) => s.project_id === r.p.id && (!ql || s.name.toLowerCase().includes(ql) || r.p.name.toLowerCase().includes(ql)))
        .sort((a, b) => (a.section_order ?? 0) - (b.section_order ?? 0))
        .map((s) => h(MenuItem, { key: s.id, active: value?.section_id === s.id, icon: h('span', { style: { paddingLeft: (ql ? 0 : r.depth * 14) + 18, display: 'inline-flex' } }, I.section(14)),
          label: s.name, onClick: () => { onPick({ project_id: r.p.id, section_id: s.id }); onClose() } })),
    ]))
}

// ------------------------------------------------------------------ task editor (quick add / inline add / edit)
function HighlightInput({ value, onChange, spans, onEnter, onEscape, placeholder, autoFocus, inputRef }) {
  const overlay = useRef(null)
  const localRef = useRef(null)
  const ref = inputRef || localRef
  const chars = Array.from(value)
  const parts = []
  let cur = 0
  for (const s of spans || []) {
    if (s.start < cur || s.end > chars.length) continue
    if (s.start > cur) parts.push(chars.slice(cur, s.start).join(''))
    parts.push(h('mark', { key: s.start, style: { background: 'color-mix(in srgb, var(--ui-accent) 22%, transparent)', color: 'inherit', borderRadius: 3 } }, chars.slice(s.start, s.end).join('')))
    cur = s.end
  }
  parts.push(chars.slice(cur).join('') + ' ')
  const font = { fontSize: 15, fontWeight: 600, lineHeight: '22px', padding: 0, letterSpacing: 'normal', fontFamily: 'inherit' }
  return h('div', { style: { position: 'relative' } },
    h('div', { ref: overlay, 'aria-hidden': true, style: { ...font, position: 'absolute', inset: 0, whiteSpace: 'pre', overflow: 'hidden', color: 'var(--ui-text-primary)', pointerEvents: 'none' } }, parts),
    h('input', { ref, autoFocus, value, placeholder, spellCheck: false,
      onChange: (e) => onChange(e.target.value),
      onScroll: (e) => { if (overlay.current) overlay.current.scrollLeft = e.target.scrollLeft },
      onKeyDown: (e) => {
        if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); onEnter?.() }
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); onEscape?.() }
        requestAnimationFrame(() => { if (overlay.current && ref.current) overlay.current.scrollLeft = ref.current.scrollLeft })
      },
      style: { ...S.input, ...font, color: 'transparent', caretColor: 'var(--ui-text-primary)', position: 'relative' } }))
}

// Editing an existing task passes its current name as `original`: only what was changed is read for dates and tags.
function useParse(text, original) {
  const [parsed, setParsed] = useState(null)
  useEffect(() => {
    if (!text.trim()) { setParsed(null); return }
    let alive = true
    const t = setTimeout(() => rest('/parse', { method: 'POST', body: { text, original } }).then((r) => alive && setParsed({ ...r, _text: text })).catch(() => {}), 90)
    return () => { alive = false; clearTimeout(t) }
  }, [text, original])
  return parsed && parsed._text === text ? parsed : null
}

function Chip({ icon, label, color, onClick, onClear, refEl, title }) {
  return h('button', { type: 'button', ref: refEl, title, onClick, style: { ...S.chip, color: color || S.chip.color } }, icon,
    label ? h('span', null, label) : null,
    onClear ? h('span', { role: 'button', onClick: (e) => { e.stopPropagation(); onClear() }, style: { display: 'inline-flex', marginLeft: 2, opacity: 0.7 } }, I.close(11)) : null)
}

function TaskEditor({ model, item, defaults = {}, onDone, onCancel, compact, submitLabel, autoFocus = true, closes }) {
  const editing = !!item
  const [text, setText] = useState(item?.content || '')
  const [desc, setDesc] = useState(item?.description || '')
  const [due, setDue] = useState(editing ? { string: item?.due?.string || null, changed: false } : { string: defaults.due_string || null, changed: !!defaults.due_string })
  const [priority, setPriority] = useState(item?.priority || defaults.priority || 1)
  const [labels, setLabels] = useState(item?.labels || defaults.labels || [])
  const [where, setWhere] = useState({ project_id: item?.project_id || defaults.project_id || model.inboxId, section_id: item ? item.section_id : (defaults.section_id || null) })
  const [pop, setPop] = useState(null)
  const anchors = { date: useRef(null), prio: useRef(null), label: useRef(null), proj: useRef(null) }
  const inputRef = useRef(null)
  const busy = useRef(false)
  const mounted = useRef(true)
  useEffect(() => { mounted.current = true; return () => { mounted.current = false } }, [])
  // The task as it was when editing began: only what is changed here is sent, so edits made elsewhere stay.
  const base = useRef(item && { content: item.content, description: item.description || '', priority: item.priority, labels: item.labels || [], project_id: item.project_id, section_id: item.section_id || null }).current
  const parsed = useParse(text, base?.content)
  const spans = parsed?.spans || []
  const content = parsed ? parsed.content : text.trim()
  const effDue = parsed?.due_string ? { string: parsed.due_string, changed: true } : due
  const effPriority = parsed?.priority || priority
  const effLabels = [...new Set([...labels, ...(parsed?.labels || [])])]
  const chosen = { project_id: model.real(where.project_id), section_id: where.section_id ? model.real(where.section_id) : null }
  const effWhere = parsed?.project_id ? { project_id: parsed.project_id, section_id: parsed.section_id || null } : chosen
  const proj = model.byProject.get(effWhere.project_id)
  const sec = effWhere.section_id ? model.bySection.get(effWhere.section_id) : null

  const submit = async () => {
    if (editing || closes) { // stays filled in until the change is accepted, then closes
      if (busy.current) return
      busy.current = true
      try { await save() } finally { busy.current = false }
      return
    }
    // Stays open for the next task: empty it at once so typing can go on, and put everything back if refused.
    if (!text.trim()) return
    setText(''); setDesc(''); setDue({ string: defaults.due_string || null, changed: !!defaults.due_string }); setPriority(defaults.priority || 1); setLabels(defaults.labels || [])
    inputRef.current?.focus()
    if (await save()) return
    if (!mounted.current) { host.notify({ kind: 'warning', message: `Not added: ${[text, desc].filter(Boolean).join(' — ')}` }); return }
    setText((cur) => (cur ? `${text} ${cur}` : text)); setDesc((cur) => (cur ? `${desc}\n${cur}` : desc)); setDue(due); setPriority(priority); setLabels(labels)
  }
  // Resolves to true once the change is accepted.
  const save = async () => {
    const finalParsed = text.trim() ? await rest('/parse', { method: 'POST', body: { text, original: base?.content } }).catch(() => parsed) : null
    const fc = (finalParsed ? finalParsed.content : text).trim()
    if (!fc) return false
    const fDue = finalParsed?.due_string ? { string: finalParsed.due_string, changed: true } : due
    const fPrio = finalParsed?.priority || priority
    const fLabels = [...new Set([...labels, ...(finalParsed?.labels || [])])]
    const fWhere = finalParsed?.project_id ? { project_id: finalParsed.project_id, section_id: finalParsed.section_id || null } : chosen
    if (!editing) {
      const args = { content: fc, project_id: fWhere.project_id, priority: fPrio, labels: fLabels }
      if (fWhere.section_id) args.section_id = fWhere.section_id
      if (defaults.parent_id && !finalParsed?.project_id) { args.parent_id = defaults.parent_id; delete args.section_id }
      if (desc.trim()) args.description = desc.trim()
      if (fDue.string) args.due = { string: fDue.string, lang: 'en' }
      haptic('tap')
      if (!await send([{ type: 'item_add', args }])) return false
      onDone?.({ keepOpen: true })
    } else {
      const cmds = []
      const upd = { id: item.id }
      if (text !== base.content && fc !== base.content) upd.content = fc
      if (desc !== base.description) upd.description = desc
      if (fPrio !== base.priority) upd.priority = fPrio
      if (JSON.stringify(fLabels) !== JSON.stringify(base.labels)) upd.labels = fLabels
      if (fDue.changed) upd.due = fDue.string ? { string: fDue.string, lang: 'en' } : null
      if (Object.keys(upd).length > 1) cmds.push({ type: 'item_update', args: upd })
      const from = { project_id: model.real(base.project_id), section_id: base.section_id && model.real(base.section_id) }
      if (fWhere.section_id && fWhere.section_id !== from.section_id) cmds.push({ type: 'item_move', args: { id: item.id, section_id: fWhere.section_id } })
      else if (!fWhere.section_id && (fWhere.project_id !== from.project_id || from.section_id)) cmds.push({ type: 'item_move', args: { id: item.id, project_id: fWhere.project_id } })
      if (cmds.length && !await send(cmds)) return false
      onDone?.({})
    }
    return true
  }

  const keepItemDue = editing && !due.changed && !parsed?.due_string && item?.due
  const dueRecurring = parsed?.due_string ? !!parsed.due?.is_recurring : keepItemDue ? !!item.due.is_recurring : /^(every|ev)\b/i.test(effDue.string || '')
  const parsedDue = parsed?.due_string && parsed.due?.date ? dueInfo({ due: { date: parsed.due.datetime || parsed.due.date, is_recurring: parsed.due.is_recurring } }) : null
  const pickedDue = !parsed?.due_string && effDue.string && /^\d{4}-\d{2}-\d{2}$/.test(effDue.string) ? dueInfo({ due: { date: effDue.string } }) : null
  const shownDue = keepItemDue ? dueInfo(item) : parsedDue || pickedDue
  const dueText = shownDue ? shownDue.text : effDue.string ? effDue.string.replace(/^./, (c) => c.toUpperCase()) : null
  const dueColor = shownDue ? shownDue.color : effDue.string ? DUE_COLORS.today() : undefined
  return h('div', { style: { border: S.border, borderRadius: 10, padding: compact ? '8px 10px' : '12px 14px 10px', background: BG },
    onKeyDown: (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.defaultPrevented) { e.preventDefault(); submit() } } }, // the name field handles its own Enter
    h(HighlightInput, { value: text, onChange: setText, spans, onEnter: submit, onEscape: onCancel, autoFocus, inputRef,
      placeholder: editing ? 'Task name' : 'Task name  (try: Call vendor tomorrow 3pm #Work @errand p1)' }),
    h('textarea', { value: desc, onChange: (e) => setDesc(e.target.value), placeholder: 'Description', rows: Math.min(6, Math.max(1, desc.split('\n').length)),
      onKeyDown: (e) => { if (e.key === 'Escape') { e.preventDefault(); onCancel?.() } },
      style: { ...S.input, resize: 'none', fontSize: 13, marginTop: 4, color: 'var(--ui-text-secondary)' } }),
    h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 6, marginTop: 8 } },
      h(Chip, { refEl: anchors.date, icon: dueRecurring ? I.repeat(14) : I.calendar(14), label: dueText || 'Date', color: dueColor,
        onClick: () => setPop('date'), onClear: effDue.string && !parsed?.due_string ? () => setDue({ string: null, changed: true }) : null }),
      h(Chip, { refEl: anchors.prio, icon: h('span', { style: { color: PRIORITY[effPriority].color(), display: 'inline-flex' } }, I.flag(14, effPriority > 1 ? PRIORITY[effPriority].color() : undefined)),
        label: effPriority > 1 ? PRIORITY[effPriority].short : 'Priority', onClick: () => setPop('prio') }),
      h(Chip, { refEl: anchors.label, icon: I.tag(14), label: effLabels.length ? effLabels.join(', ') : 'Labels', onClick: () => setPop('label') })),
    h('div', { style: { display: 'flex', alignItems: 'center', justifyContent: 'space-between', borderTop: S.border, marginTop: 10, paddingTop: 10, gap: 8 } },
      h('button', { type: 'button', ref: anchors.proj, onClick: () => setPop('proj'), style: { ...S.chip, border: 'none', fontWeight: 600 } },
        proj?.id === model.inboxId ? I.inbox(14) : I.hash(14, colorOf(proj?.color)), h('span', null, proj ? proj.name : 'Inbox'), sec ? h('span', { style: S.muted }, ` / ${sec.name}`) : null, I.down(12)),
      h('div', { style: { display: 'flex', gap: 8 } },
        onCancel ? h('button', { type: 'button', onClick: onCancel, style: secondaryBtn }, 'Cancel') : null,
        h('button', { type: 'button', disabled: !content, onClick: submit, style: primaryBtn(!content) }, submitLabel || (editing ? 'Save' : 'Add task')))),
    pop === 'date' ? h(DatePicker, { local: model.local, anchor: anchors.date.current, current: effDue.string, onClose: () => setPop(null), onPick: (s) => setDue({ string: s, changed: true }) }) : null,
    pop === 'prio' ? h(PriorityPicker, { anchor: anchors.prio.current, value: effPriority, onClose: () => setPop(null), onPick: setPriority }) : null,
    pop === 'label' ? h(LabelPicker, { anchor: anchors.label.current, model, value: effLabels, onClose: () => setPop(null), onChange: setLabels }) : null,
    pop === 'proj' ? h(ProjectPicker, { anchor: anchors.proj.current, model, value: effWhere, onClose: () => setPop(null), onPick: setWhere }) : null)
}

function InlineAdd({ model, defaults, label = 'Add task' }) {
  const [open, setOpen] = useState(false)
  const [hov, setHov] = useState(false)
  if (open) return h('div', { style: { margin: '6px 0 10px' } }, h(TaskEditor, { model, defaults, onCancel: () => setOpen(false), onDone: () => {} }))
  return h('button', { type: 'button', onClick: () => setOpen(true), onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false),
    style: { display: 'flex', alignItems: 'center', gap: 8, border: 'none', background: 'transparent', padding: '8px 0', cursor: 'pointer', font: 'inherit', fontSize: 13,
      color: hov ? 'var(--ui-accent)' : 'var(--ui-text-tertiary)', width: '100%' } },
  h('span', { style: { width: 18, height: 18, borderRadius: '50%', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    background: hov ? 'var(--ui-accent)' : 'transparent', color: hov ? BG : 'var(--ui-accent)' } }, I.plus(14)), label)
}

// ------------------------------------------------------------------ task row
const COMPLETING = new Set() // a double-click must not finish two dates of a repeating task
async function completeTask(item, undoSet) {
  if (COMPLETING.has(item.id)) return
  COMPLETING.add(item.id)
  setTimeout(() => COMPLETING.delete(item.id), 800)
  haptic('tap')
  if (item.checked) { send([{ type: 'item_uncomplete', args: { id: item.id } }]); return }
  if (!await send([{ type: 'item_close', args: { id: item.id } }])) { COMPLETING.delete(item.id); return }
  undoSet?.({ id: item.id, text: item.due?.is_recurring ? 'Recurring task completed' : '1 task completed', recurring: !!item.due?.is_recurring })
}

function TaskRow({ item, model, depth = 0, showProject, ui, nested, hideDue, dnd }) {
  const [hov, setHov] = useState(false)
  const [dropPos, dropHandlers] = useRowDrop(model, item, dnd === 'order')
  const [editing, setEditing] = useState(false)
  const [pop, setPop] = useState(null)
  const anchors = { date: useRef(null), more: useRef(null) }
  const kids = nested ? (model.children.get(item.id) || []).filter((c) => !c.checked) : []
  const allKids = model.children.get(item.id) || []
  const collapsed = ui.collapsed.has(item.id)
  const due = dueInfo(item)
  const proj = model.byProject.get(item.project_id)
  const sec = item.section_id ? model.bySection.get(item.section_id) : null
  const noteCount = model.notesByItem.get(item.id)?.length || item.note_count || 0
  if (editing) return h('div', { style: { marginLeft: depth * 28, padding: '6px 0' } }, h(TaskEditor, { model, item, onCancel: () => setEditing(false), onDone: () => setEditing(false) }))
  return h('div', null,
    h('div', { 'data-task-id': item.id, ...(dnd ? dragSource({ id: item.id }) : {}), ...dropHandlers, onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false), onClick: () => ui.openTask(item.id),
      style: { position: 'relative', display: 'flex', gap: 10, padding: '8px 0', marginLeft: depth * 28, borderBottom: S.border, cursor: 'pointer', opacity: item.checked ? 0.55 : 1, boxShadow: dropLine(dropPos) } },
      nested && kids.length ? h('button', { type: 'button', onClick: (e) => { e.stopPropagation(); ui.toggleCollapsed(item.id) },
        style: { ...S.iconBtn, position: 'absolute', left: -26, top: 7, width: 22, height: 22, opacity: hov || collapsed ? 1 : 0 } }, I.chevron(14, !collapsed)) : null,
      h(Checkbox, { priority: item.priority, checked: item.checked, onToggle: () => completeTask(item, ui.setUndo) }),
      h('div', { style: { flex: 1, minWidth: 0 } },
        h('div', { style: { fontSize: 14, lineHeight: '20px', color: 'var(--ui-text-primary)', textDecoration: item.checked ? 'line-through' : 'none', wordBreak: 'break-word' } }, renderMarkdown(item.content || '')),
        item.description ? h('div', { style: { ...S.muted, marginTop: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, renderMarkdown(item.description.split('\n')[0])) : null,
        h('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '2px 10px', marginTop: 3, fontSize: 12 } },
          allKids.length ? h('span', { style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 3 } }, I.sub(13), `${allKids.filter((k) => k.checked).length}/${allKids.length}`) : null,
          due && !hideDue ? h('span', { style: { color: due.color, display: 'inline-flex', alignItems: 'center', gap: 3 } }, due.recurring ? I.repeat(13) : I.calendar(13), due.text) : null,
          hideDue && due?.hasTime ? h('span', { style: { color: due.color, display: 'inline-flex', alignItems: 'center', gap: 3 } }, due.recurring ? I.repeat(13) : I.calendar(13), fmtTime(due.date)) : null,
          hideDue && due?.recurring && !due.hasTime ? h('span', { style: { color: due.color, display: 'inline-flex' } }, I.repeat(13)) : null,
          noteCount ? h('span', { style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 3 } }, I.comment(13), noteCount) : null,
          model.remindersByItem.get(item.id)?.length ? h('span', { title: model.remindersByItem.get(item.id).map(reminderText).join(', '), style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 3 } }, I.alarm(13)) : null,
          item.responsible_uid && model.collabById.get(String(item.responsible_uid)) ? h(Avatar, { user: model.collabById.get(String(item.responsible_uid)), size: 16 }) : null,
          (item.labels || []).map((l) => { const lab = model.labels.find((x) => x.name === l); return h('span', { key: l, style: { display: 'inline-flex', alignItems: 'center', gap: 2, color: lab ? colorOf(lab.color) : 'var(--ui-text-tertiary)' } }, I.tag(12), l) }),
          item._pending ? h('span', { title: 'Waiting to sync', style: { ...S.faint, display: 'inline-flex' } }, I.sync(11)) : null,
          showProject && proj ? h('span', { style: { ...S.muted, marginLeft: 'auto', display: 'inline-flex', alignItems: 'center', gap: 4 } },
            `${proj.id === model.inboxId ? 'Inbox' : proj.name}${sec ? ' / ' + sec.name : ''}`, proj.id === model.inboxId ? I.inbox(12) : I.hash(12, colorOf(proj.color))) : null)),
      h('div', { style: { position: 'absolute', right: 0, top: 4, display: 'flex', gap: 2, background: BG, borderRadius: 6, opacity: hov || pop ? 1 : 0, pointerEvents: hov || pop ? 'auto' : 'none', transition: 'opacity .1s' }, onClick: (e) => e.stopPropagation() },
        h('button', { type: 'button', title: 'Edit', style: S.iconBtn, onClick: () => setEditing(true) }, I.edit(15)),
        h('button', { type: 'button', title: 'Set due date', ref: anchors.date, style: S.iconBtn, onClick: () => setPop('date') }, I.calendar(15)),
        h('button', { type: 'button', title: 'Comment', style: S.iconBtn, onClick: () => ui.openTask(item.id, 'comments') }, I.comment(15)),
        h('button', { type: 'button', title: 'More actions', ref: anchors.more, style: S.iconBtn, onClick: () => setPop('more') }, I.more(15)))),
    pop === 'date' ? h(DatePicker, { local: model.local, anchor: anchors.date.current, current: item.due?.string, onClose: () => setPop(null),
      onPick: (s) => send([{ type: 'item_update', args: { id: item.id, due: s ? { string: s, lang: 'en' } : null } }]) }) : null,
    pop === 'more' ? h(TaskMenu, { anchor: anchors.more.current, item, model, ui, onClose: () => setPop(null), onEdit: () => setEditing(true) }) : null,
    !collapsed ? kids.map((k) => h(TaskRow, { key: k._key, item: k, model, depth: depth + 1, ui, nested: true, showProject: false, dnd })) : null)
}

function TaskMenu({ anchor, item, model, ui, onClose, onEdit }) {
  const [sub, setSub] = useState(null)
  const ref = useRef(anchor)
  if (sub === 'move') return h(ProjectPicker, { anchor, model, value: { project_id: item.project_id, section_id: item.section_id }, onClose,
    onPick: (w) => send([{ type: 'item_move', args: w.section_id ? { id: item.id, section_id: w.section_id } : { id: item.id, project_id: w.project_id } }]) })
  if (sub === 'date') return h(DatePicker, { local: model.local, anchor, current: item.due?.string, onClose, onPick: (s) => send([{ type: 'item_update', args: { id: item.id, due: s ? { string: s, lang: 'en' } : null } }]) })
  if (sub === 'labels') return h(LabelPicker, { anchor, model, value: item.labels || [], onClose, onChange: (labels) => send([{ type: 'item_update', args: { id: item.id, labels } }]) })
  const t = todayDate()
  return h(Popover, { anchor: ref.current, onClose, width: 250 },
    h(MenuItem, { icon: I.edit(15), label: 'Edit', onClick: () => { onClose(); onEdit?.() } }),
    h(MenuItem, { icon: I.sub(15), label: 'Add sub-task', onClick: () => { onClose(); ui.openTask(item.id, 'subtask') } }),
    h('div', { style: { borderTop: S.border, margin: '4px 0' } }),
    h('div', { style: { ...S.muted, padding: '4px 8px' } }, 'Date'),
    h('div', { style: { display: 'flex', gap: 2, padding: '0 6px 4px' } },
      [{ s: 'today', i: I.calendar, c: DUE_COLORS.today(), t: 'Today' }, { s: 'tomorrow', i: I.calendar, c: DUE_COLORS.tomorrow(), t: 'Tomorrow' },
        { s: 'saturday', i: I.calendar, c: DUE_COLORS.week(), t: 'This weekend' }, { s: 'next monday', i: I.upcoming, c: DUE_COLORS.week(), t: 'Next week' },
        { s: null, i: I.close, c: 'var(--ui-text-tertiary)', t: 'No date' }].map((q) => h('button', { key: q.t, type: 'button', title: q.t,
        style: { ...S.iconBtn, color: q.c, width: 34, height: 30 }, onClick: () => { onClose(); send([{ type: 'item_update', args: { id: item.id, due: q.s ? { string: q.s, lang: 'en' } : null } }]) } }, q.i(17))),
      h('button', { type: 'button', title: 'More dates', style: { ...S.iconBtn, width: 34, height: 30 }, onClick: () => setSub('date') }, I.more(17))),
    h('div', { style: { ...S.muted, padding: '4px 8px' } }, 'Priority'),
    h('div', { style: { display: 'flex', gap: 2, padding: '0 6px 4px' } },
      [4, 3, 2, 1].map((p) => h('button', { key: p, type: 'button', title: PRIORITY[p].label,
        style: { ...S.iconBtn, width: 34, height: 30, color: PRIORITY[p].color(), outline: item.priority === p ? '1px solid var(--ui-stroke-secondary)' : 'none' },
        onClick: () => { onClose(); send([{ type: 'item_update', args: { id: item.id, priority: p } }]) } }, I.flag(17, p > 1 ? PRIORITY[p].color() : undefined)))),
    h('div', { style: { borderTop: S.border, margin: '4px 0' } }),
    h(MenuItem, { icon: I.tag(15), label: 'Labels', onClick: () => setSub('labels') }),
    h(MenuItem, { icon: I.inbox(15), label: 'Move to…', onClick: () => setSub('move') }),
    h(MenuItem, { icon: I.plus(15), label: 'Duplicate', onClick: () => { onClose(); send([{ type: 'item_add', args: { content: item.content, description: item.description || '', project_id: item.project_id, section_id: item.section_id || undefined, parent_id: item.parent_id || undefined, priority: item.priority, labels: item.labels || [], ...(item.due?.date ? { due: { date: item.due.date, string: item.due.string || item.due.date, is_recurring: !!item.due.is_recurring, lang: 'en', ...(item.due.timezone ? { timezone: item.due.timezone } : {}), ...(model.local && item.due.end_date ? { end_date: item.due.end_date } : {}) } } : {}) } }]) } }),
    h(MenuItem, { icon: I.comment(15), label: 'Comments', onClick: () => { onClose(); ui.openTask(item.id, 'comments') } }),
    h('div', { style: { borderTop: S.border, margin: '4px 0' } }),
    h(MenuItem, { icon: I.trash(15), label: 'Delete', danger: true, onClick: () => { onClose(); ui.confirm(`Delete "${item.content}"?`, model.local ? 'This deletes the task, its sub-tasks, comments and attachments. It can\'t be undone.' : 'This also deletes the task and its sub-tasks in Todoist.', () => send([{ type: 'item_delete', args: { id: item.id } }])) } }))
}

// ------------------------------------------------------------------ drag & drop
// One drag at a time across the page: { id } for a task, { sectionId } for a board column.
let DRAG = null
function dragSource(payload) {
  return {
    draggable: true,
    onDragStart: (e) => {
      DRAG = payload
      e.stopPropagation()
      try { e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', payload.id || payload.sectionId || '') } catch {}
    },
    onDragEnd: () => { DRAG = null },
  }
}
function isDescendant(model, rootId, maybeChildId) {
  let cur = model.byItem.get(maybeChildId)
  while (cur && cur.parent_id) { if (cur.parent_id === rootId) return true; cur = model.byItem.get(cur.parent_id) }
  return false
}
// Whether project `id` is `rootId` or sits below it.
function inProject(model, id, rootId) {
  const seen = new Set()
  for (let cur = id; cur && !seen.has(cur); cur = model.byProject.get(cur)?.parent_id) { if (cur === rootId) return true; seen.add(cur) }
  return false
}
// Commands that move task `id` before/after another task, or to the end of a project/section.
function moveCommands(model, id, place) {
  const it = model.byItem.get(id)
  if (!it) return []
  let dest
  if (place.refId) {
    const ref = model.byItem.get(place.refId)
    if (!ref || ref.id === id || isDescendant(model, id, ref.id)) return []
    dest = { project_id: ref.project_id, section_id: ref.section_id || null, parent_id: ref.parent_id || null }
  } else {
    dest = { project_id: place.project_id, section_id: place.section_id || null, parent_id: null }
  }
  const cmds = []
  if ((it.parent_id || null) !== dest.parent_id) {
    cmds.push({ type: 'item_move', args: dest.parent_id ? { id, parent_id: dest.parent_id } : dest.section_id ? { id, section_id: dest.section_id } : { id, project_id: dest.project_id } })
  } else if (!dest.parent_id && ((it.section_id || null) !== dest.section_id || it.project_id !== dest.project_id)) {
    cmds.push({ type: 'item_move', args: dest.section_id ? { id, section_id: dest.section_id } : { id, project_id: dest.project_id } })
  }
  const sibs = model.active.filter((i) => i.id !== id && i.project_id === dest.project_id && (i.parent_id || null) === dest.parent_id &&
    (dest.parent_id ? true : (i.section_id || null) === dest.section_id)).sort((a, b) => (a.child_order ?? 0) - (b.child_order ?? 0))
  let idx = sibs.length
  if (place.refId) { idx = sibs.findIndex((s) => s.id === place.refId); if (idx < 0) idx = sibs.length; else if (place.after) idx += 1 }
  sibs.splice(idx, 0, it)
  cmds.push({ type: 'item_reorder', args: { items: sibs.map((s, i) => ({ id: s.id, child_order: i + 1 })) } })
  return cmds
}
// Keep the time of day and the recurrence rule when a task is dropped on another day.
function rescheduleCommand(item, day) {
  const p = dueParts(item)
  const date = p?.hasTime ? `${day}T${pad(p.date.getHours())}:${pad(p.date.getMinutes())}:00` : day
  const due = item.due?.is_recurring ? { date, string: item.due.string, is_recurring: true, lang: 'en' } : { date, lang: 'en' }
  return { type: 'item_update', args: { id: item.id, due } }
}
function dropOnDay(model, id, day) {
  const it = model.byItem.get(id)
  if (it && dueParts(it)?.key !== day) { haptic('tap'); send([rescheduleCommand(it, day)]) }
}
function useRowDrop(model, item, enabled) {
  const [over, setOver] = useState(null)
  if (!enabled) return [null, {}]
  return [over, {
    onDragOver: (e) => {
      if (!DRAG?.id || DRAG.id === item.id) return
      e.preventDefault(); e.stopPropagation()
      const r = e.currentTarget.getBoundingClientRect()
      const pos = e.clientY < r.top + r.height / 2 ? 'top' : 'bottom'
      if (pos !== over) setOver(pos)
    },
    onDragLeave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOver(null) },
    onDrop: (e) => {
      if (!DRAG?.id) return
      e.preventDefault(); e.stopPropagation()
      const r = e.currentTarget.getBoundingClientRect()
      const pos = e.clientY < r.top + r.height / 2 ? 'top' : 'bottom'
      setOver(null)
      const id = DRAG.id; DRAG = null
      const cmds = moveCommands(model, id, { refId: item.id, after: pos === 'bottom' })
      if (cmds.length) { haptic('tap'); send(cmds) }
    },
  }]
}
const dropLine = (pos) => pos === 'top' ? 'inset 0 2px 0 var(--ui-accent)' : pos === 'bottom' ? 'inset 0 -2px 0 var(--ui-accent)' : 'none'

function DropBox({ onDrop, children, style, accept = 'task' }) {
  const [over, setOver] = useState(false)
  const ok = () => (accept === 'task' ? !!DRAG?.id : !!DRAG?.sectionId)
  return h('div', {
    onDragOver: (e) => { if (!ok()) return; e.preventDefault(); if (!over) setOver(true) },
    onDragLeave: (e) => { if (!e.currentTarget.contains(e.relatedTarget)) setOver(false) },
    onDrop: (e) => { if (!ok()) return; e.preventDefault(); setOver(false); const d = DRAG; DRAG = null; onDrop(d.id || d.sectionId) },
    style: { ...style, outline: over ? '2px dashed color-mix(in srgb, var(--ui-accent) 70%, transparent)' : 'none', outlineOffset: 2, borderRadius: 8 },
  }, children)
}

function Segmented({ value, options, onChange }) {
  return h('div', { style: { display: 'inline-flex', border: S.border, borderRadius: 6, padding: 2, gap: 2 } },
    options.map(([v, label, icon]) => h('button', { key: v, type: 'button', title: label, onClick: () => onChange(v),
      style: { ...S.chip, border: 'none', padding: '3px 8px', background: value === v ? 'var(--ui-bg-secondary, var(--chrome-action-hover))' : 'transparent',
        color: value === v ? 'var(--ui-text-primary)' : 'var(--ui-text-tertiary)', fontWeight: value === v ? 600 : 400 } }, icon, label)))
}
const LAYOUTS = () => [['list', 'List', I.listIcon(13)], ['board', 'Board', I.board(13)], ['calendar', 'Calendar', I.calendar(13)]]

// ------------------------------------------------------------------ meta badges shared by rows and cards
function Avatar({ user, size = 18 }) {
  if (!user) return null
  const name = user.full_name || user.email || '?'
  const initials = name.split(/\s+/).map((w) => w[0]).slice(0, 2).join('').toUpperCase()
  return h('span', { title: name, style: { width: size, height: size, borderRadius: '50%', flex: 'none', display: 'inline-flex', alignItems: 'center', justifyContent: 'center',
    fontSize: size * 0.45, fontWeight: 700, background: 'color-mix(in srgb, var(--ui-accent) 30%, transparent)', color: 'var(--ui-text-primary)' } }, initials)
}

function reminderText(r) {
  if (r.type === 'relative') {
    const m = Number(r.minute_offset || 0)
    if (m === 0) return 'At time of task'
    if (m % 1440 === 0) return `${m / 1440} day${m > 1440 ? 's' : ''} before`
    if (m % 60 === 0) return `${m / 60} hour${m > 60 ? 's' : ''} before`
    return `${m} min before`
  }
  const d = r.due?.date ? dueInfo({ due: r.due }) : null
  return d ? d.text : (r.due?.string || 'Reminder')
}

// ------------------------------------------------------------------ board layout
function TaskCard({ item, model, ui }) {
  const [dropPos, dropHandlers] = useRowDrop(model, item, true)
  const due = dueInfo(item)
  const kids = model.children.get(item.id) || []
  const assignee = item.responsible_uid ? model.collabById.get(String(item.responsible_uid)) : null
  return h('div', { 'data-task-id': item.id, ...dragSource({ id: item.id }), ...dropHandlers, onClick: () => ui.openTask(item.id),
    style: { display: 'flex', gap: 8, padding: '10px 10px 8px', marginBottom: 8, borderRadius: 8, border: S.border, cursor: 'pointer',
      background: BG, boxShadow: dropPos ? dropLine(dropPos) : '0 1px 2px rgba(0,0,0,0.12)' } },
    h(Checkbox, { priority: item.priority, checked: item.checked, onToggle: () => completeTask(item, ui.setUndo), size: 16 }),
    h('div', { style: { flex: 1, minWidth: 0 } },
      h('div', { style: { fontSize: 13.5, lineHeight: '19px', wordBreak: 'break-word' } }, renderMarkdown(item.content || '')),
      item.description ? h('div', { style: { ...S.muted, marginTop: 2, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, renderMarkdown(item.description.split('\n')[0])) : null,
      h('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '2px 8px', marginTop: 4, fontSize: 12 } },
        kids.length ? h('span', { style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 3 } }, I.sub(12), `${kids.filter((k) => k.checked).length}/${kids.length}`) : null,
        due ? h('span', { style: { color: due.color, display: 'inline-flex', alignItems: 'center', gap: 3 } }, due.recurring ? I.repeat(12) : I.calendar(12), due.text) : null,
        model.remindersByItem.get(item.id)?.length ? h('span', { style: { ...S.muted, display: 'inline-flex' }, title: 'Has reminders' }, I.alarm(12)) : null,
        (item.labels || []).map((l) => { const lab = model.labels.find((x) => x.name === l); return h('span', { key: l, style: { color: lab ? colorOf(lab.color) : 'var(--ui-text-tertiary)' } }, l) }),
        assignee ? h('span', { style: { marginLeft: 'auto' } }, h(Avatar, { user: assignee, size: 16 })) : null)))
}

// Tasks shown at the top level of a project. A sub-task whose parent is completed or missing counts too.
const topLevel = (model, projectId) => model.active
  .filter((i) => i.project_id === projectId && (!i.parent_id || (model.byItem.get(i.parent_id)?.checked ?? true)))
  .sort((a, b) => (a.child_order ?? 0) - (b.child_order ?? 0))

function BoardView({ model, project, ui }) {
  const [adding, setAdding] = useState(false)
  const [name, setName] = useState('')
  const addSection = async () => { if (await send([{ type: 'section_add', args: { name: name.trim(), project_id: project.id } }])) { setName(''); setAdding(false) } }
  const roots = topLevel(model, project.id)
  const sections = model.sections.filter((s) => s.project_id === project.id).sort((a, b) => (a.section_order ?? 0) - (b.section_order ?? 0))
  const columns = [{ id: null, name: '(No section)' }, ...sections]
  const reorderSection = (dragId, beforeId) => {
    if (!dragId || dragId === beforeId) return
    const order = sections.map((s) => s.id).filter((x) => x !== dragId)
    const at = beforeId ? order.indexOf(beforeId) : order.length
    order.splice(at < 0 ? order.length : at, 0, dragId)
    send([{ type: 'section_reorder', args: { sections: order.map((sid, i) => ({ id: sid, section_order: i + 1 })) } }])
  }
  return h('div', { style: { display: 'flex', gap: 14, overflowX: 'auto', alignItems: 'flex-start', paddingBottom: 20, minHeight: 300 } },
    columns.map((col) => {
      const list = roots.filter((i) => (col.id ? i.section_id === col.id : !i.section_id || !model.bySection.has(i.section_id)))
      if (!col.id && !list.length && sections.length) return null
      return h(DropBox, { key: col._key || 'none', onDrop: (id) => { const cmds = moveCommands(model, id, { project_id: project.id, section_id: col.id }); if (cmds.length) send(cmds) },
        style: { width: 272, flex: 'none', padding: 4 } },
        h(DropBox, { accept: 'section', onDrop: (sid) => col.id && reorderSection(sid, col.id) },
          h('div', { ...(col.id ? dragSource({ sectionId: col.id }) : {}), style: { display: 'flex', alignItems: 'center', gap: 6, padding: '4px 4px 10px', cursor: col.id ? 'grab' : 'default' } },
            h('span', { style: { fontWeight: 700, fontSize: 14, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, col.name),
            h('span', { style: S.muted }, list.length || ''), col.id ? h(SectionMenu, { section: col, ui, local: model.local }) : null)),
        list.map((i) => h(TaskCard, { key: i._key, item: i, model, ui })),
        h(InlineAdd, { model, defaults: { project_id: project.id, section_id: col.id } }))
    }),
    h(DropBox, { accept: 'section', onDrop: (sid) => reorderSection(sid, null), style: { width: 272, flex: 'none', padding: 4 } },
      adding ? h('div', null,
        h('input', { autoFocus: true, value: name, placeholder: 'Name this section', onChange: (e) => setName(e.target.value),
          onKeyDown: (e) => { if (e.key === 'Enter' && name.trim()) { addSection() } if (e.key === 'Escape') setAdding(false) },
          style: { ...S.input, border: S.border, borderRadius: 6, padding: '7px 9px', fontWeight: 600 } }),
        h('div', { style: { display: 'flex', gap: 8, marginTop: 8 } },
          h('button', { type: 'button', style: primaryBtn(!name.trim()), disabled: !name.trim(), onClick: () => { addSection() } }, 'Add section'),
          h('button', { type: 'button', style: secondaryBtn, onClick: () => setAdding(false) }, 'Cancel')))
        : h('button', { type: 'button', onClick: () => setAdding(true), style: { ...S.chip, border: 'none', color: 'var(--ui-text-tertiary)', padding: '6px 4px' } }, I.plus(14), 'Add section')))
}

// ------------------------------------------------------------------ calendar layout
function CalendarView({ model, items, ui, defaults = {} }) {
  const [month, setMonth] = useState(() => { const d = todayDate(); d.setDate(1); return d })
  const t0 = isoDay(todayDate())
  const first = new Date(month)
  const lead = (first.getDay() - WEEK_START + 7) % 7
  const start = addDays(first, -lead)
  const days = Array.from({ length: 42 }, (_, i) => addDays(start, i))
  const byDay = new Map()
  for (const i of items) { const p = dueParts(i); if (p) { if (!byDay.has(p.key)) byDay.set(p.key, []); byDay.get(p.key).push(i) } }
  for (const list of byDay.values()) list.sort(smartSort(model))
  return h('div', null,
    h('div', { style: { display: 'flex', alignItems: 'center', gap: 6, marginBottom: 10 } },
      h('span', { style: { fontWeight: 700, fontSize: 15, flex: 1 } }, `${['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][month.getMonth()]} ${month.getFullYear()}`),
      h('button', { type: 'button', style: S.iconBtn, title: 'Previous month', onClick: () => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1)) }, h('span', { style: { transform: 'rotate(180deg)', display: 'inline-flex' } }, I.chevron(15))),
      h('button', { type: 'button', style: S.chip, onClick: () => { const d = todayDate(); d.setDate(1); setMonth(d) } }, 'Today'),
      h('button', { type: 'button', style: S.iconBtn, title: 'Next month', onClick: () => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1)) }, I.chevron(15))),
    h('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(7, minmax(0, 1fr))', borderTop: S.border, borderLeft: S.border } },
      Array.from({ length: 7 }, (_, i) => h('div', { key: 'h' + i, style: { ...S.muted, fontWeight: 600, padding: '6px 8px', borderRight: S.border, borderBottom: S.border } }, WEEKDAYS[(WEEK_START + i) % 7].slice(0, 3))),
      days.map((d) => {
        const key = isoDay(d)
        const list = byDay.get(key) || []
        const inMonth = d.getMonth() === month.getMonth()
        return h(DropBox, { key, onDrop: (id) => dropOnDay(model, id, key), style: { borderRadius: 0, borderRight: S.border, borderBottom: S.border, minHeight: 112, padding: 4, minWidth: 0,
          background: key === t0 ? 'color-mix(in srgb, var(--ui-accent) 7%, transparent)' : 'transparent' } },
          h('div', { onDoubleClick: () => ui.quickAdd({ ...defaults, due_string: key }), title: 'Double-click to add a task',
            style: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, padding: '0 2px 3px', color: inMonth ? 'var(--ui-text-secondary)' : 'var(--ui-text-quaternary)' } },
            h('span', { style: key === t0 ? { background: 'var(--ui-accent)', color: BG, borderRadius: 10, padding: '0 6px', fontWeight: 700 } : { fontWeight: 600 } }, d.getDate()),
            list.length > 3 ? h('span', { style: S.faint }, list.length) : null),
          h('div', { style: { maxHeight: 92, overflowY: 'auto' } },
            list.map((i) => { const p = dueParts(i); return h('div', { key: i.id, 'data-task-id': i.id, ...dragSource({ id: i.id }), onClick: () => ui.openTask(i.id), title: i.content,
              style: { display: 'flex', alignItems: 'center', gap: 4, fontSize: 11.5, padding: '2px 4px', marginBottom: 2, borderRadius: 4, cursor: 'pointer', overflow: 'hidden', whiteSpace: 'nowrap',
                borderLeft: `3px solid ${PRIORITY[i.priority || 1].color()}`, background: 'color-mix(in srgb, var(--ui-text-primary) 6%, transparent)' } },
              p?.hasTime ? h('span', { style: S.faint }, fmtTime(p.date).replace(':00', '').replace(' ', '').toLowerCase()) : null,
              i.due?.is_recurring ? h('span', { style: { ...S.faint, display: 'inline-flex' } }, I.repeat(10)) : null,
              h('span', { style: { overflow: 'hidden', textOverflow: 'ellipsis' } }, i.content)) })))
      })))
}

// ------------------------------------------------------------------ completed history
function CompletedList({ model, ui, projectId, days = 30 }) {
  const q = useQuery({ queryKey: qk('completed', projectId || 'all', days), queryFn: () => rest(`/completed?days=${days}${projectId ? `&project_id=${encodeURIComponent(projectId)}` : ''}`), staleTime: 30000, retry: false })
  const groups = new Map()
  for (const it of q.data?.items || []) {
    const d = new Date(it.completed_at); d.setHours(0, 0, 0, 0)
    const k = isoDay(d)
    if (!groups.has(k)) groups.set(k, { d, items: [] })
    groups.get(k).items.push(it)
  }
  const reopen = async (it) => {
    haptic('tap')
    const key = qk('completed')
    if (await send([{ type: 'item_uncomplete', args: { id: it.id } }])) setTimeout(() => queryClient.invalidateQueries({ queryKey: key }), 2500)
  }
  if (q.isLoading) return h('div', { style: { ...S.muted, padding: '10px 0' } }, 'Loading completed tasks…')
  if (q.error) return h('div', { style: { color: DUE_COLORS.overdue(), fontSize: 13, padding: '10px 0' } }, `Couldn't load completed tasks: ${errText(q.error)}`)
  if (!groups.size) return h('div', { style: { ...S.muted, padding: '10px 0' } }, `No tasks completed in the last ${days} days.`)
  return h('div', null, q.data?.more ? h('div', { style: { ...S.muted, padding: '6px 0' } }, 'Showing the most recent completed tasks. Choose fewer days or open a project to see others.') : null, [...groups.values()].map((g) => h('div', { key: isoDay(g.d) },
    h(GroupHeader, { title: dayHeading(g.d), count: g.items.length }),
    g.items.map((it) => {
      const proj = model.byProject.get(it.project_id)
      const repeats = it.due?.is_recurring && model.byItem.get(it.id)?.checked === false // already moved to its next date
      return h('div', { key: it.id + it.completed_at, style: { display: 'flex', gap: 10, padding: '8px 0', borderBottom: S.border, alignItems: 'flex-start' } },
        h(Checkbox, { priority: it.priority, checked: true, disabled: repeats, onToggle: () => reopen(it) }),
        h('div', { style: { flex: 1, minWidth: 0 } },
          h('div', { style: { fontSize: 14, color: 'var(--ui-text-secondary)', textDecoration: 'line-through', wordBreak: 'break-word' } }, renderMarkdown(it.content || '')),
          h('div', { style: { ...S.muted, marginTop: 2 } }, `Completed ${fmtTime(new Date(it.completed_at))}`, it.due?.is_recurring ? (repeats ? ' · repeats, next date already set' : ' · recurring') : '')),
        !projectId && proj ? h('span', { style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 4 } }, proj.id === model.inboxId ? 'Inbox' : proj.name, proj.id === model.inboxId ? I.inbox(12) : I.hash(12, colorOf(proj.color))) : null)
    }))))
}

function CompletedView({ model, ui }) {
  const [days, setDays] = useState(14)
  return h('div', null,
    h(Header, { title: 'Completed', icon: h('span', { style: { color: DUE_COLORS.today(), display: 'inline-flex' } }, I.checkCircle(20)),
      right: h(Segmented, { value: days, onChange: setDays, options: [[7, '7d'], [14, '14d'], [30, '30d'], [90, '90d']] }) }),
    h(CompletedList, { model, ui, days }))
}

// ------------------------------------------------------------------ reminders / assignee / attachments (task detail)
const RELATIVE_OPTIONS = [[0, 'At time of task'], [10, '10 min before'], [30, '30 min before'], [60, '1 hour before'], [1440, '1 day before']]
function ReminderSection({ item, model }) {
  const [pop, setPop] = useState(false)
  const [text, setText] = useState('')
  const ref = useRef(null)
  const list = model.remindersByItem.get(item.id) || []
  const timed = !!dueParts(item)?.hasTime
  const add = async (args) => { if (await send([{ type: 'reminder_add', args: { item_id: item.id, ...args } }])) { setPop(false); setText('') } }
  return h('div', null,
    h('div', { style: { display: 'flex', flexDirection: 'column', gap: 4 } },
      list.map((r) => h('span', { key: r.id, style: { ...S.chip, cursor: 'default', justifyContent: 'space-between' } },
        h('span', { style: { display: 'inline-flex', alignItems: 'center', gap: 5 } }, I.alarm(13), reminderText(r)),
        h('span', { role: 'button', title: 'Delete reminder', style: { display: 'inline-flex', cursor: 'pointer' }, onClick: () => send([{ type: 'reminder_delete', args: { id: r.id } }]) }, I.close(10))))),
    h('button', { type: 'button', ref, onClick: () => setPop(true), style: { ...S.chip, border: 'none', padding: '4px 6px', marginTop: list.length ? 4 : 0 } }, I.plus(13), 'Add reminder'),
    pop ? h(Popover, { anchor: ref.current, onClose: () => setPop(false), width: 240 },
      h('div', { style: { padding: '6px 8px', borderBottom: S.border, marginBottom: 4 } },
        h('input', { autoFocus: true, value: text, placeholder: 'Date & time, e.g. tomorrow 9am', onChange: (e) => setText(e.target.value),
          onKeyDown: (e) => { if (e.key === 'Enter' && text.trim()) { e.preventDefault(); add({ type: 'absolute', due: { string: text.trim(), lang: 'en' } }) } },
          style: { ...S.input, fontSize: 13 } })),
      timed ? RELATIVE_OPTIONS.map(([m, label]) => h(MenuItem, { key: m, icon: I.alarm(14), label, onClick: () => add({ type: 'relative', minute_offset: m }) }))
        : h('div', { style: { ...S.muted, padding: '6px 8px' } }, 'Give the task a due time to use "before" reminders.')) : null)
}

function AssigneeSection({ item, model }) {
  const [pop, setPop] = useState(false)
  const ref = useRef(null)
  const people = model.collabsByProject.get(item.project_id) || []
  const current = item.responsible_uid ? model.collabById.get(String(item.responsible_uid)) : null
  const pick = (uid) => { send([{ type: 'item_update', args: { id: item.id, responsible_uid: uid } }]); setPop(false) }
  return h('div', null,
    h('button', { type: 'button', ref, onClick: () => setPop(true), style: { ...S.chip, border: 'none', padding: '4px 6px', width: '100%', justifyContent: 'flex-start', fontSize: 13 } },
      current ? h(Avatar, { user: current }) : I.person(14), current ? (current.full_name || current.email) : 'Unassigned'),
    pop ? h(Popover, { anchor: ref.current, onClose: () => setPop(false), width: 240 },
      h(MenuItem, { icon: I.person(14), label: 'Unassigned', active: !current, onClick: () => pick(null) }),
      people.map((u) => h(MenuItem, { key: u.id, icon: h(Avatar, { user: u }), label: u.full_name || u.email, right: u.email && u.full_name ? u.email : null, active: String(item.responsible_uid) === String(u.id), onClick: () => pick(u.id) }))) : null)
}

function readFileBase64(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader()
    r.onload = () => resolve(String(r.result).split(',')[1] || '')
    r.onerror = () => reject(r.error)
    r.readAsDataURL(file)
  })
}
async function uploadFile(file) {
  if (file.size > 25 * 1024 * 1024) throw new Error('Attachments are limited to 25 MB')
  const data = await readFileBase64(file)
  const res = await rest('/upload', { method: 'POST', body: { file_name: file.name, file_type: file.type || 'application/octet-stream', data_base64: data, mode: shownMode() }, timeoutMs: 120000 })
  return res.file_attachment
}

// ------------------------------------------------------------------ views
function Header({ title, icon, sub, right }) {
  // Wraps the right-hand controls onto their own line when the pane is narrow.
  return h('div', { style: { display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: '8px 10px', marginBottom: 14 } },
    h('div', { style: { display: 'flex', alignItems: 'center', gap: 10, flex: '1 0 auto', minWidth: 0, maxWidth: '100%' } },
      icon ? h('span', { style: { display: 'inline-flex' } }, icon) : null,
      h('h1', { style: { fontSize: 22, fontWeight: 700, margin: 0, color: 'var(--ui-text-primary)', minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, title),
      sub ? h('span', { style: { ...S.muted, whiteSpace: 'nowrap' } }, sub) : null),
    right ? h('div', { style: { flex: 'none', maxWidth: '100%', overflowX: 'auto' } }, right) : null)
}

function GroupHeader({ title, count, collapsed, onToggle, right, color }) {
  return h('div', { style: { display: 'flex', alignItems: 'center', gap: 6, padding: '18px 0 6px', borderBottom: S.border, marginLeft: onToggle ? -22 : 0 } },
    onToggle ? h('button', { type: 'button', onClick: onToggle, style: { ...S.iconBtn, width: 18, height: 18 } }, I.chevron(13, !collapsed)) : null,
    h('span', { style: { fontWeight: 700, fontSize: 14, color: color || 'var(--ui-text-primary)' } }, title),
    count ? h('span', { style: S.muted }, count) : null,
    h('span', { style: { flex: 1 } }), right)
}

function EmptyView({ title, text }) {
  return h('div', { style: { textAlign: 'center', padding: '60px 20px', color: 'var(--ui-text-tertiary)' } },
    h('div', { style: { fontSize: 15, fontWeight: 600, color: 'var(--ui-text-secondary)', marginBottom: 6 } }, title), h('div', { style: { fontSize: 13 } }, text))
}

function ProjectView({ model, project, ui }) {
  const [addingSection, setAddingSection] = useState(false)
  const [secName, setSecName] = useState('')
  const addSection = async () => { if (await send([{ type: 'section_add', args: { name: secName.trim(), project_id: project.id } }])) { setSecName(''); setAddingSection(false) } }
  const [showDone, setShowDone] = useState(false)
  const roots = topLevel(model, project.id)
  const sections = model.sections.filter((s) => s.project_id === project.id).sort((a, b) => (a.section_order ?? 0) - (b.section_order ?? 0))
  const noSection = roots.filter((i) => !i.section_id || !model.bySection.has(i.section_id))
  const isInbox = project.id === model.inboxId
  const total = model.countByProject.get(project.id) || 0
  const layout = ['board', 'calendar'].includes(project.view_style) ? project.view_style : 'list'
  const [pop, setPop] = useState(false)
  const moreRef = useRef(null)
  const toContainer = (sectionId) => (id) => { const cmds = moveCommands(model, id, { project_id: project.id, section_id: sectionId }); if (cmds.length) { haptic('tap'); send(cmds) } }
  let body
  if (layout === 'board') body = h(BoardView, { model, project, ui })
  else if (layout === 'calendar') body = h(CalendarView, { model, ui, items: model.active.filter((i) => i.project_id === project.id), defaults: { project_id: project.id } })
  else body = [
    h(DropBox, { key: 'nosec', onDrop: toContainer(null) },
      noSection.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, nested: true, dnd: 'order' })),
      h(InlineAdd, { model, defaults: { project_id: project.id } })),
    sections.map((s) => {
      const secItems = roots.filter((i) => i.section_id === s.id)
      const col = ui.collapsed.has('s:' + s.id)
      return h(DropBox, { key: s._key, onDrop: toContainer(s.id) },
        h(GroupHeader, { title: s.name, count: secItems.length || null, collapsed: col, onToggle: () => ui.toggleCollapsed('s:' + s.id),
          right: h(SectionMenu, { section: s, ui, local: model.local }) }),
        !col ? [secItems.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, nested: true, dnd: 'order' })), h(InlineAdd, { key: 'add', model, defaults: { project_id: project.id, section_id: s.id } })] : null)
    }),
    addingSection ? h('div', { key: 'addsec', style: { marginTop: 16 } },
      h('input', { autoFocus: true, value: secName, placeholder: 'Name this section', onChange: (e) => setSecName(e.target.value),
        onKeyDown: (e) => { if (e.key === 'Enter' && secName.trim()) { addSection() } if (e.key === 'Escape') setAddingSection(false) },
        style: { ...S.input, border: S.border, borderRadius: 6, padding: '7px 9px', fontWeight: 600 } }),
      h('div', { style: { display: 'flex', gap: 8, marginTop: 8 } },
        h('button', { type: 'button', style: primaryBtn(!secName.trim()), disabled: !secName.trim(), onClick: () => { addSection() } }, 'Add section'),
        h('button', { type: 'button', style: secondaryBtn, onClick: () => setAddingSection(false) }, 'Cancel')))
      : h('button', { key: 'addsecbtn', type: 'button', onClick: () => setAddingSection(true), style: { ...S.chip, border: 'none', marginTop: 18, color: 'var(--ui-text-tertiary)' } }, I.section(14), 'Add section'),
    !noSection.length && !sections.length && !showDone ? h(EmptyView, { key: 'empty', title: isInbox ? 'Your inbox is clear' : 'No tasks yet', text: 'Press Q to add a task anywhere.' }) : null,
  ]
  return h('div', null,
    h(Header, { title: isInbox ? 'Inbox' : project.name, sub: total ? `${total} task${total === 1 ? '' : 's'}` : null,
      right: h('div', { style: { display: 'flex', alignItems: 'center', gap: 6 } },
        h(Segmented, { value: layout, options: LAYOUTS(), onChange: (v) => send([{ type: 'project_update', args: { id: project.id, view_style: v } }]) }),
        h('button', { type: 'button', ref: moreRef, style: S.iconBtn, onClick: () => setPop(true) }, I.more(16))) }),
    pop ? h(Popover, { anchor: moreRef.current, onClose: () => setPop(false), width: 230 },
      h(MenuItem, { icon: I.checkCircle(15), label: showDone ? 'Hide completed tasks' : 'Show completed tasks', onClick: () => { setPop(false); setShowDone(!showDone) } }),
      !isInbox ? h(MenuItem, { icon: I.edit(15), label: 'Edit project', onClick: () => { setPop(false); ui.editProject(project) } }) : null,
      h(MenuItem, { icon: I.plus(15), label: 'Add section', onClick: () => { setPop(false); if (layout !== 'list') send([{ type: 'project_update', args: { id: project.id, view_style: 'list' } }]); setAddingSection(true) } }),
      !isInbox ? h(MenuItem, { icon: I.flag(15), label: project.is_favorite ? 'Remove from favorites' : 'Add to favorites', onClick: () => { setPop(false); send([{ type: 'project_update', args: { id: project.id, is_favorite: !project.is_favorite } }]) } }) : null,
      !isInbox ? h(MenuItem, { icon: I.trash(15), danger: true, label: 'Delete project', onClick: () => { setPop(false); ui.confirm(`Delete "${project.name}"?`, model.local ? 'This deletes all of its tasks and sub-projects. It can\'t be undone.' : 'This also deletes all of its tasks and sub-projects in Todoist.', () => { send([{ type: 'project_delete', args: { id: project.id } }]); ui.go({ kind: 'inbox' }) }) } }) : null) : null,
    body,
    showDone ? h('div', { style: { marginTop: 24 } }, h('div', { style: { ...S.muted, fontWeight: 700, fontSize: 13 } }, 'Completed · last 30 days'), h(CompletedList, { model, ui, projectId: project.id, days: 30 })) : null)
}

function SectionMenu({ section, ui, local }) {
  const [open, setOpen] = useState(false)
  const ref = useRef(null)
  return h('span', null,
    h('button', { type: 'button', ref, style: S.iconBtn, onClick: () => setOpen(true) }, I.more(15)),
    open ? h(Popover, { anchor: ref.current, onClose: () => setOpen(false), width: 200 },
      h(MenuItem, { icon: I.edit(15), label: 'Rename section', onClick: () => { setOpen(false); ui.prompt('Rename section', section.name, (name) => send([{ type: 'section_update', args: { id: section.id, name } }])) } }),
      h(MenuItem, { icon: I.trash(15), danger: true, label: 'Delete section', onClick: () => { setOpen(false); ui.confirm(`Delete section "${section.name}"?`, local ? 'This deletes its tasks too. It can\'t be undone.' : 'This also deletes its tasks in Todoist.', () => send([{ type: 'section_delete', args: { id: section.id } }])) } })) : null)
}

function TodayView({ model, ui }) {
  const today = isoDay(todayDate())
  const list = model.active.filter((i) => dueInfo(i))
  const overdue = list.filter((i) => isOverdue(i) && dueParts(i).key < today).sort(smartSort(model))
  const todays = list.filter((i) => dueParts(i).key === today).sort(smartSort(model))
  const colOver = ui.collapsed.has('g:overdue')
  const total = overdue.length + todays.length
  return h('div', null,
    h(Header, { title: 'Today', sub: total ? `${total} task${total === 1 ? '' : 's'}` : null }),
    overdue.length ? [
      h(GroupHeader, { key: 'oh', title: 'Overdue', count: overdue.length, collapsed: colOver, onToggle: () => ui.toggleCollapsed('g:overdue'),
        right: h('button', { type: 'button', style: { ...S.chip, border: 'none', color: 'var(--ui-accent)', fontWeight: 600 },
          onClick: () => send(overdue.map((i) => rescheduleCommand(i, today))) }, 'Reschedule') }),
      !colOver ? overdue.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true, dnd: 'drag' })) : null,
    ] : null,
    h(DropBox, { onDrop: (id) => dropOnDay(model, id, today) },
      h(GroupHeader, { title: dayHeading(todayDate()), count: todays.length || null }),
      todays.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true, hideDue: true, dnd: 'drag' })),
      h(InlineAdd, { model, defaults: { due_string: 'today' } })),
    !total ? h(EmptyView, { title: 'You\u2019re all done for today', text: 'Enjoy the rest of your day.' }) : null)
}

function UpcomingView({ model, ui }) {
  const [start, setStart] = useState(() => todayDate())
  const layout = ui.upcomingLayout
  const setLayout = ui.setUpcomingLayout
  const t = todayDate()
  const today = isoDay(t)
  const days = Array.from({ length: 14 }, (_, i) => addDays(start, i))
  const byDay = new Map()
  for (const i of model.active) { const p = dueParts(i); if (p) { if (!byDay.has(p.key)) byDay.set(p.key, []); byDay.get(p.key).push(i) } }
  const overdue = model.active.filter((i) => { const p = dueParts(i); return p && p.key < today }).sort(smartSort(model))
  const showOverdue = isoDay(start) <= today && overdue.length
  const weekStart = addDays(start, -((start.getDay() - WEEK_START + 7) % 7))
  const toggle = h(Segmented, { value: layout, onChange: setLayout, options: [['list', 'List', I.listIcon(13)], ['calendar', 'Calendar', I.calendar(13)]] })
  if (layout === 'calendar') return h('div', null, h(Header, { title: 'Upcoming', right: toggle }), h(CalendarView, { model, ui, items: model.active }))
  return h('div', null,
    h(Header, { title: 'Upcoming', right: h('div', { style: { display: 'flex', alignItems: 'center', gap: 4 } },
      h('span', { style: { fontWeight: 600, fontSize: 13, marginRight: 6 } }, `${MONTHS[start.getMonth()]} ${start.getFullYear()}`),
      h('button', { type: 'button', style: { ...S.iconBtn, opacity: isoDay(start) <= today ? 0.35 : 1 }, disabled: isoDay(start) <= today, onClick: () => { const n = addDays(start, -7); setStart(n < t ? t : n) } }, h('span', { style: { transform: 'rotate(180deg)', display: 'inline-flex' } }, I.chevron(15))),
      h('button', { type: 'button', style: { ...S.chip }, onClick: () => setStart(t) }, 'Today'),
      h('button', { type: 'button', style: S.iconBtn, onClick: () => setStart(addDays(start, 7)) }, I.chevron(15)),
      h('span', { style: { width: 6 } }), toggle) }),
    h('div', { style: { display: 'grid', gridTemplateColumns: 'repeat(7, 1fr)', borderBottom: S.border, paddingBottom: 8, marginBottom: 4 } },
      Array.from({ length: 7 }, (_, i) => addDays(weekStart, i)).map((d) => {
        const key = isoDay(d), past = key < today, sel = key === isoDay(start)
        return h(DropBox, { key, onDrop: (id) => !past && dropOnDay(model, id, key) },
          h('button', { type: 'button', disabled: past, onClick: () => setStart(d < t ? t : d),
            style: { width: '100%', border: 'none', background: 'transparent', cursor: past ? 'default' : 'pointer', font: 'inherit', padding: '4px 0', borderRadius: 6,
              color: past ? 'var(--ui-text-quaternary)' : sel ? 'var(--ui-accent)' : 'var(--ui-text-secondary)' } },
            h('div', { style: { fontSize: 11 } }, WEEKDAYS[d.getDay()].slice(0, 3)),
            h('div', { style: { fontSize: 14, fontWeight: sel ? 700 : 500 } }, d.getDate()),
            h('div', { style: { height: 4, display: 'flex', justifyContent: 'center' } }, (byDay.get(key) || []).length && !past ? h('span', { style: { width: 4, height: 4, borderRadius: 2, background: 'var(--ui-text-quaternary)' } }) : null)))
      })),
    showOverdue ? [
      h(GroupHeader, { key: 'oh', title: 'Overdue', count: overdue.length, collapsed: ui.collapsed.has('g:overdue'), onToggle: () => ui.toggleCollapsed('g:overdue') }),
      !ui.collapsed.has('g:overdue') ? overdue.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true, dnd: 'drag' })) : null,
    ] : null,
    days.map((d) => {
      const key = isoDay(d)
      const list = (byDay.get(key) || []).filter((i) => !(key === today && isOverdue(i) && dueParts(i).key < today)).sort(smartSort(model))
      return h(DropBox, { key, onDrop: (id) => dropOnDay(model, id, key) },
        h(GroupHeader, { title: dayHeading(d), count: list.length || null }),
        list.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true, hideDue: true, dnd: 'drag' })),
        h(InlineAdd, { model, defaults: { due_string: key } }))
    }),
    h('div', { style: { padding: '16px 0', textAlign: 'center' } }, h('button', { type: 'button', style: S.chip, onClick: () => setStart(addDays(start, 14)) }, 'Show later')))
}

function LabelView({ model, label, ui }) {
  const list = model.active.filter((i) => (i.labels || []).some((l) => l.toLowerCase() === label.name.toLowerCase())).sort(smartSort(model))
  return h('div', null,
    h(Header, { title: label.name, icon: I.tag(20), sub: list.length ? `${list.length} task${list.length === 1 ? '' : 's'}` : null }),
    list.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true })),
    h(InlineAdd, { model, defaults: { labels: [label.name] } }),
    !list.length ? h(EmptyView, { title: 'No tasks with this label', text: `Add @${label.name} to a task name to tag it.` }) : null)
}

function FilterView({ model, filter, state, ui }) {
  const version = `${state?.sync?.last_sync}|${model.items.length}|${state?.sync?.pending}|${model.active.length}`
  const q = useQuery({ queryKey: qk('filter', filter.query, version), queryFn: () => rest('/filter', { method: 'POST', body: { query: filter.query } }), staleTime: 10000, refetchInterval: 15000, placeholderData: (old) => old, retry: false })
  const res = q.data
  return h('div', null,
    h(Header, { title: filter.name, icon: I.filter(20, colorOf(filter.color)), right: h('button', { type: 'button', style: S.iconBtn, title: 'Edit filter', onClick: () => ui.editFilter(filter) }, I.edit(15)) }),
    h('div', { style: { ...S.muted, marginTop: -8, marginBottom: 10, fontFamily: 'var(--font-mono, monospace)' } }, filter.query),
    q.error ? h('div', { style: { color: DUE_COLORS.overdue(), fontSize: 13, padding: '8px 0' } }, `Filter error: ${errText(q.error)}`) : null,
    res?.warnings?.length ? h('div', { style: { ...S.muted, padding: '4px 0 8px' } }, res.warnings.join(' · ')) : null,
    (res?.groups || []).map((g, gi) => {
      const list = g.item_ids.map((id) => model.byItem.get(id)).filter(Boolean).sort(smartSort(model))
      return h('div', { key: gi },
        res.groups.length > 1 ? h(GroupHeader, { title: g.query.trim(), count: list.length || null }) : null,
        list.map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true })),
        !list.length && res.groups.length === 1 ? h(EmptyView, { title: 'No tasks match this filter', text: 'Tasks that match will show up here.' }) : null)
    }),
    q.isLoading ? h('div', { style: S.muted }, 'Loading…') : null)
}

function FiltersLabelsView({ model, ui }) {
  return h('div', null,
    h(Header, { title: 'Filters & Labels' }),
    h(GroupHeader, { title: 'My Filters', right: h('button', { type: 'button', style: S.iconBtn, title: 'Add filter', onClick: () => ui.editFilter(null) }, I.plus(15)) }),
    model.filters.map((f) => h(ListRow, { key: f.id, icon: I.filter(16, colorOf(f.color)), label: f.name, sub: f.query, onClick: () => ui.go({ kind: 'filter', id: f.id }),
      actions: [{ icon: I.edit(14), title: 'Edit', run: () => ui.editFilter(f) }, { icon: I.trash(14), title: 'Delete', run: () => ui.confirm(`Delete filter "${f.name}"?`, '', () => send([{ type: 'filter_delete', args: { id: f.id } }])) }] })),
    h(GroupHeader, { title: 'Labels', right: h('button', { type: 'button', style: S.iconBtn, title: 'Add label', onClick: () => ui.editLabel(null) }, I.plus(15)) }),
    model.labels.map((l) => h(ListRow, { key: l.id, icon: I.tag(16), iconColor: colorOf(l.color), label: l.name,
      right: String(model.active.filter((i) => (i.labels || []).includes(l.name)).length || ''), onClick: () => ui.go({ kind: 'label', id: l.id }),
      actions: [{ icon: I.edit(14), title: 'Edit', run: () => ui.editLabel(l) }, { icon: I.trash(14), title: 'Delete', run: () => ui.confirm(`Delete label "${l.name}"?`, 'It is removed from every task.', () => send([{ type: 'label_delete', args: { id: l.id } }])) }] })))
}

function ListRow({ icon, iconColor, label, sub, right, onClick, actions = [] }) {
  const [hov, setHov] = useState(false)
  return h('div', { onClick, onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false),
    style: { display: 'flex', alignItems: 'center', gap: 10, padding: '9px 4px', borderBottom: S.border, cursor: 'pointer' } },
    h('span', { style: { color: iconColor || 'inherit', display: 'inline-flex' } }, icon),
    h('div', { style: { flex: 1, minWidth: 0 } }, h('div', { style: { fontSize: 14 } }, label), sub ? h('div', { style: { ...S.muted, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, sub) : null),
    right ? h('span', { style: S.muted }, right) : null,
    h('span', { style: { display: 'flex', opacity: hov ? 1 : 0 }, onClick: (e) => e.stopPropagation() }, actions.map((a, i) => h('button', { key: i, type: 'button', title: a.title, style: S.iconBtn, onClick: a.run }, a.icon))))
}

function SearchView({ model, ui, initial }) {
  const [q, setQ] = useState(initial || '')
  const ql = q.trim().toLowerCase()
  const items = ql ? model.active.filter((i) => (i.content || '').toLowerCase().includes(ql) || (i.description || '').toLowerCase().includes(ql)).sort(smartSort(model)) : []
  const projects = ql ? model.projects.filter((p) => p.name.toLowerCase().includes(ql)) : []
  const labels = ql ? model.labels.filter((l) => l.name.toLowerCase().includes(ql)) : []
  const filters = ql ? model.filters.filter((f) => f.name.toLowerCase().includes(ql)) : []
  return h('div', null,
    h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, border: S.border, borderRadius: 8, padding: '8px 10px', marginBottom: 14 } },
      I.search(16), h('input', { autoFocus: true, value: q, onChange: (e) => setQ(e.target.value), placeholder: 'Search tasks, projects, labels, filters', style: { ...S.input, fontSize: 14 } })),
    projects.length || labels.length || filters.length ? h('div', { style: { marginBottom: 6 } },
      projects.map((p) => h(ListRow, { key: p.id, icon: p.id === model.inboxId ? I.inbox(16) : I.hash(16, colorOf(p.color)), label: p.name, onClick: () => ui.go(p.id === model.inboxId ? { kind: 'inbox' } : { kind: 'project', id: p.id }) })),
      labels.map((l) => h(ListRow, { key: l.id, icon: I.tag(16), iconColor: colorOf(l.color), label: l.name, onClick: () => ui.go({ kind: 'label', id: l.id }) })),
      filters.map((f) => h(ListRow, { key: f.id, icon: I.filter(16, colorOf(f.color)), label: f.name, onClick: () => ui.go({ kind: 'filter', id: f.id }) }))) : null,
    ql ? h(GroupHeader, { title: 'Tasks', count: items.length || null }) : null,
    items.slice(0, 200).map((i) => h(TaskRow, { key: i._key, item: i, model, ui, showProject: true })),
    ql && !items.length && !projects.length && !labels.length && !filters.length ? h(EmptyView, { title: 'No results', text: `Nothing matches "${q.trim()}".` }) : null)
}

// ------------------------------------------------------------------ task detail modal
const MODALS = [] // Escape closes only the one on top
function Modal({ onClose, children, width = 860, top = '7vh' }) {
  const latest = useRef(onClose)
  latest.current = onClose
  useEffect(() => {
    const me = {}
    MODALS.push(me)
    const k = (e) => { if (e.key === 'Escape' && !e.defaultPrevented && MODALS[MODALS.length - 1] === me) { e.preventDefault(); latest.current() } }
    window.addEventListener('keydown', k)
    return () => { MODALS.splice(MODALS.indexOf(me), 1); window.removeEventListener('keydown', k) }
  }, [])
  return h('div', { onMouseDown: onClose, style: { position: 'absolute', inset: 0, zIndex: 900, background: 'rgba(0,0,0,0.38)', display: 'flex', justifyContent: 'center', alignItems: 'flex-start', paddingTop: top } },
    h('div', { onMouseDown: (e) => e.stopPropagation(), style: { ...S.panel, width: `min(${width}px, 94vw)`, maxHeight: '86vh', display: 'flex', flexDirection: 'column', overflow: 'hidden' } }, children))
}

// Comments typed but not posted, kept if the task is closed and opened again.
const DRAFTS = new Map()

function TaskDetail({ model, id, draftKey, focus, ui, onClose, order }) {
  const item = model.byItem.get(id)
  const [editTitle, setEditTitle] = useState(false)
  const [title, setTitle] = useState('')
  const titleWas = useRef('')
  const [desc, setDesc] = useState(item?.description || '')
  const [comment, setCommentState] = useState(DRAFTS.get(draftKey) || '')
  const setComment = (v) => { setCommentState(v); if (v.trim()) DRAFTS.set(draftKey, v); else DRAFTS.delete(draftKey) }
  const [addSub, setAddSub] = useState(focus === 'subtask')
  const [pop, setPop] = useState(null)
  const anchors = { proj: useRef(null), date: useRef(null), prio: useRef(null), label: useRef(null), more: useRef(null) }
  const commentRef = useRef(null)
  const fileRef = useRef(null)
  const posting = useRef(false)
  const saving = useRef(null)
  const [att, setAtt] = useState(null) // { name, uploading, file_attachment, error }
  // Take a description changed elsewhere, unless this one has unsaved typing.
  const savedDesc = useRef(item?.description || '')
  useEffect(() => {
    if (!item) return
    const next = item.description || '', before = savedDesc.current
    savedDesc.current = next
    setDesc((cur) => (cur === before ? next : cur))
  }, [item?.description])
  useEffect(() => { if (focus === 'comments') setTimeout(() => commentRef.current?.focus(), 50) }, [focus])
  if (!item) {
    const typed = [editTitle ? title : '', desc !== savedDesc.current ? desc : '', comment].filter((t) => t.trim()).join('\n\n')
    return h(Modal, { onClose }, h('div', { style: { padding: 30 } },
      h(EmptyView, { title: 'Task not found', text: 'It may have been completed or deleted.' }),
      typed ? h('div', null, h('div', { style: { ...S.muted, marginBottom: 6 } }, 'What you were typing:'),
        h('textarea', { readOnly: true, value: typed, rows: 5, style: { ...S.input, border: S.border, borderRadius: 8, padding: '8px 10px', fontSize: 13 } })) : null))
  }
  const proj = model.byProject.get(item.project_id)
  const sec = item.section_id ? model.bySection.get(item.section_id) : null
  const parent = item.parent_id ? model.byItem.get(item.parent_id) : null
  const kids = model.children.get(item.id) || []
  const notes = model.notesByItem.get(item.id) || []
  const due = dueInfo(item)
  const idx = order.indexOf(item.id)
  // Save an edited title or description. Resolves to false if the change was refused.
  const saveEdits = async () => {
    const args = { id: item.id }
    if (editTitle && title.trim() && title !== titleWas.current && title.trim() !== item.content) args.content = title.trim()
    if (desc !== (item.description || '')) args.description = desc
    if (Object.keys(args).length === 1) return true
    const json = JSON.stringify(args)
    if (saving.current?.json !== json) saving.current = { json, done: send([{ type: 'item_update', args }]) }
    const ok = !!await saving.current.done
    if (saving.current?.json === json) saving.current = null
    return ok
  }
  const saveTitle = async () => { if (await saveEdits()) setEditTitle(false) }
  const close = async () => { if (await saveEdits()) onClose() }
  const leaveTo = async (other) => { if (await saveEdits()) ui.openTask(other) }
  const postComment = async () => {
    if (posting.current || att?.uploading || (!comment.trim() && !att?.file_attachment)) return
    posting.current = true
    const ok = await send([{ type: 'note_add', args: { item_id: item.id, content: comment.trim(), ...(att?.file_attachment ? { file_attachment: att.file_attachment } : {}) } }])
    posting.current = false
    if (ok) { setComment(''); setAtt(null) }
  }
  const pickFile = async (file) => {
    if (!file) return
    setAtt({ name: file.name, uploading: true })
    try { setAtt({ name: file.name, file_attachment: await uploadFile(file) }) }
    catch (err) { setAtt(null); host.notify({ kind: 'error', message: `Upload failed: ${errText(err)}` }) }
  }
  const side = (label, node) => h('div', { style: { padding: '10px 0', borderBottom: S.border } }, h('div', { style: { ...S.muted, fontWeight: 600, marginBottom: 6 } }, label), node)
  const sideBtn = (ref, onClick, ...kids2) => h('button', { type: 'button', ref, onClick, style: { ...S.chip, border: 'none', padding: '4px 6px', width: '100%', justifyContent: 'flex-start', fontSize: 13 } }, ...kids2)
  return h(Modal, { onClose: close },
    h('div', { style: { display: 'flex', alignItems: 'center', gap: 6, padding: '10px 14px', borderBottom: S.border } },
      h('span', { style: { ...S.muted, display: 'inline-flex', alignItems: 'center', gap: 5, flex: 1, minWidth: 0 } },
        proj?.id === model.inboxId ? I.inbox(13) : I.hash(13, colorOf(proj?.color)),
        h('button', { type: 'button', onClick: async () => { if (await saveEdits()) ui.go(proj?.id === model.inboxId ? { kind: 'inbox' } : { kind: 'project', id: proj?.id }) }, style: { border: 'none', background: 'transparent', color: 'inherit', cursor: 'pointer', font: 'inherit', padding: 0 } }, proj?.id === model.inboxId ? 'Inbox' : proj?.name || ''),
        sec ? ` / ${sec.name}` : null, parent ? h('span', null, ' / ', h('button', { type: 'button', onClick: () => leaveTo(parent.id), style: { border: 'none', background: 'transparent', color: 'inherit', cursor: 'pointer', font: 'inherit', padding: 0, textDecoration: 'underline' } }, parent.content)) : null),
      h('button', { type: 'button', style: { ...S.iconBtn, opacity: idx > 0 ? 1 : 0.3 }, disabled: idx <= 0, title: 'Previous task', onClick: () => leaveTo(order[idx - 1]) }, I.up(16)),
      h('button', { type: 'button', style: { ...S.iconBtn, opacity: idx >= 0 && idx < order.length - 1 ? 1 : 0.3 }, disabled: idx < 0 || idx >= order.length - 1, title: 'Next task', onClick: () => leaveTo(order[idx + 1]) }, I.down(16)),
      h('button', { type: 'button', ref: anchors.more, style: S.iconBtn, onClick: () => setPop('more') }, I.more(16)),
      h('button', { type: 'button', style: S.iconBtn, onClick: close, title: 'Close' }, I.close(16))),
    h('div', { style: { display: 'flex', minHeight: 0, flex: 1 } },
      h('div', { style: { flex: 1, minWidth: 0, overflow: 'auto', padding: '16px 20px 20px' } },
        h('div', { style: { display: 'flex', gap: 10, alignItems: 'flex-start' } },
          h(Checkbox, { priority: item.priority, checked: item.checked, onToggle: () => { completeTask(item, ui.setUndo); if (!item.checked && !item.due?.is_recurring) close() } }),
          h('div', { style: { flex: 1, minWidth: 0 } },
            editTitle ? h('input', { autoFocus: true, value: title, onChange: (e) => setTitle(e.target.value), onBlur: saveTitle,
              onKeyDown: (e) => { if (e.key === 'Enter') saveTitle(); if (e.key === 'Escape') { e.stopPropagation(); setEditTitle(false) } },
              style: { ...S.input, fontSize: 19, fontWeight: 700, borderBottom: S.border } })
              : h('div', { onClick: () => { titleWas.current = item.content; setTitle(item.content); setEditTitle(true) }, style: { fontSize: 19, fontWeight: 700, cursor: 'text', wordBreak: 'break-word', textDecoration: item.checked ? 'line-through' : 'none' } }, renderMarkdown(item.content)),
            h('textarea', { value: desc, placeholder: 'Description', onChange: (e) => setDesc(e.target.value), onBlur: saveEdits, rows: Math.min(14, Math.max(2, desc.split('\n').length + 1)),
              style: { ...S.input, resize: 'vertical', fontSize: 13, marginTop: 8, color: 'var(--ui-text-secondary)', lineHeight: '19px' } }))),
        h('div', { style: { marginTop: 18, marginLeft: 28 } },
          h(GroupHeader, { title: 'Sub-tasks', count: kids.length ? `${kids.filter((k) => k.checked).length}/${kids.length}` : null }),
          kids.filter((k) => !k.checked).map((k) => h(TaskRow, { key: k._key, item: k, model, ui, nested: true })),
          addSub ? h('div', { style: { marginTop: 8 } }, h(TaskEditor, { model, defaults: { project_id: item.project_id, section_id: item.section_id, parent_id: item.id }, submitLabel: 'Add sub-task', onCancel: () => setAddSub(false), onDone: () => {} }))
            : h('button', { type: 'button', onClick: () => setAddSub(true), style: { ...S.chip, border: 'none', marginTop: 6, color: 'var(--ui-text-tertiary)' } }, I.plus(14), 'Add sub-task'),
          h(GroupHeader, { title: 'Comments', count: notes.length || null }),
          notes.map((n) => h(Comment, { key: n.id, note: n, ui })),
          h('div', { style: { display: 'flex', gap: 8, marginTop: 10, alignItems: 'flex-end' } },
            h('textarea', { ref: commentRef, value: comment, placeholder: 'Comment', rows: Math.min(6, Math.max(1, comment.split('\n').length)), onChange: (e) => setComment(e.target.value),
              onKeyDown: (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); postComment() } },
              style: { ...S.input, flex: 1, border: S.border, borderRadius: 8, padding: '8px 10px', fontSize: 13, resize: 'none' } }),
            h('input', { ref: fileRef, type: 'file', style: { display: 'none' }, onChange: (e) => { pickFile(e.target.files?.[0]); e.target.value = '' } }),
            h('button', { type: 'button', title: 'Attach a file', style: { ...S.iconBtn, width: 32, height: 32 }, onClick: () => fileRef.current?.click() }, I.clip(16)),
            h('button', { type: 'button', style: primaryBtn((!comment.trim() && !att?.file_attachment) || att?.uploading), disabled: (!comment.trim() && !att?.file_attachment) || !!att?.uploading, onClick: postComment }, 'Comment')),
          att ? h('div', { style: { ...S.chip, marginTop: 6, cursor: 'default' } }, I.clip(13), att.uploading ? `Uploading ${att.name}…` : att.name,
            !att.uploading ? h('span', { role: 'button', style: { display: 'inline-flex', cursor: 'pointer' }, onClick: () => setAtt(null) }, I.close(10)) : null) : null)),
      h('div', { style: { width: 250, flex: 'none', borderLeft: S.border, padding: '6px 16px', overflow: 'auto', background: 'color-mix(in srgb, var(--ui-text-primary) 3%, transparent)' } },
        side('Project', sideBtn(anchors.proj, () => setPop('proj'), proj?.id === model.inboxId ? I.inbox(14) : I.hash(14, colorOf(proj?.color)), h('span', null, `${proj?.id === model.inboxId ? 'Inbox' : proj?.name || ''}${sec ? ' / ' + sec.name : ''}`))),
        side('Date', sideBtn(anchors.date, () => setPop('date'), h('span', { style: { color: due?.color || 'inherit', display: 'inline-flex', alignItems: 'center', gap: 6 } }, due?.recurring ? I.repeat(14) : I.calendar(14), due ? due.text : 'No date'),
          due?.recurring ? h('span', { style: S.muted }, item.due.string) : null)),
        side('Priority', sideBtn(anchors.prio, () => setPop('prio'), h('span', { style: { color: PRIORITY[item.priority || 1].color(), display: 'inline-flex' } }, I.flag(14, item.priority > 1 ? PRIORITY[item.priority].color() : undefined)), PRIORITY[item.priority || 1].short)),
        side('Labels', h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 4 } },
          (item.labels || []).map((l) => h('span', { key: l, style: { ...S.chip, cursor: 'default' } }, l, h('span', { role: 'button', style: { display: 'inline-flex', cursor: 'pointer' }, onClick: () => send([{ type: 'item_update', args: { id: item.id, labels: item.labels.filter((x) => x !== l) } }]) }, I.close(10)))),
          h('button', { type: 'button', ref: anchors.label, style: { ...S.iconBtn, width: 24, height: 24 }, onClick: () => setPop('label') }, I.plus(14)))),
        side('Reminders', h(ReminderSection, { item, model })),
        !model.local && (model.collabsByProject.get(item.project_id) || []).length ? side('Assignee', h(AssigneeSection, { item, model })) : null,
        item.added_at ? h('div', { style: { ...S.muted, paddingTop: 12 } }, `Added ${new Date(item.added_at).toLocaleString()}`) : null)),
    pop === 'proj' ? h(ProjectPicker, { anchor: anchors.proj.current, model, value: { project_id: item.project_id, section_id: item.section_id }, onClose: () => setPop(null),
      onPick: (w) => send([{ type: 'item_move', args: w.section_id ? { id: item.id, section_id: w.section_id } : { id: item.id, project_id: w.project_id } }]) }) : null,
    pop === 'date' ? h(DatePicker, { local: model.local, anchor: anchors.date.current, current: item.due?.string, onClose: () => setPop(null), onPick: (s) => send([{ type: 'item_update', args: { id: item.id, due: s ? { string: s, lang: 'en' } : null } }]) }) : null,
    pop === 'prio' ? h(PriorityPicker, { anchor: anchors.prio.current, value: item.priority, onClose: () => setPop(null), onPick: (p) => send([{ type: 'item_update', args: { id: item.id, priority: p } }]) }) : null,
    pop === 'label' ? h(LabelPicker, { anchor: anchors.label.current, model, value: item.labels || [], onClose: () => setPop(null), onChange: (labels) => send([{ type: 'item_update', args: { id: item.id, labels } }]) }) : null,
    pop === 'more' ? h(Popover, { anchor: anchors.more.current, onClose: () => setPop(null), width: 200 },
      h(MenuItem, { icon: I.plus(15), label: 'Add sub-task', onClick: () => { setPop(null); setAddSub(true) } }),
      h(MenuItem, { icon: I.trash(15), danger: true, label: 'Delete task', onClick: () => { setPop(null); ui.confirm(`Delete "${item.content}"?`, model.local ? 'This deletes the task, its sub-tasks, comments and attachments. It can\'t be undone.' : 'This also deletes the task and its sub-tasks in Todoist.', () => { send([{ type: 'item_delete', args: { id: item.id } }]); onClose() }) } })) : null)
}

function Comment({ note, ui }) {
  const [hov, setHov] = useState(false)
  const att = note.file_attachment
  return h('div', { onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false), style: { padding: '10px 0', borderBottom: S.border, fontSize: 13, position: 'relative' } },
    h('div', { style: { ...S.muted, marginBottom: 3 } }, note.posted_at ? new Date(note.posted_at).toLocaleString() : '', note._pending ? ' · syncing' : ''),
    note.content ? h('div', { style: { whiteSpace: 'pre-wrap', wordBreak: 'break-word' } }, renderMarkdown(note.content)) : null,
    att ? h(Attachment, { att }) : null,
    hov ? h('button', { type: 'button', title: 'Delete comment', style: { ...S.iconBtn, position: 'absolute', right: 0, top: 8 }, onClick: () => ui.confirm('Delete this comment?', '', () => send([{ type: 'note_delete', args: { id: note.id } }])) }, I.trash(14)) : null)
}

// ------------------------------------------------------------------ mode: local only vs Todoist sync
const isLocal = (state) => (state?.mode || state?.sync?.mode) === 'local'

function ModeCard({ selected, title, text, onClick, disabled, note }) {
  return h('button', { type: 'button', disabled, onClick, style: { display: 'block', width: '100%', textAlign: 'left', font: 'inherit', cursor: disabled ? 'default' : 'pointer',
    padding: '12px 14px', marginBottom: 8, borderRadius: 8, color: 'var(--ui-text-primary)', opacity: disabled ? 0.55 : 1,
    border: selected ? '2px solid var(--ui-accent)' : '2px solid var(--ui-stroke-secondary)', background: selected ? 'color-mix(in srgb, var(--ui-accent) 8%, transparent)' : 'transparent' } },
  h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, fontWeight: 700, fontSize: 14 } },
    h('span', { style: { width: 14, height: 14, borderRadius: '50%', flex: 'none', border: `2px solid ${selected ? 'var(--ui-accent)' : 'var(--ui-text-quaternary)'}`, boxShadow: selected ? `inset 0 0 0 3px ${BG}` : 'none', background: selected ? 'var(--ui-accent)' : 'transparent' } }),
    title),
  h('div', { style: { ...S.muted, fontSize: 12.5, marginTop: 4, marginLeft: 22 } }, text),
  note ? h('div', { style: { fontSize: 12, marginTop: 4, marginLeft: 22, color: DUE_COLORS.tomorrow() } }, note) : null)
}

function SettingsDialog({ onClose }) {
  const q = useQuery({ queryKey: qk('settings'), queryFn: () => rest('/settings'), staleTime: 0 })
  const [choice, setChoice] = useState(null)
  const [busy, setBusy] = useState(false)
  const [confirmImport, setConfirmImport] = useState(false)
  const st = q.data
  const mode = choice || st?.mode
  const apply = async () => {
    if (!st || mode === st.mode) { onClose(); return }
    setBusy(true)
    try {
      const r = await rest('/settings', { method: 'POST', body: { mode } })
      queryClient.setQueryData(qk('state'), r.state)
      queryClient.invalidateQueries({ queryKey: qk() })
      host.notify({ kind: 'success', message: mode === 'local' ? 'Omnia Tasks is now local only — nothing is sent to Todoist.' : 'Omnia Tasks is syncing with your Todoist account.' })
      onClose()
    } catch (err) { host.notify({ kind: 'error', message: errText(err) }) }
    setBusy(false)
  }
  const doImport = async () => {
    setBusy(true)
    try {
      const r = await rest('/import-from-todoist', { method: 'POST', body: { confirm: true } })
      host.notify({ kind: 'success', message: `Copied ${r.copied.items} tasks and ${r.copied.projects} projects into Local.` })
      queryClient.invalidateQueries({ queryKey: qk() })
      setConfirmImport(false)
    } catch (err) { host.notify({ kind: 'error', message: errText(err) }) }
    setBusy(false)
  }
  const counts = (c) => (c ? `${c.tasks} task${c.tasks === 1 ? '' : 's'} · ${c.projects} project${c.projects === 1 ? '' : 's'}` : '')
  return h(Modal, { onClose, width: 520, top: '12vh' }, h('div', { style: { padding: 20 } },
    h('div', { style: { fontWeight: 700, fontSize: 16, marginBottom: 4 } }, 'Omnia Tasks settings'),
    h('div', { style: { ...S.muted, marginBottom: 14 } }, 'Each mode keeps its own tasks. Switching never copies, merges, or deletes anything.'),
    !st ? h('div', { style: S.muted }, q.error ? errText(q.error) : 'Loading…') : [
      h(ModeCard, { key: 'l', selected: mode === 'local', onClick: () => setChoice('local'), title: 'Local only',
        text: `Tasks stay on the computer running Hermes. No account needed, and nothing is sent to Todoist. ${counts(st.local_counts)}` }),
      h(ModeCard, { key: 't', selected: mode === 'todoist', onClick: () => setChoice('todoist'), disabled: !st.has_token, title: 'Sync with Todoist',
        text: `Two-way sync: your Todoist tasks are copied here, and changes you make here are sent to Todoist.${st.todoist_counts ? ' ' + counts(st.todoist_counts) : ''}`,
        note: st.has_token ? null : 'Needs your Todoist API token. Add it in Hermes under Settings → Plugins → Omnia Tasks, then reopen this dialog.' }),
      st.todoist_synced ? h('div', { key: 'imp', style: { borderTop: S.border, marginTop: 10, paddingTop: 12 } },
        h('div', { style: { fontWeight: 600, fontSize: 13 } }, 'Copy Todoist tasks into Local'),
        h('div', { style: { ...S.muted, marginTop: 2, marginBottom: 8 } }, 'One-time copy of your open Todoist tasks. Replaces everything in Local, including its history. Todoist is not changed.'),
        confirmImport
          ? h('div', { style: { display: 'flex', gap: 8, alignItems: 'center' } },
            h('span', { style: { fontSize: 12.5, color: DUE_COLORS.overdue(), flex: 1 } }, `Replace ${counts(st.local_counts)} in Local?`),
            h('button', { type: 'button', style: secondaryBtn, onClick: () => setConfirmImport(false) }, 'Cancel'),
            h('button', { type: 'button', disabled: busy, style: { ...S.btn, background: DUE_COLORS.overdue(), color: '#fff' }, onClick: doImport }, 'Replace and copy'))
          : h('button', { type: 'button', style: secondaryBtn, onClick: () => setConfirmImport(true) }, 'Copy into Local…')) : null,
    ],
    h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 18 } },
      h('button', { type: 'button', style: secondaryBtn, onClick: onClose }, 'Cancel'),
      h('button', { type: 'button', style: primaryBtn(busy || !st), disabled: busy || !st, onClick: apply }, st && mode !== st.mode ? `Switch to ${mode === 'local' ? 'Local only' : 'Todoist sync'}` : 'Done'))))
}

// Local attachments are served as base64 by the plugin backend and shown via blob URLs.
function useLocalFile(fid) {
  const q = useQuery({ queryKey: qk('file', fid), queryFn: () => rest(`/files/${fid}`), enabled: !!fid, staleTime: Infinity, retry: false })
  const [url, setUrl] = useState(null)
  useEffect(() => {
    if (!q.data) return
    const bytes = Uint8Array.from(atob(q.data.data_base64), (c) => c.charCodeAt(0))
    const u = URL.createObjectURL(new Blob([bytes], { type: q.data.file_type }))
    setUrl(u)
    return () => URL.revokeObjectURL(u)
  }, [q.data])
  return { url, error: q.error }
}

function Attachment({ att }) {
  const fid = att.local_file_id || (String(att.file_url || '').startsWith('local:') ? att.file_url.slice(6) : null)
  const local = useLocalFile(fid)
  const href = fid ? local.url : att.file_url
  const isImage = String(att.file_type || '').startsWith('image/') || att.resource_type === 'image'
  const src = fid ? local.url : att.image
  if (fid && local.error) return h('span', { style: { ...S.chip, marginTop: 6, cursor: 'default', color: DUE_COLORS.overdue() } }, I.clip(13), `${att.file_name} (missing)`)
  if (isImage && src) return h('a', { href, target: '_blank', rel: 'noreferrer', download: fid ? att.file_name : undefined },
    h('img', { src, alt: att.file_name, style: { maxWidth: 280, maxHeight: 180, borderRadius: 6, marginTop: 6, border: S.border, display: 'block' } }))
  return h('a', { href: href || undefined, target: '_blank', rel: 'noreferrer', download: fid ? att.file_name : undefined, style: { ...S.chip, marginTop: 6, textDecoration: 'none' } },
    I.clip(13), att.file_name || 'Attachment', att.file_size ? h('span', { style: S.faint }, ` ${Math.max(1, Math.round(att.file_size / 1024))} KB`) : null)
}

// Local mode has no Todoist servers to send reminders, so Hermes raises them while the app is open.
function reminderFireTime(r, item) {
  if (r.type === 'relative') {
    const p = dueParts(item)
    return p?.hasTime ? p.date.getTime() - Number(r.minute_offset || 0) * 60000 : null
  }
  const p = r.due?.date ? dueParts({ due: r.due }) : null
  return p ? (p.hasTime ? p.date.getTime() : new Date(p.day).setHours(9, 0, 0, 0)) : null
}
function startLocalReminders(ctx) {
  const FIRED = `${ID}:fired-reminders`
  let last = Date.now() - 60000
  const tick = async () => {
    let state = queryClient.getQueryData(qk('state'))
    try { if (!state) state = await ctx.rest('/state?sync=0') } catch { return }
    if (!isLocal(state)) { last = Date.now(); return }
    const now = Date.now()
    const fired = readLS(FIRED, {})
    const items = new Map((state.items || []).map((i) => [i.id, i]))
    for (const r of state.reminders || []) {
      const it = items.get(r.item_id)
      if (!it || it.checked) continue
      const at = reminderFireTime(r, it)
      const key = `${r.id}@${at}`
      if (at && at > last && at <= now && !fired[key]) {
        fired[key] = now
        host.notify({ kind: 'info', message: `Reminder: ${it.content}` })
        haptic('tap')
      }
    }
    for (const k of Object.keys(fired)) if (now - fired[k] > 7 * 86400000) delete fired[k]
    writeLS(FIRED, fired)
    last = now
  }
  ctx.setInterval(tick, 30000) // cleared by the host when the plugin is turned off
  ctx.setTimeout(tick, 3000)
}

// ------------------------------------------------------------------ dialogs: confirm / prompt / project / label / filter
function ConfirmBox({ title, text, onYes, onClose, yes = 'Delete' }) {
  return h(Modal, { onClose, width: 420, top: '22vh' }, h('div', { style: { padding: 20 } },
    h('div', { style: { fontWeight: 700, fontSize: 15, marginBottom: 8 } }, title), text ? h('div', { style: { ...S.muted, fontSize: 13, marginBottom: 16 } }, text) : null,
    h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 12 } },
      h('button', { type: 'button', style: secondaryBtn, onClick: onClose }, 'Cancel'),
      h('button', { type: 'button', autoFocus: true, style: { ...S.btn, background: DUE_COLORS.overdue(), color: '#fff' }, onClick: () => { onYes(); onClose() } }, yes))))
}

function FormDialog({ title, fields, initial, onSave, onClose, saveLabel = 'Save' }) {
  const [v, setV] = useState(initial)
  const ok = fields.every((f) => !f.required || String(v[f.key] || '').trim())
  const busy = useRef(false)
  const save = async () => { // stays open, with everything typed, if the change is refused
    if (!ok || busy.current) return
    busy.current = true
    try { if (await onSave(v)) onClose() } finally { busy.current = false }
  }
  return h(Modal, { onClose, width: 460, top: '16vh' }, h('div', { style: { padding: 20 }, onKeyDown: (e) => { if (e.key === 'Enter' && e.target.tagName === 'INPUT') { e.preventDefault(); save() } } },
    h('div', { style: { fontWeight: 700, fontSize: 16, marginBottom: 14 } }, title),
    fields.map((f, i) => h('label', { key: f.key, style: { display: 'block', marginBottom: 12 } },
      h('div', { style: { ...S.muted, fontWeight: 600, marginBottom: 4 } }, f.label),
      f.type === 'color' ? h('div', { style: { display: 'flex', flexWrap: 'wrap', gap: 6 } }, Object.entries(PROJECT_COLORS).map(([name, hex]) => h('button', { key: name, type: 'button', title: name.replace('_', ' '),
        onClick: () => setV({ ...v, [f.key]: name }), style: { width: 20, height: 20, borderRadius: '50%', background: hex, border: v[f.key] === name ? '2px solid var(--ui-text-primary)' : '2px solid transparent', cursor: 'pointer', padding: 0 } })))
        : f.type === 'select' ? h('select', { value: v[f.key] || '', onChange: (e) => setV({ ...v, [f.key]: e.target.value || null }), style: { ...S.input, border: S.border, borderRadius: 6, padding: '7px 9px', background: 'var(--ui-bg-editor, transparent)' } },
          f.options.map((o) => h('option', { key: o.value, value: o.value }, o.label)))
          : f.type === 'checkbox' ? h('input', { type: 'checkbox', checked: !!v[f.key], onChange: (e) => setV({ ...v, [f.key]: e.target.checked }) })
            : h('input', { autoFocus: i === 0, value: v[f.key] || '', placeholder: f.placeholder, onChange: (e) => setV({ ...v, [f.key]: e.target.value }),
              style: { ...S.input, border: S.border, borderRadius: 6, padding: '7px 9px', fontFamily: f.mono ? 'var(--font-mono, monospace)' : 'inherit' } }),
      f.hint ? h('div', { style: { ...S.muted, marginTop: 4 } }, f.hint) : null)),
    h('div', { style: { display: 'flex', justifyContent: 'flex-end', gap: 8, marginTop: 16 } },
      h('button', { type: 'button', style: secondaryBtn, onClick: onClose }, 'Cancel'),
      h('button', { type: 'button', style: primaryBtn(!ok), disabled: !ok, onClick: save }, saveLabel))))
}

// ------------------------------------------------------------------ sidebar
function SideItem({ icon, label, count, active, onClick, depth = 0, onToggle, collapsed, hasKids, color, actions }) {
  const [hov, setHov] = useState(false)
  return h('div', { onClick, onMouseEnter: () => setHov(true), onMouseLeave: () => setHov(false),
    style: { display: 'flex', alignItems: 'center', gap: 8, padding: `5px 8px 5px ${8 + depth * 16}px`, borderRadius: 6, cursor: 'pointer', fontSize: 13.5, position: 'relative',
      background: active ? 'color-mix(in srgb, var(--ui-accent) 16%, transparent)' : hov ? S.hover : 'transparent', color: active ? 'var(--ui-accent)' : 'var(--ui-text-primary)', fontWeight: active ? 600 : 400 } },
    h('span', { style: { color: color || (active ? 'var(--ui-accent)' : 'var(--ui-text-tertiary)'), display: 'inline-flex' } }, icon),
    h('span', { style: { flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, label),
    hov && actions ? actions : (count ? h('span', { style: { ...S.muted, fontSize: 12 } }, count) : null),
    hasKids ? h('button', { type: 'button', onClick: (e) => { e.stopPropagation(); onToggle() }, style: { ...S.iconBtn, width: 18, height: 18, opacity: hov ? 1 : 0 } }, I.chevron(12, !collapsed)) : null)
}

function SideGroup({ title, open, onToggle, action, children }) {
  return h('div', { style: { marginTop: 14 } },
    h('div', { style: { display: 'flex', alignItems: 'center', padding: '4px 8px', fontSize: 12.5, fontWeight: 700, color: 'var(--ui-text-secondary)' } },
      h('span', { style: { flex: 1, cursor: 'pointer' }, onClick: onToggle }, title), action,
      h('button', { type: 'button', onClick: onToggle, style: { ...S.iconBtn, width: 20, height: 20 } }, I.chevron(12, open))),
    open ? children : null)
}

function SyncBadge({ state, onSync }) {
  const s = state?.sync || {}
  if (isLocal(state)) return h('button', { type: 'button', onClick: onSync, title: 'Tasks are stored only on the computer running Hermes. Click to change.',
    style: { ...S.chip, border: 'none', gap: 6, padding: '3px 6px' } },
    h('span', { style: { width: 7, height: 7, borderRadius: 4, background: 'var(--ui-text-tertiary)', flex: 'none' } }), h('span', null, 'Local only'))
  const syncing = s.syncing
  const color = !state ? 'var(--ui-text-tertiary)' : s.online === false ? DUE_COLORS.overdue() : s.pending ? DUE_COLORS.tomorrow() : DUE_COLORS.today()
  const text = !state ? 'Not loaded' : !state.configured ? 'No Todoist token' : syncing ? 'Syncing…' : s.online === false ? `Offline${s.pending ? ` · ${s.pending} queued` : ''}` : s.pending ? `${s.pending} pending` : s.last_sync ? 'Synced' : 'Not synced'
  return h('button', { type: 'button', onClick: onSync, title: s.error || (s.last_sync ? `Last sync ${new Date(s.last_sync).toLocaleTimeString()}` : 'Sync now'),
    style: { ...S.chip, border: 'none', gap: 6, padding: '3px 6px' } },
    h('span', { style: { width: 7, height: 7, borderRadius: 4, background: color, flex: 'none' } }), h('span', null, text),
    h('span', { style: { display: 'inline-flex', animation: syncing ? 'tdspin 1s linear infinite' : 'none' } }, I.sync(13)))
}

function Sidebar({ model, state, view, ui }) {
  const [open, setOpen] = useState(() => readLS(`${ID}:side`, { fav: true, projects: true }))
  const toggle = (k) => { const n = { ...open, [k]: !open[k] }; setOpen(n); writeLS(`${ID}:side`, n) }
  const is = (kind, id) => view.kind === kind && (id === undefined || view.id === id)
  const favs = [
    ...model.projects.filter((p) => p.is_favorite && p.id !== model.inboxId).map((p) => ({ key: 'p' + p.id, icon: I.hash(16, colorOf(p.color)), label: p.name, count: model.countByProject.get(p.id), go: { kind: 'project', id: p.id } })),
    ...model.labels.filter((l) => l.is_favorite).map((l) => ({ key: 'l' + l.id, icon: I.tag(16), color: colorOf(l.color), label: l.name, go: { kind: 'label', id: l.id } })),
    ...model.filters.filter((f) => f.is_favorite).map((f) => ({ key: 'f' + f.id, icon: I.filter(16, colorOf(f.color)), label: f.name, go: { kind: 'filter', id: f.id } })),
  ]
  const projRows = []
  const walk = (k, depth) => {
    for (const p of model.projChildren.get(k) || []) {
      if (p.id === model.inboxId) continue
      const hasKids = (model.projChildren.get(p.id) || []).length > 0
      projRows.push({ p, depth, hasKids })
      if (hasKids && !ui.collapsed.has('p:' + p.id)) walk(p.id, depth + 1)
    }
  }
  walk('root', 0)
  const user = state?.user || {}
  return h('div', { style: { width: 268, flex: 'none', borderRight: S.border, display: 'flex', flexDirection: 'column', minHeight: 0, background: 'color-mix(in srgb, var(--ui-text-primary) 2.5%, transparent)' } },
    h('div', { style: { display: 'flex', alignItems: 'center', gap: 8, padding: '12px 12px 6px' } },
      h('span', { style: { width: 26, height: 26, borderRadius: '50%', background: 'var(--ui-accent)', color: BG, display: 'inline-flex', alignItems: 'center', justifyContent: 'center', fontWeight: 700, fontSize: 12 } }, (user.full_name || 'T').slice(0, 1)),
      h('span', { style: { fontWeight: 600, fontSize: 13.5, flex: 1, minWidth: 0, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' } }, user.full_name || 'Omnia Tasks'),
      h(SyncBadge, { state, onSync: isLocal(state) ? ui.openSettings : ui.syncNow }),
      h('button', { type: 'button', title: 'Settings: local only or Todoist sync', style: { ...S.iconBtn, width: 22, height: 22 }, onClick: ui.openSettings }, I.gear(14))),
    h('div', { style: { overflow: 'auto', flex: 1, padding: '4px 8px 16px' } },
      h('div', { onClick: () => ui.quickAdd(), style: { display: 'flex', alignItems: 'center', gap: 8, padding: '7px 8px', borderRadius: 6, cursor: 'pointer', color: 'var(--ui-accent)', fontWeight: 600, fontSize: 13.5 } },
        h('span', { style: { width: 20, height: 20, borderRadius: '50%', background: 'var(--ui-accent)', color: BG, display: 'inline-flex', alignItems: 'center', justifyContent: 'center' } }, I.plus(14)), 'Add task'),
      h(SideItem, { icon: I.search(17), label: 'Search', active: is('search'), onClick: () => ui.go({ kind: 'search' }) }),
      h(SideItem, { icon: I.inbox(17), label: 'Inbox', count: model.countByProject.get(model.inboxId), active: is('inbox'), onClick: () => ui.go({ kind: 'inbox' }) }),
      h(SideItem, { icon: h('span', { style: { position: 'relative', display: 'inline-flex' } }, I.calendar(17), h('span', { style: { position: 'absolute', left: 0, right: 0, top: 6.5, textAlign: 'center', fontSize: 7.5, fontWeight: 700 } }, new Date().getDate())), label: 'Today', count: model.todayCount, active: is('today'), onClick: () => ui.go({ kind: 'today' }) }),
      h(SideItem, { icon: I.upcoming(17), label: 'Upcoming', active: is('upcoming'), onClick: () => ui.go({ kind: 'upcoming' }) }),
      h(SideItem, { icon: I.grid(17), label: 'Filters & Labels', active: is('filters-labels'), onClick: () => ui.go({ kind: 'filters-labels' }) }),
      h(SideItem, { icon: I.checkCircle(17), label: 'Completed', active: is('completed'), onClick: () => ui.go({ kind: 'completed' }) }),
      favs.length ? h(SideGroup, { title: 'Favorites', open: open.fav, onToggle: () => toggle('fav') },
        favs.map((f) => h(SideItem, { key: f.key, icon: f.icon, color: f.color, label: f.label, count: f.count, active: is(f.go.kind, f.go.id), onClick: () => ui.go(f.go) }))) : null,
      h(SideGroup, { title: 'My Projects', open: open.projects, onToggle: () => toggle('projects'),
        action: h('button', { type: 'button', title: 'Add project', onClick: () => ui.editProject(null), style: { ...S.iconBtn, width: 20, height: 20 } }, I.plus(14)) },
        projRows.map(({ p, depth, hasKids }) => h(SideItem, { key: p.id, icon: I.hash(16, colorOf(p.color)), label: p.name, depth, hasKids, collapsed: ui.collapsed.has('p:' + p.id),
          onToggle: () => ui.toggleCollapsed('p:' + p.id), count: model.countByProject.get(p.id), active: is('project', p.id), onClick: () => ui.go({ kind: 'project', id: p.id }) })))))
}

// ------------------------------------------------------------------ page
// A fresh page per agent and connection: nothing typed or shown for one carries over to another.
function TasksPage({ ctx }) {
  const profile = useValue(host.state.profile), connection = useValue(host.state.connectionId)
  return h(AgentTasks, { key: `${connection || ''}|${profile || ''}`, ctx })
}

function AgentTasks({ ctx }) {
  ctxRef = ctx
  const q = useQuery({ queryKey: qk('state'), queryFn: () => rest('/state'), refetchInterval: 15000, staleTime: 3000 })
  const state = q.data
  const model = useMemo(() => buildModel(state), [state])
  WEEK_START = Number(state?.user?.start_day ?? 1) % 7
  const [view, setView] = useState(() => readLS(LS_VIEW, { kind: 'today' }))
  const [collapsed, setCollapsed] = useState(() => new Set(readLS(LS_COLLAPSED, [])))
  const [detail, setDetail] = useState(null)
  const [quick, setQuick] = useState(null)
  const [dialog, setDialog] = useState(null)
  const [undo, setUndo] = useState(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [upcomingLayout, setUpcomingLayoutState] = useState(() => readLS(`${ID}:upcoming-layout`, 'list'))
  const orderRef = useRef([])
  const mainRef = useRef(null)

  const go = useCallback((v) => { setView(v); writeLS(LS_VIEW, v); setDetail(null); if (mainRef.current) mainRef.current.scrollTop = 0 }, [])
  const syncNow = useCallback(async (full) => {
    try {
      const r = await rest('/sync', { method: 'POST', body: { full: !!full } })
      setState(r.state)
      if (r.offline) host.notify({ kind: 'warning', message: 'Todoist is unreachable — changes stay queued locally.' })
    } catch (err) { host.notify({ kind: 'error', message: `Todoist sync failed: ${errText(err)}` }) }
  }, [])
  const ui = useMemo(() => ({
    collapsed,
    toggleCollapsed: (k) => setCollapsed((old) => { const n = new Set(old); n.has(k) ? n.delete(k) : n.add(k); writeLS(LS_COLLAPSED, [...n]); return n }),
    openTask: (id, focus) => setDetail({ id, focus, n: Date.now() }),
    go, syncNow, setUndo, upcomingLayout, openSettings: () => setSettingsOpen(true),
    setUpcomingLayout: (v) => { setUpcomingLayoutState(v); writeLS(`${ID}:upcoming-layout`, v) },
    quickAdd: (defaults) => setQuick({ defaults: defaults || {} }),
    confirm: (title, text, onYes) => setDialog({ kind: 'confirm', title, text, onYes }),
    prompt: (title, value, onSave) => setDialog({ kind: 'form', title, fields: [{ key: 'v', label: 'Name', required: true }], initial: { v: value }, onSave: (x) => onSave(x.v.trim()) }),
    editProject: (p) => setDialog({ kind: 'form', title: p ? 'Edit project' : 'Add project', saveLabel: p ? 'Save' : 'Add',
      fields: [{ key: 'name', label: 'Name', required: true }, { key: 'color', label: 'Color', type: 'color' },
        { key: 'parent_id', label: 'Parent project', type: 'select', options: [{ value: '', label: 'No parent' }, ...model.projects.filter((x) => x.id !== model.inboxId && !(p && inProject(model, x.id, p.id))).map((x) => ({ value: x.id, label: x.name }))] },
        { key: 'is_favorite', label: 'Add to favorites', type: 'checkbox' }],
      initial: p ? { name: p.name, color: p.color, parent_id: p.parent_id || '', is_favorite: !!p.is_favorite } : { name: '', color: 'charcoal', parent_id: '', is_favorite: false },
      onSave: (v) => {
        if (p) {
          const cmds = [{ type: 'project_update', args: { id: p.id, name: v.name.trim(), color: v.color, is_favorite: !!v.is_favorite } }]
          if ((v.parent_id || null) !== (p.parent_id || null)) cmds.push({ type: 'project_move', args: { id: p.id, parent_id: v.parent_id || null } })
          return send(cmds)
        }
        return send([{ type: 'project_add', args: { name: v.name.trim(), color: v.color, is_favorite: !!v.is_favorite, ...(v.parent_id ? { parent_id: v.parent_id } : {}) } }])
      } }),
    editLabel: (l) => setDialog({ kind: 'form', title: l ? 'Edit label' : 'Add label', saveLabel: l ? 'Save' : 'Add',
      fields: [{ key: 'name', label: 'Label name', required: true }, { key: 'color', label: 'Color', type: 'color' }, { key: 'is_favorite', label: 'Add to favorites', type: 'checkbox' }],
      initial: l ? { name: l.name, color: l.color, is_favorite: !!l.is_favorite } : { name: '', color: 'charcoal', is_favorite: false },
      onSave: (v) => send([l ? { type: 'label_update', args: { id: l.id, name: v.name.trim(), color: v.color, is_favorite: !!v.is_favorite } } : { type: 'label_add', args: { name: v.name.trim(), color: v.color, is_favorite: !!v.is_favorite } }]) }),
    editFilter: (f) => setDialog({ kind: 'form', title: f ? 'Edit filter' : 'Add filter', saveLabel: f ? 'Save' : 'Add',
      fields: [{ key: 'name', label: 'Filter name', required: true }, { key: 'query', label: 'Filter query', required: true, mono: true, placeholder: '(today | overdue) & #Work', hint: 'Filter syntax: today, overdue, 7 days, p1, #Project, ##Project, /Section, @label, search: text, no date — with & | ! ( ) and , for groups.' },
        { key: 'color', label: 'Color', type: 'color' }, { key: 'is_favorite', label: 'Add to favorites', type: 'checkbox' }],
      initial: f ? { name: f.name, query: f.query, color: f.color, is_favorite: !!f.is_favorite } : { name: '', query: '', color: 'charcoal', is_favorite: false },
      onSave: (v) => send([f ? { type: 'filter_update', args: { id: f.id, name: v.name.trim(), query: v.query.trim(), color: v.color, is_favorite: !!v.is_favorite } } : { type: 'filter_add', args: { name: v.name.trim(), query: v.query.trim(), color: v.color, is_favorite: !!v.is_favorite } }]) }),
  }), [collapsed, go, syncNow, model, upcomingLayout])

  // keyboard shortcuts (the same letters Todoist uses)
  useEffect(() => {
    let gPending = 0
    const onKey = (e) => {
      const tg = e.target
      if (e.metaKey || e.ctrlKey || e.altKey) return
      if (tg && (tg.tagName === 'INPUT' || tg.tagName === 'TEXTAREA' || tg.tagName === 'SELECT' || tg.isContentEditable)) return
      if (quick || dialog) return
      if (Date.now() - gPending < 1200) {
        const map = { i: { kind: 'inbox' }, t: { kind: 'today' }, u: { kind: 'upcoming' }, v: { kind: 'filters-labels' }, f: { kind: 'filters-labels' } }
        gPending = 0
        if (map[e.key]) { e.preventDefault(); go(map[e.key]) }
        return
      }
      if (e.key === 'q' || e.key === 'a') { e.preventDefault(); ui.quickAdd(currentDefaults()) }
      else if (e.key === '/') { e.preventDefault(); go({ kind: 'search' }) }
      else if (e.key === 'g') gPending = Date.now()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  })
  useEffect(() => {
    const fn = (evt) => { if (evt.type === 'quick-add') setQuick({ defaults: {} }); if (evt.type === 'settings') setSettingsOpen(true) }
    bus.add(fn)
    if (pendingQuick) { pendingQuick = false; setQuick({ defaults: {} }) }
    if (pendingSettings) { pendingSettings = false; setSettingsOpen(true) }
    return () => bus.delete(fn)
  }, [])
  useEffect(() => { if (!undo) return; const t = setTimeout(() => setUndo(null), 6000); return () => clearTimeout(t) }, [undo])
  const detailId = detail && (model.byItem.has(detail.id) ? detail.id : model.real(detail.id)) // follows the swap to a real id
  const detailKey = detail && model.keyOf(detail.id)

  const currentDefaults = () => {
    if (view.kind === 'project') return { project_id: view.id }
    if (view.kind === 'today') return { due_string: 'today' }
    if (view.kind === 'label') { const l = model.labels.find((x) => x.id === view.id); return l ? { labels: [l.name] } : {} }
    return {}
  }

  let body
  if (!state && q.isLoading) body = h('div', { style: { ...S.muted, padding: 40 } }, 'Loading tasks…')
  else if (q.error && !state) body = notOnThisAgent(q.error)
    ? h(EmptyView, { title: OFF_TITLE, text: 'Switch to an agent that has it, or add it to this one in Hermes under Capabilities → Plugins.' })
    : h(EmptyView, { title: "Omnia Tasks can't load", text: errText(q.error) })
  else if (state && !state.configured && !state.sync?.has_synced) body = h('div', null,
    h(EmptyView, { title: 'Todoist sync needs a token', text: 'Add your Todoist API token in Hermes under Settings → Plugins → Omnia Tasks, or use Omnia Tasks without an account.' }),
    h('div', { style: { textAlign: 'center' } }, h('button', { type: 'button', style: primaryBtn(false), onClick: ui.openSettings }, 'Choose a mode…')))
  else if (state?.mode === 'todoist' && !state.sync?.last_sync && !state.sync?.error) body = h('div', { style: { ...S.muted, padding: 40 } }, 'Getting your tasks from Todoist…')
  else if (view.kind === 'inbox') body = model.byProject.get(model.inboxId) ? h(ProjectView, { model, project: model.byProject.get(model.inboxId), ui }) : h('div', { style: S.muted }, 'Syncing…')
  else if (view.kind === 'today') body = h(TodayView, { model, ui })
  else if (view.kind === 'upcoming') body = h(UpcomingView, { model, ui })
  else if (view.kind === 'filters-labels') body = h(FiltersLabelsView, { model, ui })
  else if (view.kind === 'search') body = h(SearchView, { model, ui })
  else if (view.kind === 'completed') body = h(CompletedView, { model, ui })
  else if (view.kind === 'project') { const p = model.byProject.get(resolveId(state, view.id)); body = p ? h(ProjectView, { key: p._key, model, project: p, ui }) : h(EmptyView, { title: 'Project not found', text: 'It may have been deleted or archived.' }) }
  else if (view.kind === 'label') { const l = model.labels.find((x) => x.id === resolveId(state, view.id)); body = l ? h(LabelView, { key: l._key, model, label: l, ui }) : h(EmptyView, { title: 'Label not found', text: '' }) }
  else if (view.kind === 'filter') { const f = model.filters.find((x) => x.id === resolveId(state, view.id)); body = f ? h(FilterView, { key: f._key, model, filter: f, state, ui }) : h(EmptyView, { title: 'Filter not found', text: '' }) }

  // detail navigation order = currently rendered root rows
  useEffect(() => {
    if (!mainRef.current) return
    orderRef.current = [...mainRef.current.querySelectorAll('[data-task-id]')].map((n) => n.getAttribute('data-task-id'))
  })

  const errors = state?.sync?.errors || []
  const settleErrors = async (path) => {
    const key = qk('state')
    try { await rest(path, { method: 'POST' }); queryClient.invalidateQueries({ queryKey: key }); refreshSoon(key) }
    catch (err) { host.notify({ kind: 'error', message: errText(err) }) }
  }
  const noticeStyle = { margin: '10px auto 0', maxWidth: 820, maxHeight: 220, overflow: 'auto', padding: '8px 12px', borderRadius: 8, fontSize: 12.5, border: S.border }
  const viewProject = view.kind === 'inbox' ? model.byProject.get(model.inboxId) : view.kind === 'project' ? model.byProject.get(resolveId(state, view.id)) : null
  const wide = (viewProject && ['board', 'calendar'].includes(viewProject.view_style)) || (view.kind === 'upcoming' && upcomingLayout === 'calendar')
  return h('div', { style: { position: 'relative', display: 'flex', height: '100%', minHeight: 0, color: 'var(--ui-text-primary)', fontSize: 14 } },
    h('style', null, '@keyframes tdspin { to { transform: rotate(360deg) } }'),
    h(Sidebar, { model, state, view, ui }),
    h('div', { ref: mainRef, style: { flex: 1, minWidth: 0, overflow: 'auto' } },
      q.error && state ? h('div', { style: { ...noticeStyle, color: DUE_COLORS.overdue(), borderColor: DUE_COLORS.overdue() } }, `Can't reach Omnia Tasks, so this may be out of date: ${errText(q.error)}`) : null,
      errors.length ? h('div', { style: { ...noticeStyle, borderColor: DUE_COLORS.overdue() } },
        h('div', { style: { color: DUE_COLORS.overdue(), fontWeight: 600 } }, `Todoist refused ${errors.length === 1 ? 'a change' : errors.length + ' changes'}. What you typed is kept here until you dismiss it.`),
        errors.map((e) => h('div', { key: e.seq, style: { marginTop: 6, userSelect: 'text', whiteSpace: 'pre-wrap', wordBreak: 'break-word' } }, e.text ? `${e.text}\n` : null, h('span', { style: S.muted }, `${e.command.replace('_', ' ')}: ${e.message}`))),
        h('div', { style: { display: 'flex', gap: 8, marginTop: 8 } },
          h('button', { type: 'button', style: secondaryBtn, onClick: () => settleErrors('/errors/retry') }, 'Try again'),
          h('button', { type: 'button', style: secondaryBtn, onClick: () => settleErrors('/errors/clear') }, 'Dismiss'))) : null,
      h('div', { style: { maxWidth: wide ? 'none' : 820, margin: '0 auto', padding: wide ? '24px 28px 60px' : '30px 40px 80px' } }, body)),
    detail ? h(TaskDetail, { key: detailKey, draftKey: detailKey, model, id: detailId, focus: detail.focus, ui, order: orderRef.current, onClose: () => setDetail(null) }) : null,
    quick ? h(Modal, { onClose: () => setQuick(null), width: 620, top: '14vh' }, h('div', { style: { padding: 4 } },
      h(TaskEditor, { closes: true, model, defaults: quick.defaults, onCancel: () => setQuick(null), onDone: () => setQuick(null) }))) : null,
    dialog?.kind === 'confirm' ? h(ConfirmBox, { title: dialog.title, text: dialog.text, onYes: dialog.onYes, onClose: () => setDialog(null) }) : null,
    dialog?.kind === 'form' ? h(FormDialog, { ...dialog, onClose: () => setDialog(null) }) : null,
    settingsOpen ? h(SettingsDialog, { onClose: () => setSettingsOpen(false) }) : null,
    undo ? h('div', { style: { ...S.panel, position: 'fixed', left: 24, bottom: 24, zIndex: 950, padding: '10px 14px', display: 'flex', gap: 14, alignItems: 'center', fontSize: 13 } },
      h('span', null, undo.text),
      !undo.recurring ? h('button', { type: 'button', style: { ...S.chip, border: 'none', color: 'var(--ui-accent)', fontWeight: 700 }, onClick: () => { send([{ type: 'item_uncomplete', args: { id: undo.id } }]); setUndo(null) } }, 'Undo') : null,
      h('button', { type: 'button', style: S.iconBtn, onClick: () => setUndo(null) }, I.close(13))) : null)
}

let pendingQuick = false
let pendingSettings = false

export default {
  id: ID,
  name: 'Omnia Tasks',
  defaultEnabled: true,
  register(ctx) {
    ctxRef = ctx
    startLocalReminders(ctx)
    ctx.registerMany([
      { id: 'page', area: ROUTES_AREA, data: { path: PATH }, render: () => h(TasksPage, { ctx }) },
      { id: 'nav', area: SIDEBAR_NAV_AREA, data: { path: PATH, label: 'Omnia Tasks', codicon: 'checklist' } },
      { id: 'open', area: PALETTE_AREA, data: { id: `${ID}.open`, label: 'Omnia Tasks: Open', keywords: ['omnia', 'todoist', 'tasks', 'todo', 'today'], run: () => { haptic('tap'); host.navigate(PATH) } } },
      { id: 'quick', area: PALETTE_AREA, data: { id: `${ID}.quick-add`, label: 'Omnia Tasks: Quick add task', keywords: ['omnia', 'todoist', 'add', 'task', 'quick'],
        run: () => { haptic('tap'); if (bus.size) emit({ type: 'quick-add' }); else { pendingQuick = true; host.navigate(PATH) } } } },
      { id: 'settings', area: PALETTE_AREA, data: { id: `${ID}.settings`, label: 'Omnia Tasks: Settings (local only / Todoist sync)', keywords: ['omnia', 'todoist', 'settings', 'local', 'offline', 'api', 'mode'],
        run: () => { haptic('tap'); if (bus.size) emit({ type: 'settings' }); else { pendingSettings = true; host.navigate(PATH) } } } },
      { id: 'sync', area: PALETTE_AREA, data: { id: `${ID}.sync`, label: 'Omnia Tasks: Sync with Todoist now', keywords: ['omnia', 'todoist', 'sync', 'refresh'],
        run: () => { ctx.rest('/sync', { method: 'POST', body: {} }).then((r) => { setState(r.state); host.notify({ kind: r.ok ? 'success' : 'warning', message: r.local ? 'Local only — nothing to sync.' : r.ok ? 'Todoist synced' : 'Todoist unreachable — changes queued' }) }).catch((e) => host.notify({ kind: 'error', message: errText(e) })) } } },
    ])
  },
}
