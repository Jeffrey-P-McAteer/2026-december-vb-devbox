#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///

from __future__ import annotations

import getpass
import hashlib
import http.server
import json
import os
import pathlib
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"

VM_NAME = "debian-trixie"
DISK = DATA_DIR / f"{VM_NAME}.qcow2"
INSTALL_FLAG = DATA_DIR / "install-complete.txt"

ISO_DIR_URL = (
    "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/"
)
NETBOOT_URL = (
    "https://deb.debian.org/debian/dists/trixie/main/"
    "installer-amd64/current/images/netboot/"
    "debian-installer/amd64/"
)

PUBKEY = SCRIPT_DIR.parent / "secrets" / "admin_id_ed25519.pub"

DISK_SIZE = "128G"
MEMORY_MB = 4096
CPUS = 4

# Dedicated host-to-guest bridge.
BRIDGE = "br-dtrixie"
TAP = "tap-dtrixie"

HOST_IP = "192.168.250.1"
GUEST_IP = "192.168.250.2"
NETMASK = "255.255.255.0"

USER_MAC = "52:54:00:25:00:01"
TAP_MAC = "52:54:00:25:00:02"

# Guest-side predictable interface name, assigned using its MAC.
GUEST_TAP_INTERFACE = "hosttap0"

# Local SSH fallback through QEMU user networking.
SSH_FORWARD_PORT = 2222

QEMU = shutil.which("qemu-system-x86_64")
QEMU_IMG = shutil.which("qemu-img")


# ---------------------------------------------------------------------------
# General helpers
# ---------------------------------------------------------------------------

def die(message: str) -> None:
    raise RuntimeError(message)


def log(message: str) -> None:
    print(message, flush=True)


def run(*args: str, check: bool = True, **kwargs):
    log("> " + shlex.join(map(str, args)))
    return subprocess.run(args, check=check, **kwargs)


def require_binary(path: str | None, name: str) -> None:
    if path is None:
        die(f"Required executable not found: {name}")


def download(url: str, destination: pathlib.Path) -> None:
    if destination.exists() and destination.stat().st_size > 0:
        log(f"Already downloaded: {destination.name}")
        return

    log(f"Downloading {url}")

    temporary = destination.with_suffix(destination.suffix + ".partial")

    try:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "debian-trixie-vm/1.0"},
        )

        with urllib.request.urlopen(request, timeout=60) as response:
            with open(temporary, "wb") as output:
                shutil.copyfileobj(response, output)

        if temporary.stat().st_size == 0:
            die(f"Empty download: {url}")

        temporary.replace(destination)

    finally:
        temporary.unlink(missing_ok=True)


def download_install_media() -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """
    Download the current Debian 13 netinst ISO and matching Trixie netboot
    kernel/initrd.

    The netboot kernel/initrd are used for installation because they allow
    us to pass the serial console and preseed parameters directly.
    """

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    # Find the current Debian 13 installation ISO.
    with urllib.request.urlopen(ISO_DIR_URL, timeout=60) as response:
        listing = response.read().decode("utf-8", errors="replace")

    matches = re.findall(
        r'href="(debian-13(?:\.[0-9]+)*-amd64-netinst\.iso)"',
        listing,
    )

    if not matches:
        die(
            "Could not find a Debian 13 netinst ISO in the current "
            "Debian ISO directory."
        )

    iso_name = sorted(matches)[-1]
    iso = DATA_DIR / iso_name

    linux = DATA_DIR / "trixie-installer-linux"
    initrd = DATA_DIR / "trixie-installer-initrd.gz"

    download(urllib.parse.urljoin(ISO_DIR_URL, iso_name), iso)
    download(NETBOOT_URL + "linux", linux)
    download(NETBOOT_URL + "initrd.gz", initrd)

    return iso, linux, initrd


def ensure_disk() -> None:
    if not DISK.exists():
        log(f"Creating {DISK} ({DISK_SIZE})")
        run(QEMU_IMG, "create", "-f", "qcow2", str(DISK), DISK_SIZE)
        return

    if DISK.stat().st_size == 0:
        die(f"Existing disk is empty: {DISK}")

    info = json.loads(
        subprocess.check_output(
            [QEMU_IMG, "info", "--output=json", str(DISK)],
            text=True,
        )
    )

    current_size = int(info["virtual-size"])
    required_size = 128 * 1024**3

    if current_size < required_size:
        log("Growing existing qcow2 to 128 GiB.")
        run(QEMU_IMG, "resize", str(DISK), DISK_SIZE)
    else:
        log(f"Existing disk size: {current_size / 1024**3:.1f} GiB")


# ---------------------------------------------------------------------------
# Preseed configuration
# ---------------------------------------------------------------------------

def make_preseed(http_port: int, password_hash: str) -> pathlib.Path:
    """
    Generate an unattended Debian installation configuration.

    The authorized_keys file is fetched from our temporary HTTP server
    during the installer late_command.
    """

    config = f"""\
### Locale and keyboard
d-i debian-installer/locale string en_US.UTF-8
d-i keyboard-configuration/xkb-keymap select us
d-i console-setup/ask_detect boolean false

### Network
d-i netcfg/choose_interface select auto
d-i netcfg/get_hostname string debian-trixie
d-i netcfg/get_domain string local
d-i netcfg/wireless_wep string

### Mirror
d-i mirror/country string manual
d-i mirror/http/hostname string deb.debian.org
d-i mirror/http/directory string /debian
d-i mirror/http/proxy string

### Clock
d-i clock-setup/utc boolean true
d-i time/zone string Etc/UTC
d-i clock-setup/ntp boolean true

### Accounts
d-i passwd/root-login boolean false
d-i passwd/user-fullname string Administrator
d-i passwd/username string admin
d-i passwd/user-password-crypted password {password_hash}
d-i passwd/user-default-groups string audio cdrom video sudo

### Partitioning
d-i partman-auto/method string regular
d-i partman-auto/disk string /dev/vda
d-i partman-auto/choose_recipe select atomic
d-i partman-partitioning/choose_label select gpt
d-i partman-partitioning/default_label string gpt
d-i partman-lvm/device_remove_lvm boolean true
d-i partman-md/device_remove_md boolean true
d-i partman/confirm_write_new_label boolean true
d-i partman/choose_partition select finish
d-i partman/confirm boolean true
d-i partman/confirm_nooverwrite boolean true

### Package selection
tasksel tasksel/first multiselect standard, ssh-server
d-i base-installer/install-recommends boolean true
d-i pkgsel/include string sudo openssh-server
d-i pkgsel/upgrade select none
popularity-contest popularity-contest/participate boolean false

### GRUB
d-i grub-installer/only_debian boolean true
d-i grub-installer/with_other_os boolean true
d-i grub-installer/bootdev string /dev/vda

### Final configuration
d-i preseed/late_command string \\
    mkdir -p /target/home/admin/.ssh; \\
    wget -q -O /target/home/admin/.ssh/authorized_keys \\
        http://10.0.2.2:{http_port}/admin_id_ed25519.pub; \\
    in-target chown -R admin:admin /home/admin/.ssh; \\
    in-target chmod 700 /home/admin/.ssh; \\
    in-target chmod 600 /home/admin/.ssh/authorized_keys; \\
    in-target usermod -aG sudo admin; \\
    mkdir -p /target/etc/systemd/network; \\
    printf '[Match]\\\\nMACAddress={TAP_MAC}\\\\n\\\\n[Link]\\\\nName={GUEST_TAP_INTERFACE}\\\\n' \\
        > /target/etc/systemd/network/10-hosttap0.link; \\
    mkdir -p /target/etc/network/interfaces.d; \\
    printf 'allow-hotplug {GUEST_TAP_INTERFACE}\\\\niface {GUEST_TAP_INTERFACE} inet static\\\\n address {GUEST_IP}\\\\n netmask {NETMASK}\\\\n' \\
        > /target/etc/network/interfaces.d/hosttap0; \\
    printf 'PasswordAuthentication no\\\\nKbdInteractiveAuthentication no\\\\nPubkeyAuthentication yes\\\\n' \\
        > /target/etc/ssh/sshd_config.d/10-admin-key-only.conf; \\
    in-target systemctl enable ssh

d-i finish-install/reboot_in_progress note
"""

    path = DATA_DIR / "preseed.cfg"
    path.write_text(config)
    return path


class QuietHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


def start_preseed_server():
    """
    Serve the preseed and authorized key to the installer.

    QEMU user-mode networking exposes the host at 10.0.2.2.
    """

    handler = lambda *args, **kwargs: QuietHTTPHandler(
        *args,
        directory=str(DATA_DIR),
        **kwargs,
    )

    server = http.server.ThreadingHTTPServer(("0.0.0.0", 0), handler)
    server.daemon_threads = True

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    return server


# ---------------------------------------------------------------------------
# QEMU
# ---------------------------------------------------------------------------

def qemu_common_args() -> list[str]:
    return [
        "-enable-kvm",
        "-machine", "q35",
        "-cpu", "host",
        "-m", str(MEMORY_MB),
        "-smp", str(CPUS),
        "-drive", f"file={DISK},format=qcow2,if=virtio",
        "-device", "qemu-xhci",
        "-device", "usb-tablet",
        "-display", "none",
        "-nographic",
        "-no-shutdown",
    ]


def install_vm(linux: pathlib.Path, initrd: pathlib.Path) -> None:
    if not PUBKEY.is_file():
        die(f"SSH public key not found: {PUBKEY}")

    public_key = PUBKEY.read_text().strip()

    if not public_key.startswith(("ssh-ed25519 ", "ssh-rsa ", "ecdsa-sha2-")):
        die("The supplied public key does not look like an SSH public key.")

    # Generate a random local password. SSH password authentication is
    # disabled; this password is never written to the script or terminal.
    random_password = secrets.token_urlsafe(32)

    password_hash = subprocess.check_output(
        ["openssl", "passwd", "-6", "-stdin"],
        input=random_password,
        text=True,
    ).strip()

    key_copy = DATA_DIR / "admin_id_ed25519.pub"
    key_copy.write_text(public_key + "\n")

    server = start_preseed_server()

    try:
        make_preseed(server.server_port, password_hash)

        log("Starting unattended Debian Trixie installation.")
        log("The installer is using serial console output.")
        log("The VM will exit when the installer reboots.")

        args = qemu_common_args() + [
            "-no-reboot",
            "-kernel", str(linux),
            "-initrd", str(initrd),
            "-append",
            (
                "auto=true "
                "priority=critical "
                "DEBIAN_FRONTEND=text "
                f"preseed/url=http://10.0.2.2:{server.server_port}/preseed.cfg "
                "console=ttyS0,115200n8 ---"
            ),
            "-netdev", "user,id=net0",
            "-device", f"e1000,netdev=net0,mac={USER_MAC}",
        ]

        result = run(QEMU, *args, check=False)

        if result.returncode != 0:
            die(
                f"Debian installer exited with status {result.returncode}. "
                "Installation has not been marked complete."
            )

        INSTALL_FLAG.write_text(
            "Debian Trixie installation completed successfully.\n"
        )

        log("Installation completed.")

    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# Temporary TAP bridge
# ---------------------------------------------------------------------------

def sudo_ip(*args: str, check: bool = True):
    return run("sudo", "ip", *args, check=check)


def create_network() -> None:
    """
    Create a dedicated host bridge and attach one TAP interface.

    The bridge receives the host's address, so the host can communicate
    directly with the guest without a physical bridge uplink.
    """

    # Refuse to reuse pre-existing interfaces.
    existing_bridge = subprocess.run(
        ["ip", "link", "show", BRIDGE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    existing_tap = subprocess.run(
        ["ip", "link", "show", TAP],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    if existing_bridge.returncode == 0 or existing_tap.returncode == 0:
        die(
            f"Refusing to overwrite existing network interface(s): "
            f"{BRIDGE}, {TAP}"
        )

    sudo_ip("link", "add", "name", BRIDGE, "type", "bridge")

    sudo_ip("addr", "add", f"{HOST_IP}/{NETMASK}", "dev", BRIDGE)

    sudo_ip(
        "tuntap", "add",
        "dev", TAP,
        "mode", "tap",
        "user", getpass.getuser(),
    )

    sudo_ip("link", "set", TAP, "master", BRIDGE)
    sudo_ip("link", "set", TAP, "up")
    sudo_ip("link", "set", BRIDGE, "up")

    log(f"Bridge {BRIDGE}: {HOST_IP}/{NETMASK}")
    log(f"TAP {TAP}: attached to {BRIDGE}")


def destroy_network() -> None:
    """
    Best-effort cleanup, including partial network initialization.
    """

    log("Destroying temporary virtual network.")

    sudo_ip("link", "delete", TAP, check=False)
    sudo_ip("link", "delete", BRIDGE, check=False)

    log("Network cleanup complete.")


# ---------------------------------------------------------------------------
# Normal VM execution
# ---------------------------------------------------------------------------

def run_vm() -> None:
    create_network()

    try:
        args = qemu_common_args() + [
            # Outbound Internet access and optional localhost SSH fallback.
            "-netdev",
            f"user,id=net0,hostfwd=tcp:127.0.0.1:{SSH_FORWARD_PORT}-:22",
            "-device",
            f"e1000,netdev=net0,mac={USER_MAC}",

            # Dedicated host-accessible network.
            "-netdev",
            f"tap,id=net1,ifname={TAP},script=no,downscript=no",
            "-device",
            f"e1000,netdev=net1,mac={TAP_MAC}",

            "-boot", "order=c",
        ]

        log(f"Starting {VM_NAME}.")
        log(f"Guest address: {GUEST_IP}")
        log(f"Host address: {HOST_IP}")
        log(f"SSH: ssh admin@{GUEST_IP}")
        log(f"SSH fallback: ssh -p {SSH_FORWARD_PORT} admin@127.0.0.1")
        log("Press Ctrl+A, X to exit QEMU.")

        run(QEMU, *args, check=False)

    finally:
        destroy_network()


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main() -> None:
    require_binary(QEMU, "qemu-system-x86_64")
    require_binary(QEMU_IMG, "qemu-img")
    require_binary(shutil.which("sudo"), "sudo")
    require_binary(shutil.which("ip"), "ip")
    require_binary(shutil.which("openssl"), "openssl")

    if not pathlib.Path("/dev/kvm").exists():
        die("KVM is unavailable. Enable KVM support on the Linux host.")

    if not PUBKEY.is_file():
        die(f"Required public key does not exist: {PUBKEY}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    log(f"Data directory: {DATA_DIR}")

    ensure_disk()

    if not INSTALL_FLAG.exists():
        _, linux, initrd = download_install_media()
        install_vm(linux, initrd)

    if not INSTALL_FLAG.exists():
        die("Installation completion flag is missing.")

    log("Debian installation is already complete.")

    run_vm()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("\nInterrupted.")
        sys.exit(130)
    except Exception as exc:
        log(f"\nFATAL: {exc}")
        sys.exit(1)
