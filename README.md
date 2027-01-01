# KittenTTS API

OpenAI-compatible TTS API built with FastAPI and the great (and fast and tiny) [KittenTTS](https://github.com/KittenML/KittenTTS).

Runs KittenTTS 2 on the CPU. The default model is `kitten-tts-2-pico` (7M parameters per language, 8 languages,
no GPU needed); any other KittenTTS repository can be selected with an environment variable. The model is
automatically downloaded and loaded on startup.

## Features

* OpenAI-compatible `/v1/audio/speech` endpoint
* Multiple output formats: WAV, MP3, OGG, raw PCM
* Streaming audio as OpenAI `speech.audio.delta` / `speech.audio.done` server-sent events
* `speed` from 0.25 to 4.0
* OpenAI voice names (`alloy`, `echo`, ...) mapped onto the loaded model's voices
* Multilingual voices (pico/nano: 8 languages, mini: 16, `kitten-tts-2`: 20+)

## Quick Start

### Using Docker

```bash
# Pull the image
docker pull ghcr.io/ktos/kittentts-api:latest

# Run the container
docker run -d -p 8000:8000 ghcr.io/ktos/kittentts-api:latest
```

## API Usage

### cURL

```bash
curl -X POST http://localhost:8000/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{
    "model": "tts-1",
    "input": "Hello world!",
    "voice": "alloy",
    "response_format": "mp3"
  }' \
  -o output.mp3
```

### OpenAI Python Client

```python
from openai import OpenAI

client = OpenAI(
    api_key="dummy",
    base_url="http://localhost:8000/v1"
)

response = client.audio.speech.create(
    model="tts-1",
    input="Hello world!",
    voice="alloy",
    response_format="mp3"
)

with open("output.mp3", "wb") as f:
    f.write(response.content)
```

### Streaming

Set `stream_format` to `sse` (and `response_format` to `pcm`) to receive the audio as OpenAI-style
server-sent events: `speech.audio.delta` events carry base64 24 kHz 16-bit mono PCM, followed by a
`speech.audio.done` event with usage. Audio is sent sentence by sentence as the model produces it, so
only long inputs benefit; short ones arrive as a single delta.

```bash
curl -N -X POST http://localhost:8000/v1/audio/speech \
  -H "Content-Type: application/json" \
  -d '{"input":"Long text goes here.","voice":"alloy","response_format":"pcm","stream_format":"sse"}'
```

```python
import base64
from openai import OpenAI

client = OpenAI(api_key="dummy", base_url="http://localhost:8000/v1")

audio = b""
with client.audio.speech.with_streaming_response.create(
    model="tts-1", input="Long text goes here.", voice="alloy",
    response_format="pcm", stream_format="sse",
) as response:
    for event in response:
        if event.type == "speech.audio.delta":
            audio += base64.b64decode(event.audio)
```

`speech.audio.done` carries estimated token counts, since the model does not report them.

## API Endpoints

| Endpoint              | Description                                        |
| --------------------- | -------------------------------------------------- |
| POST /v1/audio/speech | Generate speech audio (formats: `wav`, `mp3`, `ogg`, `pcm`) |
| GET /v1/models        | List the loaded model plus `tts-1`/`tts-1-hd` for compatibility |
| GET /v1/voices        | List the voices of the loaded model, with language |
| GET /health           | Health check                                       |

## Configuration

You can specify the KittenTTS model to use by setting the `KITTEN_TTS_MODEL` environment variable. Available
models:

* `KittenML/kitten-tts-2-pico` (default, 7M parameters per language, 8 languages)
* `KittenML/kitten-tts-2-nano` (17M, 8 languages)
* `KittenML/kitten-tts-2-mini` (82M, 16 languages)
* `KittenML/kitten-tts-2` (1.7B, 20+ languages, voice cloning, needs ~6 GB of RAM)

The nano, pico and mini models run through ONNX Runtime on the CPU, so they need neither a GPU nor much memory.
`KittenML/kitten-tts-2` runs on PyTorch and is much larger and slower on a CPU.

Example:

```bash
docker run -e KITTEN_TTS_MODEL=KittenML/kitten-tts-2-mini -p 8000:8000 kittentts-api
```

Logs go to stderr. `LOG_LEVEL` (default `INFO`) sets the verbosity; `DEBUG` also logs generation timings. A failed
speech request logs its full traceback at `ERROR` (`speech request failed`) before the 500 is returned, so check the
container logs for that entry to find the underlying cause.

### Voices

`voice` accepts an OpenAI voice name (`alloy`, `ash`, `ballad`, `coral`, `echo`, `fable`, `nova`, `onyx`, `sage`,
`shimmer`, `verse`) or any voice the loaded model provides, case-insensitively (see `GET /v1/voices`). OpenAI names
are mapped onto the model's voices at startup; unknown names fall back to the default voice.

For the multilingual nano/pico models a voice name also picks the language, e.g. `"voice": "Paul"` speaks German
and `"voice": "Sofia"` Spanish.

### How OpenAI voice names map to KittenTTS voices

The mapping is computed at startup from the voices the loaded model actually has, so it changes with
`KITTEN_TTS_MODEL`:

1. If the model ships the KittenTTS 0.8 speaker that voice prefers (`alloy` -> Jasper, `ash`/`echo`/`onyx` -> Bruno,
   `ballad` -> Hugo, `coral` -> Bella, `fable` -> Luna, `nova` -> Rosie, `sage`/`shimmer` -> Kiki, `verse` -> Leo),
   that speaker is used. This is what happens with `kitten-tts-mini`/`kitten-tts-2`.
2. Otherwise the OpenAI names are spread in order over the voices of the model's **default language**, so an OpenAI
   name never silently switches to another language. Pico and nano have no 0.8 speakers at all, so they land on
   their English voices.

With the default `kitten-tts-2-pico` model:

| OpenAI voice | KittenTTS voice | Language |
| ------------ | --------------- | -------- |
| `alloy`      | Eleanor         | en       |
| `ash`        | Edith           | en       |
| `ballad`     | Otis            | en       |
| `coral`      | Frank           | en       |
| `echo`       | Eleanor         | en       |
| `fable`      | Edith           | en       |
| `nova`       | Otis            | en       |
| `onyx`       | Frank           | en       |
| `sage`       | Eleanor         | en       |
| `shimmer`    | Edith           | en       |
| `verse`      | Otis            | en       |

Any other voice of the model can be requested directly by name and speaks its own language. Pico (and nano)
provide one voice set per language:

| Language | Voices                                       |
| -------- | -------------------------------------------- |
| `en`     | Eleanor, Edith, Otis, Frank                  |
| `de`     | Anna, Mia, Lukas, Paul                       |
| `es`     | Sofia, Elena, Pablo, Mateo                   |
| `it`     | Francesca, Alessandro, Giorgio, Davide       |
| `pt`     | Juliana, Larissa, Gustavo, Caio              |
| `ru`     | Olga, Tatiana, Sergei, Alexei                |
| `hi`     | Priya, Arjun                                 |
| `fr`     | Amelie, Lea, Theo, Baptiste                  |

`GET /v1/voices` lists every voice with the language it speaks, e.g.
`{"id": "echo", "name": "Echo", "object": "voice", "language": "en"}` and `{"id": "Paul", "name": "Paul", "object": "voice", "language": "de"}`.

## Development

### Local Setup

```bash
# Install dependencies
pip install -r requirements.txt

# Install ffmpeg (required for MP3/OGG and for `speed`)
# Ubuntu/Debian:
sudo apt install ffmpeg
# macOS:
brew install ffmpeg
# Windows:
winget install ffmpeg

# Run the server
uvicorn main:app --reload
```

### Build Docker Image

```bash
docker build -t kittentts-api .
```

## License

AGPLv3

The KittenTTS 2 model weights are licensed separately by KittenML.
