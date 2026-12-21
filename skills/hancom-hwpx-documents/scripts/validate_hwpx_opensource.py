from __future__ import annotations

import argparse
import hashlib
import json
import posixpath
import re
from pathlib import Path
from typing import BinaryIO
from zipfile import ZipFile
import xml.etree.ElementTree as ET

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()



def verify_section_package(source: Path | BinaryIO) -> dict:
    """Check section registrations and reject the incompatible UTF-8 alias.

    This detects a specific packaging mismatch; it does not repair a file or
    establish that an extracted section retains its required controls or layout.
    """
    section_pattern = re.compile(r"Contents/section[0-9]+\.xml")
    with ZipFile(source) as package:
        names = package.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate ZIP members prevent section verification")
        utf8_alias = re.compile(
            rb"""(?:\xef\xbb\xbf)?<\?xml\b[^?]*\bencoding\s*=\s*(['"])utf8\1""",
            re.IGNORECASE,
        )
        for name in names:
            if name.lower().endswith((".xml", ".hpf", ".rdf", ".rels")):
                with package.open(name) as member:
                    if utf8_alias.match(member.read(512)):
                        raise ValueError(f"{name} declares 'utf8'; use the Hancom-compatible 'UTF-8'")
        header = ET.fromstring(package.read("Contents/header.xml"))
        raw_count = header.get("secCnt")
        if raw_count is None or not re.fullmatch(r"[0-9]+", raw_count):
            raise ValueError("Header secCnt is absent or invalid")
        manifest_root = ET.fromstring(package.read("Contents/content.hpf"))
        items = {}
        spine = []
        for node in manifest_root.iter():
            local = node.tag.rsplit("}", 1)[-1]
            if local == "item":
                identifier, href = node.get("id"), node.get("href")
                if not identifier or not href or identifier in items:
                    raise ValueError("Invalid or duplicate package manifest item")
                raw_path = posixpath.normpath(href.lstrip("/"))
                relative_path = posixpath.normpath(posixpath.join("Contents", href))
                if section_pattern.fullmatch(raw_path):
                    target = raw_path
                elif section_pattern.fullmatch(relative_path):
                    target = relative_path
                else:
                    target = None
                items[identifier] = target
            elif local == "spine":
                spine.extend(child.get("idref") for child in node
                             if child.tag.rsplit("}", 1)[-1] == "itemref")
        if any(not reference or reference not in items for reference in spine):
            raise ValueError("Package spine contains a missing manifest reference")
        declared = [part for part in items.values() if part]
        referenced = [items[reference] for reference in spine if items[reference]]
        actual = [name for name in names if section_pattern.fullmatch(name)]
        if (not referenced or len(declared) != len(set(declared))
                or len(referenced) != len(set(referenced))
                or set(declared) != set(referenced) or set(actual) != set(referenced)):
            raise ValueError("Section parts, manifest and spine do not agree")
        if int(raw_count) != len(referenced):
            raise ValueError("Header secCnt does not match package section count")
        return {"status": "PASS", "header_secCnt": int(raw_count),
                "section_count": len(referenced)}


def verify_table_grid(source: Path | BinaryIO) -> dict:
    """Check that stored table rows and merged cell coordinates agree."""
    ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
    table_count = 0
    with ZipFile(source) as package:
        for name in package.namelist():
            if not re.fullmatch(r"Contents/section[0-9]+\.xml", name):
                continue
            section = ET.fromstring(package.read(name))
            for table in section.findall(".//hp:tbl", ns):
                label = f"{name}, table {table.get('id', table_count + 1)}"
                rows = table.findall("hp:tr", ns)
                if int(table.get("rowCnt", "0")) != len(rows) or not rows:
                    raise ValueError(f"{label}: rowCnt does not match {len(rows)} stored rows")
                columns = int(table.get("colCnt", "0"))
                covered = set()
                for row, entry in enumerate(rows):
                    for cell in entry.findall("hp:tc", ns):
                        address = cell.find("hp:cellAddr", ns)
                        span = cell.find("hp:cellSpan", ns)
                        if address is None or span is None:
                            raise ValueError(f"{label}: row {row} has a missing cell address or span")
                        if int(address.get("rowAddr", "-1")) != row:
                            raise ValueError(f"{label}: rowAddr does not match stored row {row}")
                        column = int(address.get("colAddr", "-1"))
                        row_span = int(span.get("rowSpan", "0"))
                        col_span = int(span.get("colSpan", "0"))
                        if (column < 0 or min(row_span, col_span) < 1
                                or row + row_span > len(rows) or column + col_span > columns):
                            raise ValueError(f"{label}: row {row}, column {column}: cell extends outside the grid")
                        slots = {(r, c) for r in range(row, row + row_span)
                                 for c in range(column, column + col_span)}
                        if slots & covered:
                            raise ValueError(f"{label}: row {row}, column {column}: overlapping cell span")
                        covered.update(slots)
                table_count += 1
    return {"status": "PASS", "table_count": table_count}


def verify_embedded_images(path: Path) -> dict:
    """Check referenced picture items' local bytes and Hancom embed metadata.

    Read-only: a pass does not prove native visibility, placement or image count
    against the user's request. An image-free file reports zero checked images.
    """
    with ZipFile(path) as package:
        names = package.namelist()
        if len(names) != len(set(names)):
            raise ValueError("Duplicate ZIP members prevent image verification")
        manifest = ET.fromstring(package.read("Contents/content.hpf"))
        items = {}
        for node in manifest.iter():
            if node.tag.rsplit("}", 1)[-1] != "item":
                continue
            key = node.get("id")
            if not key or key in items:
                raise ValueError("Invalid or duplicate image manifest item ID")
            items[key] = node
        references = []
        for name in names:
            if name != "Contents/header.xml" and not re.fullmatch(r"Contents/section[0-9]+\.xml", name):
                continue
            root = ET.fromstring(package.read(name))
            for node in root.iter():
                if node.tag.rsplit("}", 1)[-1] == "img":
                    key = node.get("binaryItemIDRef")
                    if not key:
                        raise ValueError(f"{name}: image binaryItemIDRef is missing")
                    references.append(key)
        checked = []
        for key in sorted(set(references)):
            if key not in items:
                raise ValueError(f"Image reference has no manifest item: {key}")
            item = items[key]
            if not item.get("media-type", "").lower().startswith("image/"):
                raise ValueError(f"Referenced image item has no image media type: {key}")
            href = item.get("href", "")
            candidates = [posixpath.normpath(href.lstrip("/")),
                          posixpath.normpath(posixpath.join("Contents", href))]
            targets = set(candidate for candidate in candidates if candidate in names)
            if len(targets) != 1:
                raise ValueError(f"Referenced image has no unique local package part: {key}")
            if item.get("isEmbeded") != "1":
                raise ValueError(f"Image manifest item {key} requires isEmbeded=1")
            target = targets.pop()
            if not package.read(target):
                raise ValueError(f"Embedded image part is empty: {key}")
            checked.append({"id": key, "part": target})
    return {"status": "PASS", "checked_images": len(checked),
            "image_references": len(references), "items": checked}


def verify_section_opening(path: Path) -> dict:
    """Reject late first-paragraph column controls before native layout testing."""
    ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
    hp = "{" + ns["hp"] + "}"
    objects = {hp + name for name in ("tbl", "pic", "rect", "ellipse", "container",
                                      "line", "ole", "textart", "polygon", "curve")}
    checked = 0
    with ZipFile(path) as package:
        for name in package.namelist():
            if not (name.startswith("Contents/section") and name.endswith(".xml")):
                continue
            root = ET.fromstring(package.read(name))
            first = root.find("hp:p", ns)
            if first is None or first.find("hp:run/hp:secPr", ns) is None:
                continue
            object_seen = False
            for run in first.findall("hp:run", ns):
                for child in run:
                    if child.tag == hp + "ctrl" and child.find("hp:colPr", ns) is not None:
                        if object_seen:
                            raise ValueError(f"{name}: SECTION_OPENING_ORDER: column control follows a drawing or table")
                    elif child.tag in objects:
                        object_seen = True
            checked += 1
    return {"status": "PASS", "checked_sections": checked}


def verify_form_fields(path: Path, expectations: dict) -> dict:
    """Check exact table cells and top-level paragraph text, not preview text."""
    fields = expectations.get("fields", [])
    paragraphs = expectations.get("paragraphs", [])
    if not isinstance(fields, list) or not isinstance(paragraphs, list) or not (fields or paragraphs):
        raise ValueError("Expectations must contain at least one field or paragraph")
    ns = {"hp": "http://www.hancom.co.kr/hwpml/2011/paragraph"}
    seen = set()
    roots = {}
    checked_tables = 0
    with ZipFile(path) as package:
        for index, field in enumerate(fields):
            section = field["section"]
            key = (section, field["table"], field["row"], field["col"])
            if key in seen or not field.get("source", "").strip():
                raise ValueError(f"Field {index}: duplicate location or missing source/reason")
            seen.add(key)
            if section not in roots:
                roots[section] = ET.fromstring(package.read(section))
            tables = roots[section].findall(".//hp:tbl", ns)
            table_index = field["table"]
            if not isinstance(table_index, int) or not 0 <= table_index < len(tables):
                raise ValueError(f"Field {index}: invalid table location")
            matches = []
            for cell in tables[table_index].findall("./hp:tr/hp:tc", ns):
                address = cell.find("hp:cellAddr", ns)
                if address is not None and (int(address.get("rowAddr")), int(address.get("colAddr"))) == (field["row"], field["col"]):
                    matches.append(cell)
            if len(matches) != 1:
                raise ValueError(f"Field {index}: cell location is not unique")
            actual = "".join("".join(node.itertext()) for node in matches[0].findall(".//hp:t", ns))
            if actual.strip() != field["expected"].strip():
                raise ValueError(f"Field {index}: saved cell differs from expected value")
        seen_paragraphs = set()
        for index, paragraph in enumerate(paragraphs):
            section = paragraph["section"]
            ordinal = paragraph["paragraph"]
            key = (section, ordinal)
            if (type(ordinal) is not int or ordinal < 0 or key in seen_paragraphs
                    or not paragraph.get("source", "").strip()):
                raise ValueError(f"Paragraph {index}: duplicate or invalid location or missing source/reason")
            seen_paragraphs.add(key)
            if section not in roots:
                roots[section] = ET.fromstring(package.read(section))
            top_level = roots[section].findall("./hp:p", ns)
            if ordinal >= len(top_level):
                raise ValueError(f"Paragraph {index}: invalid paragraph location")
            actual = "".join("".join(node.itertext()) for node in top_level[ordinal].findall("./hp:run/hp:t", ns))
            if actual.strip() != paragraph["expected"].strip():
                raise ValueError(f"Paragraph {index}: saved paragraph differs from expected value")
        table_locations = set()
        for index, table in enumerate(expectations.get("tables", [])):
            section = table["section"]
            key = (section, table["table"])
            expected_rows = table["rows"]
            if (key in table_locations or not table.get("source", "").strip()
                    or type(expected_rows) is not int or expected_rows < 1):
                raise ValueError(f"Table {index}: invalid grouping expectation or missing source")
            table_locations.add(key)
            if section not in roots:
                roots[section] = ET.fromstring(package.read(section))
            tables = roots[section].findall(".//hp:tbl", ns)
            ordinal = table["table"]
            if type(ordinal) is not int or not 0 <= ordinal < len(tables):
                raise ValueError(f"Table {index}: invalid table location")
            target = tables[ordinal]
            actual_rows = len(target.findall("hp:tr", ns))
            if actual_rows != expected_rows or int(target.get("rowCnt", actual_rows)) != expected_rows:
                raise ValueError(f"Table {index}: saved row grouping differs from expected structure")
            checked_tables += 1
    return {"status": "PASS", "checked_fields": len(fields),
            "checked_paragraphs": len(paragraphs), "checked_tables": checked_tables}


def emit_report(payload: dict, report: Path | None) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if report:
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(rendered, encoding="utf-8")
    print(rendered)


def main() -> None:
    parser = argparse.ArgumentParser(description="Validate HWPX with python-hwpx.")
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--roundtrip-dir", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--fields", type=Path, help="JSON cell/paragraph expectations with source/reason")
    parser.add_argument("--sections-only", action="store_true",
                        help="Check section count, package references and the UTF-8 declaration; no rendering")
    parser.add_argument("--fields-only", action="store_true",
                        help="Check saved XML text only; does not validate or render the document")
    parser.add_argument("--images-only", action="store_true",
                        help="Check embedded image references and Hancom manifest metadata; no rendering")
    parser.add_argument("--table-grid-only", action="store_true",
                        help="Check section packaging, table row counts, cell addresses and spans; no rendering")
    args = parser.parse_args()
    from verify_inspection_dates import check_filled_records
    for source in args.inputs:
        try:
            check_filled_records(source)
        except (ValueError, ET.ParseError) as exc:
            parser.error(f"{source}: {exc}")
    if args.table_grid_only and (args.sections_only or args.images_only or args.fields_only
                                 or args.fields or args.roundtrip_dir):
        parser.error("--table-grid-only cannot be combined with other validation modes or roundtrip")
    if args.images_only and (args.sections_only or args.fields_only or args.fields or args.roundtrip_dir):
        parser.error("--images-only cannot be combined with other validation modes or roundtrip")
    if args.sections_only and (args.fields_only or args.fields or args.roundtrip_dir):
        parser.error("--sections-only cannot be combined with --fields, --fields-only or --roundtrip-dir")
    if args.fields_only and (not args.fields or args.roundtrip_dir):
        parser.error("--fields-only requires --fields and cannot be combined with --roundtrip-dir")
    if args.table_grid_only:
        rows = [{"file": str(source.resolve()), "sha256": sha256(source),
                 "section_package": verify_section_package(source), "table_grid": verify_table_grid(source)}
                for source in args.inputs]
        emit_report({"engine": "hwpx-xml-table-grid-check",
                     "scope": "Package and table structure only; native opening and layout are separate.",
                     "rows": rows}, args.report)
        return
    if args.images_only:
        rows = [{"file": str(source.resolve()), "sha256": sha256(source),
                 "embedded_images": verify_embedded_images(source)} for source in args.inputs]
        emit_report({"engine": "hwpx-xml-embedded-image-check",
                     "scope": "Image references and embed metadata only; native visibility and layout are separate.",
                     "rows": rows}, args.report)
        return
    if args.sections_only:
        rows = []
        for source in args.inputs:
            source = source.resolve()
            rows.append({"file": str(source), "sha256": sha256(source),
                         "section_package": verify_section_package(source)})
        emit_report({"engine": "hwpx-xml-section-check",
                     "scope": "Section metadata and UTF-8 declaration only; native opening and layout are separate.",
                     "rows": rows}, args.report)
        return
    expectations = json.loads(args.fields.read_text(encoding="utf-8-sig")) if args.fields else None
    if args.fields_only:
        rows = []
        for source in args.inputs:
            source = source.resolve()
            rows.append({"file": str(source), "sha256": sha256(source), "size": source.stat().st_size,
                         "form_fields": verify_form_fields(source, expectations)})
        emit_report({"engine": "hwpx-xml-fields-only",
                     "scope": "Text checks only; document validation and rendering are separate.",
                     "rows": rows}, args.report)
        return

    from hwpx import HwpxDocument

    if args.roundtrip_dir:
        args.roundtrip_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    for source in args.inputs:
        source = source.resolve()
        document = HwpxDocument.open(source)
        original_text = document.text.plain()
        row = {
            "file": str(source),
            "sha256": sha256(source),
            "size": source.stat().st_size,
            "validation": str(document.validate()),
            "text_length": len(original_text),
            "table_count": len(document.tables),
            "section_count": len(document.sections),
            "section_opening": verify_section_opening(source),
            "section_package": verify_section_package(source),
            "embedded_images": verify_embedded_images(source),
        }
        if expectations is not None:
            row["form_fields"] = verify_form_fields(source, expectations)
        if args.roundtrip_dir:
            output = args.roundtrip_dir / source.name
            save_report = document.save_to_path(
                output, mode="preserve", fallback="error", return_report=True
            )
            reopened = HwpxDocument.open(output)
            row["roundtrip"] = {
                "path": str(output),
                "sha256": sha256(output),
                "size": output.stat().st_size,
                "save_report": str(save_report),
                "validation": str(reopened.validate()),
                "text_equal": reopened.text.plain() == original_text,
                "section_opening": verify_section_opening(output),
                "section_package": verify_section_package(output),
                "embedded_images": verify_embedded_images(output),
            }
            if expectations is not None:
                row["roundtrip"]["form_fields"] = verify_form_fields(output, expectations)
            reopened.close()
        rows.append(row)
        document.close()

    emit_report({"engine": "python-hwpx", "rows": rows}, args.report)


if __name__ == "__main__":
    main()
