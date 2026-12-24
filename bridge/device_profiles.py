"""Known Xiaomi speaker aliases and conservative capability metadata."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class DeviceProfile:
    canonical: str
    aliases: frozenset[str]
    native_tts: bool = True
    command_tts: bool = True


_PROFILES = (
    DeviceProfile("S12A", frozenset({"MDZ-25-DA", "S12", "S12A"})),
    DeviceProfile("LX04", frozenset({"LX04"}), command_tts=False),
    DeviceProfile("X10A", frozenset({"X10A"}), command_tts=False),
    DeviceProfile("L05B", frozenset({"L05B"}), command_tts=False),
    DeviceProfile("L05C", frozenset({"L05C"}), command_tts=False),
)


def profile_for(hardware: str) -> DeviceProfile:
    normalized = hardware.strip().upper()
    for profile in _PROFILES:
        if normalized in profile.aliases:
            return profile
    return DeviceProfile(normalized or "UNKNOWN", frozenset({normalized} if normalized else set()))


def hardware_aliases(hardware: str) -> frozenset[str]:
    return profile_for(hardware).aliases
