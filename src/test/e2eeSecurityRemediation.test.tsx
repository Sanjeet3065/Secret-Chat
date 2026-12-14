import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AuthProvider } from '../context/AuthContext'
import { ThemeProvider } from '../context/ThemeContext'
import { ToastProvider } from '../context/ToastContext'
import {
  ApiClientError,
  backendApi,
  type AudioCallDto,
  type ConversationE2eeStatusDto,
  type DirectConversationDto,
  type DirectMessageDto,
  type E2eeDeviceBundleDto,
} from '../lib/apiClient'
import { CallProvider } from '../modules/calls/CallContext'
import type { LiveKitAudioAdapter } from '../modules/calls/livekitAudioAdapter'
import ChatsWorkspacePage from '../modules/chats/ChatsWorkspacePage'
import type { WebSocketLike } from '../modules/chats/wsClient'
import { SecurityDetailsDrawer } from '../modules/e2ee/components/SecurityDetailsDrawer'
import {
  clearAllE2eeLocalData,
  loadDecryptedMessageCache,
  loadDeviceRecord,
  loadMlsSessionRecord,
  loadPeerPin,
  saveDecryptedMessageCache,
  saveMlsSessionRecord,
  savePeerPin,
} from '../modules/e2ee/cryptoStore'
import { E2eeProvider } from '../modules/e2ee/E2eeContext'
import type { E2eeContextValue } from '../modules/e2ee/e2eeContextDef'
import {
  applyMlsCommitToState,
  buildInitialMlsSessionCommit,
  buildRekeyMlsCommit,
  computeAccountFingerprintHex,
  computeDeviceFingerprintHex,
  computeSafetyNumber60FromFingerprints,
  decryptMlsApplicationPayload,
  decryptZeroKnowledgeKeyBackup,
  encryptAttachmentClientSide,
  encryptMlsApplicationPayload,
  encryptZeroKnowledgeKeyBackup,
  generateDeviceIdentityRecord,
  generateKeyPackageBatch,
  inspectMlsClientStateMetadata,
  joinMlsSessionFromWelcome,
  MLS_CIPHERSUITE,
  sealHpkeEnvelope,
  signProvisionEnvelope,
  verifyDeviceEndorsement,
} from '../modules/e2ee/mlsEngine'
import { useCall } from '../modules/calls/callContextDef'
import { useE2ee } from '../modules/e2ee/useE2ee'
import { useAuth } from '../hooks/useAppContexts'
import { createMockSession, createMockSupabaseAuth } from './mockAuthClient'

class FakeWs implements WebSocketLike {
  readyState = 1
  onopen: ((ev: Event) => void) | null = null
  onmessage: ((ev: MessageEvent<string>) => void) | null = null
  onclose: ((ev: CloseEvent) => void) | null = null
  onerror: ((ev: Event) => void) | null = null
  sentFrames: Array<Record<string, unknown>> = []
  send(data: string): void {
    this.sentFrames.push(JSON.parse(data) as Record<string, unknown>)
  }
  close(): void {
    this.readyState = 3
  }
  triggerOpen(): void {
    this.readyState = 1
    this.onopen?.(new Event('open'))
  }
  triggerServer(payload: Record<string, unknown>): void {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }))
  }
}

describe('Phase 10 Security Remediation Regression Suite (Frontend)', () => {
  beforeEach(async () => {
    await clearAllE2eeLocalData()
  })

  it('F-02: matches Python pmp-safety-v2 safety numbers and QR payloads byte-for-byte', async () => {
    const aFp = await computeAccountFingerprintHex(['a'.repeat(64)])
    const bFp = await computeAccountFingerprintHex(['b'.repeat(64)])
    expect(aFp).toBe('4354790ec8255d21541d382e2032047312f65bc9508282bbfaaa14f7c1917903')
    expect(bFp).toBe('a73e79fd7026e36760ca09d2ee9c95143fcd8eca1b77a1ccb8ffaa299f7eb233')

    const resAB = await computeSafetyNumber60FromFingerprints(aFp, bFp)
    const resBA = await computeSafetyNumber60FromFingerprints(bFp, aFp)
    expect(resAB).toEqual(resBA)
    expect(resAB.safetyNumber60).toBe(
      '542432216211975222895044098317852676138343761533623978346909',
    )
    expect(resAB.qrPayload).toBe('pmp-verify:v2:d95c67f06828a1d8099e927b6742aa1f')
  })

  it('F-02 & F-03: detects server safety-number mismatch & local STORE_PINS substitution and blocks blind sends', async () => {
    const userA = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
    const devA = '11111111-1111-4111-8111-111111111111'
    const devB1 = '22222222-2222-4222-8222-222222222222'
    const devB2 = '33333333-3333-4333-8333-333333333333'
    const convId = 'cccc1111-cccc-4ccc-8ccc-cccccccccccc'

    const genB1 = await generateDeviceIdentityRecord({
      authUserId: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb',
      deviceId: devB1,
      deviceLabel: 'Peer 1',
    })
    const fpB1 = await computeDeviceFingerprintHex(
      genB1.record.signingPublicKeyB64,
      genB1.record.identityPublicKeyB64,
    )
    const kpsB1 = await generateKeyPackageBatch(genB1.record, 2)

    const genB2 = await generateDeviceIdentityRecord({
      authUserId: 'cccccccc-cccc-4ccc-8ccc-cccccccccccc',
      deviceId: devB2,
      deviceLabel: 'Substituted Attacker',
    })
    const fpB2 = await computeDeviceFingerprintHex(
      genB2.record.signingPublicKeyB64,
      genB2.record.identityPublicKeyB64,
    )

    let currentPeerBundle: E2eeDeviceBundleDto = {
      device_id: devB1,
      owner_role: 'peer',
      device_label: 'Peer 1',
      platform: 'web',
      ciphersuite: MLS_CIPHERSUITE,
      signing_public_key_b64: genB1.record.signingPublicKeyB64,
      identity_public_key_b64: genB1.record.identityPublicKeyB64,
      identity_fingerprint_sha256: fpB1,
      key_version: 1,
      key_package_b64: kpsB1[0]!.publicPackageB64,
    }
    let selfBundle: E2eeDeviceBundleDto | null = null
    let forgedSafetyOverride: string | null = null

    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => ({ results: [], count: 0, next: null, previous: null })),
      registerE2eeDevice: vi.fn(async (p) => {
        const regFp = await computeDeviceFingerprintHex(
          p.signing_public_key_b64,
          p.identity_public_key_b64,
        )
        selfBundle = {
          device_id: p.device_id ?? devA,
          owner_role: 'self',
          device_label: p.device_label ?? 'Primary',
          platform: 'web',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: p.signing_public_key_b64,
          identity_public_key_b64: p.identity_public_key_b64,
          identity_fingerprint_sha256: regFp,
          key_version: 1,
        }
        return {
          device_id: p.device_id ?? devA,
          device_label: p.device_label ?? 'Primary',
          platform: 'web' as const,
          ciphersuite: MLS_CIPHERSUITE,
          trust_state: 'active' as const,
          key_version: 1,
          identity_fingerprint_sha256: regFp,
          available_key_packages: 25,
          needs_approval_from_existing_device: false,
        }
      }),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
      getConversationE2eeStatus: vi.fn(
        async (): Promise<ConversationE2eeStatusDto> => ({
          conversation_id: convId,
          e2ee_enabled: true,
          current_mls_epoch: 1,
          mls_rekey_required: false,
          encryption_status: 'encrypted_unverified',
          verification: {
            peer_verified: false,
            verification_state: 'unverified',
            identity_changed: false, // Server claims false even when key changed
            safety_number_60: forgedSafetyOverride ?? '',
            qr_payload: '',
            account_fingerprint_sha256: currentPeerBundle.identity_fingerprint_sha256 ?? '',
            self_account_fingerprint_sha256: selfBundle?.identity_fingerprint_sha256 ?? '',
            verified_at: null,
          },
          devices: [
            ...(selfBundle ? [selfBundle] : []),
            currentPeerBundle,
          ],
        }),
      ),
    }

    let ctxRef: E2eeContextValue | null = null
    function Harness() {
      ctxRef = useE2ee()
      return <span>{ctxRef.isReady ? 'ready' : 'loading'}</span>
    }

    const { client } = createMockSupabaseAuth(createMockSession({ id: userA }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={userA}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(ctxRef?.isReady).toBe(true))

    // Seed local MLS session epoch 1 so encrypt step reaches safety verification gate cleanly
    const selfRec = await loadDeviceRecord(userA)
    expect(selfRec).not.toBeNull()
    const init = await buildInitialMlsSessionCommit({
      targetKey: `direct_conversation:${convId}`,
      selfDevice: selfRec!,
      deviceBundles: [selfBundle!, currentPeerBundle],
    })
    await saveMlsSessionRecord({
      targetKey: `direct_conversation:${convId}`,
      epoch: 1,
      stateB64: init.nextStateB64,
      updatedAt: new Date().toISOString(),
    })

    // First TOFU check computes & pins local peer account fingerprint cleanly
    const st1 = await ctxRef!.getConversationStatus(convId, true)
    expect(st1?.verification.identity_changed).toBe(false)
    expect(st1?.verification.safety_number_60).toMatch(/^\d{60}$/)
    const pin1 = await loadPeerPin(`direct:${convId}`)
    expect(pin1?.fingerprintSha256).toBe(await computeAccountFingerprintHex([fpB1]))

    // If server returns tampered safety_number_60, client flags mismatch & blocks send
    forgedSafetyOverride = '9'.repeat(60)
    await expect(
      ctxRef!.encryptConversationPayload(convId, { v: 1, text: 'Blocked tamper' }),
    ).rejects.toThrow(/Security keys changed/i)
    forgedSafetyOverride = null

    // If malicious server silently substitutes peer device keys while returning identity_changed=false,
    // client STORE_PINS still detects the change and blocks send
    currentPeerBundle = {
      ...currentPeerBundle,
      device_id: devB2,
      signing_public_key_b64: genB2.record.signingPublicKeyB64,
      identity_public_key_b64: genB2.record.identityPublicKeyB64,
      identity_fingerprint_sha256: fpB2,
    }
    await expect(
      ctxRef!.encryptConversationPayload(convId, { v: 1, text: 'Blocked substitution' }),
    ).rejects.toThrow(/Security keys changed/i)
  })

  it('F-05: offline peer catches up across multi-epoch commits after peer device rotation/removal', async () => {
    const aliceRec = (
      await generateDeviceIdentityRecord({
        authUserId: 'alice',
        deviceId: 'a1111111-1111-4111-8111-111111111111',
        deviceLabel: 'Alice',
      })
    ).record
    const bobRec = (
      await generateDeviceIdentityRecord({
        authUserId: 'bob',
        deviceId: 'b2222222-2222-4222-8222-222222222222',
        deviceLabel: 'Bob',
      })
    ).record
    const carolRec = (
      await generateDeviceIdentityRecord({
        authUserId: 'carol',
        deviceId: 'c3333333-3333-4333-8333-333333333333',
        deviceLabel: 'Carol',
      })
    ).record

    const bobKps = await generateKeyPackageBatch(bobRec, 2)
    const carolKps = await generateKeyPackageBatch(carolRec, 2)
    const bundle = (r: typeof aliceRec, kp?: string): E2eeDeviceBundleDto => ({
      device_id: r.deviceId,
      platform: 'web',
      ciphersuite: MLS_CIPHERSUITE,
      signing_public_key_b64: r.signingPublicKeyB64,
      identity_public_key_b64: r.identityPublicKeyB64,
      identity_fingerprint_sha256: '',
      key_version: 1,
      key_package_b64: kp,
    })

    // Epoch 1: Alice initializes with Bob
    const e1 = await buildInitialMlsSessionCommit({
      targetKey: 'group:g1',
      selfDevice: aliceRec,
      deviceBundles: [bundle(aliceRec), bundle(bobRec, bobKps[0]!.publicPackageB64)],
    })
    const bobE1 = await joinMlsSessionFromWelcome({
      welcomeB64: e1.welcomes[0]!.welcome_b64,
      candidateKeyPackages: bobKps,
      deviceBundles: [bundle(aliceRec), bundle(bobRec)],
    })

    // Epoch 2: Alice adds Carol while Bob is offline
    const e2 = await buildRekeyMlsCommit({
      stateB64: e1.nextStateB64,
      selfDevice: aliceRec,
      deviceBundles: [
        bundle(aliceRec),
        bundle(bobRec),
        bundle(carolRec, carolKps[0]!.publicPackageB64),
      ],
    })

    // Epoch 3: Alice removes Carol -> final active bundle list no longer includes Carol
    const e3 = await buildRekeyMlsCommit({
      stateB64: e2.nextStateB64,
      selfDevice: aliceRec,
      deviceBundles: [bundle(aliceRec), bundle(bobRec)],
    })

    // Offline Bob catches up Epoch 1 -> 2 -> 3 using historical snapshot including Carol at Epoch 2
    const credsWithCarol = [
      { device_id: aliceRec.deviceId, signing_public_key_b64: aliceRec.signingPublicKeyB64 },
      { device_id: bobRec.deviceId, signing_public_key_b64: bobRec.signingPublicKeyB64 },
      { device_id: carolRec.deviceId, signing_public_key_b64: carolRec.signingPublicKeyB64 },
    ]
    const bobAfterE2 = await applyMlsCommitToState({
      stateB64: bobE1.stateB64,
      commitB64: e2.commitB64,
      deviceBundles: credsWithCarol,
    })
    const bobAfterE3 = await applyMlsCommitToState({
      stateB64: bobAfterE2.stateB64,
      commitB64: e3.commitB64,
      deviceBundles: credsWithCarol,
    })

    // Alice encrypts at Epoch 3 and Bob decrypts cleanly
    const enc3 = await encryptMlsApplicationPayload({
      stateB64: e3.nextStateB64,
      payload: { v: 1, text: 'Caught up across epochs cleanly!' },
      deviceBundles: [bundle(aliceRec), bundle(bobRec)],
    })
    const dec3 = await decryptMlsApplicationPayload({
      stateB64: bobAfterE3.stateB64,
      ciphertextB64: enc3.ciphertextB64,
      deviceBundles: [bundle(aliceRec), bundle(bobRec)],
    })
    expect(dec3.payload.text).toBe('Caught up across epochs cleanly!')
  })

  it('F-04 & F-13: CallProvider fails closed when SFrame is required & unsupported and pre-keys before mic publish', async () => {
    const activeCall: AudioCallDto = {
      id: 'call-e2ee-1',
      conversation_id: 'conv-e2ee-1',
      call_scope: 'individual',
      media_mode: 'audio_only',
      encryption_mode: 'sframe_e2ee_v1',
      e2ee_enabled: true,
      sframe_required: true,
      sframe_key_epoch: 0,
      direction: 'outgoing',
      my_role: 'caller',
      is_initiator: true,
      can_end_call: true,
      peer_display_name: 'Meera',
      status: 'accepted',
      my_participant_state: 'joined',
      peer_participant_state: 'joined',
      initiated_at: new Date().toISOString(),
      ringing_at: new Date().toISOString(),
      ring_expires_at: new Date().toISOString(),
      accepted_at: new Date().toISOString(),
      connected_at: null,
      ended_at: null,
      duration_seconds: null,
      ended_by_me: false,
      end_reason: '',
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    }

    const callOrder: string[] = []
    let micEnabledDuringConnect = false
    const unsupportedAdapter: LiveKitAudioAdapter = {
      canSelectAudioOutput: false,
      isSframeSupported: vi.fn(async () => false),
      setSframeEncryptionKey: vi.fn(async () => false),
      requestMicrophonePermission: vi.fn(async () => {}),
      connectAudioOnly: vi.fn(async () => {
        micEnabledDuringConnect = true
      }),
      setMuted: vi.fn(async () => false),
      listAudioOutputDevices: vi.fn(async () => []),
      selectAudioOutputDevice: vi.fn(async () => {}),
      unlockAudioPlayback: vi.fn(async () => {}),
      disconnect: vi.fn(async () => {}),
    }

    const mockCallApi = {
      ...backendApi,
      isConfigured: true,
      getWsTicket: vi.fn(async () => ({ ticket: 't', expires_in: 60 })),
      getActiveAudioCall: vi.fn(async () => ({ active_call: activeCall, active_group_calls: [] })),
      getAudioCallToken: vi.fn(async () => ({
        call: activeCall,
        livekit: {
          url: 'wss://lk.example',
          token: 'tok',
          expires_in: 90,
          media_mode: 'audio_only' as const,
          audio_only: true as const,
          encryption_mode: 'sframe_e2ee_v1',
          e2ee_enabled: true,
          sframe_required: true,
        },
      })),
      endAudioCall: vi.fn(async () => ({ call: { ...activeCall, status: 'ended' as const } })),
    }

    let callCtxVal: ReturnType<typeof useCall> | null = null
    function CallHarness() {
      callCtxVal = useCall()
      return <span>{callCtxVal.uiPhase}</span>
    }

    const fakeWs1 = new FakeWs()
    const { client } = createMockSupabaseAuth(createMockSession({ id: 'u1' }))
    const firstRender = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <CallProvider
              adapter={unsupportedAdapter}
              api={mockCallApi as never}
              wsBaseUrl="http://localhost:8000"
              createWebSocket={() => fakeWs1}
            >
              <CallHarness />
            </CallProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(fakeWs1.onopen).not.toBeNull())
    act(() => {
      fakeWs1.triggerOpen()
      fakeWs1.triggerServer({ type: 'auth.ready' })
    })

    await waitFor(() => expect(callCtxVal?.uiPhase).toBe('failed'))
    expect(micEnabledDuringConnect).toBe(false)
    expect(mockCallApi.endAudioCall).toHaveBeenCalled()
    firstRender.unmount()

    // Now test pre-key installation + 409 CAS loser fallback to winner key
    const winnerKey = new Uint8Array(32).fill(7)
    const supportedAdapter: LiveKitAudioAdapter = {
      canSelectAudioOutput: false,
      isSframeSupported: vi.fn(async () => true),
      setSframeEncryptionKey: vi.fn(async () => true),
      requestMicrophonePermission: vi.fn(async () => {}),
      connectAudioOnly: vi.fn(async (_u, _t, cb, opts) => {
        callOrder.push(opts?.initialSframeKey ? 'prekeyed_before_mic' : 'missing_key')
        expect(opts?.requireSframe).toBe(true)
        expect(opts?.initialSframeKey).toBeInstanceOf(Uint8Array)
        cb.onConnected()
      }),
      setMuted: vi.fn(async () => false),
      listAudioOutputDevices: vi.fn(async () => []),
      selectAudioOutputDevice: vi.fn(async () => {}),
      unlockAudioPlayback: vi.fn(async () => {}),
      disconnect: vi.fn(async () => {}),
    }

    const e2eeRaceMock: Partial<E2eeContextValue> = {
      isReady: true,
      deviceIdentity: {
        authUserId: 'u1',
        deviceId: 'dev-1',
        deviceLabel: 'Web',
        ciphersuite: MLS_CIPHERSUITE,
        keyVersion: 1,
        trustState: 'active',
        fingerprintSha256: 'a'.repeat(64),
        keys: {
          ciphersuite: MLS_CIPHERSUITE,
          signingPublicKeyB64: 'x',
          signingPrivateKeyB64: 'y',
          identityPublicKeyB64: 'z',
          identityPrivateKeyB64: 'w',
        },
      },
      fetchAndUnwrapCallSframeKey: vi
        .fn()
        .mockResolvedValueOnce(null)
        .mockResolvedValueOnce({ rawKey: winnerKey, keyEpoch: 1 }),
      distributeCallSframeKey: vi.fn(async () => {
        throw new ApiClientError('conflict', 'Epoch race lost', 409)
      }),
    }

    const fakeWs2 = new FakeWs()
    const { E2eeContext } = await import('../modules/e2ee/e2eeContextDef')
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeContext.Provider value={e2eeRaceMock as E2eeContextValue}>
              <CallProvider
                adapter={supportedAdapter}
                api={mockCallApi as never}
                wsBaseUrl="http://localhost:8000"
                createWebSocket={() => fakeWs2}
              >
                <CallHarness />
              </CallProvider>
            </E2eeContext.Provider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(fakeWs2.onopen).not.toBeNull())
    act(() => {
      fakeWs2.triggerOpen()
      fakeWs2.triggerServer({ type: 'auth.ready' })
    })

    await waitFor(() => expect(callOrder).toEqual(['prekeyed_before_mic']))
  })

  it('F-07 & F-08: preserves IDB across transient getDevices() 503 failure & wipes IDB on explicit signOut', async () => {
    const userA = 'dddddddd-dddd-4ddd-8ddd-dddddddddddd'
    let failDevices = false
    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => {
        if (failDevices) {
          throw new ApiClientError('service_unavailable', 'Transient backend 503', 503)
        }
        return { results: [], count: 0, next: null, previous: null }
      }),
      registerE2eeDevice: vi.fn(async (p) => ({
        device_id: p.device_id ?? 'dev-x',
        device_label: p.device_label ?? 'Primary',
        platform: 'web' as const,
        ciphersuite: MLS_CIPHERSUITE,
        trust_state: 'active' as const,
        key_version: 1,
        identity_fingerprint_sha256: 'e'.repeat(64),
        available_key_packages: 25,
        needs_approval_from_existing_device: false,
      })),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
    }

    let authRef: ReturnType<typeof useAuth> | null = null
    let e2eeRef: ReturnType<typeof useE2ee> | null = null
    function CombinedHarness() {
      authRef = useAuth()
      e2eeRef = useE2ee()
      return <span>{e2eeRef.isReady ? 'ready' : 'pending'}</span>
    }

    const { client } = createMockSupabaseAuth(createMockSession({ id: userA }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={userA}>
              <CombinedHarness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(e2eeRef?.isReady).toBe(true))
    const storedBefore = await loadDeviceRecord(userA)
    expect(storedBefore).not.toBeNull()

    // F-07: Transient 503 on refresh must NOT wipe or re-register local keys
    failDevices = true
    await expect(e2eeRef!.refreshDeviceStatus()).rejects.toThrow()
    expect(mockApi.registerE2eeDevice).toHaveBeenCalledTimes(1)
    expect(await loadDeviceRecord(userA)).not.toBeNull()

    // F-08: Explicit signOut clears local E2EE keys immediately
    await savePeerPin({
      peerKey: 'direct:c1',
      fingerprintSha256: 'f'.repeat(64),
      safetyNumber60: '1'.repeat(60),
      verifiedAt: null,
    })
    await act(async () => {
      await authRef!.signOut('local')
    })
    expect(await loadDeviceRecord(userA)).toBeNull()
    expect(await loadPeerPin('direct:c1')).toBeNull()
    expect(await loadMlsSessionRecord('direct_conversation:c1')).toBeNull()
  })

  it(
    'F-09 & F-11: EXIF sanitization fails closed on corrupted raster & backup requires >=600k iterations and rejects tampering',
    async () => {
      // Corrupted JPEG cannot fall back to uploading raw unstripped file bytes
      const corruptJpg = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0x00, 0x11])], {
        type: 'image/jpeg',
      })
      const OrigImage = globalThis.Image
      class FailingImage {
        onload: (() => void) | null = null
        onerror: (() => void) | null = null
        set src(_v: string) {
          queueMicrotask(() => this.onerror?.())
        }
      }
      vi.stubGlobal('Image', FailingImage as unknown as typeof Image)
      try {
        await expect(
          encryptAttachmentClientSide({
            file: corruptJpg,
            filename: 'corrupt.jpg',
            mimeType: 'image/jpeg',
          }),
        ).rejects.toThrow(/EXIF|Image decode/i)
      } finally {
        vi.stubGlobal('Image', OrigImage)
      }

      // Unconfirmed animated GIF fails closed
      const gifBlob = new Blob([new TextEncoder().encode('GIF89a...')], { type: 'image/gif' })
      await expect(
        encryptAttachmentClientSide({
          file: gifBlob,
          filename: 'anim.gif',
          mimeType: 'image/gif',
        }),
      ).rejects.toThrow(/GIF/i)

      // Confirmed GIF explicitly records exifStripped: false accurately
      const optInGif = await encryptAttachmentClientSide({
        file: gifBlob,
        filename: 'anim.gif',
        mimeType: 'image/gif',
        allowUnstrippedAnimatedGif: true,
      })
      expect(optInGif.exifStripped).toBe(false)

      // Backup forces minimum 600,000 iterations even if lower requested, and rejects tampered ciphertext
      const encBackup = await encryptZeroKnowledgeKeyBackup({
        passphrase: 'very-strong-test-passphrase-12',
        backupPayload: { k: 'secret' },
        iterations: 1000,
      })
      expect(encBackup.kdf_iterations).toBe(600_000)
      await expect(
        decryptZeroKnowledgeKeyBackup({
          passphrase: 'wrong-passphrase-value-12',
          backup: { ...encBackup, wrapping_alg: 'PBKDF2-SHA256-AES-256-GCM', updated_at: '' },
        }),
      ).rejects.toThrow()
    },
    20_000,
  )

  it('F-10: routes oversized E2EE WS payloads cleanly via REST fallback & recovers WS payload_too_large without stuck sending bubble', async () => {
    const convId = 'conv-ws-fallback-1'
    const fakeWs = new FakeWs()
    const mockConv: DirectConversationDto = {
      id: convId,
      status: 'active',
      e2ee_enabled: false,
      current_mls_epoch: 0,
      mls_rekey_required: false,
      self_participant_id: 'p-self',
      peer_participant_id: 'p-peer',
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
      last_seq: 0,
      last_read_seq: 0,
      last_delivered_seq: 0,
      unread_count: 0,
      is_pinned: false,
      pinned_at: null,
      is_archived: false,
      archived_at: null,
      muted_until: null,
      peer_display_name: 'Aarav',
      last_message: null,
      last_message_at: null,
    }
    const restMessages: DirectMessageDto[] = []
    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getWsTicket: vi.fn(async () => ({ ticket: 'ws-t', expires_in: 60 })),
      getConversations: vi.fn(async () => ({ results: [mockConv], count: 1, next: null, previous: null })),
      getConversationMessages: vi.fn(async () => ({
        conversation_id: convId,
        last_seq: 0,
        self_last_read_seq: 0,
        has_more: false,
        messages: [],
      })),
      sendMessageRest: vi.fn(async (_cid, payload) => {
        const msg: DirectMessageDto = {
          id: `rest-${restMessages.length + 1}`,
          conversation_id: convId,
          seq_num: restMessages.length + 1,
          client_message_id: payload.client_message_id ?? 'cmid',
          sender_participant_id: 'p-self',
          sender_display_name: 'You',
          is_from_self: true,
          message_type: 'text',
          content: payload.content,
          encryption_version: 0,
          is_encrypted: false,
          reply_to: null,
          is_forwarded: false,
          is_edited: false,
          edited_at: null,
          is_deleted: false,
          deleted_at: null,
          attachments: [],
          reactions: [],
          status: 'sent',
          delivered_at: null,
          seen_at: null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
        }
        restMessages.push(msg)
        return msg
      }),
    }

    const { client } = createMockSupabaseAuth(createMockSession({ id: 'u1' }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <MemoryRouter initialEntries={[`/chats?conv=${convId}`]}>
              <ChatsWorkspacePage
                api={mockApi as never}
                wsBaseUrl="http://localhost:8000"
                createWebSocket={() => fakeWs}
              />
            </MemoryRouter>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(screen.getAllByText('Aarav').length).toBeGreaterThanOrEqual(1))
    await waitFor(() => expect(fakeWs.onopen).not.toBeNull())
    act(() => {
      fakeWs.triggerOpen()
      fakeWs.triggerServer({ type: 'auth.ready' })
      fakeWs.triggerServer({
        type: 'connection.ready',
        protocol_version: 1,
        conversations: [mockConv],
      })
    })

    // Normal message goes over WS, then server replies payload_too_large -> recovered via REST
    const input = await screen.findByPlaceholderText('Message Aarav')
    fireEvent.change(input, { target: { value: 'Recover me cleanly' } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() =>
      expect(fakeWs.sentFrames.some((f) => f.type === 'message.send')).toBe(true),
    )
    const sentWs = fakeWs.sentFrames.find((f) => f.type === 'message.send')!
    act(() => {
      fakeWs.triggerServer({
        type: 'error',
        code: 'payload_too_large',
        message: 'Frame exceeds limit',
        client_message_id: String(sentWs.client_message_id),
      })
    })

    await waitFor(() => expect(mockApi.sendMessageRest).toHaveBeenCalledTimes(1))

    // Frame >= 12 KB goes straight to REST without attempting WebSocket send
    const hugeMsg = 'x'.repeat(13_000)
    const prevWsSendCount = fakeWs.sentFrames.filter((f) => f.type === 'message.send').length
    fireEvent.change(input, { target: { value: hugeMsg } })
    fireEvent.click(screen.getByRole('button', { name: 'Send message' }))

    await waitFor(() => expect(mockApi.sendMessageRest).toHaveBeenCalledTimes(2))
    expect(fakeWs.sentFrames.filter((f) => f.type === 'message.send').length).toBe(prevWsSendCount)
  })

  it('F-12 & F-15: verifies device endorsement chain cryptography & Group SecurityDetailsDrawer per-member safety verification', async () => {
    const devA = (
      await generateDeviceIdentityRecord({
        authUserId: 'uid-owner',
        deviceId: 'dev-owner-1',
        deviceLabel: 'Owner',
      })
    ).record
    const devB = (
      await generateDeviceIdentityRecord({
        authUserId: 'uid-owner',
        deviceId: 'dev-owner-2',
        deviceLabel: 'Owner Laptop',
      })
    ).record

    const { signDeviceEndorsement } = await import('../modules/e2ee/mlsEngine')
    const sig = await signDeviceEndorsement({
      approvingDevice: devA,
      targetDeviceId: devB.deviceId,
      targetSigningPublicKeyB64: devB.signingPublicKeyB64,
      targetIdentityPublicKeyB64: devB.identityPublicKeyB64,
      targetKeyVersion: 1,
    })
    expect(
      await verifyDeviceEndorsement({
        authUserId: 'uid-owner',
        approvingDeviceId: devA.deviceId,
        approvingSigningPublicKeyB64: devA.signingPublicKeyB64,
        targetDeviceId: devB.deviceId,
        targetSigningPublicKeyB64: devB.signingPublicKeyB64,
        targetIdentityPublicKeyB64: devB.identityPublicKeyB64,
        targetKeyVersion: 1,
        endorsementSignatureB64: sig,
      }),
    ).toBe(true)

    const verifyMemberFn = vi.fn(async () => {})
    const fpSelf = await computeDeviceFingerprintHex(
      devA.signingPublicKeyB64,
      devA.identityPublicKeyB64,
    )
    const fpPeer = await computeDeviceFingerprintHex(
      devB.signingPublicKeyB64,
      devB.identityPublicKeyB64,
    )

    render(
      <SecurityDetailsDrawer
        isOpen={true}
        onClose={() => {}}
        targetType="group"
        targetId="grp-verify-1"
        targetName="Security Team"
        groupStatus={{
          group_id: 'grp-verify-1',
          e2ee_enabled: true,
          current_key_epoch: 1,
          current_mls_epoch: 1,
          mls_rekey_required: false,
          encryption_status: 'encrypted',
          identity_changed_members: [],
          devices: [
            {
              device_id: devA.deviceId,
              display_name: 'You',
              is_self_device: true,
              platform: 'web',
              ciphersuite: MLS_CIPHERSUITE,
              signing_public_key_b64: devA.signingPublicKeyB64,
              identity_public_key_b64: devA.identityPublicKeyB64,
              identity_fingerprint_sha256: fpSelf,
              key_version: 1,
            },
            {
              device_id: devB.deviceId,
              display_name: 'Kiran',
              member_tag: 'tag-kiran-1',
              is_self_device: false,
              platform: 'web',
              ciphersuite: MLS_CIPHERSUITE,
              signing_public_key_b64: devB.signingPublicKeyB64,
              identity_public_key_b64: devB.identityPublicKeyB64,
              identity_fingerprint_sha256: fpPeer,
              key_version: 1,
            },
          ],
        }}
        onVerifyGroupMember={verifyMemberFn}
      />,
    )

    await waitFor(() =>
      expect(screen.getByText('Group Member Safety Verification')).toBeInTheDocument(),
    )
    expect(screen.getAllByText('Kiran').length).toBeGreaterThanOrEqual(1)
    const verifyBtn = screen.getByRole('button', { name: 'Verify Kiran' })
    fireEvent.click(verifyBtn)
    await waitFor(() => expect(verifyMemberFn).toHaveBeenCalledTimes(1))
  })

  it('F-05: rejects tampered epoch_credentials snapshots and skipped commit epochs in catch-up', async () => {
    const uidA = '10101010-1010-4010-8010-101010101010'
    const uidB = '20202020-2020-4020-8020-202020202020'
    const devA = 'aaaaaaaa-1111-4111-8111-111111111111'
    const devB = 'bbbbbbbb-2222-4222-8222-222222222222'
    const devBRogue = 'cccccccc-3333-4333-8333-333333333333'
    const convId = 'conv-f05-adv-1'

    const genB = await generateDeviceIdentityRecord({ authUserId: uidB, deviceId: devB, deviceLabel: 'B' })
    const genRogue = await generateDeviceIdentityRecord({
      authUserId: uidB,
      deviceId: devBRogue,
      deviceLabel: 'Rogue',
    })
    const kpsB = await generateKeyPackageBatch(genB.record, 4)

    let registeredRec: {
      signing_public_key_b64: string
      identity_public_key_b64: string
      proof_signature_b64: string
      device_id?: string
    } | null = null
    let actualDevA = devA

    let sendGap = false
    const bundleB: E2eeDeviceBundleDto = {
      device_id: devB,
      owner_role: 'peer',
      platform: 'web',
      ciphersuite: MLS_CIPHERSUITE,
      signing_public_key_b64: genB.record.signingPublicKeyB64,
      identity_public_key_b64: genB.record.identityPublicKeyB64,
      identity_fingerprint_sha256: await computeDeviceFingerprintHex(
        genB.record.signingPublicKeyB64,
        genB.record.identityPublicKeyB64,
      ),
      key_version: 1,
      key_package_b64: kpsB[0]!.publicPackageB64,
      key_package_hash: kpsB[0]!.packageHashHex,
    }

    const buildMockStatus = async (
      epoch: number,
      extraDevs: E2eeDeviceBundleDto[] = [],
    ): Promise<ConversationE2eeStatusDto> => ({
      conversation_id: convId,
      e2ee_enabled: epoch >= 1,
      current_mls_epoch: epoch,
      mls_rekey_required: false,
      encryption_status: epoch >= 1 ? 'encrypted' : 'setup_incomplete',
      verification: {
        verification_state: 'unverified',
        identity_changed: false,
        peer_verified: false,
        account_fingerprint_sha256: bundleB.identity_fingerprint_sha256,
        self_account_fingerprint_sha256: 'a'.repeat(64),
        safety_number_60: '',
        qr_payload: '',
        verified_at: null,
      },
      devices: [
        {
          device_id: actualDevA,
          owner_role: 'self',
          platform: 'web',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: registeredRec?.signing_public_key_b64 ?? '',
          identity_public_key_b64: registeredRec?.identity_public_key_b64 ?? '',
          identity_fingerprint_sha256: registeredRec
            ? await computeDeviceFingerprintHex(
                registeredRec.signing_public_key_b64,
                registeredRec.identity_public_key_b64,
              )
            : '',
          key_version: 1,
        },
        bundleB,
        ...extraDevs,
      ],
    })

    let fakeEpoch = 0
    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => ({ results: [], count: 0, next: null, previous: null })),
      registerE2eeDevice: vi.fn(async (p) => {
        registeredRec = p
        if (p.device_id) actualDevA = p.device_id
        return {
          device_id: p.device_id ?? devA,
          device_label: p.device_label ?? 'A',
          platform: 'web' as const,
          ciphersuite: MLS_CIPHERSUITE,
          trust_state: 'active' as const,
          key_version: 1,
          identity_fingerprint_sha256: await computeDeviceFingerprintHex(
            p.signing_public_key_b64,
            p.identity_public_key_b64,
          ),
          available_key_packages: 25,
          needs_approval_from_existing_device: false,
        }
      }),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
      getConversationE2eeStatus: vi.fn(async () => buildMockStatus(fakeEpoch)),
      claimConversationE2eeBundles: vi.fn(async () => buildMockStatus(fakeEpoch)),
      commitMlsEpoch: vi.fn(async (p) => {
        fakeEpoch = p.expected_epoch + 1
        return {
          commit: {
            id: `c-${fakeEpoch}`,
            target_type: p.target_type,
            target_id: p.target_id,
            epoch: fakeEpoch,
            membership_epoch: 1,
            commit_kind: p.commit_kind,
            sender_device_id: devA,
            commit_b64: p.commit_b64,
            ratchet_tree_b64: p.ratchet_tree_b64 ?? '',
            created_at: new Date().toISOString(),
          },
          welcomes_count: p.welcomes?.length ?? 0,
        }
      }),
      listMlsCommits: vi.fn(async () => ({
        target_type: 'direct_conversation' as const,
        target_id: convId,
        current_mls_epoch: 3,
        mls_rekey_required: false,
        commits: sendGap
          ? [
              {
                id: 'gap-ep-3',
                target_type: 'direct_conversation' as const,
                target_id: convId,
                epoch: 3,
                membership_epoch: 1,
                commit_kind: 'update',
                sender_device_id: devA,
                commit_b64: 'AAAA',
                ratchet_tree_b64: '',
                created_at: new Date().toISOString(),
              },
            ]
          : [
              {
                id: 'tamper-ep-2',
                target_type: 'direct_conversation' as const,
                target_id: convId,
                epoch: 2,
                membership_epoch: 1,
                commit_kind: 'update',
                sender_device_id: devA,
                commit_b64: 'AAAA',
                ratchet_tree_b64: '',
                epoch_credentials: [
                  {
                    device_id: devB,
                    signing_public_key_b64: genRogue.record.signingPublicKeyB64,
                    key_version: 2,
                  },
                ],
                created_at: new Date().toISOString(),
              },
            ],
      })),
    }

    let e2eeRef: ReturnType<typeof useE2ee> | null = null
    function Harness() {
      e2eeRef = useE2ee()
      return null
    }
    const { client } = createMockSupabaseAuth(createMockSession({ id: uidA }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={uidA}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(e2eeRef?.isReady).toBe(true))
    await e2eeRef!.initializeOrRekeyConversation(convId)
    fakeEpoch = 2

    // Tampered epoch_credentials without PoP/matching tree key MUST be rejected
    await expect(e2eeRef!.getConversationStatus(convId, true)).rejects.toThrow(
      /Conflicting historical credential/,
    )

    // Sequence gap (epoch 3 without epoch 2) MUST be rejected
    sendGap = true
    fakeEpoch = 3
    await expect(e2eeRef!.getConversationStatus(convId, true)).rejects.toThrow(
      /sequence gap detected/,
    )
  })

  it('F-07 & F-10: rekey 409 converges and invalidates stale outbox ciphertext cache across epoch advance', async () => {
    const uidA = '30303030-3030-4030-8030-303030303030'
    const uidB = '40404040-4040-4040-8040-404040404040'
    const devA = 'aaaaaaaa-4444-4444-8444-444444444444'
    const devB = 'bbbbbbbb-5555-4555-8555-555555555555'
    const convId = 'conv-f10-epoch-1'

    const genB = await generateDeviceIdentityRecord({ authUserId: uidB, deviceId: devB, deviceLabel: 'B' })
    const kpsB = await generateKeyPackageBatch(genB.record, 5)
    let regSelfPayload: { signing_public_key_b64: string; identity_public_key_b64: string } | null = null
    let serverEpoch = 0
    let serverRekeyReq = false
    let inject409Once = false

    const mkStatus = async (ep: number, rekeyReq: boolean): Promise<ConversationE2eeStatusDto> => ({
      conversation_id: convId,
      e2ee_enabled: ep >= 1,
      current_mls_epoch: ep,
      mls_rekey_required: rekeyReq,
      encryption_status: rekeyReq ? 'rekey_required' : ep >= 1 ? 'encrypted' : 'setup_incomplete',
      verification: {
        verification_state: 'verified',
        identity_changed: false,
        peer_verified: true,
        account_fingerprint_sha256: await computeDeviceFingerprintHex(
          genB.record.signingPublicKeyB64,
          genB.record.identityPublicKeyB64,
        ),
        self_account_fingerprint_sha256: 'a'.repeat(64),
        safety_number_60: '',
        qr_payload: '',
        verified_at: new Date().toISOString(),
      },
      devices: [
        {
          device_id: devADeviceId,
          owner_role: 'self',
          platform: 'web',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: regSelfPayload?.signing_public_key_b64 ?? '',
          identity_public_key_b64: regSelfPayload?.identity_public_key_b64 ?? '',
          identity_fingerprint_sha256: regSelfPayload
            ? await computeDeviceFingerprintHex(
                regSelfPayload.signing_public_key_b64,
                regSelfPayload.identity_public_key_b64,
              )
            : '',
          key_version: 1,
        },
        {
          device_id: devB,
          owner_role: 'peer',
          platform: 'web',
          ciphersuite: MLS_CIPHERSUITE,
          signing_public_key_b64: genB.record.signingPublicKeyB64,
          identity_public_key_b64: genB.record.identityPublicKeyB64,
          identity_fingerprint_sha256: await computeDeviceFingerprintHex(
            genB.record.signingPublicKeyB64,
            genB.record.identityPublicKeyB64,
          ),
          key_version: 1,
          key_package_b64: kpsB[0]!.publicPackageB64,
          key_package_hash: kpsB[0]!.packageHashHex,
        },
      ],
    })

    let devBStateB64: string | null = null
    let devADeviceId = devA
    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => ({ results: [], count: 0, next: null, previous: null })),
      registerE2eeDevice: vi.fn(async (p) => {
        regSelfPayload = p
        if (p.device_id) devADeviceId = p.device_id
        return {
          device_id: p.device_id ?? devA,
          device_label: 'A',
          platform: 'web' as const,
          ciphersuite: MLS_CIPHERSUITE,
          trust_state: 'active' as const,
          key_version: 1,
          identity_fingerprint_sha256: await computeDeviceFingerprintHex(
            p.signing_public_key_b64,
            p.identity_public_key_b64,
          ),
          available_key_packages: 25,
          needs_approval_from_existing_device: false,
        }
      }),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
      getConversationE2eeStatus: vi.fn(async () => {
        const st = await mkStatus(serverEpoch, serverRekeyReq)
        st.devices[0]!.device_id = devADeviceId
        return st
      }),
      claimConversationE2eeBundles: vi.fn(async () => {
        const st = await mkStatus(serverEpoch, serverRekeyReq)
        st.devices[0]!.device_id = devADeviceId
        return st
      }),
      commitMlsEpoch: vi.fn(async (p) => {
        if (inject409Once) {
          inject409Once = false
          const stNow = await mkStatus(serverEpoch, false)
          stNow.devices[0]!.device_id = devADeviceId
          const winnerCommit = await buildRekeyMlsCommit({
            stateB64: devBStateB64!,
            selfDevice: genB.record,
            deviceBundles: stNow.devices,
          })
          serverEpoch = winnerCommit.epoch
          serverRekeyReq = false
          throw new ApiClientError('conflict', 'Concurrent epoch advance', 409, {
            missed_commits: [
              {
                id: 'c-winner-2',
                target_type: p.target_type,
                target_id: p.target_id,
                epoch: winnerCommit.epoch,
                membership_epoch: 1,
                commit_kind: winnerCommit.commitKind,
                sender_device_id: devB,
                commit_b64: winnerCommit.commitB64,
                ratchet_tree_b64: '',
                created_at: new Date().toISOString(),
              },
            ],
          })
        }
        serverEpoch = p.expected_epoch + 1
        serverRekeyReq = false
        if (p.expected_epoch === 0 && p.welcomes?.length) {
          const stInit = await mkStatus(1, false)
          stInit.devices[0]!.device_id = devADeviceId
          const joined = await joinMlsSessionFromWelcome({
            welcomeB64: p.welcomes[0]!.welcome_b64,
            candidateKeyPackages: kpsB,
            deviceBundles: stInit.devices,
          })
          devBStateB64 = joined.stateB64
        }
        return {
          commit: {
            id: `c-${serverEpoch}`,
            target_type: p.target_type,
            target_id: p.target_id,
            epoch: serverEpoch,
            membership_epoch: 1,
            commit_kind: p.commit_kind,
            sender_device_id: devADeviceId,
            commit_b64: p.commit_b64,
            ratchet_tree_b64: '',
            created_at: new Date().toISOString(),
          },
          welcomes_count: p.welcomes?.length ?? 0,
        }
      }),
    }

    let e2eeRef: ReturnType<typeof useE2ee> | null = null
    function Harness() {
      e2eeRef = useE2ee()
      return null
    }
    const { client } = createMockSupabaseAuth(createMockSession({ id: uidA }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={uidA}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(e2eeRef?.isReady).toBe(true))
    await e2eeRef!.initializeOrRekeyConversation(convId)

    // Encrypt client_message_id='cid-epoch-1' at epoch 1
    const firstEnc = await e2eeRef!.encryptConversationPayload(
      convId,
      { v: 1, text: 'Secret under epoch 1' },
      'cid-epoch-1',
    )
    expect(firstEnc.mls_epoch).toBe(1)

    // Simulate epoch advance via 409 conflict recovery while retaining same client_message_id
    inject409Once = true
    serverRekeyReq = true
    const rekeyed = await e2eeRef!.initializeOrRekeyConversation(convId)
    expect(rekeyed?.current_mls_epoch).toBe(2)

    const secondEnc = await e2eeRef!.encryptConversationPayload(
      convId,
      { v: 1, text: 'Secret under epoch 1' },
      'cid-epoch-1',
    )
    // CRITICAL F-10 proof: cache MUST NOT return stale epoch-1 ciphertext!
    expect(secondEnc.mls_epoch).toBe(2)
    expect(secondEnc.ciphertext_b64).not.toBe(firstEnc.ciphertext_b64)
  })

  it('F-08, F-11 & F-12: wipes all local secrets on account switch, rejects corrupt/weak backups & unauthenticated provision envelopes', async () => {
    const uidA = '50505050-5050-4050-8050-505050505050'
    const uidB = '60606060-6060-4060-8060-606060606060'
    const approverDev = 'aaaaaaaa-6666-4666-8666-666666666666'
    const targetDev = 'bbbbbbbb-7777-4777-8777-777777777777'

    const genApprover = await generateDeviceIdentityRecord({
      authUserId: uidA,
      deviceId: approverDev,
      deviceLabel: 'Approver',
    })
    let backupOnServer: {
      wrapping_alg: string
      kdf_salt_b64: string
      kdf_iterations: number
      nonce_b64: string
      ciphertext_b64: string
      backup_version: number
      updated_at: string
    } | null = null
    let provisionMode: 'none' | 'tampered' | 'valid' = 'none'
    const genTarget = await generateDeviceIdentityRecord({
      authUserId: uidA,
      deviceId: targetDev,
      deviceLabel: 'Target',
    })
    const hpkeSealed = await sealHpkeEnvelope({
      recipientIdentityPublicKeyB64: genTarget.record.identityPublicKeyB64,
      plaintextBytes: new TextEncoder().encode(
        JSON.stringify({
          v: 1,
          pins: [
            {
              peerKey: 'direct:spoof',
              fingerprintSha256: 'c'.repeat(64),
              safetyNumber60: '1'.repeat(60),
              verifiedAt: '2026-01-01T00:00:00Z',
            },
          ],
        }),
      ),
      aadString: `pmp-prov:${approverDev}:${targetDev}`,
    })
    const validProvSig = await signProvisionEnvelope({
      approvingDevice: genApprover.record,
      targetDeviceId: targetDev,
      ephemeralPublicKeyB64: hpkeSealed.encB64,
      ciphertextB64: hpkeSealed.ctB64,
      nonceB64: '',
    })

    let registeredSelfDev: {
      id: string
      signingPub: string
    } | null = null
    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => ({
        results: [
          {
            id: approverDev,
            device_label: 'Approver',
            platform: 'web' as const,
            created_at: new Date().toISOString(),
            last_active_at: new Date().toISOString(),
            revoked_at: null,
            e2ee_trust_state: 'active' as const,
            e2ee_signing_public_key_b64: genApprover.record.signingPublicKeyB64,
          },
          ...(registeredSelfDev
            ? [
                {
                  id: registeredSelfDev.id,
                  device_label: 'Primary',
                  platform: 'web' as const,
                  created_at: new Date().toISOString(),
                  last_active_at: new Date().toISOString(),
                  revoked_at: null,
                  e2ee_trust_state: 'active' as const,
                  e2ee_signing_public_key_b64: registeredSelfDev.signingPub,
                },
              ]
            : []),
        ],
        count: registeredSelfDev ? 2 : 1,
        next: null,
        previous: null,
      })),
      registerE2eeDevice: vi.fn(async (p) => {
        registeredSelfDev = {
          id: p.device_id ?? targetDev,
          signingPub: p.signing_public_key_b64,
        }
        return {
          device_id: p.device_id ?? targetDev,
          device_label: p.device_label ?? 'Primary',
          platform: 'web' as const,
          ciphersuite: MLS_CIPHERSUITE,
          trust_state: 'active' as const,
          key_version: 1,
          identity_fingerprint_sha256: await computeDeviceFingerprintHex(
            p.signing_public_key_b64,
            p.identity_public_key_b64,
          ),
          available_key_packages: 25,
          needs_approval_from_existing_device: false,
        }
      }),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
      putEncryptedKeyBackup: vi.fn(async (b) => {
        const stored = {
          wrapping_alg: 'PBKDF2-SHA256-AES-256-GCM',
          ...b,
          updated_at: new Date().toISOString(),
        }
        backupOnServer = stored
        return {
          wrapping_alg: stored.wrapping_alg,
          kdf_iterations: b.kdf_iterations,
          backup_version: b.backup_version,
          updated_at: stored.updated_at,
        }
      }),
      getEncryptedKeyBackup: vi.fn(async () => ({ backup: backupOnServer })),
      consumeE2eeProvisionEnvelope: vi.fn(async (devId: string) => ({
        provision:
          provisionMode === 'none'
            ? null
            : provisionMode === 'tampered'
              ? {
                  id: 'prov-1',
                  approving_device_id: approverDev,
                  target_device_id: devId,
                  ephemeral_public_key_b64: hpkeSealed.encB64,
                  nonce_b64: '',
                  ciphertext_b64: hpkeSealed.ctB64,
                  signature_b64: '', // Missing / tampered signature MUST fail
                  created_at: new Date().toISOString(),
                }
              : {
                  id: 'prov-2',
                  approving_device_id: approverDev,
                  target_device_id: devId,
                  ephemeral_public_key_b64: hpkeSealed.encB64,
                  nonce_b64: '',
                  ciphertext_b64: hpkeSealed.ctB64,
                  signature_b64: validProvSig,
                  created_at: new Date().toISOString(),
                },
      })),
    }

    let e2eeRef: ReturnType<typeof useE2ee> | null = null
    function Harness() {
      e2eeRef = useE2ee()
      return <span>{e2eeRef.deviceIdentity?.authUserId ?? 'none'}</span>
    }

    const { client, emitAuthChange } = createMockSupabaseAuth(createMockSession({ id: uidA }))
    const { rerender } = render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={uidA}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(e2eeRef?.isReady).toBe(true))
    await savePeerPin({
      peerKey: 'direct:secret-pin',
      fingerprintSha256: 'a'.repeat(64),
      safetyNumber60: '1'.repeat(60),
      verifiedAt: '2026-01-01T00:00:00Z',
    })
    await saveDecryptedMessageCache('msg:userA:1', { v: 1, text: 'User A secret plaintext' })

    // F-11: corrupt v2 backup without mlsSessions array MUST be rejected
    const corruptEnc = await encryptZeroKnowledgeKeyBackup({
      passphrase: 'strong-backup-passphrase-123',
      backupPayload: {
        v: 2,
        authUserId: uidA,
        deviceId: targetDev,
        keys: e2eeRef!.deviceIdentity!.keys,
        keyVersion: 1,
        // intentionally omit mlsSessions
      },
    })
    backupOnServer = {
      wrapping_alg: 'PBKDF2-SHA256-AES-256-GCM',
      ...corruptEnc,
      backup_version: 2,
      updated_at: new Date().toISOString(),
    }
    await expect(
      e2eeRef!.restoreEncryptedBackup('strong-backup-passphrase-123'),
    ).rejects.toThrow(/incomplete or corrupted/)

    // F-11: real v2 backup export & restore preserves MLS session integrity
    const sessBuilt = await buildInitialMlsSessionCommit({
      targetKey: 'direct_conversation:conv-bk-v2',
      selfDevice: {
        authUserId: uidA,
        deviceId: e2eeRef!.deviceIdentity!.deviceId,
        deviceLabel: e2eeRef!.deviceIdentity!.deviceLabel,
        ciphersuite: MLS_CIPHERSUITE,
        keyVersion: 1,
        signingPublicKeyB64: e2eeRef!.deviceIdentity!.keys.signingPublicKeyB64,
        signingPrivateKeyB64: e2eeRef!.deviceIdentity!.keys.signingPrivateKeyB64,
        identityPublicKeyB64: e2eeRef!.deviceIdentity!.keys.identityPublicKeyB64,
        identityPrivateKeyB64: e2eeRef!.deviceIdentity!.keys.identityPrivateKeyB64,
      },
      deviceBundles: [],
    })
    await saveMlsSessionRecord({
      targetKey: 'direct_conversation:conv-bk-v2',
      epoch: sessBuilt.epoch,
      stateB64: sessBuilt.nextStateB64,
      updatedAt: new Date().toISOString(),
    })
    await e2eeRef!.uploadEncryptedBackup('strong-backup-passphrase-123', {
      includeMlsSessions: true,
    })
    expect(backupOnServer!.backup_version).toBe(2)
    const okRestore = await e2eeRef!.restoreEncryptedBackup('strong-backup-passphrase-123')
    expect(okRestore).toBe(true)
    const restoredSess = await loadMlsSessionRecord('direct_conversation:conv-bk-v2')
    expect(restoredSess?.epoch).toBe(1)
    expect(inspectMlsClientStateMetadata(restoredSess!.stateB64).groupId).toBe(
      'direct_conversation:conv-bk-v2',
    )

    // F-12: unsigned/tampered provision envelope MUST fail without importing spoofed pins
    provisionMode = 'tampered'
    await expect(e2eeRef!.refreshDeviceStatus()).rejects.toThrow(/unauthenticated/)
    expect(await loadPeerPin('direct:spoof')).toBeNull()
    provisionMode = 'none'

    // F-08: account switch uidA -> uidB directly MUST wipe ALL of uidA's IDB records
    act(() => {
      emitAuthChange('SIGNED_IN', createMockSession({ id: uidB }))
    })
    rerender(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={uidB}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )
    await waitFor(() => expect(e2eeRef?.deviceIdentity?.authUserId).toBe(uidB))
    expect(await loadDeviceRecord(uidA)).toBeNull()
    expect(await loadPeerPin('direct:secret-pin')).toBeNull()
    expect(await loadDecryptedMessageCache('msg:userA:1')).toBeNull()
  })

  it('F-15: detects server member_tag device slot re-bucketing and shows ratchet tree status in drawer', async () => {
    const uidA = '70707070-7070-4070-8070-707070707070'
    const uidB = '80808080-8080-4080-8080-808080808080'
    const devA = 'aaaaaaaa-8888-4888-8888-888888888888'
    const devB = 'bbbbbbbb-9999-4999-8999-999999999999'
    const grpId = 'grp-rebucket-1'

    const genB = await generateDeviceIdentityRecord({ authUserId: uidB, deviceId: devB, deviceLabel: 'B' })
    const fpB = await computeDeviceFingerprintHex(
      genB.record.signingPublicKeyB64,
      genB.record.identityPublicKeyB64,
    )
    let regA: { signing_public_key_b64: string; identity_public_key_b64: string } | null = null
    let tagForB = 'tag-original-b'

    const mockApi = {
      ...backendApi,
      isConfigured: true,
      getDevices: vi.fn(async () => ({ results: [], count: 0, next: null, previous: null })),
      registerE2eeDevice: vi.fn(async (p) => {
        regA = p
        return {
          device_id: p.device_id ?? devA,
          device_label: 'A',
          platform: 'web' as const,
          ciphersuite: MLS_CIPHERSUITE,
          trust_state: 'active' as const,
          key_version: 1,
          identity_fingerprint_sha256: await computeDeviceFingerprintHex(
            p.signing_public_key_b64,
            p.identity_public_key_b64,
          ),
          available_key_packages: 25,
          needs_approval_from_existing_device: false,
        }
      }),
      listPendingE2eeWelcomes: vi.fn(async () => ({ welcomes: [] })),
      getGroupE2eeStatus: vi.fn(async () => ({
        group_id: grpId,
        e2ee_enabled: true,
        current_key_epoch: 1,
        current_mls_epoch: 1,
        mls_rekey_required: false,
        encryption_status: 'encrypted' as const,
        identity_changed_members: [],
        devices: [
          {
            device_id: devA,
            display_name: 'You',
            is_self_device: true,
            ciphersuite: MLS_CIPHERSUITE,
            signing_public_key_b64: regA?.signing_public_key_b64 ?? '',
            identity_public_key_b64: regA?.identity_public_key_b64 ?? '',
            identity_fingerprint_sha256: regA
              ? await computeDeviceFingerprintHex(
                  regA.signing_public_key_b64,
                  regA.identity_public_key_b64,
                )
              : '',
            key_version: 1,
          },
          {
            device_id: devB,
            display_name: 'Kiran',
            member_tag: tagForB,
            is_self_device: false,
            ciphersuite: MLS_CIPHERSUITE,
            signing_public_key_b64: genB.record.signingPublicKeyB64,
            identity_public_key_b64: genB.record.identityPublicKeyB64,
            identity_fingerprint_sha256: fpB,
            key_version: 1,
          },
        ],
      })),
    }

    let e2eeRef: ReturnType<typeof useE2ee> | null = null
    function Harness() {
      e2eeRef = useE2ee()
      return null
    }
    const { client } = createMockSupabaseAuth(createMockSession({ id: uidA }))
    render(
      <ThemeProvider>
        <ToastProvider>
          <AuthProvider
            authClient={client}
            initialConfigStatus={{ isConfigured: true, errorMessage: null }}
          >
            <E2eeProvider api={mockApi as never} authUserIdOverride={uidA}>
              <Harness />
            </E2eeProvider>
          </AuthProvider>
        </ToastProvider>
      </ThemeProvider>,
    )

    await waitFor(() => expect(e2eeRef?.isReady).toBe(true))
    const st1 = await e2eeRef!.getGroupStatus(grpId, true)
    expect(st1?.encryption_status).toBe('encrypted')

    // Malicious server moves devB to a different member_tag without changing keys -> MUST raise identity_changed!
    tagForB = 'tag-spoofed-rebind'
    const st2 = await e2eeRef!.getGroupStatus(grpId, true)
    expect(st2?.encryption_status).toBe('identity_changed')
    expect(st2?.identity_changed_members).toContain('Kiran')

    render(
      <SecurityDetailsDrawer
        isOpen={true}
        onClose={() => {}}
        targetType="group"
        targetId={grpId}
        targetName="Team"
        groupStatus={st2}
      />,
    )
    await waitFor(() =>
      expect(screen.getByText(/opaque grouping tag/i)).toBeInTheDocument(),
    )
  })
})
