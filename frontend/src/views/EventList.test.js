import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { createApp, nextTick } from 'vue'
import * as XLSX from 'xlsx/xlsx.mjs'
import EventList from './EventList.vue'

const { push, getList, deleteEvent, rankingScorecards, eliminationRounds, eliminationScorecards, eliminationScorecardChecklist,
  drafts, getScorecardDraft, getScorecardDraftWorkbook, saveScorecardDraft, loadLegacyDraft } = vi.hoisted(() => ({
  push: vi.fn(), getList: vi.fn(), deleteEvent: vi.fn(), rankingScorecards: vi.fn(),
  eliminationRounds: vi.fn(), eliminationScorecards: vi.fn(), eliminationScorecardChecklist: vi.fn(), drafts: new Map(),
  getScorecardDraft: vi.fn(), getScorecardDraftWorkbook: vi.fn(), saveScorecardDraft: vi.fn(), loadLegacyDraft: vi.fn(),
}))
vi.mock('@/utils/scorecardDraftStorage', async importOriginal => ({
  ...await importOriginal(), loadLegacyScorecardDraft: loadLegacyDraft,
}))
vi.mock('vue-router', () => ({ useRouter: () => ({ push }) }))
vi.mock('@/api', () => ({
  eventAPI: { getList, delete: deleteEvent, rankingScorecards, eliminationRounds, eliminationScorecards, eliminationScorecardChecklist,
    getScorecardDraft, getScorecardDraftWorkbook, saveScorecardDraft },
  dictionaryAPI: { getAll: async () => ({ data: { competitionGroups: [
    { bow_type: 'recurve', distance: '10m', group_code: 'A' },
    { bow_type: 'compound', distance: '18m', group_code: 'B' },
  ] } }) },
}))
let app
let root
const button = title => [...root.querySelectorAll('button')].find(node => node.textContent.trim() === title)
const event = (id, year, season, registration_count = 0, score_count = 0) => ({ id, year, season, registration_count, score_count })
function mount(component = EventList, props = {}) {
  root = document.createElement('div')
  document.body.appendChild(root)
  app = createApp(component, props)
  app.mount(root)
}
const emptyDraft = () => ({ revision: 0, groups: [], workbooks: {} })
const draftMetadata = ({ revision, groups, workbooks }) => ({
  revision, groups, station_filename: workbooks.station?.filename ?? null, team_filename: workbooks.team?.filename ?? null,
})
async function writeServerDraft(id, { revision, workbooks, groups }) {
  const old = drafts.get(id) ?? emptyDraft()
  if (old.revision !== revision) throw { status: 409 }
  const next = { revision: revision + 1, workbooks: { ...old.workbooks, ...workbooks }, groups }
  drafts.set(id, next)
  return draftMetadata(next)
}
beforeEach(() => {
  for (const mock of [getList, push, deleteEvent, rankingScorecards, eliminationRounds, eliminationScorecards, eliminationScorecardChecklist,
    getScorecardDraft, getScorecardDraftWorkbook, saveScorecardDraft, loadLegacyDraft]) mock.mockReset()
  drafts.clear()
  getScorecardDraft.mockImplementation(async id => draftMetadata(drafts.get(id) ?? emptyDraft()))
  getScorecardDraftWorkbook.mockImplementation(async (id, kind, revision) => {
    const draft = drafts.get(id)
    if (draft.revision !== revision) throw { status: 409 }
    const file = draft.workbooks[kind]
    return new Blob([Uint8Array.from(atob(file.data), char => char.charCodeAt(0))], { type: checklistMime })
  })
  saveScorecardDraft.mockImplementation(writeServerDraft)
  loadLegacyDraft.mockResolvedValue(null)
})
afterEach(() => { app?.unmount(); root?.remove(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

it('renders the ordered page with saved counts and sends the exact selected ID to each operation', async () => {
  getList.mockResolvedValue({ total: 2, items: [event(42, 2026, '冬季赛', 12, 34), event(89, 2026, '秋季赛')] })
  mount()
  await vi.waitFor(() => expect(root.querySelectorAll('tbody tr')).toHaveLength(2))
  expect(getList).toHaveBeenCalledExactlyOnceWith({ summary: true, page: 1, page_size: 20 })
  const [latest, older] = root.querySelectorAll('tbody tr')
  expect([...latest.cells].slice(0, 3).map(cell => cell.textContent)).toEqual(['2026年冬季赛', '12', '34'])
  expect([...older.cells].slice(0, 3).map(cell => cell.textContent)).toEqual(['2026年秋季赛', '0', '0'])
  latest.querySelectorAll('button')[0].click()
  older.querySelectorAll('button')[1].click()
  expect(push.mock.calls).toEqual([
    [{ path: '/event-add', query: { event_id: '42' } }],
    [{ path: '/score-import', query: { event_id: '89' } }],
  ])
})

it('keeps all three entry actions available in an empty list', async () => {
  getList.mockResolvedValue({ items: [], total: 0 })
  mount()
  await vi.waitFor(() => expect(root.textContent).toContain('暂无赛事'))
  for (const title of ['创建赛事', '进入向导', '积分规则配置']) button(title).click()
  expect(push.mock.calls).toEqual([['/event-add'], ['/work-wizard'], ['/scoring-rules']])
})

it('retries a failed or malformed data request and paginates at the server', async () => {
  getList.mockResolvedValueOnce({ items: [{ id: 7 }], total: 21 })
    .mockResolvedValueOnce({ items: Array.from({ length: 20 }, (_, i) => event(i + 1, 2050 - i, '春季赛')), total: 21 })
    .mockResolvedValueOnce({ items: [event(21, 2029, '春季赛', 11, 3)], total: 21 })
  mount()
  await vi.waitFor(() => expect(root.querySelector('[role=alert]')?.textContent).toContain('响应不完整'))
  button('重试').click()
  await vi.waitFor(() => expect(root.querySelectorAll('tbody tr')).toHaveLength(20))
  button('下一页').click()
  await vi.waitFor(() => expect(root.textContent).toContain('2029年春季赛'))
  expect(button('下一页').disabled).toBe(true)
  expect(getList).toHaveBeenLastCalledWith({ summary: true, page: 2, page_size: 20 })
})

const confirmButton = () => document.querySelector('[data-test=confirm-action]')
async function enterName(value) {
  const input = document.querySelector('[data-test=delete-name-input]')
  input.value = value
  input.dispatchEvent(new Event('input', { bubbles: true }))
  await nextTick()
}

it('requires an exact copyable name, prevents duplicate deletion, and refreshes on success', async () => {
  const kept = event(43, 2026, '秋季赛', 5, 9)
  getList.mockResolvedValueOnce({ total: 2, items: [event(42, 2026, '冬季赛', 12, 34), kept] })
    .mockResolvedValueOnce({ total: 1, items: [kept] })
  let resolveDelete
  deleteEvent.mockImplementation(() => new Promise(resolve => { resolveDelete = resolve }))
  mount()
  const opener = await vi.waitFor(() => {
    const node = root.querySelector('[aria-label="删除2026年冬季赛"]')
    expect(node).not.toBeNull()
    return node
  })
  opener.click()
  await nextTick()
  const dialog = document.querySelector('[role=dialog]')
  expect(dialog.textContent).toContain('将同步清理对应的报名信息、成绩、赛事配置和记分纸草稿')
  expect(dialog.textContent).toContain('是否确定要删除「2026年冬季赛」')
  const name = dialog.querySelector('[data-test=delete-event-name]').textContent
  expect(name).toBe('2026年冬季赛')
  expect(confirmButton().disabled).toBe(true)
  const cancel = dialog.querySelector('[data-test=cancel-action]')
  await vi.waitFor(() => expect(document.activeElement).toBe(cancel))
  cancel.dispatchEvent(new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true }))
  expect(document.activeElement).toBe(dialog.querySelector('input'))
  await enterName('2026年秋季赛')
  expect(confirmButton().disabled).toBe(true)
  await enterName(name + ' ')
  expect(confirmButton().disabled).toBe(true)
  confirmButton().click()
  expect(deleteEvent).not.toHaveBeenCalled()
  await enterName(name)
  expect(confirmButton().disabled).toBe(false)
  confirmButton().click()
  confirmButton().click()
  expect(deleteEvent).toHaveBeenCalledExactlyOnceWith(42, name)
  await nextTick()
  expect(document.querySelector('[data-test=cancel-action]').disabled).toBe(true)
  expect(dialog.querySelector('input').disabled).toBe(true)
  resolveDelete()
  await vi.waitFor(() => expect(root.querySelector('tbody')?.textContent).not.toContain('2026年冬季赛'))
  expect(root.querySelector('tbody').textContent).toContain('2026年秋季赛')
  expect(root.textContent).toContain('已删除「2026年冬季赛」')
  expect(document.querySelector('[role=dialog]')).toBeNull()
  expect(document.activeElement).toBe(button('创建赛事'))
  expect(getList).toHaveBeenCalledTimes(2)
})

it('keeps the row and typed name on failure, and cancellation resets the draft', async () => {
  getList.mockResolvedValue({ total: 1, items: [event(42, 2026, '冬季赛')] })
  deleteEvent.mockRejectedValue({ detail: '赛事暂时无法删除' })
  mount()
  const opener = await vi.waitFor(() => {
    const node = button('删除')
    expect(node).toBeDefined()
    return node
  })
  opener.click()
  await nextTick()
  await enterName('2026年冬季赛')
  confirmButton().click()
  await vi.waitFor(() => expect(document.querySelector('[role=alert]')?.textContent).toBe('赛事暂时无法删除'))
  expect(getList).toHaveBeenCalledOnce()
  expect(root.querySelector('tbody').textContent).toContain('2026年冬季赛')
  expect(confirmButton().disabled).toBe(false)
  document.querySelector('[data-test=cancel-action]').click()
  await nextTick()
  expect(document.activeElement).toBe(opener)
  opener.click()
  await nextTick()
  expect(confirmButton().disabled).toBe(true)
  expect(document.querySelector('[data-test=delete-name-input]').value).toBe('')
  expect(document.querySelector('[role=alert]')).toBeNull()
})

it('returns to the previous page when deleting the last event on the final page', async () => {
  const firstPage = Array.from({ length: 20 }, (_, i) => event(i + 1, 2050 - i, '春季赛'))
  getList.mockResolvedValueOnce({ items: firstPage, total: 21 })
    .mockResolvedValueOnce({ items: [event(21, 2029, '春季赛')], total: 21 })
    .mockResolvedValueOnce({ items: [], total: 20 })
    .mockResolvedValueOnce({ items: firstPage, total: 20 })
  deleteEvent.mockResolvedValue()
  mount()
  await vi.waitFor(() => expect(button('下一页')).toBeDefined())
  button('下一页').click()
  await vi.waitFor(() => expect(root.textContent).toContain('2029年春季赛'))
  button('删除').click()
  await nextTick()
  await enterName('2029年春季赛')
  confirmButton().click()
  await vi.waitFor(() => expect(root.querySelectorAll('tbody tr')).toHaveLength(20))
  expect(deleteEvent).toHaveBeenCalledExactlyOnceWith(21, '2029年春季赛')
  expect(getList.mock.calls.map(([params]) => params.page)).toEqual([1, 2, 2, 1])
})

const header = Array.from({ length: 4 }, () => ['靶位号', '俱乐部', '姓名']).flat()
const positions = (first, second) => ['1A', '测试俱乐部', first, '1B', '测试俱乐部', second, '1C', null, null, '1D', null, null]
const gold = { key: 'gold', label: '金牌赛', target_counts: [1, 2] }
const pdf = () => new Blob(['%PDF-test'], { type: 'application/pdf' })
const checklistMime = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
function checklist(ranges) {
  const book = XLSX.utils.book_new()
  const [start, end] = ranges.gold
  const targets = start === end ? [start + '左', start + '右'] : [start, end]
  const rows = targets.map((target, i) => [i + 1, null, null, 0, 0, 0, 0, 0, 0, 0, target])
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet(rows), '核对表')
  return new Blob([XLSX.write(book, { type: 'array', bookType: 'xlsx' })], { type: checklistMime })
}
async function unzipScorecards(blob) {
  const bytes = await new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(new Uint8Array(reader.result))
    reader.onerror = reject
    reader.readAsArrayBuffer(blob)
  })
  const archive = XLSX.CFB.read(bytes, { type: 'array' })
  return new Map(archive.FileIndex.flatMap((file, index) => {
    const path = archive.FullPaths[index].slice(archive.FullPaths[0].length)
    const name = new TextDecoder().decode(Uint8Array.from(path, char => char.charCodeAt(0)))
    return /[.](pdf|xlsx)$/.test(name) ? [[name, file.content]] : []
  }))
}
const dialog = () => document.querySelector('[role=dialog]')
const groups = () => [...dialog().querySelectorAll('[data-test=scorecard-group]')]
const action = (name, owner = dialog()) => [...owner.querySelectorAll('button')].find(node => node.textContent.trim() === name)
function workbook(first = '选手甲') {
  const book = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([['2024赛季 第一站 春季赛'], ['03.02比赛日站位表'], ['10米反曲弓男子组'], header, positions(first, '选手乙'), ['18米复合弓女子组'], header, positions('选手丙', '选手丁')]), '站位表')
  return new File([XLSX.write(book, { type: 'array', bookType: 'xlsx' })], '站位.xlsx')
}
async function openScorecards(season = '秋季赛', waitWritable = true) {
  const opener = await vi.waitFor(() => {
    const node = root.querySelector('[aria-label="生成2026年' + season + '记分纸"]')
    expect(node).not.toBeNull()
    return node
  })
  opener.click()
  await nextTick()
  expect(dialog().textContent).toContain('2026年' + season)
  if (waitWritable) await vi.waitFor(() => expect(dialog().querySelector('input[type=file]').disabled).toBe(false))
}
async function upload(file, expectedPlans, isTeam = false, groupCount = 2) {
  const input = dialog().querySelectorAll('input[type=file]')[isTeam ? 1 : 0]
  await nextTick()
  await vi.waitFor(() => expect(input.disabled).toBe(false))
  Object.defineProperty(input, 'files', { value: [file], configurable: true })
  input.dispatchEvent(new Event('change', { bubbles: true }))
  if (expectedPlans != null) await vi.waitFor(() => {
    expect(eliminationRounds).toHaveBeenCalledTimes(expectedPlans)
    expect(groups()).toHaveLength(groupCount)
    expect(input.disabled).toBe(false)
  })
}
async function closeScorecards() {
  action('关闭').click()
  await vi.waitFor(() => expect(dialog()).toBeNull())
}
function fill(group, start, end = start) {
  group.querySelectorAll('input').forEach((input, index) => {
    input.value = [start, end][index]
    input.dispatchEvent(new Event('input', { bubbles: true }))
  })
}
function setupScorecards() {
  getList.mockResolvedValue({ items: [event(42, 2026, '冬季赛'), event(89, 2026, '秋季赛')], total: 2 })
  eliminationRounds.mockResolvedValue({ participant_count: 2, rounds: [gold] })
  eliminationScorecardChecklist.mockImplementation(async (_id, data) => checklist(data.ranges))
  const downloads = []
  const blobs = []
  vi.stubGlobal('URL', Object.assign(class extends URL {}, {
    createObjectURL: vi.fn(blob => 'blob:scorecard-' + blobs.push(blob)), revokeObjectURL: vi.fn(),
  }))
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function () { downloads.push(this.download) })
  mount()
  return { downloads, blobs }
}

it('imports a station workbook once, supports independent checklist downloads and packages each group’s PDF and checklist without regenerating either', async () => {
  const { downloads, blobs } = setupScorecards()
  rankingScorecards.mockResolvedValue(pdf())
  eliminationScorecards.mockImplementation(async () => pdf())
  await openScorecards()
  expect(root.querySelectorAll('button[aria-label$=记分纸]')).toHaveLength(2)
  const footer = confirmButton().parentElement
  expect([...footer.querySelectorAll('button')].map(button => button.textContent.trim())).toEqual([
    '关闭', '生成排位记分纸', '生成淘汰赛手卡',
  ])
  expect(action('生成排位记分纸').disabled).toBe(true)
  expect(confirmButton().disabled).toBe(true)
  await upload(workbook(), 1)
  expect(eliminationRounds).toHaveBeenCalledExactlyOnceWith(89, 2, expect.any(AbortSignal))
  expect(action('生成排位记分纸').disabled).toBe(false)
  expect(dialog().textContent).toContain('排位记分纸 4 页')
  expect(dialog().textContent).toContain('当前赛事：2026年秋季赛')
  expect(dialog().textContent).not.toContain('2024赛季')
  expect(dialog().textContent).not.toContain('03.02比赛日')
  expect(groups().map(group => group.querySelector('h5').textContent)).toEqual(['10米反曲弓男子组 · 2 人', '18米复合弓女子组 · 2 人'])
  action('生成排位记分纸').click()
  await vi.waitFor(() => expect(downloads).toEqual(['2026年秋季赛_排位记分纸.pdf']))
  expect(rankingScorecards).toHaveBeenCalledExactlyOnceWith(89, { pages: expect.any(Array) }, expect.any(AbortSignal))
  const { pages } = rankingScorecards.mock.calls[0][1]
  expect(pages.map(page => page.round)).toEqual(['一', '二', '一', '二'])
  expect(pages.map(page => page.group)).toEqual(['10米反曲弓男子组', '10米反曲弓男子组', '18米复合弓女子组', '18米复合弓女子组'])
  fill(groups()[0], 5)
  fill(groups()[1], 20, 22)
  await nextTick()
  expect(confirmButton().disabled).toBe(true)
  expect(groups()[1].textContent).toContain('当前共 3 个')
  expect(action('生成本组核对表', groups()[1]).disabled).toBe(true)
  expect(action('生成本组 PDF', groups()[1]).disabled).toBe(true)
  const generateChecklist = action('生成本组核对表', groups()[0])
  expect(generateChecklist.disabled).toBe(false)
  let finishChecklist
  eliminationScorecardChecklist.mockImplementationOnce((_id, { ranges }) => new Promise(resolve => {
    finishChecklist = () => resolve(checklist(ranges))
  }))
  generateChecklist.click()
  await nextTick()
  expect(generateChecklist.disabled).toBe(true)
  expect(action('生成本组 PDF', groups()[0]).disabled).toBe(true)
  finishChecklist()
  await vi.waitFor(() => expect(downloads[1]).toBe('2026年秋季赛_10米反曲弓男子组_个人淘汰赛手卡核对表.xlsx'))
  expect(eliminationScorecards).not.toHaveBeenCalled()
  expect(groups()[0].querySelector('a[download$=".xlsx"]')).not.toBeNull()
  action('生成本组 PDF', groups()[0]).click()
  await vi.waitFor(() => expect(downloads[2]).toMatch(/10米反曲弓男子组.*[.]pdf$/))
  fill(groups()[1], 20, 21)
  await nextTick()
  expect(confirmButton().disabled).toBe(false)
  confirmButton().click()
  await vi.waitFor(() => expect(downloads[3]).toBe('2026年秋季赛_淘汰赛手卡.zip'))
  expect(eliminationScorecards.mock.calls.map(([id, data]) => [id, data.bow_type, data.distance, data.gender_group, data.ranges])).toEqual([
    [89, 'recurve', '10m', 'men', { gold: [5, 5] }], [89, 'compound', '18m', 'women', { gold: [20, 21] }],
  ])
  expect(eliminationScorecardChecklist.mock.calls).toEqual(eliminationScorecards.mock.calls)
  expect(blobs.at(-1).type).toBe('application/zip')
  const files = await unzipScorecards(blobs.at(-1))
  expect([...files.keys()]).toEqual([
    '2026年秋季赛_10米反曲弓男子组_淘汰赛手卡.pdf', downloads[1],
    '2026年秋季赛_18米复合弓女子组_淘汰赛手卡.pdf', '2026年秋季赛_18米复合弓女子组_个人淘汰赛手卡核对表.xlsx',
  ])
  const book = XLSX.read(files.get(downloads[1]))
  expect(XLSX.utils.sheet_to_json(book.Sheets[book.SheetNames[0]], { header: 1, defval: null })).toEqual([
    [1, null, null, 0, 0, 0, 0, 0, 0, 0, '5左'], [2, null, null, 0, 0, 0, 0, 0, 0, 0, '5右'],
  ])
  expect(dialog().querySelector('a[download$=".zip"]')?.textContent).toBe('下载全部 ZIP')
  expect(action('生成本组核对表', groups()[0])).toBe(generateChecklist)
  expect(action('生成本组 PDF', groups()[0]).nextElementSibling).toBe(generateChecklist)
  expect([...groups()[0].querySelectorAll('.actions button, .actions a')].map(node => node.textContent)).toEqual([
    '生成本组 PDF', '生成本组核对表', '下载 PDF', '下载核对表',
  ])
  generateChecklist.click()
  await vi.waitFor(() => expect(downloads[4]).toBe(downloads[1]))
  expect(eliminationScorecardChecklist).toHaveBeenCalledTimes(2)
  expect(push).not.toHaveBeenCalled()
})

it('keeps successful downloads but does not package a partial ZIP after a checklist failure', async () => {
  const { downloads, blobs } = setupScorecards()
  eliminationScorecards.mockResolvedValue(pdf())
  eliminationScorecardChecklist.mockRejectedValueOnce({ detail: '核对表暂不可用' })
  await openScorecards()
  await upload(workbook(), 1)
  fill(groups()[0], 5)
  fill(groups()[1], 20, 21)
  await nextTick()
  confirmButton().click()
  await vi.waitFor(() => expect(dialog().textContent).toContain('有文件生成失败'))
  expect(groups()[0].textContent).toContain('核对表暂不可用')
  expect(groups()[0].querySelector('a[download$=".pdf"]')).not.toBeNull()
  expect(groups()[0].querySelector('a[download$=".xlsx"]')).toBeNull()
  expect(groups()[1].querySelector('a[download$=".xlsx"]')).not.toBeNull()
  expect(dialog().querySelector('a[download$=".zip"]')).toBeNull()
  expect(downloads).toEqual([])

  confirmButton().click()
  await vi.waitFor(() => expect(downloads[0]).toMatch(/[.]zip$/))
  expect(eliminationScorecards).toHaveBeenCalledTimes(2)
  expect(eliminationScorecardChecklist.mock.calls.map(call => call[1].gender_group)).toEqual(['men', 'women', 'men'])
  expect((await unzipScorecards(blobs.at(-1))).size).toBe(4)
  expect(dialog().querySelector('[role=alert]')).toBeNull()
})

it('retains drafts on reopening and clears only the changed roster on reimport', async () => {
  setupScorecards()
  eliminationScorecards.mockResolvedValue(pdf())
  await openScorecards()
  await upload(workbook(), 1)
  fill(groups()[0], 5)
  fill(groups()[1], 20, 21)
  await nextTick()
  action('生成本组 PDF', groups()[1]).click()
  await vi.waitFor(() => expect(groups()[1].querySelectorAll('a[download]')).toHaveLength(2))
  await closeScorecards()
  await openScorecards('冬季赛')
  expect(groups()).toHaveLength(0)
  expect(action('生成排位记分纸').disabled).toBe(true)
  await closeScorecards()
  await openScorecards()
  expect(dialog().textContent).toContain('已导入：站位.xlsx')
  expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['5', '5'])
  await upload(workbook(), 2)
  expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['5', '5'])
  await upload(workbook('另一位选手'), 3)
  expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['', ''])
  expect([...groups()[1].querySelectorAll('input')].map(input => input.value)).toEqual(['20', '21'])
  expect(groups()[1].querySelector('a[download$=".pdf"]').textContent).toBe('下载 PDF')
  expect(groups()[1].querySelector('a[download$=".xlsx"]').textContent).toBe('下载核对表')
  fill(groups()[1], 33)
  await nextTick()
  expect(groups()[1].querySelector('a[download$=".xlsx"]')).toBeNull()
  action('生成本组核对表', groups()[1]).click()
  await vi.waitFor(() => expect(groups()[1].querySelector('a[download$=".xlsx"]')).not.toBeNull())
  expect(eliminationScorecardChecklist.mock.calls.map(call => call[1].ranges.gold)).toEqual([[20, 21], [33, 33]])
  expect(confirmButton().disabled).toBe(true)
  await upload(new File(['invalid'], '坏表.xlsx'))
  await vi.waitFor(() => expect(dialog().querySelector('[role=alert]')).not.toBeNull())
  expect(groups()).toHaveLength(2)
  expect(action('生成排位记分纸').disabled).toBe(false)
})

it('restores the server Excel and both complete and partial target ranges in a fresh page', async () => {
  setupScorecards()
  await openScorecards()
  await upload(workbook(), 1)
  expect(drafts.get(89).workbooks.station.filename).toBe('站位.xlsx')
  expect(saveScorecardDraft.mock.calls[0][1]).toMatchObject({
    revision: 0, workbooks: { station: { data: expect.any(String) } },
    groups: Array.from({ length: 2 }, () => ({ fingerprint: expect.stringMatching(/^sha256:[0-9a-f]{64}$/) })),
  })
  fill(groups()[0], 24, 25)
  fill(groups()[1], 74, '')
  await vi.waitFor(() => expect(drafts.get(89).groups[1].ranges.gold).toEqual([74, '']))
  expect(saveScorecardDraft.mock.calls.slice(1).every(([, payload]) => !payload.workbooks)).toBe(true)
  app.unmount()
  root.remove()
  mount()
  await openScorecards('冬季赛')
  expect(groups()).toHaveLength(0)
  await closeScorecards()
  loadLegacyDraft.mockClear()
  await openScorecards()
  expect(action('生成排位记分纸').disabled).toBe(false)
  expect(dialog().textContent).toContain('已导入：站位.xlsx')
  expect(dialog().textContent).toContain('已保存到服务器')
  expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['24', '25'])
  expect([...groups()[1].querySelectorAll('input')].map(input => input.value)).toEqual(['74', ''])
  expect(eliminationRounds).toHaveBeenCalledTimes(2)
  expect(getScorecardDraftWorkbook).toHaveBeenCalledExactlyOnceWith(89, 'station', drafts.get(89).revision, expect.any(AbortSignal))
  expect(loadLegacyDraft).not.toHaveBeenCalled()
})

it('retries a failed server load and a failed range save without losing in-page edits', async () => {
  getScorecardDraft.mockRejectedValueOnce(new Error('Offline'))
  setupScorecards()
  await openScorecards('秋季赛', false)
  await vi.waitFor(() => expect(dialog().textContent).toContain('无法读取服务器上的记分纸草稿'))
  expect(dialog().querySelector('input[type=file]').disabled).toBe(true)
  await vi.waitFor(() => expect(action('重新读取服务器草稿').disabled).toBe(false))
  action('重新读取服务器草稿').click()
  await upload(workbook(), 1)
  saveScorecardDraft.mockRejectedValueOnce(new Error('Offline'))
  fill(groups()[0], 17)
  await vi.waitFor(() => expect(dialog().textContent).toContain('靶位未保存到服务器'))
  expect(drafts.get(89).groups[0].ranges.gold).toEqual(['', ''])
  action('重试保存').click()
  await vi.waitFor(() => expect(dialog().textContent).toContain('已保存到服务器'))
  expect(drafts.get(89).groups[0].ranges.gold).toEqual([17, 17])
})

it('keeps the previous workbook and target numbers if replacing it fails on the server', async () => {
  setupScorecards()
  await openScorecards()
  await upload(workbook(), 1)
  fill(groups()[0], 12)
  await vi.waitFor(() => expect(drafts.get(89).groups[0].ranges.gold).toEqual([12, 12]))
  const previous = drafts.get(89)
  saveScorecardDraft.mockRejectedValueOnce({ detail: '服务器暂不可用' })
  await upload(workbook('替换选手'), null)
  await vi.waitFor(() => expect(dialog().textContent).toContain('服务器暂不可用'))
  expect(drafts.get(89)).toBe(previous)
  expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['12', '12'])
  expect(action('生成排位记分纸').disabled).toBe(false)
})

it('serializes rapid edits and will not overwrite a newer draft from another browser', async () => {
  setupScorecards()
  await openScorecards()
  await upload(workbook(), 1)
  let finish
  saveScorecardDraft.mockImplementationOnce((id, payload) => new Promise(resolve => {
    finish = () => resolve(writeServerDraft(id, payload))
  }))
  fill(groups()[0], 12)
  fill(groups()[1], 6, 7)
  expect(saveScorecardDraft).toHaveBeenCalledTimes(2)
  finish()
  await vi.waitFor(() => expect(drafts.get(89).groups[1].ranges.gold).toEqual([6, 7]))
  await vi.waitFor(() => expect(dialog().textContent).toContain('已保存到服务器'))
  expect(saveScorecardDraft.mock.calls.map(([, body]) => body.revision)).toEqual([0, 1, 2])
  expect(drafts.get(89).groups.map(group => group.ranges.gold)).toEqual([[12, 12], [6, 7]])

  const latest = structuredClone(drafts.get(89))
  latest.revision++
  latest.groups[0].ranges.gold = [18, 18]
  drafts.set(89, latest)
  fill(groups()[0], 30)
  await vi.waitFor(() => expect(dialog().textContent).toContain('未覆盖其他设备的修改'))
  expect(drafts.get(89).groups[0].ranges.gold).toEqual([18, 18])
  expect(groups()[0].querySelector('fieldset').disabled).toBe(true)
  action('放弃未保存修改并重新读取').click()
  await vi.waitFor(() => expect([...groups()[0].querySelectorAll('input')].map(input => input.value)).toEqual(['18', '18']))
  expect(groups()[0].querySelector('fieldset').disabled).toBe(false)
})

it('only migrates legacy browser files and target numbers on explicit request when the server is empty', async () => {
  const { parseStationScorecards } = await import('@/utils/stationScorecardInput')
  const file = workbook()
  const bytes = await new Promise(resolve => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.readAsArrayBuffer(file)
  })
  const parsed = parseStationScorecards(bytes)
  loadLegacyDraft.mockResolvedValue({ workbook: { file }, configuration: {
    groups: parsed.groups.map(group => ({ ...group, ranges: { gold: [6, 6] } })),
  } })
  setupScorecards()
  await openScorecards()
  await vi.waitFor(() => expect(action('迁移此浏览器的旧草稿')).toBeDefined())
  expect(saveScorecardDraft).not.toHaveBeenCalled()
  action('迁移此浏览器的旧草稿').click()
  await vi.waitFor(() => expect(dialog().textContent).toContain('已保存到服务器'))
  expect(drafts.get(89).groups[0].ranges.gold).toEqual([6, 6])
  expect(drafts.get(89).workbooks.station.filename).toBe('站位.xlsx')
  expect(action('迁移此浏览器的旧草稿')).toBeUndefined()
})

function teamWorkbook(first = '团甲选手') {
  const book = XLSX.utils.book_new()
  const sheet = XLSX.utils.aoa_to_sheet([
    ['反曲弓10米男子团体', null, null, null, '反曲弓10米混双'],
    ['序号', '团体参赛队', '参赛选手', null, '序号', '团体参赛队', '参赛选手'],
    [1, '队甲', first, null, 1, '队丙', '混丙一'],
    [null, null, '团甲二', null, null, null, '混丙二'],
    [null, null, '团甲三', null, 2, '队丁', '混丁一'],
    [2, '队乙', '团乙一', null, null, null, '混丁二'],
    [null, null, '团乙二'], [null, null, '团乙三'],
  ])
  sheet['!merges'] = ['A1:C1','E1:G1','A3:A5','B3:B5','A6:A8','B6:B8','E3:E4','F3:F4','E5:E6','F5:F6'].map(XLSX.utils.decode_range)
  XLSX.utils.book_append_sheet(book, sheet, '周六团混')
  return new File([XLSX.write(book, { type: 'array', bookType: 'xlsx' })], '团混.xlsx')
}

it('combines personal, team and mixed-team plans without merging matching bows or losing drafts', async () => {
  const { downloads, blobs } = setupScorecards()
  eliminationRounds.mockImplementation(async (_id, n, _signal, format) => ({
    participant_count: n, rounds: [format ? { ...gold, target_counts: [2] } : gold],
  }))
  eliminationScorecards.mockResolvedValue(pdf())
  await openScorecards()
  await upload(workbook(), 1)
  fill(groups()[0], 7)
  await upload(teamWorkbook(), 4, true, 4)
  expect(eliminationRounds.mock.calls.slice(-2).map(call => call[3])).toEqual(['team', 'mixed_team'])
  expect(groups().map(group => group.querySelector('h5').textContent)).toEqual([
    '10米反曲弓男子组 · 2 人', '18米复合弓女子组 · 2 人',
    expect.stringContaining('反曲弓10米男子团体 · 2 队'), expect.stringContaining('反曲弓10米混双 · 2 队'),
  ])
  const search = dialog().querySelector('input[type=search]')
  async function searchGroups(query) {
    search.value = query
    search.dispatchEvent(new Event('input', { bubbles: true }))
    await nextTick()
  }
  await searchGroups('没有这个分组')
  expect(groups()).toHaveLength(0)
  expect(dialog().textContent).toContain('未找到匹配分组')
  expect(action('定位首个结果').disabled).toBe(true)
  await searchGroups('A组 混双 １０米')
  expect(groups()).toHaveLength(1)
  expect(groups()[0].textContent).toContain('反曲弓10米混双')
  search.focus()
  search.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', isComposing: true, bubbles: true }))
  await nextTick()
  expect(document.activeElement).toBe(search)
  search.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }))
  await vi.waitFor(() => expect(document.activeElement).toBe(groups()[0]))
  search.focus()
  action('定位首个结果').click()
  await vi.waitFor(() => expect(document.activeElement).toBe(groups()[0]))
  action('清除搜索').click()
  await nextTick()
  expect(document.activeElement).toBe(search)
  expect(groups()).toHaveLength(4)
  expect(groups()[0].querySelector('input').value).toBe('7')
  expect(action('生成本组核对表', groups()[2])).toBeUndefined()
  expect(action('生成本组核对表', groups()[3])).toBeUndefined()
  fill(groups()[2], 44)
  await nextTick()
  expect(action('生成本组 PDF', groups()[2]).disabled).toBe(true)
  fill(groups()[2], 44, 45)
  fill(groups()[3], 16, 17)
  await searchGroups('混双')
  expect(confirmButton().disabled).toBe(true) // The hidden women's group is not filled yet.
  await searchGroups('女子')
  fill(groups()[0], 8)
  await nextTick()
  expect(confirmButton().disabled).toBe(false)
  confirmButton().click()
  await vi.waitFor(() => expect(downloads.at(-1)).toMatch(/[.]zip$/))
  expect(eliminationScorecards.mock.calls.map(call => call[1].competition_format)).toEqual([undefined, undefined, 'team', 'mixed_team'])
  expect(eliminationScorecardChecklist).toHaveBeenCalledTimes(2)
  const files = await unzipScorecards(blobs.at(-1))
  expect([...files.keys()].map(name => name.split('.').at(-1))).toEqual(['pdf', 'xlsx', 'pdf', 'xlsx', 'pdf', 'pdf'])
  expect(eliminationScorecards.mock.calls.at(-1)[1]).toMatchObject({ participant_count: 2, ranges: {gold: [16, 17]}, gender_group: 'mixed' })
  action('清除搜索').click()
  await nextTick()
  await upload(teamWorkbook('换入选手'), 7, true, 4)
  expect(groups()[2].querySelector('input').value).toBe('')
  expect(groups()[3].querySelector('input').value).toBe('16')
  expect(groups()[0].querySelector('input').value).toBe('7')
  app.unmount()
  root.remove()
  mount()
  await openScorecards()
  expect(dialog().textContent).toContain('已导入：团混.xlsx · 2 组')
  expect(dialog().textContent).toContain('已导入：站位.xlsx')
  expect(getScorecardDraftWorkbook.mock.calls.map(([, kind]) => kind)).toEqual(['station', 'team'])
  expect(groups()[0].querySelector('input').value).toBe('7')
  expect(groups()[3].querySelector('input').value).toBe('16')
})
