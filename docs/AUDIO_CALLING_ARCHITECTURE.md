# Audio-Only Calling Architecture

**Document ID:** `AUDIO-ARCH-001`  
**Infrastructure:** LiveKit Cloud SFU + WebRTC + Opus + ICE/STUN/TURN  
**Clients:** `livekit-client 2.26.3`, `@livekit/components-react 2.9.26`, `@livekit/react-native 3.0.0` (Future Expo Dev Client), `livekit-api 2.0.1` (Python Backend)  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`

---

## 1. Strict Audio-Only Mandate & Enforcement Layers

The **Privacy Messaging Platform** supports **1:1 and group audio calls ONLY**. Video calling, live camera capture, live video streaming, and screen sharing are **permanently excluded** from all architecture layers:

1. **Client Media Capture Guardrail:** Clients invoke `navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true }, video: false })` exclusively. `getDisplayMedia` is never called.
2. **LiveKit Room & Token Cryptographic Enforcement:** When Django mints a LiveKit `AccessToken` via `livekit-api`, the `VideoGrants` claim explicitly enforces:
   - `can_publish = True`
   - `can_publish_sources = [TrackSource.MICROPHONE]` *(STRICTLY excludes `CAMERA`, `SCREEN_SHARE`, `SCREEN_SHARE_AUDIO`!)*
   - `can_subscribe = True`
   - `can_publish_data = False` (or limited to audio-call control metadata if needed; never video)
   - Because LiveKit Cloud enforces `canPublishSources` inside its signed JWT verification at the SFU edge, even a modified rogue client cannot publish a camera or screen-share track!
3. **Database Constraint:** `audio_calls.media_mode` carries `CHECK (media_mode = 'audio_only')`.
4. **LiveKit Cloud Room Policy:** Room creation configures max participants (e.g., 2 for 1:1, configurable cap e.g. 25–50 for group audio calls) and empty timeout (auto-close room after 60s when empty).

---

## 2. Why LiveKit Cloud SFU (Over Mesh or Backend Relay)

- **Zero Django Media Routing:** Audio RTP packets travel directly between clients and LiveKit Cloud edge SFUs over UDP/ICE. Django handles ONLY authentication, block/membership validation, call state persistence, WebSocket ring signaling, and short-lived LiveKit token generation.
- **Mesh vs. SFU Scaling:** P2P WebRTC mesh fails on group calls ($N$ participants require $N-1$ separate upstream audio encoders and ICE sessions). LiveKit's Selective Forwarding Unit (SFU) receives **1 upstream Opus stream** per active speaker and selectively forwards streams to listeners, keeping CPU and mobile battery overhead flat.
- **Global Edge ICE/STUN/TURN:** LiveKit Cloud manages distributed TURN relays over UDP/TCP/TLS 443 so callers behind strict symmetric NATs or corporate firewalls connect reliably without custom Coturn server management.

---

## 3. Call Signaling, Lifecycle & Reconnection Flows

### 3.1 Individual & Group Call State Machine
```mermaid
stateDiagram-v2
    [*] --> ringing : "POST /api/v1/calls/ (Caller joins room)"
    ringing --> active : "First callee accepts & joins"
    ringing --> missed : "35s ring timeout (no answer)"
    ringing --> rejected : "1:1 callee declines (or caller cancels)"
    active --> ended : "Last active participant leaves / owner ends"
    active --> failed : "Network unrecoverable / SFU disconnect"
```

### 3.2 Fast Room Connection Optimization (Target p95 ≤ 3s)
To minimize call setup delay:
1. **Single-Step Initiation:** `POST /api/v1/calls/` creates the `audio_calls` row, pre-creates the LiveKit room via `livekit-api` (or lets token auto-create on join to save one API RTT!), and returns the caller's `room_token` immediately in the HTTP response while asynchronously fanning out `call.incoming` over Django Channels WebSocket + Web Push VAPID.
2. **Pre-Warming Audio Permissions & Lazy SDK Prefetch:** Warm/load `livekit-client` asynchronously after app idle boot so initiating or accepting a call avoids cold JS chunk download delays.
3. **Short-Lived Tokens:** Call join tokens carry a **90-second TTL** (plus optional refresh endpoint while call remains active) to prevent stale token replay after a user leaves or is kicked from a group.

### 3.3 Call Controls, Network Recovery & History
- **Mic Mute / Unmute:** Uses LiveKit's `localParticipant.setMicrophoneEnabled(bool)` (unpublishes or mutes track cleanly without tearing down ICE transport).
- **Speaker / Audio Output Routing:** Uses browser `HTMLAudioElement.setSinkId()` / LiveKit `Room.switchActiveDevice('audiooutput', deviceId)` where supported (gracefully hidden on iOS Safari where OS controls speaker routing), and native audio session routing in future React Native.
- **Reconnection & Network Adaptation:** LiveKit handles ICE restarts across Wi-Fi $\leftrightarrow$ 4G/5G handoffs automatically (`RoomEvent.Reconnecting` / `RoomEvent.Reconnected`), keeping call state resilient.
- **Webhook Authoritative Cleanup:** Render exposes `POST /api/v1/webhooks/livekit/` (verified via LiveKit SHA-256 webhook signature) to reconcile `room_finished` / `participant_left` events cleanly even if a mobile browser crashes without sending `call.end`.
- **Call History & Missed Calls:** Persisted in `audio_calls` and `call_participants`; surfaced inside the Calls tab and optionally emitted as structured `call_log` entries inside conversation timelines.

---

## 4. Transport Encryption vs. True End-to-End Encrypted Audio (Critical Distinction)

> **Security Clarity Mandate:** Transport encryption (TLS + DTLS-SRTP) MUST NEVER be misrepresented as End-to-End Encryption (E2EE) against LiveKit Cloud.

| Security Layer | What It Protects | Can LiveKit Cloud SFU Decrypt Audio? |
|---|---|---|
| **TLS (HTTPS / WSS)** | API calls & WebSocket signaling between Client $\leftrightarrow$ Render & Client $\leftrightarrow$ LiveKit signaling | Yes (terminates at server/SFU) |
| **DTLS-SRTP (Standard WebRTC)** | RTP audio packets in transit between Client $\leftrightarrow$ LiveKit SFU | **Yes.** SFU terminates DTLS-SRTP to inspect headers and forward streams. |
| **Client-Side E2EE (`ExternalE2EEKeyProvider` / `RNKeyProvider`)** | Encrypts Opus audio frame payloads **inside the client before SRTP** using a shared room E2EE key | **No.** LiveKit SFU sees only unencrypted RTP header framing and opaque encrypted audio payloads! |

### 4.1 LiveKit Client-Side E2EE Implementation & Verified Compatibility Caveats
1. **Web Setup:** Configure `Room` with `ExternalE2EEKeyProvider` and a Vite-bundled Web Worker (`new Worker(new URL('livekit-client/e2ee-worker', import.meta.url))`). Room audio encryption keys are distributed **strictly through the platform's E2EE messaging layer** (never sent to Django or LiveKit Cloud!) and rotated on participant leave/kick!
2. **React Native Setup (Future Mobile):** Browser Web Workers do NOT exist in React Native. Mobile MUST use `@livekit/react-native`'s native `RNKeyProvider` + `RNE2EEManager` inside an Expo Dev Client build.
3. **Verified Impact on Audio Resilience (RED Disabled):** LiveKit documentation confirms that enabling E2EE **automatically disables RED (Redundant Audio Data)** because the SFU cannot parse/rewrite encrypted frame envelopes between RED and Opus. Opus in-band FEC remains active inside the encrypted frame, keeping moderate packet-loss recovery intact while preserving true confidentiality.
4. **Browser Support & Downgrade Prevention Rule:**
   - **Supported:** Chromium-based browsers (Chrome, Edge, Brave) and Safari 15.4+ (`RTCRtpScriptTransform`).
   - **Lagged / Incomplete Parity:** Firefox support for `RTCRtpScriptTransform` / WebRTC Insertable Streams has historically lagged and varies by release version.
   - **Strict Anti-Downgrade Rule:** Before joining an E2EE call, the client runs capability detection (`isE2EESupported()`). If E2EE is enforced for the call and the browser lacks required Encoded Transform APIs, the client **MUST NOT silently fall back to non-E2EE DTLS-SRTP**. It blocks call join with a clear explanation (`"Your browser does not support end-to-end encrypted audio calls. Use Chrome, Edge, Safari, or the mobile app."`), preventing silent security downgrades.

---

## 5. Audio Quality Tuning, Privacy Isolation & Rate Limiting

- **Call Privacy & Ephemeral Participant Identity:** LiveKit `AccessToken` `identity` uses an **ephemeral per-call UUID (`call_participants.call_participant_token`)**—never phone numbers, `auth_user_id`, or `internal_user_id`—and sets `name` strictly to `display_name` with empty `metadata`. Group call participant UIs display ONLY `display_name` and speaking indicators (no photos, avatars, roles, or phones).
- **Opus Configuration:** Default speech-optimized Opus profile (`audioPreset: AudioPresets.speech` ~24–32 kbps mono, DTX enabled to save bandwidth during silence; music/high-quality toggle up to 48–64 kbps optional).
- **Anti-Harassment & Rate Limiting:** Upstash Redis restricts call initiation bursts (e.g., max 5 new call invites/minute per user; max 1 active ringing call per 1:1 pair), and backend checks `blocked_users` + `contacts` consent before creating rooms, emitting `call.incoming` WebSocket events, or sending Web Push call alerts, protecting users from call spam and LiveKit Free-tier minute exhaustion (5,000 participant-minutes/month).
