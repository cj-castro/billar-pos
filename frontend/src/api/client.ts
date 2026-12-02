import axios from 'axios'
import { useAuthStore } from '../stores/authStore'
import i18n from '../i18n'
import { queryClient } from './queryClient'

const client = axios.create({
  baseURL: '/api/v1',
  headers: { 'Content-Type': 'application/json' },
})

client.interceptors.request.use((config) => {
  const token = useAuthStore.getState().accessToken
  if (token) config.headers.Authorization = `Bearer ${token}`
  return config
})

// Track whether a refresh is in-flight to avoid multiple concurrent refresh calls
let isRefreshing = false
let pendingQueue: Array<{ resolve: (token: string) => void; reject: (err: unknown) => void }> = []

function drainQueue(token: string) {
  pendingQueue.forEach(({ resolve }) => resolve(token))
  pendingQueue = []
}
function rejectQueue(err: unknown) {
  pendingQueue.forEach(({ reject }) => reject(err))
  pendingQueue = []
}

client.interceptors.response.use(
  (r) => r,
  async (err) => {
    const originalRequest = err.config

    // Licensing: show the server's English text when the UI is in English (one place, so
    // every existing toast that reads `.message` gets it), and re-check the license when
    // the server says the system is locked.
    const body = err.response?.data
    if (body && typeof body === 'object') {
      if (i18n.language === 'en' && body.message_en) body.message = body.message_en
      if (err.response.status === 403 && body.error === 'LICENSE_LOCKED') {
        queryClient.invalidateQueries({ queryKey: ['license'] })
      }
    }

    if (err.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true

      const refreshToken = useAuthStore.getState().refreshToken
      if (!refreshToken) {
        useAuthStore.getState().logout()
        window.location.href = '/login'
        return Promise.reject(err)
      }

      if (isRefreshing) {
        return new Promise((resolve, reject) => {
          pendingQueue.push({
            resolve: (token) => {
              originalRequest.headers.Authorization = `Bearer ${token}`
              resolve(client(originalRequest))
            },
            reject,
          })
        })
      }

      isRefreshing = true
      try {
        const res = await axios.post('/api/v1/auth/refresh', null, {
          headers: { Authorization: `Bearer ${refreshToken}` },
        })
        const newToken: string = res.data.access_token
        useAuthStore.getState().setAccessToken(newToken)
        drainQueue(newToken)
        originalRequest.headers.Authorization = `Bearer ${newToken}`
        return client(originalRequest)
      } catch (refreshErr: any) {
        rejectQueue(refreshErr)
        // Only destroy the session when the server definitively rejected the
        // refresh token. A network error (backend restarting, tunnel dropped,
        // device offline) must NOT log the user out: the token is still valid
        // and the next request will succeed once connectivity returns.
        const status = refreshErr?.response?.status
        if (status === 401 || status === 422) {
          useAuthStore.getState().logout()
          window.location.href = '/login'
        }
        return Promise.reject(refreshErr)
      } finally {
        isRefreshing = false
      }
    }

    return Promise.reject(err)
  }
)

export default client
