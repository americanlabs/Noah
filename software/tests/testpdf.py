"""Small real PDFs for tests: one page per text, Helvetica, no other files."""


def _esc(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def pdf_bytes(pages):
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>",
               ("<< /Type /Pages /Kids [%s] /Count %d >>"
                % (" ".join("%d 0 R" % (4 + 2 * i) for i in range(len(pages))), len(pages))).encode(),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    for i, text in enumerate(pages):
        lines, cur = [], ""
        for w in text.split():
            if len(cur) + len(w) > 85:
                lines.append(cur)
                cur = w
            else:
                cur = (cur + " " + w).strip()
        lines.append(cur)
        ops = ["BT", "/F1 10 Tf", "13 TL", "40 800 Td"] + ["(%s) Tj T*" % _esc(ln) for ln in lines[:58]] + ["ET"]
        stream = "\n".join(ops).encode("latin-1", "replace")
        objects.append(("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 842] /Resources "
                        "<< /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % (5 + 2 * i)).encode())
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    body, offsets = b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n", []
    for k, o in enumerate(objects):
        offsets.append(len(body))
        body += b"%d 0 obj\n" % (k + 1) + o + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        body += b"%010d 00000 n \n" % off
    body += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return body
