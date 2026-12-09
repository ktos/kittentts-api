# KittenTTS API

OpenAI-compatible TTS API built with FastAPI and the great (and fast and tiny) [KittenTTS](https://github.com/KittenML/KittenTTS).

Runs KittenTTS 2 on the CPU. The default model is `kitten-tts-2-pico` (7M parameters per language, 8 languages,
no GPU needed); any other KittenTTS repository can be selected with an environment variable. The model is
automatically downloaded and loaded on startup.

## Features

* OpenAI-compatible `/v1/audio/speech` endpoint
* Multiple output formats: WAV, MP3, OGG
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

## API Endpoints

| Endpoint              | Description                                        |
| --------------------- | -------------------------------------------------- |
| POST /v1/audio/speech | Generate speech audio                              |
| GET /v1/models        | List the loaded model plus `tts-1`/`tts-1-hd` for compatibility |
| GET /v1/voices        | List the voices of the loaded model                |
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

### Voices

`voice` accepts an OpenAI voice name (`alloy`, `ash`, `ballad`, `coral`, `echo`, `fable`, `nova`, `onyx`, `sage`,
`shimmer`, `verse`) or any voice the loaded model provides, case-insensitively (see `GET /v1/voices`). OpenAI names
are mapped onto the model's voices at startup; unknown names fall back to the default voice.

For the multilingual nano/pico models a voice name also picks the language, e.g. `"voice": "Paul"` speaks German
and `"voice": "Sofia"` Spanish.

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
