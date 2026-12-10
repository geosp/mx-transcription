# Project Initialization: mx-transcription

## 1. Mission

You are starting from an empty directory named `mx-transcription`.

Your objective is to establish a functional baseline for a new, self-hosted, API-first, model-independent audio and video transcription engine.

This is not a ground-up rewrite. It is a controlled architectural extraction and modernization of the existing MxWhisper project, drawing on the more mature architecture established in mx-tts-engine.

Preserve the valuable engineering work already completed in MxWhisper while eliminating responsibilities that no longer belong to the transcription domain.

The resulting project must be independently buildable, testable, deployable and consumable through a documented REST API.

A separate project named `mx-transcription-mcp` will eventually expose these capabilities through MCP. That project is outside the scope of this initial effort.

## 2. Important instructions for this initial phase

This is a project establishment and baseline development exercise.

**Do not invoke or use the formal implementation planning, design review or implementation review skills during this phase.**

Specifically:

- Do not invoke `impl-plan`.
- Do not invoke `design-review`.
- Do not invoke `impl-review`.
- Do not initiate formal implementation review cycles.
- Do not create the formal phased implementation planning structure yet.
- Do not require independent reviewer approval before establishing the initial baseline.
- Do not spend this phase building agent infrastructure or development governance.

These processes will be introduced later, once the project has a meaningful functional baseline.

You may inspect the reference projects' engineering conventions to understand how the new project should eventually fit into the ecosystem.

Maintain concise working notes, architectural decisions, source extraction records and a practical task checklist as needed. These are not substitutes for the formal implementation process that will follow.

Focus on understanding, extracting, adapting, implementing and validating the application.

## 3. Reference repositories

The following repositories are mandatory reference sources. Each serves a distinct purpose.

### 3.1 MxWhisper: Functional donor project

https://github.com/geosp/mxwhisper

This is the primary source of existing functional implementations.

Inspect the actual source code, tests, documentation, deployment configurations, workflows, database models and inference implementations.

Identify valuable existing code related to:

- Audio ingestion and validation.
- Audio preprocessing.
- Whisper inference.
- Multilingual transcription.
- Language detection.
- Segment-level timestamps.
- Word-level timestamps.
- Transcript representation.
- Subtitle generation.
- Temporal workflows and activities.
- Job lifecycle management.
- Progress reporting.
- Database persistence.
- Error handling.
- Retry and recovery mechanisms.
- Configuration management.
- Automated tests.

Reuse and adapt existing implementations wherever appropriate.

Do not assume that every capability described in the documentation is implemented correctly. Verify against the source code and existing tests.

The objective is to extract the useful substance of MxWhisper, not reproduce the entire application.

### 3.2 mx-tts-engine: Primary architectural reference

https://github.com/geosp/mx-tts-engine

This is the primary architectural reference for the new application.

Study its actual implementation, paying particular attention to:

- API-first architecture.
- Independent inference services.
- Model-provider abstractions.
- Engine capability discovery.
- Runtime engine configuration.
- Separation of CPU processing and inference execution.
- Temporal workflows and activities.
- Worker responsibilities.
- Durable execution.
- Server-Sent Events.
- Versioned REST endpoints.
- Published OpenAPI contracts.
- Structured error responses.
- Artifact management.
- Health checks.
- Dependency isolation.
- Docker Compose deployment.
- Automated testing.

Adapt these patterns to the transcription domain.

Do not blindly copy TTS-specific functionality or replace working MxWhisper components simply because mx-tts-engine implements them differently.

For example, retain PostgreSQL where appropriate rather than switching to MongoDB merely because mx-tts-engine uses it.

### 3.3 mx-tts-mcp: API consumer reference

https://github.com/geosp/mx-tts-mcp

Study this repository to understand how an independent MCP server consumes an API-first domain engine.

Pay particular attention to:

- Published API contracts.
- Capability discovery.
- Backend resource identifiers.
- Resumable operations.
- Composite task-oriented tools.
- Structured error responses.
- Bounded waits.
- SSE consumption.
- Artifact retrieval.
- Contract testing.

The purpose of this reference is to ensure that the mx-transcription API will be suitable for a future independent MCP server.

Do not implement an MCP server or add MCP dependencies to mx-transcription.

### 3.4 mx-knowledge: Domain boundary reference

https://github.com/geosp/mx-knowledge

This project owns knowledge acquisition, normalization, semantic understanding, classification, chunking, embeddings, indexing, persistence and retrieval.

Study its current architecture, documentation and integration requirements to understand the boundaries between transcription and knowledge management.

Mx-transcription will eventually replace MxWhisper as a transcription provider for mx-knowledge.

The intended dependency direction is:

`mx-knowledge → mx-transcription REST API`

Mx-transcription must never depend on mx-knowledge to perform transcription.

Do not implement the integration inside mx-knowledge during this phase.

## 4. Absolute repository isolation

**All reference projects are strictly read-only.**

This is a non-negotiable requirement.

You are authorized to create and modify files only within the new `mx-transcription` project directory.

You may inspect existing local copies of the reference repositories or clone read-only copies into a separate temporary reference workspace when necessary.

Under no circumstances may you:

- Modify MxWhisper.
- Modify mx-tts-engine.
- Modify mx-tts-mcp.
- Modify mx-knowledge.
- Modify Skill Central.
- Modify mcp-service-kit.
- Modify any other existing project.
- Commit changes to a reference repository.
- Create branches or pull requests in a reference repository.
- Create issues in a reference repository.
- Change reference repository configuration.
- Rename or delete a reference repository.
- Move files destructively from a reference repository.
- Modify shared development configurations.
- Install or update shared agent skills.
- Push changes to a remote repository without explicit authorization.

If you discover a defect or limitation in a reference project, document it in the new mx-transcription project. Do not attempt to fix it in the original project.

If integration requires changes to mx-knowledge, document those requirements for a future effort.

Extract code by copying and adapting it within the new project.

Record the commit SHA of each reference repository and preserve relevant code provenance and copyright notices.

Do not copy secrets, credentials, Git metadata, user data, model weights or generated artifacts.

The new application must not have runtime dependencies on the reference repositories.

## 5. Source extraction strategy

Conduct a systematic inspection of MxWhisper before writing substantial production code.

Classify significant components according to the following categories:

| Classification | Meaning |
|---|---|
| REUSE | Existing implementation can be reused with minimal changes |
| ADAPT | Existing implementation is valuable but requires modification |
| REPLACE | A more suitable implementation or architectural pattern is needed |
| REMOVE | Functionality no longer belongs to the transcription domain |
| DEFER | Potentially valuable functionality outside the initial baseline |

Create a concise source extraction inventory containing:

- Original repository path.
- Original responsibility.
- Classification.
- Proposed destination.
- Necessary changes.
- Relevant existing tests.
- Reason for the decision.

Store the inventory in:

`docs/source-extraction.md`

Preserve and adapt useful automated tests alongside the production code.

Favor extracting proven implementations over creating equivalent implementations from scratch.

Do not preserve legacy functionality solely because it exists.

## 6. Domain responsibilities

Mx-transcription is a specialized speech-to-text engine.

Its responsibilities include:

- Audio and video ingestion.
- Media validation.
- Audio extraction and normalization.
- Speech recognition.
- Multilingual transcription.
- Automatic language detection.
- Explicit language selection.
- Timestamped transcription segments.
- Word-level timestamps where supported.
- Transcription-specific metadata.
- Transcription job management.
- Progress reporting.
- Job cancellation and recovery.
- Transcript persistence.
- Transcript artifact generation.
- Engine discovery and configuration.
- Inference orchestration.

The engine must produce accurate, structured and reusable transcription artifacts.

Speaker diarization, translation and other advanced speech recognition capabilities may be supported by the architecture without requiring their immediate implementation.

### Responsibilities explicitly excluded

The following capabilities belong to mx-knowledge and must not be carried forward into mx-transcription:

- Semantic chunking.
- Topic analysis.
- Semantic summarization.
- Knowledge-oriented keyword extraction.
- Knowledge classification.
- Embedding generation.
- Vector indexing.
- Semantic search.
- Knowledge graph construction.
- Retrieval-augmented generation.
- Cross-document knowledge management.

Remove dependencies inherited from MxWhisper that exist exclusively to support these capabilities, including:

- pgvector.
- SentenceTransformers.
- Knowledge-processing LLM integrations.
- Semantic indexing infrastructure.

Do not replace these capabilities with internal calls to mx-knowledge.

Transcription must remain completely independent of knowledge management.

## 7. Target architecture

Use mx-tts-engine as the architectural reference while preserving appropriate implementations from MxWhisper.

The conceptual architecture is:

```mermaid
flowchart TD
    Clients["Applications / mx-knowledge / Future MCP"]
    API["FastAPI REST API + SSE"]
    DB[("PostgreSQL")]
    Storage[("Artifact Storage")]
    Temporal["Temporal OSS"]
    CPU["CPU Worker"]
    STT["Transcription Worker"]
    Provider["HTTP Provider Abstraction"]
    Engines["Independent STT Inference Services"]

    Clients --> API
    API --> DB
    API --> Storage
    API --> Temporal
    Temporal --> CPU
    Temporal --> STT
    CPU --> DB
    CPU --> Storage
    STT --> DB
    STT --> Storage
    STT --> Provider
    Provider --> Engines
```

### 7.1 API service

Responsible for:

- Request validation.
- Job submission.
- Job lifecycle operations.
- Authentication.
- Engine capability discovery.
- Engine configuration.
- Artifact retrieval.
- Progress streaming.
- Consistent error responses.
- Temporal workflow initiation.

Business logic must reside outside API route handlers.

The API service must not load machine learning models or perform expensive media processing.

### 7.2 CPU worker

Responsible for:

- Media validation.
- Audio extraction.
- Audio normalization.
- Workflow orchestration.
- Transcript formatting.
- Subtitle generation.
- Artifact assembly.
- Appropriate persistence operations.

### 7.3 Transcription worker

Responsible for:

- Communicating with independent inference services.
- Executing transcription activities.
- Validating inference responses.
- Reporting progress.
- Assembling transcription results.
- Handling provider failures and timeouts.
- Persisting recoverable intermediate results where appropriate.

The transcription worker must not load machine learning models directly.

### 7.4 Independent inference services

Following mx-tts-engine, transcription models must execute in independent HTTP inference services.

Each inference service owns:

- Model loading.
- GPU or CPU utilization.
- Model-specific configuration.
- Inference concurrency.
- Model execution.

Inference services must not require knowledge of:

- Temporal.
- PostgreSQL.
- Application job records.
- MCP.
- mx-knowledge.

The core application must remain free of direct machine learning model execution dependencies.

## 8. Model-independent transcription

Do not tie the architecture or public API to Whisper.

Establish a provider abstraction with a clearly defined transcription contract.

Inspect the existing Whisper implementation in MxWhisper and evaluate how it can be extracted into an independent inference service.

Potential initial implementations include:

- Existing OpenAI Whisper implementation.
- Faster Whisper.
- Whisper.cpp.
- OpenAI-compatible transcription services.

Do not implement every candidate.

Select one appropriate initial transcription provider based on:

- Existing reusable code.
- Operational simplicity.
- Transcription quality.
- Performance.
- CPU and GPU support.
- Dependency requirements.
- Compatibility with the proposed architecture.

Document the decision and its rationale.

Additional providers can be implemented later without changing the public API or canonical transcription model.

Each provider should declare its actual capabilities, including:

- Supported languages.
- Automatic language detection.
- Segment-level timestamps.
- Word-level timestamps.
- Speaker diarization, if supported.
- Translation, if supported.
- Supported media formats.
- Supported configuration parameters.
- Relevant request constraints.

Unsupported capabilities must produce explicit validation errors.

Do not fabricate or silently substitute unsupported capabilities.

Support the architectural concepts of engine availability, health checks, default engine selection and operator-controlled configuration.

Record the selected engine with each accepted transcription job.

Never silently switch an accepted job to another provider.

## 9. Canonical transcript representation

Establish a versioned, provider-independent canonical transcript format.

It must retain sufficient source fidelity for downstream consumers such as mx-knowledge.

Consider a representation similar to:

```json
{
  "schema_version": "1.0",
  "transcription_id": "transcription-id",
  "source": {
    "filename": "lecture.mp4",
    "content_type": "video/mp4",
    "sha256": "source-content-hash",
    "duration_seconds": 1800.0
  },
  "engine": {
    "provider": "provider-identifier",
    "model": "model-identifier",
    "model_version": "version-if-available"
  },
  "language": "es",
  "text": "Complete transcript",
  "segments": [
    {
      "id": "segment-0001",
      "start_seconds": 0.0,
      "end_seconds": 5.2,
      "text": "Transcribed speech",
      "speaker": null,
      "words": []
    }
  ]
}
```

This representation is illustrative, not a finalized contract.

Adapt existing MxWhisper transcription models wherever appropriate.

The canonical format must account for:

- Stable segment identifiers.
- Original recording timestamps.
- Optional word-level timestamps.
- Optional speaker labels.
- Language information.
- Model and provider provenance.
- Source content hashes.
- Processing metadata.
- Missing or unsupported capabilities.
- Large transcripts.
- Schema evolution.

Preserve the actual transcription rather than modifying its meaning through semantic processing.

Do not fabricate timestamps, speaker identities, confidence scores or metadata that an inference provider does not produce.

Distinguish speaker diarization from speaker identity recognition.

## 10. Transcript artifacts

Establish a consistent artifact generation model supporting:

- Canonical structured JSON.
- Plain text (TXT).
- SubRip subtitles (SRT).
- WebVTT subtitles (VTT).

Generate these formats from the canonical transcription representation.

Reuse existing MxWhisper formatting and subtitle generation code wherever appropriate.

Artifacts should have stable identifiers, content types, sizes and integrity metadata.

Provide a mechanism for retrieving large artifacts without unnecessarily loading them into memory or an LLM context.

The API should support retrieving specific transcript segments through pagination or time-range filtering.

## 11. API-first design

The REST API is the primary product interface.

Use `/api/v1/` for public application routes, following the conventions established in mx-tts-engine.

Establish a coherent resource-oriented API supporting the following baseline operations.

### Transcription jobs

- Submit audio or video.
- Retrieve job status.
- List jobs.
- Cancel running jobs.
- Retrieve transcription results.
- Retrieve transcription segments.
- Retrieve transcript artifacts.

Design for future retry and deletion operations without unnecessarily expanding the initial scope.

### Engines

- Discover available engines.
- Discover supported capabilities.
- Inspect engine health.
- Retrieve engine configuration.
- Manage enabled engines and default selection as appropriate.

### Progress

- Stream progress through SSE.
- Provide polling alternatives.
- Support reconnection and recovery after interrupted client sessions.

### Infrastructure

- Liveness.
- Readiness.
- Application version.
- OpenAPI discovery.

Generate and commit an OpenAPI specification representing the actual implemented API.

Do not publish a contract containing operations that have not been implemented.

Study mx-knowledge's current expectations of the MxWhisper API and document future adaptation requirements.

Do not modify mx-knowledge.

The new API must be independently consumable by traditional applications, automation systems, mx-knowledge and the future mx-transcription-mcp project.

## 12. Durable execution

Use Temporal OSS for long-running transcription workflows.

Extract useful workflows and activities from MxWhisper, adapting them to the architectural separation established in mx-tts-engine.

A conceptual workflow is:

1. Validate submitted media.
2. Persist the source artifact.
3. Extract audio when necessary.
4. Normalize audio as appropriate.
5. Execute transcription through the selected inference service.
6. Validate the transcription result.
7. Persist the canonical transcript.
8. Generate requested artifacts.
9. Finalize the job.

Apply appropriate patterns for:

- Deterministic workflows.
- Activity-based external I/O.
- Activity timeouts.
- Heartbeats.
- Bounded retries.
- Cancellation propagation.
- Idempotent persistence.
- Recovery after worker termination.
- Prevention of unnecessary duplicate inference work.

Do not transfer large audio files or full transcripts through Temporal workflow histories.

Pass resource identifiers and lightweight metadata between activities.

Preserve appropriate consistency between application state, Temporal execution and artifact storage.

Avoid unnecessarily complex workflow orchestration during the initial baseline.

## 13. Persistence and artifact storage

Retain PostgreSQL as the structured application state store.

Reuse appropriate SQLAlchemy and Alembic patterns from MxWhisper.

PostgreSQL should manage:

- Transcription job records.
- Job status.
- Source metadata.
- Engine configuration.
- Transcript metadata.
- Artifact references.
- Progress and failure information.
- Ownership information where applicable.

Do not require pgvector.

Establish a pluggable artifact storage boundary.

For the initial baseline, a filesystem implementation is sufficient if it supports the selected deployment architecture.

Design the abstraction so that S3-compatible storage can be introduced without changing application business logic.

SeaweedFS is the preferred self-hosted S3-compatible storage option for future distributed deployments.

Do not introduce SeaweedFS or other distributed storage infrastructure merely to establish the first working baseline.

Avoid hardcoding local filesystem assumptions into domain logic.

Document artifact retention, integrity and cleanup behavior.

## 14. Security

Inspect the existing authentication and authorization implementations in MxWhisper and mx-tts-engine.

Favor a simple, secure initial authentication model appropriate for a self-hosted API-first service.

A service API key model similar to mx-tts-engine may be sufficient for the initial trusted deployment.

If this model is selected, explicitly document that it does not provide per-user resource isolation.

Do not introduce full enterprise identity administration or complex RBAC during this phase.

Address fundamental security requirements:

- API authentication.
- Protection of administrative operations.
- Upload size limits.
- Media validation.
- Path traversal prevention.
- Safe subprocess execution.
- Secret management.
- Log sanitization.
- Artifact access controls.
- Inference service network isolation.

Do not expose unauthenticated inference services directly to untrusted networks.

Do not implement arbitrary external URL ingestion unless its security implications are addressed.

Never copy credentials or secrets from reference repositories.

## 15. Technology baseline

Use the following technology baseline unless actual source inspection reveals a compelling reason to adjust it.

| Component | Technology |
|---|---|
| Language | Python 3.11+ |
| Package management | uv |
| Configuration | Pydantic Settings |
| API | FastAPI |
| HTTP client | HTTPX |
| Workflow orchestration | Temporal OSS |
| Database | PostgreSQL |
| ORM | SQLAlchemy |
| Migrations | Alembic |
| Artifact storage | Pluggable storage abstraction |
| Initial storage | Filesystem |
| Future distributed storage | S3-compatible / SeaweedFS |
| Media processing | FFmpeg and FFprobe |
| Progress streaming | SSE |
| Deployment | Docker Compose |
| Testing | pytest |
| Linting and formatting | Ruff |
| Static typing | mypy |
| API contract | OpenAPI |

The core application and ordinary automated tests must run without a GPU or downloading model weights.

Do not introduce unnecessary frameworks or infrastructure dependencies.

## 16. Project organization

Use the organization of mx-tts-engine as the primary reference.

Consider a structure similar to:

```text
mx-transcription/
├── README.md
├── pyproject.toml
├── uv.lock
├── .gitignore
├── src/
│   └── mx_transcription/
│       ├── api/
│       ├── domain/
│       ├── services/
│       ├── persistence/
│       ├── storage/
│       ├── media/
│       ├── transcription/
│       │   └── providers/
│       ├── workflows/
│       ├── activities/
│       └── workers/
├── engines/
├── migrations/
├── deploy/
├── tests/
└── docs/
    ├── architecture.md
    ├── getting-started.md
    ├── source-extraction.md
    ├── decision-log.md
    ├── baseline-status.md
    └── openapi.json
```

This structure is illustrative.

Adapt it based on actual responsibilities and the existing reference implementations.

Avoid unnecessary abstractions, excessive nesting, empty packages and placeholder implementations.

Establish only the project-level configuration necessary for developing and validating the baseline.

Do not introduce the formal Skill Central planning and review infrastructure yet.

## 17. Initial development sequence

Follow this practical development sequence without invoking formal implementation skills.

### Step 1: Reference inspection

- Inspect the four reference repositories.
- Record their commit SHAs.
- Understand the actual MxWhisper implementation.
- Understand mx-tts-engine's architecture.
- Identify mx-knowledge integration expectations.
- Establish the source extraction inventory.

### Step 2: Project foundation

- Initialize the new project.
- Configure uv and project dependencies.
- Establish the initial package structure.
- Configure pytest, Ruff and mypy.
- Establish basic configuration management.
- Document the initial architecture.

### Step 3: Extract transcription functionality

- Copy and adapt useful MxWhisper code.
- Preserve relevant tests.
- Extract transcription models.
- Extract media processing functionality.
- Extract transcript formatting and subtitle generation.
- Eliminate knowledge management dependencies.

### Step 4: Establish inference isolation

- Define the provider abstraction.
- Implement one initial transcription inference service.
- Establish the HTTP inference contract.
- Implement capability discovery.
- Implement health checks.
- Validate dependency isolation.

### Step 5: Establish persistence and execution

- Implement PostgreSQL persistence.
- Establish database migrations.
- Implement the initial artifact storage adapter.
- Adapt existing Temporal workflows and activities.
- Establish CPU and transcription worker responsibilities.
- Implement job lifecycle management.

### Step 6: Establish the API

- Implement the initial versioned REST endpoints.
- Implement baseline authentication.
- Implement job submission and retrieval.
- Implement transcript and artifact retrieval.
- Implement engine discovery.
- Establish SSE progress reporting.
- Generate the OpenAPI specification.

### Step 7: Establish deployment

- Create Docker Compose configurations.
- Establish independent core and inference services.
- Document configuration and startup procedures.
- Validate CPU-only core operation.
- Document real inference requirements.

### Step 8: Validate the functional baseline

- Run automated tests.
- Validate complete transcription workflows.
- Validate transcript artifact generation.
- Validate the API through an independent HTTP client.
- Validate representative failure handling.
- Verify that knowledge management dependencies have been eliminated.
- Verify that no reference repositories were modified.
- Document remaining gaps and limitations.

These steps are a practical working sequence, not a formal implementation plan.

Adjust their order where technically appropriate.

Do not stop at producing documentation or scaffolding. The objective is a functioning application baseline.

## 18. Testing requirements

Reuse and adapt valuable existing MxWhisper tests.

Establish meaningful baseline coverage for:

- Transcription domain models.
- Extracted functionality.
- Provider contracts.
- Media processing.
- Canonical transcript validation.
- Subtitle formatting.
- Artifact storage.
- PostgreSQL persistence.
- Temporal workflows and activities.
- REST API endpoints.
- Job lifecycle management.
- Error handling.
- SSE progress reporting.
- Authentication.
- Dependency isolation.

Use fake inference services where appropriate so the ordinary automated test suite does not require a GPU.

Distinguish simulated inference tests from actual model execution tests.

Where hardware and model availability permit, execute a real transcription smoke test.

If real inference cannot be tested in the current environment, explicitly document that limitation.

Do not claim that unexecuted tests passed.

Do not mark functionality complete based solely on successful compilation.

## 19. Explicit non-goals

Do not implement the following during this initial phase:

- mx-transcription-mcp.
- MCP protocol functionality.
- Web UI.
- Mobile applications.
- Knowledge management.
- Semantic search.
- Vector databases.
- Embedding infrastructure.
- Agent orchestration.
- PraxisMesh integration.
- Enterprise identity administration.
- Kubernetes deployment automation.
- Multiple inference providers without demonstrated need.
- Formal implementation planning infrastructure.
- Formal independent design or implementation review processes.
- Changes to any existing reference project.
- Legacy knowledge data migration.

The objective is a solid, focused application baseline.

Advanced capabilities and architectural refinements can be addressed through formal implementation planning later.

## 20. Development practices

Even though formal implementation skills are excluded from this phase, maintain sound engineering practices.

- Keep changes focused and understandable.
- Reuse existing code where appropriate.
- Preserve source provenance.
- Avoid unnecessary complexity.
- Document significant architectural decisions.
- Verify library behavior before relying on it.
- Maintain appropriate type annotations.
- Test actual functionality.
- Keep credentials and generated data out of source control.
- Never add AI attribution or co-author trailers.
- Do not modify external projects.
- Do not publish or push the new project without explicit authorization.

Local Git initialization and local commits are acceptable.

Do not create remote repositories, branches, issues or pull requests.

If a significant architectural decision cannot be resolved through source inspection or reasonable engineering judgment, document the uncertainty and seek clarification where necessary.

## 21. Baseline acceptance criteria

The initial baseline should establish that:

1. The project operates independently of MxWhisper.
2. Valuable MxWhisper code and tests have been selectively extracted.
3. The extracted code has documented provenance.
4. Knowledge management responsibilities have been removed.
5. The core application does not directly execute machine learning models.
6. An independent HTTP transcription inference service is available.
7. Audio and video can be submitted through a REST API.
8. Transcription jobs execute through Temporal.
9. Structured timestamped transcripts can be persisted and retrieved.
10. TXT, JSON, SRT and WebVTT artifacts can be generated.
11. Engine capabilities can be discovered.
12. Job status and progress can be monitored.
13. The implemented API has a committed OpenAPI specification.
14. The application can be started through Docker Compose.
15. Ordinary automated tests run without GPU requirements.
16. The core architecture supports future independent inference providers.
17. The API is suitable for future consumption by mx-knowledge and mx-transcription-mcp.
18. No reference project has been modified.
19. No formal implementation or review skills have been invoked.

If environmental limitations prevent a particular acceptance criterion from being fully verified, document the limitation and distinguish implemented functionality from verified functionality.

## 22. Final baseline report

At the conclusion of this initial effort, create:

`docs/baseline-status.md`

Include:

- Summary of the resulting application.
- Architectural overview.
- Reference repository commit SHAs.
- Code extracted from MxWhisper.
- Code adapted from architectural references.
- Newly implemented components.
- Removed legacy responsibilities.
- Implemented API capabilities.
- Selected inference provider.
- Executed tests and their actual results.
- Deployment verification.
- Known limitations.
- Technical debt.
- Remaining security concerns.
- Future integration requirements for mx-knowledge.
- Future requirements for mx-transcription-mcp.
- Recommended areas for subsequent formal implementation planning.
- Confirmation that all reference projects remained unchanged.

This report will become an important input for the formal implementation and architectural review process that will follow.

## 23. Start instructions

Begin by inspecting the development environment and locating the reference repositories.

Do not invoke implementation planning or review skills.

Do not modify any reference project.

Understand the existing source code before writing replacement implementations.

Proceed with the controlled extraction and modernization of MxWhisper into the new mx-transcription project.

Build and validate a meaningful functional baseline.

The objective is not to reproduce MxWhisper, nor to create a generic transcription application from scratch.

The objective is to preserve our previous engineering investment while establishing a more focused, extensible and independently deployable transcription engine consistent with the MX ecosystem.

**Mx-transcription converts speech into structured information. Mx-knowledge converts information into organized, searchable knowledge. Future MCP servers expose these capabilities to agents without owning their implementations.**

Begin.