#!/usr/bin/env python3
"""Generate a synthetic PDF with deliberately scrambled content-stream order."""

import argparse
from pathlib import Path


def stream(data, attributes=b""):
    return b"<< /Length %d %s >>\nstream\n" % (len(data), attributes) + data + b"\nendstream"


def pdf(objects, trailer=b""):
    data = bytearray(b"%PDF-1.4\n% synthetic PDF fixture\n")
    offsets = [0]
    for index, item in enumerate(objects, start=1):
        offsets.append(len(data))
        data.extend(b"%d 0 obj\n" % index + item + b"\nendobj\n")
    xref = len(data)
    data.extend(b"xref\n0 %d\n0000000000 65535 f \n" % len(offsets))
    for offset in offsets[1:]:
        data.extend(b"%010d 00000 n \n" % offset)
    data.extend(b"trailer\n<< /Size %d /Root 1 0 R %s >>\nstartxref\n%d\n%%%%EOF\n"
                % (len(offsets), trailer, xref))
    return bytes(data)


def text(x, y, words, size=11):
    escaped = words.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    return f"BT /F1 {size} Tf {x} {y} Td ({escaped}) Tj ET\n".encode("ascii")


def ruled_table():
    drawing = [b"0.6 w\n"]
    for y in (406, 382, 358, 334):
        drawing.append(f"52 {y} m 543 {y} l S\n".encode("ascii"))
    for x, top in ((52, 406), (270, 382), (543, 406)):
        drawing.append(f"{x} 334 m {x} {top} l S\n".encode("ascii"))
    return b"".join(drawing) + b"".join([
        text(65, 391, "Synthetic measurements"),
        text(65, 367, "Group"), text(280, 367, "Value"),
        text(65, 343, "Alpha"), text(280, 343, "7"),
    ])


def page(content, extra=b""):
    return (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 792] "
            b"/Resources << /Font << /F1 3 0 R >> " + extra + b">> /Contents %d 0 R >>" % content)


def synthetic_pdf():
    header = text(52, 765, "Synthetic Layout Journal", 9)
    first = b"".join([
        header,
        text(330, 675, "Right one: independent prose."),
        text(52, 658, "Left two: retain physical order."),
        text(52, 733, "A Synthetic Study of Reading Order", 20),
        text(52, 709, "Abstract: synthetic text demonstrates reproducible left-to-right column extraction."),
        text(330, 658, "Right two: ends the first band."),
        text(52, 675, "Left one: a complete sentence."),
        text(53, 620, "Methods: this single line intentionally spans the central gutter before a new section."),
        text(330, 566, "Right four: final second-band line."),
        text(52, 584, "Left three: starts the second band."),
        text(330, 584, "Right three: begins right continuation."),
        text(52, 566, "Left four: ends left continuation."),
        text(52, 427, "Table 1. Synthetic measurements."),
        ruled_table(),
        text(52, 97, "1. Fixture values are synthetic.", 8),
        text(292, 30, "41", 9),
    ])
    second = b"".join([
        header,
        text(52, 711, "References", 16),
        text(52, 671, "[1] Example record. Synthetic citation."),
        text(52, 653, "Formula fixture: x = 7."),
        text(292, 30, "42", 9),
    ])
    image = stream(b"\x00\xff\xff\x00", b"/Type /XObject /Subtype /Image /Width 2 /Height 2 /ColorSpace /DeviceGray /BitsPerComponent 8")
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [4 0 R 6 0 R 8 0 R] /Count 3 >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        page(5), stream(first), page(7), stream(second),
        page(9, b"/XObject << /Im1 10 0 R >> "), stream(b"q 480 0 0 680 52 55 cm /Im1 Do Q"), image,
    ])


def blank_pdf():
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 792] >>",
    ])


def encrypted_pdf():
    # Standard-handler entries for an otherwise empty synthetic fixture.
    identifier = b"6336343439643261313064663133303835623131636334656434323039353563"
    return pdf([
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 792] >>",
        b"<< /Filter /Standard /V 1 /R 2 /Length 40 /P -4 "
        b"/O <f8d1b6c4c82168e373c68dd379ce04414b9cebac3aa1a595aafa5e4b5b26f487> "
        b"/U <26279561c85af7c59b53ad330834494caa07beeb864db178baf73b70a2bedc8b> >>",
    ], b"/Encrypt 4 0 R /ID [<%s> <%s>]" % (identifier, identifier))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_bytes(synthetic_pdf())


if __name__ == "__main__":
    main()
