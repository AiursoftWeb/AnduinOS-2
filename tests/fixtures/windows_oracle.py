"""Build and sign the freestanding UEFI TPM 2.0 PCR oracle ("fake Windows")."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from framework.errors import ConfigurationError
from framework.model import Architecture


TEST_WINDOWS_DB_OWNER_GUID = "5c9085c4-7f53-4a91-9e0d-42b0a9d2f701"
_ORACLE_SOURCE = Path(__file__).resolve().with_name("windows_tpm_oracle.c")


@dataclass(frozen=True)
class WindowsOracleFixture:
    signed_efi: Path
    unsigned_efi: Path
    cert_pem: Path
    key_pem: Path
    owner_guid: str = TEST_WINDOWS_DB_OWNER_GUID


def _require_executable(name: str, package_hint: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise ConfigurationError(
            f"Required executable is missing: {name} (install {package_hint})"
        )
    return found


def _run_tool(command: tuple[str, ...], label: str) -> None:
    result = subprocess.run(
        command,
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
    )
    if result.returncode != 0:
        raise ConfigurationError(
            f"{label} failed ({command[0]}): {result.stdout.strip()}"
        )


def build_windows_tpm_oracle(
    architecture: Architecture,
    destination: Path,
) -> WindowsOracleFixture:
    """Compile and sign a disposable fake bootmgfw.efi TPM PCR 4/7 oracle."""

    clang = _require_executable("clang", "clang")
    _require_executable("ld.lld", "lld")
    openssl = _require_executable("openssl", "openssl")
    sbsign = _require_executable("sbsign", "sbsigntool")

    if not _ORACLE_SOURCE.is_file():
        raise ConfigurationError(f"Missing UEFI oracle source: {_ORACLE_SOURCE}")

    destination.mkdir(parents=True, exist_ok=True)
    unsigned_efi = destination / "unsigned-bootmgfw.efi"
    signed_efi = destination / "bootmgfw.efi"
    key_pem = destination / "test-windows-db.key"
    cert_pem = destination / "test-windows-db.crt"

    target = (
        "x86_64-unknown-windows"
        if architecture is Architecture.AMD64
        else "aarch64-unknown-windows"
    )
    compile_cmd: list[str] = [
        clang,
        f"--target={target}",
        "-fuse-ld=lld",
        "-ffreestanding",
        "-fno-builtin",
        "-fno-stack-protector",
        "-O2",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-nostdlib",
        "-Wl,/subsystem:efi_application",
        "-Wl,/entry:efi_main",
    ]
    if architecture is Architecture.AMD64:
        compile_cmd.append("-mno-red-zone")
    compile_cmd.extend((str(_ORACLE_SOURCE), "-o", str(unsigned_efi)))
    _run_tool(tuple(compile_cmd), "Compile UEFI TPM oracle")

    _run_tool(
        (
            openssl,
            "req",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key_pem),
            "-x509",
            "-days",
            "365",
            "-subj",
            "/CN=AnduinOS Acceptance Fake Windows Boot Manager CA",
            "-out",
            str(cert_pem),
        ),
        "Generate ephemeral test Secure Boot db certificate",
    )
    key_pem.chmod(0o600)

    _run_tool(
        (
            sbsign,
            "--key",
            str(key_pem),
            "--cert",
            str(cert_pem),
            "--output",
            str(signed_efi),
            str(unsigned_efi),
        ),
        "Sign UEFI TPM oracle",
    )

    if not signed_efi.is_file() or signed_efi.stat().st_size < 1024:
        raise ConfigurationError(f"Signed UEFI oracle is invalid: {signed_efi}")

    return WindowsOracleFixture(
        signed_efi=signed_efi,
        unsigned_efi=unsigned_efi,
        cert_pem=cert_pem,
        key_pem=key_pem,
        owner_guid=TEST_WINDOWS_DB_OWNER_GUID,
    )


def enroll_windows_oracle_db(
    variables_fd: Path,
    cert_pem: Path,
    owner_guid: str = TEST_WINDOWS_DB_OWNER_GUID,
) -> None:
    """Append the disposable test certificate to Secure Boot db in variables_fd."""

    virt_fw_vars = _require_executable("virt-fw-vars", "python3-virt-firmware")
    if not variables_fd.is_file():
        raise ConfigurationError(f"UEFI variable store does not exist: {variables_fd}")
    if not cert_pem.is_file():
        raise ConfigurationError(f"Certificate does not exist: {cert_pem}")

    staged = variables_fd.with_name(variables_fd.name + ".staged")
    staged.unlink(missing_ok=True)
    try:
        _run_tool(
            (
                virt_fw_vars,
                "--input",
                str(variables_fd),
                "--output",
                str(staged),
                "--add-db",
                owner_guid,
                str(cert_pem),
            ),
            "Enroll test Secure Boot db certificate",
        )
        staged.chmod(0o600)
        staged.replace(variables_fd)
    finally:
        staged.unlink(missing_ok=True)
