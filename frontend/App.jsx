import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import './view-layout.css'
import Landing from './Landing'
import Queue from './Queue'
import Studio from './Studio'
import Dlp from './Dlp'
import Policy from './Policy'
import { initialDocuments, initialEntities } from './fixtures'

const screens = {
  queue: ['Hàng đợi', 'Mở Dashboard Hàng đợi tài liệu'],
  studio: ['Studio', 'Mở Studio kiểm duyệt PII (CORE-02)'],
  dlp: ['Cổng DLP', 'Mở Cổng kiểm định an toàn DLP'],
  policy: ['Chính sách & nhật ký', 'Mở Chính sách & Nhật ký RBAC'],
}

function subscribe(callback) {
  window.addEventListener('hashchange', callback)
  return () => window.removeEventListener('hashchange', callback)
}

function Header({ view, documents, pending, white, toggleTheme }) {
  const dialog = useRef(null)
  const [query, setQuery] = useState('')
  function open() {
    setQuery('')
    if (!dialog.current.open) dialog.current.showModal()
  }
  useEffect(() => {
    function shortcut(event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        open()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  return (
    <>
      <header className="topbar">
        <a
          href="#lp"
          className="brand-lockup lp-app-home"
          aria-label="PII Shield, về trang giới thiệu"
        >
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span className="brand-title">PII Shield</span>
        </a>
        <nav className="main-nav" aria-label="Điều hướng chính">
          {Object.entries(screens).map(([id, [title]]) => (
            <button
              key={id}
              data-nav={id}
              type="button"
              onClick={() => {
                location.hash = id
              }}
              className={view === id ? 'nav-item--active' : ''}
              aria-current={view === id ? 'page' : undefined}
            >
              {title}{' '}
              {id === 'queue' && (
                <span id="navCountQueue" className="nav-count">
                  {documents}
                </span>
              )}
              {id === 'studio' && (
                <span id="navCountPending" className="nav-count">
                  {pending}
                </span>
              )}
            </button>
          ))}
        </nav>
        <div className="topbar__right">
          <button
            type="button"
            id="openCmdBtn"
            className="cmd-trigger"
            aria-label="Mở bảng lệnh nhanh"
            onClick={open}
          >
            <span className="hide-mobile">Lệnh nhanh</span>
            <kbd className="kbd-hint">Ctrl K</kbd>
          </button>
          <button
            type="button"
            id="themeToggleBtn"
            className="btn btn--ghost btn--sm theme-control"
            onClick={toggleTheme}
          >
            {white ? 'Nền giấy' : 'Nền trắng'}
          </button>
        </div>
      </header>
      <dialog ref={dialog} id="cmdDialog" className="app-dialog" aria-label="Bảng lệnh nhanh">
        <div className="command-search">
          <input
            id="cmdInput"
            className="input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Nhập tên màn hình cần mở..."
            aria-label="Tìm kiếm lệnh"
          />
          <button
            type="button"
            id="closeCmdBtn"
            className="btn btn--secondary btn--sm"
            onClick={() => dialog.current.close()}
          >
            Đóng
          </button>
        </div>
        <div id="cmdList">
          {Object.entries(screens)
            .filter(([, [, label]]) => label.toLowerCase().includes(query.toLowerCase()))
            .map(([id, [, label]]) => (
              <button
                key={id}
                className="nav-item"
                type="button"
                onClick={() => {
                  dialog.current.close()
                  location.hash = id
                }}
              >
                {label}
              </button>
            ))}
        </div>
      </dialog>
    </>
  )
}

export default function App() {
  const view = useSyncExternalStore(subscribe, () => location.hash.slice(1))
  const [documents, setDocuments] = useState(initialDocuments)
  const [entities, setEntities] = useState(initialEntities)
  const [selected, setSelected] = useState(initialEntities[0].id)
  const [stamp, setStamp] = useState('label')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('ALL')
  const [ttl, setTtl] = useState(30)
  const [switches, setSwitches] = useState([true, true])
  const [white, setWhite] = useState(false)
  const [revision, setRevision] = useState({ id: 'rev_20261117_2030', entities: initialEntities })
  const [pass, setPass] = useState(true)
  const [message, setMessage] = useState(null)
  useEffect(() => {
    if (view === 'quy-trinh') document.getElementById(view)?.scrollIntoView()
    else window.scrollTo(0, 0)
  }, [view])
  useEffect(() => {
    document.documentElement.dataset.theme = white ? 'white' : 'paper'
  }, [white])
  useEffect(() => {
    if (!message) return
    const timer = setTimeout(() => setMessage(null), 3600)
    return () => clearTimeout(timer)
  }, [message])
  function notify(text) {
    setMessage({ text })
  }
  function lock() {
    const id = 'rev_' + Date.now()
    setRevision({ id, entities })
    location.hash = 'dlp'
    notify('Đã khóa bản ghi ' + id + ' và chuyển sang Cổng DLP.')
  }
  if (!Object.hasOwn(screens, view)) return <Landing />
  return (
    <div className="app-shell">
      <div className="app-workspace">
        <Header
          {...{ view, white }}
          toggleTheme={() => setWhite(!white)}
          documents={documents.length}
          pending={entities.filter((item) => item.status === 'pending').length}
        />
        <main id="main-content">
          {view === 'queue' && (
            <Queue
              {...{ documents, setDocuments, search, setSearch, filter, setFilter, ttl, notify }}
              accepted={entities.filter((item) => item.status === 'accepted').length}
            />
          )}
          {view === 'studio' && (
            <Studio
              {...{ entities, setEntities, selected, setSelected, stamp, setStamp, lock, notify }}
            />
          )}
          {view === 'dlp' && <Dlp {...{ revision, pass, setPass, notify }} />}
          {view === 'policy' && <Policy {...{ ttl, setTtl, switches, setSwitches, notify }} />}
        </main>
        <div id="toastRegion" className="toast-region" role="status" aria-live="polite">
          {message && <div className="toast-card">{message.text}</div>}
        </div>
      </div>
    </div>
  )
}
