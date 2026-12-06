import { createApp } from 'vue'
import App from './views/App.vue'
import { setupApp } from '~/logic/common-setup'
import { detectPlatform } from '~/logic/platform'
import { registerBackendTab } from '~/logic/backend-transport'
import { readYouTubeBrowserSource, youtubeVideoId } from '~/logic/youtube-transcript'

registerBackendTab()

browser.runtime.onMessage.addListener((input, sender) => {
  const message = input as { type?: string, videoId?: string } | null
  if (sender.id !== browser.runtime.id || message?.type !== 'bilinote-youtube-transcript')
    return undefined
  if (!message.videoId || youtubeVideoId(location.href) !== message.videoId)
    return Promise.reject(new Error('请切换到目标 YouTube 视频的播放页'))
  return readYouTubeBrowserSource(message.videoId)
})

function mountVideoAction() {
  if (!detectPlatform(window.location.href) || document.getElementById(__NAME__))
    return

  const container = document.createElement('div')
  container.id = __NAME__
  const root = document.createElement('div')
  const styleEl = document.createElement('link')
  const shadowDOM = container.attachShadow?.({ mode: __DEV__ ? 'open' : 'closed' }) || container
  styleEl.setAttribute('rel', 'stylesheet')
  styleEl.setAttribute('href', browser.runtime.getURL('dist/contentScripts/style.css'))
  shadowDOM.appendChild(styleEl)
  shadowDOM.appendChild(root)
  document.body.appendChild(container)
  const app = createApp(App)
  setupApp(app)
  app.mount(root)
}

mountVideoAction()
if (['www.youtube.com', 'youtube.com', 'm.youtube.com'].includes(location.hostname)) {
  window.addEventListener('yt-navigate-finish', mountVideoAction)
  window.addEventListener('popstate', mountVideoAction)
}
