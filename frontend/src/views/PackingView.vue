<template>
  <div class="page">
    <div class="card spread">
      <div>
        <h3 style="margin:0">📦 打包台 · {{ store.staff?.name }}</h3>
        <span class="tiny muted">草稿只安排装法不动实物；逐盒扫码才移位，封签复核后清单与封签号不可原地改写</span>
      </div>
      <div class="row">
        <select v-model="orderId" @change="load" style="min-width:240px">
          <option value="">— 选择外带单 —</option>
          <option v-for="o in orders" :key="o.id" :value="o.id">
            {{ o.code }}｜{{ o.title }}｜{{ statusText(o.status) }}
          </option>
        </select>
        <button @click="loadOrders">刷新</button>
      </div>
    </div>

    <template v-if="order">
      <!-- 总览：食客 / 盒 / 耗材 / 唯一位置核对 -->
      <div class="grid grid-2" style="margin-top:16px">
        <div class="card">
          <h3>① 食客与盒归属（共 {{ order.boxes.length }} 盒）</h3>
          <table>
            <thead><tr><th>食客</th><th>盒号</th><th>冷热</th><th>菜品</th><th>当前位置</th><th>状态</th></tr></thead>
            <tbody>
              <tr v-for="b in order.boxes" :key="b.id">
                <td>{{ b.diner_name }}</td>
                <td class="mono"><b>{{ b.box_code }}</b></td>
                <td><span class="badge" :class="b.temp_attr === 'hot' ? 'b-cooking' : 'b-ready'">
                  {{ b.temp_attr === 'hot' ? '热盒' : '冷盒' }}</span></td>
                <td class="tiny">{{ b.dish_name }}</td>
                <td class="tiny">{{ b.current_bag_label || '未入袋' }}</td>
                <td><span class="badge" :class="boxBadge(b.status)">{{ boxText(b.status) }}</span></td>
              </tr>
            </tbody>
          </table>
          <p class="tiny muted" style="margin-top:8px">
            每盒单值位置核对：已入袋 {{ locatedCount }} / {{ order.boxes.length }}，
            重复位置 {{ dupPosition ? '存在⚠️' : '无' }}
          </p>
        </div>

        <div class="card">
          <h3>② 耗材对账（真实出库 vs 草稿）</h3>
          <div class="kv">
            <span class="k">实物袋</span><b>{{ order.material_usage.bag_total }} 个</b>
            <span class="k">隔温组件</span><b>{{ order.material_usage.divider_total }} 个</b>
            <span class="k">封签累计</span><b>{{ order.material_usage.seal_total }} 张</b>
            <span class="k">有效封签</span><b>{{ order.material_usage.active_seal_total }} 张</b>
            <span class="k">已作废封签</span><b>{{ order.material_usage.voided_seal_total }} 张</b>
          </div>
          <p class="tiny muted" style="margin-top:8px">
            规则：每袋最多 3 盒；冷热同袋必须有 1 个合格隔温组件才能封签；开封/破袋作废原签，重封必出新签号。
          </p>
          <h3 style="margin-top:14px">逐人交齐推导</h3>
          <table>
            <thead><tr><th>食客</th><th>依赖袋</th><th>已交</th><th>尚欠</th><th>结论</th></tr></thead>
            <tbody>
              <tr v-for="f in order.fulfillment" :key="f.diner_no">
                <td>{{ f.name }}</td>
                <td class="tiny">{{ f.depends_on_bags.join('、') || '—' }}</td>
                <td class="tiny mono">{{ f.delivered_boxes.join('、') || '—' }}</td>
                <td class="tiny mono" :style="f.owed_boxes.length ? 'color:var(--red)' : ''">
                  {{ f.owed_boxes.join('、') || '无' }}</td>
                <td><span class="badge" :class="f.complete ? 'b-served' : 'b-disposal'">
                  {{ f.complete ? '已交齐' : '未齐' }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 草稿装法 -->
      <div class="card" style="margin-top:16px" v-if="order.status === 'draft'">
        <h3>③ 装法草稿（不改变实物位置）</h3>
        <div class="row">
          <button class="primary" @click="genPlans">生成两种装法并对照耗材</button>
          <span class="tiny muted">两位食客以上建议对比按人/按冷热的袋数与隔温组件数</span>
        </div>
        <div class="grid grid-2" style="margin-top:12px">
          <div class="item-card" v-for="strat in ['by_person', 'by_temp']" :key="strat">
            <div class="spread">
              <b>{{ strat === 'by_person' ? '按人分袋（归属清楚）' : '按冷热分袋（省耗材）' }}</b>
              <span class="badge b-ready">{{ planStat(strat).bag_count }} 袋 /
                {{ planStat(strat).divider_count }} 组件</span>
            </div>
            <div v-for="pb in planBags(strat)" :key="pb.plan_seq" class="tiny" style="margin-top:6px">
              计划袋 #{{ pb.plan_seq }}：<span class="mono">{{ pb.box_codes.join('、') }}</span>
              <span v-if="pb.needs_divider" class="badge b-held" style="margin-left:6px">需隔温组件</span>
            </div>
            <button class="green" style="width:100%;margin-top:10px"
                    :disabled="!hasPlan(strat)" @click="commit(strat)">
              提交此装法、建 {{ planStat(strat).bag_count }} 个空袋
            </button>
          </div>
        </div>
      </div>

      <!-- 实物袋：扫码 / 隔温 / 封签 -->
      <div class="card" style="margin-top:16px" v-if="order.bags.length">
        <h3>④ 实物袋逐盒扫码与封签复核 <span class="pill-count">{{ order.bags.length }}</span></h3>
        <div class="grid" style="gap:12px">
          <div class="item-card" v-for="bag in order.bags" :key="bag.id"
               :style="bagStyle(bag.status)">
            <div class="spread">
              <b>袋 {{ bag.label }}（#{{ bag.bag_no }}）</b>
              <span class="badge" :class="bagBadge(bag.status)">{{ bagText(bag.status) }}</span>
            </div>
            <div class="tiny muted" style="margin:4px 0">
              计划序号 {{ bag.plan_seq }}｜{{ bag.box_count }}/{{ bag.max_boxes }} 盒｜
              <span v-if="bag.mixed_temp">冷热同袋
                <span :class="bag.divider_attached ? '' : 'tiny'"
                      :style="bag.divider_attached ? 'color:var(--green)' : 'color:var(--red)'">
                  （隔温组件 {{ bag.divider_attached ? '已装合格' : '缺失⚠️' }}）</span>
              </span>
              <span v-else>单温袋（无需隔温组件）</span>
            </div>
            <table>
              <tbody>
                <tr v-for="b in bag.boxes" :key="b.id">
                  <td class="mono"><b>{{ b.box_code }}</b></td>
                  <td><span class="badge" :class="b.temp_attr === 'hot' ? 'b-cooking' : 'b-ready'">
                    {{ b.temp_attr === 'hot' ? '热' : '冷' }}</span></td>
                  <td class="tiny">{{ b.diner_name }}｜{{ b.dish_name }}</td>
                </tr>
                <tr v-if="!bag.boxes.length"><td class="tiny muted">空袋</td></tr>
              </tbody>
            </table>
            <div v-if="bag.active_seal" class="tiny" style="margin-top:6px">
              当前有效封签：<b class="mono">{{ bag.active_seal.seal_code }}</b>
            </div>
            <div v-if="bag.seal_history.length" class="tiny muted" style="margin-top:4px">
              封签轨迹：<span v-for="s in bag.seal_history" :key="s.id"
                class="mono" :style="s.status === 'voided' ? 'text-decoration:line-through;color:var(--muted)' : ''">
                {{ s.seal_code }}({{ s.status === 'voided' ? '废' : '有效' }}) </span>
            </div>

            <!-- 操作区 -->
            <div class="row" style="margin-top:8px">
              <template v-if="canScan(bag)">
                <input v-model="scanInput[bag.id]" placeholder="扫/输盒码"
                       @keyup.enter="scan(bag)" style="width:120px" />
                <button class="blue" @click="scan(bag)">扫码入袋</button>
                <button class="ghost tiny" @click="scanForce(bag)">强制入袋(经理)</button>
              </template>
              <button v-if="bag.needs_divider && !bag.divider_attached && canScan(bag)"
                      class="primary" @click="divider(bag)">加装隔温组件</button>
              <button v-if="canSeal(bag)" class="green" @click="seal(bag)">复核并封签</button>
              <button v-if="bag.status === 'sealed'" class="ghost" @click="reopen(bag)">漏装开封(废签)</button>
              <button v-if="bag.status !== 'delivered' && bag.status !== 'broken' && bag.status !== 'missing'"
                      class="red" @click="broken(bag)">报破</button>
              <button v-if="bag.status === 'broken'" class="primary" @click="replace(bag)">换全新袋</button>
            </div>
          </div>
        </div>
      </div>

      <!-- 封签核验 -->
      <div class="card" style="margin-top:16px">
        <h3>⑤ 封签回执核验（未知先查原袋，不另造有效封签）</h3>
        <div class="row">
          <input v-model="verifyCode" placeholder="输入封签号" style="width:260px" @keyup.enter="verify" />
          <button class="primary" @click="verify">核验当前封签</button>
        </div>
        <div v-if="verifyResult" class="item-card" style="margin-top:10px"
             :style="verifyResult.valid ? 'border-left:4px solid var(--green)' : 'border-left:4px solid var(--red)'">
          <div class="tiny">
            封签 <b class="mono">{{ verifyResult.seal_code }}</b>：
            <span :style="verifyResult.valid ? 'color:var(--green)' : 'color:var(--red)'">
              {{ verifyText(verifyResult) }}
            </span>
          </div>
          <div class="tiny muted" v-if="verifyResult.bag">原袋：{{ verifyResult.bag }}</div>
          <div class="tiny muted" v-if="verifyResult.current_seal">
            当前有效封签：<b class="mono">{{ verifyResult.current_seal }}</b>
          </div>
        </div>
      </div>

      <!-- 待办 -->
      <div class="card" style="margin-top:16px">
        <h3>⑥ 异常待办 <span class="pill-count">{{ openTodos.length }}</span></h3>
        <table>
          <thead><tr><th>类型</th><th>说明</th><th>袋/盒</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="t in order.todos" :key="t.id">
              <td><span class="badge b-disposal">{{ todoText(t.kind) }}</span></td>
              <td class="tiny">{{ t.detail }}</td>
              <td class="tiny">{{ t.ref_bag_label || '—' }} {{ t.ref_box_code || '' }}</td>
              <td><span class="badge" :class="t.status === 'open' ? 'b-cooking' : 'b-served'">
                {{ t.status === 'open' ? '待处理' : '已裁决' }}</span></td>
              <td>
                <button v-if="t.status === 'open' && isManager" class="primary tiny"
                        @click="resolveTodo(t)">裁决处理</button>
                <span v-else class="tiny muted">{{ t.resolved_note }}</span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!order.todos.length" class="muted tiny">暂无异常待办</p>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref } from 'vue'
import { api, store, uuidKey } from '../api/client'

const orders = ref([])
const orderId = ref('')
const order = ref(null)
const scanInput = reactive({})
const verifyCode = ref('')
const verifyResult = ref(null)
let timer = null

const isManager = computed(() => store.staff?.role === 'manager')
const openTodos = computed(() => (order.value?.todos || []).filter((t) => t.status === 'open'))
const locatedCount = computed(() => (order.value?.boxes || []).filter((b) => b.current_bag_id).length)
const dupPosition = computed(() => {
  const seen = new Set()
  for (const b of order.value?.boxes || []) {
    if (b.current_bag_id) {
      const k = `${b.current_bag_id}:${b.id}`
      if (seen.has(k)) return true
      seen.add(k)
    }
  }
  return false
})

const statusText = (s) => ({
  draft: '草稿', packing: '装袋中', ready: '待领取', partial: '部分领取',
  collected: '全部交齐', closed: '已结单',
}[s] || s)
const boxText = (s) => ({
  unpacked: '未入袋', in_open_bag: '在开口袋', sealed: '已封', delivered: '已交付',
}[s] || s)
const boxBadge = (s) => ({ unpacked: 'b-queued', in_open_bag: 'b-serving', sealed: 'b-ready', delivered: 'b-served' }[s] || 'b-queued')
const bagText = (s) => ({
  open: '开口', sealed: '已封签', opened: '已开封', broken: '破损', missing: '丢失', delivered: '已交出',
}[s] || s)
const bagBadge = (s) => ({
  open: 'b-queued', sealed: 'b-ready', opened: 'b-held', broken: 'b-disposal',
  missing: 'b-cancelled', delivered: 'b-served',
}[s] || 'b-queued')
const bagStyle = (s) => {
  if (s === 'broken' || s === 'missing') return 'border-left:4px solid var(--red)'
  if (s === 'delivered') return 'border-left:4px solid var(--green)'
  if (s === 'sealed') return 'border-left:4px solid var(--blue)'
  return ''
}
const todoText = (k) => ({
  bag_broken: '袋破', partial_pickup: '只接一袋/欠盒', pickup_mode_changed: '改授权',
  missing_bag: '缺袋丢失', duplicate_box: '重复盒码', stale_seal: '旧封签重现',
  bag_dispute: '两人争袋', mispack: '错装', seal_unknown: '封签未知', reopen: '漏装开封',
}[k] || k)

function hasPlan(strat) {
  return (order.value?.plans || []).some((p) => p.strategy === strat)
}
function planStat(strat) {
  const p = (order.value?.plans || []).find((x) => x.strategy === strat)
  return p || { bag_count: 0, divider_count: 0 }
}
function planBags(strat) {
  const p = (order.value?.plans || []).find((x) => x.strategy === strat)
  return p ? p.bags : []
}
const canScan = (bag) => ['open', 'opened'].includes(bag.status)
const canSeal = (bag) => ['open', 'opened'].includes(bag.status)

async function loadOrders() {
  orders.value = await api.get('/takeaway/orders')
  if (!orderId.value && orders.value.length) orderId.value = orders.value[0].id
}
async function load() {
  if (!orderId.value) { order.value = null; return }
  order.value = await api.get(`/takeaway/orders/${orderId.value}`)
}
async function genPlans() {
  try {
    await api.post(`/takeaway/orders/${orderId.value}/plans`, {}, uuidKey())
    window.$toast('已生成两种装法草稿')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function commit(strat) {
  if (!confirm(`确认按${strat === 'by_person' ? '人' : '冷热'}装法建空袋？提交后草稿不可改。`)) return
  try {
    await api.post(`/takeaway/orders/${orderId.value}/commit`, { strategy: strat }, uuidKey())
    window.$toast('已建空袋，开始逐盒扫码')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function doScan(bag, force) {
  const code = (scanInput[bag.id] || '').trim()
  if (!code) return window.$toast('请输入盒码', 'err')
  try {
    await api.post(`/takeaway/bags/${bag.id}/scan`, { box_code: code, force }, uuidKey())
    scanInput[bag.id] = ''
    window.$toast(`盒 ${code} 已入袋 ${bag.label}`)
    await load()
  } catch (e) { window.$toast(e.message, 'err'); await load() }
}
const scan = (bag) => doScan(bag, false)
const scanForce = (bag) => doScan(bag, true)
async function divider(bag) {
  try {
    await api.post(`/takeaway/bags/${bag.id}/divider`, { note: '' }, uuidKey())
    window.$toast('隔温组件已装')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function seal(bag) {
  try {
    const r = await api.post(`/takeaway/bags/${bag.id}/seal`, {}, uuidKey())
    window.$toast(`封签 ${r.seal_code} 已生效`)
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function reopen(bag) {
  const note = prompt(`开封 ${bag.label}？原封签将作废，补装后重新复核出新签号`, '') ?? ''
  try {
    await api.post(`/takeaway/bags/${bag.id}/reopen`, { note }, uuidKey())
    window.$toast('已开封并作废原封签')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function broken(bag) {
  const note = prompt(`登记袋 ${bag.label} 破损？封签作废，需换袋重封`, '') ?? ''
  try {
    await api.post(`/takeaway/bags/${bag.id}/broken`, { note }, uuidKey())
    window.$toast('已登记破袋待办')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function replace(bag) {
  try {
    const r = await api.post(`/takeaway/bags/${bag.id}/replace`, {}, uuidKey())
    window.$toast(`已换全新袋 ${r.label}，请重新装隔温组件并封签`)
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function verify() {
  if (!verifyCode.value.trim()) return
  try {
    verifyResult.value = await api.post(
      `/takeaway/orders/${orderId.value}/verify-seal`,
      { seal_code: verifyCode.value.trim() })
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
function verifyText(r) {
  if (r.valid) return `有效（袋 ${r.bag}，封签状态正常）`
  if (r.reason === 'unknown') return '查无此封签，已登记待办，先查原袋'
  if (r.reason === 'voided') return `旧封签已作废（${r.void_reason}），不可据此交付`
  if (r.reason === 'bag_broken') return '封签虽在但袋已破损'
  if (r.reason === 'bag_missing') return '封签虽在但袋已丢失'
  return r.reason
}
async function resolveTodo(t) {
  const note = prompt(`裁决待办（${todoText(t.kind)}）处理说明`, '已人工处理') ?? ''
  try {
    await api.post(`/takeaway/todos/${t.id}/resolve`, { note }, uuidKey())
    window.$toast('待办已裁决')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}

onMounted(async () => {
  await loadOrders()
  await load()
  timer = setInterval(load, 4000)
})
onUnmounted(() => clearInterval(timer))
</script>
