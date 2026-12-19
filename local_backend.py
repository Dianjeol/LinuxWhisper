"""Local offline sherpa-onnx backend with Silero VAD and a dedicated worker thread."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import queue
import threading
import time

import numpy as np
import sherpa_onnx

RATE = 16000
DEFAULT_NUM_THREADS = 2
DEFAULT_MIN_SILENCE = 0.7  # seconds of pause before a VAD segment is flushed
DEFAULT_MIN_SPEECH = 0.25
DEFAULT_MAX_SPEECH = 30.0  # Cohere Nano supports ~35 s max per call
DEFAULT_VAD_THRESHOLD = 0.3
SILERO_WINDOW_SIZE = 512  # 32 ms at 16 kHz


def default_models_dir() -> Path:
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    return data / "linuxwhisper" / "models"


def build_recognizer(
    model_name: str,
    models_dir: Path,
    language: str = "de",
    num_threads: int = DEFAULT_NUM_THREADS,
) -> sherpa_onnx.OfflineRecognizer:
    """Create a preloaded sherpa-onnx OfflineRecognizer for the chosen local model."""
    if model_name == "cohere":
        base = models_dir / "cohere-transcribe-2.0-nano-int8"
        encoder = base / "encoder.onnx"
        decoder = base / "decoder.onnx"
        tokens = base / "tokens.txt"
        for path in (encoder, decoder, tokens):
            if not path.is_file():
                raise RuntimeError(
                    f"Missing Cohere model file: {path}. "
                    f"Expected Sporer/sherpa-onnx-cohere-transcribe-2.0-nano-int8 under {base}."
                )
        # language is mandatory in the sherpa-onnx Cohere Nano export.
        # use_itn=True selects <|clean|> (removes filler words/disfluencies) in this export.
        return sherpa_onnx.OfflineRecognizer.from_cohere_transcribe(
            encoder=str(encoder),
            decoder=str(decoder),
            tokens=str(tokens),
            language=language or "de",
            use_punct=True,
            use_itn=True,
            num_threads=num_threads,
            provider="cpu",
            debug=False,
        )
    if model_name == "parakeet":
        base = models_dir / "parakeet-primeline-de-int8"
        encoder = base / "encoder.int8.onnx"
        decoder = base / "decoder.int8.onnx"
        joiner = base / "joiner.int8.onnx"
        tokens = base / "tokens.txt"
        for path in (encoder, decoder, joiner, tokens):
            if not path.is_file():
                raise RuntimeError(
                    f"Missing Parakeet model file: {path}. "
                    f"Expected parakeet-primeline-de-int8 under {base}."
                )
        return sherpa_onnx.OfflineRecognizer.from_transducer(
            encoder=str(encoder),
            decoder=str(decoder),
            joiner=str(joiner),
            tokens=str(tokens),
            model_type="nemo_transducer",
            decoding_method="greedy_search",
            num_threads=num_threads,
            provider="cpu",
            debug=False,
        )
    raise ValueError(f"Unknown local model '{model_name}' (supported: cohere, parakeet).")


def build_vad(
    models_dir: Path,
    threshold: float = DEFAULT_VAD_THRESHOLD,
    min_silence_duration: float = DEFAULT_MIN_SILENCE,
    min_speech_duration: float = DEFAULT_MIN_SPEECH,
    max_speech_duration: float = DEFAULT_MAX_SPEECH,
) -> sherpa_onnx.VoiceActivityDetector:
    """Create a Silero VAD instance using silero_vad.onnx."""
    vad_model = models_dir / "silero_vad.onnx"
    if not vad_model.is_file():
        raise RuntimeError(f"Missing Silero VAD model: {vad_model}")
    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = str(vad_model)
    config.silero_vad.threshold = threshold
    config.silero_vad.min_silence_duration = min_silence_duration
    config.silero_vad.min_speech_duration = min_speech_duration
    config.silero_vad.max_speech_duration = max_speech_duration
    config.silero_vad.window_size = SILERO_WINDOW_SIZE
    config.sample_rate = RATE
    config.num_threads = 1
    config.provider = "cpu"
    return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=60)


@dataclass
class _TakeState:
    segments: dict[int, str] = field(default_factory=dict)
    submitted: int = 0
    completed: int = 0
    total_samples: int = 0
    peak: float = 0.0
    error: Exception | None = None
    done: threading.Event = field(default_factory=threading.Event)
    lock: threading.Lock = field(default_factory=threading.Lock)
    flushed: bool = False


class LocalTranscriber:
    """Preloaded local ASR engine with Silero VAD segmentation and background inference."""

    def __init__(
        self,
        model_name: str = "cohere",
        models_dir: Path | None = None,
        language: str = "de",
        num_threads: int = DEFAULT_NUM_THREADS,
        min_silence_duration: float = DEFAULT_MIN_SILENCE,
        vad_threshold: float = DEFAULT_VAD_THRESHOLD,
    ):
        self.model_name = model_name
        self.models_dir = Path(models_dir) if models_dir else default_models_dir()
        self.language = language or "de"
        self.num_threads = num_threads
        self.min_silence_duration = min_silence_duration
        self.vad_threshold = vad_threshold
        self.last_stats: dict[str, float | int] = {}

        started = time.monotonic()
        self.recognizer = build_recognizer(
            self.model_name,
            self.models_dir,
            language=self.language,
            num_threads=self.num_threads,
        )
        self.vad = build_vad(
            self.models_dir,
            threshold=self.vad_threshold,
            min_silence_duration=self.min_silence_duration,
        )
        self.load_seconds = time.monotonic() - started

        self._queue: queue.Queue = queue.Queue()
        self._closed = False
        self._active: _TakeState | None = None
        self._pcm_buffer = np.empty(0, dtype=np.float32)
        self._worker = threading.Thread(
            target=self._worker_loop, name="local-asr-worker", daemon=True
        )
        self._worker.start()

    def _worker_loop(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            state, index, samples = item
            try:
                text = self._transcribe(samples)
                with state.lock:
                    if text:
                        state.segments[index] = text
                    state.completed += 1
                    if state.flushed and state.completed >= state.submitted:
                        state.done.set()
            except Exception as error:
                with state.lock:
                    if state.error is None:
                        state.error = error
                    state.completed += 1
                    if state.flushed and state.completed >= state.submitted:
                        state.done.set()
            finally:
                self._queue.task_done()

    def _transcribe(self, samples: np.ndarray) -> str:
        stream = self.recognizer.create_stream()
        stream.accept_waveform(RATE, samples)
        self.recognizer.decode_stream(stream)
        return (stream.result.text or "").strip()

    def transcribe_array(self, samples: np.ndarray) -> str:
        """Direct synchronous transcription helper for offline benchmarks/tests."""
        arr = np.asarray(samples, dtype=np.float32)
        return self._transcribe(arr)

    def start_take(self) -> _TakeState:
        self.vad.reset()
        self._pcm_buffer = np.empty(0, dtype=np.float32)
        state = _TakeState()
        self._active = state
        return state

    def _enqueue_segment(self, state: _TakeState, samples: np.ndarray) -> None:
        with state.lock:
            index = state.submitted
            state.submitted += 1
        self._queue.put((state, index, samples))

    def _drain_vad(self, state: _TakeState) -> None:
        while not self.vad.empty():
            segment = np.asarray(self.vad.front.samples, dtype=np.float32).copy()
            self.vad.pop()
            if segment.size > 0:
                self._enqueue_segment(state, segment)

    def feed(self, state: _TakeState, pcm16: bytes) -> None:
        """Accept raw PCM16 mono 16 kHz bytes and enqueue completed VAD segments."""
        if not pcm16:
            return
        samples = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768.0
        state.total_samples += samples.size
        chunk_peak = float(np.max(np.abs(samples)))
        if chunk_peak > state.peak:
            state.peak = chunk_peak
        if self._pcm_buffer.size:
            self._pcm_buffer = np.concatenate((self._pcm_buffer, samples))
        else:
            self._pcm_buffer = samples
        pos = 0
        end = self._pcm_buffer.size
        while pos + SILERO_WINDOW_SIZE <= end:
            chunk = self._pcm_buffer[pos:pos + SILERO_WINDOW_SIZE]
            self.vad.accept_waveform(chunk)
            self._drain_vad(state)
            pos += SILERO_WINDOW_SIZE
        if pos:
            self._pcm_buffer = self._pcm_buffer[pos:].copy()

    def finish(self, state: _TakeState, timeout: float = 30.0) -> dict[int, str]:
        """Flush remaining VAD audio and wait for worker completion."""
        if self._pcm_buffer.size:
            # Pad the tail with zeros to a full Silero window so no final syllable is dropped.
            pad = SILERO_WINDOW_SIZE - self._pcm_buffer.size
            if pad > 0:
                chunk = np.pad(self._pcm_buffer, (0, pad))
            else:
                chunk = self._pcm_buffer
            self.vad.accept_waveform(chunk)
            self._pcm_buffer = np.empty(0, dtype=np.float32)
        self.vad.flush()
        self._drain_vad(state)
        with state.lock:
            state.flushed = True
            if state.completed >= state.submitted:
                state.done.set()
        if not state.done.wait(timeout=timeout):
            raise TimeoutError(f"Local transcription timed out after {timeout:.0f} s.")
        with state.lock:
            self.last_stats = {
                "duration_s": state.total_samples / RATE,
                "peak": state.peak,
                "vad_segments": state.submitted,
            }
            if state.error is not None:
                raise RuntimeError(f"Local transcription failed: {state.error}") from state.error
            return dict(state.segments)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._queue.put(None)
        self._worker.join(timeout=5)
