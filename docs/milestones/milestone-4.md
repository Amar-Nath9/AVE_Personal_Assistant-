# Milestone 4 · Universal operator

**Proposed implementation contract.** Build on [ADR 0005](../adr/0005-milestone-4-universal-operator.md) and [the M3 worker and policy](milestone-3.md). Demonstrate a phone reading an approved desktop browser field and a desktop opening one reviewed message draft on the phone. Existing text chat and push-to-talk voice notes initiate commands. Duplex WebRTC, barge-in, Pipecat and LiveKit belong to M5.

## File and dependency changes

Braces expand to individual files. Unlisted v1 fixtures and transports keep their current wire format.

| Area | Add | Update or remove |
|---|---|---|
| Shared | `shared/src/ave_shared/operator_v2.py`, `shared/contracts/operator_v2/{schema.json,examples.json}` | `shared/src/ave_shared/models.py` (Scope and max 16 JWT scopes) |
| Hub | `hub/sql/005_device_operator.sql`, `hub/src/ave_hub/{execution_gateway,operator_v2_routes,operator_policy,contacts_mcp,messaging_mcp,clipboard_relay,vision_release}.py` | `hub/src/ave_hub/{app,settings,enroll,job_store,job_worker,operator_routes,approval_store,client_routes,client_gateway,app_mcp,policy,reader}.py` |
| Desktop | `node-daemon/src/ave_node/{operator,operator_ledger,browser_mcp,tab_host,clipboard,desktop_ui,screen_inspect}.py`, `node-daemon/src/ave_node/002_operator.sql` | `node-daemon/src/ave_node/{main,client}.py`, `node-daemon/pyproject.toml`, `uv.lock` |
| Extension | `browser-extension/{manifest.json,background.js,native-host.example.json}` | Remove `browser-extension/.gitkeep`. Use plain MV3 JS. |
| Flutter | `mobile-app/lib/models/operator_v2.dart`, `mobile-app/lib/data/node_bridge.dart`, `mobile-app/lib/features/node_controller.dart`, `mobile-app/lib/ui/node_settings.dart` | `mobile-app/lib/{app.dart,data/hub_transport.dart,data/approval_repository.dart,models/client_wire.dart,ui/chat_screen.dart,ui/approval_card.dart}` |
| Android | Under `mobile-app/android/app/src/main/kotlin/dev/ave/ave_mobile/` add `{MainActivity,NodeBridge,NodeService,NodeTransport,NodeLedger,OverlayDot,DeviceBridges,NotificationBridge,AccessibilityBridge,ClipboardBridge}.kt`. Add `mobile-app/android/app/src/main/res/{xml/operator_accessibility.xml,values/strings.xml}` | Remove legacy `mobile-app/android/app/src/main/java/dev/ave/ave_mobile/MainActivity.java`; retain launcher name. Update `mobile-app/android/app/{build.gradle.kts,src/main/AndroidManifest.xml}`. |
| Verification/config | `evals/tests/test_operator_{v2,gateway,migration,contacts,messaging,browser,clipboard,vision,desktop,recovery}.py`, `mobile-app/test/operator_{wire,bridge,overlay,approval}_test.dart`, `mobile-app/android/app/src/androidTest/java/dev/ave/ave_mobile/NodeServiceTest.kt` | `evals/tests/conftest.py`, `.env.example`, `compose.yaml` (vision model setting) |

Python 3.12/uv. Add node extra `operator` with `playwright>=1.49,<2`, `mcp>=2.0,<3` (same SDK as Hub), `cryptography>=44,<50`, `Pillow>=11,<13`, plus Windows-only `pywinauto>=0.6.8,<0.7` and `pywin32>=306`. Add entry point `ave-tab-host=ave_node.tab_host:main`. Install matching Chromium only on opted-in nodes. Reuse Hub HTTP, JWT, MCP and optional Presidio dependencies. Reuse Flutter SDK channels, storage and flutter_test; no new pubspec dependency.
Android app Gradle adds OkHttp `com.squareup.okhttp3:okhttp:4.12.0`, androidTest `androidx.test.ext:junit:1.2.1` and `androidx.test:runner:1.6.2`; runner `androidx.test.runner.AndroidJUnitRunner`. Keep Kotlin/JVM 11, compile SDK ≥36, pin minSdk 23 and targetSdk 36. Check merged manifest.
`AVE_VISION_MODEL` empty disables local vision; otherwise use a provisioned Ollama vision model (e.g. llava or Qwen-VL). Keep hub-net isolation, loopback Hub binding and read-only operator registry mount. Node `--operator-config PATH` and Android capability settings default disabled.

## Contracts and transport

Strict Pydantic v2 with matching immutable Kotlin/Dart codecs on participating transports. Reject duplicate keys before decoding, coercion, extras, oversized input and malformed UTF-8. UUID=canonical lowercase, ID=UUIDv4, H=SHA-256 lowercase hex, T=UTC RFC3339, A=M3 Alias, S=M3 Short, B=M3 Body. Fields required; ? means nullable. Canonical hashes use existing M3 serialization. Examples include valid and invalid fixtures.

| Surface | Exact contract and ordering |
|---|---|
| Execution socket | `WS /v1/operator/node`, subprotocol `ave.executor.v1`, M1 trusted proxy login, Ed25519 bearer, timestamp + fresh nonce; node:connect AND node:execute. Hello within 5s. Subject must equal device_id. Independent M1 node presence/heartbeat uses node:heartbeat. Never mutate node presence from Flutter client WS. |
| Envelope | `{v:1,type,payload}`. Node→Hub `hello{device_id:UUID,instance:ID,tools:unique ToolName[0..32]}`, `result{effect_id:UUID,digest:H,status:ok/blocked/unavailable/unknown,data:ToolResult?}`, `receipt{effect_id:UUID,digest:H,state:applied/absent/unknown,outcome:applied/handed_off/accepted/null}`. Only ok carries data; only applied has a receipt outcome. |
| Hub→node | `dispatch{job_id:UUID,step_no:0..7,effect_id:UUID,lease_id:UUID,digest:H,expires_at:T,call:ToolCallV2,binding:Resolved}`, `lookup{effect_id:UUID,digest:H}`. Resolved = `{target_device_id:UUID,approver_device_id:UUID,resources:map[A,S],registry_digest:H}`. Verify the M3 digest and bound identity, advertised capability, policy and local enablement on every dispatch. |
| Bounds | Single active Hub process. One fenced execution socket/device; replacing its instance invalidates old replies. One effect in flight/device, 8 queued, 64 KiB/frame; 20s ping, 10s pong. Deadline=min(lease, authorization, applicable card expiry). Reconnect with full jitter 1–30s while enabled. Expiry/revocation closes the session. |
| Job API | `POST /v1/jobs`, `X-AVE-Contract: operator_v2`, same fields as JobSubmit; allowed_steps uses discriminated ToolCallV2 (v1 union plus catalog below). Store version on admission. Require existing jobs scopes, approvals:write for reviewed actions. Same nonce, request_id replay, lease, terminal notice and ack rules. Fail closed on changed frozen resources. |
| Client WS/decision | Negotiate `ave.operator.v2` then v1 then legacy. V2 reuses terminal and approval frame types. Real V2 card extends existing real card with typed V2 details and `resources:map[A,S]` for verified display. Require matching contract header for V2 HTTPS decisions. Older sockets only receive compatible cards. Decision remains independent of command locks. |
| Executor grant | Reserve every V2 node step, including reads. Reuse M3 `POST /v1/jobs/{id}/effects/{effect_id}/authorize` lease/digest body with single-use nonce; also check node:execute, same target and socket instance. Verify live grant immediately before OS/provider action. Lock policy→devices→job→step→approval; read DB time after locking. Keep I/O outside locks. |
| Transient read output | `GET /v1/jobs/{id}/steps/{step_no}/output`, jobs:read, same requester and owner, fresh M1 auth. Return `{effect_id:UUID,data:ToolResult,expires_at:T}`. RAM cap 128 oldest-first, 60s TTL. Unknown/foreign 404, unfinished 409, expired/lost on restart 410. Durable summaries carry outcome labels only. |

## Operator catalog

Each call is exactly `{tool:literal,args:object}`. Successful data is `{tool,...}` with the corresponding payload below. Registry resolves aliases to resources, digest and executor. No general shell, arbitrary URLs, global coordinates or free-form input sequences. Read results are bounded untrusted Reader evidence with device, effect and revision; they cannot dispatch actions.

| Tool and args | Result and permission boundary |
|---|---|
| `contacts.lookup{query:S,channel:sms/whatsapp/email}` | `items:[{ref:A,label:S,masked:S,revision:H}]≤10`; prefix-match owner-selected records on one opted-in source. |
| `message.send{channel:sms/whatsapp/email,recipient:A,revision:H,body:B,subject:S?}` | `outcome:handed_off/accepted`. One recipient only; subject required only for email. Verify normalized destination/revision at use. |
| `file.read{root:A,entry:A}` | `text:B,revision:H`. Android SAF persisted read grant, child document identity revalidated, text only ≤32 KiB before decode. Reject escapes and stale grants. |
| `notification.list{app:A}` | `items:[{app:A,category:A,at:T}]≤8`. Allowlisted package and category metadata only. Exclude private/authentication notifications, bodies and reply actions. |
| `accessibility.act{app:A,control:A,operation:click/set_text,value:S?}` | `outcome:applied`; value only for set_text. One visible, allowlisted non-sensitive app control, real approval required. |
| `browser.tab{}`, `browser.navigate{site:A,page:A}`, `browser.extract{site:A,view:A}` | Tab → `site:A,page:A,revision:H`; navigate → `outcome:applied`; extract → `text:B,revision:H` for named DOM/ARIA fields. |
| `browser.click{site:A,control:A}`, `browser.fill{site:A,control:A,value:S}` | `outcome:applied`. One named non-sensitive control per card. Reject send, purchase, login, credential and submit controls. |
| `screen.inspect{surface:A,turn:ID,provider:local/cloud,release:H?}` | `text:B,revision:H`. One explicit source-side capture; release required only for cloud. |
| `desktop.click{surface:A,control:A}`, `desktop.type{surface:A,control:A,value:S}` | `outcome:applied`. One foreground Windows UI Automation control per real 60s card. |

Immutable deny in both action modes for banking, UPI/payments, checkout, money transfer, brokerage, credential managers/export, OS permission/login surfaces and ambiguous destinations. Apply on admission, grant and local execution, including nested origins, packages and controls. Block before approval or egress with 403/policy_blocked. External connectors still require eligible M3 privacy policy. Hard-blocks cannot be overridden by an approval, model, alias or allowlist.

## PostgreSQL migration and effect recovery

Apply 005 transactionally as owner after 004. Discover the unnamed M3 action/step constraint by its column set. STRICT lookup aborts on schema drift. Retain existing append-only audit triggers, decision uniqueness, column-level runtime grants and step FK.

```sql
BEGIN;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check,
  ADD CONSTRAINT devices_scopes_check CHECK (scopes <@ ARRAY[
    'node:heartbeat','node:connect','devices:read','sync:write','knowledge:read','client:chat','client:voice',
    'approvals:write','approvals:preview','jobs:read','jobs:write','policy:read','policy:write',
    'node:execute','clipboard:read','clipboard:write']::text[]);
ALTER TABLE agent_jobs ADD COLUMN contract_version smallint NOT NULL DEFAULT 1 CHECK(contract_version IN (1,2));
DO $$
DECLARE old_name name;
BEGIN
  SELECT c.conname INTO STRICT old_name FROM pg_constraint c
    WHERE c.conrelid='client_approvals'::regclass AND c.contype='c'
      AND (SELECT array_agg(a.attname::text ORDER BY a.attname)
           FROM pg_attribute a WHERE a.attrelid=c.conrelid AND a.attnum=ANY(c.conkey))
           = ARRAY['action','step_no']::text[];
  EXECUTE format('ALTER TABLE client_approvals DROP CONSTRAINT %I',old_name);
END $$;
ALTER TABLE client_approvals ADD CONSTRAINT client_approvals_step_action CHECK (
  (action='preview.script' AND step_no IS NULL) OR
  (step_no IS NOT NULL AND action IN ('calendar.update','email.send','tasks.complete','node.run_script',
   'message.send','accessibility.act','browser.click','browser.fill','desktop.click','desktop.type')));
COMMIT;
```

On both executors use private SQLite WAL, synchronous=FULL. Local DDL: `CREATE TABLE effects(effect_id TEXT PRIMARY KEY,digest TEXT NOT NULL,state TEXT NOT NULL CHECK(state IN ('started','applied')),outcome TEXT CHECK(outcome IN ('applied','handed_off','accepted')),CHECK((state='applied')=(outcome IS NOT NULL)));` Persist started before any external mutation, then persist applied with its exact outcome. On lost response look up effect_id first. Changed digest → forbidden. Started without proof → effect_unknown. An intact original ledger alone may attest absent; lost ledger requires a new enrollment. Keep receipts through retirement. Recheck grant before any retry. Failed/unknown sends never auto-repeat. Re-executable reads require fresh authority.

## Contacts and outbound messaging

Expose stateless Streamable HTTP Contacts and Messaging MCPs at `/v1/mcp/contacts` and `/v1/mcp/messaging`. Validate tools/list against the catalog, authenticate M1 headers on every request. Calls carry job_id, step_no, effect_id, digest and lease_id in MCP metadata, matched against the same-owner reserved step, requester, frozen args and current policy. Require jobs:read + jobs:write and approvals:write for messaging. MCP and job-worker paths delegate to one effect executor/ledger. An unbound tool invocation is forbidden.
Federate lookup as one target job per online, opted-in source, up to four in parallel. Merge by (source_device_id,ref,revision), show unavailable sources, and require explicit selection on ambiguous names. Keep results transient. Bind opaque ref to source, normalized E.164/mailbox, account and revision; the selected dispatcher must have an owner-provisioned mapping to that identity. Resolve full destination for private card display. Mismatched/stale mappings fail without dispatch.
Split sends into one step/card per recipient; reject CC/BCC, wildcard, group and recipient expansion. Cards show channel, verified destination, full body/subject, target, expiry and exact-action digest. All channels including legacy email.send require approval in both modes. TRUSTED_AUTO additionally requires an exact owner-configured (target, channel, recipient, subject/body hash) tuple. Default deny on no match. Approval at or beyond expiry fails; recipient changes invalidate the grant.
Android SMS uses a package-pinned ACTION_SENDTO draft; WhatsApp uses an installed, allowlisted composer capable of preselecting that recipient. Require owner tap and exact draft preview. For a background node, post a private notification; recheck grant, expiry and foreground eligibility on tap before launch. Never automate final Send. Mark handed_off when the validated composer opens; mark accepted only for an authorized connector with a matching provider receipt. Unavailable app/recipient binding → unavailable. Durable audit retains approval/job references and outcomes, excluding message text and address.

## Android service, channels and dot

| Boundary | Implementation and failure behavior |
|---|---|
| Identity and service | Use a separately enrolled executor token with node:heartbeat/connect/execute, stored as an Android Keystore-encrypted record. Flutter keeps its client token. Check private HTTPS/WSS origin, normal TLS, nonce, token rotation and capability opt-ins. Visible Activity explicitly starts service. API 26+ startForegroundService, then immediately post ongoing notification; API 23–25 use startService/startForeground. START_NOT_STICKY, local restart after kill, no boot receiver. |
| Manifest | Non-exported NodeService, FOREGROUND_SERVICE; API 34+ FOREGROUND_SERVICE_SPECIAL_USE, type specialUse and PROPERTY_SPECIAL_USE_FGS_SUBTYPE describing the visible user-controlled session. Confirm distribution eligibility. API 33+ request POST_NOTIFICATIONS; on denial retain foreground client and leave background execution off. Notification has Pause and Stop. [Android foreground service types](https://developer.android.com/develop/background-work/services/fgs/service-types) |
| Bridge | MethodChannel `dev.ave/node/methods.v1`: configure(origin,token)→void; start(), pause(), resume(), stop(), state(), request(cap), selectFileTree(), shareClipboard(peer), acceptClipboard(id)→snapshot. EventChannel `dev.ave/node/events.v1` initial + changes: `{seq:int,state:stopped/starting/running/paused/error,overlay:off/needs_grant/visible,grants:map[A,bool],error:S?}`. Constructor-injected Dart bridge, immutable state, stale seq discarded within subscription, refresh Settings grants on Activity resume. No token in events. |
| Dot | Request SYSTEM_ALERT_WINDOW via ACTION_MANAGE_OVERLAY_PERMISSION; verify Settings.canDrawOverlays on return. TYPE_APPLICATION_OVERLAY on 26+, TYPE_PHONE on 23–25. Drag and clamp to edges/insets, persist normalized position. Tap opens foreground composer for text or a voice note. RECORD_AUDIO only during foreground push-to-talk. Long press exposes Pause/Stop. If Android prevents Activity launch, use a notification tap. Denied/revoked overlay keeps notification and in-app controls usable. |
| Stop | Atomically close local execution gate first. Cancel pending gestures, intent handoffs and captures, close executor WS, hide overlay, clear volatile data. Stop also ends FGS and its notification. Recheck gate immediately before every effect, including callbacks from system-bound services. Lock/user switch pauses execution. Resume requires a local gesture. |
| Files and contacts | Persisted read-only ACTION_OPEN_DOCUMENT_TREE grant + document membership check. READ_CONTACTS runtime grant only after opt-in, local selected-contact list, no full-book export. Denial or revocation disables that bridge and updates advertised capabilities. |
| Notifications and accessibility | User separately enables each system service in Settings. Bind with BIND_NOTIFICATION_LISTENER_SERVICE and BIND_ACCESSIBILITY_SERVICE respectively, declare restricted packages/content capability in accessibility XML. Filter package, verified foreground window, role and control; reject password fields, sensitive apps, ambiguous nodes, lock screen and permission dialogs. Never open Settings consent or enable an OS grant through an accessibility action. |
| Messaging and clipboard | Delegate SMS/WhatsApp confirmation to installed apps; no SEND_SMS or READ_SMS permission. On Android 10+ clipboard access needs focused Activity; an FGS or overlay does not grant it. Expose disabled state when focus/permission is missing. [Android clipboard restrictions](https://developer.android.com/about/versions/10/privacy/changes#clipboard-data) |

## Desktop browser, clipboard and screen

**Browser MCP.** Use official Python MCP + Playwright, stateless_http=True on random loopback port, per-launch token, Host/Origin checks and node-only caller. Expose exactly browser.tab/navigate/extract/click/fill. Headless starts an empty managed context; attached mode requires user selection of an AVE-launched local Chromium with dedicated profile, isolated debugging endpoint and one admitted tab. Restrict admitted sites/pages to owner-controlled workflows with known read-only routes and explicit non-sensitive control semantics. Profile or enforcement unavailable → disable attached mode. [Playwright Chromium attachment](https://playwright.dev/python/docs/api/class-browsertype#browser-type-connect-over-cdp)

Validate canonical HTTPS origin, port, path and expected document before navigation, extraction or actions. Enforce origin allowlist before network egress for redirects, subresources, new targets and WebSockets using a local enforcing proxy and managed browser restricted to that proxy. Disable QUIC, service workers and direct WebRTC. Deny local/private IPs, mixed content, downloads, popups, login/payment flows, unknown routes and cross-origin frames. Validate actual named control, role and page revision again before click/fill. Return only visible allowlisted DOM/accessibility fields; omit hidden, editable and credential fields. STRICT privacy still blocks external MCP destinations.

MV3 requires activeTab, nativeMessaging, action-click and tabs.onActivated/onUpdated. User click grants one tab. Emit `{v:1,site:A,page:A,revision:H}` for a known active route, or clear. On tab switch/navigation, loss of grant, disconnect or 60s expiry, clear shared context. Register local native host for the specific extension ID. Pair host and daemon with owner-only local IPC and single-use session challenge. Bind the selected tab to the controlled document using an explicit page-instance identifier on the admitted page. Hostname equality alone cannot identify a tab. No history, broad tabs permission or browsing outside the managed profile. [Chrome activeTab](https://developer.chrome.com/docs/extensions/develop/concepts/activeTab)

**Clipboard.** Pair same-owner devices out of band, compare key fingerprints locally, provision separate random AES-256-GCM keys per direction into Keystore/Windows DPAPI. Reset pairing on key/counter loss. Scope clipboard:read on source, clipboard:write on recipient. Both ends opt in, unlock and confirm share/apply. Accept explicitly selected AVE-owned plain-text copies only; require trusted provenance, reject OS-sensitive flag, rich or binary data. Never poll or maintain clipboard history.
Transmit only exact, pre-provisioned nonsecret phrases approved at both ends. Normalize NFC, redact by dropping the whole item on password/OTP, token, digits, URL, secret pattern, unknown provenance or catalog miss. Repeat checks on recipient. This positive catalog keeps ambiguous free text local. Transfer TTL cannot retract material the user already pasted; clear same still-owned clipboard entry at expiry where OS permits.
`POST /v1/operator/clipboard` → 202 and `GET /v1/operator/clipboard/next` → envelope or 204. Both use fresh M1 auth. Envelope `{v:1,id:ID,key_id:UUID,src:UUID,dst:UUID,seq:int[1,2^63−1],issued_at:T,expires_at:T,ciphertext:base64url}`. Encrypt ≤128 UTF-8 bytes with 16-byte tag, nonce four zero bytes + uint64be(seq), AAD canonical envelope without ciphertext. Persist increment before encrypt and highest accepted seq before apply, per directional key. Hub checks same owner, live scopes/enrollment on both devices, caller role, no future issue time and ≤30s expiry. RAM queue ≤8/pair, evict oldest, pop on pull. Reject replay/reordering, expired or tampered parcels. No keys or plaintext on Hub. Restart may drop pending parcels.

**Screen inspection.** User picks one verified visible Windows app window and presses Inspect for this turn. Use window-specific capture, reject locked/protected/minimized/obscured or ambiguous surfaces. One screen still ≤1280×720 and ≤1 MiB PNG, RAM-only, 60s expiry. Bind app/process/window lifetime, surface revision and turn ID. No periodic capture or full-desktop fallback.
`POST /v1/operator/vision/{effect_id}/image` → `{tool:"screen.inspect",text:B,revision:H}`. Require M1 fresh nonce, reserved node:connect + node:execute target and matching `X-AVE-Lease` + `X-AVE-Digest`. Require image/png and enforce length/dimensions before inference; strip metadata. Default local Ollama only. Missing local model → unavailable. Result goes to Reader.
Cloud requires ALLOW_CLOUD, configured approved HTTPS VLM and source-side owner preview before job submission. Build a fresh blank raster from positively identified, non-editable text fields of a known layout. Run local Presidio and secret filtering before rendering. Discard source pixels. Unsupported layout, imagery, uncertain redaction or unavailable scrubber disallows cloud. Owner releases those exact bytes for one turn/provider. Release H = SHA-256 of canonical {turn,target,provider_id,image_sha256}; atomically consume once before outbound request, recheck policy/authority, and expire within 60s. Do not persist images/prompts in audit, traces or job history. No automatic local→cloud escalation.

**Desktop fallback.** Windows interactive session first. Use pywinauto UIA for a single allowlisted app control after a new explicit desktop.* submission and a full 60-second HITL card. Display target app, control, operation and exact text, freeze foreground HWND/process, signed-app identity, control fingerprint and bounds. Recheck immediately before invoke/set-value. Reject unsupported patterns, elevation, changed focus, protected/password controls and global input. A browser error, screenshot or VLM suggestion cannot initiate the fallback.

## Implementation and acceptance gates

| Phase | Exit criterion |
|---|---|
| Phase 1 · Contracts | Write failing fixtures and compatibility tests. Add shared schema, version negotiation, DDL 005, registry bindings and optional manifests. Verify 001→005 with old preview and real v1 rows, and unchanged old schemas. |
| Phase 2 · Android node | Add executor socket, local ledger, service, channels, stop control and permission-gated adapters. Exercise start, denial, pause, process kill and re-enrollment on Android. Verify that chat still works during node pause. |
| Phase 3 · Contacts and messaging | Implement source-specific lookup, explicit resolution, approved dispatch and MCP receipt lookup. From desktop open a verified phone draft, then deny a second recipient. Record handed_off separately from provider acceptance. |
| Phase 4 · Desktop and privacy | Build managed browser + tab listener, pairwise clipboard, capture/release and reviewed GUI fallback. Exercise blocked checkout, secret clipboard, stale window, missing model and lost response before enabling live connectors. |
| Phase 5 · Two-way acceptance | From phone read a named desktop browser field; from desktop resolve a consented phone contact and open one approved draft. Disconnect/reconnect between approval and receipt. Check immutable audit, single effect, no lingering dot after Stop. Use a fixture recipient and private test page. |

| Suite | Required cases and observable assertions |
|---|---|
| pytest test_operator_v2 / migration | Shared positive/negative fixtures, duplicate keys, wrong digest, scope cap, bad action/step, unknown version. Real PG16 migrations with prior rows; runtime grants, immutable audit, old sockets/decision receipts, schema parity. |
| pytest test_operator_gateway / recovery | Wrong nonce/scope/owner/target, superseded socket, enrollment revoked mid-call, pause, lease expiry, blocked chat with independent approval. Crash before reservation, after started, after external effect, after stored receipt. Count actual effects and preserve unknown/handoff outcomes. |
| pytest test_operator_contacts / messaging | Offline source, duplicate labels, stale mapping, foreign dispatcher, denied permission; both modes × all three channels. Exact recipient/body, allowlist miss, banking/payment block, one 60s card per recipient, expiry equality, one audit. Reject direct MCP call without reservation. |
| pytest test_operator_browser | Private fixture server and managed Chromium. Valid headless/attached read and approved click/fill. Spoofed active tab, route switch, cross-origin frame, DNS change, forbidden redirect/popup/WS, checkout, credential form and default profile. Network spy sees zero blocked requests. |
| pytest test_operator_clipboard | Python/Android known-answer vectors, wrong key/AAD/tag, revoked peer, scope reversal, TTL equality, replay/reorder, crash on counter write. OTP/token/password, unknown free text, rich/sensitive item and lost focus give zero plaintext transfers. |
| pytest test_operator_vision / desktop | Denied/locked capture, size limit, STRICT, absent/expired/replayed release, wrong provider, changed image, injection in pixels, unavailable scrubber/local model. Assert zero cloud calls on denial. Changed foreground/control, denied or expired card and unknown receipt prevent input. |
| flutter test operator_wire / bridge | Cross-language fixtures, old protocol fallback, separate token rotation, fake MethodChannel/EventChannel, permission revocation, out-of-order events, resubscribe after restart. Rebuild never implicitly starts execution. |
| flutter test operator_overlay / approval | Grant/denial, settings return, edge-position state, text/voice launch, paused/stopped UI and alternative controls. Exact recipient/body/target, per-recipient cards, countdown, double tap, offline receipt and retry. |
| Instrumentation and hardware | Android API 23, 30, 33 and 36 plus real phone: foreground restrictions, notification/overlay revocation, focus-only clipboard, OS kill, Settings return, accessibility target change and composer launch. Windows interactive smoke for extension identity, single-window capture and actual UIA target. |

Run core `uv sync --all-packages`, `uv run pytest -v`, `docker compose config -q`. On operator test host sync with `uv sync --all-packages --extra operator`, install matching Chromium, then run the browser/desktop suite in that environment. In mobile-app run `flutter pub get`, `dart format --output=none --set-exit-if-changed lib test`, `flutter analyze`, `flutter test`, `flutter build apk --debug`. Run `gradlew connectedDebugAndroidTest` from mobile-app/android against the API matrix. Record real-device/model smoke results separately from deterministic tests.

## Configuration and interoperability details

- Node registry entry = `{tool:ToolName,target:UUID,visibility:local/external,resource:A,revision:H}` plus the applicable catalog (contact binding, site/page/control map, app signature/control map or SAF root). Operator provisions the same trusted revision at Hub and executor; missing or mismatched bindings disable the tool. Resource values, allowed origins and controls never come from retrieved text.
- Add optional node extra `vision-release` with `presidio-analyzer==2.2.366` and `presidio-anonymizer==2.2.366`. Provision local NLP assets separately. For cloud preview, the source shows the exact reconstructed bytes, generates turn ID and release digest, and retains a volatile tuple (owner,target,turn,provider,digest,expiry) consumed exactly once by the matching grant. An enrolled requester may submit this displayed turn/release pair; possessing the digest alone cannot unlock capture or egress. Hub enforces atomic one-use per effect and discards pending releases on restart.
- Pair counters on each endpoint use `CREATE TABLE clipboard_counters(key_id TEXT PRIMARY KEY, sent INTEGER NOT NULL CHECK(sent>=0), received INTEGER NOT NULL CHECK(received>=0));` in private local storage. Commit send sequence before GCM, compare-and-increment receive watermark transactionally; write exhaustion requires re-pairing.
- A phone waiting for its owner to open a reviewed draft keeps the dispatch pending only while its original lease and card are valid. A late notification tap rechecks both. Restart or a lost acknowledgement reconciles the effect before deciding whether to show another draft.
