import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, test, vi } from 'vitest'

import App from './App'

function renderApp() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })

  return render(
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  vi.unstubAllGlobals()
})

test('renders the workspace and reports a healthy API', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue(
      new Response(
        JSON.stringify({
          status: 'ok',
          service: 'Kotonoha Scholar API',
          version: '0.1.0',
          environment: 'test',
          checked_at: '2026-07-31T00:00:00Z',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    ),
  )

  renderApp()

  expect(screen.getByRole('heading', { name: '研究项目' })).toBeInTheDocument()
  expect(screen.getByText('暂无研究项目')).toBeInTheDocument()
  expect(await screen.findAllByText('本地服务正常')).toHaveLength(2)
  expect(screen.getByText('0.1.0')).toBeInTheDocument()
})

test('can retry a failed API health check', async () => {
  const fetchMock = vi
    .fn()
    .mockRejectedValueOnce(new TypeError('network unavailable'))
    .mockResolvedValue(
      new Response(
        JSON.stringify({
          status: 'ok',
          service: 'Kotonoha Scholar API',
          version: '0.1.0',
          environment: 'test',
          checked_at: '2026-07-31T00:00:00Z',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      ),
    )
  vi.stubGlobal('fetch', fetchMock)
  const user = userEvent.setup()

  renderApp()

  expect(await screen.findAllByText('本地服务未连接')).toHaveLength(2)
  await user.click(screen.getByRole('button', { name: '重新检测服务' }))

  expect(await screen.findAllByText('本地服务正常')).toHaveLength(2)
  expect(fetchMock).toHaveBeenCalledTimes(2)
})
