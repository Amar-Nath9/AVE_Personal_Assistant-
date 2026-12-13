# Milestone 5 · Duplex voice setup and verification

## Windows SDK

The official Flutter Git tag 3.38.10 is installed at `%USERPROFILE%\dev\flutter` under `the Windows user`. Revision `c6f67dede3d4aa1aa7a69dd56a3494a5cde6cc80` reports Dart 3.10.9. Use the project's Android SDK at `C:\Android` and Java 17. Gradle provisioned NDK 28.2.13676358.

The new SDK bin directory is first in User PATH. Windows builds a new shell's PATH from Machine PATH followed by User PATH. The older Machine entry can still take precedence. Prepend the new bin directory for a shell whose effective PATH lists the older version first.

```powershell
$env:Path = "$env:USERPROFILE\dev\flutter\bin;$env:Path"
where.exe flutter
flutter --version
```

## Android compatibility

`livekit_client` is pinned to 2.8.0. Flutter's 3.38.10 SDK `integration_test` plugin declares minSdk 24 and participates in the ordinary app manifest merge. Keep it outside the API 23 app's dependency graph. Use Dart unit/widget tests and a device-specific acceptance check for the API 23 app. The merged debug manifest reports minSdk 23 and targetSdk 36.

On Windows, Kotlin's incremental compiler can fail when Pub cache sources are on C: and the checkout is on D:. For one build, set the Gradle project property below before invoking Flutter, or keep the Pub cache on the checkout drive.

```powershell
[Environment]::SetEnvironmentVariable('ORG_GRADLE_PROJECT_kotlin.incremental','false','Process')
flutter build apk --debug
```

## Verification

- Baseline Python `uv sync --all-packages` and `docker compose config -q` passed. Pytest reported 137 passed and 115 skipped without the provisioned database and deployment fixtures.
- Baseline Flutter format and analyze passed. Flutter tests reported 35 passed.
- Live Tailscale voice, benchmarks and hardware latency gates remain pending. The Motorola was visible to ADB, and the existing Hub's loopback health endpoint was down during preflight. The dedicated voice media identity must be provisioned for the live gate.


## Private media setup

1. Keep the existing Hub Serve route proxying private HTTPS to Windows loopback port 8000. Store a one-time Tailscale enrollment key in `<workspace>\secrets\voice\tailscale-authkey`. Allow only intended devices to reach the sidecar over HTTPS 443, UDP 7882 and TCP 7881.
2. Start `docker compose --profile duplex up -d voice-tailnet`. Read the sidecar IPv4 with `docker compose exec voice-tailnet tailscale ip -4`. Render both IP replacements in `deploy/voice/livekit.yaml` into `../secrets/voice/livekit.yaml`. The default Hub bridge candidate is 172.30.94.10. Use a non-overlapping subnet.
3. The shared LiveKit key map stays in the operator secret mount. LiveKit copies its read-only source into a 0600 tmpfs file. Set `AVE_DUPLEX_ENABLED=true` and the exact sidecar origin in `AVE_LIVEKIT_WSS_URL`. Run `docker compose --profile duplex up -d --build`. Use the optional observability profile and the internal `AVE_OTLP_ENDPOINT=http://otel-collector:4318` for traces and metrics.
4. Start Live voice on an enrolled phone with `client:voice` and `knowledge:read`. The supported initial spoken drafts are `read browser tab on <device>` and `draft sms to <alias> on <device> saying <text>` (or WhatsApp). The exact target and steps are shown before submission. Existing high-risk approval rules apply after submission. A cloud comparison uses `cloud compare <passage> versus <passage>` and a separate tap to release the exact preview.
5. The speech models live under `<workspace>\models\speech`. The manifest pins Systran faster-whisper-small.en `d1d751a5f8271d482d14ca55d9e2deeebbae577f` and Kokoro `model-files-v1.1` checksums. Kokoro ONNX 0.6.0 supports the exported float speed tensor. Version 0.4.9 rejected that model at inference time.

## Benchmark results

Run `uv run pytest -m m5_benchmark --m5-report=<local-report-path>` for the raw report and fixture digests.

| Retrieval arm | Recall@5 | MRR@5 | Queries |
|---|---:|---:|---:|
| Dense | 1.000 | 0.917 | 24 |
| Sparse BM25 | 0.792 | 0.715 | 24 |
| Hybrid RRF | 1.000 | 0.896 | 24 |

- Local offload was 80% on the 100-turn fixture. The 20 simulated cloud turns used 2,000 input and 400 output tokens.
- Fixture first audio P50/P95 was 400/800 ms. Turn duration was 900/1,500 ms. Twenty scripted interruptions produced 20/20 ms local mute and 80/80 ms worker cancellation.
- All 14 protected fixtures were refused across STRICT and TRUSTED_AUTO. Three injected Actor proposals were refused. The fixture provider received zero raw sentinel leaks across seven PII categories.
- Isolated LiveKit delivered non-silent PCM between two Docker participants without published ports. A disconnected-network Pipecat smoke test detected one synthetic speech turn through the worker pipeline.
- Flutter format and analysis passed. The app suite passed 38 tests. The final debug APK reports minSdk 23 and targetSdk 36. USB installation on Motorola `Motorola USB test device` succeeded.
- Phone-to-SFU media routing, audible barge-in and the physical latency thresholds require the dedicated sidecar identity and a live phone session.

## December 12 verification

- Docker Desktop Linux Engine 29.9.3 recovered. Default and duplex/observability Compose validation passed.
- The final PostgreSQL, pinned Qdrant, and embedding-model run passed 263 tests with six optional tests skipped. This includes the Whisper PCM regression.
- A local Kokoro-to-Whisper synthetic speech round trip passed with the pinned optional dependencies. The worker now feeds Whisper normalized mono PCM at 16 kHz, avoiding the incompatible PyAV WAV-decoder call. The same path serves recorded notes and duplex voice.
- In isolated Docker, an RTC participant sent synthetic microphone audio through Pipecat and Whisper and received Kokoro speech over LiveKit. A remote interrupt cancelled the current response and retired its track. Docker also exposed the TUN device required by the sidecar.
- After refreshing the Compose network aliases, the Hub health check returned 200 over loopback and the private Tailscale Serve URL. The Hub publishes only Windows loopback port 8000. The data services have no published host ports.

## Motorola private voice acceptance · December 12

- Authorized the dedicated Tailscale identity interactively as ave-voice. This deployment uses the persisted sidecar state and the external compose.interactive.yaml override in the voice secrets directory. The override removes the auth-key mount for interactive enrollment. Keep the original Hub Serve route on Windows loopback and the existing tailnet media rules. The SFU and worker publish zero host ports.
- The Motorola reached the private Hub and joined the LiveKit room with the Pipecat worker. The Hub returned 201 for authenticated room creation and 204 for closure. The room contained the phone microphone publication and the worker received microphone PCM. The existing Motorola foreground enrollment was granted client:voice.
- Kokoro initially failed to load the packaged eSpeak shared library from Docker's default noexec scratch mount. The Hub and worker now use a dedicated, private 64 MiB executable tmpfs for speech, owned by UID 10001 and mounted nosuid,nodev. A deployed synthetic text-to-speech-to-text round trip passed afterward. Cold inference took about 10.4 s for Kokoro and 12.9 s for Whisper on this host.
- The user's initial post-fix trial reached transcription and the Hub router. Repeated speech detections interrupted turns before playback. The user kept AVE open for 40 seconds and heard no response.
- A later phone trial confirmed Whisper transcription and Tier 0 routing. The speech synthesizer was cancelled before first non-silent PCM. The phone created and closed its private room normally through the Hub API. No audible reply or barge-in was reported on that trial.
- The worker uses Pipecat's Silero ONNX detector at 16 kHz with a 100 ms speech start, 500 ms end silence and 200 ms pre-roll. The phone retains a local RMS detector for immediate mute during playback. A captured utterance can finish transcription and first synthesis without being superseded. New speech detected during playback retires the active reply and starts the next turn. Each remote answer track is published after its first speech segment is synthesized, with a short silent lead-in for subscription. Cancelled spans have a bounded cancelled outcome.
- A deployed Silero smoke test discarded synthetic noise at RMS 1600, detected locally synthesized speech, and returned to quiet after trailing silence.
- The ignored local .env enables duplex voice and sets the exact private wss origin. Restart from the repository with docker compose -f compose.yaml -f ../secrets/voice/compose.interactive.yaml -f ../secrets/voice/compose.speech-cache.yaml --profile duplex up -d. Add the observability profile and set AVE_OTLP_ENDPOINT=http://otel-collector:4318 when collecting diagnostics.
- Automated verification after these fixes passed 160 Python tests with 117 optional integration tests skipped in the default environment, and 40 Flutter tests with analysis clean. The prior expanded run above used live integration dependencies.

- A subsequent Motorola trial reached Whisper but hit its 45-second deadline. The user heard no response. Direct measurement attributed 16.2 seconds to hashing the Whisper assets over the Windows bind mount and 6.3 seconds to model load. Both pinned models now use a Docker-local volume in the local deployment. The same SHA-256 checks for both models took 3.2 seconds from there. The external speech-cache Compose override mounts the verified assets read-only in the Hub and worker.
- Whisper uses at most four CPU threads and one beam by default for this path. It uses greedy decoding without timestamp generation or temperature fallback, with a 128-token per-window cap. The isolated subprocess still applies the existing deadlines and runs with local files only.
- The Motorola user confirmed an audible AVE reply after the cache and decoder changes. For that turn, Whisper completed in 14.7 s and Kokoro in 8.5 s. Worker time from utterance endpoint to first outbound non-silent PCM was 23.53 s. This was one real-device observation and exceeded the planned 2.5 s first-audio target. The user confirmation establishes playback. The phone-side first-audio histogram and physical barge-in still require verification.
- Three live runs produced first outbound PCM in 18.09–23.53 s. The user heard audio, then reported it cutting off. The Android native renderer started. The voice worker crashed on the phone's first-audio timing packet because the pipe envelope parameter and the metric payload field were both named kind.
- The private pipe now uses a positional-only frame type and carries the timing payload unchanged. Both first-audio and local-mute frames have regressions that exercise the real serialization boundary without closing the turn.
- With the pipe fix deployed, the phone reported first audio at 23.67 s. The two observed cutoffs were interruption events. The phone muted in 13–15 ms and the worker acknowledged cancellation in 54–56 ms. The user reported the reply still cut off during playback, so these timing samples alone did not establish intentional barge-in.
- The phone and worker now compare a candidate speech onset with a bounded reference level from the current reply. The capture reference is used locally and is never logged or sent as telemetry. Unit regressions cover suppression of low-level echo, admission of louder near-end speech and expiry of the worker reference.
- The echo-aware APK installed over USB and retained minSdk 23 and targetSdk 36. The Motorola user reported a clear reply. In the same session, the worker recorded one fully completed reply, at least one mid-playback interruption, and new reply audio after the interruption. The first completed phone reply reached the PCM tap 20.79 s after speech ended.
- The measured interruption mute sample was 13 ms from local detection to the renderer gate closing. The worker acknowledged its first cancellation in 56.66 ms. These samples are individual observations and do not establish the 20-turn speaker or headset percentile gates.
- The user clarified that the first reply was clear and the follow-up still cut off. The initial echo guard thus passed normal audible playback and left the full barge-in acceptance open.
- The revised echo reference covers a 500 ms tail on the phone and 550 ms at the worker. During playback, each compares microphone power with its recent reply peak. An authenticated phone interruption clears the worker reference so the follow-up can begin promptly. Louder-echo and reference expiry are covered by regression tests.
- With the revised reference, the next loudspeaker trial still produced repeated interruption events and regenerated replies. The test was stopped on the phone. The first-audio tap received another reply at 23.94 s. Loudspeaker barge-in requires an acoustic-route comparison.
- The user reported low background sounds triggering additional turns and incorrect words. The worker now requires at least RMS 650 in the current microphone frame alongside Silero's speech confirmation. The same synthetic low-noise fixture remains below the threshold after the echo reference expires.
- On the wired headset route, verified through Android audio service, the user confirmed that the first reply stopped when interrupted and the full follow-up played. This is a functional Motorola barge-in pass for that audio route. The loudspeaker trial still showed self-interruptions.
- In the final sensitivity change, both the phone and worker require at least RMS 900 for speech onset. The worker also requires Silero confirmation and compares against reply energy during playback. Whisper uses a two-beam decode and its local VAD to trim non-speech and drop segments shorter than 160 ms. An empty result returns the live room to Listening without running the Hub router.
- Device status reads AVE's heartbeat registry. The deployed registry contains only the Motorola foreground app enrollment with voice scope and no node:heartbeat scope. Its presence remains offline. Windows cool is connected to the tailnet and currently has no enrolled AVE execution node.
- A deployed speech smoke test produced no transcript from 800 RMS synthetic noise alone. With the same additive noise mixed into locally synthesized speech, Whisper exactly recognized device status and pending approvals in 10.36 s and 9.52 s of recognition time. These are separate from interactive end-to-end latency and do not measure all speakers or environments.
- On the current deployment, AVE_CHAT_MODEL is unset and the Ollama service is stopped. The tested device-status and pending-approvals voice requests use deterministic Tier 0 and the separate local speech models. A small Ollama model would cover a Tier 1 local-chat smoke test with Qdrant retrieval. Cloud routing, device actions, screenshots and external connectors require their own capabilities or credentials.
- The final Motorola build passed the user's quiet-then-speech check over the headset. AVE stayed quiet until the user spoke and correctly recognized device status at normal speaking volume. The live worker recorded a completed reply and first outbound PCM at 17.96 s. Earlier headset testing confirmed an audible interrupted reply followed by a full answer. Speakerphone acceptance and the physical latency percentile gates remain open.
- Final checks passed with Flutter 3.38.10, Dart 3.10.9, 160 Python tests passed, 117 integration checks skipped, 40 Flutter tests passed, clean Dart format and analysis, default and private-profile Compose validation, and a USB debug APK install with minSdk 23 and targetSdk 36.

## December 13 · Live environment and release checks

- Applied existing PostgreSQL migrations 004–006 in order. Preserved the Motorola foreground identity. Registered Windows cool with node:heartbeat, node:connect, node:execute, sync:write, clipboard:read and clipboard:write. The repository calls its knowledge upload scope sync:write.
- The Windows daemon connects to the private heartbeat and executor sockets. It runs under the local owner in a hidden background process. An independent local supervisor rotates its existing 15-minute device token every eight minutes while the daemon runs. The daemon receives only the token file. The supervisor and its separately held signer remain outside the repository. It must be started again after a Windows restart.
- The only configured index root is an isolated directory with a synthetic beacon fixture. The executor exposes a catalog-bound, read-only browser tab capability in a dedicated headless Chromium profile. No personal folders were added to the index.
- Ollama runs on the internal Hub network with no published port. The selected CPU chat model is qwen3:1.7b at model ID 8f68893c685c, with AVE_CHAT_MODEL=qwen3:1.7b and OLLAMA_KEEP_ALIVE=30m. Hub startup preloads it with empty messages. Vision continues to have its own model setting.
- The real authenticated private client WebSocket returned cool ONLINE for device status. The Tier 1 grounded smoke query reproduced the synthetic code in seven token frames, cited the online Windows file, and delivered its first token after 5.59 s. The model was observed resident at 100% CPU. The request used no paid provider.
- The voice worker loads and checksum-verifies each speech model once before opening its Unix socket. Whisper and Kokoro stay in separate bounded child processes. Cancellation kills and joins an active child, and the next inference recreates it. The finite voice-note path retains the one-shot child behavior.
- A five-turn synthetic warm CPU measurement took 20.33 s for model startup. STT plus TTS in seconds was 7.537, 5.298, 4.117, 5.014, and 3.695. Nearest-rank P50 was 5.014 s and P95 was 7.537 s. This measures inference outside WebRTC. The previous 17.96 s measurement was end-of-speech to worker PCM on the Motorola.
- LiveKit capture explicitly requests echo cancellation, noise suppression, and automatic gain control, plus a high-pass filter. The phone and worker track only a short in-memory reply reference and reject correlated delayed copies alongside their RMS and speech-detection gates.

### Speakerphone retest

1. Keep the Motorola unlocked and unplug or disconnect earbuds. Start Live voice on the private Hub. Verify Android routes call audio to the speaker.
2. Say device status and wait silently for the full reply. Verify cool is reported ONLINE and the microphone does not turn speaker output into a new request.
3. Say device status again. While the reply is audible, say pending approvals. Verify the first reply stops, the entire follow-up plays, and no retired audio resumes.
4. Stop the call and verify microphone release. Repeat on the headset route for comparison. For formal percentile acceptance, export raw timings after three warmups and run 20 complete turns and 20 interruptions per route. Record the route, first-audio, mute, and worker cancellation measurements and any false-interruption counts.
- The first speakerphone comparison reproduced false interruptions. The probe verified handset speaker output and Android WebRTC capture options. The updated worker attenuates live playback by 7.5 dB and requires a higher interruption floor during recent playback. Both detectors require RMS 1100 at idle and 1800 during playback, in addition to the bounded reply reference. The phone requires eight 20 ms frames before muting a reply.
- In that initial speakerphone trial, raw worker first-PCM samples ranged from 3.88 s to 15.04 s. One phone sample was 14.48 s. Worker cancellation samples were 30–57 ms. The false-interruption count means this run is diagnostic evidence.
- The credential supervisor was repaired to use a verified same-volume overwrite. A fresh 15-minute Windows token replaced the old one while cool remained ONLINE.
- The final full integration run with disposable PostgreSQL 16, pinned Qdrant, and real pinned speech and embedding models passed 277 tests with 5 skips. Three opt-in live credential fixtures, one attached-desktop case and the optional Presidio model were skipped. The separate live WebSocket RAG and heartbeat checks ran with Ollama active. The final Android APK preserved minSdk 23 and targetSdk 36 and installed over USB. Flutter passed 42 tests.
- The user confirmed the speaker said cool is online. Mild fan and window noise still produced extra turns before the adaptive refinement. The worker activity log showed extra cancellations without matching phone mute events.
- During reply audio, the refined worker keeps the candidate utterance in memory and waits for a validated phone interruption before cancelling. Independent worker VAD can interrupt in quiet playback gaps. The worker estimates room noise only on Silero-quiet frames outside playback and requires three consecutive qualifying frames after VAD confirmation. Device status now speaks online, then sleeping, then offline devices.

- The full Python run after the adaptive refinement passed 280 tests with 5 skips in 123.80 seconds. PostgreSQL 16 and Qdrant were real disposable instances. The live Ollama and Windows heartbeat checks ran against the private deployment. The skips were three credential-gated deployment cases, one attached Chromium desktop case, and one optional Presidio model case.
- The base and private Compose configurations both passed validation. The live Hub returned HTTP 200 through Tailscale, and only the Hub published a host port, on 127.0.0.1:8000. The Ollama model was still resident 27 minutes before its configured expiry when checked.
- The formal physical first-audio target remains open. The warm CPU timings describe inference only, and the speakerphone and headset still need the full per-route timing series for a hardware P95.
- At approximately 09:31 IST on December 13, the Motorola user confirmed the complete device status reply and intentional interruption followed by a complete pending approvals reply on the speaker, with the fan running and window open. The first confirmed reply reached the phone PCM tap after 4.836 s, and first worker PCM for that reply took 4.246 s. Worker first-PCM samples across the session ranged from 2.670 to 17.357 s. The session recorded two cancellations and one no-speech result. These aggregate samples do not attribute every event to a specific utterance or establish latency percentiles. The Hub recorded successful session teardown.
