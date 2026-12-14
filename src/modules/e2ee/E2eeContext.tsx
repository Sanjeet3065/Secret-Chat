import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { useAuth, useToast } from '../../hooks/useAppContexts'
import { supabase } from '../../lib/supabase'
import {
  ApiClientError,
  backendApi,
  setActiveClientDeviceId,
  type BackendDeviceDto,
  type ConversationE2eeStatusDto,
  type DirectMessageDto,
  type E2eeDeviceBundleDto,
  type E2eeMlsCommitDto,
  type GroupE2eeStatusDto,
  type GroupMessageDto,
} from '../../lib/apiClient'
import type { ServerWsEvent } from '../chats/types'
import {
  base64ToBytes,
  bytesToBase64,
  clearAllE2eeLocalData,
  getActiveE2eeStoreOwner,
  listAllMlsSessionRecords,
  listAllPeerPins,
  loadDecryptedMessageCache,
  loadDeviceRecord,
  loadMlsSessionRecord,
  loadPeerPin,
  saveDecryptedMessageCache,
  saveDeviceRecord,
  saveMlsSessionRecord,
  savePeerPin,
  savePrivateKeyPackage,
  setActiveE2eeStoreOwner,
  takeAnyPrivateKeyPackageForDevice,
  takePrivateKeyPackage,
  withE2eeLock,
  type StoredDeviceRecord,
  type StoredPeerPin,
} from './cryptoStore'
import { E2eeContext, type E2eeContextValue } from './e2eeContextDef'
import {
  buildAttachmentMetaMap,
  computeAccountFingerprintHex,
  computeDeviceFingerprintHex,
  computeSafetyNumber60FromFingerprints,
  decryptZeroKnowledgeKeyBackup,
  encryptZeroKnowledgeKeyBackup,
  sha256Hex,
} from './webCryptoHelpers'
import {
  collectMlsRatchetLeafCredentials,
  collectMlsRatchetLeafDeviceIds,
  inspectMlsClientStateMetadata,
  openHpkeEnvelope,
  sealHpkeEnvelope,
  signDeviceEndorsement,
  signProvisionEnvelope,
  verifyDeviceEndorsement,
  verifyDevicePopSignature,
  verifyProvisionEnvelopeSignature,
} from './mlsEngine'
import { mlsWorkerClient } from './mlsWorkerClient'
import type {
  DecryptedMessageContent,
  E2eeAppPayloadV1,
  E2eeLocalDeviceIdentity,
} from './types'

const INITIAL_KP_BATCH = 25
const MIN_KP_THRESHOLD = 8

function isWebCryptoAvailable(): boolean {
  return typeof globalThis.crypto !== 'undefined' && typeof globalThis.crypto.subtle !== 'undefined'
}

export interface E2eeProviderProps {
  children: ReactNode
  api?: typeof backendApi
  authUserIdOverride?: string | null
}

export function E2eeProvider({
  children,
  api = backendApi,
  authUserIdOverride,
}: E2eeProviderProps) {
  const { status: authStatus } = useAuth()
  const { showToast } = useToast()

  const [supabaseUserId, setSupabaseUserId] = useState<string | null>(null)
  const sessionUserId =
    authStatus !== 'authenticated'
      ? null
      : authUserIdOverride !== undefined
        ? authUserIdOverride
        : supabaseUserId

  useEffect(() => {
    if (authUserIdOverride !== undefined || authStatus !== 'authenticated' || !supabase) {
      return
    }
    let active = true
    void supabase.auth.getSession().then(({ data }) => {
      if (active) setSupabaseUserId(data.session?.user?.id ?? null)
    })
    const {
      data: { subscription },
    } = supabase.auth.onAuthStateChange((_ev, nextSession) => {
      if (active) setSupabaseUserId(nextSession?.user?.id ?? null)
    })
    return () => {
      active = false
      subscription.unsubscribe()
    }
  }, [authStatus, authUserIdOverride])

  const isSupported = isWebCryptoAvailable()
  const [isReady, setIsReady] = useState(false)
  const [deviceIdentity, setDeviceIdentity] = useState<E2eeLocalDeviceIdentity | null>(null)
  const [deviceError, setDeviceError] = useState<string | null>(null)
  const [statusVersion, setStatusVersion] = useState(0)

  const deviceRecordRef = useRef<StoredDeviceRecord | null>(null)
  const identityRef = useRef<E2eeLocalDeviceIdentity | null>(null)
  const convStatusCacheRef = useRef<Map<string, ConversationE2eeStatusDto>>(new Map())
  const grpStatusCacheRef = useRef<Map<string, GroupE2eeStatusDto>>(new Map())
  const outboxCipherCacheRef = useRef<
    Map<string, { ciphertext_b64: string; mls_epoch: number; sender_device_id: string }>
  >(new Map())
  const rekeyTimersRef = useRef<Map<string, number>>(new Map())

  useEffect(() => {
    const timers = rekeyTimersRef.current
    const onExplicitSignOut = () => {
      for (const t of timers.values()) {
        globalThis.clearTimeout(t)
      }
      timers.clear()
      deviceRecordRef.current = null
      identityRef.current = null
      setDeviceIdentity(null)
      setActiveClientDeviceId(null)
      convStatusCacheRef.current.clear()
      grpStatusCacheRef.current.clear()
      outboxCipherCacheRef.current.clear()
      void clearAllE2eeLocalData().catch(() => undefined)
    }
    if (typeof globalThis.addEventListener === 'function') {
      globalThis.addEventListener('pmp:explicit-signout', onExplicitSignOut)
    }
    return () => {
      for (const t of timers.values()) {
        globalThis.clearTimeout(t)
      }
      timers.clear()
      if (typeof globalThis.removeEventListener === 'function') {
        globalThis.removeEventListener('pmp:explicit-signout', onExplicitSignOut)
      }
    }
  }, [])

  const updateIdentityState = useCallback(
    (
      rec: StoredDeviceRecord | null,
      trustState: E2eeLocalDeviceIdentity['trustState'],
      fpSha: string,
    ) => {
      deviceRecordRef.current = rec
      if (!rec) {
        identityRef.current = null
        setDeviceIdentity(null)
        setActiveClientDeviceId(null)
        return
      }
      const next: E2eeLocalDeviceIdentity = {
        authUserId: rec.authUserId,
        deviceId: rec.deviceId,
        deviceLabel: rec.deviceLabel,
        ciphersuite: rec.ciphersuite,
        keyVersion: rec.keyVersion,
        trustState,
        fingerprintSha256: fpSha,
        keys: {
          ciphersuite: rec.ciphersuite,
          signingPublicKeyB64: rec.signingPublicKeyB64,
          signingPrivateKeyB64: rec.signingPrivateKeyB64,
          identityPublicKeyB64: rec.identityPublicKeyB64,
          identityPrivateKeyB64: rec.identityPrivateKeyB64,
        },
      }
      identityRef.current = next
      setDeviceIdentity(next)
      setActiveClientDeviceId(rec.deviceId)
    },
    [],
  )

  const processPendingWelcomesLocked = useCallback(
    async (rec: StoredDeviceRecord) => {
      const { welcomes } = await api.listPendingE2eeWelcomes(rec.deviceId)
      if (!welcomes.length) return
      const candidates = await takeAnyPrivateKeyPackageForDevice(rec.deviceId)
      if (!candidates.length) return

      for (const w of welcomes) {
        const targetKey = `${w.target_type}:${w.target_id}`
        const activeDevices: E2eeDeviceBundleDto[] =
          w.target_type === 'direct_conversation'
            ? ((await api.getConversationE2eeStatus(w.target_id).catch(() => null))?.devices ?? [])
            : ((await api.getGroupE2eeStatus(w.target_id).catch(() => null))?.devices ?? [])
        if (!activeDevices.length) continue

        try {
          const joined = await mlsWorkerClient.joinMlsSessionFromWelcome({
            welcomeB64: w.welcome_b64,
            ratchetTreeB64: w.ratchet_tree_b64 || undefined,
            candidateKeyPackages: candidates,
            deviceBundles: activeDevices,
          })
          await saveMlsSessionRecord({
            targetKey,
            epoch: joined.epoch,
            stateB64: joined.stateB64,
            updatedAt: new Date().toISOString(),
          })
          await takePrivateKeyPackage(joined.matchedPackageHashHex)
          await api.ackE2eeWelcome(w.id, rec.deviceId)
          setStatusVersion((v) => v + 1)
        } catch {
          // Leave welcome unacknowledged if target state/keys are incomplete so retry can succeed
        }
      }
    },
    [api],
  )

  const replenishKeyPackagesIfLow = useCallback(
    async (rec: StoredDeviceRecord, availableCount: number) => {
      await withE2eeLock(`kp:${rec.deviceId}`, async () => {
        if (availableCount >= MIN_KP_THRESHOLD) return
        const needed = INITIAL_KP_BATCH - availableCount
        if (needed <= 0) return
        const batch = await mlsWorkerClient.generateKeyPackageBatch(rec, needed)
        for (const kp of batch) {
          await savePrivateKeyPackage(
            kp.packageHashHex,
            rec.deviceId,
            kp.publicPackageB64,
            kp.privatePackageB64,
          )
        }
        await api.uploadE2eeKeyPackages({
          device_id: rec.deviceId,
          key_packages: batch.map((k) => k.publicPackageB64),
        })
      })
    },
    [api],
  )

  const consumePendingProvisionLocked = useCallback(
    async (rec: StoredDeviceRecord, serverDevices: BackendDeviceDto[]) => {
      if (typeof api.consumeE2eeProvisionEnvelope !== 'function') return
      const resp = await api.consumeE2eeProvisionEnvelope(rec.deviceId)
      const prov = resp?.provision
      if (!prov) return

      const approver = serverDevices.find(
        (d) =>
          d.id === prov.approving_device_id &&
          !d.revoked_at &&
          d.e2ee_trust_state === 'active' &&
          Boolean(d.e2ee_signing_public_key_b64),
      )
      if (!approver?.e2ee_signing_public_key_b64 || !prov.signature_b64) {
        throw new Error(
          'Received an unauthenticated device provisioning envelope; verification aborted.',
        )
      }
      const sigOk = await verifyProvisionEnvelopeSignature({
        authUserId: rec.authUserId,
        approvingDeviceId: prov.approving_device_id,
        approvingSigningPublicKeyB64: approver.e2ee_signing_public_key_b64,
        targetDeviceId: rec.deviceId,
        ephemeralPublicKeyB64: prov.ephemeral_public_key_b64,
        ciphertextB64: prov.ciphertext_b64,
        nonceB64: prov.nonce_b64,
        signatureB64: prov.signature_b64,
      })
      if (!sigOk) {
        throw new Error('Device provisioning envelope signature verification failed.')
      }

      const plainBytes = await openHpkeEnvelope({
        selfIdentityPrivateKeyB64: rec.identityPrivateKeyB64,
        encB64: prov.ephemeral_public_key_b64,
        ctB64: prov.ciphertext_b64,
        aadString: `pmp-prov:${prov.approving_device_id}:${rec.deviceId}`,
      })
      const parsed = JSON.parse(new TextDecoder().decode(plainBytes)) as {
        v?: number
        pins?: StoredPeerPin[]
      }
      if (parsed.v !== 1 || !Array.isArray(parsed.pins)) {
        throw new Error('Malformed device provisioning payload.')
      }
      for (const pin of parsed.pins) {
        if (
          pin?.peerKey &&
          typeof pin.peerKey === 'string' &&
          typeof pin.fingerprintSha256 === 'string' &&
          /^[0-9a-f]{64}$/i.test(pin.fingerprintSha256)
        ) {
          const existing = await loadPeerPin(pin.peerKey)
          if (!existing || (!existing.verifiedAt && pin.verifiedAt)) {
            await savePeerPin(pin)
          }
        }
      }
    },
    [api],
  )

  const verifyAndPinTargetStatusLocked = useCallback(
    async (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      status: ConversationE2eeStatusDto | GroupE2eeStatusDto,
      selfDevicesForEndorsement?: Map<string, string>,
    ) => {
      // Client-side recomputation of device & account fingerprints and local STORE_PINS checks.
      const deviceFps = new Map<string, string>()
      for (const dev of status.devices) {
        const computedFp = await computeDeviceFingerprintHex(
          dev.signing_public_key_b64,
          dev.identity_public_key_b64,
        )
        if (
          dev.identity_fingerprint_sha256 &&
          dev.identity_fingerprint_sha256.toLowerCase() !== computedFp
        ) {
          throw new Error(
            'Server returned inconsistent public key fingerprint metadata; refusing session keys.',
          )
        }
        deviceFps.set(dev.device_id, computedFp)

        const isSelf =
          targetType === 'direct_conversation'
            ? dev.owner_role === 'self'
            : Boolean(dev.is_self_device)
        if (
          isSelf &&
          dev.endorsed_by_device_id &&
          dev.endorsement_signature_b64 &&
          sessionUserId &&
          selfDevicesForEndorsement?.has(dev.endorsed_by_device_id)
        ) {
          const validEndorsement = await verifyDeviceEndorsement({
            authUserId: sessionUserId,
            approvingDeviceId: dev.endorsed_by_device_id,
            approvingSigningPublicKeyB64:
              selfDevicesForEndorsement.get(dev.endorsed_by_device_id) ?? '',
            targetDeviceId: dev.device_id,
            targetSigningPublicKeyB64: dev.signing_public_key_b64,
            targetIdentityPublicKeyB64: dev.identity_public_key_b64,
            targetKeyVersion: dev.key_version,
            endorsementSignatureB64: dev.endorsement_signature_b64,
          })
          if (!validEndorsement) {
            throw new Error(
              'Unauthorized or invalid endorsement signature on account device key.',
            )
          }
        }
      }

      if (targetType === 'direct_conversation') {
        const convStatus = status as ConversationE2eeStatusDto
        const selfDevs = convStatus.devices.filter((d) => d.owner_role === 'self')
        const peerDevs = convStatus.devices.filter((d) => d.owner_role === 'peer')
        const selfFp = selfDevs.length
          ? await computeAccountFingerprintHex(
              selfDevs.map((d) => deviceFps.get(d.device_id) ?? d.identity_fingerprint_sha256),
            )
          : ''
        const peerFp = peerDevs.length
          ? await computeAccountFingerprintHex(
              peerDevs.map((d) => deviceFps.get(d.device_id) ?? d.identity_fingerprint_sha256),
            )
          : ''

        if (selfFp && peerFp) {
          const localSafety = await computeSafetyNumber60FromFingerprints(selfFp, peerFp)
          const serverSn = (convStatus.verification.safety_number_60 ?? '').replace(/\s+/g, '')
          const serverDiverged = Boolean(serverSn && serverSn !== localSafety.safetyNumber60)
          convStatus.verification.safety_number_60 = localSafety.safetyNumber60
          convStatus.verification.qr_payload = localSafety.qrPayload

          const pinKey = `direct:${targetId}`
          const existingPin = await loadPeerPin(pinKey)
          if (serverDiverged || (existingPin && existingPin.fingerprintSha256 !== peerFp)) {
            convStatus.verification.identity_changed = true
            convStatus.verification.verification_state = 'identity_changed'
            convStatus.verification.peer_verified = false
            convStatus.encryption_status = 'identity_changed'
          } else if (!existingPin) {
            await savePeerPin({
              peerKey: pinKey,
              fingerprintSha256: peerFp,
              safetyNumber60: localSafety.safetyNumber60,
              verifiedAt: null,
              pinnedDeviceIds: peerDevs.map((d) => d.device_id).sort(),
            })
          }
        }
      } else {
        const grpStatus = status as GroupE2eeStatusDto
        const selfDevs = grpStatus.devices.filter((d) => d.is_self_device)
        const selfFp = selfDevs.length
          ? await computeAccountFingerprintHex(
              selfDevs.map((d) => deviceFps.get(d.device_id) ?? d.identity_fingerprint_sha256),
            )
          : ''
        const localMls = await loadMlsSessionRecord(`group:${targetId}`)
        const treeLeaves = localMls
          ? new Map(
              collectMlsRatchetLeafCredentials(localMls.stateB64).map((c) => [
                c.device_id,
                c.signing_public_key_b64,
              ]),
            )
          : null

        const peerGroups = new Map<string, E2eeDeviceBundleDto[]>()
        const changedNames = new Set(grpStatus.identity_changed_members ?? [])
        for (const d of grpStatus.devices) {
          if (d.is_self_device) continue
          const mKey = d.member_tag || d.display_name || d.device_id
          if (treeLeaves && treeLeaves.has(d.device_id)) {
            if (treeLeaves.get(d.device_id) !== d.signing_public_key_b64) {
              changedNames.add(d.display_name || 'Member')
            }
          }
          const devPinKey = `group-device:${targetId}:${d.device_id}`
          const existingDevPin = await loadPeerPin(devPinKey)
          const devFp = deviceFps.get(d.device_id) ?? d.identity_fingerprint_sha256
          if (existingDevPin) {
            if (
              existingDevPin.fingerprintSha256 !== devFp ||
              (existingDevPin.pinnedDeviceIds?.[0] &&
                existingDevPin.pinnedDeviceIds[0] !== mKey)
            ) {
              changedNames.add(d.display_name || 'Member')
            }
          } else {
            await savePeerPin({
              peerKey: devPinKey,
              fingerprintSha256: devFp,
              safetyNumber60: '',
              verifiedAt: null,
              pinnedDeviceIds: [mKey],
            })
          }
          const bucket = peerGroups.get(mKey) ?? []
          bucket.push(d)
          peerGroups.set(mKey, bucket)
        }
        for (const [mKey, devs] of peerGroups.entries()) {
          const mFp = await computeAccountFingerprintHex(
            devs.map((d) => deviceFps.get(d.device_id) ?? d.identity_fingerprint_sha256),
          )
          const mSafety = selfFp
            ? await computeSafetyNumber60FromFingerprints(selfFp, mFp)
            : { safetyNumber60: '', qrPayload: '' }
          const pinKey = `group-member:${targetId}:${mKey}`
          const existingPin = await loadPeerPin(pinKey)
          if (existingPin && existingPin.fingerprintSha256 !== mFp) {
            changedNames.add(devs[0]?.display_name || 'Member')
          } else if (!existingPin) {
            await savePeerPin({
              peerKey: pinKey,
              fingerprintSha256: mFp,
              safetyNumber60: mSafety.safetyNumber60,
              verifiedAt: null,
              pinnedDeviceIds: devs.map((d) => d.device_id).sort(),
            })
          }
        }
        if (changedNames.size > 0) {
          grpStatus.identity_changed_members = Array.from(changedNames).sort()
          grpStatus.encryption_status = 'identity_changed'
        }
      }
    },
    [sessionUserId],
  )

  const refreshDeviceStatus = useCallback(async () => {
    if (authStatus !== 'authenticated' || !sessionUserId || !api.isConfigured || !isSupported) {
      return
    }
    const authUserId = sessionUserId
    await withE2eeLock(`device:${authUserId}`, async () => {
      const prevOwner = await getActiveE2eeStoreOwner()
      if (prevOwner !== authUserId) {
        await clearAllE2eeLocalData()
        convStatusCacheRef.current.clear()
        grpStatusCacheRef.current.clear()
        outboxCipherCacheRef.current.clear()
      }
      await setActiveE2eeStoreOwner(authUserId)

      let localRec = await loadDeviceRecord(authUserId)
      const devicesResp = await api.getDevices()
      const serverDevices = devicesResp.results ?? []

      if (localRec) {
        const matched = serverDevices.find((d) => d.id === localRec?.deviceId)
        if (matched && (matched.revoked_at || matched.e2ee_trust_state === 'revoked')) {
          await clearAllE2eeLocalData()
          updateIdentityState(null, 'revoked', '')
          setDeviceError(
            'This browser device has been permanently revoked. Local encryption keys were wiped.',
          )
          setIsReady(false)
          return
        }
      }

      if (!localRec) {
        const existingUnenrolled = serverDevices.find(
          (d) =>
            !d.revoked_at &&
            (!d.e2ee_trust_state || d.e2ee_trust_state === 'unregistered'),
        )
        const targetDeviceId =
          existingUnenrolled?.id ??
          (typeof globalThis.crypto.randomUUID === 'function'
            ? globalThis.crypto.randomUUID()
            : `${Date.now()}-0000-4000-8000-000000000000`)
        const label = existingUnenrolled?.device_label ?? `Web Browser (${targetDeviceId.slice(0, 6)})`

        const gen = await mlsWorkerClient.generateDeviceIdentityRecord({
          authUserId,
          deviceId: targetDeviceId,
          deviceLabel: label,
          keyVersion: 1,
        })
        const kps = await mlsWorkerClient.generateKeyPackageBatch(gen.record, INITIAL_KP_BATCH)
        for (const kp of kps) {
          await savePrivateKeyPackage(
            kp.packageHashHex,
            gen.record.deviceId,
            kp.publicPackageB64,
            kp.privatePackageB64,
          )
        }
        const reg = await api.registerE2eeDevice({
          device_id: gen.record.deviceId,
          device_label: gen.record.deviceLabel,
          platform: 'web',
          ciphersuite: gen.record.ciphersuite,
          identity_public_key_b64: gen.record.identityPublicKeyB64,
          signing_public_key_b64: gen.record.signingPublicKeyB64,
          proof_signature_b64: gen.proofSignatureB64,
          key_packages: kps.map((k) => k.publicPackageB64),
        })
        localRec = gen.record
        await saveDeviceRecord(localRec)
        updateIdentityState(localRec, reg.trust_state, reg.identity_fingerprint_sha256)
        setDeviceError(null)
        setIsReady(true)
        if (reg.trust_state === 'active') {
          await processPendingWelcomesLocked(localRec)
        }
        return
      }

      const fpHex = await computeDeviceFingerprintHex(
        localRec.signingPublicKeyB64,
        localRec.identityPublicKeyB64,
      )
      const matched = serverDevices.find((d) => d.id === localRec?.deviceId)
      const trust = matched?.e2ee_trust_state ?? 'unregistered'
      if (trust === 'unregistered') {
        const kps = await mlsWorkerClient.generateKeyPackageBatch(localRec, INITIAL_KP_BATCH)
        for (const kp of kps) {
          await savePrivateKeyPackage(
            kp.packageHashHex,
            localRec.deviceId,
            kp.publicPackageB64,
            kp.privatePackageB64,
          )
        }
        const { getMlsCipherSuite } = await import('./mlsEngine')
        const cs = await getMlsCipherSuite()
        const sigSha = await sha256Hex(base64ToBytes(localRec.signingPublicKeyB64))
        const idSha = await sha256Hex(base64ToBytes(localRec.identityPublicKeyB64))
        const chal = `pmp-e2ee-device-register-v1:${localRec.authUserId}:${localRec.deviceId}:${localRec.ciphersuite}:${localRec.keyVersion}:${sigSha}:${idSha}`
        const popSig = await cs.signature.sign(
          base64ToBytes(localRec.signingPrivateKeyB64),
          new TextEncoder().encode(chal),
        )
        const reg = await api.registerE2eeDevice({
          device_id: localRec.deviceId,
          device_label: localRec.deviceLabel,
          platform: 'web',
          ciphersuite: localRec.ciphersuite,
          identity_public_key_b64: localRec.identityPublicKeyB64,
          signing_public_key_b64: localRec.signingPublicKeyB64,
          proof_signature_b64: bytesToBase64(popSig),
          key_packages: kps.map((k) => k.publicPackageB64),
        })
        updateIdentityState(localRec, reg.trust_state, reg.identity_fingerprint_sha256)
        if (reg.trust_state === 'active') {
          await processPendingWelcomesLocked(localRec)
        }
      } else {
        updateIdentityState(
          localRec,
          trust,
          matched?.identity_fingerprint_sha256 ?? matched?.e2ee_fingerprint ?? fpHex,
        )
        if (trust === 'active') {
          await replenishKeyPackagesIfLow(localRec, matched?.available_key_packages ?? INITIAL_KP_BATCH)
          await consumePendingProvisionLocked(localRec, serverDevices)
          await processPendingWelcomesLocked(localRec)
        }
      }
      setDeviceError(null)
      setIsReady(true)
    })
  }, [
    api,
    authStatus,
    consumePendingProvisionLocked,
    isSupported,
    processPendingWelcomesLocked,
    replenishKeyPackagesIfLow,
    sessionUserId,
    updateIdentityState,
  ])

  useEffect(() => {
    convStatusCacheRef.current.clear()
    grpStatusCacheRef.current.clear()
    outboxCipherCacheRef.current.clear()
    for (const t of rekeyTimersRef.current.values()) {
      globalThis.clearTimeout(t)
    }
    rekeyTimersRef.current.clear()

    if (authStatus === 'authenticated' && sessionUserId && api.isConfigured && isSupported) {
      void refreshDeviceStatus().catch((err: unknown) => {
        setDeviceError(err instanceof Error ? err.message : 'Unable to initialize E2EE device keys.')
        setIsReady(true)
      })
    } else if (authStatus === 'unauthenticated' || !sessionUserId) {
      deviceRecordRef.current = null
      identityRef.current = null
      setActiveClientDeviceId(null)
    }
  }, [api.isConfigured, authStatus, isSupported, refreshDeviceStatus, sessionUserId])

  const applyMissingCommitsLocked = useCallback(
    async (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      commits: E2eeMlsCommitDto[],
      activeDevices: E2eeDeviceBundleDto[],
    ) => {
      const targetKey = `${targetType}:${targetId}`
      let local = await loadMlsSessionRecord(targetKey)
      if (!local) return null
      const sorted = [...commits].sort((a, b) => a.epoch - b.epoch)
      const rec = deviceRecordRef.current
      for (const c of sorted) {
        if (c.epoch <= local.epoch) continue
        if (c.commit_kind === 'rebootstrap') {
          if (rec) {
            await processPendingWelcomesLocked(rec)
            local = await loadMlsSessionRecord(targetKey)
            if (local && local.epoch >= c.epoch) {
              continue
            }
          }
          break
        }
        if (c.epoch !== local.epoch + 1) {
          throw new Error(
            `MLS commit sequence gap detected: expected epoch ${local.epoch + 1}, received ${c.epoch}.`,
          )
        }

        // F-05: Authenticate historical credentials without allowing an unauthenticated
        // server snapshot to overwrite verified MLS ratchet-tree or pinned active keys.
        const ratchetCredMap = new Map<string, string>()
        for (const leafCred of collectMlsRatchetLeafCredentials(local.stateB64)) {
          ratchetCredMap.set(leafCred.device_id, leafCred.signing_public_key_b64)
        }
        const activeCredMap = new Map<string, string>()
        for (const d of activeDevices) {
          activeCredMap.set(d.device_id, d.signing_public_key_b64)
        }
        const credMap = new Map<string, string>(ratchetCredMap)
        for (const [devId, sigPub] of activeCredMap.entries()) {
          if (!credMap.has(devId)) {
            credMap.set(devId, sigPub)
          }
        }
        for (const histCred of c.epoch_credentials ?? []) {
          if (!histCred?.device_id || !histCred?.signing_public_key_b64) continue
          const treeKey = ratchetCredMap.get(histCred.device_id)
          if (treeKey && treeKey !== histCred.signing_public_key_b64) {
            throw new Error(
              `Conflicting historical credential for tree device ${histCred.device_id}.`,
            )
          }
          const activeKey = activeCredMap.get(histCred.device_id)
          if (activeKey && activeKey !== histCred.signing_public_key_b64) {
            // Historical commit occurred prior to a newer device rotation; only permit
            // historical pre-rotation key when backed by valid fingerprint + PoP metadata.
            if (
              !histCred.identity_public_key_b64 ||
              !histCred.identity_fingerprint_sha256 ||
              !histCred.proof_signature_b64
            ) {
              throw new Error(
                `Unauthenticated pre-rotation credential rejected for device ${histCred.device_id}.`,
              )
            }
          }
          if (!credMap.has(histCred.device_id) || (activeKey && activeKey !== histCred.signing_public_key_b64)) {
            if (histCred.identity_public_key_b64 && histCred.identity_fingerprint_sha256) {
              const computedHistFp = await computeDeviceFingerprintHex(
                histCred.signing_public_key_b64,
                histCred.identity_public_key_b64,
              )
              if (computedHistFp !== histCred.identity_fingerprint_sha256.toLowerCase()) {
                throw new Error(
                  `Historical credential fingerprint mismatch for device ${histCred.device_id}.`,
                )
              }
            } else if (!activeKey && !treeKey) {
              throw new Error(
                `Missing identity binding on historical credential for device ${histCred.device_id}.`,
              )
            }
            if (rec && histCred.device_id === rec.deviceId && histCred.proof_signature_b64 && histCred.identity_public_key_b64) {
              const popOk = await verifyDevicePopSignature({
                authUserId: rec.authUserId,
                deviceId: histCred.device_id,
                ciphersuite: histCred.ciphersuite ?? rec.ciphersuite,
                keyVersion: histCred.key_version ?? rec.keyVersion,
                signingPublicKeyB64: histCred.signing_public_key_b64,
                identityPublicKeyB64: histCred.identity_public_key_b64,
                proofSignatureB64: histCred.proof_signature_b64,
              })
              if (!popOk) {
                throw new Error('Historical self-device PoP verification failed.')
              }
            }
            credMap.set(histCred.device_id, histCred.signing_public_key_b64)
          }
        }
        const mergedCreds = Array.from(credMap.entries()).map(
          ([device_id, signing_public_key_b64]) => ({
            device_id,
            signing_public_key_b64,
          }),
        )
        const applied = await mlsWorkerClient.applyMlsCommitToState({
          stateB64: local.stateB64,
          commitB64: c.commit_b64,
          deviceBundles: mergedCreds,
        })
        const appliedMeta = inspectMlsClientStateMetadata(applied.stateB64)
        if (applied.epoch !== c.epoch || appliedMeta.epoch !== c.epoch || appliedMeta.groupId !== targetKey) {
          throw new Error(
            `MLS commit state epoch/target mismatch after applying epoch ${c.epoch}.`,
          )
        }
        local = {
          targetKey,
          epoch: c.epoch,
          stateB64: applied.stateB64,
          updatedAt: new Date().toISOString(),
        }
        await saveMlsSessionRecord(local)
      }
      return local
    },
    [processPendingWelcomesLocked],
  )

  const syncTargetSessionLocked = useCallback(
    async (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      forceRekeyIfNeeded: boolean,
    ): Promise<ConversationE2eeStatusDto | GroupE2eeStatusDto | null> => {
      if (!api.isConfigured) return null
      const rec = deviceRecordRef.current
      const ident = identityRef.current
      const status =
        targetType === 'direct_conversation'
          ? await api.getConversationE2eeStatus(targetId)
          : await api.getGroupE2eeStatus(targetId)

      const selfKeyMap = rec
        ? new Map([[rec.deviceId, rec.signingPublicKeyB64]])
        : undefined
      await verifyAndPinTargetStatusLocked(targetType, targetId, status, selfKeyMap)

      if (targetType === 'direct_conversation') {
        convStatusCacheRef.current.set(targetId, status as ConversationE2eeStatusDto)
      } else {
        grpStatusCacheRef.current.set(targetId, status as GroupE2eeStatusDto)
      }

      if (!rec || !ident || ident.trustState !== 'active') {
        return status
      }

      const targetKey = `${targetType}:${targetId}`
      let local = await loadMlsSessionRecord(targetKey)

      if (!local && status.current_mls_epoch > 0) {
        await processPendingWelcomesLocked(rec)
        local = await loadMlsSessionRecord(targetKey)
      }

      if (local && status.current_mls_epoch > local.epoch) {
        const commitsResp = await api.listMlsCommits(targetType, targetId, local.epoch)
        await applyMissingCommitsLocked(
          targetType,
          targetId,
          commitsResp.commits,
          status.devices,
        )
      }

      const selfInStatus = status.devices.some((d) => d.device_id === rec.deviceId)
      const needsCommit =
        forceRekeyIfNeeded &&
        selfInStatus &&
        status.encryption_status !== 'identity_changed' &&
        ((!status.e2ee_enabled &&
          ((targetType === 'direct_conversation' &&
            status.devices.some((d) => (d as E2eeDeviceBundleDto).owner_role === 'peer')) ||
            targetType === 'group')) ||
          status.mls_rekey_required)

      if (needsCommit) {
        // Selective KeyPackage claim (F-12): claim only devices not already in our MLS tree
        const curLocalBeforeClaim = await loadMlsSessionRecord(targetKey)
        const existingLeafIds = curLocalBeforeClaim
          ? new Set(collectMlsRatchetLeafDeviceIds(curLocalBeforeClaim.stateB64))
          : new Set<string>([rec.deviceId])
        const targetIdsToClaim = status.devices
          .filter((d) => !existingLeafIds.has(d.device_id))
          .map((d) => d.device_id)

        let claimed: ConversationE2eeStatusDto | GroupE2eeStatusDto = status
        if (!curLocalBeforeClaim || targetIdsToClaim.length > 0) {
          if (targetIdsToClaim.length > 0) {
            claimed =
              targetType === 'direct_conversation'
                ? await api.claimConversationE2eeBundles(targetId, {
                    target_device_ids: targetIdsToClaim,
                  })
                : await api.claimGroupE2eeBundles(targetId, {
                    target_device_ids: targetIdsToClaim,
                  })
            await verifyAndPinTargetStatusLocked(targetType, targetId, claimed, selfKeyMap)
          }
        }
        if (targetType === 'direct_conversation') {
          convStatusCacheRef.current.set(targetId, claimed as ConversationE2eeStatusDto)
        } else {
          grpStatusCacheRef.current.set(targetId, claimed as GroupE2eeStatusDto)
        }

        const attemptCommit = async (
          baseStatus: ConversationE2eeStatusDto | GroupE2eeStatusDto,
        ) => {
          const curLocal = await loadMlsSessionRecord(targetKey)
          const claimedKpHashes = baseStatus.devices
            .map((d) => d.key_package_hash)
            .filter((h): h is string => Boolean(h && h.length === 64))

          if (baseStatus.current_mls_epoch === 0 && !curLocal) {
            const built = await mlsWorkerClient.buildInitialMlsSessionCommit({
              targetKey,
              selfDevice: rec,
              deviceBundles: baseStatus.devices,
            })
            const committed = await api.commitMlsEpoch({
              sender_device_id: rec.deviceId,
              target_type: targetType,
              target_id: targetId,
              expected_epoch: 0,
              commit_kind: built.commitKind,
              commit_b64: built.commitB64,
              ratchet_tree_b64: built.ratchetTreeB64,
              welcomes: built.welcomes,
              consumed_key_package_hashes: claimedKpHashes,
            })
            await saveMlsSessionRecord({
              targetKey,
              epoch: committed.commit.epoch,
              stateB64: built.nextStateB64,
              updatedAt: new Date().toISOString(),
            })
          } else if (curLocal && curLocal.epoch === baseStatus.current_mls_epoch) {
            const built = await mlsWorkerClient.buildRekeyMlsCommit({
              stateB64: curLocal.stateB64,
              selfDevice: rec,
              deviceBundles: baseStatus.devices,
            })
            const committed = await api.commitMlsEpoch({
              sender_device_id: rec.deviceId,
              target_type: targetType,
              target_id: targetId,
              expected_epoch: curLocal.epoch,
              commit_kind: built.commitKind,
              commit_b64: built.commitB64,
              ratchet_tree_b64: built.ratchetTreeB64,
              welcomes: built.welcomes,
              consumed_key_package_hashes: claimedKpHashes,
            })
            await saveMlsSessionRecord({
              targetKey,
              epoch: committed.commit.epoch,
              stateB64: built.nextStateB64,
              updatedAt: new Date().toISOString(),
            })
          }
        }

        try {
          await attemptCommit(claimed)
        } catch (err) {
          if (err instanceof ApiClientError && err.status === 409) {
            const missed = (err.payload?.missed_commits as E2eeMlsCommitDto[] | undefined) ?? []
            if (missed.length > 0) {
              await applyMissingCommitsLocked(targetType, targetId, missed, claimed.devices)
            } else {
              await processPendingWelcomesLocked(rec)
            }
            const postConflictStatus =
              targetType === 'direct_conversation'
                ? await api.getConversationE2eeStatus(targetId)
                : await api.getGroupE2eeStatus(targetId)
            await verifyAndPinTargetStatusLocked(
              targetType,
              targetId,
              postConflictStatus,
              selfKeyMap,
            )
            if (postConflictStatus.mls_rekey_required) {
              const latestLocal = await loadMlsSessionRecord(targetKey)
              if (latestLocal && latestLocal.epoch === postConflictStatus.current_mls_epoch) {
                const retryLeaves = new Set(
                  collectMlsRatchetLeafDeviceIds(latestLocal.stateB64),
                )
                const retryTargets = postConflictStatus.devices
                  .filter((d) => !retryLeaves.has(d.device_id))
                  .map((d) => d.device_id)
                const retryClaimed =
                  retryTargets.length > 0
                    ? targetType === 'direct_conversation'
                      ? await api.claimConversationE2eeBundles(targetId, {
                          target_device_ids: retryTargets,
                        })
                      : await api.claimGroupE2eeBundles(targetId, {
                          target_device_ids: retryTargets,
                        })
                    : postConflictStatus
                await verifyAndPinTargetStatusLocked(
                  targetType,
                  targetId,
                  retryClaimed,
                  selfKeyMap,
                )
                await attemptCommit(retryClaimed).catch(() => undefined)
              }
            }
          } else {
            throw err
          }
        }

        const refreshed =
          targetType === 'direct_conversation'
            ? await api.getConversationE2eeStatus(targetId)
            : await api.getGroupE2eeStatus(targetId)
        await verifyAndPinTargetStatusLocked(targetType, targetId, refreshed, selfKeyMap)
        if (targetType === 'direct_conversation') {
          convStatusCacheRef.current.set(targetId, refreshed as ConversationE2eeStatusDto)
        } else {
          grpStatusCacheRef.current.set(targetId, refreshed as GroupE2eeStatusDto)
        }
        setStatusVersion((v) => v + 1)
        return refreshed
      }

      return status
    },
    [
      api,
      applyMissingCommitsLocked,
      processPendingWelcomesLocked,
      verifyAndPinTargetStatusLocked,
    ],
  )

  const getConversationStatus = useCallback(
    async (conversationId: string, forceRefresh = false) => {
      if (!forceRefresh) {
        const cached = convStatusCacheRef.current.get(conversationId)
        if (cached) return cached
      }
      if (!api.isConfigured) return null
      return withE2eeLock(`session:direct_conversation:${conversationId}`, async () => {
        const st = await syncTargetSessionLocked('direct_conversation', conversationId, false)
        return st as ConversationE2eeStatusDto | null
      })
    },
    [api.isConfigured, syncTargetSessionLocked],
  )

  const getGroupStatus = useCallback(
    async (groupId: string, forceRefresh = false) => {
      if (!forceRefresh) {
        const cached = grpStatusCacheRef.current.get(groupId)
        if (cached) return cached
      }
      if (!api.isConfigured) return null
      return withE2eeLock(`session:group:${groupId}`, async () => {
        const st = await syncTargetSessionLocked('group', groupId, false)
        return st as GroupE2eeStatusDto | null
      })
    },
    [api.isConfigured, syncTargetSessionLocked],
  )

  const initializeOrRekeyConversation = useCallback(
    async (conversationId: string) =>
      withE2eeLock(`session:direct_conversation:${conversationId}`, async () => {
        const st = await syncTargetSessionLocked('direct_conversation', conversationId, true)
        return st as ConversationE2eeStatusDto | null
      }),
    [syncTargetSessionLocked],
  )

  const initializeOrRekeyGroup = useCallback(
    async (groupId: string) =>
      withE2eeLock(`session:group:${groupId}`, async () => {
        const st = await syncTargetSessionLocked('group', groupId, true)
        return st as GroupE2eeStatusDto | null
      }),
    [syncTargetSessionLocked],
  )

  const encryptTargetPayload = useCallback(
    async (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      payload: E2eeAppPayloadV1,
      clientMessageId?: string,
    ) => {
      const targetKey = `${targetType}:${targetId}`
      const rec = deviceRecordRef.current
      if (!rec || identityRef.current?.trustState !== 'active') {
        throw new Error('This device must be approved for end-to-end encryption before sending.')
      }

      return withE2eeLock(`session:${targetKey}`, async () => {
        const status = await syncTargetSessionLocked(targetType, targetId, true)
        if (!status) {
          throw new Error('Encryption session status unavailable.')
        }
        if (status.encryption_status === 'identity_changed') {
          throw new Error(
            'Security keys changed for this chat. Open Security Details and verify the 60-digit safety number before sending.',
          )
        }
        const local = await loadMlsSessionRecord(targetKey)
        if (!local || local.epoch < 1) {
          throw new Error(
            'Peer device encryption keys are not ready yet. Ask the recipient to open the app.',
          )
        }
        if (clientMessageId) {
          const outCacheKey = `${targetKey}:out:${clientMessageId}`
          const cached = outboxCipherCacheRef.current.get(outCacheKey)
          if (
            cached &&
            cached.mls_epoch === local.epoch &&
            cached.sender_device_id === rec.deviceId &&
            !status.mls_rekey_required
          ) {
            return cached
          }
          outboxCipherCacheRef.current.delete(outCacheKey)
        }
        const enc = await mlsWorkerClient.encryptMlsApplicationPayload({
          stateB64: local.stateB64,
          payload,
          deviceBundles: status.devices,
        })
        await saveMlsSessionRecord({
          targetKey,
          epoch: local.epoch,
          stateB64: enc.nextStateB64,
          updatedAt: new Date().toISOString(),
        })
        const result = {
          ciphertext_b64: enc.ciphertextB64,
          mls_epoch: local.epoch,
          sender_device_id: rec.deviceId,
        }
        if (clientMessageId) {
          outboxCipherCacheRef.current.set(`${targetKey}:out:${clientMessageId}`, result)
        }
        return result
      })
    },
    [syncTargetSessionLocked],
  )

  const cacheSentPlaintext = useCallback(
    async (messageId: string, editedAt: string | null | undefined, payload: E2eeAppPayloadV1) => {
      const key = `msg:${messageId}:${editedAt ?? 'orig'}`
      await saveDecryptedMessageCache(key, payload)
    },
    [],
  )

  const decryptTargetMessage = useCallback(
    async (
      targetType: 'direct_conversation' | 'group',
      targetId: string,
      msg: DirectMessageDto | GroupMessageDto,
    ): Promise<DecryptedMessageContent> => {
      if ((msg.encryption_version ?? 0) === 0 || !msg.is_encrypted) {
        return { plaintext: msg.content }
      }
      if (msg.is_deleted || !msg.ciphertext_b64) {
        return { plaintext: '' }
      }
      const cacheKey = `msg:${msg.id}:${msg.edited_at ?? 'orig'}`
      const cached = await loadDecryptedMessageCache<E2eeAppPayloadV1>(cacheKey)
      if (cached) {
        return {
          plaintext: cached.text,
          attachmentsMeta: buildAttachmentMetaMap(cached.attachments),
        }
      }

      const targetKey = `${targetType}:${targetId}`
      return withE2eeLock(`session:${targetKey}`, async () => {
        const cachedInside = await loadDecryptedMessageCache<E2eeAppPayloadV1>(cacheKey)
        if (cachedInside) {
          return {
            plaintext: cachedInside.text,
            attachmentsMeta: buildAttachmentMetaMap(cachedInside.attachments),
          }
        }
        try {
          const status = await syncTargetSessionLocked(targetType, targetId, false)
          const local = await loadMlsSessionRecord(targetKey)
          if (!status || !local) {
            return {
              plaintext: '',
              decryptError:
                'Encrypted before this device joined the session or while session keys are syncing.',
            }
          }
          const credMap = new Map<string, string>()
          for (const lc of collectMlsRatchetLeafCredentials(local.stateB64)) {
            credMap.set(lc.device_id, lc.signing_public_key_b64)
          }
          for (const d of status.devices) {
            credMap.set(d.device_id, d.signing_public_key_b64)
          }
          const dec = await mlsWorkerClient.decryptMlsApplicationPayload({
            stateB64: local.stateB64,
            ciphertextB64: msg.ciphertext_b64 ?? '',
            deviceBundles: Array.from(credMap.entries()).map(
              ([device_id, signing_public_key_b64]) => ({
                device_id,
                signing_public_key_b64,
              }),
            ),
          })
          await saveMlsSessionRecord({
            targetKey,
            epoch: local.epoch,
            stateB64: dec.nextStateB64,
            updatedAt: new Date().toISOString(),
          })
          await saveDecryptedMessageCache(cacheKey, dec.payload)
          return {
            plaintext: dec.payload.text,
            attachmentsMeta: buildAttachmentMetaMap(dec.payload.attachments),
          }
        } catch {
          return {
            plaintext: '',
            decryptError: 'Unable to decrypt message with this device session.',
          }
        }
      })
    },
    [syncTargetSessionLocked],
  )

  const verifyConversationPeerAction = useCallback(
    async (conversationId: string, safetyNumber60: string) => {
      const compact = safetyNumber60.replace(/\s+/g, '')
      await api.verifyConversationPeer(conversationId, {
        expected_safety_number_60: compact,
      })
      convStatusCacheRef.current.delete(conversationId)
      const fresh = await api.getConversationE2eeStatus(conversationId)
      const peerDevs = fresh.devices.filter((d) => d.owner_role === 'peer')
      const peerFp = peerDevs.length
        ? await computeAccountFingerprintHex(
            await Promise.all(
              peerDevs.map((d) =>
                computeDeviceFingerprintHex(d.signing_public_key_b64, d.identity_public_key_b64),
              ),
            ),
          )
        : ''
      if (peerFp) {
        await savePeerPin({
          peerKey: `direct:${conversationId}`,
          fingerprintSha256: peerFp,
          safetyNumber60: compact,
          verifiedAt: new Date().toISOString(),
          pinnedDeviceIds: peerDevs.map((d) => d.device_id).sort(),
        })
      }
      await getConversationStatus(conversationId, true)
      setStatusVersion((v) => v + 1)
    },
    [api, getConversationStatus],
  )

  const verifyGroupMemberLocallyAction = useCallback(
    async (
      groupId: string,
      memberKey: string,
      expectedSafetyNumber60: string,
      memberFingerprintSha256: string,
    ) => {
      const compact = expectedSafetyNumber60.replace(/\s+/g, '')
      await savePeerPin({
        peerKey: `group-member:${groupId}:${memberKey}`,
        fingerprintSha256: memberFingerprintSha256.toLowerCase(),
        safetyNumber60: compact,
        verifiedAt: new Date().toISOString(),
      })
      grpStatusCacheRef.current.delete(groupId)
      await getGroupStatus(groupId, true)
      setStatusVersion((v) => v + 1)
    },
    [getGroupStatus],
  )

  const rebootstrapSessionAction = useCallback(
    async (targetType: 'direct_conversation' | 'group', targetId: string) => {
      const rec = deviceRecordRef.current
      if (!rec || identityRef.current?.trustState !== 'active') {
        throw new Error('An active approved E2EE device is required to reset this session.')
      }
      const targetKey = `${targetType}:${targetId}`
      await withE2eeLock(`session:${targetKey}`, async () => {
        const currentStatus =
          targetType === 'direct_conversation'
            ? await api.getConversationE2eeStatus(targetId)
            : await api.getGroupE2eeStatus(targetId)
        const targetIdsToClaim = currentStatus.devices
          .filter((d) => d.device_id !== rec.deviceId)
          .map((d) => d.device_id)
        const claimed =
          targetIdsToClaim.length > 0
            ? targetType === 'direct_conversation'
              ? await api.claimConversationE2eeBundles(targetId, {
                  target_device_ids: targetIdsToClaim,
                })
              : await api.claimGroupE2eeBundles(targetId, {
                  target_device_ids: targetIdsToClaim,
                })
            : currentStatus
      const claimedKpHashes = claimed.devices
        .map((d) => d.key_package_hash)
        .filter((h): h is string => Boolean(h && h.length === 64))
      const built = await mlsWorkerClient.buildInitialMlsSessionCommit({
        targetKey,
        selfDevice: rec,
        deviceBundles: claimed.devices,
        commitKind: 'rebootstrap',
      })
      const committed = await api.commitMlsEpoch({
        sender_device_id: rec.deviceId,
        target_type: targetType,
        target_id: targetId,
        expected_epoch: claimed.current_mls_epoch,
        commit_kind: 'rebootstrap',
        commit_b64: built.commitB64,
        ratchet_tree_b64: built.ratchetTreeB64,
        welcomes: built.welcomes,
        consumed_key_package_hashes: claimedKpHashes,
      })
        await saveMlsSessionRecord({
          targetKey,
          epoch: committed.commit.epoch,
          stateB64: built.nextStateB64,
          updatedAt: new Date().toISOString(),
        })
        convStatusCacheRef.current.delete(targetId)
        grpStatusCacheRef.current.delete(targetId)
        setStatusVersion((v) => v + 1)
        showToast({
          title: 'Encryption session re-established',
          description:
            'New keys are active. Earlier encrypted messages from before this reset cannot be decrypted without prior device keys.',
          variant: 'warning',
        })
      })
    },
    [api, showToast],
  )

  const approvePendingDeviceAction = useCallback(
    async (targetDeviceId: string) => {
      const rec = deviceRecordRef.current
      if (!rec || identityRef.current?.trustState !== 'active') {
        throw new Error('Only an active approved device can verify another device.')
      }
      const { results: serverDevs } = await api.getDevices()
      const targetDev = serverDevs.find((d) => d.id === targetDeviceId)
      if (!targetDev?.e2ee_signing_public_key_b64 || !targetDev?.e2ee_identity_public_key_b64) {
        throw new Error('Target device E2EE public keys were not found on your account.')
      }
      const endorsementSigB64 = await signDeviceEndorsement({
        approvingDevice: rec,
        targetDeviceId,
        targetSigningPublicKeyB64: targetDev.e2ee_signing_public_key_b64,
        targetIdentityPublicKeyB64: targetDev.e2ee_identity_public_key_b64,
        targetKeyVersion: targetDev.e2ee_key_version ?? 1,
      })
      const pins = await listAllPeerPins()
      const sealed = await sealHpkeEnvelope({
        recipientIdentityPublicKeyB64: targetDev.e2ee_identity_public_key_b64,
        plaintextBytes: new TextEncoder().encode(
          JSON.stringify({ v: 1, approvedAt: new Date().toISOString(), pins }),
        ),
        aadString: `pmp-prov:${rec.deviceId}:${targetDeviceId}`,
      })
      const provisionSigB64 = await signProvisionEnvelope({
        approvingDevice: rec,
        targetDeviceId,
        ephemeralPublicKeyB64: sealed.encB64,
        ciphertextB64: sealed.ctB64,
        nonceB64: '',
      })
      const provisionEnv = {
        ephemeral_public_key_b64: sealed.encB64,
        nonce_b64: '',
        ciphertext_b64: sealed.ctB64,
        signature_b64: provisionSigB64,
      }
      await api.approveE2eeDevice(targetDeviceId, {
        approving_device_id: rec.deviceId,
        endorsement_signature_b64: endorsementSigB64,
        provision_envelope: provisionEnv,
      })
      convStatusCacheRef.current.clear()
      grpStatusCacheRef.current.clear()
      setStatusVersion((v) => v + 1)
    },
    [api],
  )

  const revokeDeviceAction = useCallback(
    async (targetDeviceId: string) => {
      await api.revokeE2eeDevice(targetDeviceId)
      if (deviceRecordRef.current?.deviceId === targetDeviceId) {
        await clearAllE2eeLocalData()
        updateIdentityState(null, 'revoked', '')
      }
      convStatusCacheRef.current.clear()
      grpStatusCacheRef.current.clear()
      setStatusVersion((v) => v + 1)
    },
    [api, updateIdentityState],
  )

  const uploadEncryptedBackupAction = useCallback(
    async (passphrase: string, options?: { includeMlsSessions?: boolean }) => {
      const rec = deviceRecordRef.current
      if (!rec) {
        throw new Error('No local E2EE device identity to back up.')
      }
      if (passphrase.trim().length < 12) {
        throw new Error('Backup recovery passphrase must be at least 12 characters.')
      }
      const includeSessions = Boolean(options?.includeMlsSessions)
      const pins = includeSessions ? await listAllPeerPins() : undefined
      const sessions = includeSessions ? await listAllMlsSessionRecords() : undefined
      const enc = await encryptZeroKnowledgeKeyBackup({
        passphrase,
        backupPayload: {
          v: includeSessions ? 2 : 1,
          authUserId: rec.authUserId,
          deviceId: rec.deviceId,
          accountFingerprint: await computeAccountFingerprintHex([
            identityRef.current?.fingerprintSha256 ?? '',
          ]),
          keys: {
            signingPublicKeyB64: rec.signingPublicKeyB64,
            signingPrivateKeyB64: rec.signingPrivateKeyB64,
            identityPublicKeyB64: rec.identityPublicKeyB64,
            identityPrivateKeyB64: rec.identityPrivateKeyB64,
          },
          keyVersion: rec.keyVersion,
          ...(includeSessions ? { pins, mlsSessions: sessions } : {}),
        },
      })
      await api.putEncryptedKeyBackup({ ...enc, backup_version: includeSessions ? 2 : 1 })
    },
    [api],
  )

  const restoreEncryptedBackupAction = useCallback(
    async (passphrase: string) => {
      const { backup } = await api.getEncryptedKeyBackup()
      if (!backup) return false
      const dec = await decryptZeroKnowledgeKeyBackup<{
        v: number
        authUserId: string
        deviceId: string
        keys: {
          signingPublicKeyB64: string
          signingPrivateKeyB64: string
          identityPublicKeyB64: string
          identityPrivateKeyB64: string
        }
        keyVersion: number
        pins?: StoredPeerPin[]
        mlsSessions?: Array<{ targetKey: string; epoch: number; stateB64: string; updatedAt: string }>
      }>({ passphrase, backup })
      if (
        !dec ||
        (dec.v !== 1 && dec.v !== 2) ||
        !dec.deviceId ||
        !dec.keys?.signingPublicKeyB64 ||
        !dec.keys?.signingPrivateKeyB64 ||
        !dec.keys?.identityPublicKeyB64 ||
        !dec.keys?.identityPrivateKeyB64 ||
        !sessionUserId ||
        dec.authUserId !== sessionUserId
      ) {
        throw new Error('Encrypted backup format invalid or does not belong to this account.')
      }
      await computeDeviceFingerprintHex(dec.keys.signingPublicKeyB64, dec.keys.identityPublicKeyB64)
      if (dec.v === 2) {
        if (!Array.isArray(dec.pins) || !Array.isArray(dec.mlsSessions)) {
          throw new Error('Version 2 encrypted backup is incomplete or corrupted.')
        }
        for (const s of dec.mlsSessions) {
          if (!s?.targetKey || !s?.stateB64 || !Number.isInteger(s.epoch) || s.epoch < 1) {
            throw new Error('Restored backup contains an invalid MLS session record.')
          }
          const meta = inspectMlsClientStateMetadata(s.stateB64)
          if (meta.groupId !== s.targetKey || meta.epoch !== s.epoch) {
            throw new Error('Restored MLS session state failed integrity verification.')
          }
        }
      }
      const rec: StoredDeviceRecord = {
        authUserId: dec.authUserId,
        deviceId: dec.deviceId,
        deviceLabel: 'Restored Browser Device',
        ciphersuite: 'MLS_128_DHKEMP256_AES128GCM_SHA256_P256',
        keyVersion: dec.keyVersion ?? 1,
        signingPublicKeyB64: dec.keys.signingPublicKeyB64,
        signingPrivateKeyB64: dec.keys.signingPrivateKeyB64,
        identityPublicKeyB64: dec.keys.identityPublicKeyB64,
        identityPrivateKeyB64: dec.keys.identityPrivateKeyB64,
      }
      await saveDeviceRecord(rec)
      if (Array.isArray(dec.pins)) {
        for (const p of dec.pins) {
          if (
            p?.peerKey &&
            p?.fingerprintSha256 &&
            /^[0-9a-f]{64}$/i.test(p.fingerprintSha256)
          ) {
            await savePeerPin(p)
          }
        }
      }
      if (Array.isArray(dec.mlsSessions)) {
        for (const s of dec.mlsSessions) {
          if (s?.targetKey && s?.stateB64 && s?.epoch) {
            await saveMlsSessionRecord(s)
          }
        }
      }
      await refreshDeviceStatus()
      return true
    },
    [api, refreshDeviceStatus, sessionUserId],
  )

  const deleteEncryptedBackupAction = useCallback(async () => {
    await api.deleteEncryptedKeyBackup()
  }, [api])

  const distributeCallSframeKey = useCallback(
    async (params: {
      callId: string
      callScope: 'individual' | 'group'
      conversationOrGroupId: string
      rawMediaKey: Uint8Array
      keyEpoch: number
      expectedSframeKeyEpoch?: number
    }) => {
      const rec = deviceRecordRef.current
      if (!rec || identityRef.current?.trustState !== 'active') {
        throw new Error('Active E2EE device required to distribute call media keys.')
      }
      const status =
        params.callScope === 'individual'
          ? await getConversationStatus(params.conversationOrGroupId, true)
          : await getGroupStatus(params.conversationOrGroupId, true)
      if (!status || !status.devices.length) {
        throw new Error('No authorized peer E2EE devices available for SFrame call keys.')
      }
      if (status.encryption_status === 'identity_changed') {
        throw new Error(
          'Peer security keys changed. Verify safety number before starting encrypted audio.',
        )
      }
      const mlsEpoch = Math.max(0, status.current_mls_epoch)
      const { sealCallKeyForDevice } = await import('./mlsEngine')
      const envelopes = await Promise.all(
        status.devices.map(async (dev) => ({
          recipient_device_id: dev.device_id,
          ciphertext_b64: await sealCallKeyForDevice({
            callId: params.callId,
            keyEpoch: params.keyEpoch,
            mlsEpoch,
            senderDeviceId: rec.deviceId,
            recipientDeviceId: dev.device_id,
            recipientIdentityPublicKeyB64: dev.identity_public_key_b64,
            callMediaKeyBytes: params.rawMediaKey,
          }),
        })),
      )
      const res = await api.publishCallE2eeKeys(params.callId, {
        sender_device_id: rec.deviceId,
        key_epoch: params.keyEpoch,
        ...(params.expectedSframeKeyEpoch !== undefined
          ? { expected_sframe_key_epoch: params.expectedSframeKeyEpoch }
          : {}),
        mls_epoch: mlsEpoch,
        envelopes,
      })
      return res.sframe_key_epoch
    },
    [api, getConversationStatus, getGroupStatus],
  )

  const fetchAndUnwrapCallSframeKey = useCallback(
    async (callId: string) => {
      const rec = deviceRecordRef.current
      if (!rec || identityRef.current?.trustState !== 'active') return null
      const res = await api.getCallE2eeKeys(callId, rec.deviceId)
      const latest = res.envelopes[res.envelopes.length - 1]
      if (!latest) return null
      const { openCallKeyFromDevice } = await import('./mlsEngine')
      const rawKey = await openCallKeyFromDevice({
        callId,
        keyEpoch: latest.key_epoch,
        mlsEpoch: latest.mls_epoch,
        senderDeviceId: latest.sender_device_id,
        recipientDeviceId: rec.deviceId,
        selfIdentityPrivateKeyB64: rec.identityPrivateKeyB64,
        envelopeCiphertextB64: latest.ciphertext_b64,
      })
      return { rawKey, keyEpoch: latest.key_epoch }
    },
    [api],
  )

  const unwrapIncomingCallKeyEvent = useCallback(
    async (ev: Extract<ServerWsEvent, { type: 'call.e2ee_key' }>) => {
      const rec = deviceRecordRef.current
      if (!rec || ev.recipient_device_id !== rec.deviceId) return null
      const { openCallKeyFromDevice } = await import('./mlsEngine')
      const rawKey = await openCallKeyFromDevice({
        callId: ev.call_id,
        keyEpoch: ev.key_epoch,
        mlsEpoch: ev.mls_epoch,
        senderDeviceId: ev.sender_device_id,
        recipientDeviceId: rec.deviceId,
        selfIdentityPrivateKeyB64: rec.identityPrivateKeyB64,
        envelopeCiphertextB64: ev.ciphertext_b64,
      })
      return { rawKey, keyEpoch: ev.key_epoch }
    },
    [],
  )

  const handleWsE2eeEvent = useCallback(
    async (event: ServerWsEvent) => {
      const rec = deviceRecordRef.current
      if (event.type === 'e2ee.device.revoked') {
        if (rec && event.device_id === rec.deviceId) {
          await clearAllE2eeLocalData()
          updateIdentityState(null, 'revoked', '')
          setDeviceError('This device was revoked. Local E2EE keys were removed.')
        }
        convStatusCacheRef.current.clear()
        grpStatusCacheRef.current.clear()
        setStatusVersion((v) => v + 1)
        return
      }
      if (event.type === 'e2ee.device.approved') {
        await refreshDeviceStatus()
        showToast({ title: 'Device verified for E2EE', variant: 'success' })
        return
      }
      if (event.type === 'e2ee.device.pending_approval') {
        showToast({
          title: 'New device awaiting verification',
          description: `Approve "${event.device_label}" in Account Settings.`,
          variant: 'info',
        })
        setStatusVersion((v) => v + 1)
        return
      }
      if (event.type === 'e2ee.welcome.created' && rec) {
        const w = event.welcome
        if (w.recipient_device_id === rec.deviceId) {
          await withE2eeLock(`session:${w.target_type}:${w.target_id}`, async () => {
            await processPendingWelcomesLocked(rec)
          })
          setStatusVersion((v) => v + 1)
        }
        return
      }
      if (event.type === 'e2ee.commit.created') {
        const c = event.commit
        if (c.target_type === 'direct_conversation') {
          convStatusCacheRef.current.delete(c.target_id)
        } else {
          grpStatusCacheRef.current.delete(c.target_id)
        }
        await withE2eeLock(`session:${c.target_type}:${c.target_id}`, async () => {
          if (c.commit_kind === 'rebootstrap' && rec) {
            await processPendingWelcomesLocked(rec)
            return
          }
          const st =
            c.target_type === 'direct_conversation'
              ? await api.getConversationE2eeStatus(c.target_id).catch(() => null)
              : await api.getGroupE2eeStatus(c.target_id).catch(() => null)
          if (st) {
            await applyMissingCommitsLocked(c.target_type, c.target_id, [c], st.devices)
          }
        })
        setStatusVersion((v) => v + 1)
        return
      }
      if (event.type === 'e2ee.rekey_required') {
        let tType: 'direct_conversation' | 'group' | null = null
        let tId = ''
        if (event.conversation_id) {
          convStatusCacheRef.current.delete(event.conversation_id)
          tType = 'direct_conversation'
          tId = event.conversation_id
        }
        if (event.group_id) {
          grpStatusCacheRef.current.delete(event.group_id)
          tType = 'group'
          tId = event.group_id
        }
        if (event.target_type === 'group' && event.target_id) {
          grpStatusCacheRef.current.delete(event.target_id)
          tType = 'group'
          tId = event.target_id
        }
        if (event.target_type === 'direct_conversation' && event.target_id) {
          convStatusCacheRef.current.delete(event.target_id)
          tType = 'direct_conversation'
          tId = event.target_id
        }
        setStatusVersion((v) => v + 1)

        if (tType && tId && rec && identityRef.current?.trustState === 'active') {
          const targetKey = `${tType}:${tId}`
          const existingTimer = rekeyTimersRef.current.get(targetKey)
          if (existingTimer !== undefined) {
            globalThis.clearTimeout(existingTimer)
          }
          const resolvedType = tType
          const resolvedId = tId
          // F-07 deterministic leader election: lowest sorted local ratchet-tree deviceId
          // leads rekey immediately; other clients wait 1400ms to reconcile rather than racing.
          const cachedDevs =
            resolvedType === 'direct_conversation'
              ? convStatusCacheRef.current.get(resolvedId)?.devices
              : grpStatusCacheRef.current.get(resolvedId)?.devices
          const sortedDevIds = cachedDevs?.map((d) => d.device_id).sort() ?? []
          const isCoordinatorLeader =
            sortedDevIds.length === 0 || sortedDevIds[0] === rec.deviceId
          const delayMs = isCoordinatorLeader ? 120 : 1400
          const timerId = globalThis.setTimeout(() => {
            rekeyTimersRef.current.delete(targetKey)
            void withE2eeLock(`session:${targetKey}`, async () => {
              const localSess = await loadMlsSessionRecord(targetKey)
              if (localSess) {
                await syncTargetSessionLocked(resolvedType, resolvedId, true)
              }
            }).catch(() => undefined)
          }, delayMs) as unknown as number
          rekeyTimersRef.current.set(targetKey, timerId)
        }
      }
    },
    [
      api,
      applyMissingCommitsLocked,
      processPendingWelcomesLocked,
      refreshDeviceStatus,
      showToast,
      syncTargetSessionLocked,
      updateIdentityState,
    ],
  )

  const effectiveIsReady =
    authStatus === 'authenticated' &&
    Boolean(sessionUserId) &&
    deviceIdentity?.authUserId === sessionUserId
      ? isReady
      : false
  const effectiveDeviceIdentity =
    authStatus === 'authenticated' &&
    Boolean(sessionUserId) &&
    deviceIdentity?.authUserId === sessionUserId
      ? deviceIdentity
      : null

  const value = useMemo<E2eeContextValue>(
    () => ({
      isReady: effectiveIsReady,
      isSupported,
      deviceIdentity: effectiveDeviceIdentity,
      deviceError,
      statusVersion,
      refreshDeviceStatus,
      getConversationStatus,
      getGroupStatus,
      initializeOrRekeyConversation,
      initializeOrRekeyGroup,
      encryptConversationPayload: (cid, payload, clientMsgId) =>
        encryptTargetPayload('direct_conversation', cid, payload, clientMsgId),
      encryptGroupPayload: (gid, payload, clientMsgId) =>
        encryptTargetPayload('group', gid, payload, clientMsgId),
      cacheSentPlaintext,
      decryptDirectMessage: (msg) =>
        decryptTargetMessage('direct_conversation', msg.conversation_id, msg),
      decryptGroupMessage: (msg) =>
        decryptTargetMessage('group', msg.group_id ?? msg.conversation_id, msg),
      verifyConversationPeer: verifyConversationPeerAction,
      verifyGroupMemberLocally: verifyGroupMemberLocallyAction,
      rebootstrapSession: rebootstrapSessionAction,
      approvePendingDevice: approvePendingDeviceAction,
      revokeDevice: revokeDeviceAction,
      uploadEncryptedBackup: uploadEncryptedBackupAction,
      restoreEncryptedBackup: restoreEncryptedBackupAction,
      deleteEncryptedBackup: deleteEncryptedBackupAction,
      distributeCallSframeKey,
      fetchAndUnwrapCallSframeKey,
      unwrapIncomingCallKeyEvent,
      handleWsE2eeEvent,
    }),
    [
      approvePendingDeviceAction,
      cacheSentPlaintext,
      decryptTargetMessage,
      deleteEncryptedBackupAction,
      deviceError,
      effectiveDeviceIdentity,
      distributeCallSframeKey,
      encryptTargetPayload,
      fetchAndUnwrapCallSframeKey,
      getConversationStatus,
      getGroupStatus,
      handleWsE2eeEvent,
      initializeOrRekeyConversation,
      initializeOrRekeyGroup,
      rebootstrapSessionAction,
      effectiveIsReady,
      isSupported,
      refreshDeviceStatus,
      restoreEncryptedBackupAction,
      revokeDeviceAction,
      statusVersion,
      unwrapIncomingCallKeyEvent,
      uploadEncryptedBackupAction,
      verifyConversationPeerAction,
      verifyGroupMemberLocallyAction,
    ],
  )

  return <E2eeContext.Provider value={value}>{children}</E2eeContext.Provider>
}
