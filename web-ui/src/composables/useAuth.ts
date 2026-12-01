import { computed, ref } from 'vue'
import { wsService } from '@/services/websocket'

const username = ref<string | null>(null)
const isAuthenticated = computed(() => username.value !== null)
let sessionChecked = false
let sessionCheck: Promise<void> | null = null

function setAuthenticated(user: string) {
  username.value = user
  sessionChecked = true
  wsService.start()
}

export function invalidateSession() {
  username.value = null
  sessionChecked = true
  wsService.stop()
  if (window.location.pathname !== '/login') {
    window.location.replace('/login')
  }
}

export async function restoreAuthSession() {
  if (sessionChecked) {
    return
  }
  if (!sessionCheck) {
    sessionCheck = fetch('/auth/status', { credentials: 'same-origin', cache: 'no-store' })
      .then(async (response) => {
        if (response.ok) {
          const data = await response.json()
          setAuthenticated(data.username)
        } else if (response.status === 401) {
          sessionChecked = true
        }
      })
      .catch(() => {
        // A later navigation can retry when the management service is available.
      })
      .finally(() => {
        sessionCheck = null
      })
  }
  await sessionCheck
}

wsService.on('session_expired', invalidateSession)

export function useAuth() {
  async function login(user: string, pass: string): Promise<boolean> {
    const response = await fetch('/auth/status', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ username: user, password: pass }),
    })
    if (response.status === 401) {
      return false
    }
    if (!response.ok) {
      throw new Error(`Login failed (${response.status})`)
    }
    const data = await response.json()
    setAuthenticated(data.username)
    return true
  }

  async function logout(): Promise<void> {
    const response = await fetch('/auth/logout', {
      method: 'POST',
      credentials: 'same-origin',
    })
    if (!response.ok) {
      throw new Error(`Logout failed (${response.status})`)
    }
    invalidateSession()
  }

  return { username, isAuthenticated, login, logout }
}
