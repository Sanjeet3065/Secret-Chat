# Project Overview — Privacy-Focused Real-Time Messaging Platform

**Working Title:** Privacy Messaging Platform *(final brand name intentionally undecided pending Owner confirmation)*  
**Phase:** `PHASE 01 — Requirement Analysis & System Architecture`  
**Target Clients:** Responsive Web Application (Phase 02–12) with Native Mobile Expansion via React Native + Expo (future phase compatibility engineered from Day 1)

---

## 1. Product Vision & Differentiation

Modern messaging platforms often force users into an uncomfortable trade-off:
- Phone-number-centric messengers leak personal phone numbers to every group participant and unknown contact.
- Public `@handle` or open-directory networks expose users to unsolicited spam, scraping, and harassment.
- Consumer web wrappers frequently degrade under poor networks, duplicate messages on reconnect, or route media inefficiently.

**Privacy Messaging Platform** delivers fast, reliable real-time communication with a distinctive, original product experience—explicitly avoiding visual or structural imitation of WhatsApp, Telegram, or other existing messaging apps—while enforcing strict privacy guarantees:
1. **Phone-Number Isolation by Architecture:** Phone numbers authenticate identity (via mandatory OTP verification during registration) and prevent multi-account abuse, but **never leak across the messaging graph**. Users interact solely via non-unique display names, private local contact nicknames, consent-based contact requests, and revocable invite links/QR codes.
2. **Minimal Group Exposure:** An ordinary group participant sees **only the display names** of other members in the group member list—no phone numbers, avatars, role badges, handles, or internal identifiers.
3. **Zero-Knowledge Server Storage for Content:** Messages, voice notes, images, and documents are designed for client-side end-to-end encryption (E2EE) so neither database administrators nor infrastructure logs can inspect user conversations.
4. **Audio-Only Simplicity & Speed:** Real-time calling is dedicated exclusively to crystal-clear 1:1 and group **audio calls** powered by LiveKit Cloud WebRTC SFU, eliminating video bandwidth contention and camera/screen-share privacy surfaces.

---

## 2. Core Functional Pillars

| Domain | Included Capabilities |
|---|---|
| **Identity & Auth** | Sign-up with mandatory Phone OTP, password sign-in, optional OTP sign-in, OTP password recovery, multi-device session tracking, per-session revocation, secure logout, full account deletion |
| **1:1 Real-Time Chat** | Instant WebSocket text delivery, sent/delivered/seen receipts, typing indicators, replies, forwarding, edits, deletes (for self/everyone), emoji reactions, client-side search, pinning, archiving, starring, disappearing messages, unread counters, mute, offline & multi-device sync |
| **Group Messaging** | Group creation, name & group photo, admin/member roles, add/remove members, invite links, QR invites, join approval, restrict-who-can-add, leave/delete group, admin ownership transfer, group E2EE key rotation, strict display-name-only ordinary member list |
| **Audio-Only Calling** | Individual (1:1) and group audio calls, incoming/outgoing ring signaling, accept/reject/end, mic mute/unmute, speaker selection, call history, missed call records, network adaptation, automatic reconnection |
| **Media & Voice** | Encrypted images, ordinary video attachments (no streaming/calling), PDFs, general documents, audio files, recorded voice messages, upload/download progress, size & MIME enforcement, private signed URLs |
| **Contacts & Discovery** | Display-name search (handling duplicate names safely), consent-based contact requests, accept/reject, block, report, private local nicknames, revocable invite links & QR codes, anti-scraping/anti-spam controls |
| **Status & Notifications** | Text & image status updates, 24h (configurable) expiry, viewer lists, granular status privacy, privacy-safe push notifications (no plaintext preview by default), per-chat/global mute preferences |

---

## 3. Strict Non-Goals & Exclusions

The following features are **permanently excluded** from architecture and implementation unless the Owner issues a formal scope amendment:
- **Video Calling:** Strictly excluded.
- **Camera Access for Live Calls:** Strictly excluded (Note: ordinary image/video file attachments uploaded from disk/picker are permitted as chat attachments, but no live WebRTC camera tracks or live video streaming).
- **Screen Sharing / Video Conferencing:** Strictly excluded.
- **Public Phone Directory / Reverse Phone Lookup:** Strictly excluded.
- **Public `@username` / Global `@handle` Discovery:** Strictly excluded.
- **Extra Cloud Providers Outside the Approved 5 Services:** Strictly excluded.

---

## 4. Target User Personas & Usage Scenarios

1. **Privacy-Conscious Community Member:** Joins neighborhood, alumni, or study groups without exposing their mobile number, profile picture, or role metadata to strangers in the roster.
2. **Distributed Team / Remote Audio Collaborator:** Relies on sub-300ms chat synchronization and low-latency group audio rooms across varying mobile/desktop networks without video overhead.
3. **Multi-Device User:** Operates simultaneously on desktop browser (office) and mobile web / future React Native app (commute), expecting consistent conversation history, read states, and clean session revocation.

---

## 5. High-Level Architectural Philosophy

- **Hot Path vs. Cold Path Separation:** Real-time messages, receipts, typing, presence, and call signals traverse persistent authenticated WebSockets (`wss://`) with Redis pub/sub routing. Account management, contact workflows, paginated history sync, and attachment presigning use REST APIs. Media bytes go directly between client and Supabase Storage; audio RTP packets go directly between client and LiveKit Cloud SFU.
- **Correctness Before Acknowledgements:** A message receives a `sent` acknowledgement only after PostgreSQL commits the ciphertext record with a canonical server sequence number.
- **Mobile-Ready From Day 1:** Backend contracts use cursor/sequence pagination, explicit API versioning (`/api/v1/`, `/ws/v1/`), platform-agnostic JWT Bearer headers, and standard JSON WebSocket frames designed for both Vite React Web and future React Native / Expo Dev Client consumers.
- **Cost & Tier Realism:** Development uses free tiers across the 5 approved providers, while production architecture explicitly documents free-tier constraints (most critically Render Free spin-down vs. persistent WebSockets, and Upstash monthly command limits).
