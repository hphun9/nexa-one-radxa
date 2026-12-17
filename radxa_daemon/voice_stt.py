"""In-memory PCM voice buffer and local faster-whisper STT for NEXA ONE Full Mode."""
import base64
import binascii
import os
import threading

MAX_VOICE_BYTES = 640 * 1024  # 20s @ 16kHz 16-bit mono


class VoiceBuffer:
    """Reassembles base64 PCM16 chunks streamed over USB-Serial from ESP32-S3."""

    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self):
        self._active = False
        self._rate = 16000
        self._expected_bytes = 0
        self._lang = "vi"
        self._mode = "ro"
        self._chunks = {}
        self._total_bytes = 0

    def begin(self, rate=16000, expected_bytes=0, lang="vi", mode="ro"):
        with self._lock:
            self.reset()
            try:
                r = int(rate)
            except (TypeError, ValueError):
                r = 16000
            self._rate = max(8000, min(48000, r))
            try:
                self._expected_bytes = max(0, int(expected_bytes))
            except (TypeError, ValueError):
                self._expected_bytes = 0
            l = (lang or "vi").strip().lower()
            self._lang = l if l in ("vi", "en", "auto") else "vi"
            self._mode = "rw" if mode == "rw" else "ro"
            self._active = True
            return True

    def add_chunk(self, seq, b64_data):
        if not isinstance(b64_data, str) or not b64_data:
            return False, "empty_chunk"
        try:
            raw = base64.b64decode(b64_data, validate=True)
        except (binascii.Error, ValueError):
            return False, "bad_base64"
        try:
            idx = int(seq)
        except (TypeError, ValueError):
            return False, "bad_seq"

        with self._lock:
            if not self._active:
                return False, "voice_not_started"
            if self._total_bytes + len(raw) > MAX_VOICE_BYTES:
                return False, "voice_too_large"
            if idx not in self._chunks:
                self._total_bytes += len(raw)
            self._chunks[idx] = raw
            return True, self._total_bytes

    def finish(self):
        with self._lock:
            if not self._active:
                return None, 16000, "vi", "ro"
            pcm = b"".join(self._chunks[k] for k in sorted(self._chunks.keys()))
            rate, lang, mode = self._rate, self._lang, self._mode
            self.reset()
            return pcm, rate, lang, mode


class VoiceTranscriber:
    """Lazy-loading local faster-whisper STT engine (zero ffmpeg/cloud dependency)."""

    def __init__(self, model_name=None):
        self._lock = threading.Lock()
        self._model_name = model_name or os.environ.get("NEXA_WHISPER_MODEL", "tiny")
        self._model = None
        self._load_err = ""

    def _ensure_model(self):
        with self._lock:
            if self._model is not None:
                return self._model, ""
            try:
                from faster_whisper import WhisperModel
            except ImportError:
                self._load_err = "faster-whisper not installed on Radxa"
                return None, self._load_err
            try:
                try:
                    self._model = WhisperModel(
                        self._model_name,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=4,
                        local_files_only=True,
                    )
                except Exception:
                    self._model = WhisperModel(
                        self._model_name,
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=4,
                        local_files_only=False,
                    )
                return self._model, ""
            except Exception as exc:
                self._load_err = f"STT load err: {str(exc)[:45]}"
                return None, self._load_err

    def warmup(self):
        return self._ensure_model()

    def transcribe_pcm16(self, pcm_bytes, sample_rate=16000, lang="vi"):
        if not pcm_bytes or len(pcm_bytes) < 3200:
            return "", "Voice clip too short"
        try:
            import numpy as np
        except ImportError:
            return "", "numpy not installed on Radxa"

        even_len = len(pcm_bytes) - (len(pcm_bytes) % 2)
        audio_i16 = np.frombuffer(pcm_bytes[:even_len], dtype="<i2")
        audio_f32 = audio_i16.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(audio_f32 * audio_f32)))
        if rms < 0.0025:
            return "", "No speech detected (mic silence)"

        if sample_rate != 16000 and len(audio_f32) > 0:
            target_len = int(round(len(audio_f32) * (16000.0 / float(sample_rate))))
            x_old = np.linspace(0.0, 1.0, num=len(audio_f32), endpoint=False)
            x_new = np.linspace(0.0, 1.0, num=max(1, target_len), endpoint=False)
            audio_f32 = np.interp(x_new, x_old, audio_f32).astype(np.float32)

        model, err = self._ensure_model()
        if model is None:
            return "", err

        lang_arg = None if (not lang or lang == "auto") else lang
        try:
            segments, _ = model.transcribe(
                audio_f32,
                language=lang_arg,
                beam_size=1,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            text = " ".join((seg.text or "").strip() for seg in segments).strip()
            if not text:
                return "", "No speech recognized"
            return text, ""
        except Exception as exc:
            return "", f"STT err: {str(exc)[:48]}"
