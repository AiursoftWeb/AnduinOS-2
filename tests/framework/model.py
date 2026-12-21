"""Validated, declarative acceptance-test matrix."""

from __future__ import annotations

import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from .errors import ConfigurationError


class Architecture(str, Enum):
    AMD64 = "amd64"
    ARM64 = "arm64"


class Firmware(str, Enum):
    BIOS = "bios"
    UEFI_NO_SECURE_BOOT = "uefi-nosb"
    UEFI_SECURE_BOOT = "uefi-sb"
    UEFI_UNSUPPORTED = "uefi-unsupported"

    @property
    def is_uefi(self) -> bool:
        return self is not Firmware.BIOS

    @property
    def secure_boot(self) -> bool:
        return self is Firmware.UEFI_SECURE_BOOT


class Network(str, Enum):
    OFFLINE = "offline"
    ONLINE = "online"
    WIFI = "wifi"


class Filesystem(str, Enum):
    BTRFS = "btrfs"
    EXT4 = "ext4"


class SshPolicy(str, Enum):
    DISABLED = "disabled"
    ENABLED = "enabled"
    TOGGLE = "toggle"


class LiveMode(str, Enum):
    TEMPORARY = "temporary"
    PERSISTENT = "persistent"


class StorageMode(str, Enum):
    AUTOMATIC = "automatic"
    MANUAL_SMALL_DISK = "manual-small-disk"
    COEXISTENCE_SHARED_ESP = "coexistence-shared-esp"
    COEXISTENCE_SEPARATE_ESP = "coexistence-separate-esp"
    COEXISTENCE_EXT4_SHRINK = "coexistence-ext4-shrink"
    ALONGSIDE_WINDOWS = "alongside-windows"
    WINDOWS_BOOTNEXT = "windows-bootnext"

    @property
    def coexistence(self) -> bool:
        return self in (
            StorageMode.COEXISTENCE_SHARED_ESP,
            StorageMode.COEXISTENCE_SEPARATE_ESP,
            StorageMode.COEXISTENCE_EXT4_SHRINK,
        )

    @property
    def alongside_windows(self) -> bool:
        return self is StorageMode.ALONGSIDE_WINDOWS

    @property
    def windows_bootnext(self) -> bool:
        return self is StorageMode.WINDOWS_BOOTNEXT


class DiskBus(str, Enum):
    VIRTIO = "virtio"
    NVME = "nvme"


@dataclass(frozen=True)
class MatrixDefaults:
    memory_mib: int
    cpus: int
    disk_gib: int
    boot_timeout_seconds: int
    install_timeout_seconds: int
    command_timeout_seconds: int
    username: str
    full_name: str
    hostname: str
    password: str
    disk_password: str
    mok_password: str
    live_grub_entry: str
    live_locale: str
    live_timezone: str
    live_keyboard: str


@dataclass(frozen=True)
class LiveRegion:
    grub_entry: str
    locale: str
    timezone: str
    keyboard: str


@dataclass(frozen=True)
class Scenario:
    id: str
    architectures: tuple[Architecture, ...]
    firmware: Firmware
    network: Network
    filesystem: Filesystem
    live_mode: LiveMode
    live_region: LiveRegion | None
    rime: bool
    online_features: bool
    ssh: SshPolicy
    passwordless_sudo: bool
    automatic_login: bool
    desktop_contracts: bool
    snapshots_manager: bool
    mok_enrollment: bool
    storage_mode: StorageMode = StorageMode.AUTOMATIC
    disk_gib: int | None = None
    boot_entry_loss: bool = False
    pro_entitlement: bool = True
    encrypted: bool = False
    intel_media: bool = False
    disk_bus: DiskBus = DiskBus.VIRTIO

    def supports(self, architecture: Architecture) -> bool:
        return architecture in self.architectures


def scenario_live_region(
    defaults: MatrixDefaults,
    scenario: Scenario,
) -> LiveRegion:
    """Resolve a case-specific Live policy without changing install choices."""

    return scenario.live_region or LiveRegion(
        grub_entry=defaults.live_grub_entry,
        locale=defaults.live_locale,
        timezone=defaults.live_timezone,
        keyboard=defaults.live_keyboard,
    )


@dataclass(frozen=True)
class TestMatrix:
    schema_version: int
    defaults: MatrixDefaults
    scenarios: tuple[Scenario, ...]

    @classmethod
    def load(cls, path: Path) -> "TestMatrix":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ConfigurationError(f"Cannot read test matrix: {error}") from error
        if raw.get("schema_version") != 1:
            raise ConfigurationError("Unsupported test matrix schema")
        defaults = _load_defaults(raw.get("defaults"))
        cases = raw.get("cases")
        if not isinstance(cases, list) or not cases:
            raise ConfigurationError("Test matrix has no cases")
        scenarios = tuple(_load_scenario(item) for item in cases)
        identifiers = [item.id for item in scenarios]
        if len(identifiers) != len(set(identifiers)):
            raise ConfigurationError("Test matrix contains duplicate case IDs")
        return cls(1, defaults, scenarios)

    def select(
        self,
        architecture: Architecture,
        identifiers: tuple[str, ...] = (),
    ) -> tuple[Scenario, ...]:
        unknown = sorted(set(identifiers) - {item.id for item in self.scenarios})
        if unknown:
            raise ConfigurationError(
                "Unknown test case(s): " + ", ".join(unknown)
            )
        selected = tuple(
            item
            for item in self.scenarios
            if item.supports(architecture)
            and (not identifiers or item.id in identifiers)
        )
        if not selected:
            raise ConfigurationError(
                f"No test cases apply to {architecture.value}"
            )
        return selected


def _load_defaults(value: object) -> MatrixDefaults:
    if not isinstance(value, dict):
        raise ConfigurationError("Test matrix defaults must be an object")
    required = {
        "memory_mib",
        "cpus",
        "disk_gib",
        "boot_timeout_seconds",
        "install_timeout_seconds",
        "command_timeout_seconds",
        "username",
        "full_name",
        "hostname",
        "password",
        "disk_password",
        "mok_password",
        "live_grub_entry",
        "live_locale",
        "live_timezone",
        "live_keyboard",
    }
    if set(value) != required:
        raise ConfigurationError("Test matrix defaults have an invalid shape")
    integer_names = {
        "memory_mib",
        "cpus",
        "disk_gib",
        "boot_timeout_seconds",
        "install_timeout_seconds",
        "command_timeout_seconds",
    }
    for name in integer_names:
        if type(value[name]) is not int or value[name] <= 0:
            raise ConfigurationError(f"Invalid positive integer: defaults.{name}")
    for name in required - integer_names:
        if not isinstance(value[name], str) or not value[name]:
            raise ConfigurationError(f"Invalid string: defaults.{name}")
    return MatrixDefaults(**value)


def _load_scenario(value: object) -> Scenario:
    if not isinstance(value, dict):
        raise ConfigurationError("Every test case must be an object")
    required = {
        "id",
        "architectures",
        "firmware",
        "network",
        "filesystem",
        "live_mode",
        "rime",
        "online_features",
        "ssh",
        "passwordless_sudo",
        "automatic_login",
        "desktop_contracts",
        "snapshots_manager",
        "mok_enrollment",
    }
    optional = {"live_region", "storage_mode", "disk_gib", "boot_entry_loss", "pro_entitlement", "encrypted", "intel_media", "disk_bus"}
    if not required <= set(value) or not set(value) <= required | optional:
        raise ConfigurationError("A test case has an invalid shape")
    identifier = value["id"]
    if not isinstance(identifier, str) or not identifier:
        raise ConfigurationError("Test case ID must be a non-empty string")
    pro_entitlement = value.get("pro_entitlement", True)
    if type(pro_entitlement) is not bool:
        raise ConfigurationError(f"{identifier}: pro_entitlement must be boolean")
    encrypted = value.get("encrypted", False)
    if type(encrypted) is not bool:
        raise ConfigurationError(f"{identifier}: encrypted must be boolean")
    raw_architectures = value["architectures"]
    if not isinstance(raw_architectures, list) or not raw_architectures:
        raise ConfigurationError(f"{identifier}: architectures must be a list")
    try:
        architectures = tuple(Architecture(item) for item in raw_architectures)
        firmware = Firmware(value["firmware"])
        network = Network(value["network"])
        filesystem = Filesystem(value["filesystem"])
        live_mode = LiveMode(value["live_mode"])
        ssh = SshPolicy(value["ssh"])
        storage_mode = StorageMode(value.get("storage_mode", "automatic"))
        disk_bus = DiskBus(value.get("disk_bus", "virtio"))
    except (TypeError, ValueError) as error:
        raise ConfigurationError(f"{identifier}: invalid enum value") from error
    if len(architectures) != len(set(architectures)):
        raise ConfigurationError(f"{identifier}: duplicate architecture")
    if firmware is Firmware.BIOS and architectures != (Architecture.AMD64,):
        raise ConfigurationError(f"{identifier}: BIOS is amd64-only")
    for name in (
        "rime",
        "online_features",
        "passwordless_sudo",
        "automatic_login",
        "desktop_contracts",
        "snapshots_manager",
        "mok_enrollment",
    ):
        if type(value[name]) is not bool:
            raise ConfigurationError(f"{identifier}: {name} must be boolean")
    if value["online_features"] and network is not Network.ONLINE:
        raise ConfigurationError(
            f"{identifier}: non-Internet case enables downloads"
        )
    intel_media = value.get("intel_media", False)
    if type(intel_media) is not bool:
        raise ConfigurationError(f"{identifier}: intel_media must be boolean")
    if intel_media and (
        architectures != (Architecture.AMD64,) or network is not Network.ONLINE or value["online_features"]
    ):
        raise ConfigurationError(f"{identifier}: Intel media requires an online amd64 drivers-only case")
    if value["rime"] and network is not Network.ONLINE:
        raise ConfigurationError(
            f"{identifier}: non-Internet case enables Rime download"
        )
    if live_mode is LiveMode.PERSISTENT and network is Network.WIFI:
        raise ConfigurationError(
            f"{identifier}: persistent-media reboot cannot retain the in-guest Wi-Fi lab"
        )
    if value["mok_enrollment"] != firmware.secure_boot:
        raise ConfigurationError(f"{identifier}: MOK policy contradicts firmware")
    if value["snapshots_manager"] != (filesystem is Filesystem.BTRFS):
        raise ConfigurationError(
            f"{identifier}: snapshot-manager policy contradicts filesystem"
        )
    disk_gib = value.get("disk_gib")
    if disk_gib is not None and (type(disk_gib) is not int or disk_gib <= 0):
        raise ConfigurationError(f"{identifier}: disk_gib must be a positive integer")
    if storage_mode is StorageMode.MANUAL_SMALL_DISK and disk_gib != 23:
        raise ConfigurationError(
            f"{identifier}: manual-small-disk requires a 23 GiB target"
        )
    if storage_mode.coexistence and (
        firmware is not Firmware.UEFI_NO_SECURE_BOOT
        or network is not Network.OFFLINE
        or filesystem is not (Filesystem.EXT4
            if storage_mode is StorageMode.COEXISTENCE_EXT4_SHRINK else Filesystem.BTRFS)
        or live_mode is not LiveMode.TEMPORARY
        or disk_gib != 112
        or value["desktop_contracts"]
        or value["automatic_login"]
    ):
        raise ConfigurationError(
            f"{identifier}: coexistence requires uefi-nosb, offline, "
            "temporary Live, Btrfs (ext4 for the shrink case), 112 GiB, and normal desktop login"
        )
    if storage_mode.alongside_windows and (
        firmware is not Firmware.UEFI_NO_SECURE_BOOT
        or network is not Network.OFFLINE
        or filesystem is not Filesystem.BTRFS
        or live_mode is not LiveMode.TEMPORARY
        or disk_gib < 112
        or encrypted
        or value["desktop_contracts"]
        or value["automatic_login"]
    ):
        raise ConfigurationError(
            f"{identifier}: alongside-windows requires uefi-nosb, offline, "
            "temporary Live, Btrfs, >= 112 GiB unencrypted disk, and normal desktop login"
        )
    if storage_mode.windows_bootnext and (
        firmware is not Firmware.UEFI_SECURE_BOOT
        or network is not Network.OFFLINE
        or filesystem is not Filesystem.EXT4
        or live_mode is not LiveMode.TEMPORARY
        or disk_gib != 64
        or value["desktop_contracts"]
        or value["automatic_login"]
    ):
        raise ConfigurationError(
            f"{identifier}: windows-bootnext requires uefi-sb, offline, "
            "temporary Live, ext4, 64 GiB, and normal desktop login"
        )
    if encrypted and (
        not firmware.is_uefi
        or not pro_entitlement
        or storage_mode is not StorageMode.AUTOMATIC
    ):
        raise ConfigurationError(
            f"{identifier}: encrypted installation requires an automatic Pro UEFI install"
        )
    boot_entry_loss = value.get("boot_entry_loss", False)
    if type(boot_entry_loss) is not bool or (boot_entry_loss and (
        not firmware.is_uefi or storage_mode is not StorageMode.AUTOMATIC
    )):
        raise ConfigurationError(
            f"{identifier}: boot_entry_loss requires an automatic UEFI install"
        )
    live_region = None
    if "live_region" in value:
        live_region = _load_live_region(value["live_region"], identifier)
    return Scenario(
        id=identifier,
        architectures=architectures,
        firmware=firmware,
        network=network,
        filesystem=filesystem,
        live_mode=live_mode,
        live_region=live_region,
        rime=value["rime"],
        online_features=value["online_features"],
        ssh=ssh,
        passwordless_sudo=value["passwordless_sudo"],
        automatic_login=value["automatic_login"],
        desktop_contracts=value["desktop_contracts"],
        snapshots_manager=value["snapshots_manager"],
        mok_enrollment=value["mok_enrollment"],
        storage_mode=storage_mode,
        disk_gib=disk_gib,
        boot_entry_loss=boot_entry_loss,
        pro_entitlement=pro_entitlement,
        encrypted=encrypted,
        intel_media=intel_media,
        disk_bus=disk_bus,
    )


def _load_live_region(value: object, identifier: str) -> LiveRegion:
    if not isinstance(value, dict) or set(value) != {
        "grub_entry",
        "locale",
        "timezone",
        "keyboard",
    }:
        raise ConfigurationError(
            f"{identifier}: live_region must contain exactly four fields"
        )
    for name, item in value.items():
        if not isinstance(item, str) or not item:
            raise ConfigurationError(
                f"{identifier}: live_region.{name} must be a non-empty string"
            )
    return LiveRegion(**value)
