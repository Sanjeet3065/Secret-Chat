import { beforeEach, describe, expect, it } from 'vitest'
import type { E2eeDeviceBundleDto } from '../lib/apiClient'
import {
  base64ToBytes,
  clearAllE2eeLocalData,
  loadDecryptedMessageCache,
  loadDeviceRecord,
  loadMlsSessionRecord,
  loadPeerPin,
  saveDecryptedMessageCache,
  saveDeviceRecord,
  saveMlsSessionRecord,
  savePeerPin,
  savePrivateKeyPackage,
  takePrivateKeyPackage,
} from '../modules/e2ee/cryptoStore'
import {
  applyMlsCommitToState,
  buildInitialMlsSessionCommit,
  buildRekeyMlsCommit,
  computeAccountFingerprintHex,
  computeDeterministicSafetyNumber60,
  decryptAttachmentClientSide,
  decryptMlsApplicationPayload,
  decryptZeroKnowledgeKeyBackup,
  encryptAttachmentClientSide,
  encryptMlsApplicationPayload,
  encryptZeroKnowledgeKeyBackup,
  generateDeviceIdentityRecord,
  generateKeyPackageBatch,
  joinMlsSessionFromWelcome,
  MLS_CIPHERSUITE,
  openCallKeyFromDevice,
  openHpkeEnvelope,
  sealCallKeyForDevice,
  sealHpkeEnvelope,
  sha256Hex,
} from '../modules/e2ee/mlsEngine'

function toBundle(
  rec: Awaited<ReturnType<typeof generateDeviceIdentityRecord>>['record'],
  fpHex: string,
  opts?: { role?: 'self' | 'peer'; keyPackageB64?: string },
): E2eeDeviceBundleDto {
  return {
    device_id: rec.deviceId,
    owner_role: opts?.role ?? 'peer',
    display_name: rec.deviceLabel,
    device_label: rec.deviceLabel,
    is_self_device: opts?.role === 'self',
    platform: 'web',
    ciphersuite: MLS_CIPHERSUITE,
    signing_public_key_b64: rec.signingPublicKeyB64,
    identity_public_key_b64: rec.identityPublicKeyB64,
    identity_fingerprint_sha256: fpHex,
    key_version: rec.keyVersion,
    key_package_b64: opts?.keyPackageB64,
  }
}

async function deviceFingerprint(
  rec: Awaited<ReturnType<typeof generateDeviceIdentityRecord>>['record'],
): Promise<string> {
  return sha256Hex(
    new Uint8Array([
      ...new TextEncoder().encode('pmp-device-fp-v1:'),
      ...base64ToBytes(rec.signingPublicKeyB64),
      58,
      ...base64ToBytes(rec.identityPublicKeyB64),
    ]),
  )
}

describe('Phase 10 Cryptographic Vectors & E2EE Security Invariants', () => {
  beforeEach(async () => {
    await clearAllE2eeLocalData()
    window.localStorage.clear()
    window.sessionStorage.clear()
  })

  it('executes RFC 9420 MLS group lifecycle: init -> bidirectional messaging -> replay/tamper rejection -> add/remove forward secrecy & PCS', async () => {
    const aliceGen = await generateDeviceIdentityRecord({
      authUserId: 'user-alice',
      deviceId: '11111111-1111-4111-8111-111111111111',
      deviceLabel: 'Alice Laptop',
    })
    const bobGen = await generateDeviceIdentityRecord({
      authUserId: 'user-bob',
      deviceId: '22222222-2222-4222-8222-222222222222',
      deviceLabel: 'Bob Browser',
    })
    const charlieGen = await generateDeviceIdentityRecord({
      authUserId: 'user-charlie',
      deviceId: '33333333-3333-4333-8333-333333333333',
      deviceLabel: 'Charlie Tablet',
    })

    const aliceFp = await deviceFingerprint(aliceGen.record)
    const bobFp = await deviceFingerprint(bobGen.record)
    const charlieFp = await deviceFingerprint(charlieGen.record)

    const [bobKp] = await generateKeyPackageBatch(bobGen.record, 1)
    const [charlieKp] = await generateKeyPackageBatch(charlieGen.record, 1)
    expect(bobKp).toBeDefined()
    expect(charlieKp).toBeDefined()

    const initialBundles: E2eeDeviceBundleDto[] = [
      toBundle(aliceGen.record, aliceFp, { role: 'self' }),
      toBundle(bobGen.record, bobFp, { role: 'peer', keyPackageB64: bobKp!.publicPackageB64 }),
    ]

    // 1. Initialize MLS session at epoch 1
    const initCommit = await buildInitialMlsSessionCommit({
      targetKey: 'group:grp-e2ee-1',
      selfDevice: aliceGen.record,
      deviceBundles: initialBundles,
    })
    expect(initCommit.epoch).toBe(1)
    expect(initCommit.commitKind).toBe('init')
    expect(initCommit.welcomes).toHaveLength(1)

    let aliceState = initCommit.nextStateB64
    const bobWelcome = initCommit.welcomes[0]!
    const bobJoined = await joinMlsSessionFromWelcome({
      welcomeB64: bobWelcome.welcome_b64,
      ratchetTreeB64: initCommit.ratchetTreeB64,
      candidateKeyPackages: [bobKp!],
      deviceBundles: initialBundles,
    })
    expect(bobJoined.epoch).toBe(1)
    let bobState = bobJoined.stateB64

    // 2. Pinned AuthenticationService rejects forged device signing keys
    const forgedBundles = initialBundles.map((b) =>
      b.device_id === aliceGen.record.deviceId
        ? { ...b, signing_public_key_b64: charlieGen.record.signingPublicKeyB64 }
        : b,
    )
    await expect(
      joinMlsSessionFromWelcome({
        welcomeB64: bobWelcome.welcome_b64,
        candidateKeyPackages: [bobKp!],
        deviceBundles: forgedBundles,
      }),
    ).rejects.toThrow()

    // 3. Alice -> Bob encrypted message (server never sees plaintext)
    const enc1 = await encryptMlsApplicationPayload({
      stateB64: aliceState,
      payload: { v: 1, text: 'Secret payload epoch 1' },
      deviceBundles: initialBundles,
    })
    aliceState = enc1.nextStateB64
    expect(atob(enc1.ciphertextB64)).not.toContain('Secret payload epoch 1')

    const dec1 = await decryptMlsApplicationPayload({
      stateB64: bobState,
      ciphertextB64: enc1.ciphertextB64,
      deviceBundles: initialBundles,
    })
    expect(dec1.payload.text).toBe('Secret payload epoch 1')
    bobState = dec1.nextStateB64

    // 4. Replay of exact same ciphertext MUST fail due to MLS SecretTree ratchet advancement
    await expect(
      decryptMlsApplicationPayload({
        stateB64: bobState,
        ciphertextB64: enc1.ciphertextB64,
        deviceBundles: initialBundles,
      }),
    ).rejects.toThrow()

    // 5. Bidirectional reply Bob -> Alice + tampered ciphertext rejection
    const enc2 = await encryptMlsApplicationPayload({
      stateB64: bobState,
      payload: { v: 1, text: 'Ack from Bob' },
      deviceBundles: initialBundles,
    })
    bobState = enc2.nextStateB64

    const rawCipher = base64ToBytes(enc2.ciphertextB64)
    rawCipher[rawCipher.length - 5] = (rawCipher[rawCipher.length - 5] ?? 0) ^ 0xff
    const tamperedB64 = btoa(String.fromCharCode(...rawCipher))
    await expect(
      decryptMlsApplicationPayload({
        stateB64: aliceState,
        ciphertextB64: tamperedB64,
        deviceBundles: initialBundles,
      }),
    ).rejects.toThrow()

    const dec2 = await decryptMlsApplicationPayload({
      stateB64: aliceState,
      ciphertextB64: enc2.ciphertextB64,
      deviceBundles: initialBundles,
    })
    expect(dec2.payload.text).toBe('Ack from Bob')
    aliceState = dec2.nextStateB64

    // 6. Add Charlie (epoch 1 -> 2)
    const threeBundles: E2eeDeviceBundleDto[] = [
      toBundle(aliceGen.record, aliceFp, { role: 'self' }),
      toBundle(bobGen.record, bobFp, { role: 'peer' }),
      toBundle(charlieGen.record, charlieFp, {
        role: 'peer',
        keyPackageB64: charlieKp!.publicPackageB64,
      }),
    ]
    const addCommit = await buildRekeyMlsCommit({
      stateB64: aliceState,
      selfDevice: aliceGen.record,
      deviceBundles: threeBundles,
    })
    expect(addCommit.epoch).toBe(2)
    expect(addCommit.commitKind).toBe('add')
    aliceState = addCommit.nextStateB64

    const bobAfterAdd = await applyMlsCommitToState({
      stateB64: bobState,
      commitB64: addCommit.commitB64,
      deviceBundles: threeBundles,
    })
    expect(bobAfterAdd.epoch).toBe(2)
    bobState = bobAfterAdd.stateB64

    const charlieJoined = await joinMlsSessionFromWelcome({
      welcomeB64: addCommit.welcomes[0]!.welcome_b64,
      candidateKeyPackages: [charlieKp!],
      deviceBundles: threeBundles,
    })
    expect(charlieJoined.epoch).toBe(2)
    const charlieStateEpoch2 = charlieJoined.stateB64

    const encEpoch2 = await encryptMlsApplicationPayload({
      stateB64: aliceState,
      payload: { v: 1, text: 'Welcome Charlie epoch 2' },
      deviceBundles: threeBundles,
    })
    aliceState = encEpoch2.nextStateB64
    const charlieDec2 = await decryptMlsApplicationPayload({
      stateB64: charlieStateEpoch2,
      ciphertextB64: encEpoch2.ciphertextB64,
      deviceBundles: threeBundles,
    })
    expect(charlieDec2.payload.text).toBe('Welcome Charlie epoch 2')
    const bobDec2 = await decryptMlsApplicationPayload({
      stateB64: bobState,
      ciphertextB64: encEpoch2.ciphertextB64,
      deviceBundles: threeBundles,
    })
    bobState = bobDec2.nextStateB64

    // 7. Remove Charlie (epoch 2 -> 3): Post-compromise security blocks Charlie from reading epoch 3!
    const twoBundlesAfterRemove: E2eeDeviceBundleDto[] = [
      toBundle(aliceGen.record, aliceFp, { role: 'self' }),
      toBundle(bobGen.record, bobFp, { role: 'peer' }),
    ]
    const removeCommit = await buildRekeyMlsCommit({
      stateB64: aliceState,
      selfDevice: aliceGen.record,
      deviceBundles: twoBundlesAfterRemove,
    })
    expect(removeCommit.epoch).toBe(3)
    expect(removeCommit.commitKind).toBe('remove')
    aliceState = removeCommit.nextStateB64

    const bobAfterRemove = await applyMlsCommitToState({
      stateB64: bobState,
      commitB64: removeCommit.commitB64,
      deviceBundles: twoBundlesAfterRemove,
    })
    expect(bobAfterRemove.epoch).toBe(3)
    bobState = bobAfterRemove.stateB64

    const encEpoch3 = await encryptMlsApplicationPayload({
      stateB64: aliceState,
      payload: { v: 1, text: 'Post-removal confidential secret' },
      deviceBundles: twoBundlesAfterRemove,
    })
    const bobDec3 = await decryptMlsApplicationPayload({
      stateB64: bobState,
      ciphertextB64: encEpoch3.ciphertextB64,
      deviceBundles: twoBundlesAfterRemove,
    })
    expect(bobDec3.payload.text).toBe('Post-removal confidential secret')

    // Removed Charlie MUST NOT be able to decrypt epoch 3 payload
    await expect(
      decryptMlsApplicationPayload({
        stateB64: charlieDec2.nextStateB64,
        ciphertextB64: encEpoch3.ciphertextB64,
        deviceBundles: threeBundles,
      }),
    ).rejects.toThrow()
  })

  it('derives symmetric 60-digit safety numbers sensitive to device identity rotation', async () => {
    const aFp1 = await computeAccountFingerprintHex(['aa'.repeat(32)])
    const bFp1 = await computeAccountFingerprintHex(['bb'.repeat(32)])

    const snAB = await computeDeterministicSafetyNumber60({
      uidA: 'user-a',
      accountFingerprintA: aFp1,
      uidB: 'user-b',
      accountFingerprintB: bFp1,
    })
    const snBA = await computeDeterministicSafetyNumber60({
      uidA: 'user-b',
      accountFingerprintA: bFp1,
      uidB: 'user-a',
      accountFingerprintB: aFp1,
    })

    expect(snAB.safetyNumber60).toMatch(/^\d{60}$/)
    expect(snAB.safetyNumber60).toBe(snBA.safetyNumber60)
    expect(snAB.qrPayload).toBe(snBA.qrPayload)

    // Rotating or adding a device alters the safety number deterministically
    const bFpRotated = await computeAccountFingerprintHex(['bb'.repeat(32), 'cc'.repeat(32)])
    const snChanged = await computeDeterministicSafetyNumber60({
      uidA: 'user-a',
      accountFingerprintA: aFp1,
      uidB: 'user-b',
      accountFingerprintB: bFpRotated,
    })
    expect(snChanged.safetyNumber60).not.toBe(snAB.safetyNumber60)
  })

  it('encrypts/decrypts attachments with AES-256-GCM + SHA-256 integrity checks and rejects tampering', async () => {
    const plainBytes = new TextEncoder().encode('Confidential PDF specification v10 content')
    const blob = new Blob([plainBytes], { type: 'application/pdf' })
    const encrypted = await encryptAttachmentClientSide({
      file: blob,
      filename: 'spec.pdf',
      mimeType: 'application/pdf',
    })

    const encArr = new Uint8Array(await encrypted.encryptedFileBlob.arrayBuffer())
    expect(encrypted.ciphertextSha256).toMatch(/^[0-9a-f]{64}$/)
    expect(new TextDecoder().decode(encArr)).not.toContain('Confidential PDF')

    const decrypted = await decryptAttachmentClientSide({
      ciphertextBytes: encArr,
      cekB64: encrypted.cekB64,
      ivB64: encrypted.blobIvB64,
      expectedSha256: encrypted.ciphertextSha256,
    })
    expect(Array.from(decrypted)).toEqual(Array.from(plainBytes))

    const tampered = encArr.slice()
    tampered[0] = (tampered[0] ?? 0) ^ 0x01
    await expect(
      decryptAttachmentClientSide({
        ciphertextBytes: tampered,
        cekB64: encrypted.cekB64,
        ivB64: encrypted.blobIvB64,
        expectedSha256: encrypted.ciphertextSha256,
      }),
    ).rejects.toThrow(/integrity digest verification failed/i)

    await expect(
      decryptAttachmentClientSide({
        ciphertextBytes: tampered,
        cekB64: encrypted.cekB64,
        ivB64: encrypted.blobIvB64,
      }),
    ).rejects.toThrow()
  })

  it('seals/unwraps HPKE provisioning envelopes and SFrame call keys with strict AAD binding', async () => {
    const recipient = await generateDeviceIdentityRecord({
      authUserId: 'user-b',
      deviceId: '44444444-4444-4444-8444-444444444444',
      deviceLabel: 'Recipient Device',
    })

    // Generic HPKE provisioning envelope
    const secretMsg = new TextEncoder().encode('{"historyWindow":"epoch-4"}')
    const env = await sealHpkeEnvelope({
      recipientIdentityPublicKeyB64: recipient.record.identityPublicKeyB64,
      plaintextBytes: secretMsg,
      aadString: 'provision:dev-444',
    })
    const opened = await openHpkeEnvelope({
      selfIdentityPrivateKeyB64: recipient.record.identityPrivateKeyB64,
      encB64: env.encB64,
      ctB64: env.ctB64,
      aadString: 'provision:dev-444',
    })
    expect(Array.from(opened)).toEqual(Array.from(secretMsg))

    await expect(
      openHpkeEnvelope({
        selfIdentityPrivateKeyB64: recipient.record.identityPrivateKeyB64,
        encB64: env.encB64,
        ctB64: env.ctB64,
        aadString: 'provision:wrong-aad',
      }),
    ).rejects.toThrow()

    // SFrame 32-byte call media key distribution & AAD check
    const rawSframeKey = globalThis.crypto.getRandomValues(new Uint8Array(32))
    const callEnv = await sealCallKeyForDevice({
      callId: 'call-99',
      keyEpoch: 2,
      mlsEpoch: 5,
      senderDeviceId: 'sender-dev-1',
      recipientDeviceId: recipient.record.deviceId,
      recipientIdentityPublicKeyB64: recipient.record.identityPublicKeyB64,
      callMediaKeyBytes: rawSframeKey,
    })

    const unwrapped = await openCallKeyFromDevice({
      callId: 'call-99',
      keyEpoch: 2,
      mlsEpoch: 5,
      senderDeviceId: 'sender-dev-1',
      recipientDeviceId: recipient.record.deviceId,
      selfIdentityPrivateKeyB64: recipient.record.identityPrivateKeyB64,
      envelopeCiphertextB64: callEnv,
    })
    expect(Array.from(unwrapped)).toEqual(Array.from(rawSframeKey))

    await expect(
      openCallKeyFromDevice({
        callId: 'call-99',
        keyEpoch: 3, // mismatched key epoch MUST fail AAD authentication
        mlsEpoch: 5,
        senderDeviceId: 'sender-dev-1',
        recipientDeviceId: recipient.record.deviceId,
        selfIdentityPrivateKeyB64: recipient.record.identityPrivateKeyB64,
        envelopeCiphertextB64: callEnv,
      }),
    ).rejects.toThrow()
  })

  it('encrypts/decrypts zero-knowledge passphrase backups (>= 600k PBKDF2) and rejects weak/wrong inputs', async () => {
    const backup = await encryptZeroKnowledgeKeyBackup({
      passphrase: 'correct-horse-battery-staple-e2ee',
      backupPayload: { v: 1, authUserId: 'u-1', signingPrivateKeyB64: 'secret-priv-b64' },
      iterations: 600_000,
    })
    expect(backup.kdf_iterations).toBeGreaterThanOrEqual(600_000)
    expect(atob(backup.ciphertext_b64)).not.toContain('secret-priv-b64')

    const restored = await decryptZeroKnowledgeKeyBackup<{ v: number; signingPrivateKeyB64: string }>({
      passphrase: 'correct-horse-battery-staple-e2ee',
      backup: {
        ...backup,
        wrapping_alg: 'AES-256-GCM',
        updated_at: '2026-01-01T00:00:00Z',
      },
    })
    expect(restored.signingPrivateKeyB64).toBe('secret-priv-b64')

    await expect(
      decryptZeroKnowledgeKeyBackup({
        passphrase: 'correct-horse-battery-staple-e2ee',
        backup: {
          ...backup,
          kdf_iterations: 200_000,
          wrapping_alg: 'AES-256-GCM',
          updated_at: '2026-01-01T00:00:00Z',
        },
      }),
    ).rejects.toThrow(/600,000/)

    await expect(
      decryptZeroKnowledgeKeyBackup({
        passphrase: 'wrong-passphrase-attempt',
        backup: {
          ...backup,
          wrapping_alg: 'AES-256-GCM',
          updated_at: '2026-01-01T00:00:00Z',
        },
      }),
    ).rejects.toThrow()
  })

  it('stores keys/sessions/pins/cache inside isolated cryptoStore without leaking into localStorage or sessionStorage', async () => {
    const dev = await generateDeviceIdentityRecord({
      authUserId: 'u-store-1',
      deviceId: '55555555-5555-4555-8555-555555555555',
      deviceLabel: 'Isolated Browser',
    })
    await saveDeviceRecord(dev.record)
    await saveMlsSessionRecord({
      targetKey: 'direct_conversation:c-1',
      epoch: 1,
      stateB64: 'c2Vzc2lvbi1zdGF0ZQ==',
      updatedAt: '2026-01-01T00:00:00Z',
    })
    await savePrivateKeyPackage('hash-kp-1', dev.record.deviceId, 'pub-kp', 'priv-kp')
    await savePeerPin({
      peerKey: 'conv:c-1',
      fingerprintSha256: 'ab'.repeat(32),
      safetyNumber60: '1'.repeat(60),
      verifiedAt: '2026-01-01T00:00:00Z',
    })
    await saveDecryptedMessageCache('msg:m-1:base', { v: 1, text: 'Cached plaintext' })

    expect(window.localStorage.length).toBe(0)
    expect(window.sessionStorage.length).toBe(0)

    const loadedDev = await loadDeviceRecord('u-store-1')
    expect(loadedDev?.signingPrivateKeyB64).toBe(dev.record.signingPrivateKeyB64)
    expect((await loadMlsSessionRecord('direct_conversation:c-1'))?.epoch).toBe(1)
    expect((await takePrivateKeyPackage('hash-kp-1'))?.privatePackageB64).toBe('priv-kp')
    expect(await takePrivateKeyPackage('hash-kp-1')).toBeNull() // one-time consumption
    expect((await loadPeerPin('conv:c-1'))?.safetyNumber60).toBe('1'.repeat(60))
    expect((await loadDecryptedMessageCache<{ text: string }>('msg:m-1:base'))?.text).toBe(
      'Cached plaintext',
    )
  })
})
