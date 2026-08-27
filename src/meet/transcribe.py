"""Transcrição de áudio com faster-whisper; criação/release separados do consumo do WAV."""

from __future__ import annotations

import gc
import importlib
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from .config import Settings
from .models import TranscriptSegment, Word

if TYPE_CHECKING:
    from faster_whisper import WhisperModel

TranscribeProgress = Callable[[float, float], None]
ModelProgressCallback = Callable[[float | None, str], None]

_MODEL_LOAD_LOCK = threading.Lock()
_MODEL_PROGRESS_INTERVAL_S = 0.25


def _format_bytes(value: float | int | None) -> str:
    size = max(float(value or 0), 0.0)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024


def _preload_cuda12_libs() -> None:
    """ctranslate2 dlopen'a libcublas.so.12/libcudnn.so.9 em runtime.

    O torch cu13 não as fornece; carregamos as wheels nvidia-*-cu12 com
    RTLD_GLOBAL para que o dlopen posterior as encontre já residentes.
    """
    import ctypes
    import sysconfig

    site = Path(sysconfig.get_paths()["purelib"])
    patterns = (
        "nvidia/cublas/lib/libcublas.so.12",
        "nvidia/cublas/lib/libcublasLt.so.12",
        "nvidia/cudnn/lib/libcudnn.so.9",
    )
    for pattern in patterns:
        for lib in sorted(site.glob(pattern)):
            try:
                ctypes.CDLL(str(lib), mode=ctypes.RTLD_GLOBAL)
            except OSError:
                pass  # sem a lib, o fallback CPU do init cobre


def load_model(
    settings: Settings,
    on_progress: ModelProgressCallback | None = None,
) -> WhisperModel:
    """Cria WhisperModel com fallback automático CUDA→CPU/int8.

    O caller é responsável por chamar ``release_model`` quando terminar.
    Permite uma única instância para transcrições sequenciais (multi-track).
    ``on_progress`` recebe o avanço do download/carregamento do modelo.
    """
    from faster_whisper import WhisperModel as _WhisperModel  # import pesado: lazy
    from rich.console import Console

    _preload_cuda12_libs()
    console = Console(stderr=True)

    def construct() -> WhisperModel:
        try:
            return _WhisperModel(
                settings.whisper_model,
                device=settings.device,
                compute_type=settings.compute_type,
            )
        except RuntimeError:
            console.print(
                f"[yellow]Aviso: falha ao inicializar "
                f"{settings.device}/{settings.compute_type}. "
                f"Usando CPU/int8.[/yellow]"
            )
            return _WhisperModel(
                settings.whisper_model,
                device="cpu",
                compute_type="int8",
            )

    if on_progress is None:
        return construct()

    with _MODEL_LOAD_LOCK:
        report_lock = threading.Lock()
        last_report_at = 0.0

        def report(
            fraction: float | None,
            detail: str,
            *,
            force: bool = False,
        ) -> None:
            nonlocal last_report_at
            with report_lock:
                now = time.monotonic()
                if not force and now - last_report_at < _MODEL_PROGRESS_INTERVAL_S:
                    return
                last_report_at = now
                on_progress(fraction, detail)

        fw_utils = importlib.import_module("faster_whisper.utils")
        fw_transcribe = importlib.import_module("faster_whisper.transcribe")
        original_tqdm = fw_utils.disabled_tqdm
        original_download = fw_transcribe.download_model

        class ProgressTqdm(original_tqdm):
            def __init__(self, *args, **kwargs):
                self._reports_model = (
                    kwargs.get("name") == "huggingface_hub.snapshot_download"
                )
                super().__init__(*args, **kwargs)
                self._emit_model_progress()

            def _emit_model_progress(self) -> None:
                if not self._reports_model:
                    return
                total = getattr(self, "total", None)
                downloaded = getattr(self, "n", 0)
                if total and total > 0:
                    fraction = min(max(float(downloaded) / total, 0.0), 1.0)
                    detail = (
                        f"Baixando modelo Whisper · {_format_bytes(downloaded)} / "
                        f"{_format_bytes(total)} ({fraction:.0%})"
                    )
                else:
                    fraction = None
                    detail = f"Baixando modelo Whisper · {_format_bytes(downloaded)}"
                report(fraction, detail)

            def update(self, n=1):
                self.n += n or 0
                self._emit_model_progress()

            def refresh(self, *args, **kwargs):
                result = super().refresh(*args, **kwargs)
                self._emit_model_progress()
                return result

        def download_with_progress(*args, **kwargs):
            report(None, "Baixando modelo Whisper…", force=True)
            result = original_download(*args, **kwargs)
            report(
                None,
                "Download concluído; carregando modelo Whisper…",
                force=True,
            )
            return result

        fw_utils.disabled_tqdm = ProgressTqdm
        fw_transcribe.download_model = download_with_progress
        try:
            report(None, "Carregando modelo Whisper…", force=True)
            model = construct()
            report(1.0, "Modelo Whisper carregado", force=True)
            return model
        finally:
            fw_utils.disabled_tqdm = original_tqdm
            fw_transcribe.download_model = original_download


def release_model(model: WhisperModel) -> None:
    """Descarrega pesos do runtime e libera caches antes da diarização."""
    try:
        model.model.unload_model()
    except Exception:
        pass
    gc.collect()
    try:
        import torch  # noqa: PLC0415 — import pesado: lazy

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except ImportError:
        pass


def transcribe_wav(
    model: WhisperModel,
    wav: Path,
    settings: Settings,
    on_progress: TranscribeProgress | None = None,
    hotwords: list[str] | None = None,
) -> list[TranscriptSegment]:
    """Transcreve wav usando modelo existente; caller gerencia o lifecycle do modelo.

    Reporta (fração, segundo alcançado) via on_progress ao consumir segmentos.
    Parâmetros idênticos aos da chamada legada: language, vad_filter, word_timestamps.
    """
    transcribe_kwargs = {
        "language": settings.language,
        "vad_filter": True,
        "word_timestamps": True,
    }
    if hotwords:
        transcribe_kwargs["hotwords"] = ", ".join(hotwords)
    segments_iter, info = model.transcribe(str(wav), **transcribe_kwargs)
    duration = max(float(info.duration), 0.001)
    result: list[TranscriptSegment] = []
    for seg in segments_iter:
        result.append(
            TranscriptSegment(
                start=seg.start,
                end=seg.end,
                text=seg.text.strip(),
                speaker=None,
                words=[Word(w.start, w.end, w.word) for w in (seg.words or [])] or None,
            )
        )
        if on_progress is not None:
            on_progress(min(float(seg.end) / duration, 1.0), float(seg.end))
    if on_progress is not None:
        on_progress(1.0, duration)
    return result


def transcribe(
    wav: Path,
    settings: Settings,
    on_progress: TranscribeProgress | None = None,
    hotwords: list[str] | None = None,
    on_model_progress: ModelProgressCallback | None = None,
) -> list[TranscriptSegment]:
    """Cria modelo, transcreve e libera VRAM num único call.

    Atalho para single-track e reprocess; para multi-track use
    ``load_model`` / ``transcribe_wav`` / ``release_model`` diretamente.
    Fallback automático para CPU/int8 se a inicialização CUDA falhar.
    """
    model = (
        load_model(settings, on_progress=on_model_progress)
        if on_model_progress is not None
        else load_model(settings)
    )
    try:
        return transcribe_wav(model, wav, settings, on_progress, hotwords)
    finally:
        release_model(model)
