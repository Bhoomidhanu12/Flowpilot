"""Speech-to-text with Whisper: Groq's hosted API or local faster-whisper.

``STT_PROVIDER=auto`` picks Groq when a Groq key is configured, else local
faster-whisper if it is installed, else reports that transcription is not
available (the doctor can still type or paste the transcript, or use a sample's
reference transcript).

Whisper has no "Hinglish" language code, so mixed speech is transcribed with
language auto-detection plus a short code-mixed medical prompt that nudges it
to keep English drug names and doses in Latin script.
"""

from __future__ import annotations

import asyncio
import os
import tempfile
from dataclasses import dataclass
from typing import Any

import httpx

from backend.services.config import Settings, get_settings

MAX_AUDIO_BYTES = 25 * 1024 * 1024  # Groq's upload limit
PROMPTS = {
    "en": "Doctor-patient consultation. Tablet Paracetamol 650 mg three times a day for 5 days. BP 120/80, SpO2 98 percent.",
    "hi": "डॉक्टर और मरीज़ की बातचीत। मेटफॉर्मिन 500 मिलीग्राम दिन में दो बार। बीपी 140 बटा 90।",
    "hinglish": "Doctor aur patient ki baat. Tablet Cetirizine 10 mg raat ko ek baar, 5 din. BP 120/80 hai, bukhar 99 degree.",
}
LANGUAGE_CODES = {"en": "en", "hi": "hi"}  # auto and hinglish: let Whisper detect


class TranscriptionUnavailable(RuntimeError):
    pass


@dataclass
class Transcript:
    text: str
    source: str  # whisper_groq | faster_whisper
    language: str | None
    duration_seconds: float | None


class Transcriber:
    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()

    def provider(self) -> str:
        s = self.settings
        if s.stt_provider != "auto":
            return s.stt_provider
        if self._groq_key():
            return "groq"
        try:
            import faster_whisper  # noqa: F401
            return "faster_whisper"
        except ImportError:
            return "none"

    def status(self) -> dict[str, Any]:
        provider = self.provider()
        return {"provider": provider, "available": provider != "none",
                "model": self.settings.stt_model if provider == "groq" else self.settings.stt_local_model,
                "help": None if provider != "none" else
                "Set STT_PROVIDER=groq with STT_API_KEY (or LLM_API_KEY when LLM_PROVIDER=groq), "
                "or pip install faster-whisper for offline transcription."}

    def _groq_key(self) -> str:
        s = self.settings
        key = s.stt_api_key.get_secret_value()
        if not key and s.llm_provider == "groq":
            key = s.llm_api_key.get_secret_value()
        return key

    async def transcribe(self, audio: bytes, filename: str, content_type: str | None,
                         language_hint: str = "auto") -> Transcript:
        if not audio:
            raise ValueError("Empty audio")
        if len(audio) > MAX_AUDIO_BYTES:
            raise ValueError("Audio is larger than 25 MB; record shorter segments")
        provider = self.provider()
        if provider == "groq":
            return await self._groq(audio, filename, content_type, language_hint)
        if provider == "faster_whisper":
            return await asyncio.to_thread(self._local, audio, filename, language_hint)
        raise TranscriptionUnavailable(self.status()["help"])

    async def _groq(self, audio, filename, content_type, hint) -> Transcript:
        key = self._groq_key()
        if not key:
            raise TranscriptionUnavailable("STT_PROVIDER=groq needs STT_API_KEY")
        data = {"model": self.settings.stt_model, "response_format": "verbose_json",
                "temperature": "0", "prompt": PROMPTS.get(hint, PROMPTS["hinglish"])}
        if hint in LANGUAGE_CODES:
            data["language"] = LANGUAGE_CODES[hint]
        try:
            async with httpx.AsyncClient(timeout=120) as client:
                r = await client.post(
                    f"{self.settings.stt_base_url.rstrip('/')}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {key}"},
                    files={"file": (filename, audio, content_type or "application/octet-stream")},
                    data=data,
                )
                r.raise_for_status()
                body = r.json()
        except httpx.HTTPError as exc:
            raise TranscriptionUnavailable(f"Whisper (Groq) request failed: {exc}") from exc
        return Transcript(body.get("text", "").strip(), "whisper_groq", body.get("language"),
                          body.get("duration"))

    _model = None

    def _local(self, audio, filename, hint) -> Transcript:
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise TranscriptionUnavailable("pip install faster-whisper for offline transcription") from exc
        if Transcriber._model is None:
            Transcriber._model = WhisperModel(self.settings.stt_local_model, device="cpu", compute_type="int8")
        suffix = os.path.splitext(filename)[1] or ".webm"
        with tempfile.NamedTemporaryFile(suffix=suffix) as f:
            f.write(audio)
            f.flush()
            segments, info = Transcriber._model.transcribe(
                f.name, language=LANGUAGE_CODES.get(hint), initial_prompt=PROMPTS.get(hint, PROMPTS["hinglish"]),
                vad_filter=True, beam_size=5)
            text = " ".join(s.text.strip() for s in segments)
        return Transcript(text.strip(), "faster_whisper", info.language, info.duration)
