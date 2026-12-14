/**
 * Encrypted local E2EE key & MLS state storage backed by IndexedDB + non-extractable AES-256-GCM.
 * Private keys and decrypted plaintexts NEVER touch localStorage, sessionStorage, or the backend.
 */

const DB_NAME = 'pmp-e2ee-store-v1'
const DB_VERSION = 2
const STORE_META = 'meta'
const STORE_MLS = 'mls_sessions'
const STORE_KP = 'key_packages'
const STORE_PINS = 'peer_pins'
const STORE_DECRYPTED = 'decrypted_msgs'
const WRAPPING_KEY_ID = 'device-wrapping-key'
const IDENTITY_RECORD_PREFIX = 'identity:'

interface SealedBlobRecord {
  v: 1
  ivB64: string
  ctB64: string
}

export interface StoredDeviceRecord {
  authUserId: string
  deviceId: string
  deviceLabel: string
  ciphersuite: 'MLS_128_DHKEMP256_AES128GCM_SHA256_P256'
  keyVersion: number
  signingPublicKeyB64: string
  signingPrivateKeyB64: string
  identityPublicKeyB64: string
  identityPrivateKeyB64: string
}

export interface StoredMlsSessionRecord {
  targetKey: string
  epoch: number
  stateB64: string
  updatedAt: string
}

export interface StoredPeerPin {
  peerKey: string
  fingerprintSha256: string
  safetyNumber60: string
  verifiedAt: string | null
  pinnedDeviceIds?: string[]
}

// Per-target in-process async lock queue, composed with navigator.locks for cross-tab safety
const localQueues = new Map<string, Promise<unknown>>()

export async function withE2eeLock<T>(lockName: string, task: () => Promise<T>): Promise<T> {
  const runQueued = async (): Promise<T> => {
    const prev = localQueues.get(lockName) ?? Promise.resolve()
    let release!: () => void
    const current = new Promise<void>((res) => {
      release = res
    })
    localQueues.set(lockName, current)
    try {
      await prev.catch(() => undefined)
      return await task()
    } finally {
      release()
      if (localQueues.get(lockName) === current) {
        localQueues.delete(lockName)
      }
    }
  }

  if (typeof navigator !== 'undefined' && navigator.locks?.request) {
    return navigator.locks.request(`pmp-e2ee:${lockName}`, () => runQueued())
  }
  return runQueued()
}

export function bytesToBase64(bytes: Uint8Array): string {
  let binary = ''
  const chunk = 0x8000
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk))
  }
  return btoa(binary)
}

export function base64ToBytes(b64: string): Uint8Array {
  const bin = atob(b64.trim())
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i += 1) {
    out[i] = bin.charCodeAt(i)
  }
  return out
}

// Memory-only fallback used exclusively in headless JS environments lacking indexedDB (never persisted)
const memoryMeta = new Map<string, unknown>()
const memoryMls = new Map<string, SealedBlobRecord & { epoch: number; updatedAt: string }>()
const memoryKps = new Map<string, SealedBlobRecord & { deviceId: string }>()
const memoryPins = new Map<string, StoredPeerPin>()
const memoryDecrypted = new Map<string, SealedBlobRecord>()
let memoryWrapKey: CryptoKey | null = null

function hasIndexedDb(): boolean {
  return typeof indexedDB !== 'undefined'
}

function getSubtle(): SubtleCrypto {
  const s = globalThis.crypto?.subtle
  if (!s) {
    throw new Error('WebCrypto SubtleCrypto is unavailable in this environment.')
  }
  return s
}

function openDb(): Promise<IDBDatabase> {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION)
    req.onupgradeneeded = () => {
      const db = req.result
      if (!db.objectStoreNames.contains(STORE_META)) db.createObjectStore(STORE_META)
      if (!db.objectStoreNames.contains(STORE_MLS)) db.createObjectStore(STORE_MLS)
      if (!db.objectStoreNames.contains(STORE_KP)) db.createObjectStore(STORE_KP)
      if (!db.objectStoreNames.contains(STORE_PINS)) db.createObjectStore(STORE_PINS)
      if (!db.objectStoreNames.contains(STORE_DECRYPTED)) db.createObjectStore(STORE_DECRYPTED)
    }
    req.onsuccess = () => resolve(req.result)
    req.onerror = () => reject(req.error ?? new Error('Failed to open E2EE IndexedDB store.'))
  })
}

async function idbGet<T>(storeName: string, key: string): Promise<T | undefined> {
  const db = await openDb()
  try {
    return await new Promise<T | undefined>((resolve, reject) => {
      const tx = db.transaction(storeName, 'readonly')
      const req = tx.objectStore(storeName).get(key)
      req.onsuccess = () => resolve(req.result as T | undefined)
      req.onerror = () => reject(req.error)
    })
  } finally {
    db.close()
  }
}

async function idbPut(storeName: string, key: string, value: unknown): Promise<void> {
  const db = await openDb()
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(storeName, 'readwrite')
      tx.objectStore(storeName).put(value, key)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

async function idbDelete(storeName: string, key: string): Promise<void> {
  const db = await openDb()
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(storeName, 'readwrite')
      tx.objectStore(storeName).delete(key)
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

async function idbClearAll(): Promise<void> {
  const db = await openDb()
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(
        [STORE_META, STORE_MLS, STORE_KP, STORE_PINS, STORE_DECRYPTED],
        'readwrite',
      )
      tx.objectStore(STORE_META).clear()
      tx.objectStore(STORE_MLS).clear()
      tx.objectStore(STORE_KP).clear()
      tx.objectStore(STORE_PINS).clear()
      tx.objectStore(STORE_DECRYPTED).clear()
      tx.oncomplete = () => resolve()
      tx.onerror = () => reject(tx.error)
    })
  } finally {
    db.close()
  }
}

async function getOrCreateWrappingKey(): Promise<CryptoKey> {
  if (!hasIndexedDb()) {
    if (!memoryWrapKey) {
      memoryWrapKey = await getSubtle().generateKey(
        { name: 'AES-GCM', length: 256 },
        false, // Non-extractable!
        ['encrypt', 'decrypt'],
      )
    }
    return memoryWrapKey
  }

  return withE2eeLock('wrap-key-init', async () => {
    const existing = await idbGet<CryptoKey>(STORE_META, WRAPPING_KEY_ID)
    if (existing) {
      return existing
    }
    const generated = await getSubtle().generateKey(
      { name: 'AES-GCM', length: 256 },
      false, // Non-extractable WebCrypto CryptoKey stored via IndexedDB structured clone
      ['encrypt', 'decrypt'],
    )
    await idbPut(STORE_META, WRAPPING_KEY_ID, generated)
    return generated
  })
}

function copyArrayBuffer(bytes: Uint8Array): Uint8Array<ArrayBuffer> {
  const buf = new ArrayBuffer(bytes.byteLength)
  const view = new Uint8Array(buf)
  view.set(bytes)
  return view
}

async function sealJson<T>(obj: T): Promise<SealedBlobRecord> {
  const wrapKey = await getOrCreateWrappingKey()
  const iv = copyArrayBuffer(globalThis.crypto.getRandomValues(new Uint8Array(12)))
  const encoded = copyArrayBuffer(new TextEncoder().encode(JSON.stringify(obj)))
  const ciphertext = new Uint8Array(
    await getSubtle().encrypt({ name: 'AES-GCM', iv }, wrapKey, encoded),
  )
  return { v: 1, ivB64: bytesToBase64(iv), ctB64: bytesToBase64(ciphertext) }
}

async function openJson<T>(sealed: SealedBlobRecord): Promise<T> {
  const wrapKey = await getOrCreateWrappingKey()
  const iv = copyArrayBuffer(base64ToBytes(sealed.ivB64))
  const ct = copyArrayBuffer(base64ToBytes(sealed.ctB64))
  const plainBuf = await getSubtle().decrypt({ name: 'AES-GCM', iv }, wrapKey, ct)
  return JSON.parse(new TextDecoder().decode(new Uint8Array(plainBuf))) as T
}

export async function saveDeviceRecord(record: StoredDeviceRecord): Promise<void> {
  const key = `${IDENTITY_RECORD_PREFIX}${record.authUserId}`
  const sealed = await sealJson(record)
  if (!hasIndexedDb()) {
    memoryMeta.set(key, sealed)
    return
  }
  await idbPut(STORE_META, key, sealed)
}

export async function loadDeviceRecord(authUserId: string): Promise<StoredDeviceRecord | null> {
  const key = `${IDENTITY_RECORD_PREFIX}${authUserId}`
  const raw = hasIndexedDb()
    ? await idbGet<SealedBlobRecord>(STORE_META, key)
    : (memoryMeta.get(key) as SealedBlobRecord | undefined)
  if (!raw) return null
  try {
    return await openJson<StoredDeviceRecord>(raw)
  } catch {
    return null
  }
}

export async function saveMlsSessionRecord(record: StoredMlsSessionRecord): Promise<void> {
  const sealed = await sealJson({ stateB64: record.stateB64 })
  const payload = { ...sealed, epoch: record.epoch, updatedAt: record.updatedAt }
  if (!hasIndexedDb()) {
    memoryMls.set(record.targetKey, payload)
    return
  }
  await idbPut(STORE_MLS, record.targetKey, payload)
}

export async function loadMlsSessionRecord(targetKey: string): Promise<StoredMlsSessionRecord | null> {
  const raw = hasIndexedDb()
    ? await idbGet<SealedBlobRecord & { epoch: number; updatedAt: string }>(STORE_MLS, targetKey)
    : memoryMls.get(targetKey)
  if (!raw) return null
  try {
    const opened = await openJson<{ stateB64: string }>(raw)
    return {
      targetKey,
      epoch: raw.epoch,
      stateB64: opened.stateB64,
      updatedAt: raw.updatedAt,
    }
  } catch {
    return null
  }
}

export async function deleteMlsSessionRecord(targetKey: string): Promise<void> {
  if (!hasIndexedDb()) {
    memoryMls.delete(targetKey)
    return
  }
  await idbDelete(STORE_MLS, targetKey)
}

export async function savePrivateKeyPackage(
  packageHashHex: string,
  deviceId: string,
  publicPackageB64: string,
  privatePackageB64: string,
): Promise<void> {
  const sealed = await sealJson({ publicPackageB64, privatePackageB64 })
  const record = { ...sealed, deviceId }
  if (!hasIndexedDb()) {
    memoryKps.set(packageHashHex, record)
    return
  }
  await idbPut(STORE_KP, packageHashHex, record)
}

export async function takePrivateKeyPackage(
  packageHashHex: string,
): Promise<{ publicPackageB64: string; privatePackageB64: string } | null> {
  const raw = hasIndexedDb()
    ? await idbGet<SealedBlobRecord & { deviceId: string }>(STORE_KP, packageHashHex)
    : memoryKps.get(packageHashHex)
  if (!raw) return null
  if (!hasIndexedDb()) {
    memoryKps.delete(packageHashHex)
  } else {
    await idbDelete(STORE_KP, packageHashHex)
  }
  try {
    return await openJson<{ publicPackageB64: string; privatePackageB64: string }>(raw)
  } catch {
    return null
  }
}

export async function takeAnyPrivateKeyPackageForDevice(
  deviceId: string,
): Promise<Array<{ packageHashHex: string; publicPackageB64: string; privatePackageB64: string }>> {
  const matches: Array<{
    packageHashHex: string
    publicPackageB64: string
    privatePackageB64: string
  }> = []
  if (!hasIndexedDb()) {
    for (const [hash, val] of memoryKps.entries()) {
      if (val.deviceId === deviceId) {
        try {
          const opened = await openJson<{ publicPackageB64: string; privatePackageB64: string }>(
            val,
          )
          matches.push({ packageHashHex: hash, ...opened })
        } catch {
          // Ignore unreadable stale entry
        }
      }
    }
    return matches
  }
  const db = await openDb()
  try {
    const entries = await new Promise<Array<[string, SealedBlobRecord & { deviceId: string }]>>(
      (resolve, reject) => {
        const tx = db.transaction(STORE_KP, 'readonly')
        const store = tx.objectStore(STORE_KP)
        const out: Array<[string, SealedBlobRecord & { deviceId: string }]> = []
        const cursorReq = store.openCursor()
        cursorReq.onsuccess = () => {
          const cur = cursorReq.result
          if (!cur) {
            resolve(out)
            return
          }
          const v = cur.value as SealedBlobRecord & { deviceId: string }
          if (v?.deviceId === deviceId) {
            out.push([String(cur.key), v])
          }
          cur.continue()
        }
        cursorReq.onerror = () => reject(cursorReq.error)
      },
    )
    for (const [hash, val] of entries) {
      try {
        const opened = await openJson<{ publicPackageB64: string; privatePackageB64: string }>(val)
        matches.push({ packageHashHex: hash, ...opened })
      } catch {
        // Ignore stale wrapped entry
      }
    }
    return matches
  } finally {
    db.close()
  }
}

export async function savePeerPin(pin: StoredPeerPin): Promise<void> {
  if (!hasIndexedDb()) {
    memoryPins.set(pin.peerKey, pin)
    return
  }
  await idbPut(STORE_PINS, pin.peerKey, pin)
}

export async function loadPeerPin(peerKey: string): Promise<StoredPeerPin | null> {
  const val = hasIndexedDb()
    ? await idbGet<StoredPeerPin>(STORE_PINS, peerKey)
    : memoryPins.get(peerKey)
  return val ?? null
}

export async function saveDecryptedMessageCache(
  cacheKey: string,
  payload: unknown,
): Promise<void> {
  const sealed = await sealJson(payload)
  if (!hasIndexedDb()) {
    memoryDecrypted.set(cacheKey, sealed)
    return
  }
  await idbPut(STORE_DECRYPTED, cacheKey, sealed)
}

export async function loadDecryptedMessageCache<T>(cacheKey: string): Promise<T | null> {
  const raw = hasIndexedDb()
    ? await idbGet<SealedBlobRecord>(STORE_DECRYPTED, cacheKey)
    : memoryDecrypted.get(cacheKey)
  if (!raw) return null
  try {
    return await openJson<T>(raw)
  } catch {
    return null
  }
}

export async function getActiveE2eeStoreOwner(): Promise<string | null> {
  if (!hasIndexedDb()) {
    const val = memoryMeta.get('active-owner-uid')
    return typeof val === 'string' ? val : null
  }
  const val = await idbGet<string>(STORE_META, 'active-owner-uid')
  return typeof val === 'string' ? val : null
}

export async function setActiveE2eeStoreOwner(authUserId: string | null): Promise<void> {
  if (!hasIndexedDb()) {
    if (authUserId) memoryMeta.set('active-owner-uid', authUserId)
    else memoryMeta.delete('active-owner-uid')
    return
  }
  if (authUserId) await idbPut(STORE_META, 'active-owner-uid', authUserId)
  else await idbDelete(STORE_META, 'active-owner-uid')
}

export async function listAllMlsSessionRecords(): Promise<StoredMlsSessionRecord[]> {
  const out: StoredMlsSessionRecord[] = []
  if (!hasIndexedDb()) {
    for (const [targetKey, raw] of memoryMls.entries()) {
      try {
        const opened = await openJson<{ stateB64: string }>(raw)
        out.push({
          targetKey,
          epoch: raw.epoch,
          stateB64: opened.stateB64,
          updatedAt: raw.updatedAt,
        })
      } catch {
        // Skip unreadable record
      }
    }
    return out
  }
  const db = await openDb()
  try {
    const entries = await new Promise<
      Array<[string, SealedBlobRecord & { epoch: number; updatedAt: string }]>
    >((resolve, reject) => {
      const tx = db.transaction(STORE_MLS, 'readonly')
      const store = tx.objectStore(STORE_MLS)
      const collected: Array<[string, SealedBlobRecord & { epoch: number; updatedAt: string }]> = []
      const req = store.openCursor()
      req.onsuccess = () => {
        const cur = req.result
        if (!cur) {
          resolve(collected)
          return
        }
        collected.push([
          String(cur.key),
          cur.value as SealedBlobRecord & { epoch: number; updatedAt: string },
        ])
        cur.continue()
      }
      req.onerror = () => reject(req.error)
    })
    for (const [targetKey, raw] of entries) {
      try {
        const opened = await openJson<{ stateB64: string }>(raw)
        out.push({
          targetKey,
          epoch: raw.epoch,
          stateB64: opened.stateB64,
          updatedAt: raw.updatedAt,
        })
      } catch {
        // Skip unreadable entry
      }
    }
    return out
  } finally {
    db.close()
  }
}

export async function listAllPeerPins(): Promise<StoredPeerPin[]> {
  if (!hasIndexedDb()) {
    return Array.from(memoryPins.values())
  }
  const db = await openDb()
  try {
    return await new Promise<StoredPeerPin[]>((resolve, reject) => {
      const tx = db.transaction(STORE_PINS, 'readonly')
      const store = tx.objectStore(STORE_PINS)
      const collected: StoredPeerPin[] = []
      const req = store.openCursor()
      req.onsuccess = () => {
        const cur = req.result
        if (!cur) {
          resolve(collected)
          return
        }
        collected.push(cur.value as StoredPeerPin)
        cur.continue()
      }
      req.onerror = () => reject(req.error)
    })
  } finally {
    db.close()
  }
}

export async function clearAllE2eeLocalData(): Promise<void> {
  memoryWrapKey = null
  memoryMeta.clear()
  memoryMls.clear()
  memoryKps.clear()
  memoryPins.clear()
  memoryDecrypted.clear()
  if (hasIndexedDb()) {
    await idbClearAll()
  }
}
