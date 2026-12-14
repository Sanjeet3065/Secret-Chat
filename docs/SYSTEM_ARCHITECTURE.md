# System Architecture

**Document ID:** `SYS-ARCH-001`  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`

---

## 1. Architectural Overview

The **Privacy Messaging Platform** uses a **decoupled, event-driven real-time architecture** built strictly across five cloud services. Each service owns a single well-defined plane:

1. **Client Presentation & Cryptography Plane (Vercel -> Browser / Future Expo):** UI rendering, local encrypted cache (IndexedDB / SQLite), client-side E2EE cryptography, WebSocket connection manager, direct encrypted blob upload/download, and WebRTC audio peer connection.
2. **Application Signaling & Business Logic Plane (Render -> Django + DRF + Channels ASGI):** Authoritative JWT authentication against Supabase JWKS, phone-number privacy enforcement, group RBAC, idempotent message persistence, WebSocket fan-out, call signaling, LiveKit token minting, and Supabase Storage signed URL issuance.
3. **Durable State, Identity & Blob Plane (Supabase):** PostgreSQL relational store (via Supavisor connection pool), Supabase Auth (`auth.users` isolated phone identity + OTP), and private Supabase Storage buckets.
4. **Ephemeral Messaging Bus & Rate-Limit Plane (Upstash Redis):** `channels_redis` channel layer (`rediss://`), online presence TTLs, typing indicators, sliding-window rate limiters, and JWKS/session revocation caches.
5. **Real-Time Audio Transport Plane (LiveKit Cloud):** Globally distributed WebRTC SFU, ICE/STUN/TURN relays, Opus audio forwarding, and optional client-side E2EE frame transport.

---

## 2. High-Level System Topology

```mermaid
flowchart LR
    subgraph Client["Client Runtime (Browser SPA via Vercel / Future RN Expo)"]
        UI["React 19 + TS + Tailwind v4 UI"]
        E2EE["Client E2EE Engine & Key Store (IndexedDB / SecureStore)"]
        WSClient["WebSocket Manager (Reconnect + Offline Queue)"]
        LKClient["LiveKit WebRTC Audio Client (Mic Only)"]
    end

    subgraph Edge["Static Hosting"]
        Vercel["Vercel CDN (Static SPA + Assets)"]
    end

    subgraph AuthStorage["Supabase Platform"]
        SupaAuth["Supabase Auth (OTP + ES256/RS256 JWKS + auth.users)"]
        SupaDB["Supabase PostgreSQL (Supavisor Pool + RLS)"]
        SupaStore["Supabase Storage (Private Encrypted Buckets)"]
    end

    subgraph Backend["Render Web Service (ASGI / Uvicorn)"]
        DjangoHTTP["Django REST Framework API (/api/v1/*)"]
        DjangoWS["Django Channels Consumers (/ws/v1/connect/)"]
        PrivacyLayer["Privacy & Allowlist Serializer Boundary"]
    end

    subgraph CacheBus["Upstash Serverless Redis (rediss:// TLS)"]
        ChannelLayer["channels_redis Channel Layer"]
        RedisState["Presence, Typing, Rate Limits, Revocation Cache"]
    end

    subgraph AudioPlane["LiveKit Cloud"]
        LKSFU["LiveKit WebRTC SFU + STUN/TURN (Audio-Only Grants)"]
    end

    Vercel -->|Serves SPA| UI
    UI <-->|Direct Auth & Refresh| SupaAuth
    WSClient <-->|"WSS Real-Time Chat, Receipts, Call Signals"| DjangoWS
    UI <-->|"HTTPS REST (History, Contacts, Tokens, Signed URLs)"| DjangoHTTP
    E2EE <-->|Encrypted Blobs via Short-Lived Signed URL| SupaStore
    LKClient <-->|"DTLS-SRTP / E2EE Opus Audio + ICE/TURN"| LKSFU

    DjangoHTTP --> PrivacyLayer
    DjangoWS --> PrivacyLayer
    DjangoHTTP -->|Verify JWKS / Token| SupaAuth
    DjangoWS -->|Verify JWKS / Token| SupaAuth
    DjangoHTTP <-->|Async/Pooled SQL| SupaDB
    DjangoWS <-->|Async ORM / Psycopg| SupaDB
    DjangoWS <-->|Pub/Sub Group Fan-out| ChannelLayer
    DjangoHTTP <-->|Rate Limits & Cache| RedisState
    DjangoWS <-->|Presence & Typing| RedisState
    DjangoHTTP -->|Mint Audio-Only Room JWT| LKSFU
```

---

## 3. Plane Separation Principles

### 3.1 Why Django Never Touches Media Bytes or Audio RTP
- **Attachments:** Client encrypts files locally -> requests short-lived signed upload URL from Django -> uploads encrypted ciphertext directly to Supabase Storage. Routing 25 MB uploads through Render's 512 MB RAM Python workers would cause memory spikes and head-of-line blocking.
- **Audio Calls:** Client requests short-lived LiveKit token from Django -> connects directly to LiveKit Cloud SFU over UDP/ICE/TURN. Routing audio through Django would destroy call latency and exhaust server CPU/bandwidth.

### 3.2 Hot Path vs. Cold Path
| Operation Type | Transport Protocol | Path |
|---|---|---|
| Login, OTP verification, password reset | HTTPS | Client $\leftrightarrow$ Supabase Auth directly |
| Real-time message send/receive, receipts, typing, call ring/accept/reject, live group roster diffs | Persistent WebSocket (`wss://`) | Client $\leftrightarrow$ Render (Django Channels) $\leftrightarrow$ Upstash + Supabase DB |
| Initial bootstrap, paginated message history, contact search, group admin edits, media presigning, LiveKit room token | HTTPS REST (`/api/v1/*`) | Client $\leftrightarrow$ Render (DRF) $\leftrightarrow$ Supabase DB / Upstash |
| Encrypted image/doc/voice file transfer | HTTPS Direct Transfer | Client $\leftrightarrow$ Supabase Storage (via short-lived signed URL) |
| Audio call voice media | WebRTC (UDP / ICE / DTLS-SRTP) | Client $\leftrightarrow$ LiveKit Cloud SFU |

---

## 4. Core End-to-End Flows

### 4.1 Authenticated WebSocket Bootstrap & Message Delivery
```mermaid
sequenceDiagram
    participant C1 as Sender Client
    participant SupaA as Supabase Auth
    participant WS as Django Channels (ASGI)
    participant DB as Supabase PostgreSQL
    participant Redis as Upstash Redis
    participant C2 as Recipient Client

    C1->>SupaA: Sign in / Refresh Session
    SupaA-->>C1: Short-lived Access JWT (ES256)
    C1->>WS: WSS Connect (?token or first auth frame)
    WS->>WS: Verify JWT via cached JWKS + check session revocation
    WS->>Redis: Register active device channel & online presence
    C1->>C1: Encrypt plaintext -> Ciphertext Envelope
    C1->>WS: msg.send { client_msg_id, conversation_id, ciphertext }
    WS->>DB: TX: Validate membership + increment seq + INSERT idempotent
    DB-->>WS: COMMIT OK (server_msg_id, seq_num, server_ts)
    par Fan-out & Sender ACK
        WS->>Redis: channel_layer.group_send(conv_channel, msg.new)
        Redis-->>WS: Deliver to Recipient ASGI worker
        WS-->>C2: msg.new { server_msg_id, seq_num, ciphertext }
        WS-->>C1: msg.ack { client_msg_id, server_msg_id, seq_num, status: "sent" }
    end
    C2->>C2: Decrypt locally & store
    C2->>WS: receipt.delivered { server_msg_id }
    WS->>DB: Persist delivered state
    WS-->>C1: receipt.update { server_msg_id, status: "delivered" }
```

### 4.2 Audio-Only Call Setup Flow
```mermaid
sequenceDiagram
    participant Caller as Caller Client
    participant API as Django REST / WS
    participant LK as LiveKit Cloud SFU
    participant Callee as Callee Client

    Caller->>API: POST /api/v1/calls/ (target_conversation_id, call_type="audio")
    API->>API: Verify membership, not blocked, rate limit
    API->>API: Create audio_calls record (ringing) + random room_id
    API-->>Caller: { call_id, livekit_url, room_token (MIC ONLY, 90s TTL) }
    API-->>Callee: WS call.incoming { call_id, caller_display_name, conversation_id }
    Caller->>LK: WebRTC Connect (Audio Track Only, E2EE Key via E2EE channel)
    Callee->>API: WS call.accept { call_id } + POST /api/v1/calls/{id}/token/
    API-->>Callee: { livekit_url, room_token (MIC ONLY, 90s TTL) }
    Callee->>LK: WebRTC Connect (Audio Track Only)
    LK-->>Caller: Participant Audio Subscribed
    LK-->>Callee: Participant Audio Subscribed
```

---

## 5. Multi-Device & Future Mobile Compatibility

- **Device-Centric Model:** Every login registers a distinct `device_id` bound to a `user_session`. WebSocket groups target both `user_<internal_id>` (all active devices of user) and `device_<device_id>` (device-specific E2EE key packages and revocation notices).
- **Shared API Contract:** All REST endpoints and WebSocket JSON schemas avoid browser-specific assumptions (e.g., relying on explicit `Authorization: Bearer <jwt>` headers on REST rather than cross-site cookies, making Vercel $\to$ Render CORS clean and React Native / Expo integration seamless).
- **WebSocket Auth Caution:** Passing JWTs in query strings (`?token=...`) can expose tokens in proxy access logs. Therefore, the platform prefers **first-frame WebSocket authentication** (`auth.hello { access_token, device_id }`) immediately after TCP/WSS handshake (with a strict 5-second auth timeout) or `Sec-WebSocket-Protocol` subprotocol token passing—avoiding token exposure in URLs and Render access logs! (See [AUTHENTICATION_SECURITY.md](AUTHENTICATION_SECURITY.md)).
