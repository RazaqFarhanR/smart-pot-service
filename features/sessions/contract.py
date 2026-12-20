"""Aturan murni validasi dan progres sesi."""
from __future__ import annotations


REPLAY_SAMPLES = 192
PREPARE_TIMEOUT_S = 60


def session_expiry(action: str, deadline: float, timeout_s: int, paired: bool,
                   edge_phase: bool) -> float:
    """Jaga peserta pasif selama fase rekannya tanpa memperpanjang perintah."""
    if paired and (action == "prepare" or (action == "start" and edge_phase)):
        return deadline + timeout_s
    return deadline


def expected_for(kind: str, attempts: int | None) -> int:
    return REPLAY_SAMPLES if kind == "replay" else int(attempts)


def command_config(kind: str, config: dict) -> dict:
    keys = ("gap_ms", "timeout_s") if kind == "replay" else ("attempts", "gap_ms", "timeout_s")
    return {key: config[key] for key in keys}


def expected_timing_scope(kind: str, architecture: str) -> str:
    if kind == "quick_snapshot":
        return "feature_to_estimate"
    return "inference_only" if architecture == "edge" else "publish_to_reply"


def is_paired_replay(kind: str, device_count: int) -> bool:
    return kind == "replay" and device_count == 2


def active_phase_allows(manifest: dict, architecture: str) -> bool:
    phase = manifest.get("phase")
    return phase is None or phase == architecture


def validate_result(
    event,
    *,
    expected: int,
    dataset_id: str | None,
    model_id: str | None,
    check_model: bool = True,
    architecture: str | None = None,
) -> None:
    if event.ordinal is None or event.ordinal < 0 or event.ordinal >= expected:
        raise ValueError("Hasil di luar sesi aktif")
    if event.kind == "replay":
        if event.sample_id is None or event.sample_id != event.ordinal:
            raise ValueError("Indeks sampel tidak sesuai urutan Replay")
        if event.dataset_id != dataset_id:
            raise ValueError("Dataset tidak cocok")
    if check_model and (not event.model_id or event.model_id != model_id):
        raise ValueError("Model tidak cocok")
    scope = getattr(event, "timing_scope", None)
    if scope is not None and architecture is not None and scope != expected_timing_scope(event.kind, architecture):
        raise ValueError("timing_scope tidak sesuai skenario dan arsitektur")


def progress_counts(rows: list[dict], expected: int | None) -> dict:
    received = len(rows)
    ok = sum(row.get("status") == "ok" for row in rows)
    return {"planned": expected, "received": received, "ok": ok,
            "failed": received - ok,
            "missing": None if expected is None else expected - received}
