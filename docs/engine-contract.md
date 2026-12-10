# Engine contract `http-stt-v1`

Every inference service mx-transcription calls speaks this HTTP contract. It is written for anyone adding an engine or a provider. The core's client is `transcription/providers/http.py`; the reference implementation is `engines/faster-whisper`.

An engine owns its model, device, model settings and concurrency. It knows nothing about Temporal, PostgreSQL, jobs, MCP or mx-knowledge: one request turns one audio file into one transcription.

## Authentication and exposure

When the engine is configured with an API key (`ENGINE_API_KEY`), `/v1/*` requires `Authorization: Bearer <key>`. The core sends `STT_<ENGINE>_API_KEY`. `/health` stays open for container health checks and reveals only the model name. Do not expose an engine to untrusted networks; the Compose stack keeps it on an internal network with no published port.

## `GET /health`

`200` once the model is loaded and ready:

```json
{"status": "ok", "engine": "faster-whisper", "model": "base",
 "model_version": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66", "device": "cpu",
 "compute_type": "int8", "busy": false}
```

`503` while loading (`"status": "loading"`) or after a load failure (`"status": "error", "detail": "..."`). The core treats anything but 200 as unavailable and refuses new submissions with `503 engine_unavailable`.

## `GET /v1/capabilities`

The capabilities of the model actually served (not of the provider in general):

```json
{
  "engine": "faster-whisper",
  "model": "base",
  "model_version": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
  "capabilities": {
    "languages": ["af", "am", "ar", "...", "zh"],
    "language_detection": true,
    "segment_timestamps": true,
    "word_timestamps": true,
    "speaker_diarization": false,
    "translation": false,
    "tasks": ["transcribe"],
    "input_formats": ["flac", "wav", "mp3", "ogg"],
    "options": {
      "beam_size": {"type": "integer", "minimum": 1, "maximum": 10, "description": "..."},
      "temperature": {"type": "number", "minimum": 0.0, "maximum": 1.0, "description": "..."},
      "vad_filter": {"type": "boolean", "description": "..."},
      "initial_prompt": {"type": "string", "max_length": 1000, "description": "..."}
    },
    "progress_events": true,
    "max_audio_seconds": null
  }
}
```

The core validates every submission against this answer: an unsupported language, option, option value or feature is refused with 422 before any work is accepted.

## `POST /v1/audio/transcriptions`

Multipart form. The field names follow OpenAI's transcription API, so an OpenAI-compatible service can be adapted with little work:

| Field | Meaning |
| --- | --- |
| `file` | The audio. The core always sends 16 kHz mono 16-bit FLAC |
| `language` | ISO 639-1 code; omit to detect |
| `timestamp_granularities[]` | Repeated: `segment` (always), `word` (word timestamps) |
| `response_format` | `verbose_json` (the core uses this), `json` (`{"text"}`), `text` |
| `prompt` | Initial prompt (the `initial_prompt` option) |
| `temperature`, `beam_size`, `vad_filter` | Options, as listed in capabilities |
| `stream` | `true` for an event stream with progress |
| `model` | Accepted and ignored (one model per service) |

Unknown fields, unsupported languages and out-of-range values are `422`. An upload over the engine's limit is `413`. Audio that cannot be decoded is `422`. Other failures are `500`, which the core treats as an outage and retries.

### `verbose_json` answer

```json
{
  "task": "transcribe",
  "language": "en",
  "language_probability": 0.998,
  "duration": 30.02,
  "text": "Today we're asking the question ...",
  "segments": [
    {"id": 0, "start": 0.0, "end": 4.64, "text": " Today we're asking the question ...",
     "avg_logprob": -0.21, "compression_ratio": 1.4, "no_speech_prob": 0.01, "temperature": 0.0,
     "words": [{"word": " Today", "start": 0.0, "end": 0.42, "probability": 0.93}]}
  ],
  "words": [{"word": " Today", "start": 0.0, "end": 0.42, "probability": 0.93}],
  "model": "base",
  "model_version": "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66",
  "inference_seconds": 1.91
}
```

- `language` is an ISO code. OpenAI's own API returns a language name; an adapter for it must map names to codes.
- Segment `text` keeps the engine's own leading space; the core uses it to join segments faithfully.
- `words` appear only when `word` granularity was requested: nested in each segment (an mx-transcription extension), and as OpenAI's top-level list. The core prefers the nested lists and otherwise assigns top-level words to segments by their midpoint.
- `avg_logprob`, `compression_ratio`, `no_speech_prob`, `temperature` and `speaker` are optional. The core copies those present into `engine_metadata`/`speaker` and never invents absent ones.

### Event stream (`stream=true`)

`text/event-stream`, with a `: keepalive` comment at least every 15 s:

```text
event: progress
data: {"processed_seconds": 0.0, "duration_seconds": 503.96}

event: progress
data: {"processed_seconds": 55.9, "duration_seconds": 503.96}

event: result
data: { ...verbose_json... }
```

A failure after the stream starts is `event: error` with `{"status": 422|500, "detail": "..."}`. The stream ends after `result` or `error`. If the client disconnects, the engine stops decoding at the next segment.

## Concurrency

The reference engine runs one inference at a time behind a lock, in a worker thread, so `/health` keeps answering while a long file decodes (`busy: true`). Requests beyond the first wait their turn. The transcription worker's `STT_MAX_CONCURRENT` (default 2) bounds how many it sends at once.
