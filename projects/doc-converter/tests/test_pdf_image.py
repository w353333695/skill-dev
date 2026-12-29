"""PDF→图片转换器测试（只用核心依赖 pypdfium2 + Pillow，不需要外部程序）。"""
from pathlib import Path

import pytest
from PIL import Image

from doc_converter.converters import get_converter, pdf_image
from doc_converter.converters.pdf_image import parse_pages

# 三页纯色 PDF 的页面颜色，按页序：红 / 绿 / 蓝
COLORS = ((255, 0, 0), (0, 255, 0), (0, 0, 255))


def _make_pdf(path: Path) -> Path:
    """用 Pillow 写 3 页纯色 PDF 并返回路径。resolution=72 让 1px = 1pt，页宽即 72pt。"""
    pages = [Image.new("RGB", (72, 36), color) for color in COLORS]
    pages[0].save(path, save_all=True, append_images=pages[1:], resolution=72.0)
    return path


def _sample(path: Path) -> tuple:
    """返回 (尺寸, 中心像素)。"""
    with Image.open(path) as image:
        rgb = image.convert("RGB")
        return rgb.size, rgb.getpixel((rgb.width // 2, rgb.height // 2))


def _close(actual: tuple, expected: tuple, tolerance: int = 4) -> bool:
    return len(actual) == len(expected) and all(
        abs(a - e) <= tolerance for a, e in zip(actual, expected)
    )


def _convert(src: Path, out: Path, **options):
    return get_converter("pdf", "png").convert(src, out, **options)


def test_single_page_is_written_to_output_path(tmp_path: Path):
    """page=N 只转一页，图片直接写到 output_path。"""
    src = _make_pdf(tmp_path / "s.pdf")
    out = tmp_path / "out.png"

    result = _convert(src, out, page=2)

    assert result.success, result.message
    assert result.output_path == out
    assert result.metadata["pages"] == [2]
    size, center = _sample(out)
    assert size == (200, 100)  # 72x36pt 按 200 dpi 渲染
    assert _close(center, COLORS[1])
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".png"] == ["out.png"]


def test_all_pages_are_named_by_page_number(tmp_path: Path):
    """不给页码时转全部页：文件名带真实页码，output_path 为目录，清单在 metadata。"""
    src = _make_pdf(tmp_path / "s.pdf")
    out = tmp_path / "out.png"

    result = _convert(src, out)

    assert result.success, result.message
    assert result.output_path == tmp_path
    assert not out.exists()  # 多页时 output_path 本身不生成
    assert result.metadata == {
        "pages": [1, 2, 3],
        "outputs": [str(tmp_path / f"out_{n}.png") for n in (1, 2, 3)],
    }
    for number, color in enumerate(COLORS, start=1):
        assert _close(_sample(tmp_path / f"out_{number}.png")[1], color)


def test_pages_option_selects_and_clamps(tmp_path: Path):
    """pages 支持逗号列表；区间端点超出总页数时收敛到末页；文件名用真实页码。"""
    src = _make_pdf(tmp_path / "s.pdf")
    for index, (spec, page_numbers) in enumerate((("1,3", [1, 3]), ("2-9", [2, 3]))):
        stem = f"out{index}"

        result = _convert(src, tmp_path / f"{stem}.png", pages=spec)

        assert result.success, result.message
        assert result.metadata["pages"] == page_numbers
        assert [Path(p).name for p in result.metadata["outputs"]] == [
            f"{stem}_{n}.png" for n in page_numbers
        ]


def test_page_option_takes_precedence_over_pages(tmp_path: Path):
    """page 与 pages 同时给时以 page 为准。"""
    src = _make_pdf(tmp_path / "s.pdf")
    out = tmp_path / "out.png"

    result = _convert(src, out, page=3, pages="1")

    assert result.success, result.message
    assert _close(_sample(out)[1], COLORS[2])


def test_dpi_scales_pixel_size(tmp_path: Path):
    """dpi 等比放大像素尺寸，并写进图片元数据。"""
    src = _make_pdf(tmp_path / "s.pdf")
    for dpi, expected in ((36, (36, 18)), (144, (144, 72))):
        out = tmp_path / f"out_{dpi}.png"

        result = _convert(src, out, page=1, dpi=dpi)

        assert result.success, result.message
        assert _sample(out)[0] == expected
    with Image.open(tmp_path / "out_144.png") as image:
        assert round(image.info["dpi"][0]) == 144


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("2", [2]),
        ("1-3", [1, 2, 3]),
        ("3,1,2-2", [1, 2, 3]),  # 去重并升序
        ("0-9", [1, 2, 3]),  # 区间端点收敛到首末页
        (",,", []),
    ],
)
def test_parse_pages(spec, expected):
    assert parse_pages(spec, 3) == expected


@pytest.mark.parametrize(
    ("spec", "fragment"),
    [
        ("7", "超出范围"),  # 单独写的页码超界不静默忽略
        ("abc", "无法识别的页码"),
        ("3-", "无法识别的页码"),
    ],
)
def test_parse_pages_rejects_bad_input(spec, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_pages(spec, 3)


@pytest.mark.parametrize(
    ("options", "fragment"),
    [
        ({"page": 0}, "page 超出范围 1-3"),
        ({"pages": "7"}, "页码 7 超出范围"),
        ({"dpi": 0}, "dpi 超出范围 1-1000"),
        ({"dpi": "high"}, "dpi 必须是 1-1000 的整数"),
        ({"quality": 100}, "quality 超出范围 1-95"),
    ],
)
def test_invalid_options_fail_without_writing(tmp_path: Path, options, fragment):
    """选项非法：返回失败并说明原因，不留下任何输出文件。"""
    src = _make_pdf(tmp_path / "s.pdf")

    result = _convert(src, tmp_path / "out.png", **options)

    assert not result.success
    assert fragment in result.message
    assert not list(tmp_path.glob("*.png"))


def test_page_too_large_for_dpi(tmp_path: Path, monkeypatch):
    """渲染像素数超过上限时失败并提示降低 dpi，而不是把内存耗尽。"""
    src = _make_pdf(tmp_path / "s.pdf")
    monkeypatch.setattr(pdf_image, "MAX_PIXELS", 1000)  # 默认 dpi 下本页有 20000 像素

    result = _convert(src, tmp_path / "out.png", page=1)

    assert not result.success
    assert "请降低 dpi" in result.message
    assert not list(tmp_path.glob("*.png"))


def test_jpeg_output(tmp_path: Path):
    """目标 jpg 时按扩展名输出 JPEG，quality 生效。"""
    src = _make_pdf(tmp_path / "s.pdf")
    out = tmp_path / "out.jpg"

    result = get_converter("pdf", "jpg").convert(src, out, page=1, quality=40)

    assert result.success, result.message
    with Image.open(out) as image:
        assert image.format == "JPEG"
        assert round(image.info["dpi"][0]) == 200
    assert _close(_sample(out)[1], COLORS[0], tolerance=20)


def test_output_extension_must_be_an_image_format(tmp_path: Path):
    """输出路径不带扩展名或不是图片格式（如误写成 .pdf）时报错，不触碰原文件。"""
    src = _make_pdf(tmp_path / "s.pdf")

    for name in ("out", "s.pdf"):
        result = _convert(src, tmp_path / name)

        assert not result.success
        assert "输出路径的扩展名需为 .png / .jpg / .jpeg" in result.message
    assert (tmp_path / "s.pdf").read_bytes()[:5] == b"%PDF-"  # 原文件没被覆盖
    assert not (tmp_path / "out").exists()


def test_unreadable_pdf_fails_cleanly(tmp_path: Path):
    """非 PDF 内容 / 文件不存在：返回失败并说明原因，不写输出。"""
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"not a pdf")
    out = tmp_path / "out.png"

    result = _convert(broken, out)

    assert not result.success
    assert "无法读取 PDF" in result.message
    assert not out.exists()

    result = _convert(tmp_path / "missing.pdf", out)

    assert not result.success
    assert "文件不存在" in result.message


def _make_form_pdf(path: Path) -> Path:
    """手拼一个带表单域的最小 PDF 并返回路径。

    页面 200x100pt，上面一个文本域 Rect [20 40 180 60]（PDF 坐标，原点在左下）：
    只有值、没有外观流，渲染器要先为它生成外观才画得出来。
    """
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R /AcroForm 5 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Annots [6 0 R] >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Fields [6 0 R] /DR << /Font << /Helv 4 0 R >> >> /DA (/Helv 12 Tf 0 g) >>",
        b"<< /Type /Annot /Subtype /Widget /FT /Tx /T (name) /V (Hello form) /Rect [20 40 180 60] "
        b"/P 3 0 R /DA (/Helv 12 Tf 0 g) /F 4 >>",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(data))
        data += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    xref = len(data)
    data += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        data += b"%010d 00000 n \n" % offset
    data += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (
        len(objects) + 1,
        xref,
    )
    path.write_bytes(bytes(data))
    return path


def test_form_field_value_is_rendered(tmp_path: Path):
    """含表单域的 PDF 要先初始化表单环境，否则已填的值渲染成空白且不报错。"""
    src = _make_form_pdf(tmp_path / "form.pdf")
    out = tmp_path / "out.png"

    result = _convert(src, out, page=1)

    assert result.success, result.message
    with Image.open(out) as image:
        ink = image.convert("L").point(lambda v: 255 if v < 200 else 0)
    assert ink.getbbox() is not None  # 不初始化表单环境时整页是空白
    # 墨迹应落在文本域内：Rect [20 40 180 60] 换算到 200 dpi 约为 x 56-500、y 111-167
    left, top, right, bottom = ink.getbbox()
    assert 55 <= left and top >= 110 and right <= 501 and bottom <= 168, (left, top, right, bottom)
