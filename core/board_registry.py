from pathlib import Path
from typing import Literal

from pydantic import BaseModel

Architecture = Literal["edge", "cloud"]


class Board(BaseModel):
    board_id: int
    label: str
    architecture: Architecture


class Device(BaseModel):
    device_id: str
    board_id: int
    architecture: Architecture
    telemetry_topic: str | None


class BoardRegistry(BaseModel):
    boards: list[Board]
    devices: list[Device]

    def board_devices(self, board_id: int) -> tuple[Board, list[Device]]:
        board = next((b for b in self.boards if b.board_id == board_id), None)
        if board is None:
            raise LookupError("Papan tidak dikenal")
        devices = [d for d in self.devices if d.board_id == board_id]
        devices.sort(key=lambda d: d.telemetry_topic is None)
        if not devices:
            raise LookupError("Papan tidak memiliki identitas firmware")
        return board, devices

    def resolve(
        self, device_id: str, *, architecture: str | None = None, topic: str | None = None,
    ) -> Device:
        device = next((d for d in self.devices if d.device_id == device_id), None)
        if device is None:
            raise ValueError("Identitas firmware tidak terdaftar")
        board = next(b for b in self.boards if b.board_id == device.board_id)
        if device.architecture != board.architecture or (
            architecture is not None and architecture != device.architecture
        ) or (topic is not None and topic != device.telemetry_topic):
            raise ValueError("Identitas, peran atau topik papan tidak cocok")
        return device


def load_registry() -> BoardRegistry:
    path = Path(__file__).resolve().parents[1] / "board_registry.json"
    registry = BoardRegistry.model_validate_json(path.read_text(encoding="utf-8"))
    ids = {b.board_id for b in registry.boards}
    if len(ids) != len(registry.boards) or len({d.device_id for d in registry.devices}) != len(registry.devices):
        raise ValueError("ID papan atau firmware ganda")
    for device in registry.devices:
        if device.board_id not in ids:
            raise ValueError("Papan firmware tidak terdaftar")
        registry.resolve(device.device_id)
    topics = [d.telemetry_topic for d in registry.devices if d.telemetry_topic]
    if len(set(topics)) != len(topics):
        raise ValueError("Topik telemetri ganda")
    return registry
