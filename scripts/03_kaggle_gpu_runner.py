#!/usr/bin/env python3
"""Push / poll / pull a Kaggle GPU kernel from the command line.

Wraps a render script into a Kaggle *script* kernel, requests a GPU (T4 class),
pushes it, waits for a terminal status, then downloads the outputs.

Examples
--------
    # push + wait + pull
    python scripts/03_kaggle_gpu_runner.py run \
        --kernel-id live-host/myarchitect-render \
        --script scripts/02_build_blender_scene.py \
        --include build/spec.json \
        --out renders/

    # manage an existing kernel
    python scripts/03_kaggle_gpu_runner.py status --kernel-id live-host/myarchitect-render
    python scripts/03_kaggle_gpu_runner.py pull   --kernel-id live-host/myarchitect-render --out renders/

Authentication: place ``~/.kaggle/kaggle.json`` or export ``KAGGLE_USERNAME``
and ``KAGGLE_KEY``.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

LOG = logging.getLogger("arch3d.kaggle")

BOOTSTRAP = '''\
import subprocess, sys, pathlib
_PKGS = {pkgs!r}
if _PKGS:
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", *_PKGS],
                   check=False)
_code = pathlib.Path(__file__).with_name("job.py").read_text()
exec(compile(_code, "job.py", "exec"),
     {{"__name__": "__main__", "__file__": "job.py"}})
'''


def kaggle_cmd() -> list[str]:
    exe = shutil.which("kaggle")
    if exe:
        return [exe]
    try:
        import kaggle  # noqa: F401
    except ImportError as exc:
        raise SystemExit(
            "kaggle is not installed: python -m pip install kaggle"
        ) from exc
    return [sys.executable, "-m", "kaggle"]


def check_credentials() -> None:
    if os.environ.get("KAGGLE_USERNAME") and os.environ.get("KAGGLE_KEY"):
        return
    if (Path.home() / ".kaggle" / "kaggle.json").exists():
        return
    LOG.warning(
        "no Kaggle credentials found; set ~/.kaggle/kaggle.json or "
        "KAGGLE_USERNAME/KAGGLE_KEY"
    )


def run(cmd: list[str], check: bool = True) -> str:
    LOG.debug("$ %s", " ".join(shlex.quote(c) for c in cmd))
    proc = subprocess.run(cmd, text=True, capture_output=True)
    if proc.stdout:
        LOG.debug(proc.stdout.rstrip())
    if proc.returncode != 0:
        message = (proc.stderr or proc.stdout or "").strip()
        if check:
            raise RuntimeError(f"command failed ({proc.returncode}): {message}")
        LOG.warning("command failed (%d): %s", proc.returncode, message)
    return proc.stdout


def write_metadata(kernel_dir: Path, kernel_id: str, title: str,
                   code_file: str, *, datasets, accelerator, internet: bool,
                   private: bool) -> None:
    meta = {
        "id": kernel_id,
        "title": title,
        "code_file": code_file,
        "language": "python",
        "kernel_type": "script",
        "is_private": private,
        "enable_gpu": True,
        "enable_internet": internet,
        "dataset_sources": list(datasets),
        "competition_sources": [],
        "kernel_sources": [],
    }
    if accelerator:
        meta["machine_shape"] = accelerator
    (kernel_dir / "kernel-metadata.json").write_text(
        json.dumps(meta, indent=2) + "\n"
    )


def prepare(kernel_dir: Path, script: Path, pips, includes) -> str:
    for item in includes:
        src = Path(item)
        if not src.exists():
            raise SystemExit(f"include not found: {src}")
        shutil.copy2(src, kernel_dir / src.name)
    if pips:
        (kernel_dir / "job.py").write_text(script.read_text())
        (kernel_dir / "main.py").write_text(BOOTSTRAP.format(pkgs=list(pips)))
        return "main.py"
    shutil.copy2(script, kernel_dir / "main.py")
    return "main.py"


def push(kernel_dir: Path) -> str:
    out = run(kaggle_cmd() + ["kernels", "push", "-p", str(kernel_dir)])
    LOG.info("push: %s", out.strip() or "(no output)")
    return out


def status(kernel_id: str) -> str:
    out = run(kaggle_cmd() + ["kernels", "status", kernel_id])
    return out.strip()


def is_terminal(text: str) -> bool:
    low = text.lower()
    return any(word in low for word in ("complete", "error", "failed", "cancelled"))


def wait_for(kernel_id: str, timeout: int, interval: int) -> str:
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        last = status(kernel_id)
        LOG.info("status: %s", last)
        low = last.lower()
        if "complete" in low:
            return last
        if "error" in low or "failed" in low or "cancelled" in low:
            raise RuntimeError(f"kernel finished with an error: {last}")
        time.sleep(interval)
    raise TimeoutError(f"kernel did not finish within {timeout}s (last: {last})")


def pull(kernel_id: str, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    run(kaggle_cmd() + ["kernels", "output", kernel_id, "-p", str(out_dir)])
    LOG.info("downloaded outputs to %s", out_dir)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--kernel-id", required=True,
                        help="owner/kernel-slug, e.g. live-host/myarchitect-render")

    p_run = sub.add_parser("run", parents=[common],
                           help="push, wait, then pull outputs")
    p_run.add_argument("--script", type=Path, required=True,
                       help="render/job script to run on Kaggle")
    p_run.add_argument("--out", type=Path, default=Path("renders"),
                       help="local output directory (default: renders/)")
    p_run.add_argument("--title", default=None)
    p_run.add_argument("--dataset", action="append", default=[],
                       help="dataset source owner/dataset (repeatable)")
    p_run.add_argument("--include", action="append", default=[],
                       help="extra file to upload (e.g. build/spec.json)")
    p_run.add_argument("--pip", action="append", default=[],
                       help="pip package to install before the job (repeatable)")
    p_run.add_argument("--accelerator", default=None,
                       help="optional Kaggle machine_shape, e.g. NvidiaTeslaT4")
    p_run.add_argument("--timeout", type=int, default=3 * 60 * 60,
                       help="max seconds to wait (default: 10800)")
    p_run.add_argument("--interval", type=int, default=30,
                       help="poll interval seconds (default: 30)")
    p_run.add_argument("--no-internet", action="store_true")
    p_run.add_argument("--public", action="store_true",
                       help="make the kernel public (default: private)")
    p_run.add_argument("--keep-dir", action="store_true",
                       help="keep the generated kernel directory")

    p_status = sub.add_parser("status", parents=[common], help="print kernel status")
    p_status.add_argument("--wait", action="store_true", help="poll until terminal")
    p_status.add_argument("--timeout", type=int, default=3 * 60 * 60)
    p_status.add_argument("--interval", type=int, default=30)

    p_pull = sub.add_parser("pull", parents=[common], help="download kernel outputs")
    p_pull.add_argument("--out", type=Path, default=Path("renders"))
    return parser


def cmd_run(args) -> int:
    check_credentials()
    if not args.script.exists():
        raise SystemExit(f"script not found: {args.script}")
    title = args.title or args.kernel_id.split("/")[-1].replace("-", " ").title()

    kernel_dir = Path(tempfile.mkdtemp(prefix="arch3d-kernel-"))
    try:
        code_file = prepare(kernel_dir, args.script, args.pip, args.include)
        write_metadata(
            kernel_dir, args.kernel_id, title, code_file,
            datasets=args.dataset, accelerator=args.accelerator,
            internet=not args.no_internet, private=not args.public,
        )
        LOG.info("prepared kernel in %s", kernel_dir)
        push(kernel_dir)
        result = wait_for(args.kernel_id, args.timeout, args.interval)
        LOG.info("finished: %s", result)
        pull(args.kernel_id, args.out)
    finally:
        if args.keep_dir:
            LOG.info("kept kernel directory: %s", kernel_dir)
        else:
            shutil.rmtree(kernel_dir, ignore_errors=True)
    return 0


def cmd_status(args) -> int:
    check_credentials()
    if args.wait:
        print(wait_for(args.kernel_id, args.timeout, args.interval))
    else:
        print(status(args.kernel_id))
    return 0


def cmd_pull(args) -> int:
    check_credentials()
    pull(args.kernel_id, args.out)
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    LOG.setLevel(logging.DEBUG if args.verbose else logging.INFO)
    return {"run": cmd_run, "status": cmd_status, "pull": cmd_pull}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
