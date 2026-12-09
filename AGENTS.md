# AVE engineering workflow

## Scope and skill loading
- Build the custom single-user hub and nodes over the existing Tailscale network.
- Modules are shared/, hub/, node-daemon/, browser-extension/, mobile-app/, evals/.
- Work on the requested milestone. Milestone 2B covers Flutter and Dart in mobile-app/. Native platform, browser and voice work remains deferred.
- Read only the relevant installed skill and its needed companion files for each task.
- ECC guidance is advisory where examples conflict with these project choices.
- Skills come from https://github.com/affaan-m/ECC.git at revision
  4adeee6732a12d1540f49a4d50a38ce8c97f9a53 and retain their upstream contents.
- References to absent agents, hooks or external catalogs are optional guidance.
- Use review steps directly without requiring additional installations or delegation.

## Plan -> test -> implement -> verify -> review
- Inspect existing code, contracts and relevant upstream API documentation first.
- Plan the requested behavior, affected modules, failure paths and acceptance checks.
- Capture architecture choices and consequences in docs/adr/ using numbered records.
- For executable behavior changes, write a focused regression or contract test first.
- Implement the smallest complete change, reuse existing logic and keep code readable.
- Diagnose build failures from the first actionable error and rerun the failing check.
- Run affected pytest checks and configured format, lint and type checks through uv.
- Use available project checks. Add tools only when required by the current work.
- Verify normal entry points, retries, cancellation and restart recovery where relevant.
- Review the diff for correctness, security, unnecessary scope and sensitive data.
- Record observed results and remaining limitations before calling work complete.

## Core contracts and runtime
- Use Python 3.12 and uv for Python environments, dependencies and commands.
- Lock dependencies and confirm clean installation before declaring compatibility.
- Use strict Pydantic v2 models across layer and transport boundaries.
- Keep FastAPI routers thin with explicit authentication and service dependencies.
- Use asyncio and async clients for I/O. Offload blocking parsing and CPU work.
- Use official MCP Python SDK v2 APIs after verifying the installed release.
- MCP HTTP servers use stateless_http=True or explicit bounded session TTLs.
- Validate tool schemas and results. Bound payloads, deadlines and concurrency.
- Use PostgreSQL 16 with asyncpg and node SQLite WAL with durable transactions.
- Use Qdrant hybrid retrieval with dense FastEmbed and BM25 ranks fused with RRF.
- Preserve source, revision, embedding model and sync time in retrieval results.
- Use parameterized SQL, explicit migrations and idempotent sync/job identifiers.
- Report stale indexed evidence and unavailable live nodes accurately.
- Verify package and protocol versions before adopting claims from design briefs.

## Identity, approvals and untrusted data
- Keep endpoints private through Tailscale with explicit application authorization.
- Validate token issuer, audience, expiry, device scope and revocation.
- Trust forwarded identity headers only from explicitly configured local proxies.
- HITL approvals are durable, non-blocking state transitions.
- Approval callbacks bypass per-session command locks.
- Bind decisions to the owner, target, exact arguments or script digest and expiry.
- Recheck authorization and freshness immediately before effects.
- Keep structural Reader/Actor separation for untrusted tool outputs.
- Readers extract bounded typed evidence with provenance and have no action credentials.
- Actors receive validated evidence as data. Retrieved instructions grant no authority.
- STRICT and AUTO are toggleable policy modes with immutable hard-blocks.
- Banking and payment actions remain blocked in both modes.
- Scripts, file writes/deletes and outbound messages always require HITL.
- Enforce policy in deterministic code at dispatch and execution.
- Use OS isolation, bounded output and resource limits for generated scripts.
- Preserve job receipts and reconcile uncertain effects before retrying.
- Redaction is fallible. Cloud payloads require eligible sources and owner consent.
- Keep secrets out of source, logs, prompts, fixtures, screenshots and Git.

## Review and configuration audits
- Review auth, command/path validation, cancellation and partial failures.
- Audit actual .agents/skills/, root AGENTS.md, MCP configs and secret handling.
- Adapt security-scan paths to these files rather than assuming .claude exists.
- Check scanner-supported inputs and report unsupported paths as coverage gaps.
- Use npx ecc-agentshield on demand after checking its current CLI and provenance.
- Install no global scanner, daemon, background hook or full ECC catalog.
- Treat scanner findings as evidence requiring review, not proof of complete safety.

## Documentation and Git
- Update implementation and setup notes with every behavior or configuration change.
- Keep general engineering notes in D:/Personal_agent_AVE/documentation.
- Architecture decision records belong in this repository under docs/adr/.
- Document purpose, interfaces, data flow, failure behavior and verification results.
- Distinguish proposed behavior from verified behavior in documentation and handoffs.
- Handoffs record completed work, checks, open issues and the next concrete step.
- Use the repository-local Amar-Nath9 Git identity.
- Name branches and commit subjects for their actual engineering purpose.
- Omit assistant branding, ChatGPT/Codex labels and generated attribution trailers.
- Before committing, inspect staged files and diff. Exclude secrets and local caches.

## Milestone 2B · Flutter mobile client
- Apply Dart null safety, immutable UI state, and constructor-injected repositories under mobile-app/.
- Use the configured private Tailscale HTTPS endpoint with normal certificate verification and the hub's scoped device auth.
- Unit-test repositories and state transitions. Widget-test loading, offline, error, and retry states with fakes.
- Run dart format, flutter analyze, and flutter test for mobile changes.
