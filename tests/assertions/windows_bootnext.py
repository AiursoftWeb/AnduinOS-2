"""Pure oracles for Windows BitLocker/Secure Boot BootNext TPM PCR checks."""

from __future__ import annotations

import re
from dataclasses import dataclass

from framework.errors import TestFailure
from framework.model import Architecture


_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_INVALID_PCR_DIGESTS = frozenset({"0" * 64, "f" * 64})


@dataclass(frozen=True)
class WindowsOracleReading:
    secure_boot: int
    pcr4: str
    pcr7: str


def _clean_serial(serial_text: str) -> str:
    return _ANSI_ESCAPE_RE.sub("", serial_text).replace("\r", "")


def parse_windows_oracle(serial_text: str) -> WindowsOracleReading:
    """Parse strict SecureBoot + SHA-256 PCR 4/7 output from fake bootmgfw.efi."""

    cleaned = _clean_serial(serial_text)
    errors = re.findall(r"^FAKE_WIN_ORACLE_ERROR=(.+)$", cleaned, re.MULTILINE)
    if errors:
        raise TestFailure(
            "Fake Windows TPM oracle reported firmware/TPM error(s): "
            + ", ".join(errors)
        )
    if not re.search(r"^FAKE_WIN_ORACLE_START$", cleaned, re.MULTILINE):
        raise TestFailure("Fake Windows TPM oracle did not start on serial console")
    if not re.search(r"^FAKE_WIN_ORACLE_DONE$", cleaned, re.MULTILINE):
        raise TestFailure("Fake Windows TPM oracle output was truncated before DONE")

    def single(pattern: str, label: str) -> str:
        matches = re.findall(pattern, cleaned, re.MULTILINE)
        if len(matches) != 1:
            raise TestFailure(
                f"Fake Windows TPM oracle did not report exactly one {label} "
                f"(found {len(matches)})"
            )
        return matches[0]

    secure_boot = int(single(r"^FAKE_WIN_ORACLE_SB=([01])$", "SecureBoot flag"))
    pcr4 = single(r"^FAKE_WIN_ORACLE_PCR4=([0-9a-f]{64})$", "PCR 4 digest")
    pcr7 = single(r"^FAKE_WIN_ORACLE_PCR7=([0-9a-f]{64})$", "PCR 7 digest")
    for label, digest in (("PCR 4", pcr4), ("PCR 7", pcr7)):
        if digest in _INVALID_PCR_DIGESTS:
            raise TestFailure(
                f"Fake Windows TPM oracle returned degenerate {label} digest: {digest}"
            )
    return WindowsOracleReading(secure_boot=secure_boot, pcr4=pcr4, pcr7=pcr7)


def assert_windows_oracle_absent(serial_text: str) -> None:
    """Prove GRUB handed off via BootNext + cold reset instead of chainloading."""

    cleaned = _clean_serial(serial_text)
    if (
        "FAKE_WIN_ORACLE_START" in cleaned
        or "FAKE_WIN_ORACLE_PCR4=" in cleaned
        or "FAKE_WIN_ORACLE_PCR7=" in cleaned
    ):
        raise TestFailure(
            "Fake Windows oracle executed inside the GRUB boot session "
            "(GRUB fell back to chainloading instead of BootNext + cold reset)"
        )


def assert_tpm_bitlocker_happy(
    baseline: WindowsOracleReading,
    actual: WindowsOracleReading,
) -> None:
    """Assert BitLocker-equivalent TPM PCR 7 and PCR 4 invariants."""

    if baseline.secure_boot != 1:
        raise TestFailure(
            "Baseline direct firmware boot did not run with Secure Boot enabled"
        )
    if actual.secure_boot != 1:
        raise TestFailure(
            "Post-BootNext firmware boot did not run with Secure Boot enabled"
        )
    if actual.pcr7 != baseline.pcr7:
        raise TestFailure(
            "TPM PCR 7 mismatch after GRUB -> Windows Boot Manager handoff "
            "(BitLocker E_FVE_SECURE_BOOT_CHANGED would trigger): "
            f"baseline={baseline.pcr7}, actual={actual.pcr7}"
        )
    if actual.pcr4 != baseline.pcr4:
        raise TestFailure(
            "TPM PCR 4 mismatch after GRUB -> Windows Boot Manager handoff "
            "(BitLocker EV_EFI_BOOT_SERVICES_APPLICATION would trigger): "
            f"baseline={baseline.pcr4}, actual={actual.pcr4}"
        )


def validate_windows_grub_contract(
    grub_script: str,
    grub_cfg: str,
    *,
    esp_partuuid: str,
    architecture: Architecture,
) -> None:
    """Validate installer-generated 42_anduinos_windows and rendered grub.cfg."""

    suffix = "x64" if architecture is Architecture.AMD64 else "aa64"
    helper = f"bootnext{suffix}.efi"
    normalized_partuuid = esp_partuuid.strip().lower()
    if not re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        normalized_partuuid,
    ):
        raise TestFailure(f"Invalid fake Windows ESP PARTUUID: {esp_partuuid!r}")

    if helper not in grub_script:
        raise TestFailure(
            f"/etc/grub.d/42_anduinos_windows does not invoke {helper}"
        )
    if normalized_partuuid not in grub_script.lower():
        raise TestFailure(
            "/etc/grub.d/42_anduinos_windows does not target fake Windows ESP "
            f"PARTUUID {normalized_partuuid}"
        )
    if "/EFI/Microsoft/Boot/bootmgfw.efi" not in grub_script:
        raise TestFailure(
            "/etc/grub.d/42_anduinos_windows is missing the Windows loader path"
        )
    if "menuentry 'Windows Boot Manager'" not in grub_cfg:
        raise TestFailure(
            "Generated /boot/grub/grub.cfg is missing menuentry 'Windows Boot Manager'"
        )
    if helper not in grub_cfg:
        raise TestFailure(
            f"Generated /boot/grub/grub.cfg does not reference {helper}"
        )
    if normalized_partuuid not in grub_cfg.lower():
        raise TestFailure(
            "Generated /boot/grub/grub.cfg does not pass fake Windows ESP "
            f"PARTUUID {normalized_partuuid}"
        )
    if "chainloader /EFI/Microsoft/Boot/bootmgfw.efi" not in grub_cfg:
        raise TestFailure(
            "Generated /boot/grub/grub.cfg is missing the chainload fallback"
        )


EXPECTED_WINDOWS_ADJTIME = "0.0 0 0\n0\nLOCAL\n"


def validate_windows_rtc_contract(adjtime_text: str) -> None:
    """Validate installer-generated /etc/adjtime for Windows dual-boot RTC."""

    normalized = adjtime_text.replace("\r\n", "\n")
    if normalized != EXPECTED_WINDOWS_ADJTIME:
        raise TestFailure(
            "Installed /etc/adjtime does not configure LOCAL RTC for Windows dual-boot: "
            f"expected {EXPECTED_WINDOWS_ADJTIME!r}, got {normalized!r}"
        )
