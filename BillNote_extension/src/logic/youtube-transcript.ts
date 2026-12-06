import type { YouTubeBrowserSource } from './types'
import { normalizeVideoTitle } from './task-display'

const modernRow = 'transcript-segment-view-model'
const legacyRow = 'ytd-transcript-segment-renderer'
const transcriptButton = [
  'ytd-video-description-transcript-section-renderer button',
  'button[aria-label="Show transcript" i]',
  'button[aria-label="显示文字稿"]',
  'button[aria-label="顯示逐字稿"]',
  'button[aria-label="文字起こしを表示"]',
  'button[aria-label="스크립트 표시"]',
].join(', ')

export interface YouTubeCaptionTrack {
  baseUrl?: string
  languageCode?: string
  kind?: string
  name?: { simpleText?: string, runs?: Array<{ text?: string }> }
}

export interface YouTubePlayerResponse {
  videoDetails?: {
    videoId?: string
    title?: string
    lengthSeconds?: string
    author?: string
    shortDescription?: string
    keywords?: string[]
    thumbnail?: {
      thumbnails?: Array<{ url?: string, width?: number, height?: number }>
    }
  }
  captions?: {
    playerCaptionsTracklistRenderer?: {
      captionTracks?: YouTubeCaptionTrack[]
    }
  }
  storyboards?: {
    playerStoryboardSpecRenderer?: {
      spec?: string
    }
  }
}

export interface YouTubeWatchMetadata {
  videoId: string
  title?: string
  duration: number
  uploader?: string
  description?: string
  tags?: string[]
  coverUrl?: string
  storyboardSpec?: string
  captionTracks: YouTubeCaptionTrack[]
}

export interface TranscriptCue {
  start: number
  end: number
  text: string
}

export function youtubeVideoId(address: string): string | null {
  try {
    const url = new URL(address)
    if (url.protocol !== 'https:')
      return null
    let id: string | null = null
    if (url.hostname === 'youtu.be') {
      id = url.pathname.replace(/^\/+/, '').split('/')[0] || null
    }
    else if (['www.youtube.com', 'youtube.com', 'm.youtube.com'].includes(url.hostname)) {
      if (url.pathname === '/watch') {
        id = url.searchParams.get('v')
      }
      else {
        const match = url.pathname.match(/^\/(?:shorts|live)\/([A-Za-z0-9_-]{11})(?:\/|$)/)
        id = match ? match[1] : null
      }
    }
    return id && /^[A-Za-z0-9_-]{11}$/.test(id) ? id : null
  }
  catch {
    return null
  }
}

function extractBalancedJsonObject(source: string, openBraceIndex: number): string | null {
  if (openBraceIndex < 0 || source[openBraceIndex] !== '{')
    return null
  let depth = 0
  let inString = false
  let escaped = false
  for (let i = openBraceIndex; i < source.length; i++) {
    const ch = source[i]
    if (inString) {
      if (escaped) {
        escaped = false
      }
      else if (ch === '\\') {
        escaped = true
      }
      else if (ch === '"') {
        inString = false
      }
      continue
    }
    if (ch === '"') {
      inString = true
    }
    else if (ch === '{') {
      depth++
    }
    else if (ch === '}') {
      depth--
      if (depth === 0)
        return source.slice(openBraceIndex, i + 1)
    }
  }
  return null
}

export function extractPlayerResponseFromHtml(html: string): YouTubePlayerResponse | null {
  const markers = [
    /var\s+ytInitialPlayerResponse\s*=\s*/,
    /window\["ytInitialPlayerResponse"\]\s*=\s*/,
    /ytInitialPlayerResponse\s*=\s*/,
  ]
  for (const marker of markers) {
    const match = marker.exec(html)
    if (!match)
      continue
    const startIdx = html.indexOf('{', match.index + match[0].length)
    const raw = extractBalancedJsonObject(html, startIdx)
    if (!raw)
      continue
    try {
      return JSON.parse(raw) as YouTubePlayerResponse
    }
    catch {
      continue
    }
  }
  return null
}

export function pickYouTubeCaptionTrack(tracks: YouTubeCaptionTrack[]): YouTubeCaptionTrack | null {
  const valid = tracks.filter(t => typeof t.baseUrl === 'string' && t.baseUrl.startsWith('https://'))
  if (!valid.length)
    return null

  const isAuto = (t: YouTubeCaptionTrack) => t.kind === 'asr'
  const langOf = (t: YouTubeCaptionTrack) => (t.languageCode || '').toLowerCase()
  const isZh = (t: YouTubeCaptionTrack) => langOf(t).startsWith('zh')
  const isEn = (t: YouTubeCaptionTrack) => langOf(t).startsWith('en')

  return (
    valid.find(t => isZh(t) && !isAuto(t))
    || valid.find(t => isZh(t))
    || valid.find(t => isEn(t) && !isAuto(t))
    || valid.find(t => isEn(t))
    || valid.find(t => !isAuto(t))
    || valid[0]
  )
}

function decodeHtmlEntities(input: string): string {
  return input
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, '\'')
    .replace(/&#(\d+);/g, (_, num) => String.fromCodePoint(Number(num)))
    .replace(/&#x([0-9a-fA-F]+);/g, (_, hex) => String.fromCodePoint(Number.parseInt(hex, 16)))
}

function normalizeCueText(raw: string): string {
  return decodeHtmlEntities(raw).replace(/\s+/g, ' ').trim()
}

export function parseJson3Transcript(raw: string, duration = 0): TranscriptCue[] {
  let parsed: { events?: Array<{ tStartMs?: number, dDurationMs?: number, segs?: Array<{ utf8?: string }> }> }
  try {
    parsed = JSON.parse(raw)
  }
  catch {
    return []
  }
  const events = parsed?.events
  if (!Array.isArray(events))
    return []

  const dedup = new Map<string, { start: number, end: number, text: string }>()
  for (const event of events) {
    if (!Array.isArray(event.segs) || typeof event.tStartMs !== 'number' || !Number.isFinite(event.tStartMs))
      continue
    const text = normalizeCueText(event.segs.map(s => s.utf8 || '').join(''))
    if (!text)
      continue
    const start = Math.max(0, event.tStartMs / 1000)
    const durSec = typeof event.dDurationMs === 'number' && event.dDurationMs > 0 ? event.dDurationMs / 1000 : 0
    const end = durSec > 0 ? start + durSec : start
    dedup.set(`${start.toFixed(3)}:${text}`, { start, end, text })
  }

  const ordered = [...dedup.values()].sort((a, b) => a.start - b.start)
  return ordered.map((cue, index) => {
    const nextStart = ordered[index + 1]?.start
    let end = cue.end
    if (end <= cue.start)
      end = nextStart !== undefined && nextStart >= cue.start ? nextStart : Math.max(duration, cue.start + 1)
    return {
      start: Number(cue.start.toFixed(3)),
      end: Number(Math.max(end, cue.start).toFixed(3)),
      text: cue.text,
    }
  })
}

export function parseXmlTranscript(raw: string, duration = 0): TranscriptCue[] {
  const cues: Array<{ start: number, end: number, text: string }> = []
  const textTag = /<text\b([^>]*)>([\s\S]*?)<\/text>/gi
  let match: RegExpExecArray | null
  while ((match = textTag.exec(raw)) !== null) {
    const attrs = match[1]
    const body = normalizeCueText(match[2].replace(/<[^>]+>/g, ' '))
    if (!body)
      continue
    const startMatch = attrs.match(/\bstart="([^"]+)"/)
    if (!startMatch)
      continue
    const start = Number(startMatch[1])
    if (!Number.isFinite(start) || start < 0)
      continue
    const durMatch = attrs.match(/\bdur="([^"]+)"/)
    const dur = durMatch ? Number(durMatch[1]) : 0
    const end = Number.isFinite(dur) && dur > 0 ? start + dur : start
    cues.push({ start, end, text: body })
  }

  if (!cues.length) {
    // 兼容 srv3 <p t="..." d="...">
    const pTag = /<p\b([^>]*)>([\s\S]*?)<\/p>/gi
    while ((match = pTag.exec(raw)) !== null) {
      const attrs = match[1]
      const body = normalizeCueText(match[2].replace(/<[^>]+>/g, ' '))
      if (!body)
        continue
      const tMatch = attrs.match(/\bt="(\d+)"/)
      if (!tMatch)
        continue
      const start = Number(tMatch[1]) / 1000
      const dMatch = attrs.match(/\bd="(\d+)"/)
      const dur = dMatch ? Number(dMatch[1]) / 1000 : 0
      cues.push({ start, end: dur > 0 ? start + dur : start, text: body })
    }
  }

  const ordered = cues.sort((a, b) => a.start - b.start)
  return ordered.map((cue, index) => {
    const nextStart = ordered[index + 1]?.start
    const end = cue.end > cue.start
      ? cue.end
      : (nextStart !== undefined && nextStart >= cue.start ? nextStart : Math.max(duration, cue.start + 1))
    return {
      start: Number(cue.start.toFixed(3)),
      end: Number(Math.max(end, cue.start).toFixed(3)),
      text: cue.text,
    }
  })
}

export function parseYouTubeTranscript(root: ParentNode, duration = 0): TranscriptCue[] {
  const rows = root.querySelectorAll(`${modernRow}, ${legacyRow}`)
  const cues = new Map<string, { start: number, text: string }>()
  for (const row of Array.from(rows)) {
    if (row.closest('[hidden], [aria-hidden="true"], [visibility="ENGAGEMENT_PANEL_VISIBILITY_HIDDEN"]'))
      continue
    const timestamp = row.querySelector('.ytwTranscriptSegmentViewModelTimestamp, .segment-timestamp')?.textContent?.trim()
    const text = row.querySelector('span[role="text"], .segment-text')?.textContent?.replace(/\s+/g, ' ').trim()
    if (!timestamp || !/^\d+(?::[0-5]\d){1,2}$/.test(timestamp) || !text)
      continue
    const start = timestamp.split(':').reduce((n, part) => n * 60 + Number(part), 0)
    cues.set(`${start}:${text}`, { start, text })
  }
  const ordered = [...cues.values()].sort((a, b) => a.start - b.start)
  return ordered.map((cue, index) => ({
    ...cue,
    end: ordered[index + 1]?.start ?? Math.max(duration, cue.start + 1),
  }))
}

function pickBestCoverUrl(thumbnails?: Array<{ url?: string, width?: number, height?: number }>): string | undefined {
  if (!Array.isArray(thumbnails) || !thumbnails.length)
    return undefined
  const valid = thumbnails
    .filter(t => typeof t.url === 'string' && /^https:\/\/(i\.ytimg\.com|img\.youtube\.com)\//.test(t.url))
    .sort((a, b) => ((b.width || 0) * (b.height || 0)) - ((a.width || 0) * (a.height || 0)))
  return valid[0]?.url
}

export async function fetchYouTubeWatchMetadata(videoId: string): Promise<YouTubeWatchMetadata | null> {
  try {
    const res = await fetch(`https://www.youtube.com/watch?v=${videoId}`, {
      credentials: 'include',
    })
    if (!res.ok)
      return null
    const html = await res.text()
    const player = extractPlayerResponseFromHtml(html)
    if (!player)
      return null

    const details = player.videoDetails
    const rawDuration = Number(details?.lengthSeconds || 0)
    const storyboardSpec = player.storyboards?.playerStoryboardSpecRenderer?.spec
    const validSpec = typeof storyboardSpec === 'string' && storyboardSpec.startsWith('https://i.ytimg.com/sb/')
      ? storyboardSpec
      : undefined

    return {
      videoId,
      title: details?.title ? normalizeVideoTitle(details.title) : undefined,
      duration: Number.isFinite(rawDuration) && rawDuration > 0 ? rawDuration : 0,
      uploader: details?.author?.trim()?.slice(0, 200) || undefined,
      description: details?.shortDescription?.trim()?.slice(0, 5000) || undefined,
      tags: Array.isArray(details?.keywords)
        ? details.keywords.filter((k): k is string => typeof k === 'string' && !!k.trim()).slice(0, 50)
        : undefined,
      coverUrl: pickBestCoverUrl(details?.thumbnail?.thumbnails),
      storyboardSpec: validSpec,
      captionTracks: player.captions?.playerCaptionsTracklistRenderer?.captionTracks || [],
    }
  }
  catch {
    return null
  }
}

export async function fetchCaptionTrackTranscript(
  track: YouTubeCaptionTrack,
  duration = 0,
): Promise<{ language: string, segments: TranscriptCue[] } | null> {
  if (!track.baseUrl)
    return null

  const lang = track.languageCode || 'und'
  const json3Url = new URL(track.baseUrl)
  json3Url.searchParams.set('fmt', 'json3')

  try {
    const res = await fetch(json3Url.href, { credentials: 'include' })
    if (res.ok) {
      const text = await res.text()
      if (text.trim()) {
        const segments = text.trim().startsWith('{')
          ? parseJson3Transcript(text, duration)
          : parseXmlTranscript(text, duration)
        if (segments.length)
          return { language: lang, segments }
      }
    }
  }
  catch {
    // 尝试回退原始 XML URL
  }

  try {
    const res = await fetch(track.baseUrl, { credentials: 'include' })
    if (res.ok) {
      const text = await res.text()
      if (text.trim()) {
        const segments = parseXmlTranscript(text, duration)
        if (segments.length)
          return { language: lang, segments }
      }
    }
  }
  catch {
    return null
  }

  return null
}

function buildYouTubeSource(
  videoId: string,
  segments: TranscriptCue[],
  language: string,
  meta: YouTubeWatchMetadata | null,
  fallbackTitle?: string,
  fallbackDuration = 0,
): YouTubeBrowserSource {
  const duration = Math.max(
    meta?.duration || 0,
    fallbackDuration,
    segments[segments.length - 1]?.end || 0,
  )
  const title = (meta?.title || normalizeVideoTitle(fallbackTitle) || videoId).slice(0, 500)
  return {
    video_id: videoId,
    title,
    duration,
    uploader: meta?.uploader,
    description: meta?.description,
    tags: meta?.tags,
    cover_url: meta?.coverUrl,
    storyboard_spec: meta?.storyboardSpec,
    prefetched_transcript: {
      language: language || 'und',
      full_text: segments.map(cue => cue.text).join(' '),
      segments,
      source: 'youtube_browser',
    },
  }
}

/**
 * 独立模式（不依赖当前页 DOM）：直接用 Chrome 当前登录态抓 watch 页 + captionTracks。
 * 适用于在 YouTube 首页或任意页面右键视频链接触发总结，或作为后台回退。
 */
export async function fetchYouTubeBrowserSourceStandalone(videoId: string): Promise<YouTubeBrowserSource | null> {
  const meta = await fetchYouTubeWatchMetadata(videoId)
  if (!meta)
    return null

  const track = pickYouTubeCaptionTrack(meta.captionTracks)
  if (!track)
    return null

  const fetched = await fetchCaptionTrackTranscript(track, meta.duration)
  if (!fetched || !fetched.segments.length)
    return null

  return buildYouTubeSource(videoId, fetched.segments, fetched.language, meta)
}

function waitFor<T>(read: () => T | undefined, timeout: number): Promise<T | undefined> {
  return new Promise((resolve) => {
    const finish = (result?: T) => {
      clearTimeout(timer)
      observer.disconnect()
      resolve(result)
    }
    const check = () => {
      const result = read()
      if (result !== undefined)
        finish(result)
    }
    const observer = new MutationObserver(check)
    const timer = setTimeout(finish, timeout)
    observer.observe(document.body, { attributes: true, childList: true, subtree: true })
    check()
  })
}

export async function readYouTubeBrowserSource(expectedId: string): Promise<YouTubeBrowserSource> {
  if (youtubeVideoId(location.href) !== expectedId)
    throw new Error('请打开目标 YouTube 视频的播放页后再生成笔记')

  // 1. 并行拉取最新 watch 页元信息（标题/作者/简介/标签/Storyboard/字幕轨），避免 SPA 切视频后数据过期
  const metaPromise = fetchYouTubeWatchMetadata(expectedId)

  const currentPageRoot = () =>
    document.querySelector(`ytd-watch-flexy[video-id="${expectedId}"]`)
    || document.querySelector('ytd-shorts')
    || document.body

  const page = await waitFor(() => {
    const watch = document.querySelector(`ytd-watch-flexy[video-id="${expectedId}"]`)
    if (watch)
      return watch
    if (/^\/(?:shorts|live)\//.test(location.pathname))
      return currentPageRoot()
    return undefined
  }, 2500) || document.body

  if (youtubeVideoId(location.href) !== expectedId)
    throw new Error('视频已经切换，请在当前视频重新生成')

  const player = page.querySelector<HTMLVideoElement>('video')
  const domDuration = player && Number.isFinite(player.duration) ? player.duration : 0
  const heading = page.querySelector('ytd-watch-metadata h1, h1.ytd-watch-metadata')?.textContent
  const fallbackTitle = heading || document.title

  const meta = await metaPromise
  const effectiveDuration = Math.max(meta?.duration || 0, domDuration)

  const getDomSegments = () => {
    if (youtubeVideoId(location.href) !== expectedId)
      return []
    return parseYouTubeTranscript(page, effectiveDuration)
  }

  // 策略 A：若文字稿面板已打开，立即直接读取
  let segments = getDomSegments()
  let language = 'und'

  // 策略 B：优先直接通过当前浏览器登录态请求 YouTube captionTracks（快且不闪烁 UI）
  if (!segments.length && meta?.captionTracks.length) {
    const track = pickYouTubeCaptionTrack(meta.captionTracks)
    if (track) {
      const fetched = await fetchCaptionTrackTranscript(track, effectiveDuration)
      if (fetched?.segments.length) {
        segments = fetched.segments
        language = fetched.language
      }
    }
  }

  // 策略 C：若 timedtext 接口受 PO Token 限制返回空，自动展开页面文字稿面板读取 DOM
  if (!segments.length) {
    const visibleButton = () => Array.from(page.querySelectorAll<HTMLButtonElement>(transcriptButton))
      .find(button => !button.disabled && button.getClientRects().length > 0)
    let openTranscript = visibleButton()
    if (!openTranscript) {
      const expand = page.querySelector<HTMLElement>('ytd-text-inline-expander #expand')
      if (expand?.getClientRects().length)
        expand.click()
      openTranscript = await waitFor(visibleButton, 1800)
    }
    if (youtubeVideoId(location.href) !== expectedId)
      throw new Error('视频已经切换，请在当前视频重新生成')
    openTranscript?.click()
    segments = await waitFor(() => {
      const found = getDomSegments()
      return found.length ? found : undefined
    }, openTranscript ? 6500 : 1800) ?? []
  }

  if (!segments.length)
    throw new Error('未读取到 YouTube 字幕/文字稿（该视频可能没有字幕）。可尝试展开简介点「显示文字稿」后重试，或使用本地视频上传。')

  return buildYouTubeSource(expectedId, segments, language, meta, fallbackTitle, domDuration)
}
