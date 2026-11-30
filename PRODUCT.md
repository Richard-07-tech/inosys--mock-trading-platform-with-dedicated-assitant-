# Product Context: Deepgram Voice STT & Escalation Assistant

## Purpose & Problem Solved
A production-grade, highly responsive voice assistant interface integrating Deepgram Nova-3 speech-to-text (live microphone stream & batch file transcription) with a low-latency LLM (Groq / fallbacks). It provides real-time interim and final transcriptions, immediate spoken-friendly assistant answers, and seamless technical escalation with SQLite ticket persistence when queries fall outside the model's domain.

## Users & Personas
1. **End User / Client:** Speaks into the mic or uploads recordings; reads transcription and assistant answers; reviews escalated tickets in "My Queries" with clear status badges (`Open`, `In Progress`, `Answered`) and unread notifications.
2. **Technical Support Engineer:** Uses the role-gated "Tech Dashboard" to view, filter, investigate, answer, and edit answers on escalated queries with complete audit tracking.

## Surface Mode & Nature
- **Surface Mode:** `Operate` (Functional application / dashboard tool, not a promotional landing page).
- **Primary Goal:** Clarity, scanability, low cognitive load, zero lag, precise visual hierarchy, and tactile feedback.
- **Tone:** Professional, focused, modern, calm, utilitarian, and confident.

## Key Workflows
1. **Live Mic & Speech Interaction:** Connects WebSocket, streams 16kHz PCM audio, displays interim transcriptions in italics, commits final text, streams LLM reply with cursor.
2. **Escalation Notification:** Displays a distinct spoken/ticket notification banner when an issue is escalated to the human team.
3. **Ticket Management ("My Queries"):** Chronological list of user tickets with real-time status badges and one-click viewing that marks tickets as read.
4. **Tech Dashboard:** Status filtering, inline reply textarea, status update selector, and revision audit history drawer.
5. **Batch File Upload:** Drag/drop/select audio files, language configuration, and formatting controls with TXT/SRT/JSON exports.
