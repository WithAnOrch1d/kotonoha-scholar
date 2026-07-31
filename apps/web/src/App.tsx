import { useQuery, useQueryClient } from '@tanstack/react-query'
import {
  BookOpenText,
  CheckSquare2,
  FileClock,
  FileDiff,
  FolderOpen,
  Library,
  Menu,
  MessageSquareText,
  RefreshCw,
  Search,
  Settings,
  X,
} from 'lucide-react'
import { useState } from 'react'

import { fetchHealth } from './api/health'

const navigation = [
  { label: '工作台', icon: BookOpenText },
  { label: '材料', icon: FolderOpen },
  { label: '修改任务', icon: CheckSquare2 },
  { label: '证据', icon: Library },
  { label: 'Diff 审核', icon: FileDiff },
  { label: '版本与导出', icon: FileClock },
]

function App() {
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const queryClient = useQueryClient()
  const health = useQuery({
    queryKey: ['health'],
    queryFn: ({ signal }) => fetchHealth(signal),
    retry: false,
    refetchInterval: 30_000,
  })

  const connectionLabel = health.isPending
    ? '正在连接'
    : health.isSuccess
      ? '本地服务正常'
      : '本地服务未连接'

  return (
    <div className="app-shell">
      <header className="topbar">
        <button
          className="icon-button menu-button"
          type="button"
          aria-label="打开导航"
          title="打开导航"
          onClick={() => setSidebarOpen(true)}
        >
          <Menu aria-hidden="true" />
        </button>
        <div className="wordmark" aria-label="Kotonoha Scholar">
          <span className="wordmark-mark" aria-hidden="true">言</span>
          <div>
            <strong>Kotonoha Scholar</strong>
            <span>研究工作台</span>
          </div>
        </div>
        <div className="topbar-actions">
          <label className="search-field">
            <Search aria-hidden="true" />
            <span className="sr-only">搜索</span>
            <input type="search" placeholder="搜索材料、任务或证据" disabled />
          </label>
          <button className="icon-button" type="button" aria-label="设置" title="设置" disabled>
            <Settings aria-hidden="true" />
          </button>
        </div>
      </header>

      {sidebarOpen && (
        <button
          className="sidebar-scrim"
          type="button"
          aria-label="关闭导航"
          onClick={() => setSidebarOpen(false)}
        />
      )}

      <aside className={`sidebar${sidebarOpen ? ' sidebar-open' : ''}`}>
        <div className="sidebar-mobile-heading">
          <span>导航</span>
          <button
            className="icon-button"
            type="button"
            aria-label="关闭导航"
            title="关闭导航"
            onClick={() => setSidebarOpen(false)}
          >
            <X aria-hidden="true" />
          </button>
        </div>
        <div className="project-switcher">
          <span>当前项目</span>
          <strong>尚未选择项目</strong>
        </div>
        <nav aria-label="主要导航">
          {navigation.map(({ label, icon: Icon }, index) => (
            <button
              className={index === 0 ? 'nav-item nav-item-active' : 'nav-item'}
              type="button"
              key={label}
              disabled={index !== 0}
            >
              <Icon aria-hidden="true" />
              <span>{label}</span>
            </button>
          ))}
        </nav>
        <div className="connection-block" aria-live="polite">
          <div>
            <span className={`status-dot status-${health.status}`} aria-hidden="true" />
            <span>{connectionLabel}</span>
          </div>
          <button
            className="icon-button compact"
            type="button"
            aria-label="重新检测服务"
            title="重新检测服务"
            disabled={health.isFetching}
            onClick={() => void queryClient.invalidateQueries({ queryKey: ['health'] })}
          >
            <RefreshCw className={health.isFetching ? 'spin' : ''} aria-hidden="true" />
          </button>
        </div>
      </aside>

      <main className="workspace">
        <section className="workspace-heading">
          <div>
            <p className="eyebrow">工作台</p>
            <h1>研究项目</h1>
          </div>
          <div className="runtime-badge" data-status={health.isSuccess ? 'ready' : 'waiting'}>
            <span className={`status-dot status-${health.status}`} aria-hidden="true" />
            {connectionLabel}
          </div>
        </section>

        <section className="empty-workspace" aria-labelledby="empty-title">
          <div className="empty-icon" aria-hidden="true">
            <BookOpenText />
          </div>
          <h2 id="empty-title">暂无研究项目</h2>
          <p>项目与论文材料将在下一阶段接入。</p>
        </section>

        <aside className="activity-panel" aria-label="最近活动">
          <div className="panel-heading">
            <div>
              <p className="eyebrow">状态</p>
              <h2>最近活动</h2>
            </div>
            <MessageSquareText aria-hidden="true" />
          </div>
          <div className="activity-empty">
            <span className="activity-line" />
            <p>尚无运行记录</p>
          </div>
          {health.data && (
            <dl className="service-details">
              <div>
                <dt>API 版本</dt>
                <dd>{health.data.version}</dd>
              </div>
              <div>
                <dt>环境</dt>
                <dd>{health.data.environment}</dd>
              </div>
            </dl>
          )}
        </aside>
      </main>
    </div>
  )
}

export default App
