# Architecture

The system produces an **evidence-based, explainable recommendation**. It never approves or rejects: every run ends in
`PENDING_HUMAN_REVIEW` and an authorised officer decides.

**Deployment (current):** the research MCP server is *embedded* in the backend (mounted at `/mcp`, `EMBED_MCP=true`), so
one process serves `/api/v1/*` and `/mcp`. `backend/app/mcp_server/` imports nothing from the rest of `backend/app/` (api, agents, services) and can be deployed alone later
(`EMBED_MCP=false`, `MCP_SERVER_URL=...`, `python -m backend.app.mcp_server.server`; same image, see docker-compose `standalone` profile).

**Scoring source:** T1-T8 weights, confidence formula (45/25/20/10), 0.6 cannot-confirm multiplier, weakest-link cap (60),
status bands (60/85) come from the scorecard document and live in `config/weightage.json` (status `PROPOSED_NOT_APPROVED`).

## 1. High-level architecture
```mermaid
flowchart LR
  FE[GeM frontend] --> API[FastAPI /api/v1]
  subgraph Backend process
    API --> VAL[Validate + normalise]
    VAL --> DOC[Document extraction]
    DOC --> ADK[ADK Runner + ParallelAgent]
    ADK --> MCP[(Embedded MCP /mcp)]
    ADK --> AGG[Evidence aggregation]
    AGG --> XV[Cross-verification]
    XV --> OWN[Ownership graph]
    OWN --> RULES[Rule engine]
    RULES --> SCORE[Scorecard T1-T8]
    SCORE --> REC[Deterministic recommendation]
    RULES --> PROF[Profile trust score: 4 sections, /ui]
    REC --> EXPL[Recommendation agent: explanation only]
  end
  MCP --> T[Tavily] & E[Exa] & G[GLEIF] & D[(Gov datasets)]
  EXPL --> HR[Human review]
  HR --> STORE[(JSON files + Excel)]
```

## 2. Low-level components
```mermaid
flowchart TB
  main --> api[api/*] --> deps[dependencies: container + officer auth]
  deps --> exec[ExecutionManager] --> runner[agents/runner.py]
  exec --> vs[verification_service.compute]
  vs --> agg[evidence_aggregator] --> em[entity_matcher]
  vs --> oc[ownership_calculator NetworkX]
  vs --> re[rule_engine] --> cfg1[(business_rules.json)]
  vs --> se[scoring_engine] --> cfg2[(weightage.json)]
  vs --> rs[recommendation_service]
  vs --> mrs[manual_review_service]
  exec --> hub[EventHub SSE] --> ev[(events.jsonl)]
  exec --> repo[repositories] --> st[Storage: atomic JSON + locks]
  api --> rep[report_service Excel]
```

## 3. Multi-agent execution
```mermaid
flowchart TB
  S[Isolated ADK session per run] --> P{ParallelAgent research_team}
  P --> A1[Government agent -> government_findings]
  P --> A2[Ownership agent -> ownership_findings]
  P --> A3[Public intelligence agent -> public_intelligence_findings]
  P --> A4[Product agent -> product_findings]
  P --> A5[Digital presence agent -> digital_presence_findings]
  P --> A6[Social media & news agent -> media_findings]
  FC[Offline GSTIN/PAN/CIN checks] --> V
  A1 & A2 & A3 & A4 & A5 & A6 --> V[Pydantic validation + bounded JSON recovery]
  V --> C[Citation validation vs provider-returned URLs]
  C --> D[Deterministic engines]
  D --> R[Recommendation agent: no tools, explains only]
```
Before any model turn, the form-determined first calls of every agent (registry lookup, GSTIN/CIN checks, website search,
marketplaces, social profiles, news) run concurrently (`agents/prefetch.py`) and each agent receives its own results; their URLs
count as provider URLs for citation validation. Each agent then runs in its own ADK Runner and session with its own time limit
(the ParallelAgent form remains in `orchestrator.build_research_team`). Each agent has a unique output key, its own `McpToolset`, an allow-listed tool filter and a tool-call budget. Each agent's
evidence is streamed (`evidence.collected` / `evidence.unavailable`) as soon as that agent answers, so the /ui sections fill live. A model/tool
failure in one agent is isolated (`on_model_error_callback`); the others keep their results and the failed agent's fields are
unavailable, not mismatched.

## 4. MCP server integration
```mermaid
flowchart LR
  AG[ADK McpToolset x4] -- Streamable HTTP --> M[/mcp: gem-research-mcp/]
  M --> R{Router}
  R -->|general| T1[Tavily] --> E1[Exa] --> GAP1[Evidence gap]
  R -->|legal_entity| G1[GLEIF] --> DS[Datasets] --> T2[Tavily] --> E2[Exa] --> GAP2[Evidence gap]
  R -->|product| T3[Tavily] --> E3[Exa] --> GAP3[Evidence gap]
  M --- C[(File cache TTL)] & U[(Usage + budgets)]
  M --> F[fetch_public_page: SSRF-safe]
```
Fallback happens only on error / insufficient results; Exa is not called when Tavily suffices.

## 5. End-to-end sequence
```mermaid
sequenceDiagram
  participant O as Officer/UI
  participant A as FastAPI
  participant X as ExecutionManager
  participant G as ADK agents
  participant M as MCP /mcp
  participant P as Providers
  O->>A: POST /applications, /verify (Idempotency-Key)
  A->>X: start (one run per application)
  X-->>O: 202 run_id (SSE: /stream)
  X->>G: research (4 parallel agents)
  G->>M: tools
  M->>P: Tavily/Exa/GLEIF
  P-->>M: results
  M-->>G: normalised responses
  G-->>X: findings JSON
  X->>X: aggregate, match, ownership, rules, score, recommend
  X->>G: explanation (no tools)
  X-->>O: PENDING_HUMAN_REVIEW + manual tasks
  O->>A: manual-review / decision (officer auth)
```

## 6. Human approval workflow
```mermaid
stateDiagram-v2
  [*] --> SUBMITTED
  SUBMITTED --> VERIFYING: /verify
  VERIFYING --> PENDING_HUMAN_REVIEW: run complete
  PENDING_HUMAN_REVIEW --> PENDING_HUMAN_REVIEW: manual evidence -> new revision
  PENDING_HUMAN_REVIEW --> APPROVED: officer decision
  PENDING_HUMAN_REVIEW --> REJECTED: officer decision
  PENDING_HUMAN_REVIEW --> ADDITIONAL_DOCUMENTS_REQUIRED: officer decision
```
Decisions require officer credentials, a reason, the current `verification_run_id` (and optionally `revision`); stale
decisions get HTTP 409. AI agents hold no officer credentials.

## 7. Evidence and citation flow
```mermaid
flowchart LR
  TR[Tool result URLs] --> PU[(provider_urls set)]
  AG[Agent finding + source_url] --> CV{Citation validator}
  PU --> CV
  CV -->|URL from provider/official/manual| OK[Kept]
  CV -->|invented or homepage| STRIP[URL stripped -> UNVERIFIED + manual task]
  OK --> RV[Re-verify: compare submitted vs observed]
  RV --> LED[(evidence.json revisions)]
```
Statuses are recomputed deterministically; the LLM's claimed status is ignored. Restricted sources (CAPTCHA/login/denied/
timeout/not found) become `UNVERIFIED` + a manual task with the official portal URL, never `MISMATCHED`.

## 8. OEM verification screen (/ui)
```mermaid
flowchart LR
  U[Officer: entity name + GSTIN] --> S[POST /api/v1/ui/verifications]
  S --> X[ExecutionManager run]
  X -->|SSE /stream| P[ /ui page: agents, log, provisional section scores]
  X --> F[profile_scorecard.compute]
  F -->|GET /profile| P2[Final score, flags, land-border map]
```
Sections and weights come from `config/profile_scorecard.json` (status `PROPOSED_NOT_APPROVED`). Item kinds: `match`,
`any_match`, `observed`, `status` (bad words raise a hard flag, e.g. a cancelled GST registration), `prefix_match`,
`prefix_observed`, `land_border` (from the T1-T8 rule results). The score is informational; the officer decides.
