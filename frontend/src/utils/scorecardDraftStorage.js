// The old IndexedDB schema is read only for the opt-in migration. All new saves go to the server.
export function loadLegacyScorecardDraft(eventId) {
  return new Promise(resolve => {
    if (!globalThis.indexedDB) return resolve(null)
    const request = globalThis.indexedDB.open('scorecard-drafts')
    request.onupgradeneeded = () => request.transaction.abort() // Don't create a database in a new browser.
    request.onerror = request.onblocked = () => resolve(null)
    request.onsuccess = () => {
      const db = request.result
      if (!db.objectStoreNames.contains('workbooks') || !db.objectStoreNames.contains('configurations')) {
        db.close()
        resolve(null)
        return
      }
      try {
        const transaction = db.transaction(['workbooks', 'configurations'], 'readonly')
        const workbook = transaction.objectStore('workbooks').get(eventId)
        const configuration = transaction.objectStore('configurations').get(eventId)
        transaction.oncomplete = () => {
          db.close()
          resolve(workbook.result ? { workbook: workbook.result, configuration: configuration.result } : null)
        }
        transaction.onabort = () => { db.close(); resolve(null) }
      } catch { db.close(); resolve(null) }
    }
  }).catch(() => null)
}

export function encodeScorecardWorkbook(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const data = String(reader.result).split(',', 2)[1]
      if (data) resolve({ filename: file.name, data })
      else reject(new Error('Excel 文件为空。'))
    }
    reader.onerror = reader.onabort = () => reject(new Error('无法读取 Excel 文件，请重新选择。'))
    reader.readAsDataURL(file)
  })
}
