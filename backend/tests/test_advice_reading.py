"""简历提取只用合成文件，任何不可靠结果都应回到人工粘贴。"""

from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.advice.reading import read_resume
from app.workspace.store import JobInputError


@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030"])
def test_text_reading(tmp_path, encoding):
    path = tmp_path / "a"
    path.write_bytes("项目\r\n工具路由".encode(encoding))
    assert read_resume(path, "简历.MD") == "项目\n工具路由"
    assert read_resume(path.read_bytes(), "文档.txt") == "项目\n工具路由"


def test_docx_body_only_ignores_revisions_and_instructions(tmp_path):
    path = tmp_path / "a"
    body = """
    <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
      <w:body>
        <w:p><w:r><w:t>工具</w:t></w:r><w:r><w:t>路由</w:t></w:r></w:p>
        <w:del><w:r><w:t>已删除</w:t></w:r></w:del>
        <w:r><w:rPr><w:vanish/></w:rPr><w:t>隐藏字段</w:t></w:r>
        <w:r><w:instrText>外部链接</w:instrText></w:r>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>查询重试</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
      </w:body>
    </w:document>
    """
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", body)
        archive.writestr("word/comments.xml", "只在本机")
    assert read_resume(path, "简历.docx") == "工具路由\n查询重试"
    assert read_resume(path.read_bytes(), "文档.docx") == "工具路由\n查询重试"


def test_docx_failure_falls_back_without_truncating(tmp_path):
    path = tmp_path / "a"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", " " * (4 * 1024 * 1024 + 1))
    with pytest.raises(JobInputError, match="粘贴"):
        read_resume(path, "简历.docx")
    path.write_text("这" * 16001, encoding="utf-8")
    with pytest.raises(JobInputError, match="超过"):
        read_resume(path, "简历.txt")


def test_pdf_native_text_or_no_partial_output(tmp_path):
    path = tmp_path / "a"
    writer = PdfWriter()
    page = writer.add_blank_page(width=330, height=200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 10 Tf 10 50 Td (Tool routing) Tj ET")
    page.replace_contents(stream)
    writer.write(path)
    assert read_resume(path, "简历.pdf") == "Tool routing"
    assert read_resume(path.read_bytes(), "文档.pdf") == "Tool routing"
    writer.add_blank_page(width=330, height=200)
    writer.write(path)
    with pytest.raises(JobInputError, match="粘贴"):
        read_resume(path, "简历.pdf")
