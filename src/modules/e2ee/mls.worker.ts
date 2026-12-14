import {
  applyMlsCommitToState,
  buildInitialMlsSessionCommit,
  buildRekeyMlsCommit,
  decryptMlsApplicationPayload,
  encryptMlsApplicationPayload,
  generateDeviceIdentityRecord,
  generateKeyPackageBatch,
  joinMlsSessionFromWelcome,
} from './mlsEngine'

export type MlsWorkerOp =
  | {
      op: 'generateDeviceIdentityRecord'
      args: Parameters<typeof generateDeviceIdentityRecord>[0]
    }
  | {
      op: 'generateKeyPackageBatch'
      args: { deviceRecord: Parameters<typeof generateKeyPackageBatch>[0]; count: number }
    }
  | {
      op: 'buildInitialMlsSessionCommit'
      args: Parameters<typeof buildInitialMlsSessionCommit>[0]
    }
  | { op: 'buildRekeyMlsCommit'; args: Parameters<typeof buildRekeyMlsCommit>[0] }
  | { op: 'joinMlsSessionFromWelcome'; args: Parameters<typeof joinMlsSessionFromWelcome>[0] }
  | { op: 'applyMlsCommitToState'; args: Parameters<typeof applyMlsCommitToState>[0] }
  | {
      op: 'encryptMlsApplicationPayload'
      args: Parameters<typeof encryptMlsApplicationPayload>[0]
    }
  | {
      op: 'decryptMlsApplicationPayload'
      args: Parameters<typeof decryptMlsApplicationPayload>[0]
    }

interface WorkerRequestEnvelope {
  id: number
  payload: MlsWorkerOp
}

interface WorkerResponseEnvelope {
  id: number
  ok: boolean
  result?: unknown
  error?: string
}

export async function dispatchMlsOp(payload: MlsWorkerOp): Promise<unknown> {
  switch (payload.op) {
    case 'generateDeviceIdentityRecord':
      return generateDeviceIdentityRecord(payload.args)
    case 'generateKeyPackageBatch':
      return generateKeyPackageBatch(payload.args.deviceRecord, payload.args.count)
    case 'buildInitialMlsSessionCommit':
      return buildInitialMlsSessionCommit(payload.args)
    case 'buildRekeyMlsCommit':
      return buildRekeyMlsCommit(payload.args)
    case 'joinMlsSessionFromWelcome':
      return joinMlsSessionFromWelcome(payload.args)
    case 'applyMlsCommitToState':
      return applyMlsCommitToState(payload.args)
    case 'encryptMlsApplicationPayload':
      return encryptMlsApplicationPayload(payload.args)
    case 'decryptMlsApplicationPayload':
      return decryptMlsApplicationPayload(payload.args)
  }
}

interface WorkerScopeLike {
  postMessage: (message: unknown) => void
  onmessage: ((event: MessageEvent<WorkerRequestEnvelope>) => void) | null
}

if (
  typeof window === 'undefined' &&
  typeof self !== 'undefined' &&
  typeof (self as unknown as WorkerScopeLike).postMessage === 'function'
) {
  const workerScope = self as unknown as WorkerScopeLike
  workerScope.onmessage = async (event: MessageEvent<WorkerRequestEnvelope>) => {
    const { id, payload } = event.data
    try {
      const result = await dispatchMlsOp(payload)
      const response: WorkerResponseEnvelope = { id, ok: true, result }
      workerScope.postMessage(response)
    } catch (err) {
      const response: WorkerResponseEnvelope = {
        id,
        ok: false,
        error: err instanceof Error ? err.message : 'MLS worker operation failed.',
      }
      workerScope.postMessage(response)
    }
  }
}
