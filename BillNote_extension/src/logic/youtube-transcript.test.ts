import { describe, expect, it } from 'vitest'
import { detectPlatform } from './platform'
import {
  extractPlayerResponseFromHtml,
  parseJson3Transcript,
  parseXmlTranscript,
  parseYouTubeTranscript,
  pickYouTubeCaptionTrack,
  youtubeVideoId,
} from './youtube-transcript'

describe('YouTube browser transcript & metadata', () => {
  it('accepts watch, shorts, live, mobile, and short-link hosts and rejects lookalike hosts', () => {
    expect(youtubeVideoId('https://www.youtube.com/watch?list=x&v=jNQXAC9IVRw')).toBe('jNQXAC9IVRw')
    expect(youtubeVideoId('https://m.youtube.com/watch?v=jNQXAC9IVRw')).toBe('jNQXAC9IVRw')
    expect(youtubeVideoId('https://www.youtube.com/shorts/jNQXAC9IVRw')).toBe('jNQXAC9IVRw')
    expect(youtubeVideoId('https://www.youtube.com/live/jNQXAC9IVRw?feature=share')).toBe('jNQXAC9IVRw')
    expect(youtubeVideoId('https://youtu.be/jNQXAC9IVRw')).toBe('jNQXAC9IVRw')
    expect(youtubeVideoId('https://www.youtube.com.example.net/watch?v=jNQXAC9IVRw')).toBeNull()
    expect(youtubeVideoId('http://www.youtube.com/watch?v=jNQXAC9IVRw')).toBeNull()

    expect(detectPlatform('https://www.youtube.com/shorts/jNQXAC9IVRw')).toBe('youtube')
    expect(detectPlatform('https://www.youtube.com/live/jNQXAC9IVRw')).toBe('youtube')
  })

  it('extracts ytInitialPlayerResponse with nested braces and escaped quotes', () => {
    const html = `
      <html><head></head><body>
      <script>
        var ytInitialPlayerResponse = {"videoDetails":{"videoId":"jNQXAC9IVRw","title":"Test \\"quoted\\" {braces}","lengthSeconds":"125","author":"Tester","keywords":["ai","notes"]},"storyboards":{"playerStoryboardSpecRenderer":{"spec":"https://i.ytimg.com/sb/jNQXAC9IVRw/storyboard3_L$L/$N.jpg?sqp=abc|160#90#20#5#5#5000#M$M#sig"}}};
        var other = 1;
      </script>
      </body></html>
    `
    const parsed = extractPlayerResponseFromHtml(html)
    expect(parsed?.videoDetails?.videoId).toBe('jNQXAC9IVRw')
    expect(parsed?.videoDetails?.title).toBe('Test "quoted" {braces}')
    expect(parsed?.videoDetails?.author).toBe('Tester')
    expect(parsed?.videoDetails?.keywords).toEqual(['ai', 'notes'])
    expect(parsed?.storyboards?.playerStoryboardSpecRenderer?.spec).toContain('https://i.ytimg.com/sb/jNQXAC9IVRw/')
  })

  it('picks caption tracks with manual zh > auto zh > manual en > auto en priority', () => {
    const tracks = [
      { languageCode: 'en', kind: 'asr', baseUrl: 'https://www.youtube.com/api/timedtext?lang=en&kind=asr' },
      { languageCode: 'zh-Hans', kind: 'asr', baseUrl: 'https://www.youtube.com/api/timedtext?lang=zh&kind=asr' },
      { languageCode: 'en', baseUrl: 'https://www.youtube.com/api/timedtext?lang=en' },
    ]
    expect(pickYouTubeCaptionTrack(tracks)?.languageCode).toBe('zh-Hans')

    const manualZh = [
      ...tracks,
      { languageCode: 'zh-CN', baseUrl: 'https://www.youtube.com/api/timedtext?lang=zh-CN' },
    ]
    expect(pickYouTubeCaptionTrack(manualZh)?.languageCode).toBe('zh-CN')
    expect(pickYouTubeCaptionTrack(manualZh)?.kind).toBeUndefined()
  })

  it('parses json3 and xml timedtext transcripts cleanly', () => {
    const json3 = JSON.stringify({
      events: [
        { tStartMs: 1000, dDurationMs: 2500, segs: [{ utf8: 'Hello ' }, { utf8: '&amp; welcome' }] },
        { tStartMs: 4000, segs: [{ utf8: 'Second   line' }] },
      ],
    })
    expect(parseJson3Transcript(json3, 10)).toEqual([
      { start: 1, end: 3.5, text: 'Hello & welcome' },
      { start: 4, end: 10, text: 'Second line' },
    ])

    const xml = `
      <transcript>
        <text start="0.5" dur="2.0">First &quot;cue&quot;</text>
        <text start="3.0" dur="1.5">Second &#39;cue&#39;</text>
      </transcript>
    `
    expect(parseXmlTranscript(xml, 10)).toEqual([
      { start: 0.5, end: 2.5, text: 'First "cue"' },
      { start: 3, end: 4.5, text: 'Second \'cue\'' },
    ])
  })

  it('handles current and legacy DOM transcript panels without hidden or duplicated cues', () => {
    const panel = document.createElement('section')
    panel.innerHTML = `
      <div hidden><ytd-transcript-segment-renderer>
        <span class="segment-timestamp">0:00</span><span class="segment-text">Old video</span>
      </ytd-transcript-segment-renderer></div>
      <transcript-segment-view-model>
        <span class="ytwTranscriptSegmentViewModelTimestamp">1:02:03</span><span role="text">Later</span>
      </transcript-segment-view-model>
      <ytd-transcript-segment-renderer>
        <span class="segment-timestamp">1:02:01</span><span class="segment-text">First   cue</span>
      </ytd-transcript-segment-renderer>
      <ytd-transcript-segment-renderer>
        <span class="segment-timestamp">1:02:01</span><span class="segment-text">First cue</span>
      </ytd-transcript-segment-renderer>`
    expect(parseYouTubeTranscript(panel, 3730)).toEqual([
      { start: 3721, end: 3723, text: 'First cue' },
      { start: 3723, end: 3730, text: 'Later' },
    ])
  })
})
