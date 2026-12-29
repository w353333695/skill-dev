"""CLI 子命令冒烟测试（除 pdf→图片 一组端到端用例外，不触发实际转换）。"""
from click.testing import CliRunner
from PIL import Image

from doc_converter.cli import main


def test_version():
    r = CliRunner().invoke(main, ["version"])
    assert r.exit_code == 0
    assert r.output.strip()  # 有版本号输出


def test_list():
    r = CliRunner().invoke(main, ["list"])
    assert r.exit_code == 0
    assert "csv-excel" in r.output
    assert "json-csv" in r.output
    assert "pdf-image" in r.output


def test_check_docx_pdf():
    r = CliRunner().invoke(main, ["check", "docx", "pdf"])
    assert r.exit_code == 0
    assert "docx-pdf" in r.output


def test_check_pdf_png():
    """pdf→图片 属核心依赖，装好即就绪（check 不报缺依赖）。"""
    r = CliRunner().invoke(main, ["check", "pdf", "png"])
    assert r.exit_code == 0
    assert "pdf-image" in r.output
    assert "缺少依赖" not in r.output


def test_check_supported():
    r = CliRunner().invoke(main, ["check", "csv", "xlsx"])
    assert r.exit_code == 0
    assert "csv-excel" in r.output


def test_check_unsupported():
    r = CliRunner().invoke(main, ["check", "xxx", "yyy"])
    assert r.exit_code == 1  # 不支持的转换 -> 非零退出


def test_check_accepts_file_path():
    """check 传文件路径时自动取扩展名（容错用法）。"""
    r = CliRunner().invoke(main, ["check", "tmp/a.md", "docx"])
    assert r.exit_code == 0
    assert "md-docx" in r.output


def _two_page_pdf(tmp_path):
    """红、绿两页的 PDF（resolution=72 让 1px = 1pt），返回路径。"""
    pdf = tmp_path / "s.pdf"
    Image.new("RGB", (72, 36), (255, 0, 0)).save(
        pdf,
        save_all=True,
        append_images=[Image.new("RGB", (72, 36), (0, 255, 0))],
        resolution=72.0,
    )
    return pdf


def test_convert_pdf_page_to_png(tmp_path):
    """端到端：--options page=N 经 CLI 解析后生效，退出码 0 并打印输出路径。"""
    pdf = _two_page_pdf(tmp_path)
    out = tmp_path / "out.png"

    r = CliRunner().invoke(
        main, ["convert", str(pdf), "-t", "png", "-o", str(out), "--options", "page=2"]
    )

    assert r.exit_code == 0, r.output
    assert "[OK]" in r.output
    assert str(out) in r.output
    with Image.open(out) as image:
        rgb = image.convert("RGB")
        assert rgb.size == (200, 100)
        assert rgb.getpixel((100, 50))[1] > 240  # 第 2 页是绿色


def test_convert_pdf_rejects_page_out_of_range(tmp_path):
    """页码超界：退出码 1，stderr 给出原因，不写输出文件。"""
    pdf = _two_page_pdf(tmp_path)
    out = tmp_path / "out.png"

    r = CliRunner().invoke(main, ["convert", str(pdf), "-t", "png", "-o", str(out), "--options", "page=9"])

    assert r.exit_code == 1
    assert "[ERROR]" in r.output
    assert "page 超出范围 1-2" in r.output
    assert not out.exists()


def test_doctor():
    r = CliRunner().invoke(main, ["doctor"])
    assert r.exit_code == 0
    assert "转换器依赖" in r.output
    assert "chromium" in r.output  # 大件检测段
