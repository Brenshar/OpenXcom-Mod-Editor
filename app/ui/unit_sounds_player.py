from __future__ import annotations

import atexit
import hashlib
import logging
import os
import shutil
import tempfile
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Any

# Request Qt's FFmpeg multimedia backend and enable its experimental codecs
# before importing QtMultimedia.  Respect explicit user/environment overrides.
_QT_MEDIA_BACKEND_DEFAULTED = "QT_MEDIA_BACKEND" not in os.environ
os.environ.setdefault("QT_MEDIA_BACKEND", "ffmpeg")
_QT_EXPERIMENTAL_CODECS_DEFAULTED = "QT_ENABLE_EXPERIMENTAL_CODECS" not in os.environ
os.environ.setdefault("QT_ENABLE_EXPERIMENTAL_CODECS", "1")

from PySide6.QtCore import Qt, QUrl, QObject, QTimer, Signal, QCoreApplication
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QPushButton, QSlider, QVBoxLayout, QWidget,
    QSizePolicy, QMenu,
)

try:
    from PySide6.QtMultimedia import (
        QAudioOutput, QMediaDevices, QMediaFormat, QMediaPlayer,
    )
    _MULTIMEDIA_AVAILABLE = True
    _MULTIMEDIA_IMPORT_ERROR = ""
except Exception as exc:
    QAudioOutput = None
    QMediaDevices = None
    QMediaFormat = None
    QMediaPlayer = None
    _MULTIMEDIA_AVAILABLE = False
    _MULTIMEDIA_IMPORT_ERROR = repr(exc)

try:
    import miniaudio as _miniaudio
    _MINIAUDIO_AVAILABLE = True
    _MINIAUDIO_IMPORT_ERROR = ""
except Exception as exc:
    _miniaudio = None
    _MINIAUDIO_AVAILABLE = False
    _MINIAUDIO_IMPORT_ERROR = repr(exc)

from ..model.cosmetics_index import CosmeticsIndex, ResolvedUnitSound, unit_sounds_for_row

UNIT_SOUNDS_PLAYER_PATCH_VERSION = '1.15.1_inventory_and_visual_refinements'
_LOG = logging.getLogger(__name__)


def _normalized_path_key(path: str | Path | None) -> str:
    """Return one case/slash-normalized identity for a local media source."""
    if path is None:
        return ""
    text = str(path).strip()
    if not text:
        return ""
    try:
        text = str(Path(text).expanduser().resolve(strict=False))
    except Exception:
        text = str(Path(text).expanduser())
    return os.path.normcase(os.path.normpath(text))


def _sound_identity(item: ResolvedUnitSound | None) -> tuple[str, ...]:
    """Full metadata identity used to detect meaningful row-content changes."""
    if item is None:
        return ()
    return (
        str(item.category or ""),
        str(item.field_name or ""),
        str(item.reference_text or ""),
        str(item.filename or ""),
        _normalized_path_key(item.path),
        _normalized_path_key(item.source_path),
        "playable" if item.playable else "unplayable",
        str(item.status or ""),
        str(item.source_label or ""),
        str(item.location_status or ""),
        str(item.source_hunk or ""),
    )


def _duration_cache_token(path: str | Path | None) -> str:
    """Include file state so replaced sound files do not keep stale lengths."""
    key = _normalized_path_key(path)
    if not key:
        return ""
    try:
        stat = Path(str(path)).stat()
        return f"{key}|{stat.st_mtime_ns}|{stat.st_size}|{__import__('app.model.asset_revisions',fromlist=['revision']).revision(path)}"
    except Exception:
        return key


def _experimental_codecs_enabled() -> bool:
    return str(os.environ.get("QT_ENABLE_EXPERIMENTAL_CODECS", "") or "").strip() == "1"


def _requested_media_backend() -> str:
    return str(os.environ.get("QT_MEDIA_BACKEND", "") or "").strip()


def _enum_display_name(value: object, name_getter) -> str:
    try:
        label = str(name_getter(value) or "").strip()
    except Exception:
        label = ""
    if label:
        return label
    return str(getattr(value, "name", value))


def _ffmpeg_plugin_candidates() -> tuple[str, ...]:
    """List discoverable FFmpeg multimedia plugin files without loading them."""
    roots: list[str] = []
    try:
        roots.extend(str(value) for value in QCoreApplication.libraryPaths())
    except Exception:
        pass
    roots.extend(
        value for value in str(os.environ.get("QT_PLUGIN_PATH", "") or "").split(os.pathsep)
        if value
    )

    found: list[str] = []
    seen: set[str] = set()
    for root in roots:
        multimedia_dir = Path(root) / "multimedia"
        try:
            candidates = sorted(multimedia_dir.iterdir()) if multimedia_dir.is_dir() else ()
        except Exception:
            candidates = ()
        for candidate in candidates:
            if "ffmpeg" not in candidate.name.casefold() or not candidate.is_file():
                continue
            key = _normalized_path_key(candidate)
            if key and key not in seen:
                seen.add(key)
                found.append(str(candidate))
    return tuple(found)


_MEDIA_CAPABILITIES_CACHE: dict[str, object] | None = None


def _media_capabilities(*, refresh: bool = False) -> dict[str, object]:
    """Query the active Qt Multimedia decode capabilities once per process."""
    global _MEDIA_CAPABILITIES_CACHE
    if _MEDIA_CAPABILITIES_CACHE is not None and not refresh:
        return dict(_MEDIA_CAPABILITIES_CACHE)

    requested_backend = _requested_media_backend()
    result: dict[str, object] = {
        "requested_backend": requested_backend,
        "ffmpeg_requested": requested_backend.casefold() == "ffmpeg",
        "plugin_candidates": _ffmpeg_plugin_candidates(),
        "query_ok": False,
        "query_error": "",
        "file_formats": (),
        "audio_codecs": (),
        "ogg_supported": False,
        "vorbis_supported": False,
        "ogg_vorbis_supported": False,
        "ffmpeg_runtime_state": "not_requested",
    }
    if not _MULTIMEDIA_AVAILABLE or QMediaFormat is None:
        result["query_error"] = _MULTIMEDIA_IMPORT_ERROR or "Qt Multimedia is unavailable"
        if result["ffmpeg_requested"]:
            result["ffmpeg_runtime_state"] = "unavailable"
        _MEDIA_CAPABILITIES_CACHE = result
        return dict(result)

    try:
        decode_mode = QMediaFormat.ConversionMode.Decode
        format_probe = QMediaFormat()
        file_format_values = tuple(format_probe.supportedFileFormats(decode_mode))
        audio_codec_values = tuple(format_probe.supportedAudioCodecs(decode_mode))
        file_formats = tuple(sorted({
            _enum_display_name(value, QMediaFormat.fileFormatName)
            for value in file_format_values
        }))
        audio_codecs = tuple(sorted({
            _enum_display_name(value, QMediaFormat.audioCodecName)
            for value in audio_codec_values
        }))

        ogg_value = QMediaFormat.FileFormat.Ogg
        vorbis_value = QMediaFormat.AudioCodec.Vorbis
        ogg_supported = ogg_value in file_format_values
        vorbis_supported = vorbis_value in audio_codec_values
        pair_probe = QMediaFormat(ogg_value)
        pair_probe.setAudioCodec(vorbis_value)
        pair_supported = bool(pair_probe.isSupported(decode_mode))

        result.update(
            query_ok=True,
            file_formats=file_formats,
            audio_codecs=audio_codecs,
            ogg_supported=ogg_supported,
            vorbis_supported=vorbis_supported,
            ogg_vorbis_supported=pair_supported,
        )
        if result["ffmpeg_requested"]:
            result["ffmpeg_runtime_state"] = (
                "available" if file_format_values or audio_codec_values else "unavailable"
            )
    except Exception as exc:
        result["query_error"] = repr(exc)
        if result["ffmpeg_requested"]:
            result["ffmpeg_runtime_state"] = "capability_query_failed"

    _MEDIA_CAPABILITIES_CACHE = result
    return dict(result)


def _media_failure_message(path: str | Path | None, detail: str = "") -> str:
    """Return a useful local-file/decoder diagnostic without claiming corruption."""
    raw_path = str(path or "").strip()
    file_path = Path(raw_path) if raw_path else None
    clean_detail = str(detail or "").strip().rstrip(".")
    if file_path is not None and not file_path.is_file():
        return f"Sound file is missing: {file_path.name or raw_path}."

    if file_path is not None and file_path.suffix.lower() == ".ogg":
        if not _experimental_codecs_enabled():
            state = os.environ.get("QT_ENABLE_EXPERIMENTAL_CODECS", "")
            suffix = f" ({state})" if state else ""
            return (
                "Unable to decode this Ogg/Vorbis sound because Qt experimental "
                f"codecs are disabled{suffix}. Restart the editor after enabling "
                "QT_ENABLE_EXPERIMENTAL_CODECS=1."
            )

        capabilities = _media_capabilities()
        requested_backend = str(capabilities.get("requested_backend") or "default")
        if requested_backend.casefold() != "ffmpeg":
            message = (
                "Unable to decode this Ogg/Vorbis sound. The editor requested the "
                f"'{requested_backend}' Qt Multimedia backend instead of FFmpeg."
            )
        elif not capabilities.get("query_ok"):
            query_error = str(capabilities.get("query_error") or "unknown capability error")
            message = (
                "Unable to decode this Ogg/Vorbis sound. FFmpeg was requested, but "
                f"Qt Multimedia capability detection failed: {query_error}."
            )
        elif not capabilities.get("ogg_supported") and not capabilities.get("vorbis_supported"):
            message = (
                "Unable to decode this Ogg/Vorbis sound. FFmpeg was requested, but "
                "the Qt runtime reports neither Ogg-container nor Vorbis-audio "
                "decode support. Its FFmpeg multimedia plugin or runtime libraries "
                "may be missing."
            )
        elif not capabilities.get("ogg_supported"):
            message = (
                "Unable to decode this Ogg/Vorbis sound. Qt reports Vorbis audio "
                "support but not Ogg-container decoding."
            )
        elif not capabilities.get("vorbis_supported"):
            message = (
                "Unable to decode this Ogg/Vorbis sound. Qt reports Ogg-container "
                "support but not the Vorbis audio decoder."
            )
        elif not capabilities.get("ogg_vorbis_supported"):
            message = (
                "Unable to decode this Ogg/Vorbis sound. Qt lists Ogg and Vorbis "
                "separately, but does not report the Ogg/Vorbis combination as "
                "decodable."
            )
        else:
            message = (
                "Unable to decode this Ogg/Vorbis sound even though Qt reports the "
                "Ogg/Vorbis combination as decodable."
            )
        return f"{message} Qt reported: {clean_detail}." if clean_detail else message

    if clean_detail:
        return clean_detail + "."
    return "Unable to load or decode the selected sound."


def _is_ogg_path(path: str | Path | None) -> bool:
    try:
        return Path(str(path or "")).suffix.casefold() in {".ogg", ".vorbis"}
    except Exception:
        return False


def _ogg_fallback_required(path: str | Path | None) -> bool:
    """Use the independent decoder only when Qt cannot decode Ogg/Vorbis."""
    if not _is_ogg_path(path):
        return False
    capabilities = _media_capabilities()
    return not bool(capabilities.get("ogg_vorbis_supported"))


def _miniaudio_dependency_message() -> str:
    detail = f" ({_MINIAUDIO_IMPORT_ERROR})" if _MINIAUDIO_IMPORT_ERROR else ""
    return (
        "Ogg/Vorbis playback requires the optional 'miniaudio' decoder because "
        "this Qt runtime cannot decode the Ogg container. Install it with "
        "'python -m pip install miniaudio', then restart the editor."
        + detail
    )


def _ogg_fallback_failure_message(path: str | Path | None, detail: str = "") -> str:
    if not _MINIAUDIO_AVAILABLE:
        return _miniaudio_dependency_message()
    filename = Path(str(path or "")).name or str(path or "") or "selected Ogg sound"
    clean_detail = str(detail or "").strip().rstrip(".")
    message = f"Unable to decode {filename} with the independent Ogg/Vorbis fallback"
    return f"{message}: {clean_detail}." if clean_detail else message + "."


@dataclass(frozen=True)
class _OggCacheEntry:
    source_path: str
    wav_path: str
    duration_ms: int
    byte_size: int


class _OggFallbackManager(QObject):
    """Lazy, single-worker Ogg metadata/PCM-WAV fallback with bounded LRU storage."""

    durationReady = Signal(str, int)
    decodeReady = Signal(str, str, str, int)
    failed = Signal(str, str, str, str)

    _workerDurationReady = Signal(object)
    _workerDecodeReady = Signal(object)
    _workerFailed = Signal(object)
    _workerCancelled = Signal(object)

    MAX_FILES = 128
    MAX_BYTES = 64 * 1024 * 1024

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._cache: OrderedDict[str, _OggCacheEntry] = OrderedDict()
        self._cache_bytes = 0
        self._durations: dict[str, int] = {}
        self._decode_failures: dict[str, str] = {}
        self._source_tokens: dict[str, str] = {}
        self._info_futures: dict[str, Future] = {}
        self._decode_futures: dict[str, Future] = {}
        self._closed = False
        self._temp_dir: Path | None = None
        self._executor = (
            ThreadPoolExecutor(max_workers=1, thread_name_prefix="openxcom-ogg")
            if _MINIAUDIO_AVAILABLE
            else None
        )
        self._workerDurationReady.connect(self._accept_duration_result)
        self._workerDecodeReady.connect(self._accept_decode_result)
        self._workerFailed.connect(self._accept_worker_failure)
        self._workerCancelled.connect(self._accept_worker_cancelled)

    @property
    def available(self) -> bool:
        return bool(_MINIAUDIO_AVAILABLE and self._executor is not None and not self._closed)

    @property
    def import_error(self) -> str:
        return _MINIAUDIO_IMPORT_ERROR

    def should_handle(self, path: str | Path | None) -> bool:
        return _ogg_fallback_required(path)

    def token_for(self, path: str | Path | None) -> str:
        return self._prepare_token(path)

    def duration_lookup(self, path: str | Path | None) -> tuple[str, int]:
        token = self._prepare_token(path)
        if not token:
            return "absent", -1
        if token in self._durations:
            duration = self._durations[token]
            return ("ready", duration) if duration >= 0 else ("unavailable", -1)
        if not self.available:
            return "unavailable", -1
        if token in self._info_futures or token in self._decode_futures:
            return "pending", -1
        return "absent", -1

    def request_duration(self, path: str | Path | None) -> str:
        token = self._prepare_token(path)
        source_path = str(path or "")
        if not token or token in self._durations:
            return token
        if not self.available:
            self._durations[token] = -1
            self.durationReady.emit(token, -1)
            return token
        if token in self._info_futures or token in self._decode_futures:
            return token
        future = self._executor.submit(self._duration_job, token, source_path)
        self._info_futures[token] = future
        future.add_done_callback(
            lambda completed, t=token, source=source_path: self._info_future_done(
                t, source, completed
            )
        )
        return token

    def decode_lookup(
        self,
        path: str | Path | None,
    ) -> tuple[str, str, int, str]:
        token = self._prepare_token(path)
        if not token:
            return "absent", "", -1, ""
        entry = self._cache.get(token)
        if entry is not None:
            if Path(entry.wav_path).is_file():
                self._cache.move_to_end(token)
                return "ready", entry.wav_path, entry.duration_ms, ""
            self._remove_cache_entry(token, unlink=False)
        if token in self._decode_failures:
            return "unavailable", "", -1, self._decode_failures[token]
        if not self.available:
            return "unavailable", "", -1, _miniaudio_dependency_message()
        if token in self._decode_futures:
            return "pending", "", -1, ""
        return "absent", "", -1, ""

    def request_decode(self, path: str | Path | None) -> str:
        token = self._prepare_token(path)
        source_path = str(path or "")
        if not token:
            return token
        state, _wav_path, _duration, _error = self.decode_lookup(path)
        if state in {"ready", "pending", "unavailable"}:
            return token
        if not self.available:
            return token

        info_future = self._info_futures.get(token)
        if info_future is not None and info_future.cancel():
            self._info_futures.pop(token, None)

        output_path = self._output_path(token)
        future = self._executor.submit(
            self._decode_job,
            token,
            source_path,
            str(output_path),
        )
        self._decode_futures[token] = future
        future.add_done_callback(
            lambda completed, t=token, source=source_path: self._decode_future_done(
                t, source, completed
            )
        )
        return token

    def cancel_unstarted(self, keep_tokens: set[str] | None = None) -> None:
        keep = set(keep_tokens or ())
        for operation, futures in (
            ("duration", self._info_futures),
            ("decode", self._decode_futures),
        ):
            for token, future in tuple(futures.items()):
                if token in keep:
                    continue
                if future.cancel():
                    futures.pop(token, None)
                    self._safe_emit(self._workerCancelled, (operation, token))

    def cache_stats(self) -> tuple[int, int]:
        return len(self._cache), self._cache_bytes

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.cancel_unstarted()
        if self._executor is not None:
            self._executor.shutdown(wait=False, cancel_futures=True)
            self._executor = None

    def _prepare_token(self, path: str | Path | None) -> str:
        token = _duration_cache_token(path)
        source_key = _normalized_path_key(path)
        if not token or not source_key:
            return ""
        previous = self._source_tokens.get(source_key)
        if previous and previous != token:
            self._invalidate_token(previous)
        self._source_tokens[source_key] = token
        return token

    def _invalidate_token(self, token: str) -> None:
        self._remove_cache_entry(token)
        self._durations.pop(token, None)
        self._decode_failures.pop(token, None)
        for futures in (self._info_futures, self._decode_futures):
            future = futures.get(token)
            if future is not None and future.cancel():
                futures.pop(token, None)

    def _ensure_temp_dir(self) -> Path:
        if self._temp_dir is None:
            self._temp_dir = Path(tempfile.mkdtemp(prefix="openxcom_ogg_cache_"))
            atexit.register(shutil.rmtree, self._temp_dir, True)
        return self._temp_dir

    def _output_path(self, token: str) -> Path:
        digest = hashlib.sha256(token.encode("utf-8", errors="replace")).hexdigest()[:24]
        return self._ensure_temp_dir() / f"{digest}.wav"

    @staticmethod
    def _duration_ms(sound_info: object) -> int:
        try:
            duration = float(getattr(sound_info, "duration", 0.0) or 0.0)
        except Exception:
            duration = 0.0
        if duration <= 0:
            try:
                frames = int(getattr(sound_info, "num_frames", 0) or 0)
                sample_rate = int(getattr(sound_info, "sample_rate", 0) or 0)
                duration = frames / sample_rate if frames > 0 and sample_rate > 0 else 0.0
            except Exception:
                duration = 0.0
        return max(0, int(round(duration * 1000.0)))

    @classmethod
    def _duration_job(cls, token: str, source_path: str) -> tuple[str, str, int]:
        if _miniaudio is None:
            raise RuntimeError(_miniaudio_dependency_message())
        info = _miniaudio.vorbis_get_file_info(source_path)
        return token, source_path, cls._duration_ms(info)

    @classmethod
    def _decode_job(
        cls,
        token: str,
        source_path: str,
        output_path: str,
    ) -> tuple[str, str, str, int, int]:
        if _miniaudio is None:
            raise RuntimeError(_miniaudio_dependency_message())
        destination = Path(output_path)
        partial = destination.with_suffix(".partial.wav")
        try:
            partial.unlink(missing_ok=True)
            decoded = _miniaudio.vorbis_read_file(source_path)
            _miniaudio.wav_write_file(str(partial), decoded)
            os.replace(partial, destination)
            size = int(destination.stat().st_size)
            return token, source_path, str(destination), cls._duration_ms(decoded), size
        except Exception:
            try:
                partial.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def _info_future_done(self, token: str, source_path: str, future: Future) -> None:
        if future.cancelled():
            self._safe_emit(self._workerCancelled, ("duration", token))
            return
        try:
            self._safe_emit(self._workerDurationReady, future.result())
        except Exception as exc:
            self._safe_emit(
                self._workerFailed,
                (token, source_path, "duration", repr(exc)),
            )

    def _decode_future_done(self, token: str, source_path: str, future: Future) -> None:
        if future.cancelled():
            self._safe_emit(self._workerCancelled, ("decode", token))
            return
        try:
            self._safe_emit(self._workerDecodeReady, future.result())
        except Exception as exc:
            self._safe_emit(
                self._workerFailed,
                (token, source_path, "decode", repr(exc)),
            )

    @staticmethod
    def _safe_emit(signal, payload: object) -> None:
        try:
            signal.emit(payload)
        except RuntimeError:
            pass

    def _token_is_current(self, token: str, source_path: str) -> bool:
        source_key = _normalized_path_key(source_path)
        return bool(source_key and self._source_tokens.get(source_key) == token)

    def _accept_duration_result(self, payload: object) -> None:
        token, source_path, duration_ms = payload
        self._info_futures.pop(token, None)
        if self._closed or not self._token_is_current(token, source_path):
            return
        duration = max(-1, int(duration_ms))
        self._durations[token] = duration
        self.durationReady.emit(token, duration)

    def _accept_decode_result(self, payload: object) -> None:
        token, source_path, wav_path, duration_ms, byte_size = payload
        self._decode_futures.pop(token, None)
        if self._closed or not self._token_is_current(token, source_path):
            try:
                Path(wav_path).unlink(missing_ok=True)
            except Exception:
                pass
            return
        entry = _OggCacheEntry(
            source_path=str(source_path),
            wav_path=str(wav_path),
            duration_ms=max(0, int(duration_ms)),
            byte_size=max(0, int(byte_size)),
        )
        old = self._cache.pop(token, None)
        if old is not None:
            self._cache_bytes -= old.byte_size
            if old.wav_path != entry.wav_path:
                try:
                    Path(old.wav_path).unlink(missing_ok=True)
                except Exception:
                    pass
        self._cache[token] = entry
        self._cache_bytes += entry.byte_size
        self._durations[token] = entry.duration_ms
        self._decode_failures.pop(token, None)
        self._evict_cache()
        self.durationReady.emit(token, entry.duration_ms)
        self.decodeReady.emit(token, entry.source_path, entry.wav_path, entry.duration_ms)

    def _accept_worker_failure(self, payload: object) -> None:
        token, source_path, operation, detail = payload
        if operation == "duration":
            self._info_futures.pop(token, None)
        else:
            self._decode_futures.pop(token, None)
        if self._closed or not self._token_is_current(token, source_path):
            return
        if operation == "duration":
            self._durations[token] = -1
            self.durationReady.emit(token, -1)
        else:
            self._decode_failures[token] = str(detail)
        self.failed.emit(token, str(source_path), str(operation), str(detail))

    def _accept_worker_cancelled(self, payload: object) -> None:
        operation, token = payload
        if operation == "duration":
            self._info_futures.pop(token, None)
        else:
            self._decode_futures.pop(token, None)

    def _evict_cache(self) -> None:
        while self._cache and (
            len(self._cache) > self.MAX_FILES
            or (self._cache_bytes > self.MAX_BYTES and len(self._cache) > 1)
        ):
            token, _entry = next(iter(self._cache.items()))
            self._remove_cache_entry(token)

    def _remove_cache_entry(self, token: str, *, unlink: bool = True) -> None:
        entry = self._cache.pop(token, None)
        if entry is None:
            return
        self._cache_bytes = max(0, self._cache_bytes - entry.byte_size)
        if unlink:
            try:
                Path(entry.wav_path).unlink(missing_ok=True)
            except Exception:
                # Windows can keep a WAV open briefly after QMediaPlayer stops.
                # The process-level temporary directory cleanup remains the fallback.
                pass


class _SoundDurationProbe(QObject):
    """Asynchronously read durations without changing the playback player."""

    durationReady = Signal(str, int)

    def __init__(self, ogg_fallback: _OggFallbackManager, parent=None) -> None:
        super().__init__(parent)
        self._ogg_fallback = ogg_fallback
        self._cache: dict[str, int] = {}
        self._queue: list[tuple[str, str]] = []
        self._queued_tokens: set[str] = set()
        self._current_token = ""
        self._current_path = ""
        self._timeout = QTimer(self)
        self._timeout.setSingleShot(True)
        self._timeout.setInterval(5000)
        self._timeout.timeout.connect(self._on_timeout)
        if _MULTIMEDIA_AVAILABLE:
            self._player = QMediaPlayer(self)
            self._player.durationChanged.connect(self._on_duration_changed)
            self._player.mediaStatusChanged.connect(self._on_media_status_changed)
            self._player.errorOccurred.connect(self._on_error)
        else:
            self._player = None
        self._ogg_fallback.durationReady.connect(self._on_ogg_duration_ready)
        self._ogg_fallback.failed.connect(self._on_ogg_failed)

    def lookup(self, path: str | Path | None) -> tuple[str, int]:
        """Return (state, duration_ms): ready, pending, unavailable, or absent."""
        token = _duration_cache_token(path)
        if not token:
            return "absent", -1
        if token in self._cache:
            value = self._cache[token]
            return ("ready", value) if value >= 0 else ("unavailable", -1)
        if self._ogg_fallback.should_handle(path):
            state, duration = self._ogg_fallback.duration_lookup(path)
            if state == "ready":
                self._cache[token] = duration
                return "ready", duration
            if state == "unavailable":
                self._cache[token] = -1
                return "unavailable", -1
            if state == "absent":
                self._ogg_fallback.request_duration(path)
            return "pending", -1
        self.request(path)
        return "pending", -1

    def request(self, path: str | Path | None) -> None:
        token = _duration_cache_token(path)
        raw_path = str(path or "")
        if (
            not token
            or token in self._cache
            or token == self._current_token
            or token in self._queued_tokens
        ):
            return
        if self._ogg_fallback.should_handle(path):
            self._ogg_fallback.request_duration(path)
            return
        self._queue.append((token, raw_path))
        self._queued_tokens.add(token)
        self._start_next()

    def cancel_pending(self) -> None:
        self._queue.clear()
        self._queued_tokens.clear()
        self._timeout.stop()
        self._current_token = ""
        self._current_path = ""
        if self._player is not None:
            self._player.setSource(QUrl())

    def _start_next(self) -> None:
        if self._player is None or self._current_token or not self._queue:
            return
        token, path = self._queue.pop(0)
        self._queued_tokens.discard(token)
        self._current_token = token
        self._current_path = path
        self._timeout.start()
        self._player.setSource(QUrl.fromLocalFile(path))
        duration = int(self._player.duration() or 0)
        if duration > 0:
            self._finish(duration)

    def _source_matches_current(self) -> bool:
        if self._player is None or not self._current_path:
            return False
        try:
            return _normalized_path_key(self._player.source().toLocalFile()) == _normalized_path_key(self._current_path)
        except Exception:
            return False

    def _on_duration_changed(self, duration: int) -> None:
        if self._current_token and self._source_matches_current() and int(duration) > 0:
            self._finish(int(duration))

    def _on_media_status_changed(self, status) -> None:
        if not self._current_token or not self._source_matches_current() or self._player is None:
            return
        if status == QMediaPlayer.MediaStatus.InvalidMedia:
            detail = self._player.errorString() if self._player is not None else ""
            _LOG.warning(
                "%s AUDIO_DURATION invalid_media source=%s error=%s",
                UNIT_SOUNDS_PLAYER_PATCH_VERSION,
                _normalized_path_key(self._current_path),
                _media_failure_message(self._current_path, detail),
            )
            self._finish(-1)
            return
        if status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
            QMediaPlayer.MediaStatus.EndOfMedia,
        ):
            duration = int(self._player.duration() or 0)
            if duration > 0:
                self._finish(duration)

    def _on_error(self, *_args) -> None:
        if self._current_token:
            detail = self._player.errorString() if self._player is not None else ""
            _LOG.warning(
                "%s AUDIO_DURATION error source=%s error=%s",
                UNIT_SOUNDS_PLAYER_PATCH_VERSION,
                _normalized_path_key(self._current_path),
                _media_failure_message(self._current_path, detail),
            )
            self._finish(-1)

    def _on_timeout(self) -> None:
        if not self._current_token:
            return
        duration = int(self._player.duration() or 0) if self._player is not None else 0
        self._finish(duration if duration > 0 else -1)

    def _finish(self, duration_ms: int) -> None:
        token = self._current_token
        if not token:
            return
        self._timeout.stop()
        self._cache[token] = max(-1, int(duration_ms))
        self._current_token = ""
        self._current_path = ""
        self.durationReady.emit(token, self._cache[token])
        QTimer.singleShot(0, self._start_next)

    def _on_ogg_duration_ready(self, token: str, duration_ms: int) -> None:
        self._cache[token] = max(-1, int(duration_ms))
        self.durationReady.emit(token, self._cache[token])

    def _on_ogg_failed(
        self,
        token: str,
        _source_path: str,
        operation: str,
        _detail: str,
    ) -> None:
        if operation != "duration":
            return
        self._cache[token] = -1
        self.durationReady.emit(token, -1)


class _SoundRow(QWidget):
    def __init__(self, category: str, owner: "UnitSoundsPlayer") -> None:
        super().__init__(owner)
        self.category = category
        self.owner = owner
        self.items: tuple[ResolvedUnitSound, ...] = ()
        self.index = 0
        lay = QHBoxLayout(self)
        lay.setContentsMargins(2, 1, 2, 1)
        lay.setSpacing(3)
        self.category_label = QLabel(category, self)
        label_width = max(self.category_label.fontMetrics().horizontalAdvance(name)
                          for name in owner._category_names) + 6
        self.category_label.setFixedWidth(label_width)
        self.category_label.setToolTip(category)
        self.category_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.prev_btn = QPushButton("◀", self)
        self.prev_btn.setFixedWidth(24)
        self.pos_label = QLabel("0 / 0", self)
        self.pos_label.setFixedWidth(42)
        self.pos_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.pos_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.next_btn = QPushButton("▶", self)
        self.next_btn.setFixedWidth(24)
        self.play_btn = QPushButton("Play", self)
        self.play_btn.setFixedWidth(52)
        self.advance_btn = QPushButton("▶|", self)
        self.advance_btn.setFixedWidth(28)
        self.advance_btn.setToolTip("Play current sound, then select the next")
        self.advance_btn.setAccessibleName("Play current sound, then select the next")
        self.retreat_btn = QPushButton("|◀", self)
        self.retreat_btn.setFixedWidth(28)
        self.retreat_btn.setToolTip("Play current sound, then select the previous")
        self.retreat_btn.setAccessibleName(self.retreat_btn.toolTip())
        self.stop_btn = QPushButton("Stop", self)
        self.stop_btn.setFixedWidth(46)
        self.ref_label = QLabel("", self)
        self.ref_label.hide()
        self.ref_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        from .scrolling_label import ScrollingLabel
        self.file_label = ScrollingLabel("", self)
        self.file_label.setMinimumWidth(120)
        self.file_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        for widget in (
            self.category_label,
            self.prev_btn,
            self.pos_label,
            self.next_btn,
            self.play_btn,
            self.retreat_btn,
            self.advance_btn,
            self.stop_btn,
            self.file_label,
        ):
            lay.addWidget(widget)
        lay.setStretch(lay.indexOf(self.file_label),1)
        self.file_label.setMaximumWidth(16777215)
        self.prev_btn.clicked.connect(lambda: self.cycle(-1))
        self.next_btn.clicked.connect(lambda: self.cycle(1))
        self.play_btn.clicked.connect(lambda: self.owner.play_or_pause(self))
        self.retreat_btn.clicked.connect(lambda: self.owner.play_and_advance(self, -1))
        self.retreat_btn.setEnabled(False)
        self.advance_btn.clicked.connect(lambda: self.owner.play_and_advance(self))
        for label in (self.ref_label, self.file_label):
            label.setContextMenuPolicy(Qt.CustomContextMenu)
            label.customContextMenuRequested.connect(
                lambda pos, widget=label: self.owner.sound_context_menu(self).exec(widget.mapToGlobal(pos)))
        self.stop_btn.clicked.connect(lambda: self.owner.stop())
        self.hide()

    def current(self) -> ResolvedUnitSound | None:
        if not self.items:
            return None
        return self.items[self.index]

    def set_items(
        self,
        items: tuple[ResolvedUnitSound, ...],
        *,
        preserve_identity: tuple[str, ...] = (),
    ) -> None:
        self.items = items
        self.index = 0
        if preserve_identity:
            for item_index, item in enumerate(items):
                if _sound_identity(item) == preserve_identity:
                    self.index = item_index
                    break
        self._refresh()
        self.setVisible(bool(items))

    def select_source_key(self, source_key: str) -> bool:
        if not source_key:
            return False
        for item_index, item in enumerate(self.items):
            if _normalized_path_key(item.path) == source_key:
                self.index = item_index
                self._refresh()
                return True
        return False

    def cycle(self, delta: int) -> None:
        if len(self.items) < 2:
            return
        self.owner.stop()
        self.index = (self.index + delta) % len(self.items)
        self._refresh()

    def _refresh(self) -> None:
        count = len(self.items)
        self.pos_label.setText(f"{self.index + 1 if count else 0} / {count}")
        self.prev_btn.setEnabled(count > 1)
        self.next_btn.setEnabled(count > 1)
        item = self.current()
        if item is None:
            self.ref_label.clear()
            self.file_label.clear()
            self.play_btn.setEnabled(False)
            self.advance_btn.setEnabled(False);self.retreat_btn.setEnabled(False)
            return
        self.ref_label.setText("Index: "+item.reference_text)
        from ..model.native_assets import asset_label,asset_source
        file_text = asset_label(item.path) if item.path else item.filename or item.status or "Unresolved"
        if item.filename and item.path:
            file_text = f"{file_text} — {self.owner.duration_text(item)}"
            if item.source_label:
                file_text = f"{file_text} — {item.source_label}"
        elif not item.path and item.source_label:
            location = item.location_status or "file location unavailable"
            if location == "sound file location unavailable":
                location = "file location unavailable"
            file_text = f"{item.source_label} sound — {location}"
        self.file_label.setText(file_text)
        tip_lines = ["Index/reference: "+item.reference_text]
        if item.source_label:
            tip_lines.append(f"Source: {item.source_label}")
        if item.path:
            tip_lines.append(f"Original source: {asset_source(item.path)}")
            tip_lines.append(f"Playback/cache location: {item.path}")
        elif item.location_status:
            tip_lines.append(f"Location: {item.location_status}")
        if item.source_path:
            tip_lines.append(f"Ruleset source: {item.source_path}")
        if item.status:
            tip_lines.append(f"Status: {item.status}")
        tip = "\n".join(tip_lines)
        self.ref_label.setToolTip(tip)
        self.file_label.setToolTip(tip)
        self.play_btn.setEnabled(bool(item.playable and _MULTIMEDIA_AVAILABLE))
        self.advance_btn.setEnabled(self.play_btn.isEnabled());self.retreat_btn.setEnabled(self.play_btn.isEnabled())
        self.stop_btn.setEnabled(_MULTIMEDIA_AVAILABLE)


class UnitSoundsPlayer(QFrame):
    """Compact, lazily played Move/Aggro/Death sound panel."""

    def __init__(self, parent=None, *, categories=("Move","Aggro","Death"), resolver=unit_sounds_for_row) -> None:
        super().__init__(parent)
        self._sound_resolver=resolver
        self._category_names=tuple(categories)
        self._advance_request=None
        self.setObjectName("unitSoundsPlayer")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setStyleSheet(
            "QFrame#unitSoundsPlayer { background:#1e1e2e; color:#cdd6f4; "
            "border:1px solid #6c7086; }"
            "QFrame#unitSoundsPlayer QLabel { color:#cdd6f4; background:transparent; }"
            "QFrame#unitSoundsPlayer QPushButton { color:#f2f2f2; background:#313244; "
            "border:1px solid #6c7086; padding:2px 4px; }"
            "QFrame#unitSoundsPlayer QPushButton:disabled { color:#777986; background:#1e1e2e; }"
            "QFrame#unitSoundsPlayer QPushButton:pressed { background:#45475a; }"
            "QFrame#unitSoundsPlayer QSlider::groove:horizontal { height:4px; background:#45475a; }"
            "QFrame#unitSoundsPlayer QSlider::handle:horizontal { width:10px; margin:-4px 0; "
            "background:#cdd6f4; border:1px solid #6c7086; }"
        )
        self._active_row: _SoundRow | None = None
        self._pending_row: _SoundRow | None = None
        self._pending_source_key = ""
        self._pending_original_path = ""
        self._decoding_source_key = ""
        self._current_original_path = ""
        self._current_logical_source_key = ""
        self._current_playback_path = ""
        self._using_ogg_fallback = False
        self._resolved_signature: tuple[tuple[str, tuple[tuple[str, ...], ...]], ...] = ()
        self._source_ready_key = ''
        self._source_settle = QTimer(self);self._source_settle.setSingleShot(True);self._source_settle.setInterval(80)
        self._source_settle.timeout.connect(self._source_settled)
        self._volume = 70
        self._duration_probing_enabled = False
        self._ogg_fallback = _OggFallbackManager(self)
        self._ogg_fallback.decodeReady.connect(self._on_ogg_decode_ready)
        self._ogg_fallback.failed.connect(self._on_ogg_fallback_failed)
        self._duration_probe = _SoundDurationProbe(self._ogg_fallback, self)
        self._duration_probe.durationReady.connect(self._on_duration_ready)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(3, 3, 3, 3)
        outer.setSpacing(2)
        volume_row = QWidget(self)
        volume_lay = QHBoxLayout(volume_row)
        volume_lay.setContentsMargins(0, 0, 0, 0)
        volume_lay.setSpacing(4)
        volume_lay.addWidget(QLabel("Volume", volume_row))
        self.volume_slider = QSlider(Qt.Orientation.Horizontal, volume_row)
        self.volume_slider.setRange(0, 100)
        self.volume_slider.setValue(self._volume)
        self.volume_slider.setFixedWidth(150)
        self.volume_value = QLabel(f"{self._volume}%", volume_row)
        self.volume_value.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.volume_value.setFixedWidth(38)
        volume_lay.addWidget(self.volume_slider)
        volume_lay.addWidget(self.volume_value)
        volume_lay.addStretch(1)
        outer.addWidget(volume_row)

        self.rows = {name: _SoundRow(name, self) for name in self._category_names}
        for row in self.rows.values():
            outer.addWidget(row)
        self.status_label = QLabel("", self)
        self.status_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard)
        self.status_label.setWordWrap(True)
        outer.addWidget(self.status_label)

        if _MULTIMEDIA_AVAILABLE:
            self.media_devices = QMediaDevices(self)
            self.audio_output = QAudioOutput(self)
            self.player = QMediaPlayer(self)
            self.player.setAudioOutput(self.audio_output)
            self.audio_output.setVolume(self._volume / 100.0)
            self.player.playbackStateChanged.connect(self._on_playback_state_changed)
            self.player.mediaStatusChanged.connect(self._on_media_status_changed)
            self.player.errorOccurred.connect(self._on_error)
            self.media_devices.audioOutputsChanged.connect(self._refresh_default_audio_output)
            self._refresh_default_audio_output()
        else:
            self.media_devices = None
            self.audio_output = None
            self.player = None
            detail = f" ({_MULTIMEDIA_IMPORT_ERROR})" if _MULTIMEDIA_IMPORT_ERROR else ""
            self.status_label.setText(
                "Qt Multimedia is unavailable; sound references can be inspected but not played."
                + detail
            )
        self.volume_slider.valueChanged.connect(self._set_volume)
        capabilities = _media_capabilities(refresh=True)
        plugin_names = "|".join(
            Path(str(value)).name for value in capabilities.get("plugin_candidates", ())
        ) or "none"
        self._trace(
            "multimedia_config",
            media_backend=capabilities.get("requested_backend", ""),
            media_backend_defaulted=_QT_MEDIA_BACKEND_DEFAULTED,
            experimental_codecs=os.environ.get("QT_ENABLE_EXPERIMENTAL_CODECS", ""),
            experimental_codecs_defaulted=_QT_EXPERIMENTAL_CODECS_DEFAULTED,
            multimedia_available=_MULTIMEDIA_AVAILABLE,
            ogg_fallback_available=self._ogg_fallback.available,
            miniaudio_version=(
                getattr(_miniaudio, "__version__", "available")
                if _MINIAUDIO_AVAILABLE
                else "unavailable"
            ),
            miniaudio_error=_MINIAUDIO_IMPORT_ERROR,
        )
        self._trace(
            "multimedia_capabilities",
            ffmpeg_runtime_state=capabilities.get("ffmpeg_runtime_state", ""),
            capability_query="ok" if capabilities.get("query_ok") else "failed",
            ogg_decode=capabilities.get("ogg_supported", False),
            vorbis_decode=capabilities.get("vorbis_supported", False),
            ogg_vorbis_decode=capabilities.get("ogg_vorbis_supported", False),
            file_formats=",".join(capabilities.get("file_formats", ())) or "none",
            audio_codecs=",".join(capabilities.get("audio_codecs", ())) or "none",
            ffmpeg_plugins=plugin_names,
            capability_error=capabilities.get("query_error", ""),
        )

    def set_unit(self, row: Mapping[str, Any] | None, index: CosmeticsIndex | None) -> None:
        resolved = self._sound_resolver(index, row)
        new_signature = self._signature_for_resolved(resolved)

        # Visuals can refresh the same selected unit for layout/language reasons.
        # Do not stop or rebuild the player when the effective sound set did not
        # change; doing so used to interrupt a clip immediately after Play.
        if new_signature == self._resolved_signature:
            self._request_visible_durations()
            self._update_empty_status()
            return

        # Discard metadata work for the previous unit; cached completed
        # durations remain available, while the new visible rows are queued
        # below.  This never touches the separate playback player.
        self._advance_request = None
        self._duration_probe.cancel_pending()
        selected_identities = {
            name: _sound_identity(sound_row.current())
            for name, sound_row in self.rows.items()
        }
        active_source_key = self._pending_source_key or self._current_source_key()
        previous_active_category = self._active_row.category if self._active_row is not None else ""

        for name, sound_row in self.rows.items():
            sound_row.set_items(
                resolved.get(name, ()),
                preserve_identity=selected_identities.get(name, ()),
            )

        retained_row: _SoundRow | None = None
        if active_source_key:
            preferred = self.rows.get(previous_active_category)
            ordered_rows = ([preferred] if preferred is not None else []) + [
                sound_row for sound_row in self.rows.values() if sound_row is not preferred
            ]
            for sound_row in ordered_rows:
                if sound_row.select_source_key(active_source_key):
                    retained_row = sound_row
                    break

        if retained_row is not None:
            self._active_row = retained_row
            if self._pending_source_key:
                self._pending_row = retained_row
            self._trace("unit_refresh_retained_source", source=active_source_key)
        else:
            self._stop("unit_changed", clear_active=True)

        self._resolved_signature = new_signature
        self._ogg_fallback.cancel_unstarted(self._visible_ogg_tokens())
        self._request_visible_durations()
        self._update_empty_status()
        self._sync_play_button()

    def clear(self) -> None:
        self._stop("clear", clear_active=True)
        self._duration_probe.cancel_pending()
        self._ogg_fallback.cancel_unstarted()
        self._resolved_signature = ()
        for sound_row in self.rows.values():
            sound_row.set_items(())
        self._update_empty_status()

    def _signature_for_resolved(
        self,
        resolved: Mapping[str, tuple[ResolvedUnitSound, ...]],
    ) -> tuple[tuple[str, tuple[tuple[str, ...], ...]], ...]:
        return tuple(
            (name, tuple(_sound_identity(item) for item in resolved.get(name, ())))
            for name in self.rows
        )

    def set_panel_active(self, active: bool) -> None:
        self._duration_probing_enabled = bool(active)
        if self._duration_probing_enabled:
            self._request_visible_durations()
        else:
            self._duration_probe.cancel_pending()
            keep = {
                self._ogg_fallback.token_for(self._pending_original_path)
            } if self._pending_source_key and self._pending_original_path else set()
            keep.discard("")
            self._ogg_fallback.cancel_unstarted(keep)

    def duration_text(self, item: ResolvedUnitSound | None) -> str:
        if item is None or not item.path or not self._duration_probing_enabled:
            return "— ms"
        if self._pending_source_key or (self.player is not None and self.player.playbackState()==QMediaPlayer.PlaybackState.PlayingState):
            cached=self._duration_probe._cache.get(_duration_cache_token(item.path),-1)
            return f'{cached} ms' if cached>0 else '— ms'
        state, duration = self._duration_probe.lookup(item.path)
        if state == "ready":
            return f"{duration} ms"
        if state == "pending":
            return "… ms"
        return "— ms"

    def _request_visible_durations(self) -> None:
        if not self._duration_probing_enabled:
            return
        if self._pending_source_key or (self.player is not None and self.player.playbackState()==QMediaPlayer.PlaybackState.PlayingState):return
        for sound_row in self.rows.values():
            for item in sound_row.items:
                if item.path and item.playable:
                    self._duration_probe.request(item.path)
        for sound_row in self.rows.values():
            sound_row._refresh()

    def _on_duration_ready(self, _token: str, _duration_ms: int) -> None:
        # Refresh only labels; never touch the playback player's source/state.
        for sound_row in self.rows.values():
            sound_row._refresh()

    def _set_volume(self, value: int) -> None:
        self._volume = int(value)
        self.volume_value.setText(f"{self._volume}%")
        if self.audio_output is not None:
            self.audio_output.setVolume(self._volume / 100.0)

    def sound_context_menu(self, row: _SoundRow) -> QMenu:
        from .provenance_legend import SourceHunk, open_source_hunk
        menu = QMenu(self)
        item = row.current()
        hunk = getattr(item, "source_hunk", None)
        action = menu.addAction("Go to sound index definition" + (
            f" — {Path(hunk[0]).name}, line {hunk[1]+1}" if hunk else ""))
        action.setEnabled(bool(hunk and Path(hunk[0]).is_file()))
        if hunk:
            action.triggered.connect(lambda: open_source_hunk(SourceHunk(*hunk), self))
        path = Path(item.path) if item and item.path else None
        exists = bool(path and path.is_file())
        folder = menu.addAction("Open containing folder" + (f" — {path.name}" if path else ""))
        folder.setEnabled(exists)
        if exists:
            folder.triggered.connect(lambda: self._open_sound_folder(path))
        file_action = menu.addAction("Open sound file" + (f" — {path.name}" if path else ""))
        file_action.setEnabled(exists)
        if exists:
            file_action.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))))
        return menu

    @staticmethod
    def _open_sound_folder(path: Path) -> None:
        if os.name == "nt":
            import subprocess
            subprocess.Popen(["explorer.exe", "/select,", str(path)], close_fds=True,
                             creationflags=subprocess.CREATE_NO_WINDOW)
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def play_and_advance(self, row: _SoundRow, direction: int = 1) -> None:
        item = row.current()
        if self.player is None or item is None or not item.playable or not item.path:
            return
        request = self._advance_request
        if request and request[0] is row and _sound_identity(item) == request[1]:
            self.stop()
            row.cycle(direction)
            item = row.current()
            if item is None or not item.playable or not item.path:
                return
        else:
            self.stop()
        # Rewind even if this was a paused/current clip. Advance only after a
        # successful natural end of this exact selected item.
        self.player.setPosition(0)
        self.play_or_pause(row)
        self._advance_request = (row, _sound_identity(item), direction)

    def play_or_pause(self, row: _SoundRow) -> None:
        self._advance_request = None
        if self.player is None:
            return
        item = row.current()
        if item is None or not item.playable or not item.path:
            return

        requested_path = str(Path(item.path))
        requested_key = _normalized_path_key(requested_path)
        current_key = self._current_source_key()
        state = self.player.playbackState()

        if (
            requested_key
            and requested_key == current_key
            and self._active_row is row
            and state == QMediaPlayer.PlaybackState.PlayingState
        ):
            self._clear_pending()
            self.player.pause()
            self._trace("pause", source=requested_key)
            return

        self._active_row = row

        if requested_key and requested_key == current_key:
            # Paused/current media is already loaded. End-of-media needs an
            # explicit rewind on some Windows backends before replaying.
            if state == QMediaPlayer.PlaybackState.PausedState:
                self._clear_pending()
                self.player.play()
                self._trace("resume", source=requested_key)
                return
            if self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                self.player.setPosition(0)
            if self._media_is_ready(self.player.mediaStatus()) and self._source_ready_key==requested_key:
                self._clear_pending()
                self.player.play()
                self._trace("play_loaded", source=requested_key)
                return

            # The same source is still loading. Keep one pending play request
            # and let mediaStatusChanged start it when Qt reports readiness.
            self._pending_original_path = requested_path
            self._set_pending(row, requested_key, item.filename or requested_path)
            self._try_start_pending()
            return

        # A new source replaces any queued work for an older selection. Running
        # decodes are allowed to finish into the bounded cache, but cannot
        # auto-play once their pending request has been cleared.
        self._stop("source_change", clear_active=False)
        self._active_row = row
        if self._ogg_fallback.should_handle(requested_path):
            self._begin_ogg_fallback(row, item, requested_path, requested_key)
            return
        self._load_player_source(
            row,
            original_path=requested_path,
            playback_path=requested_path,
            label=item.filename or requested_path,
            using_ogg_fallback=False,
        )

    def _begin_ogg_fallback(
        self,
        row: _SoundRow,
        item: ResolvedUnitSound,
        requested_path: str,
        requested_key: str,
    ) -> None:
        state, wav_path, _duration_ms, error = self._ogg_fallback.decode_lookup(
            requested_path
        )
        label = item.filename or requested_path
        if state == "ready":
            self._trace("ogg_cache_hit", source=requested_key, playback=wav_path)
            self._load_player_source(
                row,
                original_path=requested_path,
                playback_path=wav_path,
                label=label,
                using_ogg_fallback=True,
            )
            return
        if state == "unavailable":
            message = error or _miniaudio_dependency_message()
            self._clear_pending()
            self.status_label.setText(message)
            self._trace(
                "ogg_fallback_unavailable",
                source=requested_key,
                error=message,
                warning=True,
            )
            self._sync_play_button()
            return

        token = self._ogg_fallback.token_for(requested_path)
        self._ogg_fallback.cancel_unstarted({token} if token else set())
        self._pending_original_path = requested_path
        self._set_pending(row, requested_key, label, phase="Decoding")
        self._decoding_source_key = requested_key
        self._ogg_fallback.request_decode(requested_path)
        self._trace("ogg_decode_requested", source=requested_key, token=token)

    def _load_player_source(
        self,
        row: _SoundRow,
        *,
        original_path: str,
        playback_path: str,
        label: str,
        using_ogg_fallback: bool,
    ) -> None:
        original_key = _normalized_path_key(original_path)
        self._decoding_source_key = ""
        self._current_original_path = original_path
        self._current_logical_source_key = original_key
        self._current_playback_path = playback_path
        self._using_ogg_fallback = bool(using_ogg_fallback)
        self._pending_original_path = original_path
        self._set_pending(row, original_key, label)
        self._trace(
            "set_source",
            source=original_key,
            playback=_normalized_path_key(playback_path),
            ogg_fallback=using_ogg_fallback,
        )
        self._source_ready_key = ''
        self._source_settle.stop()
        self._duration_probe.cancel_pending()
        self.player.setSource(QUrl.fromLocalFile(playback_path))
        self._try_start_pending()

    def stop(self) -> None:
        self._stop("user")

    def invalidate_assets(self, paths) -> None:
        """An explicit disk refresh must unload a replaced current sound."""
        wanted={_normalized_path_key(path) for path in paths}
        if _normalized_path_key(self._current_source_path()) in wanted:
            self._stop('explicit_reload',clear_active=True)
            if self.player is not None:self.player.setSource(QUrl())
            self._current_original_path='';self._current_logical_source_key=''
            self._current_playback_path='';self._source_ready_key=''
        self._resolved_signature=()
        self._duration_probe.cancel_pending()

    def _stop(self, reason: str, *, clear_active: bool = False) -> None:
        self._source_settle.stop()
        self._advance_request = None
        had_activity = bool(
            self._pending_source_key
            or (
                self.player is not None
                and self.player.playbackState() != QMediaPlayer.PlaybackState.StoppedState
            )
        )
        source_key = self._current_source_key() or self._pending_source_key
        self._clear_pending()
        self._ogg_fallback.cancel_unstarted()
        if self.player is not None:
            self.player.stop()
        if clear_active:
            self._active_row = None
        if had_activity:
            self._trace("stop", reason=reason, source=source_key)
        self._sync_play_button()

    def _set_pending(
        self,
        row: _SoundRow,
        source_key: str,
        label: str,
        *,
        phase: str = "Loading",
    ) -> None:
        self._pending_row = row
        self._pending_source_key = source_key
        self.status_label.setText(f"{phase} {label}…")
        self._sync_play_button()

    def _clear_pending(self) -> None:
        self._source_settle.stop()
        self._pending_row = None
        self._pending_source_key = ""
        self._pending_original_path = ""
        self._decoding_source_key = ""

    def _player_source_path(self) -> str:
        if self.player is None:
            return ""
        try:
            return str(self.player.source().toLocalFile() or "")
        except Exception:
            return ""

    def _current_source_path(self) -> str:
        return self._current_original_path or self._player_source_path()

    def _current_source_key(self) -> str:
        return self._current_logical_source_key or _normalized_path_key(
            self._player_source_path()
        )

    def _media_is_ready(self, status) -> bool:
        if self.player is None:
            return False
        return status in (
            QMediaPlayer.MediaStatus.LoadedMedia,
            QMediaPlayer.MediaStatus.BufferedMedia,
        )

    def _source_settled(self) -> None:
        if not self._pending_source_key:return
        self._source_ready_key=self._pending_source_key
        self._try_start_pending()

    def _try_start_pending(self) -> bool:
        if self.player is None or not self._pending_source_key:
            return False
        if self._current_source_key() != self._pending_source_key:
            return False
        status = self.player.mediaStatus()
        if not self._media_is_ready(status):
            self._source_settle.stop()
            self._source_ready_key=''
            return False

        if self._source_ready_key != self._pending_source_key:
            if not self._source_settle.isActive():self._source_settle.start()
            return False
        self._duration_probe.cancel_pending()
        source_key = self._pending_source_key
        pending_row = self._pending_row
        self._clear_pending()
        if pending_row is not None:
            self._active_row = pending_row
        self.status_label.clear()
        self.player.play()
        self._trace("play_after_load", source=source_key, status=self._enum_name(status))
        self._sync_play_button()
        return True

    def _on_media_status_changed(self, status) -> None:
        self._trace(
            "media_status",
            status=self._enum_name(status),
            source=self._current_source_key(),
            pending=self._pending_source_key,
            debug=True,
        )
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            request, self._advance_request = self._advance_request, None
            if request:
                row, identity, direction = request
                if row is self._active_row and _sound_identity(row.current()) == identity:
                    row.cycle(direction)
            self._sync_play_button()
            return
        if status == QMediaPlayer.MediaStatus.InvalidMedia:
            self._advance_request = None
            if self._decoding_source_key:
                self._trace(
                    "stale_media_error_ignored",
                    source=self._current_source_key(),
                    decoding=self._decoding_source_key,
                    debug=True,
                )
                return
            source_path = self._current_source_path()
            if self._using_ogg_fallback:
                error_message = _ogg_fallback_failure_message(
                    source_path, self.player.errorString()
                )
            else:
                error_message = _media_failure_message(source_path, self.player.errorString())
            self._clear_pending()
            self.status_label.setText(error_message)
            self._trace(
                "invalid_media",
                error=error_message,
                source=_normalized_path_key(source_path),
                warning=True,
            )
            self._sync_play_button()
            return
        self._try_start_pending()

    def _on_ogg_decode_ready(
        self,
        _token: str,
        source_path: str,
        wav_path: str,
        duration_ms: int,
    ) -> None:
        source_key = _normalized_path_key(source_path)
        if source_key != self._pending_source_key or self._pending_row is None:
            self._trace(
                "ogg_decode_cached",
                source=source_key,
                duration_ms=duration_ms,
                debug=True,
            )
            return
        row = self._pending_row
        item = row.current()
        label = (item.filename if item is not None else "") or Path(source_path).name
        self._trace(
            "ogg_decode_ready",
            source=source_key,
            playback=_normalized_path_key(wav_path),
            duration_ms=duration_ms,
        )
        self._load_player_source(
            row,
            original_path=source_path,
            playback_path=wav_path,
            label=label,
            using_ogg_fallback=True,
        )

    def _on_ogg_fallback_failed(
        self,
        _token: str,
        source_path: str,
        operation: str,
        detail: str,
    ) -> None:
        source_key = _normalized_path_key(source_path)
        message = _ogg_fallback_failure_message(source_path, detail)
        self._trace(
            "ogg_fallback_failed",
            operation=operation,
            source=source_key,
            error=message,
            warning=operation == "decode",
            debug=operation != "decode",
        )
        if operation != "decode" or source_key != self._pending_source_key:
            return
        self._clear_pending()
        self.status_label.setText(message)
        self._sync_play_button()

    def _visible_ogg_tokens(self) -> set[str]:
        tokens: set[str] = set()
        for sound_row in self.rows.values():
            for item in sound_row.items:
                if item.path and self._ogg_fallback.should_handle(item.path):
                    token = self._ogg_fallback.token_for(item.path)
                    if token:
                        tokens.add(token)
        if self._pending_source_key and self._pending_original_path:
            token = self._ogg_fallback.token_for(self._pending_original_path)
            if token:
                tokens.add(token)
        return tokens

    def closeEvent(self, event) -> None:
        self._duration_probe.cancel_pending()
        self._ogg_fallback.close()
        super().closeEvent(event)

    def _on_playback_state_changed(self, state) -> None:
        self._trace(
            "playback_state",
            state=self._enum_name(state),
            source=self._current_source_key(),
            debug=True,
        )
        self._sync_play_button()

    def _sync_play_button(self, *_args) -> None:
        playing = bool(
            self.player is not None
            and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        )
        for row in self.rows.values():
            loading = bool(self._pending_source_key and row is self._pending_row)
            row.play_btn.setText(
                "Loading" if loading else "Pause" if playing and row is self._active_row else "Play"
            )
            item = row.current()
            row.play_btn.setEnabled(
                bool(item is not None and item.playable and _MULTIMEDIA_AVAILABLE and not loading)
            )
            row.advance_btn.setEnabled(row.play_btn.isEnabled());row.retreat_btn.setEnabled(row.play_btn.isEnabled())

    def _refresh_default_audio_output(self) -> None:
        if self.audio_output is None or QMediaDevices is None:
            return
        try:
            default_device = QMediaDevices.defaultAudioOutput()
            if default_device.isNull():
                self.status_label.setText("No audio output device is available.")
                self.volume_slider.setToolTip("No audio output device is available.")
                self._trace("audio_output_missing")
                return
            current_device = self.audio_output.device()
            current_key = self._device_key(current_device)
            default_key = self._device_key(default_device)
            if current_key != default_key:
                self.audio_output.setDevice(default_device)
                self._trace(
                    "audio_output_changed",
                    device=default_device.description(),
                    device_id=default_key,
                )
            self.volume_slider.setToolTip(f"Audio output: {default_device.description()}")
            if self.status_label.text() == "No audio output device is available.":
                self.status_label.clear()
        except Exception as exc:
            self._trace("audio_output_refresh_failed", error=repr(exc))

    def _device_key(self, device) -> str:
        try:
            raw_id = device.id()
            try:
                return bytes(raw_id).hex()
            except Exception:
                return str(raw_id)
        except Exception:
            try:
                return str(device.description())
            except Exception:
                return ""

    def _update_empty_status(self) -> None:
        if not _MULTIMEDIA_AVAILABLE:
            return
        has_any = any(sound_row.items for sound_row in self.rows.values())
        if not has_any:
            self.status_label.setText("No sounds resolved for this entry.")
        elif self.status_label.text() == "No sounds resolved for this entry.":
            self.status_label.clear()

    def _on_error(self, _error, message: str = "") -> None:
        self._advance_request = None
        if self._decoding_source_key:
            self._trace(
                "stale_player_error_ignored",
                source=self._current_source_key(),
                decoding=self._decoding_source_key,
                debug=True,
            )
            return
        source_path = self._current_source_path()
        detail = message or (
            self.player.errorString() if self.player is not None else ""
        )
        error_message = (
            _ogg_fallback_failure_message(source_path, detail)
            if self._using_ogg_fallback
            else _media_failure_message(source_path, detail)
        )
        self._clear_pending()
        self.status_label.setText(error_message)
        self._trace(
            "error",
            error=error_message,
            source=_normalized_path_key(source_path),
            warning=True,
        )
        self._sync_play_button()

    def _enum_name(self, value) -> str:
        return str(getattr(value, "name", value))

    def _trace(
        self,
        event: str,
        *,
        debug: bool = False,
        warning: bool = False,
        **fields: object,
    ) -> None:
        detail = " ".join(
            f"{key}={value!s}" for key, value in fields.items() if value not in (None, "")
        )
        message = f"{UNIT_SOUNDS_PLAYER_PATCH_VERSION} AUDIO_PLAYER {event}"
        if detail:
            message = f"{message} {detail}"
        if warning:
            _LOG.warning(message)
        elif debug:
            _LOG.debug(message)
        else:
            _LOG.info(message)
