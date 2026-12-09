<template>
  <AppConfirmDialog :open="open" title="生成记分纸" wide
    :message="'当前赛事：' + eventName + '。PDF 抬头以本场赛事为准，页脚按实际生成时的北京时间填写年月，不使用站位表中的赛事标题或日期。'"
    confirm-text="生成淘汰赛手卡" cancel-text="关闭"
    :busy="!!operation" :confirm-disabled="!canBatch" :return-focus="opener" @confirm="generateBatch" @cancel="close">
    <div class="scorecard-content">
      <section class="scorecard-section">
        <p>上传站位表、团混队伍表，可分别导入。</p>
        <div class="workbook-inputs">
          <div class="workbook">
            <label class="workbook">上传站位表（.xlsx）
              <input type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" :disabled="uploadLocked" @change="chooseWorkbook($event, false)">
            </label>
            <p v-if="state.file">已导入：{{ state.file.name }} · 排位记分纸 {{ state.pages.length }} 页</p>
          </div>
          <div class="workbook">
            <label class="workbook">上传团混队伍表（.xlsx）
              <input type="file" accept=".xlsx,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" :disabled="uploadLocked" @change="chooseWorkbook($event, true)">
            </label>
            <p v-if="state.teamFile">已导入：{{ state.teamFile.name }} · {{ state.teamSourceGroups.length }} 组</p>
          </div>
        </div>
        <p v-if="state.saving" role="status">正在保存到服务器…</p>
        <div v-else-if="state.storageError" class="draft-feedback">
          <p class="error" role="alert">{{ state.storageError }}</p>
          <button v-if="state.loadFailed || state.conflict" type="button" :disabled="!!operation" @click="reloadDraft">{{ state.dirty ? '放弃未保存修改并重新读取' : '重新读取服务器草稿' }}</button>
          <button v-else-if="state.dirty" type="button" :disabled="!!operation" @click="persistRanges">重试保存</button>
        </div>
        <p v-else-if="state.file || state.teamFile" class="storage-note">已保存到服务器，可在其他浏览器继续填写。</p>
        <div v-if="legacyDraft && state.revision === 0 && !state.conflict" class="draft-feedback">
          <p class="storage-note">此浏览器有旧草稿：{{ legacyFiles.map(file => file.name).join('、') }}。确认属于当前赛事后，可迁移到服务器。</p>
          <button type="button" :disabled="uploadLocked" @click="migrateLegacyDraft">迁移此浏览器的旧草稿</button>
        </div>
        <a v-if="state.rankingUrl" :href="state.rankingUrl" :download="eventName + '_排位记分纸.pdf'">下载排位记分纸 PDF</a>
      </section>
      <p v-if="operation" role="status" class="progress">{{ operation }}</p>
      <p v-if="error" class="error" role="alert">{{ error }}</p>
      <section v-if="state.planned" class="scorecard-section" aria-label="淘汰赛配置">
        <h4>淘汰赛配置（{{ state.groups.length }} 组）</h4>
        <p v-if="!state.groups.length">站位表中没有可用的淘汰赛分组。</p>
        <template v-else>
          <p>已填好 {{ readyGroups }} / {{ playable.length }} 组。请逐轮填写 1–99 的起止靶位；全部完成后可将手卡和个人核对表打包下载 ZIP。</p>
          <div class="group-search">
            <label class="group-search-field">搜索淘汰赛分组
              <input ref="searchInput" v-model="groupQuery" type="search" placeholder="例如：A组 30米 反曲弓 女子" :disabled="!!operation" @keydown.enter="locateGroup">
            </label>
            <button type="button" :disabled="!!operation || !groupQuery.trim()" @click="clearGroupSearch">清除搜索</button>
            <button type="button" :disabled="!!operation || !groupQuery.trim() || !visibleGroups.length" @click="locateGroup">定位首个结果</button>
            <p v-if="groupQuery.trim()" class="search-status" role="status">{{ visibleGroups.length ? '找到 ' + visibleGroups.length + ' 组' : '未找到匹配分组，请试试其他关键词。' }}</p>
          </div>
        </template>
        <article v-for="group in visibleGroups" :key="group.key" :ref="element => setGroupCard(group.key, element)" tabindex="-1" class="group" data-test="scorecard-group">
          <h5><span v-if="teamFormat(group)" class="format-label">{{ teamFormat(group) === 'team' ? '团体' : '混双' }}</span>{{ group.label }} · {{ group.participantCount }} {{ teamFormat(group) ? '队' : '人' }}</h5>
          <p v-if="group.participantCount < 2">不足 2 {{ teamFormat(group) ? '队' : '人' }}，无需生成淘汰赛手卡。</p>
          <p v-else-if="group.participantCount > 128" class="error">超过 128 {{ teamFormat(group) ? '队' : '人' }}，无法生成，请修正上传表格。</p>
          <template v-else>
            <div class="rounds">
              <fieldset v-for="round in group.rounds" :key="round.key" :class="{ 'main-round-start': round.key === '1/16' }" :disabled="editLocked">
                <legend>{{ round.label }}</legend>
                <div class="round-inputs">
                  <label>起始靶位<input :value="group.ranges[round.key][0]" :aria-label="round.label + '起始靶位'" type="number" min="1" max="99" step="1" inputmode="numeric" @input="setRange(group, round.key, 0, $event.target)"></label>
                  <label>结束靶位<input :value="group.ranges[round.key][1]" :aria-label="round.label + '结束靶位'" type="number" min="1" max="99" step="1" inputmode="numeric" @input="setRange(group, round.key, 1, $event.target)"></label>
                </div>
                <p class="hint" :class="{ error: rangeError(group, round) }">{{ rangeError(group, round) || countHint(round) }}</p>
              </fieldset>
            </div>
            <div class="actions">
              <div class="generate-actions">
                <button type="button" :disabled="!!operation || !validGroup(group)" @click="generateSingle(group, PDF)">生成本组 PDF</button>
                <button v-if="!teamFormat(group)" type="button" :disabled="!!operation || !validGroup(group)" @click="generateSingle(group, CHECKLIST)">生成本组核对表</button>
              </div>
              <div v-if="group.url || group.checklistUrl" class="download-actions">
                <a v-if="group.url" :href="group.url" :download="groupFilename(group, PDF)">下载 PDF</a>
                <a v-if="!teamFormat(group) && group.checklistUrl" :href="group.checklistUrl" :download="groupFilename(group, CHECKLIST)">下载核对表</a>
              </div>
            </div>
            <p v-if="group.error" class="error" role="alert">{{ group.error }}</p>
          </template>
        </article>
        <a v-if="state.zipUrl" :href="state.zipUrl" :download="zipFilename">下载全部 ZIP</a>
      </section>
    </div>
    <template #extra-actions>
      <button type="button" class="app-confirm-submit" :disabled="!!operation || !state.pages.length" @click="generateRanking">生成排位记分纸</button>
    </template>
  </AppConfirmDialog>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, shallowRef } from 'vue'
import { dictionaryAPI, eventAPI } from '@/api'
import AppConfirmDialog from './AppConfirmDialog.vue'
import { createScorecardUrl, scorecardErrorMessage, releaseDownloadUrl, startDownload } from '@/utils/scorecardDownload'
import { encodeScorecardWorkbook, loadLegacyScorecardDraft } from '@/utils/scorecardDraftStorage'
import { filterScorecardGroups, indexScorecardDivisions, sortScorecardGroups } from '@/utils/scorecardGroupIndex'

const props = defineProps({ event: { type: Object, required: true }, state: { type: Object, required: true }, opener: { type: Object, default: null } })
const emit = defineEmits(['close'])
const state = props.state
const eventName = computed(() => props.event.year + '年' + props.event.season)
const zipFilename = computed(() => eventName.value + '_淘汰赛手卡.zip')
const open = ref(true)
const operation = ref('')
const error = ref('')
const groupQuery = ref('')
const divisionDictionary = ref([])
const searchInput = ref(null)
const groupCards = new Map()
const legacyDraft = shallowRef(null)
const legacyFiles = computed(() => [legacyDraft.value?.workbook?.file, legacyDraft.value?.workbook?.teamFile].filter(Boolean))
const editLocked = computed(() => !!operation.value || state.revision === null || state.loadFailed || state.conflict)
const uploadLocked = computed(() => editLocked.value || state.saving || state.dirty)
let controller
let pendingRangeSave
let disposed = false

const GROUP_NAMES = { men: '男子组', women: '女子组', mixed: '混合组' }
const ROUND_KEYS = new Set(['1/64', '1/32', '1/16', '1/8', '1/4', '1/2', 'bronze', 'gold'])
const PDF = { blobKey: 'pdf', urlKey: 'url', mimeType: 'application/pdf', label: '手卡 PDF',
  extension: '.pdf', suffix: '淘汰赛手卡', request: eventAPI.eliminationScorecards }
const CHECKLIST = { blobKey: 'checklist', urlKey: 'checklistUrl', mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
  label: '核对表', extension: '.xlsx', suffix: '个人淘汰赛手卡核对表', request: eventAPI.eliminationScorecardChecklist }
const teamFormat = group => group.format === 'team' || group.format === 'mixed_team' ? group.format : undefined
const groupArtifacts = group => teamFormat(group) ? [PDF] : [PDF, CHECKLIST]
const artifactUrls = groups => groups.flatMap(group => [group.url, group.checklistUrl]).filter(Boolean)
const planKey = group => (teamFormat(group) || 'individual') + ':' + group.participantCount
const countHint = round => '需要 ' + round.target_counts.join(' 或 ') + ' 个靶位' +
  (round.target_counts[0] > 99 ? '（超出 1–99 的靶号范围）' : round.target_counts[1] > 99 ? '（后者超出 1–99，仅可共靶）' : '') + '。'
const validTarget = value => Number.isInteger(value) && value >= 1 && value <= 99
function rangeError(group, round) {
  const [start, end] = group.ranges[round.key]
  if (start === '' || end === '') return ''
  if (!validTarget(start) || !validTarget(end) || end < start) return '请填写 1–99 的升序靶位。' + countHint(round)
  const count = end - start + 1
  return round.target_counts.includes(count) ? '' : '当前共 ' + count + ' 个。' + countHint(round)
}
function validGroup(group) {
  return group.rounds.length > 0 && group.rounds.every(round => group.ranges[round.key].every(validTarget) && !rangeError(group, round))
}
const divisions = computed(() => indexScorecardDivisions(state.groups, divisionDictionary.value))
const sortedGroups = computed(() => sortScorecardGroups(state.groups, divisions.value))
const visibleGroups = computed(() => filterScorecardGroups(sortedGroups.value, groupQuery.value, divisions.value))
// Searching changes what is shown, not which groups are validated or exported.
const playable = computed(() => sortedGroups.value.filter(group => group.participantCount >= 2))
function setGroupCard(key, element) {
  if (element) groupCards.set(key, element)
  else groupCards.delete(key)
}
async function locateGroup(event) {
  if (event?.isComposing || event?.keyCode === 229) return
  event?.preventDefault()
  if (!groupQuery.value.trim() || operation.value) return
  await nextTick()
  const card = groupCards.get(visibleGroups.value[0]?.key)
  card?.focus({ preventScroll: true })
  card?.scrollIntoView?.({ block: 'nearest' })
}
function clearGroupSearch() {
  groupQuery.value = ''
  searchInput.value?.focus()
}
const readyGroups = computed(() => playable.value.filter(validGroup).length)
const canBatch = computed(() => state.planned && playable.value.length > 0 && readyGroups.value === playable.value.length)
function groupFilename(group, artifact) {
  const suffix = teamFormat(group) || GROUP_NAMES[group.genderGroup]
  const formatLabel = suffix === 'team' ? '团体' : suffix === 'mixed_team' ? '混双' : suffix
  const name = group.label.includes(formatLabel) ? group.label : group.label + '_' + formatLabel
  return (eventName.value + '_' + name + '_' + artifact.suffix + artifact.extension).replace(/[<>:"/\\|?*]/g, '_')
}
function clearUrl(owner, key) {
  if (owner[key]) releaseDownloadUrl(owner[key])
  owner[key] = ''
}
function setRange(group, key, position, input) {
  if (editLocked.value) return
  const numeric = input.valueAsNumber
  const value = Number.isFinite(numeric) && Math.abs(numeric) <= 1_000_000 ? numeric : ''
  if (value === '' && input.value !== '') input.value = ''
  if (Object.is(group.ranges[key][position], value)) return
  group.ranges[key][position] = value
  for (const artifact of groupArtifacts(group)) {
    clearUrl(group, artifact.urlKey)
    group[artifact.blobKey] = null
  }
  group.error = ''
  clearUrl(state, 'zipUrl')
  state.dirty = true
  void persistRanges()
}

function draftGroups(groups) {
  return groups.map(({ format, bowType, distance, genderGroup, participantCount, fingerprint, ranges }) => ({
    format: format || 'individual', bowType, distance, genderGroup, participantCount, fingerprint,
    ranges: Object.fromEntries(Object.entries(ranges).map(([key, pair]) => [key, [...pair]])),
  }))
}

function checkedDraft(draft) {
  if (!Number.isSafeInteger(draft?.revision) || draft.revision < 0 || !Array.isArray(draft.groups) ||
      ![draft.station_filename, draft.team_filename].every(name => name === null || (typeof name === 'string' && name.length))) {
    throw new Error('服务器返回的记分纸草稿无效。')
  }
  return draft
}

async function writeDraft(groups, workbooks, signal) {
  const revision = state.revision
  const saved = checkedDraft(await eventAPI.saveScorecardDraft(props.event.id, {
    revision, groups: draftGroups(groups), ...(workbooks ? { workbooks } : {}),
  }, signal))
  if (saved.revision !== revision + 1) throw new Error('服务器返回的草稿版本无效。')
  return saved.revision
}

function showDraftConflict() {
  state.conflict = true
  state.storageError = '服务器上的草稿已更新，未覆盖其他设备的修改。请重新读取服务器草稿。'
}

function persistRanges() {
  if (pendingRangeSave || !state.dirty || state.conflict || state.loadFailed) return pendingRangeSave
  state.saving = true
  pendingRangeSave = (async () => {
    // Serialize writes so late responses cannot overwrite more recent input. Edits made
    // while a save is in flight are coalesced into the next snapshot.
    while (state.dirty) {
      state.dirty = false
      try {
        state.revision = await writeDraft(state.groups)
        state.storageError = ''
      } catch (reason) {
        state.dirty = true
        if (reason?.status === 409) showDraftConflict()
        else state.storageError = '靶位未保存到服务器，请重试保存后再离开。'
        break
      }
    }
  })().finally(() => {
    state.saving = false
    pendingRangeSave = undefined
  })
  return pendingRangeSave
}

function applyDraft(parsed, groups, revision, clearRanking = true) {
  const kept = new Set(artifactUrls(groups))
  for (const url of artifactUrls(state.groups)) if (!kept.has(url)) releaseDownloadUrl(url)
  if (clearRanking) clearUrl(state, 'rankingUrl')
  clearUrl(state, 'zipUrl')
  Object.assign(state, parsed, { groups, revision, planned: !!(parsed.file || parsed.teamFile),
    dirty: false, storageError: '', loadFailed: false, conflict: false })
}

async function restoreDraft(signal, discardUnsaved = false) {
  if (state.dirty && !discardUnsaved) return
  try {
    const remote = checkedDraft(await eventAPI.getScorecardDraft(props.event.id, signal))
    if (disposed) return
    if (remote.revision !== state.revision || discardUnsaved) {
      const parsed = { file: null, teamFile: null, pages: [], sourceGroups: [], teamSourceGroups: [] }
      await Promise.all([['station', remote.station_filename], ['team', remote.team_filename]].map(async ([kind, filename]) => {
        if (!filename) return
        const blob = await eventAPI.getScorecardDraftWorkbook(props.event.id, kind, remote.revision, signal)
        if (!(blob instanceof Blob) || !blob.size) throw new Error('服务器返回的 Excel 文件无效。')
        const file = new File([blob], filename, { type: blob.type })
        Object.assign(parsed, await parseWorkbook(file, kind === 'team'))
      }))
      if (disposed) return
      const groups = await buildGroups(parsed, remote.groups, signal, true)
      if (disposed) return
      applyDraft(parsed, groups, remote.revision)
    } else {
      state.storageError = ''
      state.loadFailed = false
      state.conflict = false
    }
    if (remote.revision === 0) {
      // Optional and out of the critical path for a fresh browser. Never override server data.
      void loadLegacyScorecardDraft(props.event.id).then(draft => {
        if (!disposed && state.revision === 0 && (draft?.workbook?.file || draft?.workbook?.teamFile)) legacyDraft.value = draft
      })
    } else legacyDraft.value = null
  } catch {
    if (!disposed) {
      state.loadFailed = true
      state.storageError = '无法读取服务器上的记分纸草稿，请重新读取。'
    }
  }
}

function reloadDraft() {
  return run('正在重新读取服务器草稿…', signal => restoreDraft(signal, true))
}

function readWorkbook(file) {
  if (typeof file.arrayBuffer === 'function') return file.arrayBuffer()
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = () => reject(new Error('无法读取站位表，请重新选择。'))
    reader.readAsArrayBuffer(file)
  })
}
async function run(label, work) {
  if (operation.value || disposed) return
  operation.value = label
  error.value = ''
  controller = new AbortController()
  try { await work(controller.signal) }
  catch (reason) {
    if (!disposed) {
      const message = await scorecardErrorMessage(reason)
      if (!disposed) error.value = message
    }
  } finally {
    if (!disposed) operation.value = ''
    controller = undefined
  }
}
function checkedRounds(plan, count, format) {
  if (plan?.participant_count !== count || !Array.isArray(plan.rounds) || !plan.rounds.length ||
    new Set(plan.rounds.map(round => round?.key)).size !== plan.rounds.length || plan.rounds.some(round =>
      !ROUND_KEYS.has(round?.key) || typeof round.label !== 'string' || !Array.isArray(round.target_counts) ||
      round.target_counts.length !== (format ? 1 : 2) || !round.target_counts.every(n => Number.isInteger(n) && n >= 1 && n <= 128))) {
    throw new Error('轮次安排无效，请重试。')
  }
  return plan.rounds
}
async function buildGroups(parsed, previous, signal, fromStoredRanges = false) {
  const sourceGroups = [...parsed.sourceGroups, ...parsed.teamSourceGroups]
  if (!sourceGroups.length) return []
  const plans = new Map()
  for (const group of sourceGroups) {
    const count = group.participantCount
    const key = planKey(group)
    if (count < 2 || count > 128 || plans.has(key)) continue
    const format = teamFormat(group)
    const plan = await eventAPI.eliminationRounds(props.event.id, count, signal, ...(format ? [format] : []))
    if (disposed) return []
    plans.set(key, checkedRounds(plan, count, format))
  }
  const { reconcileScorecardGroups } = await import('@/utils/scorecardBatch')
  const planned = sourceGroups.map(group => ({ ...group, rounds: plans.get(planKey(group)) ?? [] }))
  const prior = fromStoredRanges ? previous.filter(group => group && typeof group.ranges === 'object' && group.ranges).map(group => {
    // The workbook and current bracket rules define the plan. Stored ranges apply
    // only when the roster fingerprint and the complete set of rounds still match.
    const rounds = plans.get(planKey(group)) ?? []
    return { ...group, rounds: Object.keys(group.ranges).length === rounds.length &&
      rounds.every(round => Object.hasOwn(group.ranges, round.key)) ? rounds : [] }
  }) : previous
  return reconcileScorecardGroups(prior, planned)
}

async function parseWorkbook(file, isTeam) {
  const label = isTeam ? '团混队伍表' : '站位表'
  if (!/\.xlsx$/i.test(file.name)) throw new Error('请选择 .xlsx 格式的' + label + '。')
  if (file.size > 10 * 1024 * 1024) throw new Error(label + '文件不能超过 10 MB。')
  const bytes = await readWorkbook(file)
  if (isTeam) {
    const { parseTeamScorecardGroups } = await import('@/utils/teamScorecardInput')
    const groups = parseTeamScorecardGroups(bytes)
    if (!groups.length) throw new Error('没有识别到团体或混双队伍，请检查工作簿。')
    return { teamFile: file, teamSourceGroups: groups }
  }
  const { parseStationScorecards } = await import('@/utils/stationScorecardInput')
  const parsed = parseStationScorecards(bytes)
  return { file, pages: parsed.pages, sourceGroups: parsed.groups }
}

async function uploadDraft(files, signal, legacyGroups) {
  const parsed = { file: state.file, teamFile: state.teamFile, pages: state.pages,
    sourceGroups: state.sourceGroups, teamSourceGroups: state.teamSourceGroups }
  const entries = await Promise.all(Object.entries(files).map(async ([kind, file]) => {
    Object.assign(parsed, await parseWorkbook(file, kind === 'team'))
    return [kind, await encodeScorecardWorkbook(file)]
  }))
  if (disposed) return
  const groups = await buildGroups(parsed, legacyGroups ?? state.groups, signal, !!legacyGroups)
  if (disposed) return
  try {
    const revision = await writeDraft(groups, Object.fromEntries(entries), signal)
    if (!disposed) {
      applyDraft(parsed, groups, revision, !!files.station)
      legacyDraft.value = null
    }
  } catch (reason) {
    if (disposed) return
    if (reason?.status === 409) showDraftConflict()
    else throw new Error(typeof reason?.detail === 'string' ? reason.detail : '无法将 Excel 保存到服务器，请重新上传。')
  }
}

function chooseWorkbook(event, isTeam) {
  const file = event.target.files?.[0]
  event.target.value = ''
  if (!file || uploadLocked.value) return
  const label = isTeam ? '团混队伍表' : '站位表'
  return run('正在读取并保存' + label + '…', signal => uploadDraft({ [isTeam ? 'team' : 'station']: file }, signal))
}

function migrateLegacyDraft() {
  if (uploadLocked.value || state.revision !== 0 || !legacyDraft.value) return
  const { workbook, configuration } = legacyDraft.value
  const files = { ...(workbook.file ? { station: workbook.file } : {}), ...(workbook.teamFile ? { team: workbook.teamFile } : {}) }
  return run('正在迁移旧草稿…', signal => uploadDraft(files, signal, configuration?.groups ?? []))
}
function bestEffortDownload(url, filename) {
  try { startDownload(url, filename) } catch { /* Keep the manual link when the browser blocks an automatic download. */ }
}
function generateRanking() {
  if (!state.pages.length) return
  return run('正在生成排位记分纸…', async signal => {
    const blob = await eventAPI.rankingScorecards(props.event.id, { pages: state.pages }, signal)
    if (disposed) return
    const url = createScorecardUrl(blob, PDF.mimeType, '排位 PDF')
    clearUrl(state, 'rankingUrl')
    state.rankingUrl = url
    bestEffortDownload(url, eventName.value + '_排位记分纸.pdf')
  })
}
async function getGroupArtifact(group, artifact, signal) {
  if (disposed) return false
  if (group[artifact.blobKey]) return true
  try {
    const blob = await artifact.request(props.event.id, {
      bow_type: group.bowType, distance: group.distance, gender_group: group.genderGroup,
      participant_count: group.participantCount,
      ...(teamFormat(group) ? { competition_format: teamFormat(group) } : {}),
      ranges: Object.fromEntries(group.rounds.map(round => [round.key, [...group.ranges[round.key]]])),
    }, signal)
    if (disposed) return false
    group[artifact.urlKey] = createScorecardUrl(blob, artifact.mimeType, artifact.label)
    group[artifact.blobKey] = blob
    return true
  } catch (reason) {
    if (!disposed) {
      const message = await scorecardErrorMessage(reason, '生成失败，请重试。')
      if (!disposed) group.error = [group.error, artifact.label + '：' + message].filter(Boolean).join('；')
    }
    return false
  }
}
function generateSingle(group, artifact) {
  if (!state.planned || !validGroup(group) || !groupArtifacts(group).includes(artifact)) return
  return run('正在生成 ' + group.label + ' ' + artifact.label + '…', async signal => {
    group.error = ''
    if (await getGroupArtifact(group, artifact, signal) && !disposed) {
      bestEffortDownload(group[artifact.urlKey], groupFilename(group, artifact))
    }
    if (artifact === PDF && !teamFormat(group)) await getGroupArtifact(group, CHECKLIST, signal)
  })
}
function generateBatch() {
  if (!canBatch.value) return
  return run('正在生成淘汰赛手卡…', async signal => {
    if (state.zipUrl) { bestEffortDownload(state.zipUrl, zipFilename.value); return }
    const groups = playable.value
    const entries = []
    let failed = false
    for (const [index, group] of groups.entries()) {
      if (disposed) return
      operation.value = '正在处理淘汰赛手卡 ' + (index + 1) + ' / ' + groups.length + '：' + group.label
      group.error = ''
      for (const artifact of groupArtifacts(group)) {
        if (await getGroupArtifact(group, artifact, signal)) {
          entries.push({ name: groupFilename(group, artifact), blob: group[artifact.blobKey] })
        } else failed = true
      }
    }
    if (disposed) return
    if (failed) throw new Error('有文件生成失败。已生成的文件可以单独下载；请重试后下载全部 ZIP。')
    operation.value = '正在打包全部淘汰赛手卡…'
    const { buildScorecardZip } = await import('@/utils/scorecardBatch')
    const blob = await buildScorecardZip(entries)
    if (disposed) return
    state.zipUrl = URL.createObjectURL(blob)
    bestEffortDownload(state.zipUrl, zipFilename.value)
  })
}
async function close() {
  if (operation.value || !open.value) return
  await pendingRangeSave
  if (disposed || operation.value || !open.value) return
  open.value = false
  await nextTick()
  if (!disposed) emit('close')
}
async function loadDivisionDictionary(signal) {
  try {
    const response = await dictionaryAPI.getAll(signal)
    if (!disposed && Array.isArray(response?.data?.competitionGroups)) divisionDictionary.value = response.data.competitionGroups
  } catch {
    // Explicit workbook groups still sort correctly if the dictionary is unavailable.
  }
}
onMounted(() => {
  void run('正在加载组别及服务器草稿…', signal => Promise.all([restoreDraft(signal), loadDivisionDictionary(signal)]))
})
onBeforeUnmount(() => { disposed = true; controller?.abort() })
</script>

<style scoped>
.scorecard-content { display: grid; align-content: start; flex: 1; min-height: 0; overflow-y: auto; gap: 12px; padding: 2px 6px; color: #333; font-size: 14px; }
.scorecard-section, .group { display: grid; gap: 8px; }
.scorecard-content p, .scorecard-content h4, .scorecard-content h5 { margin: 0; }
.workbook-inputs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 230px), 1fr)); gap: 10px; align-items: start; }
.workbook { display: grid; gap: 6px; min-width: 0; }
.workbook input { max-width: 100%; }
.format-label { display: inline-block; margin-right: 7px; padding: 1px 5px; border-radius: 4px; background: #eef2ff; color: #253c81; font-size: 12px; }
.group { container: scorecard-group / inline-size; border: 1px solid #dce2f0; border-radius: 8px; padding: 10px; }
.group h5 { font-size: 15px; }
.group:focus { outline: 2px solid #335fcc; outline-offset: -2px; }
.group-search { display: flex; flex-wrap: wrap; align-items: end; gap: 8px; padding: 10px; border: 1px solid #dce2f0; border-radius: 8px; background: #f5f7fd; }
.group-search-field { display: grid; flex: 1 1 210px; gap: 4px; min-width: 0; font-weight: 600; }
.group-search-field input { box-sizing: border-box; min-width: 0; padding: 6px 8px; border: 1px solid #8292ae; border-radius: 5px; background: #fff; font-size: 16px; }
.group-search .search-status { flex-basis: 100%; color: #4a5b77; font-size: 12px; }
.rounds { display: grid; grid-template-columns: repeat(6, minmax(0, 1fr)); gap: 8px; }
.main-round-start { grid-column-start: 1; }
.rounds fieldset { min-width: 0; margin: 0; padding: 6px 8px 8px; border: 1px solid #e4e7f1; border-radius: 6px; }
.rounds legend { padding: 0 4px; font-weight: 600; }
.round-inputs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 52px), 1fr)); gap: 6px; }
.round-inputs label { display: grid; gap: 3px; min-width: 0; font-size: 12px; }
.round-inputs input {
  width: 100%; min-width: 0; min-height: 34px; box-sizing: border-box;
  padding: 5px 6px; border: 1px solid #8292ae; border-radius: 5px;
  background: #f5f7fd; color: #1d2b47; font-size: 16px;
}
.round-inputs input:focus { border-color: #335fcc; outline: 2px solid #335fcc; outline-offset: 1px; background: #fff; }
.round-inputs input:disabled { opacity: .65; }
@container scorecard-group (max-width: 620px) { .rounds { grid-template-columns: repeat(3, minmax(0, 1fr)); } }
@container scorecard-group (max-width: 400px) { .rounds { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
.actions { display: grid; justify-items: start; row-gap: 10px; }
.generate-actions, .download-actions {
  display: flex; flex-wrap: wrap; align-items: center; gap: 10px 12px;
  min-inline-size: 0; max-inline-size: 100%;
}
.generate-actions > button { flex: 0 0 auto; box-sizing: border-box; max-inline-size: 100%; min-block-size: 36px; margin: 0; }
.scorecard-content button { border: 1px solid #b8c6ee; border-radius: 5px; padding: 6px 10px; background: #eef2ff; color: #253c81; cursor: pointer; }
.scorecard-content button:disabled { opacity: .55; cursor: not-allowed; }
.scorecard-content a { color: #294fb5; }
.progress { position: sticky; top: 0; z-index: 1; padding: 6px; background: #eef2ff; border-radius: 5px; }
.rounds .hint { margin-top: 5px; font-size: 12px; color: #555; }
.storage-note { font-size: 12px; color: #555; }
.draft-feedback { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.error, .rounds .hint.error { color: #a02e29; }
</style>
