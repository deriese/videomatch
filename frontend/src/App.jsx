import { useState, useEffect } from 'react'
import { tryRestoreSession, api } from './lib/api'
import LoginPage     from './pages/LoginPage'
import DashboardPage from './pages/DashboardPage'
import CallPage      from './pages/CallPage'
import './App.css'

export default function App() {
  const [user,        setUser]        = useState(null)
  const [activeMatch, setActiveMatch] = useState(null)
  const [loading,     setLoading]     = useState(true)

  useEffect(() => {
    tryRestoreSession().then(async ok => {
      if (ok) {
        const res = await api.get('/auth/me')
        if (res.ok) setUser(await res.json())
      }
    }).finally(() => setLoading(false))
  }, [])

  async function handleLogout() {
    await api.post('/auth/logout')
    setUser(null)
    setActiveMatch(null)
  }

  if (loading) return <div className="splash">VM</div>
  if (!user)   return <LoginPage onLogin={setUser} />

  if (activeMatch)
    return (
      <CallPage
        key={activeMatch.match_id}   // remounts cleanly on re-enter
        match={activeMatch}
        user={user}
        onLeave={() => setActiveMatch(null)}
      />
    )

  return (
    <DashboardPage
      user={user}
      onJoinCall={setActiveMatch}
      onLogout={handleLogout}
    />
  )
}
