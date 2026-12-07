import { MutationCache, QueryCache, QueryClient, useInfiniteQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import type { Cursor, Page, TimelinePage } from './types'

type Params = Record<string, string | number | boolean | null | undefined>
let currentEmployee: string | null = null

export function setBrowserEmployee(id: string | null) {
  currentEmployee = id
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

export async function api<T>(path: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers)
  if (options.body) headers.set('Content-Type', 'application/json')
  if (path.startsWith('/staff/') && guidedWorkspace()) headers.set('X-ServicePilot-Workspace', 'guided')
  if (currentEmployee && path !== '/staff/me' && path !== '/staff/browser-session') {
    headers.set('X-ServicePilot-Employee', currentEmployee)
  }
  const response = await fetch('/api' + path, { credentials: 'same-origin', ...options, headers })
  if (!response.ok) {
    const payload: { detail?: unknown } = await response.json().catch(() => ({}))
    const detail = payload.detail
    const validation = Array.isArray(detail) ? detail.map(issue =>
      [issue.loc?.slice(1).join(' › '), issue.msg].filter(Boolean).join(' — '),
    ).join('. ') : null
    const fallback = response.status >= 500 ? 'ServicePilot is temporarily unavailable.' : 'The request could not be completed.'
    throw new ApiError(response.status, typeof detail === 'string' ? detail : validation || fallback)
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>
}

export function params(values: Params | Cursor): string {
  const query = new URLSearchParams()
  Object.entries(values).forEach(([key, value]) => {
    if (value !== null && value !== undefined && value !== '') query.set(key, String(value))
  })
  return query.size ? '?' + query.toString() : ''
}

export function guidedWorkspace() {
  return sessionStorage.getItem('servicepilot-guided-workspace')
}

export function change<T>(path: string, method: string, body?: unknown, headers?: HeadersInit) {
  return api<T>(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body) })
}

export const sessionKey = ['session'] as const

export function clearWorkspace(client: QueryClient) {
  setBrowserEmployee(null)
  client.removeQueries({ predicate: (query) => query.queryKey[0] !== 'session' })
  client.setQueryData(sessionKey, null)
}

export function createClient() {
  const onError = (error: Error) => {
    if (error instanceof ApiError && error.status === 401 && client.getQueryData(sessionKey)) clearWorkspace(client)
  }
  const client: QueryClient = new QueryClient({
    queryCache: new QueryCache({ onError }),
    mutationCache: new MutationCache({ onError }),
    defaultOptions: {
      queries: {
        staleTime: 900,
        retry: (count, error) => count < 2 && (!(error instanceof ApiError) || error.status >= 500),
        refetchIntervalInBackground: false,
      },
    },
  })
  return client
}

export function usePages<T>(path: string, values: Params = {}, interval?: number, enabled = true) {
  return useInfiniteQuery({
    queryKey: [path, values],
    queryFn: ({ pageParam, signal }) => api<Page<T>>(path + params({ ...values, offset: pageParam }), { signal }),
    initialPageParam: 0,
    getNextPageParam: (page) => page.next_offset,
    refetchInterval: interval,
    enabled,
  })
}

export function useStaffPages<T>(path: string, values: Params = {}, interval?: number) {
  return useInfiniteQuery({
    queryKey: [path, values],
    queryFn: ({ pageParam, signal }) => api<T[]>(path + params({ ...values, limit: 50, offset: pageParam }), { signal }),
    initialPageParam: 0,
    getNextPageParam: (page, _pages, lastOffset) => page.length === 50 ? lastOffset + 50 : undefined,
    refetchInterval: interval,
  })
}

export function useHistory<T, P extends TimelinePage<T>>(path: string, interval: number) {
  return useInfiniteQuery({
    queryKey: [path],
    queryFn: ({ pageParam, signal }) => {
      const cursor = params(pageParam ?? {})
      return api<P>(path + (cursor && path.includes('?') ? '&' + cursor.slice(1) : cursor), { signal })
    },
    initialPageParam: null as Cursor | null,
    getNextPageParam: (page) => page.before,
    refetchInterval: interval,
    refetchIntervalInBackground: path.startsWith('/staff/demo/'),
  })
}

export function useWrite<T, Input>(fn: (input: Input) => Promise<T>, paths: string[]) {
  const client = useQueryClient()
  return useMutation({
    mutationFn: fn,
    onSettled: (_data, error) => {
      if (error && (!(error instanceof ApiError) || ![403, 404, 409].includes(error.status))) return
      return client.invalidateQueries({
        predicate: (query) => typeof query.queryKey[0] === 'string'
          && paths.some((path) => query.queryKey[0] === path || (query.queryKey[0] as string).startsWith(path + '/')),
      })
    },
  })
}

export function unique<T extends { id: string }>(items: T[]) {
  return [...new Map(items.map(item => [item.id, item])).values()]
}

export function chronological<T extends { id: string; at: string }>(items: T[]) {
  return unique(items).sort((a, b) => Date.parse(a.at) - Date.parse(b.at) || a.at.localeCompare(b.at) || a.id.localeCompare(b.id))
}

export const HUB = '/staff/hub'
export const DEMO = '/staff/demo/customers'
export const STAFF = '/staff'
