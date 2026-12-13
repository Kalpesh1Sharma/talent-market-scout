import { ArrowUpRight, ChevronRight, Menu } from 'lucide-react'
import { lazy, Suspense, useEffect, useState } from 'react'
import { Link, Route, Routes, useLocation, useMatch } from 'react-router'
import { useHealth } from './api/health'
import { Loading, Modal, Notice } from './components/ui'
import { HistoryPage } from './pages/HistoryPage'
import { ResearchForm } from './pages/ResearchForm'
import { RunPage } from './pages/RunPage'

const links = [
  { to: '/', name: 'New research' },
  { to: '/history', name: 'Research history' },
  { to: '/reports', name: 'Reports' },
]
const ReportPage = lazy(() => import('./pages/ReportPage').then((module) => ({ default: module.ReportPage })))

function Wordmark({ onSelect }: { onSelect?: () => void }) {
  return <Link className="brand" onClick={onSelect} to="/">
    <img src="/scout.svg" alt="" width="35" height="35" /><span>Scout</span>
  </Link>
}

function Navigation({ onSelect }: { onSelect?: () => void }) {
  const { pathname } = useLocation()
  const research = useMatch('/research/:runId')
  const report = useMatch('/research/:runId/report')
  const parent = report ? '/reports' : research ? '/history' : undefined
  return <nav className="workspace-nav" aria-label="Workspace">
    {links.map(({ to, name }) =>
      <Link key={to} to={to} aria-current={pathname === to ? 'page' : parent === to ? 'location' : undefined}
        onClick={onSelect}>{name}</Link>)}
  </nav>
}

export function App() {
  const [menu, setMenu] = useState(false)
  const { pathname, hash } = useLocation()
  const runRoute = useMatch('/research/:runId')
  const reportRoute = useMatch('/research/:runId/report')
  const active = links.find(({ to }) => to === pathname)
  const page = active?.name ?? (reportRoute ? 'Market brief' : runRoute ? 'Research run' : 'Page unavailable')
  const health = useHealth()
  const connected = health.data?.status === 'ok'
  const status = health.isError ? 'Backend offline' : connected ? 'Backend online' : 'Checking backend'

  useEffect(() => {
    if (hash) document.getElementById(hash.slice(1))?.scrollIntoView()
    else window.scrollTo({ top: 0 })
  }, [pathname, hash])

  return <div className="workspace">
    <a className="skip-link" href="#workspace-main">Skip to content</a>
    <header className="topbar">
      <div className="topbar-inner">
        <div className="masthead-brand">
          <Modal drawer open={menu} onOpenChange={setMenu} title="Workspace navigation"
            trigger={<button className="icon-button menu-button" type="button" aria-label="Open navigation"><Menu size={22} /></button>}>
            <Wordmark onSelect={() => setMenu(false)} />
            <Navigation onSelect={() => setMenu(false)} />
          </Modal>
          <Wordmark />
        </div>
        <div className="desktop-nav"><Navigation /></div>
        <div className="health" role="status">
          <span className={`health-dot ${health.isError ? 'offline' : connected ? 'online' : ''}`} />
          <span>{status}</span>
          {(health.data?.mode === 'read-only' || health.data?.mode === 'public-demo') && <span className="health-mode">Read-only</span>}
          {health.isError && <button type="button" className="text-button" onClick={() => void health.refetch()}>Retry</button>}
        </div>
      </div>
    </header>
    <div className="workspace-main">
      <nav aria-label="Breadcrumb" className="breadcrumbs">
        <Link to={reportRoute ? '/reports' : runRoute ? '/history' : '/'}>{reportRoute ? 'Reports' : runRoute ? 'Research history' : 'Workspace'}</Link>
        <ChevronRight size={13} aria-hidden="true" /><span aria-current="page">{page}</span>
      </nav>
      <main id="workspace-main" tabIndex={-1} className="main-content">
        <Routes>
          <Route index element={<ResearchForm />} />
          <Route path="history" element={<HistoryPage />} />
          <Route path="reports" element={<HistoryPage reportsOnly />} />
          <Route path="research/:runId" element={<RunPage />} />
          <Route path="research/:runId/report" element={<Suspense fallback={<Loading>Loading the market brief…</Loading>}><ReportPage /></Suspense>} />
          <Route path="*" element={<Notice title="Page unavailable">Check the address or <Link className="inline-link" to="/">return to new research <ArrowUpRight size={14} /></Link>.</Notice>} />
        </Routes>
      </main>
    </div>
  </div>
}
