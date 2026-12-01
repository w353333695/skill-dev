from docx import Document

from doc_converter.converters.docx_pdf import DocxToPdfConverter


def test_check_dependencies_reports_libreoffice(monkeypatch, tmp_path):
    converter = DocxToPdfConverter()
    monkeypatch.setattr(
        "doc_converter.converters.docx_pdf.find_libreoffice",
        lambda: tmp_path / "soffice",
    )
    assert converter.check_dependencies() == (True, [])

    monkeypatch.setattr(
        "doc_converter.converters.docx_pdf.find_libreoffice",
        lambda: None,
    )
    assert converter.check_dependencies() == (False, ["LibreOffice/soffice"])


def test_rejects_non_libreoffice_engine(tmp_path):
    result = DocxToPdfConverter().convert(
        tmp_path / "input.docx",
        tmp_path / "output.pdf",
        engine="pandoc",
    )
    assert not result.success
    assert "engine=libreoffice" in result.message


def test_prepare_input_infers_title_without_modifying_source(tmp_path):
    source = tmp_path / "source.docx"
    document = Document()
    document.add_heading("验收手册", level=1)
    document.save(source)

    workdir = tmp_path / "work"
    workdir.mkdir()
    working_input = DocxToPdfConverter()._prepare_input(source, workdir, True)

    assert Document(str(source)).core_properties.title == ""
    assert Document(str(working_input)).core_properties.title == "验收手册"
