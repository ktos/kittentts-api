from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
import base64
import inspect
import json
import logging
import math
import soundfile as sf
import io
import os
import time

from kittenml import KittenTTS
from pydub import AudioSegment
from pydub.utils import which

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("kittentts_api")

# Configure pydub to use ffmpeg
FFMPEG_PATH = which("ffmpeg")
AudioSegment.converter = FFMPEG_PATH
if FFMPEG_PATH is None:
    logger.warning("ffmpeg not found on PATH: mp3/ogg output and speed adjustment will fail")

app = FastAPI(title="KittenTTS API")

# Initialize the model at startup
model_name = os.environ.get("KITTEN_TTS_MODEL", "KittenML/kitten-tts-2-pico")
logger.info("Loading model %s", model_name)
m = KittenTTS(model_name)

SAMPLE_RATE = m.sample_rate

# Whether the loaded model applies `speed` itself (KittenTTS 2 nano/pico/mini do,
# the KittenTTS 2 speech language model does not).
MODEL_APPLIES_SPEED = "speed" in inspect.signature(m.generate).parameters
logger.info("Model loaded: sample_rate=%s, applies_speed=%s", SAMPLE_RATE, MODEL_APPLIES_SPEED)

# OpenAI-style voices, mapped onto whatever voices the loaded model actually has.
OPENAI_VOICES = [
    "alloy", "ash", "ballad", "coral", "echo", "fable",
    "nova", "onyx", "sage", "shimmer", "verse",
]

# Preferred KittenTTS voice for each OpenAI voice (KittenTTS 2 0.8 speaker names).
PREFERRED_VOICE = {
    "alloy": "Jasper",
    "ash": "Bruno",
    "ballad": "Hugo",
    "coral": "Bella",
    "echo": "Bruno",
    "fable": "Luna",
    "nova": "Rosie",
    "onyx": "Bruno",
    "sage": "Kiki",
    "shimmer": "Kiki",
    "verse": "Leo",
}


def available_voices():
    """Flatten the model's voices into one list (per-language for nano/pico/mini)."""
    voices = m.available_voices
    if isinstance(voices, dict):
        flat = [name for names in voices.values() for name in names]
    else:
        flat = list(voices)
    seen = set()
    return [v for v in flat if not (v in seen or seen.add(v))]


def default_language_voices():
    """The voices of the model's default language (English for every KittenTTS model)."""
    voices = m.available_voices
    if not isinstance(voices, dict):
        return list(voices)
    language = getattr(m, "default_language", None) or next(iter(voices))
    return list(voices.get(language) or available_voices())


MODEL_VOICES = available_voices()
DEFAULT_LANGUAGE = getattr(m, "default_language", "en")
DEFAULT_VOICE = "Jasper" if "Jasper" in MODEL_VOICES else default_language_voices()[0]
# Voice name -> language, for the models that ship one voice set per language.
VOICE_LANGUAGES = ({voice["name"]: voice["language"] for voice in m.voices()}
                   if hasattr(m, "voices") else {})

# OpenAI voice -> model voice, built from the voices this model actually has.
# OpenAI names describe speakers, not languages, so they always resolve to a voice
# of the model's default language unless the same KittenTTS speaker exists.
VOICE_MAPPING = {}
for index, openai_voice in enumerate(OPENAI_VOICES):
    preferred = PREFERRED_VOICE[openai_voice]
    if preferred in MODEL_VOICES:
        VOICE_MAPPING[openai_voice] = preferred
    else:
        english = default_language_voices()
        VOICE_MAPPING[openai_voice] = english[index % len(english)]

logger.info("Voice mapping: %s", VOICE_MAPPING)
logger.info("Default voice: %s", DEFAULT_VOICE)

MIN_SPEED = 0.25
MAX_SPEED = 4.0


def resolve_voice(voice: str) -> str:
    """Map an OpenAI-style or KittenTTS voice name to a model voice."""
    name = (voice or "").strip()
    if name in VOICE_MAPPING:
        return VOICE_MAPPING[name]
    if name in MODEL_VOICES:
        return name
    lowered = name.lower()
    for candidate in MODEL_VOICES:
        if candidate.lower() == lowered:
            return candidate
    return DEFAULT_VOICE


class TTSRequest(BaseModel):
    model: str = "tts-1"
    input: str
    voice: str = DEFAULT_VOICE
    response_format: str = "wav"
    speed: float = 1.0
    stream_format: str = "audio"


def wav_buffer(audio_data, sample_rate: int = SAMPLE_RATE) -> io.BytesIO:
    """Encode float32 samples as a WAV file in memory."""
    buffer = io.BytesIO()
    sf.write(buffer, audio_data, sample_rate, format='WAV')
    buffer.seek(0)
    return buffer


def pcm_buffer(audio_data, sample_rate: int = SAMPLE_RATE) -> io.BytesIO:
    """Encode float32 samples as raw 16-bit little-endian mono PCM (no header)."""
    buffer = io.BytesIO()
    sf.write(buffer, audio_data, sample_rate, format='RAW', subtype='PCM_16')
    buffer.seek(0)
    return buffer


def apply_speed(audio_segment: AudioSegment, speed: float) -> AudioSegment:
    """Time-stretch without changing pitch, using ffmpeg atempo via pydub."""
    if abs(speed - 1.0) < 1e-3:
        return audio_segment
    while speed > 2.0:
        audio_segment = audio_segment.speedup(playback_speed=2.0)
        speed /= 2.0
    while speed < 0.5:
        audio_segment = audio_segment.speedup(playback_speed=0.5)
        speed /= 0.5
    if abs(speed - 1.0) >= 1e-3:
        audio_segment = audio_segment.speedup(playback_speed=speed)
    return audio_segment


def stretch_wav(audio_data, sample_rate: int, speed: float) -> io.BytesIO:
    """WAV bytes of `audio_data` played at `speed` (ffmpeg atempo, pitch preserved)."""
    audio_segment = AudioSegment.from_wav(wav_buffer(audio_data, sample_rate))
    audio_segment = apply_speed(audio_segment, speed)
    output_buffer = io.BytesIO()
    audio_segment.export(output_buffer, format="wav")
    output_buffer.seek(0)
    return output_buffer


def convert_audio(audio_data, output_format: str, sample_rate: int = SAMPLE_RATE,
                  speed: float = 1.0):
    """Convert audio to the requested format."""

    if output_format == "pcm":
        if abs(speed - 1.0) >= 1e-3:
            audio_data, _ = sf.read(
                stretch_wav(audio_data, sample_rate, speed), dtype='float32')
        return pcm_buffer(audio_data, sample_rate), "audio/pcm", "pcm"

    if output_format == "wav" and abs(speed - 1.0) < 1e-3:
        return wav_buffer(audio_data, sample_rate), "audio/wav", "wav"

    output_buffer = io.BytesIO()

    if output_format == "wav":
        output_buffer = stretch_wav(audio_data, sample_rate, speed)
        media_type = "audio/wav"
        extension = "wav"
    elif output_format == "mp3":
        audio_segment = AudioSegment.from_wav(
            stretch_wav(audio_data, sample_rate, speed))
        audio_segment.export(output_buffer, format="mp3", bitrate="128k")
        media_type = "audio/mpeg"
        extension = "mp3"
    elif output_format == "ogg":
        audio_segment = AudioSegment.from_wav(
            stretch_wav(audio_data, sample_rate, speed))
        # libvorbis rejects an explicit bitrate for 24 kHz mono audio, so use -q:a
        audio_segment.export(output_buffer, format="ogg",
                             parameters=["-q:a", "4"])
        media_type = "audio/ogg"
        extension = "ogg"
    else:
        raise ValueError(f"Unsupported format: {output_format}")

    output_buffer.seek(0)
    return output_buffer, media_type, extension


def audio_chunks(text: str, voice: str, speed: float):
    """Yield float32 audio chunks as the model produces them."""
    if MODEL_APPLIES_SPEED:
        yield from m.generate_stream(text, voice=voice, speed=speed)
        return
    if abs(speed - 1.0) < 1e-3:
        yield from m.generate_stream(text, voice=voice)
        return
    # This model cannot apply speed itself: synthesize everything, stretch once,
    # then stream the result. Chunk-level streaming is lost, the wire format is not.
    audio = m.generate(text, voice=voice)
    stretched, _ = sf.read(stretch_wav(audio, SAMPLE_RATE, speed),
                           dtype='float32')
    yield stretched


def estimate_usage(text: str, samples: int) -> dict:
    """Token counts are not reported by the model, so estimate them."""
    input_tokens = max(1, math.ceil(len(text) / 4))
    # The audio decoder consumes roughly 25 tokens per second of speech.
    output_tokens = max(1, round(samples / SAMPLE_RATE * 25))
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
    }


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


def speech_events(text: str, voice: str, speed: float):
    """OpenAI `stream_format: "sse"` events carrying base64 PCM deltas."""
    samples = 0
    try:
        for chunk in audio_chunks(text, voice, speed):
            pcm = pcm_buffer(chunk, SAMPLE_RATE).getvalue()
            samples += len(chunk)
            if pcm:
                yield sse_event({
                    "type": "speech.audio.delta",
                    "audio": base64.b64encode(pcm).decode("ascii"),
                })
    except Exception as e:
        logger.exception("sse speech stream failed after %d samples (voice=%r, speed=%s, chars=%d)",
                         samples, voice, speed, len(text))
        yield sse_event({
            "type": "error",
            "error": {"message": str(e), "type": "server_error"},
        })
        return
    yield sse_event({
        "type": "speech.audio.done",
        "usage": estimate_usage(text, samples),
    })


@app.post("/v1/audio/speech")
async def create_speech(request: TTSRequest):
    """OpenAI-compatible TTS endpoint."""

    # Validate input
    if not request.input:
        raise HTTPException(status_code=400, detail="Input text is required")

    # Validate format
    supported_formats = ["wav", "mp3", "ogg", "pcm"]
    if request.response_format not in supported_formats:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported format. Supported: {', '.join(supported_formats)}"
        )

    if request.stream_format not in ("audio", "sse"):
        raise HTTPException(
            status_code=400,
            detail="Unsupported stream format. Supported: audio, sse"
        )

    if request.stream_format == "sse" and request.response_format != "pcm":
        raise HTTPException(
            status_code=400,
            detail="Response format must be pcm when stream format is sse"
        )

    if not MIN_SPEED <= request.speed <= MAX_SPEED:
        raise HTTPException(
            status_code=400,
            detail=f"Speed must be between {MIN_SPEED} and {MAX_SPEED}"
        )

    # Map voice to available voice
    mapped_voice = resolve_voice(request.voice)
    logger.info(
        "speech request: model=%s voice=%r -> %r format=%s stream=%s speed=%s chars=%d",
        request.model, request.voice, mapped_voice, request.response_format,
        request.stream_format, request.speed, len(request.input),
    )

    if request.stream_format == "sse":
        return StreamingResponse(
            speech_events(request.input, mapped_voice, request.speed),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "X-Accel-Buffering": "no",
            },
        )

    started = time.perf_counter()
    try:
        # Generate audio (blocking native call, run off the event loop)
        kwargs = {"voice": mapped_voice}
        if MODEL_APPLIES_SPEED:
            kwargs["speed"] = request.speed
        audio = await run_in_threadpool(m.generate, request.input, **kwargs)
        logger.debug("generated %d samples in %.2fs", len(audio), time.perf_counter() - started)

        # Convert to requested format
        audio_buffer, media_type, extension = convert_audio(
            audio,
            request.response_format,
            SAMPLE_RATE,
            1.0 if MODEL_APPLIES_SPEED else request.speed
        )

        body = audio_buffer.read()
        logger.info("speech done: format=%s bytes=%d in %.2fs",
                    request.response_format, len(body), time.perf_counter() - started)
        return Response(
            content=body,
            media_type=media_type,
            headers={
                "Content-Disposition": f"attachment; filename=speech.{extension}"
            }
        )

    except ValueError as e:
        logger.warning("speech request rejected: %s", e)
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.exception(
            "speech request failed after %.2fs (voice=%r, format=%s, speed=%s, chars=%d)",
            time.perf_counter() - started, mapped_voice, request.response_format,
            request.speed, len(request.input),
        )
        raise HTTPException(
            status_code=500, detail=f"TTS generation failed: {str(e)}")


@app.get("/v1/models")
async def list_models():
    """List the loaded model, plus the OpenAI names for compatibility."""
    return {
        "object": "list",
        "data": [
            {"id": model_name, "object": "model", "created": 0,
                "owned_by": "kitten"},
            {"id": "tts-1", "object": "model", "created": 0, "owned_by": "kitten"},
            {"id": "tts-1-hd", "object": "model",
                "created": 0, "owned_by": "kitten"},
        ]
    }


@app.get("/v1/voices")
async def list_voices():
    """List available voices, with the language they speak when the model knows it."""
    aliases = list(VOICE_MAPPING.keys())
    voices = aliases + [voice for voice in MODEL_VOICES if voice not in aliases]
    data = []
    for voice in voices:
        entry = {"id": voice, "name": voice.title(), "object": "voice"}
        language = VOICE_LANGUAGES.get(VOICE_MAPPING.get(voice, voice))
        if language:
            entry["language"] = language
        data.append(entry)
    return {"object": "list", "data": data}


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy"}
