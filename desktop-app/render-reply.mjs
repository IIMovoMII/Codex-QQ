// Local renderer. The caller supplies redacted JSON on stdin and a fresh temporary directory.
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { chromium } from 'playwright-core'
import MarkdownIt from 'markdown-it'
import { katex } from '@mdit/plugin-katex'
import hljs from 'highlight.js/lib/common'

const { title, body, label = "", theme = "light" } = JSON.parse(readFileSync(0, 'utf8'))
// Keep the accent stable across turns of the same conversation.
const hue = [...label.split('-')[0]].reduce((n, c) => (n * 31 + c.charCodeAt(0)) % 360, 0)
const md = new MarkdownIt({
  html: false, breaks: true,
  highlight(source, language) {
    if (language && hljs.getLanguage(language) && source.length < 16000)
      return hljs.highlight(source, { language, ignoreIllegals: true }).value
    return ''
  },
}).use(katex, { delimiters: 'all', mathFence: true, trust: false, maxExpand: 500, maxSize: 8, throwOnError: false })
md.disable(['image', 'link', 'autolink'])
const read = path => readFileSync(new URL('./node_modules/' + path, import.meta.url))
const math = read('katex/dist/katex.min.css').toString().replace(/url\((fonts\/[\w-]+\.woff2)\)/g,
  (_, file) => 'url(data:font/woff2;base64,' + read('katex/dist/' + file).toString('base64') + ')')
const html = md.render(body)
const browser = await chromium.launch({ channel: 'msedge', headless: true, args: ['--disable-background-networking'] })
try {
  const page = await browser.newPage({ viewport: { width: 680, height: 2100 },
    deviceScaleFactor: 1.5, javaScriptEnabled: false, offline: true, serviceWorkers: 'block' })
  await page.route('**/*', route => route.abort())
  await page.setContent(`<!doctype html><meta charset="utf-8">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none';style-src 'unsafe-inline';font-src data:">
    <style>${math}
    ${read('highlight.js/styles/github-dark.min.css')}
    *{box-sizing:border-box}
    body{margin:0;color:#1d2e42;background:white;font:20px/1.7 "Segoe UI","Microsoft YaHei",sans-serif}
    section{border-top:7px solid hsl(${hue} 64% 30%);padding:28px 36px 24px;width:680px}
    header,footer{display:flex;align-items:center;justify-content:space-between;color:#08756e;font-size:16px;font-weight:600}
    header{letter-spacing:1px;font-variant-numeric:tabular-nums}
    #label{font:700 22px Consolas,monospace;letter-spacing:1px;color:#fff;background:hsl(${hue} 64% 30%);padding:5px 12px;border-radius:6px}
    #count{font-size:21px}
    #title{font-size:25px;line-height:1.45;font-weight:700;margin:12px 0 20px;overflow-wrap:anywhere}
    footer{border-top:1px solid #d7e4e5;padding-top:14px;margin-top:24px;color:#54717e}
    #frame{overflow:hidden}
    article{width:608px;height:1520px;columns:608px;column-gap:40px;column-fill:auto;overflow-wrap:anywhere;orphans:2;widows:2}
    article>:first-child{margin-top:0}
    h1,h2,h3,h4,h5,h6{font-size:24px;line-height:1.45;color:#095d5a;break-after:avoid;margin:24px 0 10px}
    p:has(>strong:only-child){break-after:avoid}
    h1{font-size:28px}p,ol,ul{margin:10px 0 16px}ol,ul{padding-left:30px}li::marker{color:#078577}
    blockquote{margin:16px 0;border-left:4px solid #22978c;background:#eff9f7;padding:4px 18px}
    table{font-size:18px;border-collapse:collapse;width:100%;table-layout:fixed}
    th,td{text-align:left;padding:10px;border:1px solid #d3e3e5}th{background:#e1f3ef;color:#115850}
    tr:nth-child(even){background:#f6fafb}tr,.katex-display,pre{break-inside:avoid}
    code{font:0.93em/1.55 Consolas,"Microsoft YaHei",monospace}
    :not(pre)>code{color:#085f5b;background:#e6f4f2;border-radius:4px;padding:2px 4px}
    pre{padding:18px 20px;white-space:pre-wrap;overflow-wrap:anywhere;border-radius:12px;background:#0d1829;color:#e5edf7;tab-size:4;box-decoration-break:clone}
    hr{border:0;border-top:1px solid #d3e3e5}
    ${theme === 'dark' ? `
    body{background:#151d29;color:#e1e9f4}h1,h2,h3,h4,h5,h6,header{color:#82e3d6}
    blockquote,th,:not(pre)>code{background:#183638;color:#b0f4ea}
    tr:nth-child(even){background:#1c2939}th,td,hr,footer{border-color:#3d5066}
    footer{color:#aec1d5}li::marker{color:#62d1bf}` : ''}
    </style><section><header><span id="label">${md.utils.escapeHtml(label || "CODEX / QQ")}</span><span id="count"></span></header>
    <div id="title">${md.utils.escapeHtml(title)}</div><div id="frame"><article>${html}</article></div>
    <footer>Codex 任务回复<span id="number"></span></footer></section>`)
  const heights = await page.evaluate(async () => {
    const article = document.querySelector('article')
    await document.fonts.ready
    for (const formula of document.querySelectorAll('.katex-display')) {
      if (formula.scrollWidth > 608) formula.style.fontSize = (600 / formula.scrollWidth) + 'em'
    }
    // Balance the last sheet without increasing the number of uploads.
    const width = article.scrollWidth
    if (width > 610) {
      let lo = 760, hi = 1520
      while (hi - lo > 8) {
        const mid = Math.floor((lo + hi) / 2)
        article.style.height = mid + 'px'
        if (article.scrollWidth > width) lo = mid
        else hi = mid
      }
      article.style.height = hi + 'px'
    }
    const { x, y } = article.getBoundingClientRect()
    const heights = []
    for (const rect of [...article.children].flatMap(el => [...el.getClientRects()])) {
      if (!rect.width || !rect.height) continue
      const index = Math.floor((rect.left - x + 2) / 648)
      if (index < 0 || index >= 8 || rect.right - x - index * 648 > 610 || rect.bottom - y > 1525)
        throw Error("Cannot fit reply safely")
      heights[index] = Math.max(heights[index] || 0, Math.ceil(rect.bottom - y))
    }
    if (article.scrollWidth > heights.length * 648 - 38) throw Error('Horizontal overflow')
    return heights
  })
  if (!heights.length || heights.includes(null)) throw Error('Empty page')
  for (const [index, height] of heights.entries()) {
    await page.evaluate(({ index, height, count }) => {
      document.querySelector('#frame').style.height = (height + 6) + 'px'
      document.querySelector('article').style.transform = 'translateX(-' + (index * 648) + 'px)'
      document.querySelector('#count').textContent = (index + 1) + ' / ' + count
      document.querySelector('#number').textContent = index + 1 === count ? '全文结束' : '下页继续 →'
    }, { index, height, count: heights.length })
    await page.locator('section').screenshot({ path: join(process.argv[2], index + '.png'), timeout: 5000 })
  }
  console.log(heights.length)
} finally {
  await browser.close()
}
