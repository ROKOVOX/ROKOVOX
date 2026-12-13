# Architecture

The Qt desktop app manages per-game configuration, character and NPC routing, and the audio library. The live path captures video through DirectShow or reads local video, crops the subtitle region, recognizes it with Windows OCR, and passes admissible text through subtitle state, character resolution and the dialogue scheduler.

The scheduler feeds PCM from the exact or compatible local cache or from a configured ElevenLabs route. A PortAudio callback mixes the ordered PCM output. Offline mode uses local data only and skips unavailable lines. Game profiles own their characters and cache. Credential Manager stores the key separately. Local diagnostics and profile exchange use separate formats and retention rules.
