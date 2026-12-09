"""
Stage 1: AI Speech-to-Text & Vocal Tone Analysis.
1. Primary: Google Gemini API (gemini-3.5-flash with automatic fallback to
   gemini-3.5-flash-lite) — high-accuracy context-aware voice transcription
   PLUS true vocal intonation/mood/energy detection directly from the audio.
2. Offline Fallback: local faster-whisper on CPU when no API key is configured
   or when network is unavailable.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeoutError
from itertools import chain
import mimetypes
import os
import tempfile
from threading import Lock
from pathlib import Path
from typing import Any

GEMINI_AUDIO_TIMEOUT_SEC = float(os.environ.get("GEMINI_AUDIO_TIMEOUT_SEC", "12"))

from pydantic import BaseModel, Field

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash"
OFFLINE_SAMPLE_RATE = 16000
MAX_OFFLINE_AUDIO_SECONDS = 600
FALLBACK_GEMINI_MODELS = [
    "gemini-3.5-flash",
    "gemini-3.5-flash-lite",
    "gemini-flash-latest",
]

# Lazy-loaded singleton so server startup stays instant
_whisper_model = None
_whisper_model_size = None
_whisper_model_lock = Lock()


class AudioDurationLimit(ValueError):
    """Offline decoding exceeded the audio duration budget."""


class VocalToneSchema(BaseModel):
    mood: str = Field(description="One of: tired, stressed, energetic, neutral")
    energy_level: str = Field(description="One of: low, medium, high")
    cues: list[str] = Field(
        default_factory=list,
        description="Short vocal cues like 'slow pace', 'sighing', 'upbeat tone'",
    )
    strategy: str = Field(
        description="1-sentence scheduling advice based on their voice tone"
    )


class GeminiAudioTranscriptSchema(BaseModel):
    transcript: str = Field(
        description="Accurate verbatim transcription with proper punctuation and spelling of casual words like 'gymming', 'homework', 'hackathon'"
    )
    vocal_tone: VocalToneSchema


def get_gemini_model_candidates(preferred: str | None = None) -> list[str]:
    """Build ordered list of live Gemini models, avoiding retired models if possible."""
    raw = (preferred or os.environ.get("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL).strip()
    candidates: list[str] = []
    # Retired for new API keys — demote/skip so we don't waste a round-trip
    retired = {"gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"}
    if raw and raw not in retired:
        candidates.append(raw)
    for m in FALLBACK_GEMINI_MODELS:
        if m not in candidates:
            candidates.append(m)
    return candidates


def _get_whisper_model(model_size: str = "base"):
    global _whisper_model, _whisper_model_size
    with _whisper_model_lock:
        if _whisper_model is None or _whisper_model_size != model_size:
            from faster_whisper import WhisperModel

            _whisper_model = WhisperModel(model_size, device="cpu", compute_type="int8")
            _whisper_model_size = model_size
        return _whisper_model


def transcribe_with_whisper(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    model_size: str = "base",
    language: str | None = None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory() as temp_dir:
        audio_path = Path(temp_dir) / "recording"
        audio_path.write_bytes(audio_bytes)
        kwargs: dict[str, Any] = {
            "beam_size": 5,
            "vad_filter": True,
            # Domain prompt helps Whisper avoid mishearing "gymming" as "dreaming"
            "initial_prompt": (
                "Daily schedule planning: homework, studying, gym, gymming, workout, "
                "meetings, classes, lectures, errands, groceries, coding, hackathon, relaxing."
            ),
        }
        if language:
            kwargs["language"] = language

        # Decode via PyAV directly into 16kHz mono float32 (compatible with PyAV 19+)
        import av
        import numpy as np

        resampler = av.AudioResampler(format="fltp", layout="mono", rate=OFFLINE_SAMPLE_RATE)
        chunks = []
        samples = 0
        max_samples = OFFLINE_SAMPLE_RATE * MAX_OFFLINE_AUDIO_SECONDS
        with av.open(str(audio_path)) as container:
            for frame in chain(container.decode(audio=0), (None,)):
                for decoded in resampler.resample(frame):
                    samples += decoded.samples
                    if samples > max_samples:
                        raise AudioDurationLimit
                    chunks.append(decoded.to_ndarray().reshape(-1))
        if not chunks:
            raise ValueError("No audio samples to transcribe.")

        model = _get_whisper_model(model_size=model_size)
        segments, info = model.transcribe(np.concatenate(chunks), **kwargs)
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        return {
            "transcript": text,
            "engine": f"faster-whisper ({model_size})",
            "detected_language": getattr(info, "language", None),
            "vocal_tone": None,
        }


def _guess_mime_type(filename: str, content_type: str | None) -> str:
    if content_type and content_type.startswith("audio/"):
        return content_type.split(";")[0].strip()
    guessed, _ = mimetypes.guess_type(filename)
    if guessed and guessed.startswith("audio/"):
        return guessed
    ext = Path(filename).suffix.lower()
    fallback = {
        ".webm": "audio/webm",
        ".wav": "audio/wav",
        ".mp3": "audio/mp3",
        ".m4a": "audio/mp4",
        ".ogg": "audio/ogg",
        ".flac": "audio/flac",
    }
    return fallback.get(ext, "audio/webm")


def transcribe_with_gemini_audio(
    audio_bytes: bytes,
    api_key: str,
    filename: str = "recording.webm",
    content_type: str | None = None,
    model_name: str | None = None,
) -> dict[str, Any]:
    from google import genai
    from google.genai import types

    mime_type = _guess_mime_type(filename, content_type)
    client = genai.Client(
        api_key=api_key.strip(),
        http_options=types.HttpOptions(timeout=int(GEMINI_AUDIO_TIMEOUT_SEC * 1000)),
    )

    prompt = (
        "You are Stage 1 (Speech-to-Text) of an AI personal day planner.\n"
        "Transcribe the user's spoken audio accurately with proper punctuation. "
        "Pay close attention to everyday daily-planning vocabulary (e.g., 'gymming', 'gym hard', "
        "'homework', 'study', 'errands', 'skip activities', 'tomorrow', clock times like '5pm'). "
        "Do NOT invent words if the audio is silent or unintelligible (return empty string if silent).\n"
        "Also analyze the speaker's actual vocal tone/intonation (pace, fatigue, stress, enthusiasm) "
        "to help the downstream scheduler pace their day realistically."
    )

    last_exc: Exception | None = None
    for candidate in get_gemini_model_candidates(model_name):
        try:
            response = client.models.generate_content(
                model=candidate,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=GeminiAudioTranscriptSchema,
                    temperature=0.1,
                ),
            )
            parsed = GeminiAudioTranscriptSchema.model_validate_json(response.text)
            tone = parsed.vocal_tone.model_dump()
            tone["source"] = "gemini_audio_intonation"

            return {
                "transcript": parsed.transcript.strip(),
                "engine": f"Gemini Audio ({candidate})",
                "detected_language": None,
                "vocal_tone": tone,
            }
        except Exception as exc:
            last_exc = exc
            # Only retry next model on 404/model-not-found or transient errors
            continue

    raise last_exc or RuntimeError("All Gemini audio model candidates failed.")


def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    content_type: str | None = None,
    gemini_api_key: str | None = None,
    model_size: str = "base",
) -> dict[str, Any]:
    warning = None

    if gemini_api_key and gemini_api_key.strip() and not gemini_api_key.strip().startswith("your_"):
        executor = ThreadPoolExecutor(max_workers=1)
        future = executor.submit(
            transcribe_with_gemini_audio,
            audio_bytes=audio_bytes,
            api_key=gemini_api_key,
            filename=filename,
            content_type=content_type,
        )
        try:
            res = future.result(timeout=GEMINI_AUDIO_TIMEOUT_SEC)
            res["warning"] = None
            return res
        except FuturesTimeoutError:
            future.cancel()
            warning = (
                f"Gemini Audio took longer than {int(GEMINI_AUDIO_TIMEOUT_SEC)}s; fell back to local faster-whisper."
            )
        except Exception as exc:
            warning = "Gemini Audio unavailable. Used local transcription."
        finally:
            executor.shutdown(wait=False, cancel_futures=True)

    res = transcribe_with_whisper(
        audio_bytes=audio_bytes,
        filename=filename,
        model_size=model_size,
    )
    res["warning"] = warning
    return res
