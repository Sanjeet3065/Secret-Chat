export type E2eeEncryptionStatus =
  | 'encrypted'
  | 'encrypted_unverified'
  | 'identity_changed'
  | 'rekey_required'
  | 'setup_incomplete'

export interface E2eeKeyPairB64 {
  ciphersuite: 'MLS_128_DHKEMP256_AES128GCM_SHA256_P256'
  signingPublicKeyB64: string
  signingPrivateKeyB64: string
  identityPublicKeyB64: string
  identityPrivateKeyB64: string
}

export interface E2eeLocalDeviceIdentity {
  authUserId: string
  deviceId: string
  deviceLabel: string
  ciphersuite: 'MLS_128_DHKEMP256_AES128GCM_SHA256_P256'
  keyVersion: number
  trustState: 'active' | 'pending_approval' | 'revoked' | 'unregistered'
  fingerprintSha256: string
  keys: E2eeKeyPairB64
}

export interface EncryptedAttachmentKeyMeta {
  id: string
  filename: string
  mimeType: string
  sizeBytes: number
  durationMs?: number | null
  cekB64: string
  blobIvB64: string
  thumbIvB64?: string | null
  ciphertextSha256: string
}

export interface E2eeAppPayloadV1 {
  v: 1
  text: string
  attachments?: EncryptedAttachmentKeyMeta[]
  edited?: boolean
}

export interface DecryptedMessageContent {
  plaintext: string
  attachmentsMeta?: Record<string, EncryptedAttachmentKeyMeta>
  decryptError?: string
}

export interface CallMediaEncryptionUiStatus {
  mode: 'sframe_e2ee_v1' | 'dtls_srtp_transport' | 'unsupported_browser' | 'setting_up'
  sframeKeyEpoch: number
  e2eeVerified: boolean
  detail: string
}
