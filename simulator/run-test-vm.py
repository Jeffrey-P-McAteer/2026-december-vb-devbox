#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.12"
# dependencies = []
# ///

from __future__ import annotations

import argparse
import getpass
import json
import os
import http.server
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


# ============================================================================
# Configuration
# ============================================================================

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
DATA_DIR = SCRIPT_DIR / "data"

VM_NAME = "debian-trixie"
DISK = DATA_DIR / f"{VM_NAME}.qcow2"
INSTALL_FLAG = DATA_DIR / "install-complete.txt"

PUBKEY = SCRIPT_DIR.parent / "secrets" / "admin_id_ed25519.pub"

# Debian Trixie (13) netboot installer.
NETBOOT_URL = (
    "https://deb.debian.org/debian/dists/trixie/main/"
    "installer-amd64/current/images/netboot/"
    "debian-installer/amd64/"
)

DISK_SIZE = "128G"
MEMORY_MB = 18432
CPUS = 4

# Dedicated host-to-guest bridge.
BRIDGE = "br-dtrixie"
TAP = "tap-dtrixie"
MACVTAP = "mv-dtrixie"

HOST_IP = "192.168.250.1"
GUEST_IP = "192.168.250.2"
PREFIX = 24

# MAC addresses.
USER_MAC = "52:54:00:25:00:01"
TAP_MAC = "52:54:00:25:00:02"

GUEST_TAP_INTERFACE = "hosttap0"

# Optional NAT SSH forwarding.
SSH_FORWARD_PORT = 2222

USERNAME = "devbox-admin"

QEMU = shutil.which("qemu-system-x86_64")
QEMU_IMG = shutil.which("qemu-img")


# ============================================================================
# Helpers
# ============================================================================

def log(message: str) -> None:
    print(message, flush=True)


def die(message: str) -> None:
    raise RuntimeError(message)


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
            with temporary.open("wb") as output:
                shutil.copyfileobj(response, output)

        if temporary.stat().st_size == 0:
            die(f"Empty download: {url}")

        temporary.replace(destination)

    finally:
        temporary.unlink(missing_ok=True)


# ============================================================================
# Installer media and disk
# ============================================================================

def download_install_media() -> tuple[pathlib.Path, pathlib.Path]:
    DATA_DIR.mkdir(parents=True, exist_ok=True)

    linux = DATA_DIR / "trixie-installer-linux"
    initrd = DATA_DIR / "trixie-installer-initrd.gz"

    download(NETBOOT_URL + "linux", linux)
    download(NETBOOT_URL + "initrd.gz", initrd)

    return linux, initrd


def ensure_disk() -> None:
    if not DISK.exists():
        log(f"Creating {DISK} ({DISK_SIZE})")

        run(
            QEMU_IMG,
            "create",
            "-f", "qcow2",
            str(DISK),
            DISK_SIZE,
        )
        return

    if DISK.stat().st_size == 0:
        die(f"Existing disk is empty: {DISK}")

    import json

    info = subprocess.check_output(
        [
            QEMU_IMG,
            "info",
            "--output=json",
            str(DISK),
        ],
        text=True,
    )

    current_size = json.loads(info)["virtual-size"]
    required_size = 128 * 1024**3

    if current_size < required_size:
        log("Growing existing disk to 128 GiB.")
        run(QEMU_IMG, "resize", str(DISK), DISK_SIZE)
    else:
        log(
            f"Existing virtual disk size: "
            f"{current_size / 1024**3:.1f} GiB"
        )


# ============================================================================
# HTTP server for installer configuration and public key
# ============================================================================

class QuietHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass


def start_http_server():
    handler = lambda *args, **kwargs: QuietHTTPHandler(
        *args,
        directory=str(DATA_DIR),
        **kwargs,
    )

    server = http.server.ThreadingHTTPServer(
        ("0.0.0.0", 0),
        handler,
    )

    server.daemon_threads = True

    thread = threading.Thread(
        target=server.serve_forever,
        daemon=True,
    )
    thread.start()

    return server


# ============================================================================
# Debian preseed
# ============================================================================

def make_preseed(http_port: int, password_hash: str) -> pathlib.Path:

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
d-i passwd/user-fullname string Development Administrator
d-i passwd/username string {USERNAME}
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

### Packages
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
    set -e; \\
    mkdir -p /target/home/{USERNAME}/.ssh; \\
    wget -q -O /target/home/{USERNAME}/.ssh/authorized_keys \\
        http://10.0.2.2:{http_port}/admin_id_ed25519.pub; \\
    in-target chown -R {USERNAME}:{USERNAME} /home/{USERNAME}/.ssh; \\
    in-target chmod 700 /home/{USERNAME}/.ssh; \\
    in-target chmod 600 /home/{USERNAME}/.ssh/authorized_keys; \\
    printf '{USERNAME} ALL=(ALL:ALL) NOPASSWD:ALL\\n' \\
        > /target/etc/sudoers.d/{USERNAME}; \\
    in-target chmod 440 /etc/sudoers.d/{USERNAME}; \\
    mkdir -p /target/etc/systemd/network; \\
    printf '[Match]\\nMACAddress={TAP_MAC}\\n\\n[Link]\\nName={GUEST_TAP_INTERFACE}\\n' \\
        > /target/etc/systemd/network/10-hosttap0.link; \\
    mkdir -p /target/etc/network/interfaces.d; \\
    printf 'allow-hotplug {GUEST_TAP_INTERFACE}\\niface {GUEST_TAP_INTERFACE} inet static\\n address {GUEST_IP}\\n netmask 255.255.255.0\\n' \\
        > /target/etc/network/interfaces.d/hosttap0; \\
    printf 'PasswordAuthentication no\\nKbdInteractiveAuthentication no\\nPubkeyAuthentication yes\\n' \\
        > /target/etc/ssh/sshd_config.d/10-admin-key-only.conf; \\
    in-target systemctl enable ssh

d-i finish-install/reboot_in_progress note
"""

    path = DATA_DIR / "preseed.cfg"
    path.write_text(config)

    return path


# ============================================================================
# QEMU configuration
# ============================================================================

def qemu_common_args() -> list[str]:
    return [
        "-enable-kvm",
        "-machine", "q35",
        "-cpu", "host",
        "-m", str(MEMORY_MB),
        "-smp", str(CPUS),

        "-drive",
        f"file={DISK},format=qcow2,if=virtio",

        "-device", "qemu-xhci",
        "-device", "usb-tablet",

        "-display", "none",
        "-nographic",
    ]


# ============================================================================
# Unattended installation
# ============================================================================

def install_vm(
    linux: pathlib.Path,
    initrd: pathlib.Path,
) -> None:

    if not PUBKEY.is_file():
        die(f"SSH public key not found: {PUBKEY}")

    public_key = PUBKEY.read_text().strip()

    if not re.match(
        r"^(ssh-ed25519|ssh-rsa|ecdsa-sha2-[^ ]+) [A-Za-z0-9+/=]+",
        public_key,
    ):
        die("The supplied file does not contain a valid SSH public key.")

    key_copy = DATA_DIR / "admin_id_ed25519.pub"
    key_copy.write_text(public_key + "\n")

    # Generate an unpredictable local account password.
    # Password SSH authentication is disabled.
    random_password = secrets.token_urlsafe(32)

    password_hash = subprocess.check_output(
        ["openssl", "passwd", "-6", "-stdin"],
        input=random_password,
        text=True,
    ).strip()

    server = start_http_server()

    try:
        make_preseed(server.server_port, password_hash)

        log("Starting unattended Debian Trixie installation.")
        log("Installer output will appear in this terminal.")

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
                "console=tty0 console=ttyS0,115200n8 earlyprintk=serial,ttyS0,115200 loglevel=7 ignore_loglevel ---"
            ),

            "-netdev", "user,id=net0",
            "-device", f"e1000,netdev=net0,mac={USER_MAC}",
        ]

        result = run(QEMU, *args, check=False)

        if result.returncode != 0:
            die(
                f"Installer exited with status {result.returncode}. "
                "Installation has not been marked complete."
            )

        INSTALL_FLAG.write_text(
            "Debian Trixie installation completed.\n"
        )

        log("Debian installation completed.")

    finally:
        server.shutdown()
        server.server_close()


# ============================================================================
# Temporary TAP bridge
# ============================================================================

def sudo_ip(*args: str, check: bool = True):
    return run("sudo", "ip", *args, check=check)


def interface_exists(name: str) -> bool:
    return subprocess.run(
        ["ip", "link", "show", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ).returncode == 0


def create_network(created: dict[str, bool]) -> None:

    # Never overwrite an existing interface.
    if interface_exists(BRIDGE) or interface_exists(TAP):
        die(
            f"Refusing to overwrite existing interfaces: "
            f"{BRIDGE}, {TAP}"
        )

    sudo_ip(
        "link", "add",
        "name", BRIDGE,
        "type", "bridge",
    )
    created["bridge"] = True

    sudo_ip(
        "addr", "add",
        f"{HOST_IP}/{PREFIX}",
        "dev", BRIDGE,
    )

    sudo_ip(
        "tuntap", "add",
        "dev", TAP,
        "mode", "tap",
        "user", getpass.getuser(),
    )
    created["tap"] = True

    sudo_ip("link", "set", TAP, "master", BRIDGE)
    sudo_ip("link", "set", TAP, "up")
    sudo_ip("link", "set", BRIDGE, "up")

    log(f"Bridge {BRIDGE}: {HOST_IP}/{PREFIX}")
    log(f"TAP {TAP}: attached to bridge")


def default_uplink() -> str:
    """Return the interface carrying the host's preferred default route."""
    routes = json.loads(
        subprocess.check_output(
            ["ip", "-j", "route", "show", "default"],
            text=True,
        )
    )
    candidates = [route for route in routes if route.get("dev")]
    if not candidates:
        die("Could not determine the host's default-route uplink.")

    candidates.sort(key=lambda route: route.get("metric", 0))
    uplink = candidates[0]["dev"]

    if uplink in {"lo", BRIDGE, TAP, MACVTAP}:
        die(f"Refusing to use unsuitable uplink interface: {uplink}")

    return uplink


def create_macvtap(created: dict[str, bool]) -> int:
    """Create a macvtap endpoint on the host's physical LAN uplink."""
    uplink = default_uplink()

    if interface_exists(MACVTAP):
        die(f"Refusing to overwrite existing interface: {MACVTAP}")

    log(f"Attaching VM directly to LAN through {uplink}.")

    sudo_ip(
        "link", "add",
        "link", uplink,
        "name", MACVTAP,
        "type", "macvtap",
        "mode", "bridge",
    )
    created["macvtap"] = True
    sudo_ip("link", "set", "dev", MACVTAP, "address", USER_MAC)
    sudo_ip("link", "set", "dev", MACVTAP, "up")

    link_info = json.loads(
        subprocess.check_output(
            ["ip", "-j", "link", "show", "dev", MACVTAP],
            text=True,
        )
    )
    ifindex = link_info[0]["ifindex"]
    tap_device = pathlib.Path(f"/dev/tap{ifindex}")

    if not tap_device.exists():
        die(f"macvtap device node was not created: {tap_device}")

    # macvtap device nodes are normally root-owned. Give this temporary
    # endpoint to the invoking user so QEMU can open and inherit its FD.
    run(
        "sudo", "chown",
        f"{os.getuid()}:{os.getgid()}",
        str(tap_device),
    )

    log(f"Using {tap_device} (ifindex {ifindex}) for QEMU.")
    return os.open(tap_device, os.O_RDWR)


def destroy_network(created: dict[str, bool]) -> None:
    log("Destroying temporary network.")

    if created["tap"]:
        sudo_ip("link", "delete", TAP, check=False)
        created["tap"] = False

    if created["bridge"]:
        sudo_ip("link", "delete", BRIDGE, check=False)
        created["bridge"] = False

    if created["macvtap"]:
        sudo_ip("link", "delete", MACVTAP, check=False)
        created["macvtap"] = False

    log("Network cleanup complete.")


# ============================================================================
# Normal VM execution
# ============================================================================

def run_vm(use_lan: bool = False) -> None:

    created = {
        "bridge": False,
        "tap": False,
        "macvtap": False,
    }
    tap_fd: int | None = None

    try:
        if use_lan:
            tap_fd = create_macvtap(created)
            args = qemu_common_args() + [
                # A direct Layer-2 connection to the physical LAN.
                "-netdev", f"tap,id=net0,fd={tap_fd}",
                "-device", f"e1000,netdev=net0,mac={USER_MAC}",
                "-boot", "order=c",
            ]

            log("")
            log(f"Starting {VM_NAME} in direct-LAN mode.")
            log("The guest will request its own address from LAN DHCP.")
            log("Find its address in your DHCP server/router lease list.")
            log(f"SSH: ssh {USERNAME}@<guest-dhcp-address>")
        else:
            create_network(created)

            args = qemu_common_args() + [
                # Outbound Internet via QEMU NAT.
                "-netdev",
                (
                    f"user,id=net0,"
                    f"hostfwd=tcp:127.0.0.1:{SSH_FORWARD_PORT}-:22"
                ),
                "-device",
                f"e1000,netdev=net0,mac={USER_MAC}",

                # Host-accessible TAP network.
                "-netdev",
                f"tap,id=net1,ifname={TAP},script=no,downscript=no",
                "-device",
                f"e1000,netdev=net1,mac={TAP_MAC}",

                "-boot", "order=c",
            ]

            log("")
            log(f"Starting {VM_NAME}")
            log(f"Guest address: {GUEST_IP}")
            log(f"Host address:  {HOST_IP}")
            log("")
            log(f"SSH: ssh {USERNAME}@{GUEST_IP}")
            log(
                f"SSH fallback: ssh -p {SSH_FORWARD_PORT} "
                f"{USERNAME}@127.0.0.1"
            )

        log("")
        log("Press Ctrl+A, X to exit QEMU.")
        log("")

        if tap_fd is None:
            result = run(QEMU, *args, check=False)
        else:
            result = run(
                QEMU,
                *args,
                check=False,
                pass_fds=(tap_fd,),
            )

        if result.returncode != 0:
            die(f"QEMU exited with status {result.returncode}")

    finally:
        if tap_fd is not None:
            os.close(tap_fd)
        destroy_network(created)


# Main
# ============================================================================

def main() -> None:

    parser = argparse.ArgumentParser(
        description="Create and run the Debian Trixie development VM."
    )
    parser.add_argument(
        "--use-lan",
        action="store_true",
        help=(
            "Connect the VM directly to the host's wired LAN uplink using "
            "macvtap; the guest obtains its own DHCP address."
        ),
    )
    options = parser.parse_args()

    require_binary(QEMU, "qemu-system-x86_64")
    require_binary(QEMU_IMG, "qemu-img")
    require_binary(shutil.which("sudo"), "sudo")
    require_binary(shutil.which("ip"), "ip")
    require_binary(shutil.which("openssl"), "openssl")

    if not pathlib.Path("/dev/kvm").exists():
        die("KVM is unavailable on this host.")

    if not PUBKEY.is_file():
        die(f"Public key not found: {PUBKEY}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    log(f"VM data directory: {DATA_DIR}")

    ensure_disk()

    if not INSTALL_FLAG.exists():
        linux, initrd = download_install_media()
        install_vm(linux, initrd)

    if not INSTALL_FLAG.exists():
        die("Installation completion flag is missing.")

    log("Debian installation is already complete.")

    run_vm(use_lan=options.use_lan)


if __name__ == "__main__":
    try:
        main()

    except KeyboardInterrupt:
        log("\nInterrupted.")
        sys.exit(130)

    except Exception as exc:
        log(f"\nFATAL: {exc}")
        sys.exit(1)
