import type { E2eeBackupDto } from '../../lib/apiClient'
import { base64ToBytes, bytesToBase64 } from './cryptoStore'
import type { EncryptedAttachmentKeyMeta } from './types'

export function asBuf(bytes: Uint8Array): Uint8Array<ArrayBuffer> {
  const buf = new ArrayBuffer(bytes.byteLength)
  const out = new Uint8Array(buf)
  out.set(bytes)
  return out
}

function getSubtle(): SubtleCrypto {
  const s = globalThis.crypto?.subtle
  if (!s) {
    throw new Error('WebCrypto SubtleCrypto is required for E2EE operations.')
  }
  return s
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = new Uint8Array(await getSubtle().digest('SHA-256', asBuf(bytes)))
  return Array.from(digest, (b) => b.toString(16).padStart(2, '0')).join('')
}

/**
 * Deterministic 60-digit safety number calculation matching backend `crypto_utils.py`.
 */
export async function computeAccountFingerprintHex(deviceFingerprints: string[]): Promise<string> {
  const sorted = [...deviceFingerprints].map((f) => f.trim().toLowerCase()).filter(Boolean).sort()
  const material = `pmp-account-fp-v1:${sorted.join('|')}`
  return sha256Hex(new TextEncoder().encode(material))
}

export async function computeDeviceFingerprintHex(
  signingPublicKeyB64: string,
  identityPublicKeyB64: string,
): Promise<string> {
  const prefix = new TextEncoder().encode('pmp-device-fp-v1:')
  const sig = base64ToBytes(signingPublicKeyB64)
  const id = base64ToBytes(identityPublicKeyB64)
  const payload = new Uint8Array(prefix.length + sig.length + 1 + id.length)
  payload.set(prefix, 0)
  payload.set(sig, prefix.length)
  payload[prefix.length + sig.length] = 58
  payload.set(id, prefix.length + sig.length + 1)
  return sha256Hex(payload)
}

/**
 * Canonical v2 cross-language safety number specification (`pmp-safety-v2`),
 * matching backend `compute_safety_number_60_from_fingerprints` byte-for-byte.
 */
export async function computeSafetyNumber60FromFingerprints(
  firstAccountFingerprint: string,
  secondAccountFingerprint: string,
): Promise<{ safetyNumber60: string; qrPayload: string }> {
  const a = firstAccountFingerprint.trim().toLowerCase()
  const b = secondAccountFingerprint.trim().toLowerCase()
  if (!a || !b) {
    return { safetyNumber60: '', qrPayload: '' }
  }
  const [fp0, fp1] = [a, b].sort((x, y) => (x < y ? -1 : x > y ? 1 : 0)) as [string, string]
  const encoder = new TextEncoder()
  const seed = encoder.encode(`pmp-safety-v2|${fp0}|${fp1}`)

  let acc: Uint8Array<ArrayBuffer> = asBuf(seed)
  for (let i = 0; i < 1024; i += 1) {
    const next = new Uint8Array(acc.length + seed.length)
    next.set(acc, 0)
    next.set(seed, acc.length)
    acc = asBuf(new Uint8Array(await getSubtle().digest('SHA-512', next)))
  }

  let digits = ''
  for (let i = 0; i < 12; i += 1) {
    const off = i * 5
    const b0 = BigInt(acc[off] ?? 0)
    const b1 = BigInt(acc[off + 1] ?? 0)
    const b2 = BigInt(acc[off + 2] ?? 0)
    const b3 = BigInt(acc[off + 3] ?? 0)
    const b4 = BigInt(acc[off + 4] ?? 0)
    const full = b0 * 0x100000000n + b1 * 0x1000000n + b2 * 0x10000n + b3 * 0x100n + b4
    digits += String(full % 100000n).padStart(5, '0')
  }
  const qrHash = (await sha256Hex(encoder.encode(`pmp-qr-v2|${fp0}|${fp1}`))).slice(0, 32)
  return {
    safetyNumber60: digits,
    qrPayload: `pmp-verify:v2:${qrHash}`,
  }
}

export async function computeDeterministicSafetyNumber60(params: {
  uidA?: string
  accountFingerprintA: string
  uidB?: string
  accountFingerprintB: string
}): Promise<{ safetyNumber60: string; qrPayload: string }> {
  return computeSafetyNumber60FromFingerprints(
    params.accountFingerprintA,
    params.accountFingerprintB,
  )
}

async function stripImageExifAndBuildThumb(
  file: Blob,
  mimeType: string,
  allowUnstrippedAnimatedGif = false,
): Promise<{
  cleanBlob: Blob
  cleanMime: string
  thumbBlob: Blob | null
  exifStripped: boolean
}> {
  const normalizedMime = mimeType.trim().toLowerCase()
  if (!normalizedMime.startsWith('image/')) {
    return { cleanBlob: file, cleanMime: mimeType, thumbBlob: null, exifStripped: true }
  }
  if (normalizedMime === 'image/svg+xml') {
    throw new Error('Active SVG images cannot be uploaded as encrypted raster images.')
  }
  if (normalizedMime === 'image/gif') {
    if (!allowUnstrippedAnimatedGif) {
      throw new Error(
        'Animated GIF files cannot be canvas-reencoded to strip EXIF metadata cleanly without losing animation frames.',
      )
    }
    return { cleanBlob: file, cleanMime: mimeType, thumbBlob: null, exifStripped: false }
  }

  if (typeof document === 'undefined' || typeof URL === 'undefined') {
    throw new Error('Browser canvas image sanitizer is required to strip EXIF metadata before E2EE upload.')
  }

  const imgUrl = URL.createObjectURL(file)
  try {
    const img = await new Promise<HTMLImageElement>((resolve, reject) => {
      const el = new Image()
      const timer = globalThis.setTimeout(() => {
        el.onload = null
        el.onerror = null
        reject(new Error('Image decode timed out during EXIF removal.'))
      }, 8000)
      el.onload = () => {
        globalThis.clearTimeout(timer)
        resolve(el)
      }
      el.onerror = () => {
        globalThis.clearTimeout(timer)
        reject(new Error('Image decode failed during EXIF removal.'))
      }
      el.src = imgUrl
    })
    const w = Math.max(1, img.naturalWidth || img.width)
    const h = Math.max(1, img.naturalHeight || img.height)

    const canvas = document.createElement('canvas')
    canvas.width = w
    canvas.height = h
    const ctx = canvas.getContext('2d')
    if (!ctx) {
      throw new Error('Unable to acquire 2D canvas context to strip EXIF metadata.')
    }
    ctx.drawImage(img, 0, 0, w, h)
    const outMime =
      normalizedMime === 'image/png'
        ? 'image/png'
        : normalizedMime === 'image/webp'
          ? 'image/webp'
          : 'image/jpeg'
    const cleanBlob = await new Promise<Blob | null>((resolve) =>
      canvas.toBlob(resolve, outMime, 0.92),
    )
    if (!cleanBlob || cleanBlob.size === 0) {
      throw new Error('Failed to re-encode image without EXIF metadata.')
    }

    const scale = Math.min(1, 320 / Math.max(w, h))
    const tw = Math.max(1, Math.round(w * scale))
    const th = Math.max(1, Math.round(h * scale))
    const tCanvas = document.createElement('canvas')
    tCanvas.width = tw
    tCanvas.height = th
    const tCtx = tCanvas.getContext('2d')
    let thumbBlob: Blob | null = null
    if (tCtx) {
      tCtx.drawImage(img, 0, 0, tw, th)
      thumbBlob = await new Promise<Blob | null>((resolve) =>
        tCanvas.toBlob(resolve, 'image/webp', 0.8),
      )
    }

    return {
      cleanBlob,
      cleanMime: outMime,
      thumbBlob,
      exifStripped: true,
    }
  } finally {
    URL.revokeObjectURL(imgUrl)
  }
}

export async function encryptAttachmentClientSide(params: {
  file: Blob
  filename: string
  mimeType: string
  allowUnstrippedAnimatedGif?: boolean
}): Promise<{
  encryptedFileBlob: Blob
  encryptedThumbBlob: Blob | null
  ciphertextSha256: string
  cekB64: string
  blobIvB64: string
  thumbIvB64: string | null
  plaintextMimeType: string
  plaintextSizeBytes: number
  exifStripped: boolean
}> {
  const { cleanBlob, cleanMime, thumbBlob, exifStripped } = await stripImageExifAndBuildThumb(
    params.file,
    params.mimeType,
    Boolean(params.allowUnstrippedAnimatedGif),
  )
  const rawBytes = new Uint8Array(await cleanBlob.arrayBuffer())
  const cekBytes = globalThis.crypto.getRandomValues(new Uint8Array(32))
  const blobIv = globalThis.crypto.getRandomValues(new Uint8Array(12))
  const aesKey = await getSubtle().importKey('raw', asBuf(cekBytes), 'AES-GCM', false, ['encrypt'])
  const encryptedBytes = new Uint8Array(
    await getSubtle().encrypt({ name: 'AES-GCM', iv: asBuf(blobIv) }, aesKey, asBuf(rawBytes)),
  )
  const ciphertextSha256 = await sha256Hex(encryptedBytes)

  let encryptedThumbBlob: Blob | null = null
  let thumbIvB64: string | null = null
  if (thumbBlob) {
    const thumbRaw = new Uint8Array(await thumbBlob.arrayBuffer())
    const thumbIv = globalThis.crypto.getRandomValues(new Uint8Array(12))
    const encThumb = new Uint8Array(
      await getSubtle().encrypt({ name: 'AES-GCM', iv: asBuf(thumbIv) }, aesKey, asBuf(thumbRaw)),
    )
    encryptedThumbBlob = new Blob([asBuf(encThumb)], { type: 'application/octet-stream' })
    thumbIvB64 = bytesToBase64(thumbIv)
  }

  return {
    encryptedFileBlob: new Blob([asBuf(encryptedBytes)], { type: 'application/octet-stream' }),
    encryptedThumbBlob,
    ciphertextSha256,
    cekB64: bytesToBase64(cekBytes),
    blobIvB64: bytesToBase64(blobIv),
    thumbIvB64,
    plaintextMimeType: cleanMime,
    plaintextSizeBytes: cleanBlob.size,
    exifStripped,
  }
}

export async function decryptAttachmentClientSide(params: {
  ciphertextBytes: Uint8Array
  cekB64: string
  ivB64: string
  expectedSha256?: string
}): Promise<Uint8Array<ArrayBuffer>> {
  if (params.expectedSha256) {
    const actualSha = await sha256Hex(params.ciphertextBytes)
    if (actualSha !== params.expectedSha256.toLowerCase()) {
      throw new Error('Encrypted attachment integrity digest verification failed.')
    }
  }
  const aesKey = await getSubtle().importKey(
    'raw',
    asBuf(base64ToBytes(params.cekB64)),
    'AES-GCM',
    false,
    ['decrypt'],
  )
  const plainBuf = await getSubtle().decrypt(
    { name: 'AES-GCM', iv: asBuf(base64ToBytes(params.ivB64)) },
    aesKey,
    asBuf(params.ciphertextBytes),
  )
  return asBuf(new Uint8Array(plainBuf))
}

export async function encryptZeroKnowledgeKeyBackup(params: {
  passphrase: string
  backupPayload: Record<string, unknown>
  iterations?: number
}): Promise<{
  kdf_salt_b64: string
  kdf_iterations: number
  nonce_b64: string
  ciphertext_b64: string
  backup_version: number
}> {
  const iterations = Math.max(600_000, params.iterations ?? 600_000)
  const salt = globalThis.crypto.getRandomValues(new Uint8Array(16))
  const nonce = globalThis.crypto.getRandomValues(new Uint8Array(12))
  const passKey = await getSubtle().importKey(
    'raw',
    asBuf(new TextEncoder().encode(params.passphrase)),
    'PBKDF2',
    false,
    ['deriveKey'],
  )
  const aesKey = await getSubtle().deriveKey(
    { name: 'PBKDF2', salt: asBuf(salt), iterations, hash: 'SHA-256' },
    passKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['encrypt'],
  )
  const plainBytes = new TextEncoder().encode(JSON.stringify(params.backupPayload))
  const ct = new Uint8Array(
    await getSubtle().encrypt({ name: 'AES-GCM', iv: asBuf(nonce) }, aesKey, asBuf(plainBytes)),
  )
  return {
    kdf_salt_b64: bytesToBase64(salt),
    kdf_iterations: iterations,
    nonce_b64: bytesToBase64(nonce),
    ciphertext_b64: bytesToBase64(ct),
    backup_version: 1,
  }
}

export async function decryptZeroKnowledgeKeyBackup<T = Record<string, unknown>>(params: {
  passphrase: string
  backup: E2eeBackupDto
}): Promise<T> {
  if (!Number.isFinite(params.backup.kdf_iterations) || params.backup.kdf_iterations < 600_000) {
    throw new Error('Encrypted backup PBKDF2 iteration count is below safe 600,000 minimum.')
  }
  const passKey = await getSubtle().importKey(
    'raw',
    asBuf(new TextEncoder().encode(params.passphrase)),
    'PBKDF2',
    false,
    ['deriveKey'],
  )
  const aesKey = await getSubtle().deriveKey(
    {
      name: 'PBKDF2',
      salt: asBuf(base64ToBytes(params.backup.kdf_salt_b64)),
      iterations: params.backup.kdf_iterations,
      hash: 'SHA-256',
    },
    passKey,
    { name: 'AES-GCM', length: 256 },
    false,
    ['decrypt'],
  )
  const plainBuf = await getSubtle().decrypt(
    { name: 'AES-GCM', iv: asBuf(base64ToBytes(params.backup.nonce_b64)) },
    aesKey,
    asBuf(base64ToBytes(params.backup.ciphertext_b64)),
  )
  return JSON.parse(new TextDecoder().decode(new Uint8Array(plainBuf))) as T
}

export function buildAttachmentMetaMap(
  attachments?: EncryptedAttachmentKeyMeta[],
): Record<string, EncryptedAttachmentKeyMeta> | undefined {
  if (!attachments || attachments.length === 0) return undefined
  const out: Record<string, EncryptedAttachmentKeyMeta> = {}
  for (const a of attachments) {
    out[a.id] = a
  }
  return out
}
