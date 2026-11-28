import { createRouter, createWebHistory } from 'vue-router'
import { store } from './api/client'

import LoginView from './views/LoginView.vue'
import CustomerView from './views/CustomerView.vue'
import KitchenView from './views/KitchenView.vue'
import RunnerView from './views/RunnerView.vue'
import ManagerView from './views/ManagerView.vue'
import PackingView from './views/PackingView.vue'
import PickupView from './views/PickupView.vue'

const routes = [
  { path: '/', redirect: '/customer' },
  { path: '/login', component: LoginView },
  { path: '/customer', component: CustomerView },
  { path: '/kitchen', component: KitchenView, meta: { role: 'chef' } },
  { path: '/runner', component: RunnerView, meta: { role: 'runner' } },
  { path: '/packing', component: PackingView, meta: { roles: ['packer', 'manager'] } },
  { path: '/pickup', component: PickupView, meta: { roles: ['packer', 'manager'] } },
  { path: '/manager', component: ManagerView, meta: { role: 'manager' } },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
})

router.beforeEach((to) => {
  if (to.meta.role || to.meta.roles) {
    if (!store.staff) return { path: '/login', query: { redirect: to.fullPath } }
    const allowed = to.meta.roles || [to.meta.role]
    if (!allowed.includes(store.staff.role)) {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }
  return true
})
