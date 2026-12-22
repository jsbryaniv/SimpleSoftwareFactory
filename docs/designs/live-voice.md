# Live voice with the Overseer, all local

Status: **proposal, for the owner's approval.** This is a plan. Nothing here is built. It follows the voice-notes
card (local Whisper in, local Piper out, `speech.py`) and the top-level agents (the Overseer, the Secretary and
the Advisor).

## 1. What the owner gets

The owner talks to the Overseer out loud and hears her answer in a few seconds, with nothing leaving the GPU machine for
speech. A fast local talker (the Qwen model that the workers already run on, on llama.cpp) answers the simple
questions straight from the board digest. Real work, and anything that needs a decision, goes to the Overseer as
a normal message, and her answer is read back when it arrives. Claude Code turns are too slow for live talk, so
they are never in the loop of a spoken answer.

## 2. Decisions, one recommendation each

| # | Question | Recommendation | Why |
|---|---|---|---|
| D1 | Where does the call happen? | **A voice page the platform serves** (the browser's microphone, over the platform's existing web server and HTTPS through `tailscale serve`). A Discord voice channel stays as a later option. | Discord now requires end-to-end encryption on voice (DAVE), and Python receive for it is not proven (see §10). The page keeps the audio on this machine and needs no Discord voice code. |
| D2 | Speech to text | `faster-whisper` through the existing speech service, one request per utterance. `large-v3-turbo` on the GPU if VRAM allows, else `small` on the CPU. | Already built and tested; measure the VRAM first (§7). |
| D3 | Deciding when the owner has stopped talking | A small voice-activity model on the CPU (Silero VAD is the usual choice), with an end-of-speech silence window of about 500 ms. | The silence window is the biggest single cost in the latency budget; it is tunable. |
| D4 | The talker | The local Qwen model on llama.cpp, in its **own slot** (§7), through its streaming chat endpoint. No Claude Code. | It is the model already on the GPU; a talk turn needs one short generation, not an agent run. |
| D5 | Text to speech | Piper, the existing voice, **one sentence at a time** so the first sentence plays while the rest is being made. | Piper is fast on the CPU; sentence streaming hides the rest of the generation time. |
| D6 | GPU sharing | llama.cpp with `--parallel 2`: slot 1 for the talker, slot 2 for the workers. | Lets a talk turn start while a worker runs. Costs context per slot (§7). |
| D7 | Whose session does the talker use? | **No session.** Each turn is a stateless call: a fixed system prompt, the digest (cached as a prefix), and the last 20 turns of this conversation kept in the state store. | A session would grow and compact; the talker needs no memory beyond the recent turns, and the Overseer keeps the long memory. |
| D8 | The handoff | A tool, `queue_to_overseer`, adds a message to the Overseer tagged with the voice session. Her reply, when it lands in `#overseer`, is routed back to that session and read aloud. | Reuses the message queue and the Overseer's existing run; no new agent. |
| D9 | The talker's tools | Three only: `read_digest` (the cached digest, refreshed when it changes), `queue_to_overseer`, and `end_session`. No board writes, no pause, no posting outside the voice session. | The charter's boundaries: spending, publishing and contacting anyone stay out of reach of any voice turn. |

## 3. The pieces and the audio path

```
The owner's browser (mic) ──WebSocket, 16 kHz PCM──▶ voice server (on the GPU machine)
                                                  │ VAD: find end of each utterance
                                                  ▼
                                   speech service: /transcribe (faster-whisper)
                                                  │ text
                                                  ▼
                       talker: Qwen on llama.cpp, slot 1, streaming tokens
                          │ tool: queue_to_overseer ──▶ message queue ──▶ Overseer run
                          │                                              │ reply in #overseer
                          │ ◀────────────── routed back to this session ◀┘
                          ▼ sentences
                   speech service: /speak (Piper), one sentence at a time
                          │ WAV chunks
                          ▼
The owner's browser (speaker) ◀── WebSocket
```

- **Browser page.** One page per owner, served by the platform's web server, behind the same password as the other
  pages. It captures the microphone, streams PCM over a WebSocket, and plays the WAV chunks it receives.
  Opened from the phone, it needs a tap to start (mobile browsers will not capture audio without one).
- **Voice server.** A new small module next to the chat web engine. It holds one voice session at a time, runs the
  VAD, calls the speech service, drives the talker, and streams the sentences back. It is a separate process from
  the Overseer so a slow model never blocks the dispatcher.
- **Speech service.** Unchanged in shape: `/transcribe` and `/speak` already exist. Add per-request timing to the
  response so the latency harness (B7) can read each stage.
- **Talker.** A streaming client for llama.cpp's chat endpoint. The system prompt and the digest form a fixed prefix,
  so llama.cpp can reuse its cached attention state (`cache_prompt`) across turns: only the new words are processed.

## 4. Latency budget

These are **estimates, not measurements.** No GPU is available to the worker that wrote this, and the numbers come
from typical figures for the models named. B7 measures them on the GPU machine before anything is called done.

| Stage | Estimate | Note |
|---|---|---|
| End-of-speech silence window | 400–600 ms | Set by D3; the largest fixed cost. |
| Speech to text, a 3-second utterance | 200–400 ms (turbo, GPU) · 800–1500 ms (small, CPU) | Depends on the VRAM choice in §7. |
| Talker, time to first token | 150–400 ms with the digest cached · 1500 ms or more without | The cache is essential; without it the digest is re-read every turn. |
| First sentence generated | 100–300 ms more | Streaming stops the rest of the reply from holding up the first sentence. |
| Text to speech, first sentence | 80–200 ms | Piper on the CPU. |
| Audio transport and playback | 50–150 ms | On the local network and Tailscale. |
| **Total to first audio** | **about 1.0–2.0 s** | The target is under 2 s. If the GPU is shared with a busy worker, the talker's share of compute shrinks and this budget is at risk (§7). |

A turn that needs the Overseer is a different case: her answer takes minutes. The talker says it has passed the
request on, and reads the answer when it arrives. Nothing waits on the Overseer.

## 5. The talker's prompt and tools

- **Prompt.** Short and spoken: answer in one or two sentences, no markdown, no lists, numbers said as words. It
  knows the owner's name and the projects listed in the digest. It is told plainly what it may not do (§9).
- **`read_digest`.** Returns the digest the platform already writes (`build_digest`, the same one the Overseer
  reads). It is in the cached prefix, refreshed when it changes, so the talker does not call it for every turn.
- **`queue_to_overseer(text)`.** Adds the message to the Overseer's queue, tagged `voice:<session>:<turn>`, and
  starts her run. It is the only way a voice turn causes work to happen.
- **`end_session`.** Ends the voice session and stops the server's listening. It does not touch any project.

## 6. The handoff, and the read-back

1. A turn the talker cannot answer from the digest, or any request that changes something, becomes
   `queue_to_overseer`. The talker says so aloud: "I've passed that to the Overseer; I'll read you her answer."
2. The Overseer's run answers the message. Her reply is stored as a post in `#overseer`, as now, with the same tag.
3. The router sends a reply tagged to a live voice session back to that session's voice server, which speaks it.
   If the session has ended, the reply stays in `#overseer` as text, and nothing is lost.
4. The talker's conversation records the handed-over request and its answer, so the next turn can refer to them.

The Overseer does not know she is speaking. She gets an ordinary message with the tag, and writes an ordinary reply.

## 7. GPU and slot sharing

- **The problem.** One GPU runs the llama.cpp server, which today runs with `--parallel 1`: one request at a time. A
  worker's long run would make every talk turn wait for it.
- **Recommendation: `--parallel 2`.** Slot 1 is the talker's; slot 2 is for the workers' runs. llama.cpp splits the
  context window between slots, so each slot gets half. The example's `context = 131072` gives 65536 per slot; the
  card's 262k window gives 131072 per slot. **This needs measuring:** the digest of a busy install plus the talker's
  recent turns must fit in the talker's slot with room to spare. If it does not, the
  talker gets its own context size on a second server, which the VRAM may not allow.
- **Workers wait, not the talker.** Workers already queue on the platform side. When the talker is active, the
  dispatcher's worker starts are not delayed. A worker that is mid-run on slot 2 keeps running.
- **VRAM.** A 4090 has 24 GB. The llama.cpp model, its KV cache for two slots, and `large-v3-turbo` in half precision
  together may not fit; the turbo model in `int8_float16` is smaller. B7 measures peak VRAM with the server, Whisper
  and Piper loaded. If it is too tight, Whisper goes to the CPU (`small`), which costs about 0.5–1 s on the budget.
- **Compute.** Two busy slots share the same compute. A long worker prompt slows the talker's tokens per second. The
  budget in §4 assumes a quiet slot 2; B7 measures the case with a worker running.

## 8. Whose session

- The **talker** has no Claude Code session and no compaction. Its context per turn is: the fixed prompt, the cached
  digest, and the last 20 turns of this conversation. Turns older than that are dropped; the Overseer keeps the
  record.
- The **Overseer** keeps her own session, as now. The voice-tagged messages join her queue like any other.
- Nothing is shared between the talker and a worker or a manager.

## 9. Guardrails (the charter's boundaries, for voice)

- A voice turn cannot spend money, publish or post anything, contact anyone outside the owner, create accounts, or
  change a charter. The talker's tool set (§5) has none of these.
- Anything the charter says to ask about comes from the Overseer, who escalates it to the owner as today. The talker
  never says yes on the owner's behalf.
- The talker is told not to invent project facts. What it says about a project comes from the digest or it says it
  does not know.
- The voice page is behind the platform's password. Audio is kept only as long as the turn needs it: nothing is
  written to disk except the transcript text in the state store, and it is pruned with the other stored messages.

## 10. Risks and what I could not check

- **Discord voice receive.** `discord.py` does not receive voice. `discord-ext-voice-recv` is an experimental extension
  ([PyPI](https://pypi.org/project/discord-ext-voice-recv/)); its issues list shows realtime-keeping problems, and I
  found no note of support for DAVE. Discord's [voice documentation](https://docs.discord.com/developers/topics/voice-connections)
  says clients must support DAVE to take part in voice calls. Python bindings for DAVE exist
  ([dave.py](https://github.com/DisnakeDev/dave.py), built on Discord's libdave, which needs vcpkg;
  [pydave](https://pypi.org/project/pydave/), a pure-Python DAVE implementation at version 0.1.1 that leaves out
  the voice gateway). Combining those with a receive path is a research spike, not a build step. This is why D1
  recommends the page.
- **Phone behaviour.** A locked phone usually stops a browser page's microphone. Live talk from a pocket may not
  work; a talk from the desk will. The owner should confirm this is acceptable (question 2).
- **Measured numbers.** Every number in §4 and §7 is an estimate. Nothing was run on the GPU.
- **Context per slot.** Halving the context per slot may cut the digest of a large install. The card's
  262k window makes the figure above 131k, but this is untested.
- **Recent web findings.** The search results on DAVE and the receive extension may be out of date; the status of
  both should be checked again before B8 starts.

## 11. Build cards

Each is a card of its own, in the order shown. B1 to B7 deliver the web-page version; B8 is the Discord option.

1. **B1 Voice page and audio path.** The page (mic capture, playback, the start tap), the WebSocket, and the voice
   server's session handling. Tests with a stubbed speech service and a fake microphone stream.
2. **B2 Utterance detection.** The VAD, the silence window as a setting, and the split of a stream into utterances.
   Tests on recorded silence and speech clips.
3. **B3 Talker service.** The streaming llama.cpp client, the cached prefix, the last-20-turns store, the prompt, and
   the three tools. Tests with a stubbed model server, including the cache being used on the second turn.
4. **B4 Handoff and read-back.** The voice tag on messages, the router that sends an Overseer reply back to its voice
   session, and the fallback to `#overseer` text when the session has ended.
5. **B5 Sentence-level speech.** Splitting the talker's stream into sentences, calling `/speak` for each, and
   playing the chunks in order.
6. **B6 Slot sharing.** The `--parallel 2` setting, the per-slot context check at install, and a health warning when
   the digest does not fit the talker's slot.
7. **B7 Latency and VRAM acceptance on the GPU machine.** The timing harness, with the speech service returning stage
   timings. Acceptance: under 2 s to first audio with a quiet worker slot, and a recorded number with a worker busy.
8. **B8 Discord voice (optional).** Only if the owner wants a Discord channel as well. Starts with a spike on
   DAVE-capable receive (§10) and is decided after B7.
9. **B9 Docs and boundary tests.** `setup.md` and `design.md` sections; tests that the talker's tool set cannot write
   the board, post elsewhere, or pause work.

## 12. Questions for the owner

1. **Page or Discord?** The recommendation is the browser page (D1). Say if you want Discord first.
2. **Phone locked?** Is a talk from a locked phone unnecessary? (Browsers usually stop the microphone then.)
3. **`--parallel 2`?** It halves the context per slot. OK to test it on the GPU machine as part of B6, with the digest size
   as the limit?
4. **Whisper size.** `large-v3-turbo` on the GPU if the VRAM fits, else `small` on the CPU. Is the slower CPU version
   acceptable?
5. **The talker's reach.** Recommended: it hands work to the Overseer only, never straight to a manager. Agreed?
