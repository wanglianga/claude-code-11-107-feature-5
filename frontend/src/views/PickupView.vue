<template>
  <div class="page">
    <div class="card spread">
      <div>
        <h3 style="margin:0">🎫 领取台 · {{ store.staff?.name }}</h3>
        <span class="tiny muted">核验当前封签、授权范围与实际交出袋集合，再逐人推导是否交齐；交出不可远程取消回台</span>
      </div>
      <div class="row">
        <select v-model="orderId" @change="load" style="min-width:260px">
          <option value="">— 选择外带单 —</option>
          <option v-for="o in orders" :key="o.id" :value="o.id">
            {{ o.code }}｜{{ o.title }}｜{{ statusText(o.status) }}
          </option>
        </select>
        <button @click="loadOrders">刷新</button>
      </div>
    </div>

    <template v-if="order">
      <!-- 授权与逐人状态 -->
      <div class="grid grid-2" style="margin-top:16px">
        <div class="card">
          <h3>① 领取授权范围</h3>
          <table>
            <thead><tr><th>食客</th><th>授权方式</th><th>被授权人</th></tr></thead>
            <tbody>
              <tr v-for="d in order.diners" :key="d.id">
                <td>{{ d.name }}</td>
                <td><span class="badge" :class="d.pickup_mode === 'shared' ? 'b-ready' : 'b-serving'">
                  {{ d.pickup_mode === 'shared' ? '共同领取' : '各领各的' }}</span></td>
                <td class="mono">{{ d.authorized_pickup }}</td>
              </tr>
            </tbody>
          </table>
          <div class="tiny muted" style="margin-top:6px">
            有效授权：<span v-for="g in activeGrants" :key="g.id" class="mono">
              【{{ g.scope === 'shared' ? '全单' : '本人' }}】{{ g.grant_name }} </span>
          </div>
          <div class="row" style="margin-top:10px" v-if="isManager">
            <button class="ghost" @click="switchMode('self')">临时改各领各的</button>
            <button class="ghost" @click="switchMode('shared')">恢复共同领取</button>
          </div>
        </div>

        <div class="card">
          <h3>② 逐人交齐推导（六盒总数对上 ≠ 归属正确）</h3>
          <table>
            <thead><tr><th>食客</th><th>依赖袋</th><th>已交盒</th><th>尚欠盒</th><th>结论</th></tr></thead>
            <tbody>
              <tr v-for="f in order.fulfillment" :key="f.diner_no">
                <td>{{ f.name }}</td>
                <td class="tiny">{{ f.depends_on_bags.join('、') || '—' }}</td>
                <td class="tiny mono">{{ f.delivered_boxes.join('、') || '—' }}</td>
                <td class="tiny mono" :style="f.owed_boxes.length ? 'color:var(--red);font-weight:700' : ''">
                  {{ f.owed_boxes.join('、') || '无' }}</td>
                <td><span class="badge" :class="f.complete ? 'b-served' : 'b-disposal'">
                  {{ f.complete ? '已交齐' : '未齐' }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 实物袋与封签 -->
      <div class="card" style="margin-top:16px">
        <h3>③ 实际交出的袋集合（只可勾选当前有效封签的封袋）</h3>
        <div class="grid" style="gap:12px">
          <div class="item-card" v-for="bag in order.bags" :key="bag.id"
               :style="bagStyle(bag.status)">
            <div class="spread">
              <label style="margin:0;display:flex;align-items:center;gap:6px">
                <input type="checkbox" :value="bag.id" v-model="selectedBags"
                       :disabled="bag.status !== 'sealed'" />
                <b>袋 {{ bag.label }}（#{{ bag.bag_no }}）</b>
              </label>
              <span class="badge" :class="bagBadge(bag.status)">{{ bagText(bag.status) }}</span>
            </div>
            <div class="tiny" style="margin-top:6px">
              {{ bag.box_count }} 盒（{{ bag.temps.includes('hot') ? '热' : '' }}{{ bag.temps.includes('cold') ? '冷' : '' }}）
              ｜盒：<span class="mono">{{ bag.boxes.map((b) => b.box_code).join('、') }}</span>
            </div>
            <div class="tiny" style="margin-top:4px">
              封签：
              <b v-if="bag.active_seal" class="mono" style="color:var(--green)">
                {{ bag.active_seal.seal_code }}（有效）</b>
              <b v-else class="mono" style="color:var(--red)">无有效封签，不可交出</b>
              <span v-if="bag.divider_attached" class="badge b-held" style="margin-left:6px">隔温合格</span>
            </div>
            <div class="row" style="margin-top:6px">
              <button class="ghost tiny" @click="dispute(bag)">两人争此袋登记</button>
              <button v-if="isManager && bag.status !== 'delivered'" class="red tiny"
                      @click="missing(bag)">报失（缺袋）</button>
            </div>
          </div>
        </div>

        <div class="row" style="margin-top:14px">
          <label style="margin:0">来人姓名/口令</label>
          <input v-model="claimer" placeholder="如 骆霞" style="width:180px" />
          <button class="green" :disabled="!selectedBags.length || !claimer.trim()"
                  @click="collect">核验并交出选中的 {{ selectedBags.length }} 袋</button>
          <span class="tiny muted">系统将复核每袋当前封签、来人授权范围，再逐人算尚欠盒</span>
        </div>
      </div>

      <!-- 领取记录 -->
      <div class="card" style="margin-top:16px">
        <h3>④ 领取记录（只增不改，不能远程取消回台）</h3>
        <table>
          <thead><tr><th>时刻</th><th>来人</th><th>交出袋</th><th>逐人结果</th></tr></thead>
          <tbody>
            <tr v-for="r in order.pickup_records" :key="r.id">
              <td class="mono">{{ fmt(r.created_at) }}</td>
              <td>{{ r.claimer }}</td>
              <td class="tiny mono">{{ r.bag_labels.join('、') }}</td>
              <td class="tiny">
                <span v-for="row in r.result" :key="row.diner_no"
                      :style="row.complete ? 'color:var(--green)' : 'color:var(--red)'">
                  {{ row.name }}:{{ row.complete ? '齐' : '欠' + row.owed_boxes.join('/') }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
        <p v-if="!order.pickup_records.length" class="muted tiny">还没有领取记录</p>
      </div>

      <!-- 待办与结单 -->
      <div class="card" style="margin-top:16px">
        <h3>⑤ 异常待办 <span class="pill-count">{{ openTodos.length }}</span></h3>
        <table>
          <thead><tr><th>类型</th><th>说明</th><th>状态</th><th></th></tr></thead>
          <tbody>
            <tr v-for="t in order.todos" :key="t.id">
              <td><span class="badge b-disposal">{{ todoText(t.kind) }}</span></td>
              <td class="tiny">{{ t.detail }}</td>
              <td><span class="badge" :class="t.status === 'open' ? 'b-cooking' : 'b-served'">
                {{ t.status === 'open' ? '待处理' : '已裁决' }}</span></td>
              <td>
                <button v-if="t.status === 'open' && isManager" class="primary tiny"
                        @click="resolveTodo(t)">裁决</button>
              </td>
            </tr>
          </tbody>
        </table>
        <div class="row" style="margin-top:12px" v-if="isManager">
          <button class="primary" @click="close">全部交齐且无待办后结单</button>
          <span class="tiny muted">有未决待办或仍有食客欠盒时会被拒绝</span>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, store, uuidKey } from '../api/client'

const orders = ref([])
const orderId = ref('')
const order = ref(null)
const selectedBags = ref([])
const claimer = ref('')
let timer = null

const isManager = computed(() => store.staff?.role === 'manager')
const activeGrants = computed(() => (order.value?.grants || []).filter((g) => g.active))
const openTodos = computed(() => (order.value?.todos || []).filter((t) => t.status === 'open'))

const statusText = (s) => ({
  draft: '草稿', packing: '装袋中', ready: '待领取', partial: '部分领取',
  collected: '全部交齐', closed: '已结单',
}[s] || s)
const bagText = (s) => ({
  open: '开口', sealed: '已封签', opened: '已开封', broken: '破损', missing: '丢失', delivered: '已交出',
}[s] || s)
const bagBadge = (s) => ({
  open: 'b-queued', sealed: 'b-ready', opened: 'b-held', broken: 'b-disposal',
  missing: 'b-cancelled', delivered: 'b-served',
}[s] || 'b-queued')
const bagStyle = (s) => {
  if (s === 'broken' || s === 'missing') return 'border-left:4px solid var(--red)'
  if (s === 'delivered') return 'border-left:4px solid var(--green);opacity:.7'
  if (s === 'sealed') return 'border-left:4px solid var(--blue)'
  return ''
}
const todoText = (k) => ({
  bag_broken: '袋破', partial_pickup: '只接一袋/欠盒', pickup_mode_changed: '改授权',
  missing_bag: '缺袋丢失', duplicate_box: '重复盒码', stale_seal: '旧封签重现',
  bag_dispute: '两人争袋', mispack: '错装', seal_unknown: '封签未知', reopen: '漏装开封',
}[k] || k)
const fmt = (sec) => `${String(Math.floor(sec / 60)).padStart(2, '0')}:${String(sec % 60).padStart(2, '0')}`

async function loadOrders() {
  orders.value = await api.get('/takeaway/orders')
  if (!orderId.value && orders.value.length) orderId.value = orders.value[0].id
}
async function load() {
  if (!orderId.value) { order.value = null; return }
  order.value = await api.get(`/takeaway/orders/${orderId.value}`)
  selectedBags.value = selectedBags.value.filter((id) =>
    order.value.bags.some((b) => b.id === id && b.status === 'sealed'))
}
async function collect() {
  if (!selectedBags.value.length) return
  try {
    const r = await api.post(`/takeaway/orders/${orderId.value}/collect`,
      { bag_ids: selectedBags.value, claimer: claimer.value.trim(), note: '' }, uuidKey())
    const incomplete = r.record.result.filter((x) => !x.complete)
    if (incomplete.length) {
      window.$toast(`已交出 ${r.record.bag_labels.join('、')}，仍有 ${incomplete.length} 人未齐，已登记待办`, 'err')
    } else {
      window.$toast('全部食客交齐')
    }
    selectedBags.value = []
    await load()
  } catch (e) { window.$toast(e.message, 'err'); await load() }
}
async function switchMode(mode) {
  const note = prompt(mode === 'self' ? '临时改各领各的，说明原因' : '恢复共同领取', '') ?? ''
  try {
    await api.post(`/takeaway/orders/${orderId.value}/pickup-mode`, { mode, note }, uuidKey())
    window.$toast('授权模式已变更并留痕')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function dispute(bag) {
  const a = prompt('争议人 A 姓名', claimer.value || '') ?? ''
  const b = prompt('争议人 B 姓名', '') ?? ''
  if (!a || !b) return
  try {
    await api.post(`/takeaway/orders/${orderId.value}/dispute`,
      { bag_id: bag.id, claimer_a: a, claimer_b: b }, uuidKey())
    window.$toast('争袋已登记待办，等待裁决')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function missing(bag) {
  const note = prompt(`登记袋 ${bag.label} 丢失？其封签作废，领取按未交出处理`, '') ?? ''
  try {
    await api.post(`/takeaway/bags/${bag.id}/missing`, { note }, uuidKey())
    window.$toast('缺袋已登记')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function resolveTodo(t) {
  const note = prompt('裁决说明', '已人工处理') ?? ''
  try {
    await api.post(`/takeaway/todos/${t.id}/resolve`, { note }, uuidKey())
    window.$toast('待办已裁决')
    await load()
  } catch (e) { window.$toast(e.message, 'err') }
}
async function close() {
  if (!confirm('确认结单？须所有食客交齐且无未决待办。')) return
  try {
    await api.post(`/takeaway/orders/${orderId.value}/close`, {}, uuidKey())
    window.$toast('外带单已结单')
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
