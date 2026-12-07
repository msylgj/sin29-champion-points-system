export async function scorecardErrorMessage(reason, fallback = '未能生成记分纸，请重试。') {
  if (reason instanceof Blob) {
    try { reason = JSON.parse(await reason.text()) } catch { return fallback }
  }
  if (typeof reason?.detail === 'string') return reason.detail
  if (Array.isArray(reason?.detail)) return '记分纸数据未通过校验，请核对后再试。'
  return reason?.message || fallback
}

export function createScorecardUrl(blob, mimeType, label) {
  if (!(blob instanceof Blob) || !blob.size || blob.type !== mimeType) throw new Error('服务器没有返回有效的' + label + '，请重试。')
  return URL.createObjectURL(blob)
}

export function startDownload(url, filename) {
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  document.body.appendChild(link)
  try { link.click() } finally { link.remove() }
}

export function releaseDownloadUrl(url) {
  const revoke = URL.revokeObjectURL.bind(URL)
  // Give the browser time to start the download before releasing the URL.
  setTimeout(() => revoke(url), 1000)
}
