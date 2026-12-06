interface BackendMessage {
  type: 'bilinote-backend-request'
  url: string
  method: 'GET' | 'POST'
  body?: string
}

interface BackendResponse {
  status: number
  contentType: string
  text: string
}

function apiUrl(value: string): URL {
  const url = new URL(value)
  if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password || !url.pathname.startsWith('/api/'))
    throw new Error('BiliNote 后端地址无效')
  return url
}

export async function readBackendResponse(message: BackendMessage): Promise<BackendResponse> {
  const url = apiUrl(message.url)
  const response = await fetch(url, {
    method: message.method,
    headers: message.body === undefined ? undefined : { 'Content-Type': 'application/json' },
    body: message.body,
    credentials: 'same-origin',
    redirect: 'error',
  })
  return { status: response.status, contentType: response.headers.get('content-type') || '', text: await response.text() }
}

export function registerBackendTab() {
  browser.runtime.onMessage.addListener((input, sender) => {
    const message = input as BackendMessage | null
    if (sender.id !== browser.runtime.id || message?.type !== 'bilinote-backend-request')
      return undefined
    if (apiUrl(message.url).origin !== location.origin || !['GET', 'POST'].includes(message.method))
      return Promise.reject(new Error('请求必须指向当前 BiliNote 站点'))
    return readBackendResponse(message)
  })
}

export async function backendJson<T>(
  base: string,
  path: string,
  body?: string,
  methodOverride?: 'GET' | 'POST',
): Promise<T> {
  const url = apiUrl(new URL(path, base).href)
  if (url.origin !== new URL(base).origin)
    throw new Error('请求必须指向配置的 BiliNote 站点')
  const message: BackendMessage = {
    type: 'bilinote-backend-request',
    url: url.href,
    method: methodOverride ?? (body === undefined ? 'GET' : 'POST'),
    body,
  }

  const appTab = (await browser.tabs.query({})).find(tab => tab.id !== undefined && tab.url?.startsWith(`${url.origin}/`))
  let response: BackendResponse | undefined
  if (appTab?.id !== undefined) {
    try {
      response = await browser.tabs.sendMessage(appTab.id, message) as BackendResponse | undefined
    }
    catch {
      // 已打开的 BiliNote 标签页可能尚未注入扩展或处于休眠态，先回退直连再报错
      response = undefined
    }
  }
  if (!response) {
    try {
      response = await readBackendResponse(message)
    }
    catch {
      throw new Error('无法连接 BiliNote。请在浏览器打开配置的 BiliNote 地址，登录后刷新该标签页。')
    }
  }
  if (response.status === 404 && path === '/api/generate_youtube_note')
    throw new Error('当前 BiliNote 后端未安装 YouTube 浏览器直连功能，请升级后端。')
  if (response.status === 401 || response.status === 403 || !response.contentType.includes('json'))
    throw new Error('请打开 BiliNote 页面完成登录，再重试。')
  if (response.status >= 400) {
    let detail: unknown
    try {
      detail = (JSON.parse(response.text) as { detail?: unknown }).detail
    }
    catch {
      detail = undefined
    }
    throw new Error(typeof detail === 'string' ? detail : `BiliNote HTTP ${response.status}`)
  }
  return JSON.parse(response.text) as T
}
