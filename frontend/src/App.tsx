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

const publicLinks = [
  { to: '/', name: 'Workspace' },
  { to: '/sandbox', name: 'Interactive demo' },
  { to: '/reports', name: 'Reports' },
]

function Navigation({ onSelect, sandbox }: { onSelect?: () => void; sandbox: boolean }) {
  const { pathname } = useLocation()
  const research = useMatch('/research/:runId')
  const report = useMatch('/research/:runId/report')
  const parent = pathname.startsWith('/sandbox/') ? '/sandbox' : report ? '/reports' : research ? '/history' : undefined
  return <nav className="workspace-nav" aria-label="Workspace">
    {(sandbox ? publicLinks : links).map(({ to, name }) =>
      <Link key={to} to={to} aria-current={pathname === to ? 'page' : parent === to ? 'location' : undefined}
        onClick={onSelect}>{name}</Link>)}
  </nav>
}

export function App() {
  const [menu, setMenu] = useState(false)
  const { pathname, hash } = useLocation()
  const runRoute = useMatch('/research/:runId')
  const reportRoute = useMatch('/research/:runId/report')
  const sandboxRun = useMatch('/sandbox/research/:runId')
  const sandboxReport = useMatch('/sandbox/research/:runId/report')
  const health = useHealth()
  const sandbox = health.data?.mode === 'public-sandbox'
  const active = (sandbox ? publicLinks : links).find(({ to }) => to === pathname)
  const page = sandbox && pathname === '/' ? 'Public demo' : active?.name ?? (reportRoute || sandboxReport ? 'Market brief' : runRoute || sandboxRun ? 'Research run' : 'Page unavailable')
  const parent = sandboxRun || sandboxReport ? publicLinks[1] : reportRoute ? links[2] : runRoute ? links[1] : publicLinks[0]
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
            <Navigation onSelect={() => setMenu(false)} sandbox={sandbox} />
          </Modal>
          <Wordmark />
        </div>
        <div className="desktop-nav"><Navigation sandbox={sandbox} /></div>
        <div className="health" role="status">
          <span className={`health-dot ${health.isError ? 'offline' : connected ? 'online' : ''}`} />
          <span>{status}</span>
          {(health.data?.mode === 'read-only' || health.data?.mode === 'public-demo') && <span className="health-mode">Read-only</span>}
          {sandbox && <span className="health-mode">Sandbox</span>}
          {health.isError && <button type="button" className="text-button" onClick={() => void health.refetch()}>Retry</button>}
        </div>
      </div>
    </header>
    <div className="workspace-main">
      <nav aria-label="Breadcrumb" className="breadcrumbs">
        <Link to={parent.to}>{parent.name}</Link>
        <ChevronRight size={13} aria-hidden="true" /><span aria-current="page">{page}</span>
      </nav>
      <main id="workspace-main" tabIndex={-1} className="main-content">
        <Routes>
          <Route index element={<ResearchForm />} />
          <Route path="history" element={<HistoryPage reportsOnly={sandbox} />} />
          <Route path="reports" element={<HistoryPage reportsOnly />} />
          <Route path="research/:runId" element={<RunPage />} />
          <Route path="research/:runId/report" element={<Suspense fallback={<Loading>Loading the market brief…</Loading>}><ReportPage /></Suspense>} />
          <Route path="sandbox" element={<ResearchForm key="sandbox" sandbox />} />
          <Route path="sandbox/research/:runId" element={<RunPage sandbox />} />
          <Route path="sandbox/research/:runId/report" element={<Suspense fallback={<Loading>Loading the market brief…</Loading>}><ReportPage sandbox /></Suspense>} />
          <Route path="*" element={<Notice title="Page unavailable">Check the address or <Link className="inline-link" to="/">return to new research <ArrowUpRight size={14} /></Link>.</Notice>} />
        </Routes>
      </main>
    </div>
  </div>
}
