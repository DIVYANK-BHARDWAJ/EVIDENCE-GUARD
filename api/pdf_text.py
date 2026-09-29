"""Small text-only PDF writer so reports do not need a third-party PDF library."""


def _escape(text: str) -> str:
    cleaned = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return cleaned.encode("latin-1", errors="replace").decode("latin-1")


def _wrap(text: str, width: int = 90) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        if len(current) + 1 + len(word) <= width:
            current = f"{current} {word}"
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines


def build_text_pdf(lines: list[str]) -> bytes:
    """Return a one-or-more-page Helvetica PDF containing the given lines."""
    wrapped: list[str] = []
    for line in lines:
        wrapped.extend(_wrap(line))
    pages: list[list[str]] = []
    page: list[str] = []
    for line in wrapped:
        page.append(line)
        if len(page) >= 46:
            pages.append(page)
            page = []
    if page or not pages:
        pages.append(page)

    objects: list[bytes] = []

    def add(data: str) -> int:
        objects.append(data.encode("latin-1", errors="replace"))
        return len(objects)

    font_id = add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    page_ids: list[int] = []
    content_ids: list[int] = []
    for chunk in pages:
        commands = ["BT", "/F1 10 Tf", "48 760 Td", "14 TL"]
        for index, line in enumerate(chunk):
            shown = f"({_escape(line)}) Tj"
            commands.append(shown if index == 0 else f"T* {shown}")
        commands.append("ET")
        stream = "\n".join(commands).encode("latin-1", errors="replace")
        content_ids.append(
            add(f"<< /Length {len(stream)} >>\nstream\n{stream.decode('latin-1')}\nendstream")
        )
    for content_id in content_ids:
        page_ids.append(
            add(
                "<< /Type /Page /Parent PAGES /MediaBox [0 0 612 792] "
                f"/Contents {content_id} 0 R /Resources << /Font << /F1 {font_id} 0 R >> >> >>"
            )
        )
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    pages_id = add(f"<< /Type /Pages /Count {len(page_ids)} /Kids [{kids}] >>")
    catalog_id = add(f"<< /Type /Catalog /Pages {pages_id} 0 R >>")
    objects[pages_id - 1] = objects[pages_id - 1].replace(b"/Parent PAGES", f"/Parent {pages_id} 0 R".encode())
    # Page objects were written before the pages id existed. Patch the parent reference.
    for page_id in page_ids:
        objects[page_id - 1] = objects[page_id - 1].replace(
            b"/Parent PAGES",
            f"/Parent {pages_id} 0 R".encode("latin-1"),
        )

    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{index} 0 obj\n".encode("latin-1"))
        out.extend(obj)
        out.extend(b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.extend(
        (
            f"trailer << /Size {len(objects) + 1} /Root {catalog_id} 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n"
        ).encode("latin-1")
    )
    return bytes(out)
