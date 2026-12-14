import { useEffect, useMemo, useState } from 'react'
import { Check, Copy, KeyRound, Lock, RefreshCw, ShieldAlert, ShieldCheck } from 'lucide-react'
import { Badge } from '../../../components/ui/Badge'
import { Button } from '../../../components/ui/Button'
import { Drawer } from '../../../components/ui/Drawer'
import type { ConversationE2eeStatusDto, GroupE2eeStatusDto } from '../../../lib/apiClient'
import { loadMlsSessionRecord, loadPeerPin } from '../cryptoStore'
import { collectMlsRatchetLeafCredentials } from '../mlsEngine'
import {
  computeAccountFingerprintHex,
  computeDeviceFingerprintHex,
  computeSafetyNumber60FromFingerprints,
} from '../webCryptoHelpers'

interface GroupMemberVerificationEntry {
  memberKey: string
  displayName: string
  accountFingerprint: string
  safetyNumber60: string
  verifiedAt: string | null
  keyChanged: boolean
  mlsTreeBound: boolean
  deviceCount: number
}

export interface SecurityDetailsDrawerProps {
  isOpen: boolean
  onClose: () => void
  targetType: 'direct_conversation' | 'group'
  targetId?: string
  targetName: string
  conversationStatus?: ConversationE2eeStatusDto | null
  groupStatus?: GroupE2eeStatusDto | null
  onVerifySafetyNumber?: (safetyNumber60: string) => Promise<void>
  onVerifyGroupMember?: (
    memberKey: string,
    safetyNumber60: string,
    memberFingerprintSha256: string,
  ) => Promise<void>
  onInitializeOrRekey?: () => Promise<void>
  onRebootstrapSession?: () => Promise<void>
}

function splitSafetyDigits(digits: string): string[] {
  const clean = digits.replace(/\s+/g, '')
  const out: string[] = []
  for (let i = 0; i < clean.length; i += 5) {
    out.push(clean.slice(i, i + 5))
  }
  return out
}

export function SecurityDetailsDrawer({
  isOpen,
  onClose,
  targetType,
  targetId,
  targetName,
  conversationStatus,
  groupStatus,
  onVerifySafetyNumber,
  onVerifyGroupMember,
  onInitializeOrRekey,
  onRebootstrapSession,
}: SecurityDetailsDrawerProps) {
  const [busyAction, setBusyAction] = useState<'verify' | 'rekey' | 'rebootstrap' | string | null>(
    null,
  )
  const [copied, setCopied] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [groupMembers, setGroupMembers] = useState<GroupMemberVerificationEntry[]>([])
  const [hasLocalMlsState, setHasLocalMlsState] = useState<boolean | null>(null)

  const activeStatus =
    targetType === 'direct_conversation' ? conversationStatus : groupStatus

  useEffect(() => {
    if (!isOpen || !targetId) {
      return
    }
    let active = true
    void loadMlsSessionRecord(`${targetType}:${targetId}`)
      .then((rec) => {
        if (active) setHasLocalMlsState(Boolean(rec && rec.epoch >= 1))
      })
      .catch(() => {
        if (active) setHasLocalMlsState(null)
      })
    return () => {
      active = false
    }
  }, [isOpen, targetId, targetType, activeStatus?.current_mls_epoch])

  useEffect(() => {
    if (!isOpen || targetType !== 'group' || !groupStatus || !targetId) {
      return
    }
    let active = true
    const computeMembers = async () => {
      const selfDevs = groupStatus.devices.filter((d) => d.is_self_device)
      if (!selfDevs.length) {
        if (active) setGroupMembers([])
        return
      }
      const selfFps = await Promise.all(
        selfDevs.map((d) =>
          computeDeviceFingerprintHex(d.signing_public_key_b64, d.identity_public_key_b64),
        ),
      )
      const selfAccFp = await computeAccountFingerprintHex(selfFps)

      const grouped = new Map<string, typeof groupStatus.devices>()
      for (const dev of groupStatus.devices) {
        if (dev.is_self_device) continue
        const key = dev.member_tag || dev.display_name || dev.device_id
        const arr = grouped.get(key) ?? []
        arr.push(dev)
        grouped.set(key, arr)
      }

      const localMls = await loadMlsSessionRecord(`group:${targetId}`)
      const treeLeaves = localMls
        ? new Map(
            collectMlsRatchetLeafCredentials(localMls.stateB64).map((c) => [
              c.device_id,
              c.signing_public_key_b64,
            ]),
          )
        : null

      const entries: GroupMemberVerificationEntry[] = []
      for (const [mKey, devs] of grouped.entries()) {
        const fps = await Promise.all(
          devs.map((d) =>
            computeDeviceFingerprintHex(d.signing_public_key_b64, d.identity_public_key_b64),
          ),
        )
        const mAccFp = await computeAccountFingerprintHex(fps)
        const sn = await computeSafetyNumber60FromFingerprints(selfAccFp, mAccFp)
        const pin = await loadPeerPin(`group-member:${targetId}:${mKey}`)
        let devSlotMismatch = false
        for (const d of devs) {
          const dPin = await loadPeerPin(`group-device:${targetId}:${d.device_id}`)
          if (dPin && dPin.pinnedDeviceIds?.[0] && dPin.pinnedDeviceIds[0] !== mKey) {
            devSlotMismatch = true
          }
        }
        const treeBound = Boolean(
          treeLeaves &&
            devs.every((d) => treeLeaves.get(d.device_id) === d.signing_public_key_b64),
        )
        entries.push({
          memberKey: mKey,
          displayName: devs[0]?.display_name || 'Member',
          accountFingerprint: mAccFp,
          safetyNumber60: sn.safetyNumber60,
          verifiedAt: pin?.verifiedAt ?? null,
          keyChanged: Boolean(
            (pin && pin.fingerprintSha256 !== mAccFp) ||
              devSlotMismatch ||
              (treeLeaves &&
                devs.some(
                  (d) =>
                    treeLeaves.has(d.device_id) &&
                    treeLeaves.get(d.device_id) !== d.signing_public_key_b64,
                )),
          ),
          mlsTreeBound: treeBound,
          deviceCount: devs.length,
        })
      }
      entries.sort((a, b) => a.displayName.localeCompare(b.displayName))
      if (active) setGroupMembers(entries)
    }
    void computeMembers().catch(() => {
      if (active) setGroupMembers([])
    })
    return () => {
      active = false
    }
  }, [groupStatus, isOpen, targetId, targetType])

  const effectiveGroupMembers =
    isOpen && targetType === 'group' && groupStatus && targetId ? groupMembers : []
  const effectiveHasLocalMlsState = isOpen && targetId ? hasLocalMlsState : null

  const safetyBlocks = useMemo(() => {
    const raw = conversationStatus?.verification?.safety_number_60 ?? ''
    return raw ? splitSafetyDigits(raw) : []
  }, [conversationStatus?.verification?.safety_number_60])

  const handleCopySafety = async () => {
    const raw = conversationStatus?.verification?.safety_number_60
    if (!raw || typeof navigator === 'undefined' || !navigator.clipboard) return
    await navigator.clipboard.writeText(safetyBlocks.join(' '))
    setCopied(true)
    window.setTimeout(() => setCopied(false), 2000)
  }

  const handleVerify = async () => {
    const raw = conversationStatus?.verification?.safety_number_60
    if (!raw || !onVerifySafetyNumber) return
    setBusyAction('verify')
    setActionError(null)
    try {
      await onVerifySafetyNumber(raw)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to verify safety number.')
    } finally {
      setBusyAction(null)
    }
  }

  const handleRekey = async () => {
    if (!onInitializeOrRekey) return
    setBusyAction('rekey')
    setActionError(null)
    try {
      await onInitializeOrRekey()
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to synchronize MLS encryption.')
    } finally {
      setBusyAction(null)
    }
  }

  const handleVerifyMember = async (member: GroupMemberVerificationEntry) => {
    if (!onVerifyGroupMember || !member.safetyNumber60) return
    setBusyAction(`member:${member.memberKey}`)
    setActionError(null)
    try {
      await onVerifyGroupMember(
        member.memberKey,
        member.safetyNumber60,
        member.accountFingerprint,
      )
      setGroupMembers((prev) =>
        prev.map((m) =>
          m.memberKey === member.memberKey
            ? { ...m, verifiedAt: new Date().toISOString(), keyChanged: false }
            : m,
        ),
      )
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to save member verification.')
    } finally {
      setBusyAction(null)
    }
  }

  const handleRebootstrap = async () => {
    if (!onRebootstrapSession) return
    setBusyAction('rebootstrap')
    setActionError(null)
    try {
      await onRebootstrapSession()
      setHasLocalMlsState(true)
    } catch (err) {
      setActionError(err instanceof Error ? err.message : 'Unable to reset MLS session.')
    } finally {
      setBusyAction(null)
    }
  }

  const isDirectIdentityChanged = Boolean(conversationStatus?.verification?.identity_changed)
  const hasGroupIdentityChange =
    (groupStatus?.identity_changed_members?.length ?? 0) > 0

  return (
    <Drawer
      isOpen={isOpen}
      onClose={onClose}
      title={`Encryption & Security — ${targetName}`}
      subtitle="RFC 9420 MLS (MLS_128_DHKEMP256_AES128GCM_SHA256_P256)"
    >
      <div className="space-y-5">
        <div className="rounded-[var(--radius-md)] border border-hairline bg-canvas p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {activeStatus?.e2ee_enabled ? (
                <ShieldCheck className="h-5 w-5 text-success shrink-0" aria-hidden="true" />
              ) : (
                <KeyRound className="h-5 w-5 text-ink-secondary shrink-0" aria-hidden="true" />
              )}
              <span className="text-sm font-semibold text-ink-primary">
                {activeStatus?.e2ee_enabled
                  ? 'End-to-End Encrypted Session Active'
                  : 'Encryption Setup Pending'}
              </span>
            </div>
            <Badge variant={activeStatus?.e2ee_enabled ? 'success' : 'neutral'}>
              Epoch {activeStatus?.current_mls_epoch ?? 0}
            </Badge>
          </div>
          <p className="mt-2 text-xs leading-relaxed text-ink-secondary">
            {targetType === 'group'
              ? 'Messages, files, voice notes, and group audio frames (when supported by participant browsers) are encrypted on member devices. Group avatar photos, group names, and descriptions remain server-managed metadata.'
              : 'Messages, files, voice notes, and call audio media keys (SFrame when browser-supported) are encrypted exclusively between your verified devices and this contact.'}
          </p>
        </div>

        {(isDirectIdentityChanged || hasGroupIdentityChange) && (
          <div
            role="alert"
            className="rounded-[var(--radius-md)] border border-danger/35 bg-danger-bg p-4 text-sm text-danger"
          >
            <div className="flex items-start gap-2.5">
              <ShieldAlert className="mt-0.5 h-5 w-5 shrink-0" aria-hidden="true" />
              <div>
                <p className="font-semibold">Security keys changed</p>
                <p className="mt-1 text-xs leading-relaxed">
                  {targetType === 'direct_conversation'
                    ? 'This contact registered a new or rotated device identity key. Compare the 60-digit safety number out of band before re-verifying.'
                    : `Updated device keys detected for: ${(groupStatus?.identity_changed_members ?? []).join(', ')}. Review and rekey the group session.`}
                </p>
              </div>
            </div>
          </div>
        )}

        {targetType === 'direct_conversation' && conversationStatus && (
          <section className="space-y-3 rounded-[var(--radius-md)] border border-hairline bg-canvas p-4">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-ink-primary">
                60-Digit Safety Number
              </h3>
              <Badge
                variant={
                  conversationStatus.verification.verification_state === 'verified'
                    ? 'success'
                    : conversationStatus.verification.verification_state === 'identity_changed'
                      ? 'danger'
                      : 'warning'
                }
              >
                {conversationStatus.verification.verification_state === 'verified'
                  ? 'Verified'
                  : conversationStatus.verification.verification_state === 'identity_changed'
                    ? 'Changed — Re-verify'
                    : 'Unverified'}
              </Badge>
            </div>

            {safetyBlocks.length > 0 ? (
              <>
                <div
                  className="grid grid-cols-4 gap-2 rounded-[var(--radius-sm)] border border-hairline bg-surface p-3 font-mono text-sm font-medium tracking-wider tabular-nums-strict text-ink-primary"
                  aria-label="60-digit safety number"
                >
                  {safetyBlocks.map((block, idx) => (
                    <span key={`${idx}-${block}`} className="text-center">
                      {block}
                    </span>
                  ))}
                </div>
                <p className="text-xs text-ink-secondary">
                  Compare these 60 digits with {targetName} over voice or in person. They remain identical on both devices when uncompromised.
                </p>
                <div className="flex flex-wrap gap-2">
                  <Button
                    variant="secondary"
                    size="sm"
                    leftIcon={
                      copied ? (
                        <Check className="h-3.5 w-3.5" aria-hidden="true" />
                      ) : (
                        <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                      )
                    }
                    onClick={() => void handleCopySafety()}
                  >
                    {copied ? 'Copied' : 'Copy Code'}
                  </Button>
                  {onVerifySafetyNumber &&
                    conversationStatus.verification.verification_state !== 'verified' && (
                      <Button
                        variant="primary"
                        size="sm"
                        loading={busyAction === 'verify'}
                        leftIcon={<ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />}
                        onClick={() => void handleVerify()}
                      >
                        Mark Safety Number Verified
                      </Button>
                    )}
                </div>
              </>
            ) : (
              <p className="text-xs text-ink-secondary">
                Safety numbers will appear once both participants have enrolled an active E2EE device.
              </p>
            )}
          </section>
        )}

        {targetType === 'group' && effectiveGroupMembers.length > 0 && (
          <section className="space-y-3 rounded-[var(--radius-md)] border border-hairline bg-canvas p-4">
            <h3 className="text-sm font-semibold text-ink-primary">
              Group Member Safety Verification
            </h3>
            <p className="text-xs text-ink-secondary">
              Compare 60-digit safety codes out of band with each member. Device keys are checked against your local MLS ratchet tree; member slots use an opaque grouping tag (`member_tag`) with local slot-pinning and never expose phone numbers or account IDs.
            </p>
            <ul className="divide-y divide-hairline">
              {effectiveGroupMembers.map((member) => {
                const blocks = member.safetyNumber60
                  ? splitSafetyDigits(member.safetyNumber60)
                  : []
                return (
                  <li key={member.memberKey} className="space-y-2 py-2.5 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <span className="font-semibold text-ink-primary">{member.displayName}</span>
                        <span className="ml-2 text-ink-muted">
                          ({member.deviceCount}{' '}
                          {member.deviceCount === 1 ? 'device' : 'devices'}
                          {member.mlsTreeBound ? ' · MLS tree verified' : ' · pending tree sync'})
                        </span>
                      </div>
                      <Badge
                        variant={
                          member.keyChanged
                            ? 'danger'
                            : member.verifiedAt
                              ? 'success'
                              : 'warning'
                        }
                      >
                        {member.keyChanged
                          ? 'Changed — Re-verify'
                          : member.verifiedAt
                            ? 'Verified Locally'
                            : 'Unverified'}
                      </Badge>
                    </div>
                    {blocks.length > 0 && (
                      <div className="grid grid-cols-4 gap-1.5 rounded-[var(--radius-sm)] border border-hairline bg-surface p-2 font-mono text-[11px] tabular-nums-strict text-ink-primary">
                        {blocks.map((b, i) => (
                          <span key={`${member.memberKey}-${i}`} className="text-center">
                            {b}
                          </span>
                        ))}
                      </div>
                    )}
                    {onVerifyGroupMember && (!member.verifiedAt || member.keyChanged) && (
                      <Button
                        variant="secondary"
                        size="sm"
                        loading={busyAction === `member:${member.memberKey}`}
                        onClick={() => void handleVerifyMember(member)}
                      >
                        Verify {member.displayName}
                      </Button>
                    )}
                  </li>
                )
              })}
            </ul>
          </section>
        )}

        <section className="space-y-2.5 rounded-[var(--radius-md)] border border-hairline bg-canvas p-4">
          <h3 className="text-sm font-semibold text-ink-primary">
            Pinned Authorized Devices ({activeStatus?.devices.length ?? 0})
          </h3>
          {(activeStatus?.devices.length ?? 0) === 0 ? (
            <p className="text-xs text-ink-secondary">
              No enrolled E2EE devices reported yet.
            </p>
          ) : (
            <ul className="divide-y divide-hairline">
              {activeStatus?.devices.map((d) => (
                <li key={d.device_id} className="flex items-center justify-between gap-3 py-2 text-xs">
                  <div className="min-w-0">
                    <p className="truncate font-medium text-ink-primary">
                      {d.display_name ?? d.device_label ?? 'Authorized Device'}
                    </p>
                    <p className="truncate font-mono text-[11px] text-ink-secondary tabular-nums-strict">
                      FP: {d.identity_fingerprint_sha256.slice(0, 16)}… · v{d.key_version}
                    </p>
                  </div>
                  <Badge variant="neutral">
                    <Lock className="mr-1 h-3 w-3" aria-hidden="true" />
                    {d.platform}
                  </Badge>
                </li>
              ))}
            </ul>
          )}
        </section>

        {onInitializeOrRekey && (
          <div className="space-y-2">
            {actionError && (
              <p className="text-xs font-medium text-danger" role="alert">
                {actionError}
              </p>
            )}
            <Button
              variant={activeStatus?.mls_rekey_required ? 'primary' : 'secondary'}
              size="sm"
              className="w-full"
              loading={busyAction === 'rekey'}
              leftIcon={<RefreshCw className="h-4 w-4" aria-hidden="true" />}
              onClick={() => void handleRekey()}
            >
              {activeStatus?.e2ee_enabled
                ? activeStatus.mls_rekey_required
                  ? 'Apply Pending Key Rotation Now'
                  : 'Rotate Session Keys (Post-Compromise Update)'
                : 'Initialize MLS Encryption Session'}
            </Button>
            {onRebootstrapSession &&
              effectiveHasLocalMlsState === false &&
              (activeStatus?.current_mls_epoch ?? 0) >= 1 && (
                <div className="rounded-[var(--radius-md)] border border-warning/40 bg-canvas p-3 space-y-2">
                  <p className="text-xs text-ink-secondary leading-relaxed">
                    Local encryption keys for this thread are unavailable on this browser. Re-establishing starts a fresh epoch so new messages work cleanly; earlier messages remain unreadable without prior device keys.
                  </p>
                  <Button
                    variant="secondary"
                    size="sm"
                    className="w-full"
                    loading={busyAction === 'rebootstrap'}
                    onClick={() => void handleRebootstrap()}
                  >
                    Re-establish Lost Encryption Session
                  </Button>
                </div>
              )}
          </div>
        )}
      </div>
    </Drawer>
  )
}
