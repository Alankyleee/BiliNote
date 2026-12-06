import type { NoteSubmission, Platform, Settings, YouTubeBrowserSource } from './types'
import { fetchBilibiliSubtitle } from './bilibili-subtitle'
import { fetchYouTubeBrowserSourceStandalone, youtubeVideoId } from './youtube-transcript'

export async function noteSubmission(url: string, platform: Platform, settings: Settings, tabId?: number): Promise<NoteSubmission> {
  let youtube: YouTubeBrowserSource | undefined
  if (platform === 'youtube') {
    const videoId = youtubeVideoId(url)
    if (!videoId)
      throw new Error('请提供有效的 YouTube 视频链接（watch / shorts / live / youtu.be）')

    let tabError: Error | null = null
    if (tabId !== undefined) {
      try {
        youtube = await browser.tabs.sendMessage(tabId, { type: 'bilinote-youtube-transcript', videoId }) as YouTubeBrowserSource
      }
      catch (error) {
        tabError = error as Error
      }
    }

    // 右键首页链接或当前标签页尚未注入 content script 时，直接用扩展内当前登录态拉取
    if (!youtube || youtube.video_id !== videoId || !youtube.prefetched_transcript?.segments.length) {
      const standalone = await fetchYouTubeBrowserSourceStandalone(videoId)
      if (standalone && standalone.prefetched_transcript.segments.length) {
        youtube = standalone
      }
      else if (tabError) {
        const message = tabError.message || ''
        if (message.includes('Receiving end does not exist'))
          throw new Error('请刷新当前 YouTube 标签页，让 BiliNote 扩展加载后重试')
        throw tabError
      }
    }

    if (!youtube || youtube.video_id !== videoId || !youtube.prefetched_transcript?.segments.length)
      throw new Error('没有读取到目标视频的字幕或文字稿。请打开该 YouTube 视频播放页（如未自动读取可手动展开文字稿）后重试。')
  }

  const formats = [...(settings.formats || [])]
  const visual = Boolean(settings.video_understanding)
  const prefetched = platform === 'bilibili' ? await fetchBilibiliSubtitle(url) : undefined
  return {
    video_url: youtube ? `https://www.youtube.com/watch?v=${youtube.video_id}` : url,
    platform,
    quality: settings.quality,
    provider_id: settings.providerId,
    model_name: settings.modelName,
    format: formats,
    screenshot: formats.includes('screenshot'),
    link: formats.includes('link'),
    style: settings.style || undefined,
    extras: settings.extras || undefined,
    video_understanding: visual,
    video_interval: visual ? settings.video_interval : undefined,
    grid_size: visual ? settings.grid_size : undefined,
    prefetched_transcript: prefetched ?? undefined,
    ...youtube,
  }
}
