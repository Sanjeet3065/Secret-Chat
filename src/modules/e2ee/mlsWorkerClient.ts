/**
 * Offloads expensive RFC 9420 MLS TreeKEM & P-256 operations onto a dedicated Web Worker
 * in browsers while cleanly running in-process during Vitest / headless SSR environments.
 */
import type { MlsWorkerOp } from './mls.worker'
import type * as engine from './mlsEngine'

let workerInstance: Worker | null = null
let workerFailed = false
let reqSeq = 0
const pendingRequests = new Map<
  number,
  { resolve: (val: unknown) => void; reject: (err: Error) => void }
>()

function getWorker(): Worker | null {
  if (workerFailed || typeof Worker === 'undefined') {
    return null
  }
  if (!workerInstance) {
    try {
      workerInstance = new Worker(new URL('./mls.worker.ts', import.meta.url), {
        type: 'module',
      })
      workerInstance.onmessage = (
        event: MessageEvent<{ id: number; ok: boolean; result?: unknown; error?: string }>,
      ) => {
        const entry = pendingRequests.get(event.data.id)
        if (!entry) return
        pendingRequests.delete(event.data.id)
        if (event.data.ok) {
          entry.resolve(event.data.result)
        } else {
          entry.reject(new Error(event.data.error ?? 'MLS worker execution error.'))
        }
      }
      workerInstance.onerror = () => {
        workerFailed = true
        for (const [id, entry] of pendingRequests.entries()) {
          entry.reject(new Error('MLS worker crashed; falling back to local execution.'))
          pendingRequests.delete(id)
        }
        workerInstance?.terminate()
        workerInstance = null
      }
    } catch {
      workerFailed = true
      return null
    }
  }
  return workerInstance
}

async function runOp<R>(payload: MlsWorkerOp, directFallback: () => Promise<R>): Promise<R> {
  const w = getWorker()
  if (!w) {
    return directFallback()
  }
  const id = ++reqSeq
  try {
    return await new Promise<R>((resolve, reject) => {
      pendingRequests.set(id, {
        resolve: resolve as (val: unknown) => void,
        reject,
      })
      w.postMessage({ id, payload })
    })
  } catch {
    return directFallback()
  }
}

export const mlsWorkerClient = {
  generateDeviceIdentityRecord(args: Parameters<typeof engine.generateDeviceIdentityRecord>[0]) {
    return runOp({ op: 'generateDeviceIdentityRecord', args }, () =>
      import('./mlsEngine').then((m) => m.generateDeviceIdentityRecord(args)),
    )
  },
  generateKeyPackageBatch(deviceRecord: Parameters<typeof engine.generateKeyPackageBatch>[0], count: number) {
    return runOp({ op: 'generateKeyPackageBatch', args: { deviceRecord, count } }, () =>
      import('./mlsEngine').then((m) => m.generateKeyPackageBatch(deviceRecord, count)),
    )
  },
  buildInitialMlsSessionCommit(args: Parameters<typeof engine.buildInitialMlsSessionCommit>[0]) {
    return runOp({ op: 'buildInitialMlsSessionCommit', args }, () =>
      import('./mlsEngine').then((m) => m.buildInitialMlsSessionCommit(args)),
    )
  },
  buildRekeyMlsCommit(args: Parameters<typeof engine.buildRekeyMlsCommit>[0]) {
    return runOp({ op: 'buildRekeyMlsCommit', args }, () =>
      import('./mlsEngine').then((m) => m.buildRekeyMlsCommit(args)),
    )
  },
  joinMlsSessionFromWelcome(args: Parameters<typeof engine.joinMlsSessionFromWelcome>[0]) {
    return runOp({ op: 'joinMlsSessionFromWelcome', args }, () =>
      import('./mlsEngine').then((m) => m.joinMlsSessionFromWelcome(args)),
    )
  },
  applyMlsCommitToState(args: Parameters<typeof engine.applyMlsCommitToState>[0]) {
    return runOp({ op: 'applyMlsCommitToState', args }, () =>
      import('./mlsEngine').then((m) => m.applyMlsCommitToState(args)),
    )
  },
  encryptMlsApplicationPayload(
    args: Parameters<typeof engine.encryptMlsApplicationPayload>[0],
  ) {
    return runOp({ op: 'encryptMlsApplicationPayload', args }, () =>
      import('./mlsEngine').then((m) => m.encryptMlsApplicationPayload(args)),
    )
  },
  decryptMlsApplicationPayload(
    args: Parameters<typeof engine.decryptMlsApplicationPayload>[0],
  ) {
    return runOp({ op: 'decryptMlsApplicationPayload', args }, () =>
      import('./mlsEngine').then((m) => m.decryptMlsApplicationPayload(args)),
    )
  },
}
