"""Word 转 PDF 转换器。

优先复用系统 LibreOffice；开发工作区也可使用 project 内的便携 LibreOffice。
该路径直接渲染 OOXML，避免先转 Markdown 造成标题、编号和版式语义丢失。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from .base import BaseConverter, ConvertResult, register


def _candidate_from_directory(directory: Path) -> Path | None:
    """在 LibreOffice 安装目录中查找官方启动脚本。"""
    direct = directory / "program" / "soffice"
    if direct.is_file():
        return direct
    matches = sorted(directory.glob("opt/libreoffice*/program/soffice"))
    return matches[-1] if matches else None


def find_libreoffice() -> Path | None:
    """按环境变量、PATH、项目内便携安装的顺序查找 soffice。"""
    configured = os.environ.get("DOC_CONVERTER_LIBREOFFICE")
    if configured:
        path = Path(configured).expanduser()
        candidate = _candidate_from_directory(path) if path.is_dir() else path
        if candidate and candidate.is_file():
            return candidate

    executable = shutil.which("soffice")
    if executable:
        return Path(executable)

    project_root = Path(__file__).resolve().parents[2]
    for pattern in (
        ".local/libreoffice/opt/libreoffice*/program/soffice",
        ".local/libreoffice/program/soffice",
    ):
        matches = sorted(project_root.glob(pattern))
        if matches:
            return matches[-1]
    return None


def _subprocess_environment(soffice: Path) -> dict[str, str]:
    """为便携 LibreOffice 补齐运行库路径，并强制无界面渲染后端。"""
    env = os.environ.copy()
    env["SAL_USE_VCLPLUGIN"] = "svp"
    library_dirs = [str(soffice.parent)]
    project_root = Path(__file__).resolve().parents[2]
    for runtime_dir in (
        project_root / ".local" / "downloads" / "runtime-root" / "usr" / "lib" / "x86_64-linux-gnu",
        project_root / ".local" / "libreoffice-runtime" / "usr" / "lib" / "x86_64-linux-gnu",
    ):
        if runtime_dir.is_dir():
            library_dirs.append(str(runtime_dir))
    existing = env.get("LD_LIBRARY_PATH")
    if existing:
        library_dirs.append(existing)
    env["LD_LIBRARY_PATH"] = ":".join(library_dirs)
    return env


@register
class DocxToPdfConverter(BaseConverter):
    """Word 文档转 PDF（LibreOffice 高保真渲染）。"""

    name = "docx-pdf"
    source_formats = ["docx"]
    target_formats = ["pdf"]
    description = "Word 转 PDF (LibreOffice 高保真渲染，保留标题/表格/图片/分页)"
    dependencies = []
    install_hint = (
        "安装 LibreOffice 后重试，或设置 DOC_CONVERTER_LIBREOFFICE 指向 soffice；"
        "macOS: brew install --cask libreoffice，Debian/Ubuntu: apt install libreoffice-writer"
    )

    def check_dependencies(self) -> tuple[bool, list[str]]:
        """检查外部 LibreOffice 是否可用。"""
        if find_libreoffice():
            return True, []
        return False, ["LibreOffice/soffice"]

    def _prepare_input(self, input_path: Path, workdir: Path, infer_title: bool) -> Path:
        """必要时复制 DOCX 并补写 PDF 元数据标题，不修改源文件。"""
        working_input = workdir / input_path.name
        shutil.copyfile(input_path, working_input)
        if not infer_title:
            return working_input

        from docx import Document

        document = Document(str(working_input))
        if document.core_properties.title:
            return working_input
        heading = next(
            (
                paragraph.text.strip()
                for paragraph in document.paragraphs
                if paragraph.style is not None
                and paragraph.style.name in {"Title", "Heading 1"}
                and paragraph.text.strip()
            ),
            "",
        )
        if heading:
            document.core_properties.title = heading
            document.save(str(working_input))
        return working_input

    def convert(self, input_path: Path, output_path: Path, **options) -> ConvertResult:
        """渲染 Word 文档为 PDF。

        Options:
            infer_title: DOCX 元数据标题为空时，从 Title/Heading 1 推断标题（默认 true）
            timeout: LibreOffice 单次转换超时秒数（默认 120）
            engine: 显式指定引擎；当前仅支持 libreoffice
        """
        engine = options.get("engine", "libreoffice")
        if engine != "libreoffice":
            return ConvertResult(
                success=False,
                message=f"docx→pdf 仅支持 engine=libreoffice，当前为: {engine}",
            )

        soffice = find_libreoffice()
        if not soffice:
            return ConvertResult(success=False, message=self.install_hint)

        infer_title = options.get("infer_title", True)
        timeout = int(options.get("timeout", 120))
        output_path.parent.mkdir(parents=True, exist_ok=True)

        try:
            with tempfile.TemporaryDirectory(
                prefix=".doc-converter-lo-",
                dir=str(output_path.parent.resolve()),
            ) as temporary_dir:
                workdir = Path(temporary_dir)
                working_input = self._prepare_input(input_path, workdir, infer_title)
                command = [
                    str(soffice),
                    "--headless",
                    "--norestore",
                    "--nologo",
                    "--nolockcheck",
                    f"-env:UserInstallation={workdir.as_uri()}",
                    "--convert-to",
                    "pdf:writer_pdf_Export",
                    "--outdir",
                    str(workdir),
                    str(working_input),
                ]
                result = subprocess.run(
                    command,
                    cwd=str(soffice.parent),
                    env=_subprocess_environment(soffice),
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    check=False,
                )
                generated = working_input.with_suffix(".pdf")
                if result.returncode != 0 or not generated.is_file():
                    detail = (result.stderr or result.stdout).strip()
                    return ConvertResult(
                        success=False,
                        message=f"LibreOffice 转换失败 (exit={result.returncode}): {detail[:1000]}",
                    )
                shutil.move(str(generated), output_path)
        except subprocess.TimeoutExpired:
            return ConvertResult(
                success=False,
                message=f"LibreOffice 转换超时（{timeout}s），可用 --options timeout=240 提高",
            )
        except Exception as exc:
            return ConvertResult(success=False, message=f"docx→pdf 失败: {exc}")

        return ConvertResult(
            success=True,
            output_path=output_path,
            message="Word 已转为 PDF (LibreOffice 高保真渲染)",
        )
