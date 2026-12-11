# AGENTS.md

## Project

A single-file FastAPI service that exposes an OpenAI-compatible text-to-speech API backed by
[KittenTTS](https://github.com/KittenML/KittenTTS) 2. It is meant to be a drop-in replacement for
OpenAI's `/v1/audio/speech` so existing OpenAI SDK clients keep working.

Everything lives in `main.py` (~230 lines). There is no package layout, no tests, no linter config.

## Commands

```bash
pip install -r requirements.txt          # install deps (incl. a spacy model wheel from a GitHub release URL)
uvicorn main:app --reload                # run locally on :8000
docker build -t kittentts-api .          # build image
docker run -p 8000:8000 kittentts-api    # run image
```

For a throwaway environment, `uv venv .venv && uv pip install -r requirements.txt` works; note that
Windows venv interpreters must be invoked as `Scripts/python.exe` (the extension is required).

There is no test suite, no lint step, and no type-checking configuration. Do not invent one unless asked.

## Environment / external requirements

- **ffmpeg must be on `PATH`.** `pydub` shells out to it for MP3/OGG export and for `speed`
  adjustment; the module sets `AudioSegment.converter = which("ffmpeg")` at import time. Missing
  ffmpeg fails per request (500), not at startup.
- **The spacy `en_core_web_sm` model must be installed** (`requirements.txt` pulls the 3.8.0 wheel;
  it must match spacy 3.8.x, which `kittenml` pins). It is the English grapheme-to-phoneme frontend
  of the ONNX models. Without it, `KittenTTS` tries `python -m spacy download` itself, and if that
  installs into a different environment every English request fails with
  `OSError: [E050] Can't find model 'en_core_web_sm'`. Non-English requests still work, which makes
  the failure look random.
- `KITTEN_TTS_MODEL` selects the model (default `KittenML/kitten-tts-2-pico`). The model is
  **downloaded and loaded at import time** (module-level `m = KittenTTS(model_name)`), so cold start
  downloads weights and a bad repo name crashes the process, not an endpoint. Weights land in the
  Hugging Face cache (`$HF_HOME`, default `~/.cache/huggingface`).

## Architecture / data flow

```
POST /v1/audio/speech  ->  validate -> map voice
    stream_format=audio -> m.generate(text[, speed]) -> convert_audio() -> Response bytes
    stream_format=sse   -> audio_chunks() -> base64 PCM in speech.audio.delta events
```

- `TTSRequest` (pydantic model) is the request schema: `model`, `input`, `voice`, `response_format`,
  `speed`, `stream_format`.
- `convert_audio()` always writes WAV in memory via `soundfile` first; MP3/OGG are re-exported with
  `pydub`, PCM is written as headerless 16-bit LE via `soundfile`'s `format='RAW'`. A plain WAV/PCM
  at speed 1.0 returns the buffer untouched. Adding a format means touching the `convert_audio`
  branch chain and the `supported_formats` whitelist in the endpoint.
- `stream_format` accepts `audio` (default) and `sse`; `sse` is only valid with
  `response_format: "pcm"` (400 otherwise), matching OpenAI.
- `sse` responses are `StreamingResponse`s of `speech.audio.delta` events (`{"type", "audio"}` with
  base64 raw PCM) plus a final `speech.audio.done` event carrying **estimated** token usage; the
  model exposes no token counts. Generation errors after the headers are sent cannot become an
  HTTP status, so they are emitted as an `error` event.
- `m.generate` / `m.generate_stream` are blocking, so `generate` goes through `run_in_threadpool` and
  the SSE generator is a sync iterator that Starlette iterates in a threadpool. The engine is still
  effectively serialised per model instance.
- Endpoints: `POST /v1/audio/speech`, `GET /v1/models`, `GET /v1/voices`, `GET /health`.

## Streaming specifics

- `audio_chunks()` is the single source of chunks: model-native `generate_stream(..., speed=...)`
  when the model takes `speed`, plain `generate_stream` at speed 1.0, and for models without native
  speed at speed != 1.0 a full `generate()` + one ffmpeg atempo pass, streamed as one delta. Keep
  those three paths working when touching speed or streaming.
- Streaming is **chunk-level**: the frontend splits at sentence ends, so short input yields a single
  delta and no latency win; chunks are yielded untrimmed (no edge fades or join trimming like
  `generate()`), so streamed joins are rougher than buffered output.
- `Content-Disposition`/filename headers are only set on buffered responses.

## `kittenml` model families — two different APIs behind one constructor

`KittenTTS(repo)` reads the repository's `config.json` and returns one of two classes, which matters
for any change to voice or speed handling:

| Model repos | Class | `generate()` |
| --- | --- | --- |
| `kitten-tts-2-pico/nano/mini` | `KittenTTS2Tiny` (ONNX) | `generate(text, voice=None, language=None, speed=1.0)` |
| `kitten-tts-2` | `KittenTTS2` (PyTorch) | no `speed` argument |

`main.py` checks `inspect.signature(m.generate)` once at startup into `MODEL_APPLIES_SPEED`. When the
model has no `speed`, the endpoint time-stretches afterwards with ffmpeg (`apply_speed`) instead. If
you touch speed handling, keep both paths working.

`available_voices` also differs: a `{language: [names]}` dict for `KittenTTS2Tiny`, a flat list for
`KittenTTS2`. `available_voices()` flattens and de-duplicates both into `MODEL_VOICES`.

The ONNX models ship one model per language; a voice name picks the language (`"Paul"` means German),
and `resolve_voice` raises `ValueError` if a name exists in several languages, which surfaces as a 400.

## Voices — the main gotcha

`VOICE_MAPPING` maps the 11 OpenAI voice names onto voices that the loaded model actually has, and is
built at startup: a preferred Kitten 0.8 speaker (`alloy` -> `Jasper`, ...) when the model has it,
otherwise the model's **default-language** voices in order (pico has no 0.8 speakers, so `alloy` ->
`Eleanor`, all English). Falling back through `MODEL_VOICES` instead of `default_language_voices()`
would silently hand `echo` a German voice. That is why the same OpenAI name can select different
speakers per model: never hardcode the resolved value.

Unknown voices do **not** 400 — `resolve_voice` silently falls back to `DEFAULT_VOICE` (the model's
first default-language voice unless it has `Jasper`). `GET /v1/voices` lists OpenAI aliases plus
every model voice with its `language` (from `VOICE_LANGUAGES`, built from `m.voices()` when the model
has per-language voice sets), so adding a Kitten voice needs no code change; adding an OpenAI alias
only needs an entry in `OPENAI_VOICES`/`PREFERRED_VOICE`. README documents the resulting table for the
default model — update it when the default model or the alias list changes.

## Error contract

- Empty `input`, unsupported `response_format`, unsupported `stream_format`, `sse` without
  `response_format: "pcm"`, or `speed` outside 0.25-4.0 -> 400 with a `detail` string.
- `ValueError` from the model or conversion -> 400; any other exception -> 500 prefixed
  `"TTS generation failed: "`.
- `list_models` returns the loaded repository id (`KITTEN_TTS_MODEL`) followed by hardcoded
  `tts-1` / `tts-1-hd` entries purely for client compatibility; the `model` field on requests is
  accepted but otherwise ignored.

## Encoding gotchas

- OGG uses `-q:a 4`, not `-b:a 128k`: libvorbis fails with `encoder setup failed` on an explicit
  bitrate for 24 kHz mono audio (ffmpeg 9).
- Output is 24 kHz mono (`m.sample_rate`); do not assume 44.1 kHz.

## Style

- Python 3.12, FastAPI + pydantic v2, single module. Handlers are `async def` but hand model calls to
  `run_in_threadpool`.
- Update `README.md` when adding endpoints, models or config knobs: it is the user-facing reference.

## CI / releases

`.github/workflows/docker.yml` builds a multi-arch (`linux/amd64,linux/arm64`) image and pushes to
`ghcr.io/ktos/kittentts-api`. Two mutually exclusive jobs:

- `build` (`pull_request` only): builds `linux/amd64` with `push: false, load: true` and logs the
  image size. No registry login, no `packages: write` permission — PRs cannot publish.
- `push` (`push` to `master` only): logs in, builds `linux/amd64,linux/arm64` multi-arch and pushes,
  tagging `latest` on the default branch.

Both jobs are gated by `if: github.event_name == ...`, so keep that gate if you add jobs.

**Gotcha:** the workflow only triggers on pushes/PRs to `master` (the repository's default branch; the
workflow spells `master`, not `main`) and only when `Dockerfile`, `main.py`, `requirements.txt`, or the
workflow file change. Changes on other branches will not build the image. Any new source file must be
added to the `paths:` filters and to the `Dockerfile`'s `COPY` list, or it will be missing at runtime.
