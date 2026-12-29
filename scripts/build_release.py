"""Make the zip that is installed on another machine: python scripts/build_release.py

Only files of the last commit and the models named below go in, so nothing private can.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "MTSmartMinutes"
# Where a file of the repository goes in the package. A folder brings everything below it.
FILES = {
    "installer/install.bat": "install.bat",
    "installer/startUI.bat": "startUI.bat",
    "installer/THIRD-PARTY.txt": "THIRD-PARTY.txt",
    "installer/install.ps1": "installer/install.ps1",
    "config/default.toml": "config/default.toml",
    "constraints.txt": "constraints.txt",
    "pyproject.toml": "pyproject.toml",
    "src/": "src/",
}
GUIDE = "doc/07-install-guide.md"
NEW_PAGE = "ถ้าติดปัญหา"  # the heading that starts the second page of the guide
VISAI = "pythaiasr/visai-openspeech-offline-flash-preview-onnx"
PYANNOTE = "diarization/segmentation/sherpa-onnx-pyannote-segmentation-3-0"
MODELS = [
    f"{VISAI}/cross_kv3.int8.onnx",
    f"{VISAI}/dec_lean_argmax.int8.onnx",
    f"{VISAI}/dec_prefill_argmax.int8.onnx",
    f"{VISAI}/encoder5.int8.onnx",
    f"{VISAI}/spec.json",
    f"{VISAI}/tokenizer.model",
    f"{PYANNOTE}/LICENSE",
    f"{PYANNOTE}/model.onnx",
    "diarization/embedding/wespeaker_en_voxceleb_CAM++.onnx",
]


def _git(*arguments: str) -> bytes:
    return subprocess.run(["git", *arguments], cwd=ROOT, capture_output=True, check=True).stdout


def package_files() -> dict[str, bytes]:
    """Everything except the models and the guide, by its name in the package."""
    result = {}
    for path in _git("ls-tree", "-r", "-z", "--name-only", "HEAD").decode().split("\0"):
        for source, target in FILES.items():
            if path == source or (source.endswith("/") and path.startswith(source)):
                data = _git("show", f"HEAD:{path}")
                if path.endswith((".bat", ".ps1", ".txt", ".toml")):  # for Notepad and cmd
                    data = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                result[target + path[len(source) :]] = data
    return result


def write_guide(markdown: str, path: Path) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "windows" if sys.platform == "win32" else "offscreen")
    from PySide6.QtCore import QMarginsF, QSizeF
    from PySide6.QtGui import (
        QColor,
        QFont,
        QGuiApplication,
        QPageLayout,
        QPageSize,
        QPdfWriter,
        QTextCursor,
        QTextDocument,
        QTextFormat,
        QTextFrameFormat,
        QTextLength,
        QTextTable,
    )

    _app = QGuiApplication.instance() or QGuiApplication([])
    writer = QPdfWriter(str(path))
    writer.setTitle("MTSmartMinutes")
    writer.setResolution(96)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setPageMargins(QMarginsF(16, 16, 16, 16), QPageLayout.Unit.Millimeter)
    document = QTextDocument()
    document.setDefaultFont(QFont("Leelawadee UI", 11))
    document.setMarkdown(markdown)
    for frame in document.rootFrame().childFrames():
        if isinstance(frame, QTextTable):
            style = frame.format().toTableFormat()
            style.setCellPadding(5)
            style.setBorder(1)
            style.setBorderBrush(QColor("#c4c8cc"))
            style.setBorderCollapse(True)
            style.setBorderStyle(QTextFrameFormat.BorderStyle.BorderStyle_Solid)
            style.setWidth(QTextLength(QTextLength.Type.PercentageLength, 100))
            frame.setFormat(style)
    cursor = QTextCursor(document)
    while cursor.movePosition(QTextCursor.MoveOperation.NextBlock):
        if cursor.blockFormat().headingLevel():
            style = cursor.blockFormat()
            style.setTopMargin(18)
            if cursor.block().text() == NEW_PAGE:
                style.setPageBreakPolicy(QTextFormat.PageBreakFlag.PageBreak_AlwaysBefore)
            cursor.setBlockFormat(style)
    area = writer.pageLayout().paintRectPixels(96)
    document.setPageSize(QSizeF(area.width(), area.height()))
    document.print_(writer)


def main() -> int:
    if _git("status", "--porcelain", "--untracked-files=no").strip():
        print("error: commit first; the package is made from the last commit", file=sys.stderr)
        return 1
    from mtsmartminutes.core.config import load_config

    models = Path(load_config().app.data_dir) / "models"
    missing = [name for name in MODELS if not (models / name).is_file()]
    if missing:
        print("error: missing models: " + ", ".join(missing), file=sys.stderr)
        return 1
    files = package_files()
    version = tomllib.loads(files["pyproject.toml"].decode())["project"]["version"]
    commit = _git("rev-parse", "--short", "HEAD").decode().strip()
    files["VERSION.txt"] = f"{NAME} {version} ({commit})\r\n".encode()
    out = ROOT / "dist"
    out.mkdir(exist_ok=True)
    guide = out / "INSTALL-GUIDE.pdf"
    write_guide((ROOT / GUIDE).read_text(encoding="utf-8"), guide)
    files["INSTALL-GUIDE.pdf"] = guide.read_bytes()

    sums = []
    package = out / f"{NAME}-{version}-setup.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(files.items()):
            archive.writestr(f"{NAME}/{name}", data)
        for name in MODELS:
            with (models / name).open("rb") as file:
                sums.append(f"{hashlib.file_digest(file, 'sha256').hexdigest()}  {name}")
            # Models hardly get smaller; storing them makes unpacking quick.
            kind = zipfile.ZIP_STORED if name.endswith(".onnx") else zipfile.ZIP_DEFLATED
            archive.write(models / name, f"{NAME}/models/{name}", kind)
        archive.writestr(f"{NAME}/models.sha256", "\r\n".join(sums) + "\r\n")
    with package.open("rb") as file:
        digest = hashlib.file_digest(file, "sha256").hexdigest()
    print(f"{package}\n{package.stat().st_size / 2**20:.0f} MB, {commit}, sha256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
