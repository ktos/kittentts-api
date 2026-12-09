# AGENTS.md

## Project

A single-file FastAPI service that exposes an OpenAI-compatible text-to-speech API backed by
[KittenTTS](https://github.com/KittenML/KittenTTS). It is meant to be a drop-in replacement for
OpenAI's `/v1/audio/speech` so existing OpenAI SDK clients keep working.

Everything lives in `main.py` (~170 lines). There is no package layout, no tests, no linter config.

## Commands

```bash
pip install -r requirements.txt          # install deps (KittenTTS wheel is pulled from a GitHub release URL)
uvicorn main:app --reload                # run locally on :8000
docker build -t kittentts-api .          # build image
docker run -p 8000:8000 kittentts-api    # run image
```

There is no test suite, no lint step, and no type-checking configuration. Do not invent one unless asked.

## Environment / external requirements

- **ffmpeg must be on `PATH`.** `pydub` shells out to it for MP3/OGG export; the module sets
  `AudioSegment.converter = which("ffmpeg")` at import time. If ffmpeg is missing, MP3/OGG requests
  fail at request time (500), not at startup.
- `KITTEN_TTS_MODEL` selects the model (default `KittenML/kitten-tts-mini-0.8`). The model is
  **downloaded and loaded at import time** (module-level `m = KittenTTS(model_name)`), so a cold
  start is slow and a bad model name fails the process, not an endpoint.

## Architecture / data flow

```
POST /v1/audio/speech  ->  validate -> map voice -> m.generate(text, voice, speed)
                       ->  convert_audio() -> Response bytes with Content-Disposition
```

- `TTSRequest` (pydantic model) is the request schema: `model`, `input`, `voice`, `response_format`,
  `speed`, `stream_format`.
- `convert_audio()` always encodes to WAV in memory first via `soundfile`, then re-exports with
  `pydub` for `mp3`/`ogg`. Adding a format means touching both the `convert_audio` branch chain and
  the `supported_formats` whitelist in the endpoint.
- Responses are returned as a fully buffered `Response` with an `attachment` `Content-Disposition`.
  There is **no real streaming**; `stream_format` must be `"audio"` and anything else is a 400.
  Do not implement SSE streaming without understanding this is a blocking, non-streaming design.
- Endpoints: `POST /v1/audio/speech`, `GET /v1/models`, `GET /v1/voices`, `GET /health`.

## Voices — the main gotcha

`VOICE_MAPPING` doubles as two things:

1. a translation table from OpenAI voice names (`alloy`, `echo`, `fable`, `onyx`, `shimmer`) to
   Kitten voices, and
2. the canonical list of allowed voices (the `KittenTTS` names map to themselves).

Unknown voices do **not** 400 — they silently fall back to `DEFAULT_VOICE` (`"Jasper"`) via
`VOICE_MAPPING.get(...)`. `GET /v1/voices` lists the *keys* of that dict, so adding a Kitten voice
only requires one entry in the mapping. Kitten voice names are capitalized (`Jasper`, `Luna`, ...);
OpenAI-style names are lowercase. Keep that casing convention.

## Error contract

- Empty `input`, unsupported `response_format`, or non-`audio` `stream_format` -> 400 with a
  `detail` string.
- `ValueError` from conversion -> 400; any other exception during generation -> 500 prefixed
  `"TTS generation failed: "`.
- `list_models` returns hardcoded `tts-1` / `tts-1-hd` entries purely for client compatibility; the
  `model` field on requests is accepted but otherwise ignored.

## Style

- Python 3.12, FastAPI + pydantic v2, single module. Handlers are `async def` but call the model
  synchronously (blocking the event loop) — that is the current design, not an oversight to "fix"
  without discussion.
- Update `README.md` when adding endpoints or config knobs: it is the user-facing reference and it
  is already slightly behind (`/v1/voices`, `/health`, and `stream_format` are implemented but only
  partially documented).

## CI / releases

`.github/workflows/docker.yml` builds a multi-arch (`linux/amd64,linux/arm64`) image and pushes to
`ghcr.io/ktos/kittentts-api`, tagging `latest` on the default branch.

**Gotcha:** the workflow only triggers on pushes/PRs to `master` and only when `Dockerfile`,
`main.py`, `requirements.txt`, or the workflow file change. The local branch has been
`kitten-tts-2-cpp`; changes on other branches will not build the image. Any new source file must be
added to the `paths:` filters and to the `Dockerfile`'s `COPY` list, or it will be missing at runtime.
