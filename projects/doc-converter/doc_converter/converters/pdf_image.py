"""PDF → PNG/JPEG 转换器。

用 pypdfium2（PDFium 渲染引擎，Chrome 同款）把 PDF 页面光栅化为图片。
pypdfium2 自带预编译二进制，不依赖 poppler/chromium 等外部程序。
"""

from __future__ import annotations

import logging
import traceback
from pathlib import Path

from .base import BaseConverter, ConvertResult, register

logger = logging.getLogger(__name__)

DEFAULT_DPI = 200
MAX_DPI = 1000
# 单页像素上限（约 300MB 的 RGB 位图）。超大页面配上高 dpi 会把内存耗尽、进程被系统
# 直接杀掉，CLI 拿不到任何报错；在这里提前拦住并给出可操作的提示。
MAX_PIXELS = 120_000_000
DEFAULT_QUALITY = 90


class _OptionError(ValueError):
    """选项值非法（页码、dpi 等）；消息直接展示给用户。"""


def _int_option(options: dict, key: str, default: int, low: int, high: int) -> int:
    """取整数选项并校验范围，非法时抛 _OptionError。"""
    raw = options.get(key, default)
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        raise _OptionError(f"{key} 必须是 {low}-{high} 的整数，当前: {raw!r}") from None
    if not low <= value <= high:
        raise _OptionError(f"{key} 超出范围 {low}-{high}，当前: {raw!r}")
    return value


def parse_pages(spec: str, total: int) -> list[int]:
    """把页码选项解析为升序去重的页码列表（页码从 1 起，total 为总页数）。

    支持 ``"1"``、``"1-3"``、``"1,3,5-7"`` 及其混写。区间端点超出总页数时收敛到
    首末页（"1-99" 常用来表示全部）；单独写的页码超界则报错——多半是写错了，不静默忽略。
    """
    pages: set[int] = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        lo, sep, hi = part.partition("-")
        try:
            first = int(lo)
            last = int(hi) if sep else first
        except ValueError:
            raise _OptionError(f"无法识别的页码 {part!r}（应形如 1、1-3、1,3,5-7）") from None
        if sep:
            pages.update(range(max(first, 1), min(last, total) + 1))
        elif 1 <= first <= total:
            pages.add(first)
        else:
            raise _OptionError(f"页码 {first} 超出范围（共 {total} 页）")
    return sorted(pages)


def _select_pages(options: dict, total: int) -> list[int]:
    """按 page / pages 选项选出要转换的页码；都不给时取全部页。"""
    if "page" in options:
        return [_int_option(options, "page", 1, 1, total)]
    return parse_pages(options.get("pages") or f"1-{total}", total)


def _done(written: list[Path]) -> str:
    """失败消息的尾巴：中途失败时说明已经生成了哪些文件（不删除已生成的成果）。"""
    if not written:
        return ""
    return f"；已生成 {len(written)} 张: {', '.join(str(p) for p in written)}"


def _save(image, target: Path, dpi: int, quality: int) -> None:
    """按目标扩展名保存；JPEG 不支持透明通道，写入前统一转成 RGB。"""
    save_kwargs = {"dpi": (dpi, dpi)}
    if target.suffix.lower() in (".jpg", ".jpeg"):
        if image.mode != "RGB":
            image = image.convert("RGB")
        save_kwargs["quality"] = quality
    image.save(target, **save_kwargs)


@register
class PdfToImage(BaseConverter):
    """PDF 转 PNG/JPEG 图片（按页输出，白底，沿用页面自带的旋转方向）"""

    name = "pdf-image"
    source_formats = ["pdf"]
    target_formats = ["png", "jpeg", "jpg"]
    description = "PDF 转 PNG/JPEG 图片 (PDFium 渲染，按页输出)"
    dependencies = ["pypdfium2", "Pillow"]

    def convert(self, input_path: Path, output_path: Path, **options) -> ConvertResult:
        """把 PDF 的指定页渲染为图片。

        输出格式以 output_path 的扩展名为准（.png / .jpg / .jpeg）。

        Args:
            input_path: PDF 文件路径
            output_path: 输出图片路径
            **options:
                page: 只转这一页（从 1 起）；给了 page 时忽略 pages
                pages: 页码，支持 1 / 1-3 / 1,3,5-7 混写（默认全部页）
                dpi: 分辨率（默认 200，范围 1-1000）
                quality: JPEG 质量 1-95（默认 90；输出 PNG 时忽略）

        Returns:
            ConvertResult。只转一页时图片写到 output_path；转多页时每页一个文件，
            写成 <output_path 主名>_<页码>.<扩展名>，output_path 本身不生成，
            此时 output_path 字段为所在目录，全部文件路径在 metadata["outputs"]。

        不向外抛异常：打不开 PDF、选项非法、渲染失败都返回 success=False，
        原因写在 message 里。
        """
        # 延迟导入：converters/ 下的模块在包导入时全部被加载，顶层 import 会在缺依赖时
        # 拖垮整个包（其它转换器也用不了）。
        import pypdfium2 as pdfium

        try:
            dpi = _int_option(options, "dpi", DEFAULT_DPI, 1, MAX_DPI)
            quality = _int_option(options, "quality", DEFAULT_QUALITY, 1, 95)
            if output_path.suffix.lower() not in (".png", ".jpg", ".jpeg"):
                raise _OptionError(
                    "输出路径的扩展名需为 .png / .jpg / .jpeg，"
                    f"才能确定图片格式，当前: {output_path.name}"
                )
            pdf = pdfium.PdfDocument(str(input_path))
        except _OptionError as exc:
            return ConvertResult(False, message=f"[PdfToImage.convert] {exc}")
        except FileNotFoundError:
            return ConvertResult(
                False, message=f"[PdfToImage.convert] 文件不存在: {input_path}"
            )
        except Exception as exc:
            logger.error(
                "[PdfToImage.convert] 打开 PDF 失败: %s\n%s", input_path, traceback.format_exc()
            )
            return ConvertResult(
                False,
                message=(
                    f"[PdfToImage.convert] 无法读取 PDF（文件损坏、不是 PDF，或已加密需要密码）: {exc}"
                ),
            )

        written: list[Path] = []
        number = None  # 中途失败时用来说明卡在哪一页
        try:
            with pdf:
                # 含表单域的 PDF 要先初始化表单环境，渲染时才会画出表单内容
                if pdf.get_formtype() != pdfium.raw.FORMTYPE_NONE:
                    pdf.init_forms()
                total = len(pdf)
                pages = _select_pages(options, total)
                if not pages:
                    raise _OptionError(
                        f"没有可转换的页面（PDF 共 {total} 页，pages={options.get('pages')!r}）"
                    )
                single = len(pages) == 1
                output_path.parent.mkdir(parents=True, exist_ok=True)

                for number in pages:
                    page = pdf[number - 1]
                    width, height = page.get_size()
                    if width * height * (dpi / 72) ** 2 > MAX_PIXELS:
                        raise _OptionError(
                            f"第 {number} 页按 {dpi} dpi 渲染会超过 {MAX_PIXELS // 1_000_000} "
                            "百万像素，请降低 dpi"
                        )
                    image = page.render(scale=dpi / 72).to_pil()
                    page.close()
                    target = (
                        output_path
                        if single
                        else output_path.with_name(f"{output_path.stem}_{number}{output_path.suffix}")
                    )
                    _save(image, target, dpi, quality)
                    size = image.size
                    written.append(target)
        except _OptionError as exc:
            return ConvertResult(False, message=f"[PdfToImage.convert] {exc}{_done(written)}")
        except Exception as exc:
            logger.error(
                "[PdfToImage.convert] PDF 转图片失败: %s\n%s", input_path, traceback.format_exc()
            )
            page_note = f"（第 {number} 页）" if number is not None else ""
            return ConvertResult(
                False,
                message=f"[PdfToImage.convert] PDF 转图片失败{page_note}: {exc}{_done(written)}",
            )

        if single:
            return ConvertResult(
                True,
                output_path=written[0],
                message=f"PDF 第 {pages[0]} 页已转为图片 ({size[0]}x{size[1]}, {dpi} dpi)",
                metadata={"pages": pages},
            )
        label = ",".join(map(str, pages))
        if len(pages) > 30:
            label = f"{pages[0]}…{pages[-1]}"
        return ConvertResult(
            True,
            output_path=output_path.parent,
            message=(
                f"已生成 {len(written)} 张图片（第 {label} 页）: "
                f"{output_path.stem}_<页码>{output_path.suffix}"
            ),
            metadata={"pages": pages, "outputs": [str(p) for p in written]},
        )
