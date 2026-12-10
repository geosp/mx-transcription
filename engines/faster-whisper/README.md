# mx-stt-faster-whisper

An independent speech-to-text service for mx-transcription. It serves one [faster-whisper](https://github.com/SYSTRAN/faster-whisper) model behind the `http-stt-v1` contract ([../../docs/engine-contract.md](../../docs/engine-contract.md)). It knows nothing about Temporal, PostgreSQL, job records, MCP or mx-knowledge.

```bash
uv sync
ENGINE_MODEL=base ENGINE_API_KEY=secret uv run python -m mx_stt_faster_whisper.server --port 8191
curl -s localhost:8191/health
curl -s -H "Authorization: Bearer secret" -F file=@talk.mp3 -F "timestamp_granularities[]=word" \
  localhost:8191/v1/audio/transcriptions
```

| Variable | Default | Meaning |
| --- | --- | --- |
| `ENGINE_MODEL` | `small` | `tiny`, `base`, `small`, `medium`, `large-v3`, `*.en`, a Hugging Face id or a local directory |
| `ENGINE_DEVICE` | `auto` | `cpu`, `cuda` or `auto` |
| `ENGINE_COMPUTE_TYPE` | `default` | `int8` on CPU, `float16` on CUDA, etc. |
| `ENGINE_CPU_THREADS` | `0` (all) | CTranslate2 threads |
| `ENGINE_MODEL_DIR` | Hugging Face cache | Where models are stored |
| `ENGINE_API_KEY` | none | Required Bearer key for `/v1/*`; warns when unset |
| `ENGINE_MAX_UPLOAD_BYTES` | 2 GiB | Upload limit |
| `HF_HUB_OFFLINE` | unset | `1` loads only an already downloaded model |

`--fetch-only` downloads `ENGINE_MODEL` and exits. The Compose stack runs it once (`engine-fetch`) so the serving container can stay offline on an internal network.

The model loads in the background at startup; `/health` answers 503 until it is ready. Inference runs one request at a time in a worker thread, so `/health` stays responsive. With `stream=true`, progress events are sent as segments decode, and decoding stops at the next segment if the client disconnects.

Tests use a stub backend and download nothing (`uv run pytest`). `SPEECH_SAMPLE=<file> uv run pytest -m real_model` downloads `tiny` and transcribes the file.

`av` is pinned below 19 because faster-whisper 1.2.1 uses an `av.open` argument that PyAV 19 removed.
