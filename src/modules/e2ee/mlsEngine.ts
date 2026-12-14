import {
  clientStateDecoder,
  clientStateEncoder,
  createApplicationMessage,
  createCommit,
  createGroup,
  decode,
  defaultCredentialTypes,
  defaultProposalTypes,
  encode,
  generateKeyPackageWithKey,
  getCiphersuiteImpl,
  joinGroup,
  keyPackageDecoder,
  keyPackageEncoder,
  makeKeyPackageRef,
  mlsMessageDecoder,
  mlsMessageEncoder,
  nobleCryptoProvider,
  nodeTypes,
  privateKeyPackageDecoder,
  privateKeyPackageEncoder,
  processKeyPackage,
  processMessage,
  wireformats,
  type AuthenticationResult,
  type AuthenticationService,
  type CiphersuiteImpl,
  type ClientState,
  type CredentialBatchItem,
  type MlsContext,
  type Proposal,
  type RatchetTree,
} from 'ts-mls'
import type { E2eeDeviceBundleDto } from '../../lib/apiClient'
import { base64ToBytes, bytesToBase64, type StoredDeviceRecord } from './cryptoStore'
import type { E2eeAppPayloadV1 } from './types'
import { sha256Hex } from './webCryptoHelpers'

export {
  asBuf,
  buildAttachmentMetaMap,
  computeAccountFingerprintHex,
  computeDeterministicSafetyNumber60,
  computeDeviceFingerprintHex,
  computeSafetyNumber60FromFingerprints,
  decryptAttachmentClientSide,
  decryptZeroKnowledgeKeyBackup,
  encryptAttachmentClientSide,
  encryptZeroKnowledgeKeyBackup,
  sha256Hex,
} from './webCryptoHelpers'

export const MLS_CIPHERSUITE = 'MLS_128_DHKEMP256_AES128GCM_SHA256_P256' as const

let csPromise: Promise<CiphersuiteImpl> | null = null

export function getMlsCipherSuite(): Promise<CiphersuiteImpl> {
  if (!csPromise) {
    csPromise = getCiphersuiteImpl(MLS_CIPHERSUITE, nobleCryptoProvider)
  }
  return csPromise
}

function constantTimeEqual(a: Uint8Array, b: Uint8Array): boolean {
  if (a.length !== b.length) return false
  let diff = 0
  for (let i = 0; i < a.length; i += 1) {
    diff |= (a[i] ?? 0) ^ (b[i] ?? 0)
  }
  return diff === 0
}

/**
 * Production AuthenticationService enforcing backend-pinned non-revoked device credentials.
 * Refuses any leaf whose `dev:<device_uuid>` credential or ECDSA P-256 public key is missing or altered.
 */
export function createPinnedAuthenticationService(
  pinnedDevices: Array<{ device_id: string; signing_public_key_b64: string }>,
): AuthenticationService {
  const expectedByCredential = new Map<string, Uint8Array>()
  for (const d of pinnedDevices) {
    expectedByCredential.set(`dev:${d.device_id}`, base64ToBytes(d.signing_public_key_b64))
  }

  return {
    batchSize: 64,
    async validateCredentialBatch(batches: CredentialBatchItem[][]): Promise<AuthenticationResult> {
      const decoder = new TextDecoder()
      for (const batch of batches) {
        for (const item of batch) {
          if (
            item.credential.credentialType !== defaultCredentialTypes.basic ||
            !('identity' in item.credential)
          ) {
            return { kind: 'error', error: 'Unsupported non-basic MLS credential.' }
          }
          const identity = decoder.decode(item.credential.identity)
          if (!identity.startsWith('dev:')) {
            return { kind: 'error', error: 'MLS identity violates opaque device credential format.' }
          }
          const pinnedPub = expectedByCredential.get(identity)
          if (!pinnedPub) {
            return {
              kind: 'error',
              error: `Device credential ${identity} is unpinned or revoked.`,
            }
          }
          if (!constantTimeEqual(item.signaturePublicKey, pinnedPub)) {
            return {
              kind: 'error',
              error: `Signing public key mismatch for ${identity} — possible key substitution!`,
            }
          }
        }
      }
      return { kind: 'ok' }
    },
  }
}

export async function generateDeviceIdentityRecord(params: {
  authUserId: string
  deviceId: string
  deviceLabel: string
  keyVersion?: number
}): Promise<{
  record: StoredDeviceRecord
  proofSignatureB64: string
}> {
  const keyVersion = params.keyVersion ?? 1
  const cs = await getMlsCipherSuite()
  const sigPair = await cs.signature.keygen()
  const hpkePair = await cs.hpke.generateKeyPair()
  const idPubBytes = await cs.hpke.exportPublicKey(hpkePair.publicKey)
  const idPrivBytes = await cs.hpke.exportPrivateKey(hpkePair.privateKey)

  const sigSha = await sha256Hex(sigPair.publicKey)
  const idSha = await sha256Hex(idPubBytes)
  const challengeStr = `pmp-e2ee-device-register-v1:${params.authUserId}:${params.deviceId}:${MLS_CIPHERSUITE}:${keyVersion}:${sigSha}:${idSha}`
  const sigBytes = await cs.signature.sign(sigPair.signKey, new TextEncoder().encode(challengeStr))

  return {
    record: {
      authUserId: params.authUserId,
      deviceId: params.deviceId,
      deviceLabel: params.deviceLabel,
      ciphersuite: MLS_CIPHERSUITE,
      keyVersion,
      signingPublicKeyB64: bytesToBase64(sigPair.publicKey),
      signingPrivateKeyB64: bytesToBase64(sigPair.signKey),
      identityPublicKeyB64: bytesToBase64(idPubBytes),
      identityPrivateKeyB64: bytesToBase64(idPrivBytes),
    },
    proofSignatureB64: bytesToBase64(sigBytes),
  }
}

export async function signDeviceEndorsement(params: {
  approvingDevice: StoredDeviceRecord
  targetDeviceId: string
  targetSigningPublicKeyB64: string
  targetIdentityPublicKeyB64: string
  targetKeyVersion: number
}): Promise<string> {
  const cs = await getMlsCipherSuite()
  const sigSha = await sha256Hex(base64ToBytes(params.targetSigningPublicKeyB64))
  const idSha = await sha256Hex(base64ToBytes(params.targetIdentityPublicKeyB64))
  const challenge = `pmp-e2ee-endorse-v1:${params.approvingDevice.authUserId}:${params.approvingDevice.deviceId}:${params.targetDeviceId}:${sigSha}:${idSha}:${params.targetKeyVersion}`
  const sigBytes = await cs.signature.sign(
    base64ToBytes(params.approvingDevice.signingPrivateKeyB64),
    new TextEncoder().encode(challenge),
  )
  return bytesToBase64(sigBytes)
}

export async function verifyDeviceEndorsement(params: {
  authUserId: string
  approvingDeviceId: string
  approvingSigningPublicKeyB64: string
  targetDeviceId: string
  targetSigningPublicKeyB64: string
  targetIdentityPublicKeyB64: string
  targetKeyVersion: number
  endorsementSignatureB64: string
}): Promise<boolean> {
  try {
    const cs = await getMlsCipherSuite()
    const sigSha = await sha256Hex(base64ToBytes(params.targetSigningPublicKeyB64))
    const idSha = await sha256Hex(base64ToBytes(params.targetIdentityPublicKeyB64))
    const challenge = `pmp-e2ee-endorse-v1:${params.authUserId}:${params.approvingDeviceId}:${params.targetDeviceId}:${sigSha}:${idSha}:${params.targetKeyVersion}`
    return await cs.signature.verify(
      base64ToBytes(params.approvingSigningPublicKeyB64),
      new TextEncoder().encode(challenge),
      base64ToBytes(params.endorsementSignatureB64),
    )
  } catch {
    return false
  }
}

export async function verifyDevicePopSignature(params: {
  authUserId: string
  deviceId: string
  ciphersuite: string
  keyVersion: number
  signingPublicKeyB64: string
  identityPublicKeyB64: string
  proofSignatureB64: string
}): Promise<boolean> {
  try {
    const cs = await getMlsCipherSuite()
    const sigSha = await sha256Hex(base64ToBytes(params.signingPublicKeyB64))
    const idSha = await sha256Hex(base64ToBytes(params.identityPublicKeyB64))
    const challenge = `pmp-e2ee-device-register-v1:${params.authUserId}:${params.deviceId}:${params.ciphersuite}:${params.keyVersion}:${sigSha}:${idSha}`
    return await cs.signature.verify(
      base64ToBytes(params.signingPublicKeyB64),
      new TextEncoder().encode(challenge),
      base64ToBytes(params.proofSignatureB64),
    )
  } catch {
    return false
  }
}

export async function signProvisionEnvelope(params: {
  approvingDevice: StoredDeviceRecord
  targetDeviceId: string
  ephemeralPublicKeyB64: string
  ciphertextB64: string
  nonceB64?: string
}): Promise<string> {
  const cs = await getMlsCipherSuite()
  const ephSha = await sha256Hex(base64ToBytes(params.ephemeralPublicKeyB64))
  const ctSha = await sha256Hex(base64ToBytes(params.ciphertextB64))
  const nonce = params.nonceB64 ?? ''
  const challenge = `pmp-e2ee-provision-v1:${params.approvingDevice.authUserId}:${params.approvingDevice.deviceId}:${params.targetDeviceId}:${ephSha}:${ctSha}:${nonce}`
  const sigBytes = await cs.signature.sign(
    base64ToBytes(params.approvingDevice.signingPrivateKeyB64),
    new TextEncoder().encode(challenge),
  )
  return bytesToBase64(sigBytes)
}

export async function verifyProvisionEnvelopeSignature(params: {
  authUserId: string
  approvingDeviceId: string
  approvingSigningPublicKeyB64: string
  targetDeviceId: string
  ephemeralPublicKeyB64: string
  ciphertextB64: string
  nonceB64?: string
  signatureB64: string
}): Promise<boolean> {
  try {
    const cs = await getMlsCipherSuite()
    const ephSha = await sha256Hex(base64ToBytes(params.ephemeralPublicKeyB64))
    const ctSha = await sha256Hex(base64ToBytes(params.ciphertextB64))
    const nonce = params.nonceB64 ?? ''
    const challenge = `pmp-e2ee-provision-v1:${params.authUserId}:${params.approvingDeviceId}:${params.targetDeviceId}:${ephSha}:${ctSha}:${nonce}`
    return await cs.signature.verify(
      base64ToBytes(params.approvingSigningPublicKeyB64),
      new TextEncoder().encode(challenge),
      base64ToBytes(params.signatureB64),
    )
  } catch {
    return false
  }
}

export interface GeneratedKeyPackageEntry {
  packageHashHex: string
  publicPackageB64: string
  privatePackageB64: string
}

export async function generateKeyPackageBatch(
  deviceRecord: StoredDeviceRecord,
  count: number,
): Promise<GeneratedKeyPackageEntry[]> {
  const cs = await getMlsCipherSuite()
  const credential = {
    credentialType: defaultCredentialTypes.basic,
    identity: new TextEncoder().encode(`dev:${deviceRecord.deviceId}`),
  }
  const signatureKeyPair = {
    signKey: base64ToBytes(deviceRecord.signingPrivateKeyB64),
    publicKey: base64ToBytes(deviceRecord.signingPublicKeyB64),
  }
  const out: GeneratedKeyPackageEntry[] = []
  for (let i = 0; i < count; i += 1) {
    const { publicPackage, privatePackage } = await generateKeyPackageWithKey({
      credential,
      signatureKeyPair,
      cipherSuite: cs,
    })
    const pubBytes = encode(keyPackageEncoder, publicPackage)
    const privBytes = encode(privateKeyPackageEncoder, privatePackage)
    const hashHex = await sha256Hex(pubBytes)
    out.push({
      packageHashHex: hashHex,
      publicPackageB64: bytesToBase64(pubBytes),
      privatePackageB64: bytesToBase64(privBytes),
    })
  }
  return out
}

export function serializeClientStateB64(state: ClientState): string {
  return bytesToBase64(encode(clientStateEncoder, state))
}

export function deserializeClientStateB64(stateB64: string): ClientState {
  const decoded = decode(clientStateDecoder, base64ToBytes(stateB64))
  if (!decoded) {
    throw new Error('Failed to decode persisted MLS ClientState.')
  }
  return decoded
}

function collectLeafDeviceIds(tree: RatchetTree): Map<string, number> {
  const decoder = new TextDecoder()
  const map = new Map<string, number>()
  for (let nodeIdx = 0; nodeIdx < tree.length; nodeIdx += 2) {
    const node = tree[nodeIdx]
    if (node && node.nodeType === nodeTypes.leaf) {
      const cred = node.leaf.credential
      if (cred.credentialType === defaultCredentialTypes.basic && 'identity' in cred) {
        const id = decoder.decode(cred.identity)
        if (id.startsWith('dev:')) {
          map.set(id.slice(4), nodeIdx / 2)
        }
      }
    }
  }
  return map
}

export function collectMlsRatchetLeafDeviceIds(stateB64: string): string[] {
  const state = deserializeClientStateB64(stateB64)
  return Array.from(collectLeafDeviceIds(state.ratchetTree).keys())
}

export function collectMlsRatchetLeafCredentials(
  stateB64: string,
): Array<{ device_id: string; signing_public_key_b64: string }> {
  const state = deserializeClientStateB64(stateB64)
  const decoder = new TextDecoder()
  const creds: Array<{ device_id: string; signing_public_key_b64: string }> = []
  for (let nodeIdx = 0; nodeIdx < state.ratchetTree.length; nodeIdx += 2) {
    const node = state.ratchetTree[nodeIdx]
    if (node && node.nodeType === nodeTypes.leaf) {
      const cred = node.leaf.credential
      if (cred.credentialType === defaultCredentialTypes.basic && 'identity' in cred) {
        const id = decoder.decode(cred.identity)
        if (id.startsWith('dev:')) {
          creds.push({
            device_id: id.slice(4),
            signing_public_key_b64: bytesToBase64(node.leaf.signaturePublicKey),
          })
        }
      }
    }
  }
  return creds
}

export function inspectMlsClientStateMetadata(stateB64: string): {
  groupId: string
  epoch: number
  ratchetTreeLeafDevices: Array<{ device_id: string; signing_public_key_b64: string }>
} {
  const state = deserializeClientStateB64(stateB64)
  return {
    groupId: new TextDecoder().decode(state.groupContext.groupId),
    epoch: Number(state.groupContext.epoch),
    ratchetTreeLeafDevices: collectMlsRatchetLeafCredentials(stateB64),
  }
}

export async function buildInitialMlsSessionCommit(params: {
  targetKey: string
  selfDevice: StoredDeviceRecord
  deviceBundles: E2eeDeviceBundleDto[]
  commitKind?: 'init' | 'rebootstrap'
}): Promise<{
  nextStateB64: string
  epoch: number
  commitKind: 'init' | 'rebootstrap'
  commitB64: string
  ratchetTreeB64: string
  welcomes: Array<{ recipient_device_id: string; welcome_b64: string }>
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }

  // Ephemeral initial KeyPackage bound to our long-term P-256 device signing key
  const initBatch = await generateKeyPackageBatch(params.selfDevice, 1)
  const selfInit = initBatch[0]
  if (!selfInit) {
    throw new Error('Failed to create initial KeyPackage.')
  }
  const selfPub = decode(keyPackageDecoder, base64ToBytes(selfInit.publicPackageB64))
  const selfPriv = decode(privateKeyPackageDecoder, base64ToBytes(selfInit.privatePackageB64))
  if (!selfPub || !selfPriv) {
    throw new Error('Failed to construct self initial KeyPackage.')
  }

  const baseState = await createGroup({
    context: ctx,
    groupId: new TextEncoder().encode(params.targetKey),
    keyPackage: selfPub,
    privateKeyPackage: selfPriv,
  })

  const proposals: Proposal[] = []
  const targetWelcomeDevices: string[] = []

  for (const dev of params.deviceBundles) {
    if (dev.device_id === params.selfDevice.deviceId) continue
    if (!dev.key_package_b64) {
      throw new Error(`Missing one-time KeyPackage for device ${dev.device_id}.`)
    }
    const peerKp = decode(keyPackageDecoder, base64ToBytes(dev.key_package_b64))
    if (!peerKp) {
      throw new Error(`Malformed KeyPackage for device ${dev.device_id}.`)
    }
    const addProp = await processKeyPackage({
      context: ctx,
      state: baseState,
      keyPackage: peerKp,
    })
    proposals.push(addProp)
    targetWelcomeDevices.push(dev.device_id)
  }

  const res = await createCommit({
    context: ctx,
    state: baseState,
    extraProposals: proposals,
    ratchetTreeExtension: true,
  })

  const commitB64 = bytesToBase64(encode(mlsMessageEncoder, res.commit))
  const ratchetTreeB64 = ''
  const welcomeB64 = res.welcome ? bytesToBase64(encode(mlsMessageEncoder, res.welcome)) : ''

  return {
    nextStateB64: serializeClientStateB64(res.newState),
    epoch: Number(res.newState.groupContext.epoch),
    commitKind: params.commitKind ?? 'init',
    commitB64,
    ratchetTreeB64,
    welcomes: welcomeB64
      ? targetWelcomeDevices.map((devId) => ({
          recipient_device_id: devId,
          welcome_b64: welcomeB64,
        }))
      : [],
  }
}

export async function buildRekeyMlsCommit(params: {
  stateB64: string
  selfDevice: StoredDeviceRecord
  deviceBundles: E2eeDeviceBundleDto[]
}): Promise<{
  nextStateB64: string
  epoch: number
  commitKind: 'add' | 'remove' | 'update' | 'commit'
  commitB64: string
  ratchetTreeB64: string
  welcomes: Array<{ recipient_device_id: string; welcome_b64: string }>
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }
  const state = deserializeClientStateB64(params.stateB64)

  const activeSet = new Set(params.deviceBundles.map((d) => d.device_id))
  const existingLeaves = collectLeafDeviceIds(state.ratchetTree)
  const proposals: Proposal[] = []
  const newlyAddedDevices: string[] = []
  let hasRemove = false
  let hasAdd = false

  for (const [devId, leafIdx] of existingLeaves.entries()) {
    if (!activeSet.has(devId)) {
      proposals.push({
        proposalType: defaultProposalTypes.remove,
        remove: { removed: leafIdx },
      })
      hasRemove = true
    }
  }

  for (const dev of params.deviceBundles) {
    if (!existingLeaves.has(dev.device_id)) {
      if (!dev.key_package_b64) {
        throw new Error(`Missing one-time KeyPackage for newly added device ${dev.device_id}.`)
      }
      const kp = decode(keyPackageDecoder, base64ToBytes(dev.key_package_b64))
      if (!kp) {
        throw new Error(`Invalid KeyPackage for device ${dev.device_id}.`)
      }
      const addProp = await processKeyPackage({
        context: ctx,
        state,
        keyPackage: kp,
      })
      proposals.push(addProp)
      newlyAddedDevices.push(dev.device_id)
      hasAdd = true
    }
  }

  const res = await createCommit({
    context: ctx,
    state,
    extraProposals: proposals,
    ratchetTreeExtension: true,
  })

  const commitKind =
    hasAdd && hasRemove ? 'commit' : hasRemove ? 'remove' : hasAdd ? 'add' : 'update'
  const commitB64 = bytesToBase64(encode(mlsMessageEncoder, res.commit))
  const ratchetTreeB64 = ''
  const welcomeB64 = res.welcome ? bytesToBase64(encode(mlsMessageEncoder, res.welcome)) : ''

  return {
    nextStateB64: serializeClientStateB64(res.newState),
    epoch: Number(res.newState.groupContext.epoch),
    commitKind,
    commitB64,
    ratchetTreeB64,
    welcomes: welcomeB64
      ? newlyAddedDevices.map((devId) => ({
          recipient_device_id: devId,
          welcome_b64: welcomeB64,
        }))
      : [],
  }
}

export async function joinMlsSessionFromWelcome(params: {
  welcomeB64: string
  ratchetTreeB64?: string
  candidateKeyPackages: Array<{
    packageHashHex: string
    publicPackageB64: string
    privatePackageB64: string
  }>
  deviceBundles: Array<{ device_id: string; signing_public_key_b64: string }>
}): Promise<{
  stateB64: string
  epoch: number
  matchedPackageHashHex: string
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }

  const wFramed = decode(mlsMessageDecoder, base64ToBytes(params.welcomeB64))
  if (!wFramed || wFramed.wireformat !== wireformats.mls_welcome) {
    throw new Error('Invalid MLS Welcome wire payload.')
  }

  // Match secret recipient slot via RFC 9420 KeyPackageRef before attempting joinGroup
  const secretRefs = new Set(
    (wFramed as Extract<typeof wFramed, { wireformat: typeof wireformats.mls_welcome }>).welcome
      .secrets.map((s) => bytesToBase64(s.newMember)),
  )

  for (const cand of params.candidateKeyPackages) {
    const pub = decode(keyPackageDecoder, base64ToBytes(cand.publicPackageB64))
    const priv = decode(privateKeyPackageDecoder, base64ToBytes(cand.privatePackageB64))
    if (!pub || !priv) continue
    const refB64 = bytesToBase64(await makeKeyPackageRef(pub, cs.hash))
    if (secretRefs.size > 0 && !secretRefs.has(refB64)) {
      continue
    }
    const joinedState = await joinGroup({
      context: ctx,
      welcome: (wFramed as Extract<typeof wFramed, { wireformat: typeof wireformats.mls_welcome }>)
        .welcome,
      keyPackage: pub,
      privateKeys: priv,
    })
    return {
      stateB64: serializeClientStateB64(joinedState),
      epoch: Number(joinedState.groupContext.epoch),
      matchedPackageHashHex: cand.packageHashHex,
    }
  }
  throw new Error('No matching local KeyPackage found to decrypt MLS Welcome.')
}

export async function applyMlsCommitToState(params: {
  stateB64: string
  commitB64: string
  deviceBundles: Array<{ device_id: string; signing_public_key_b64: string }>
}): Promise<{
  stateB64: string
  epoch: number
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }
  const state = deserializeClientStateB64(params.stateB64)

  const msg = decode(mlsMessageDecoder, base64ToBytes(params.commitB64))
  if (
    !msg ||
    (msg.wireformat !== wireformats.mls_private_message &&
      msg.wireformat !== wireformats.mls_public_message)
  ) {
    throw new Error('Invalid MLS commit wire frame.')
  }

  const res = await processMessage({ context: ctx, state, message: msg })
  if (res.kind !== 'newState') {
    throw new Error('Expected MLS state transition from commit frame.')
  }
  return {
    stateB64: serializeClientStateB64(res.newState),
    epoch: Number(res.newState.groupContext.epoch),
  }
}

export async function encryptMlsApplicationPayload(params: {
  stateB64: string
  payload: E2eeAppPayloadV1
  deviceBundles: Array<{ device_id: string; signing_public_key_b64: string }>
}): Promise<{
  nextStateB64: string
  epoch: number
  ciphertextB64: string
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }
  const state = deserializeClientStateB64(params.stateB64)

  const encodedPlain = new TextEncoder().encode(JSON.stringify(params.payload))
  const res = await createApplicationMessage({
    context: ctx,
    state,
    message: encodedPlain,
  })
  return {
    nextStateB64: serializeClientStateB64(res.newState),
    epoch: Number(res.newState.groupContext.epoch),
    ciphertextB64: bytesToBase64(encode(mlsMessageEncoder, res.message)),
  }
}

export async function decryptMlsApplicationPayload(params: {
  stateB64: string
  ciphertextB64: string
  deviceBundles: Array<{ device_id: string; signing_public_key_b64: string }>
}): Promise<{
  nextStateB64: string
  epoch: number
  payload: E2eeAppPayloadV1
}> {
  const cs = await getMlsCipherSuite()
  const authService = createPinnedAuthenticationService(params.deviceBundles)
  const ctx: MlsContext = { cipherSuite: cs, authService }
  const state = deserializeClientStateB64(params.stateB64)

  const msg = decode(mlsMessageDecoder, base64ToBytes(params.ciphertextB64))
  if (
    !msg ||
    (msg.wireformat !== wireformats.mls_private_message &&
      msg.wireformat !== wireformats.mls_public_message)
  ) {
    throw new Error('Invalid MLS application message frame.')
  }

  const res = await processMessage({ context: ctx, state, message: msg })
  if (res.kind !== 'applicationMessage') {
    throw new Error('Expected application plaintext payload inside MLS frame.')
  }
  const decodedJson = JSON.parse(new TextDecoder().decode(res.message)) as E2eeAppPayloadV1
  return {
    nextStateB64: serializeClientStateB64(res.newState),
    epoch: Number(res.newState.groupContext.epoch),
    payload: decodedJson,
  }
}

export async function sealHpkeEnvelope(params: {
  recipientIdentityPublicKeyB64: string
  plaintextBytes: Uint8Array
  aadString: string
}): Promise<{ encB64: string; ctB64: string }> {
  const cs = await getMlsCipherSuite()
  const recPub = await cs.hpke.importPublicKey(
    base64ToBytes(params.recipientIdentityPublicKeyB64),
  )
  const aad = new TextEncoder().encode(params.aadString)
  const info = new TextEncoder().encode('pmp-hpke-envelope-v1')
  const sealed = await cs.hpke.seal(recPub, params.plaintextBytes, info, aad)
  return {
    encB64: bytesToBase64(sealed.enc),
    ctB64: bytesToBase64(sealed.ct),
  }
}

export async function openHpkeEnvelope(params: {
  selfIdentityPrivateKeyB64: string
  encB64: string
  ctB64: string
  aadString: string
}): Promise<Uint8Array> {
  const cs = await getMlsCipherSuite()
  const privKey = await cs.hpke.importPrivateKey(base64ToBytes(params.selfIdentityPrivateKeyB64))
  const aad = new TextEncoder().encode(params.aadString)
  const info = new TextEncoder().encode('pmp-hpke-envelope-v1')
  return cs.hpke.open(
    privKey,
    base64ToBytes(params.encB64),
    base64ToBytes(params.ctB64),
    info,
    aad,
  )
}

export async function sealCallKeyForDevice(params: {
  callId: string
  keyEpoch: number
  mlsEpoch: number
  senderDeviceId: string
  recipientDeviceId: string
  recipientIdentityPublicKeyB64: string
  callMediaKeyBytes: Uint8Array
}): Promise<string> {
  const aad = `pmp-call-sframe-v1:${params.callId}:${params.keyEpoch}:${params.mlsEpoch}:${params.senderDeviceId}:${params.recipientDeviceId}`
  const sealed = await sealHpkeEnvelope({
    recipientIdentityPublicKeyB64: params.recipientIdentityPublicKeyB64,
    plaintextBytes: params.callMediaKeyBytes,
    aadString: aad,
  })
  const packed = new TextEncoder().encode(JSON.stringify({ v: 1, ...sealed }))
  return bytesToBase64(packed)
}

export async function openCallKeyFromDevice(params: {
  callId: string
  keyEpoch: number
  mlsEpoch: number
  senderDeviceId: string
  recipientDeviceId: string
  selfIdentityPrivateKeyB64: string
  envelopeCiphertextB64: string
}): Promise<Uint8Array> {
  const parsed = JSON.parse(
    new TextDecoder().decode(base64ToBytes(params.envelopeCiphertextB64)),
  ) as { v: number; encB64: string; ctB64: string }
  const aad = `pmp-call-sframe-v1:${params.callId}:${params.keyEpoch}:${params.mlsEpoch}:${params.senderDeviceId}:${params.recipientDeviceId}`
  return openHpkeEnvelope({
    selfIdentityPrivateKeyB64: params.selfIdentityPrivateKeyB64,
    encB64: parsed.encB64,
    ctB64: parsed.ctB64,
    aadString: aad,
  })
}
