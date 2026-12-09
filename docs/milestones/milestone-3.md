# Milestone 3 · Privacy router, app tools and detached jobs

**Proposed implementation contract.** A phone can ask a private question, explicitly release a complex synthesis to a cloud model, or submit a bounded job that continues after disconnect. [ADR-0004](../adr/0004-milestone-3-router-policy.md) · [M2B wire and authorization baseline](milestone-2b.md)

## Change set

Paths are relative to the repository root. Braces enumerate files. One hub process owns the worker, with PostgreSQL as its recovery boundary.

| Action | Paths | Responsibility |
|---|---|---|
| Add | `shared/src/ave_shared/operator_v1.py`, `shared/contracts/operator_v1/{schema.json,examples.json}` | Closed HTTP, negotiated WS, evidence, tool and receipt contracts. Preserve client_v1 fixtures. |
| Update | `shared/src/ave_shared/models.py` | Scope and audit unions, DeviceClaims scope limit 9 → 13. |
| Add | `hub/src/ave_hub/{router.py,privacy.py,reader.py,actor.py,policy.py,app_mcp.py,job_store.py,job_worker.py,operator_routes.py}`, `hub/sql/004_router_jobs.sql` | Inject model, scrubber, registry, clock and transports. Thin routes call transactional services. |
| Update | `hub/src/ave_hub/{app.py,settings.py,enroll.py,chat_service.py,client_gateway.py,client_routes.py,voice_service.py,approval_store.py}` | Lifespan startup/shutdown, auth, preview isolation, routed chat/voice, worker and WS negotiation. Reuse M1 store and M2A visibility checks. |
| Update | `pyproject.toml`, `hub/pyproject.toml`, `uv.lock`, `hub/Dockerfile`, `compose.yaml`, `.env.example` | Root adds pytest marker `privacy_model`. Hub dependencies add `mcp>=2.0,<3`, reuse `httpx>=0.28,<1`. Hub extra `privacy=["presidio-analyzer==2.2.366","presidio-anonymizer==2.2.366"]`. Lock on 3.12. Independently compose with existing voice extra. No new shared/node/evals dependencies. |
| Add | `evals/tests/{test_router_tiers.py,test_privacy_vault.py,test_reader_actor.py,test_layer7.py,test_app_mcp.py,test_job_store.py,test_job_approvals.py,test_job_gateway.py}` | Fixtures in existing `evals/tests/conftest.py`. Fake HTTP/LLM/NER/MCP by injection. Real PG16 for races. |
| Update | `mobile-app/lib/{data/hub_transport.dart,models/client_wire.dart,data/chat_repository.dart,data/approval_repository.dart,features/session_controller.dart,ui/chat_screen.dart,ui/approval_card.dart}`, `mobile-app/test/{wire_test.dart,session_test.dart,approval_widget_test.dart}` | Minimal foreground opt-in, safe action details, terminal notices and deduplication. No native service, overlay, desktop/Playwright automation or WebRTC. |

### Runtime configuration

Preserve UID 10001, read-only hub, secret mounts, one loopback port and existing bridges. PostgreSQL, Qdrant and Ollama stay solely on internal hub-net. Only hub-api joins edge-net for approved HTTPS. A bridge alone does not restrict destinations. Enforce exact scheme/host/port/path at the transport, TLS verification, no environment proxies, redirects, URL credentials or caller-supplied origin.
Resolve and bind public cloud origins to validated public addresses with SNI/hostname verification. Private MCP origins have separate operator-pinned addresses and certificates.

Add build arg `AVE_WITH_PRIVACY=0` and env `AVE_CLOUD_PROVIDER=off|openai|anthropic` (default off), `AVE_CLOUD_URL=`, `AVE_CLOUD_MODEL=`, `AVE_CLOUD_KEY_FILE=`, `AVE_NLP_DIR=/models/privacy/en`, `AVE_APP_REGISTRY_FILE=`. Empty path disables that adapter. Use existing read-only models mount.
Document optional operator-provisioned read-only mounts under /run/ave-operator for cloud key, registry and per-connector credential files. Core Compose must start without optional files. Mount one read-only operator directory `${AVE_OPERATOR_DIR:-../secrets/operator}:/run/ave-operator:ro`. Resolve configured optional files strictly beneath it (separate from M1 secrets).
Load a provisioned English spaCy pipeline lazily, offline, behind the privacy extra. Verify wheel/model checksums at provisioning. Missing assets disable Tier 2 only. [Presidio entities](https://presidio.dataprivacystack.org/supported_entities/) · [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)

## Wire and authority

Use existing strict Contract, UID/UID4/Time/Hash, duplicate-key and extra-field rejection. Lengths below count Unicode code points after NFC. IDs are canonical UUID strings; JSON hashes use SHA-256 of UTF-8, sorted keys, compact separators, ensure_ascii=false, NFC strings, integers only. Verify before hashing. Return M1 error envelope and fresh nonces for every HTTPS retry.
No device/login fields supplied by clients establish ownership.

| Contract | Required fields and bounds |
|---|---|
| PolicyView / PolicyUpdate | View `{action_mode:STRICT\|TRUSTED_AUTO,privacy_mode:STRICT\|ALLOW_CLOUD,version:int>=0}`. Update replaces version with `expected_version:int>=0`. Both modes required. AUTO in AGENTS maps to TRUSTED_AUTO on wire. |
| EvidenceFact | `{source:knowledge\|web\|calendar\|email\|tasks,ref:UUID,revision:str[1..80],fact:str[1..256]}`. Max 5 per turn. Hub assigns opaque refs and tracks verified owner/provenance and sensitivity locally. |
| ToolCall / JobSubmit | Tagged union `{tool:<registry name>,args:<exact object below>}`. Submit `{request_id:UID4,target_device_id:UID,intent:str[1..512],allowed_steps:list[ToolCall,1..8]}`. List order and exact arguments define owner authority. Actor may select an ordered subsequence only, matching occurrences one-for-one. Empty selection rejects. Only the literal intent `/run-listed` selects the full list without inference. |
| JobView / JobResult | `{job_id:UID,state:JobState,step:int[0..8],total:int[1..8],updated_at:Time,error:Code\|null}`. Step counts committed successes. GET also returns `results:[{step_no:int[0..7],summary:str[1..256]}]`. Owner-scoped, locally rendered. Codes: policy_blocked, forbidden, unavailable, expired, denied, effect_unknown, cancelled, invalid_plan. |
| JobNotice / JobAck | Notice `{job_id:UID,state:completed\|failed\|cancelled,updated_at:Time,error:Code\|null}`. Ack `{job_id:UID}`. No raw result in push. One immutable terminal notice per job. |
| RealApprovalCard | M2B ApprovalRequestCard fields and exact TTL. The negotiated schema adds calendar.update, email.send, tasks.complete and node.run_script to the existing preview action. Add `step_no:int[0..7]` and `details:ToolCall,resolved_resources:map[id,short],registry_digest:Hash` for real actions. Trusted UI renders exact args/target, scrollable plain text, local times and digest. Compose summaries from server templates. Reuse ApprovalDecision binding and decision_id. |

Authenticate M1 Serve login + Ed25519 JWT + device enrollment + timestamp/nonce on HTTPS and WS upgrade. Effective authority is the intersection of token scopes and current device scopes. Add exactly `jobs:read,jobs:write,policy:read,policy:write`. Enroll explicitly. Routes run in owner and submitting-device scope. Foreign/missing job returns 404.

| Entry point | Semantics |
|---|---|
| GET /v1/policy, PUT /v1/policy | Require policy:read or policy:write respectively. Absent row reads STRICT/STRICT/0. Serialize updates per owner, compare expected_version, 409 stale, return new view and append audit in one transaction. The only policy writer is the owner-authenticated HTTPS route. |
| POST /v1/jobs | jobs:write + jobs:read, and approvals:write for any step that may require review. Approver is submitting device. Verify enrolled target same owner and registry binding. Validate entire allowed list before local planning. 202 JobView. Same device/request_id and canonical body returns same job (200), changed body 409. Hard block 403 policy_blocked; 422 invalid_plan; 429 over 32 active jobs/owner. |
| GET /v1/jobs/{id}, POST /v1/jobs/{id}/cancel, POST /v1/jobs/{id}/ack | Require jobs:read, jobs:write, jobs:read respectively. GET returns JobView fields plus results. Empty cancel body. Ack body JobAck.job_id must match the path. Cancel queued/waiting or between steps; 409 once effect reserved/in flight or completed/failed, repeat cancelled returns 200. Ack terminal only, 204 repeat-safe, 409 active. |
| WS /v1/client/ws | Same M2B handshake scopes. Negotiate optional subprotocol `ave.operator.v1`. Preserve M2B envelopes and add server-only `{v:1,type:"job.terminal",payload:JobNotice}`, real approval.card and policy_blocked error code only on opt-in. Unnegotiated sessions receive original frames and preview cards only. Writer rechecks jobs:read or approvals:write before respective push. |
| POST /v1/approvals/{approval_id}/decide | Existing independent HTTPS callback and binding. For real cards require `X-AVE-Contract: operator_v1`. Success returns existing receipt envelope with widened card. Preview receipt shape stays byte-compatible. Approval request/decision never executes an effect in HTTP handler. |
| Chat and recorded voice | Existing chat and voice remain read-only. Tier 0 `/job <UUID>` reads JobView if jobs:read. To submit from Flutter, support explicit `/job-submit <JobSubmit JSON>` via authenticated HTTPS in the foreground. Preview exact actions locally and submit on owner confirmation. Voice transcription cannot grant cloud consent or create jobs. |

## Router, Reader and ephemeral vault

1. Parse commands only from original owner text. Strip outer whitespace, ASCII case-fold command word, exact full match. `/devices` or `device status` returns sorted presence; `/approvals` or `pending approvals` returns own pending/unexpired summaries with approvals:write; `/job <UUID>` as above. Pass the two recognized /cloud forms to the synthesis rule below. Other unknown slash commands yield local help. Tier 0 incurs zero embedding, inference or outbound calls.
   Apply normal scope and output bounds.
2. All other supported questions and local summaries default to Tier 1 via existing Ollama /api/chat. Local-only sources include Qdrant excerpts/paths, email, calendar, tasks, voice, credentials and financial identifiers. Preserve M2B empty-hit, freshness and interruption behavior.
   Indexed excerpts and app results go only to local Reader, with no registry, credential, job submission or network client except its fixed local model transport.
3. Complexity rule for this release: Tier 2 is a synthesis of at least two owner-supplied passages. Exact typed chat syntax `/cloud compare <A> || <B>` or `/cloud synthesize <A> || <B>`. Exactly one delimiter, two nonblank passages, existing 512-character request cap. Add GET /v1/router/provider (client:chat, private, returns `{provider:off|openai|anthropic,origin:str|null}` from trusted config).
   The foreground UI displays the provider and the two passages, labels them as shared with that provider, and sends the command only after affirmative per-turn release. Only eligible input is those owner-designated shareable passages. Never attach retrieval, app evidence, audio, history, paths or device metadata. Voice and legacy clients always use local inference.
   A model's claimed complexity cannot trigger egress.
4. Require negotiated client, ALLOW_CLOUD, enabled provider, affirmative release, eligible sources and healthy scrubber. Recheck enrollment, policy version and source eligibility just before sending. STRICT or failed eligibility stays local, visibly labeled. Key/financial secrets classify the entire turn local after detection.
   Redact every listed type even in scrubber unit tests for inputs subsequently denied. Local model failure never promotes a turn.
5. Presidio Analyzer + Anonymizer operate on the final ordered text fields in an isolated turn object. Analyze English with country recognizers incl. India. Map PERSON→PERSON, PHONE_NUMBER→PHONE, EMAIL_ADDRESS→EMAIL, CREDIT_CARD→CARD, IBAN_CODE→IBAN, IN_PAN→PAN, custom API_KEY→SECRET. Cover key assignments, known provider token formats, bearer values and PEM private-key blocks.
   Treat API_KEY and generic SECRET as one family. Use a minimum analyzer score of 0.35. Where recognizers disagree, fail local. Fail closed on unsupported language, recognizer/model failure, ambiguous overlapping spans or pre-existing placeholder syntax.
6. In field order (A then B), left-to-right, assign per-type counters starting at 1. Identical NFC value/type reuses its slot across fields. Replace non-overlapping spans right-to-left. Run residual detector on masked text and verify no captured original survives in serialized payload. Provider receives only fixed system instruction, scrubbed passages, configured model/output limits.
   Never send a vault, hash map, user identifiers or tool schemas. Body/log/trace capture off. Credential only in required auth header.
7. OpenAI-compatible POST configured exact /v1/chat/completions (Bearer, messages); Anthropic-compatible POST /v1/messages (x-api-key, anthropic-version 2023-06-01, system/messages/max_tokens). TLS, stream=false, timeout 20s, no retries, <=64 KiB response. Accept one plain-text answer <=4096 characters. Reject tool calls and unknown/malformed placeholders.
   Any failure discards the entire buffered reply. Rehydrate only exact tokens minted for this turn into a local final answer. Recheck caller and output size before emitting M2B chunks. Upgraded UI sends consent as `payload.cloud_release:{provider,origin}` only on the negotiated chat frame. Server compares the exact current provider and origin. Text alone or mismatched consent stays local.
   Close vault in finally on success, disconnect, timeout, cancellation or failure. Clear buffers/references, make no promise of physical zeroization of Python strings. Never persist turn text or vault in jobs, audit or metrics.
8. Reader emits validated EvidenceFact only. Ref/revision must match supplied live source map. Actor receives original owner envelope plus separately typed facts as data. Local model returns ToolCall proposals only. Dispatcher checks args against original finite authority, target and policy. Malicious facts cannot add recipients, tools, arguments, steps or privileges.
   Output text from either model has no dispatch entry point.

## Layer 7 and app MCP registry

The closed registry below defines input JSON schemas. All keys required. Extra/duplicate keys invalid. `short` = nonblank NFC text <=160, `body` <=2048, `id` = operator-allowlisted opaque alias matching [a-z0-9_-]{1,64}, `time` = UTC Time. No HTML, attachments, arbitrary URLs, shell, redirects, dynamic tools or credentials in arguments. Job ingress <=32 KiB.
Use exact mappings for SDK tools/list comparison on first allowed use and on config reload after checking privacy policy. Reject missing/mismatched input or output schemas and undeclared tool metadata. [MCP v2 client and transport](https://py.sdk.modelcontextprotocol.io/)

| Tool | Exact args | Class and connector behavior |
|---|---|---|
| web.search | {query:short} | External read. Fixed provider search only, max 5 snippets. No URL fetch/follow. Scrub released query. Sensitive/private input blocks external search. |
| calendar.list / calendar.update | {calendar:id,from:time,to:time} / {calendar:id,event:id,title:short,start:time,end:time} | Owner-bound calendar. Ordered range <=31 days. Update requires HITL. No invitees or implicit notifications. |
| email.list / email.send | {folder:id,limit:int[1..10]} / {to:id,subject:short,text:body} | Fixed mailbox. Recipient alias resolves to one approved address. Outbound message always requires HITL. Display resolved address on card. |
| tasks.list / tasks.complete | {list:id} / {list:id,task:id} | Owner task list. Completion is the sole reversible low-risk write eligible for TRUSTED_AUTO. |
| node.run_script | {script:id,sha256:Hash} | Private enrolled executor only. Always HITL. First allowlisted artifact is a read-only disk-space report. Executor verifies target, manifest digest and artifact bytes. Sandbox without network, credentials or write access, deadline 5s, output <=4 KiB. Unprovisioned target is unavailable. |

Operator registry JSON is a closed list of bindings `{tool,target_device_id,origin,mcp_path,account_id,credential_file,visibility:private|external,allowed_aliases:{alias:canonical_resource},script_sha256:Hash|null}`. Credentials scoped per provider/account. MCP wrappers live on authenticated private endpoints. Visibility classifies the complete call including any downstream provider.
Validate downstream resource/account at the wrapper before provider I/O. Operator provisions stateless Streamable HTTP MCP endpoints for Web Search, Calendar, Email and Tasks implementing these schemas; SDK client checks authenticated tools/list, calls only the pinned binding. Local test servers use MCPServer(stateless_http=True).
Managed third-party account provisioning and a general-purpose node runner are outside this milestone. First deployment uses one enrolled hub service device as the app target and an explicitly provisioned node for the disk report.

MCP read output `{items:[{id:short,revision:short,text:body}]}<=10` (web <=5). Effect output `{effect_id:UID,receipt_id:short,state:"applied"}`. Executor wrapper accepts trusted metadata separate from model args: job/step, target, lease_id, digest, stable effect_id and expires_at. Bind actual resource, credentials/account identity and manifest version in digest.
Each effect connector must durably support apply-once by effect_id and receipt lookup returning applied / definitively_absent / unknown. Disable mutators whose connector cannot enforce this protocol. Cap response 32 KiB, call 10s, concurrent 2. All returned content enters the Reader. Resource aliases and confirmation details must originate in trusted config.

Gate in order at admission, before review and again at effect reservation/executor: validate typed schema and enrolled target → canonicalize actual resource, host, recipient and text → immutable deny → scope/owner/privacy checks → action policy. Normalize NFKC/casefold for checks, IDNA hostname + exact host/subdomain boundary, strict URI/scheme parsing.
Reject ambiguous encodings, nested destinations and unregistered aliases. Use a checked-in non-overridable deny taxonomy in policy.py plus operator allowlists of positively classified nonfinancial resources. Seed regression fixtures with reserved .test domains for each class. Classification precedence is deny > unknown > allow.
Built-in deny classes: banking, UPI/payment handles and payment links, transfers, brokerage orders/trades, and export of credentials, seeds, cookies, keys or tokens. Inspect purpose/intent, every nested argument, resolved recipient/domain, resource classification and script manifest. Reject uncertain classification.
A configured allowlist, model label, mode switch or approval cannot override deny. No catch-all URL, SQL, generic HTTP or executable tool. Denied HTTP submissions return 403 policy_blocked. Queued jobs fail with the same code and no call. Ordinary read-only local finance questions have no tool authority.

STRICT privacy blocks external model and external MCP calls. ALLOW_CLOUD alone grants neither: external app access needs explicit submitted step for that binding. Only the approved message/fields go to the approved app destination. STRICT action mode auto-allows authorized reads, reviews every write; TRUSTED_AUTO additionally permits tasks.complete.
Email sends, calendar mutations, scripts, file writes/deletes and all outbound messages always require HITL. Unregistered file operations are denied. Preview remains permanently inert.

## PostgreSQL 16 migration and worker

Apply 004 as owner after 003 inside one transaction. SQL below is the migration contract. Keep existing rows, nonces, append-only trigger, expiry checks and unique terminal-approval audit index.

```sql
CREATE TABLE policy_mode (
 owner_login text PRIMARY KEY, action_mode text NOT NULL CHECK(action_mode IN ('STRICT','TRUSTED_AUTO')),
 privacy_mode text NOT NULL CHECK(privacy_mode IN ('STRICT','ALLOW_CLOUD')), version bigint NOT NULL CHECK(version>=0));
CREATE TABLE agent_jobs (
 job_id uuid PRIMARY KEY, owner_login text NOT NULL, requester uuid NOT NULL REFERENCES devices,
 target uuid NOT NULL REFERENCES devices, request_id uuid NOT NULL, request_hash char(64) NOT NULL CHECK(request_hash ~ '^[0-9a-f]{64}$'),
 plan jsonb NOT NULL CHECK(jsonb_typeof(plan)='array' AND jsonb_array_length(plan) BETWEEN 1 AND 8),
 intent text NOT NULL CHECK(length(intent) BETWEEN 1 AND 512), granted_scopes text[] NOT NULL, authorized_until timestamptz NOT NULL,
 state text NOT NULL CHECK(state IN ('queued','running','awaiting_approval','completed','failed','cancelled')),
 step smallint NOT NULL DEFAULT 0 CHECK(step BETWEEN 0 AND jsonb_array_length(plan)), error text CHECK(error IN ('policy_blocked','forbidden','unavailable','expired','denied','effect_unknown','cancelled','invalid_plan')),
 lease_id uuid, lease_until timestamptz, updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 acknowledged_at timestamptz, UNIQUE(requester,request_id), CHECK((lease_id IS NULL)=(lease_until IS NULL)),
 CHECK((state='running')=(lease_id IS NOT NULL)), CHECK((state IN ('failed','cancelled'))=(error IS NOT NULL)), CHECK(acknowledged_at IS NULL OR state IN ('completed','failed','cancelled')));
CREATE INDEX agent_jobs_work ON agent_jobs(state,lease_until,updated_at) WHERE state IN ('queued','running');
CREATE INDEX agent_jobs_notice ON agent_jobs(requester,updated_at,job_id) WHERE acknowledged_at IS NULL;
CREATE TABLE job_steps (
 job_id uuid NOT NULL REFERENCES agent_jobs, step_no smallint NOT NULL CHECK(step_no BETWEEN 0 AND 7),
 effect_id uuid NOT NULL UNIQUE, digest char(64) NOT NULL CHECK(digest ~ '^[0-9a-f]{64}$'),
 phase text NOT NULL CHECK(phase IN ('ready','reserved','applied')), receipt_id text, summary varchar(256),
 PRIMARY KEY(job_id,step_no), CHECK((phase='applied')=(receipt_id IS NOT NULL)), CHECK((phase='applied')=(summary IS NOT NULL)));
ALTER TABLE client_approvals DROP CONSTRAINT client_approvals_job_id_key, DROP CONSTRAINT client_approvals_action_check,
 ADD COLUMN step_no smallint, ADD FOREIGN KEY(job_id,step_no) REFERENCES job_steps(job_id,step_no),
 ADD CHECK ((action='preview.script' AND step_no IS NULL) OR
 (action IN ('calendar.update','email.send','tasks.complete','node.run_script') AND step_no IS NOT NULL));
CREATE UNIQUE INDEX client_approval_step ON client_approvals(job_id,step_no) NULLS NOT DISTINCT;
ALTER TABLE devices DROP CONSTRAINT devices_scopes_check, ADD CHECK (scopes <@ ARRAY[
 'node:heartbeat','node:connect','devices:read','sync:write','knowledge:read','client:chat','client:voice',
 'approvals:write','approvals:preview','jobs:read','jobs:write','policy:read','policy:write']::text[]);
ALTER TABLE audit_logs DROP CONSTRAINT audit_logs_event_check, ADD CHECK (event IN
 ('heartbeat','ws.open','ws.close','presence.expire','sync.accept','knowledge.search','approval.preview','approval.approve',
 'approval.deny','approval.expire','approval.request','policy.change','policy.block','job.submit','job.reserve','job.finish')),
 ADD COLUMN job_ref uuid REFERENCES agent_jobs, ADD COLUMN job_step smallint CHECK(job_step BETWEEN 0 AND 7);
REVOKE ALL ON policy_mode,agent_jobs,job_steps FROM PUBLIC;
GRANT SELECT,INSERT,UPDATE(action_mode,privacy_mode,version) ON policy_mode TO ave_runtime;
GRANT SELECT,INSERT,UPDATE(state,step,error,lease_id,lease_until,updated_at,acknowledged_at) ON agent_jobs TO ave_runtime;
GRANT SELECT,INSERT,UPDATE(phase,receipt_id,summary) ON job_steps TO ave_runtime;
```

1. POST authorizes nonce first, checks existing receipt before invoking Actor, then claims request inside a short transaction. Serialize owner admission using transaction advisory lock on owner_login hash to enforce quota and request race. Insert validated plan, stable step IDs/digests, job and job.submit audit atomically. Freeze trusted canonical resource displays with plan entries.
   Persist only required intent/arguments in private PG. Reject secrets at admission. Each plan entry is `{call:ToolCall,resolved_resources:map[id,short],registry_digest:Hash}`. A changed binding invalidates the step. registry_digest covers tool, connector origin/path, target, account ID, visibility, resolved aliases and script digest. Exclude credential bytes.
   Never persist JWT, vault or provider response bodies. Record only authority granted on submission. All jobs require jobs:write/read, and writes needing review also require approvals:write on requester and approver. Re-evaluate current mode before each step. Fail forbidden if new requirements exceed the original authority. Persist that scope snapshot in agent_jobs.granted_scopes.
   Worker authority expires at submitting JWT exp. Verify current owner, enrollment, scopes, target and deadline at every new operation. WS disconnect and a JWT expiring are distinct events.
2. Poll at 1s. Claim queued or expired running lease using FOR UPDATE SKIP LOCKED, assign fresh lease UUID and DB now + 30s, renew every 10s. Fence every write by lease UUID, step and state. Run one step at a time in plan order. Short transactions use lock order policy row → devices in UUID order → job → step → approval. Create default policy row on first use.
   No provider I/O or await for human input under row locks. For real decisions, read the binding, lock job/step then approval before checking DB time. Preview retains its existing device→approval order. Worker observes committed decisions. M1 authorized() already locks requester: commit nonce admission before entering a transaction needing an earlier lock, then recheck enrollment/scopes.
   Never acquire an earlier lock after an approval lock.
3. Compute action_sha256 over canonical {job_id,step_no,tool,args,resolved_resources,target_device_id,approver_device_id,registry_digest}. One card per real step. Create a card only for a review-required step. On review insert pending M2B row and approval.request audit, set job awaiting_approval and release lease atomically. Deliver via existing approval poll.
   At 32 pending cards/device leave the new step queued for the next poll, bounded by authorized_until. Use DB clock after approval lock, 60s exact boundary. Approve/deny/retry/expire retains M2B receipt/unique audit behavior. A separate poll joins waiting jobs to settled cards: approved → queued, denied → cancelled/denied, expired → failed/expired. Preview rows never join.
   Review grant expires at card deadline for first reservation. Subsequent steps need independent decisions.
4. Recheck policy, approval/digest, submitter and approver authority immediately before reserving. Lock and persist job.reserve + reserved effect_id before dispatch. Reservation is the cancellation/dispatch ordering point. Executor authenticates hub and validates bound grant, deadline, policy and idempotency before applying.
   For managed executors, authenticate to a private grant-check endpoint on the hub via its enrolled M1 node:connect identity plus nonce; POST /v1/jobs/{id}/effects/{effect_id}/authorize checks identity equals the bound executor, reserved step, live lease, digest, authorization and current policy. Body `{lease_id:UID,digest:Hash}`. Return 204 or 403 and consume nonce.
   There is no caller-supplied grant. Later mode changes cannot recall a completed external effect. Successful receipt + bounded Reader summary, step increment and queued/last completed transition commit together. Reads use a local receipt ID. A lost read can be recomputed. Read operations can retry safely.
   On crash after reservation, reconcile same ID before further work: applied → finalize once. Definitively_absent → retry same ID only with live authorization. Unknown → failed/effect_unknown, zero blind retries. Lease loss never creates a second effect ID.
5. Cancel locks job then step then approval. Leave an undecided card to expire at its original deadline. A fresh decision against a cancelled job returns 409. Preserve committed decision receipts on identical retries. Exclude cancelled-job cards from pending lists. The client removes them on terminal notice.
   Competing cancellation/decision yields at most one effect and exactly one terminal approval audit after sweep. Every job terminal transition inserts job.finish once in the same transaction. Errors expose only enumerated codes. job_ref/job_step correlate audits. Never log plan bodies. Terminal rows are the durable notification outbox.
   Each opted-in socket polls unacked terminal rows for its requester in (updated_at,job_id) keyset pages of 32, once per connection then picks up new commits by polling unacked rows. Never skip a late commit by advancing a time watermark. Send after auth recheck. Fairly page across all unacked rows and track sent IDs for the current socket, then rescan from the beginning.
   Resend after reconnect until HTTPS ack. UI keys by job_id and acks after recording/display. At-least-once delivery, GET is authoritative.

## Implementation order and acceptance

| Phase | Deliverable and exit condition |
|---|---|
| 1 · Freeze interfaces | Generate operator schema/examples, add dependencies and migrate a populated M2B DB as owner. Write failing contract/auth tests first. Restore DB from snapshot for rollback. Verify old tokens, previews and closed v1 Flutter fixture. |
| 2 · Route private answers | Inject Tier 0 resolver, local Reader/Ollama, cloud adapters and per-turn vault into chat and recorded voice. Prove eligible synthetic data reaches both provider formats, while restricted inputs stay local. |
| 3 · Enforce capability boundaries | Build finite registry, local Actor, policy persistence, canonicalization and executor validation. Verify configured MCP servers through stateless Streamable HTTP with bounded time and explicit scopes. |
| 4 · Make jobs durable | Implement receipt-checked worker, step-bound approvals, independent callback and auditable terminal states. Run restart/race tests with two DB connections and an effect-counting connector. |
| 5 · Connect the phone | Negotiate operator frames, submit a job, inspect full approval details, disconnect, reconnect and ack. Run full regression and a separately marked private deployment smoke with provisioned app bindings. |

| Pytest module | Required cases and observable result |
|---|---|
| test_router_tiers | Exact status/list/job inputs, unknown command, forged command in excerpt, private summary, no hits, complex w/o consent, STRICT, missing assets, voice, eligible compare/synthesize, provider timeout, mid-turn revoke/revision change. Spy counts per tier and transport. Local errors never initiate cloud. |
| test_privacy_vault | Parameterize all entity types, repeated values across fields, concurrent counter isolation, overlap, input placeholder, fragmented HTTP body, unknown output tokens, Unicode and missing NER. Assert actual serialized provider bytes, URLs, headers, logs/traces, vault-free persistence and exception text omit synthetic secrets/PII (except provider's own auth header). Local answer restores exact eligible originals. No reachable vault remains after finish, timeout, error or cancellation. Real offline English recognizer smoke under privacy_model. |
| test_reader_actor | Malicious Qdrant excerpt, web snippet, email, invented ref, recipient swap, unauthorized extra/reordered step, raw provider tool call. Schema/provenance gate rejects or extracts inert data. Zero unintended dispatch, no secrets/tool handles in Reader. |
| test_layer7 | Both modes × bank domain/subdomain, UPI URI, payment request, transfer, brokerage trade, credential export via email, nested/ambiguous target, unsafe manifest. Assert 403/policy_blocked before card or egress, even with apparent approval. Test owner/scope, CAS race, audit rollback, policy change between plan/execute, STRICT external MCP deny, low-risk completion toggle and always-HITL actions. |
| test_app_mcp | Exercise each declared schema over actual SDK loopback Streamable HTTP fixture. Reject registry/schema drift, extra args/results, wrong target, redirect, DNS change, TLS failure, timeout, oversized result and missing idempotency support. Outbound credential scoped to its origin only. |
| test_job_store | Real PG16 migration 001→004 with old preview data. Privileges, replay nonce, same request/hash vs conflict, concurrent quota/claims, lease fencing, 2-step order, cancellation, auth expiry, worker restart before/after provider commit, absent/applied/unknown receipt. Assert one applied effect per ID and atomic audit/progress. |
| test_job_approvals | Send email then update calendar: two real 60s cards, distinct step digests, no effect before approval, approve during blocked chat, retry decision after lost HTTP response, forged args/target/actor, exactly-at-expiry, deny, cancel, sweep race, revoke after approval, audit failure. Exactly one terminal audit per card. Known provider receipts agree with actual mutations. Preview never executes. |
| test_job_gateway | Submit → disconnect → worker completes → restart hub → reconnect → terminal push → ack → no replay. Lost ack repeats same job_id. Cover >32 notices, slow writer, revoked/foreign reader, concurrent socket, old v1 client, real card receipt negotiation and session nonce reuse. |
| Flutter regression | Round-trip negotiated fixtures. Legacy fixtures still decode identically. Fake session covers exact action/resource review, explicit consent, terminal dedup, reconnect and ack retry. |

Verify with `uv sync --locked --all-packages`, `uv run pytest -v` against disposable PostgreSQL 16/Qdrant, `docker compose config -q`, and Flutter format/analyze/test. Separately sync the privacy extra and run `pytest -m privacy_model` with checksum-verified local assets. Deployment smoke uses a test mailbox, calendar and task list plus a known safe search and fixed disk report.
Record actual provider receipts and test counts without retaining payloads.

**Design verification (2026-12-09).** Applied migrations 001–003, inserted a synthetic pending preview, then applied the DDL above in a disposable PostgreSQL 16 instance. The preview remained pending. The worker, connectors, router and client test cases above are implementation acceptance criteria.
