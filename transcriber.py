"""
Audio transcription module supporting:
1. Optional BYOK Gemini Audio (gemini-2.5-flash) — high-accuracy transcription
   PLUS true vocal intonation/tone detection directly from the audio.
2. Local faster-whisper (free, offline, high-accuracy Whisper on CPU) — handles
   both live mic recordings (.webm/.ogg) and pre-recorded uploads (.mp3/.wav/.m4a).
"""

from __future__ import annotations

import base64
import json
import mimetypes
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

# Lazy-loaded singleton so server startup stays instant
_whisper_model = None
_whisper_model_size = None


def _get_whisper_model(model_size: str = "base"):
    global _whisper_model, _whisper_model_size
    if _whisper_model is None or _whisper_model_size != model_size:
        from faster_whisper import WhisperModel

        # int8 on CPU is fast and lightweight on Windows laptops
        _whisper_model = WhisperModel(model_size, device="cpu", compute_type="int8")
        _whisper_model_size = model_size
    return _whisper_model


def transcribe_with_whisper(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    model_size: str = "base",
    language: str | None = None,
) -> dict[str, Any]:
    suffix = Path(filename).suffix or ".webm"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(audio_bytes)
        tmp_path = Path(tmp.name)

    try:
        model = _get_whisper_model(model_size=model_size)
        kwargs: dict[str, Any] = {
            "beam_size": 5,
            "vad_filter": True,  # trims silence & reduces hallucinated words
        }
        if language:
            kwargs["language"] = language

        segments, info = model.transcribe(str(tmp_path), **kwargs)
        text = " ".join(seg.text.strip() for seg in segments if seg.text.strip()).strip()
        return {
            "transcript": text,
            "engine": f"faster-whisper ({model_size})",
            "detected_language": getattr(info, "language", None),
            "vocal_tone": None,
        }
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            pass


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
) -> dict[str, Any]:
    mime_type = _guess_mime_type(filename, content_type)
    b64_audio = base64.b64encode(audio_bytes).decode("ascii")

    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={api_key.strip()}"
    )

    prompt = (
        "Transcribe this audio accurately with proper punctuation. "
        "Also analyze the speaker's actual vocal tone/intonation (pace, fatigue, stress, enthusiasm). "
        "Return ONLY valid JSON with this schema:\n"
        '{"transcript": "...", "vocal_tone": {"mood": "tired|stressed|energetic|neutral", '
        '"energy_level": "low|medium|high", "cues": ["e.g. slow pace", "sighing"], '
        '"strategy": "1-sentence scheduling advice based on their voice tone"}}'
    )

    payload = {
        "contents": [
            {
                "parts": [
                    {"text": prompt},
                    {
                        "inline_data": {
                            "mime_type": mime_type,
                            "data": b64_audio,
                        }
                    },
                ]
            }
        ],
        "generationConfig": {"responseMimeType": "application/json"},
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    raw_text = data["candidates"][0]["content"]["parts"][0]["text"]
    parsed = json.loads(raw_text)

    return {
        "transcript": str(parsed.get("transcript", "")).strip(),
        "engine": "gemini-2.5-flash (BYOK audio)",
        "detected_language": None,
        "vocal_tone": parsed.get("vocal_tone"),
    }


def transcribe_audio(
    audio_bytes: bytes,
    filename: str = "recording.webm",
    content_type: str | None = None,
    gemini_api_key: str | None = None,
    model_size: str = "base",
) -> dict[str, Any]:
    warning = None

    if gemini_api_key and gemini_api_key.strip():
        try:
            res = transcribe_with_gemini_audio(
                audio_bytes=audio_bytes,
                api_key=gemini_api_key,
                filename=filename,
                content_type=content_type,
            )
            res["warning"] = None
            return res
        except Exception as exc:
            warning = f"Gemini audio transcription failed ({exc}); fell back to local faster-whisper."

    res = transcribe_with_whisper(
        audio_bytes=audio_bytes,
        filename=filename,
        model_size=model_size,
    )
    res["warning"] = warning
    return res
