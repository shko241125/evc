"""Run the spike inside a microVM.

A microVM is a virtual machine stripped to what a Linux guest needs to boot: a
few virtio devices, a serial console, no BIOS, no PCI, no USB. Here one VM does
one job and disappears.

    host                                   guest (own kernel, own memory)
    ----------------------------------     ------------------------------------
    rootfs.ext4  read-only   ---------->   /            Ubuntu minbase, python3, git, uv
    work.ext4    read-write  ---------->   /work        clones, virtualenvs, results (persists)
    code.ext4    read-only   ---------->   /opt/evc0    this source tree, rebuilt for every run
    kernel command line      ---------->   evc.cmd=...  the one command to run
    serial console           <----------   everything the command prints

Two kinds of run, and that split is the security model:
    prepare   VM with a network card   clone repositories, download dependencies
    measure   VM with NO network card  run the repositories' code

Backends:
    firecracker   needs /dev/kvm. The intended one.
    qemu          `-M microvm`; uses KVM when present, otherwise software emulation
                  (slow, for hosts without KVM).

    python3 -m evc0.microvm doctor
    python3 -m evc0.microvm mkwork --size 12G
    python3 -m evc0.microvm prepare pluggy click
    python3 -m evc0.microvm measure pluggy click
    python3 -m evc0.microvm pull
    python3 -m evc0.microvm run [--net] -- <shell command>
    python3 -m evc0.microvm shell [--net]
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
IMG = Path(os.environ.get("EVC0_VM_DIR") or ROOT / "microvm" / "images")
ROOTFS, WORK, CODE = IMG / "rootfs.ext4", IMG / "work.ext4", IMG / "code.ext4"
MAX_CMDLINE = 1900   # x86 kernels accept 2048 bytes


def kernel_path():
    for name in ("vmlinux", "bzImage", "vmlinuz"):
        if (IMG / name).exists():
            return IMG / name
    return IMG / "vmlinux"


def pick_backend(wanted=None):
    wanted = wanted or os.environ.get("EVC0_VM_BACKEND")
    if wanted:
        return wanted
    kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
    if kvm and firecracker_bin():
        return "firecracker"
    return "qemu"


def firecracker_bin():
    return os.environ.get("FIRECRACKER") or shutil.which("firecracker")


def build_code_image():
    """Pack the source tree into a small read-only ext4 image (no root needed: mkfs.ext4 -d)."""
    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "code"
        shutil.copytree(ROOT, stage, ignore=shutil.ignore_patterns(
            "images", "results", "dist", ".git", "__pycache__", "*.pyc"))
        ca = os.environ.get("SSL_CERT_FILE")
        if proxy_for_guest("qemu") and ca and Path(ca).exists():
            (stage / ".guest").mkdir()
            shutil.copy2(ca, stage / ".guest" / "ca-bundle.crt")
        CODE.unlink(missing_ok=True)
        subprocess.run(["truncate", "-s", "64M", str(CODE)], check=True)
        subprocess.run(["mkfs.ext4", "-q", "-F", "-L", "evc-code", "-E", "root_owner=0:0", "-d", str(stage),
                        str(CODE)], check=True)


def proxy_for_guest(backend):
    """A host that reaches the internet only through a local proxy: hand the guest the same proxy.

    QEMU's user-mode network presents the host's loopback as 10.0.2.2.
    """
    p = os.environ.get("EVC0_VM_PROXY")
    if p:
        return p
    host = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or ""
    if backend == "qemu" and host.startswith("http://127.0.0.1:"):
        return host.replace("127.0.0.1", "10.0.2.2")
    return ""


def boot_args(backend, command, net):
    args = ["console=ttyS0", "reboot=k", "panic=1", "quiet", "init=/sbin/evc-init", f"evc.time={int(time.time())}"]
    if command:
        args.append("evc.cmd=" + base64.b64encode(command.encode()).decode())
    if net:
        if backend == "qemu":
            args.append("evc.net=10.0.2.15/24,10.0.2.2,10.0.2.3")
        else:
            args.append("evc.net=172.16.0.2/30,172.16.0.1," + os.environ.get("EVC0_VM_DNS", "8.8.8.8"))
        proxy = proxy_for_guest(backend)
        if proxy:
            args.append("evc.proxy=" + proxy)
    line = " ".join(args)
    if len(line) > MAX_CMDLINE:
        sys.exit(f"command too long for the kernel command line ({len(line)} bytes); put it in a script")
    return line


def firecracker_cmd(command, net, mem, vcpus, tmp):
    """Firecracker takes the whole machine as one JSON file (--config-file) and boots it at once."""
    cfg = {
        "boot-source": {"kernel_image_path": str(kernel_path()), "boot_args": boot_args("firecracker", command, net)},
        # The root device always becomes /dev/vda; Firecracker adds root=/dev/vda and ro/rw itself.
        "drives": [
            {"drive_id": "rootfs", "path_on_host": str(ROOTFS), "is_root_device": True, "is_read_only": True},
            {"drive_id": "work", "path_on_host": str(WORK), "is_root_device": False, "is_read_only": False},
            {"drive_id": "code", "path_on_host": str(CODE), "is_root_device": False, "is_read_only": True},
        ],
        "machine-config": {"vcpu_count": vcpus, "mem_size_mib": mem},
        "network-interfaces": ([{"iface_id": "eth0", "guest_mac": "06:00:AC:10:00:02",
                                 "host_dev_name": os.environ.get("EVC0_TAP", "tap0")}] if net else []),
    }
    path = Path(tmp) / "vm.json"
    path.write_text(json.dumps(cfg, indent=1))
    return [firecracker_bin(), "--no-api", "--config-file", str(path)]


def qemu_cmd(command, net, mem, vcpus, tmp):
    kvm = os.access("/dev/kvm", os.R_OK | os.W_OK)
    cmd = ["qemu-system-x86_64", "-M", "microvm,accel=" + ("kvm" if kvm else "tcg"),
           "-cpu", "host" if kvm else "max", "-m", str(mem), "-smp", str(vcpus),
           "-nodefaults", "-no-user-config", "-display", "none", "-serial", "stdio", "-monitor", "none",
           "-no-reboot", "-kernel", str(kernel_path()),
           "-append", boot_args("qemu", command, net) + " root=" + os.environ.get("EVC0_QEMU_ROOT", "/dev/vda") + " ro"]
    for name, path, ro in (("rootfs", ROOTFS, True), ("work", WORK, False), ("code", CODE, True)):
        cmd += ["-drive", f"id={name},file={path},format=raw,if=none" + (",readonly=on" if ro else ""),
                "-device", f"virtio-blk-device,drive={name}"]
    if net:
        cmd += ["-netdev", "user,id=n0", "-device", "virtio-net-device,netdev=n0"]
    return cmd


def guest_exit_code():
    """Read the exit code the guest left on the work disk, without mounting it (debugfs reads ext4 images)."""
    p = subprocess.run(["debugfs", "-R", "cat /.evc/exit", str(WORK)], capture_output=True, text=True)
    try:
        return int(p.stdout.strip())
    except ValueError:
        return 98   # the guest never got as far as writing it


def run_vm(command, net=False, backend=None, mem=2048, vcpus=2, timeout=None, interactive=False):
    backend = pick_backend(backend)
    for f in (ROOTFS, WORK, kernel_path()):
        if not f.exists():
            sys.exit(f"missing {f}. Run `python3 -m evc0.microvm doctor`.")
    build_code_image()
    t0 = time.time()
    with tempfile.TemporaryDirectory() as tmp:
        argv = (firecracker_cmd if backend == "firecracker" else qemu_cmd)(command, net, mem, vcpus, tmp)
        print(f"[microvm] backend={backend} net={'on' if net else 'OFF (no NIC)'} mem={mem}MiB vcpus={vcpus}",
              flush=True)
        try:
            p = subprocess.run(argv, timeout=timeout, stdin=None if interactive else subprocess.DEVNULL)
            vmm_rc = p.returncode
        except subprocess.TimeoutExpired:
            print(f"[microvm] timeout after {timeout}s, VM killed", flush=True)
            return 124
    code = guest_exit_code() if command else 0
    print(f"[microvm] VM gone after {time.time() - t0:.1f}s, VMM exit {vmm_rc}, guest command exit {code}", flush=True)
    return code


def mkwork(size):
    if WORK.exists():
        sys.exit(f"{WORK} exists. Delete it yourself if you want a fresh one (it holds clones and results).")
    IMG.mkdir(parents=True, exist_ok=True)
    subprocess.run(["truncate", "-s", size, str(WORK)], check=True)
    subprocess.run(["mkfs.ext4", "-q", "-F", "-L", "evc-work", "-E", "root_owner=0:0", str(WORK)], check=True)
    print(f"created {WORK} ({size}, sparse)")


def pull(dest):
    """Copy /results out of the work disk into the host's results directory."""
    dest = Path(dest)
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["debugfs", "-R", f"rdump /results {tmp}", str(WORK)], check=True, capture_output=True)
        src = Path(tmp) / "results"
        n = 0
        for f in src.rglob("*"):
            if f.is_file():
                out = dest / f.relative_to(src)
                out.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(f, out)
                n += 1
    print(f"copied {n} files from the work disk to {dest}")


def doctor():
    ok = True

    def line(good, what, fix=""):
        nonlocal ok
        ok = ok and (good or not fix.startswith("!"))
        print(f"  [{'ok' if good else '--'}] {what}" + (f"\n         -> {fix.lstrip('!')}" if not good and fix else ""))

    kvm = os.path.exists("/dev/kvm")
    kvm_rw = os.access("/dev/kvm", os.R_OK | os.W_OK)
    print("virtualization")
    line(kvm, "/dev/kvm exists", "no KVM here (cloud container, or virtualization disabled in firmware): only the slow qemu backend works")
    if kvm:
        line(kvm_rw, "/dev/kvm is readable and writable for you",
             "sudo setfacl -m u:${USER}:rw /dev/kvm   (or add yourself to the kvm group)")
    line(bool(firecracker_bin()), "firecracker binary on PATH (or $FIRECRACKER)",
         "see GUIDE.md section 2.2")
    line(bool(shutil.which("qemu-system-x86_64")), "qemu-system-x86_64 (fallback backend)",
         "optional: apt-get install qemu-system-x86")
    print("images in", IMG)
    line(kernel_path().exists(), f"guest kernel ({kernel_path().name})", "!sh microvm/get-kernel.sh")
    line(ROOTFS.exists(), "rootfs.ext4", "!sudo sh microvm/build-rootfs.sh")
    line(WORK.exists(), "work.ext4", "!python3 -m evc0.microvm mkwork --size 12G")
    print("tools")
    for tool in ("mkfs.ext4", "debugfs", "truncate"):
        line(bool(shutil.which(tool)), tool, "!apt-get install e2fsprogs coreutils")
    print("backend that would be used:", pick_backend())
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m evc0.microvm", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    def vm_opts(p):
        p.add_argument("--backend", choices=["firecracker", "qemu"])
        p.add_argument("--mem", type=int, default=2048, help="guest memory in MiB")
        p.add_argument("--vcpus", type=int, default=2)
        p.add_argument("--timeout", type=int, default=None, help="kill the VM after this many seconds")

    sub.add_parser("doctor", help="check prerequisites")
    p = sub.add_parser("mkwork", help="create the persistent work disk")
    p.add_argument("--size", default="12G")
    p = sub.add_parser("prepare", help="VM WITH network: clone repositories and build their test environments")
    p.add_argument("repos", nargs="+")
    vm_opts(p)
    p = sub.add_parser("measure", help="VM WITHOUT network: run the Phase 0 measurements")
    p.add_argument("repos", nargs="+")
    vm_opts(p)
    p = sub.add_parser("pull", help="copy results from the work disk to ./results")
    p.add_argument("dest", nargs="?", default=str(ROOT / "results"))
    p = sub.add_parser("run", help="run one shell command in a VM")
    p.add_argument("--net", action="store_true")
    vm_opts(p)
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = sub.add_parser("shell", help="interactive shell on the guest console")
    p.add_argument("--net", action="store_true")
    vm_opts(p)
    a = ap.parse_args(argv)

    if a.cmd == "doctor":
        return doctor()
    if a.cmd == "mkwork":
        return mkwork(a.size)
    if a.cmd == "pull":
        return pull(a.dest)
    kw = dict(backend=a.backend, mem=a.mem, vcpus=a.vcpus, timeout=a.timeout)
    if a.cmd == "prepare":
        return run_vm("python3 -m evc0.envsetup " + " ".join(map(shlex.quote, a.repos)), net=True, **kw)
    if a.cmd == "measure":
        return run_vm("python3 -m evc0.phase0 " + " ".join(map(shlex.quote, a.repos)), net=False, **kw)
    if a.cmd == "run":
        words = a.command[1:] if a.command[:1] == ["--"] else a.command
        if not words:
            sys.exit("give a command after --")
        return run_vm(" ".join(words) if len(words) == 1 else shlex.join(words), net=a.net, **kw)
    if a.cmd == "shell":
        return run_vm(None, net=a.net, interactive=True, **kw)


if __name__ == "__main__":
    sys.exit(main() or 0)
