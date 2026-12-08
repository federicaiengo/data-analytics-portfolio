#!/usr/bin/env python3
"""Regenerate the approved historical HR snapshot, not an arbitrary new dataset.

Recalculate all metrics from raw CSV. Rewrite only existing numeric cell payloads
inside the pinned, static OOXML template. Preserve every other package byte
(uncompressed ZIP members) including styles, charts, relationships and geometry.
No Excel automation, new data, individual records, or publication.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import posixpath
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from build_dashboard_source import aggregate_rows
from workbook_template_guard import require_approved_template
from verify_workbook_parity import (
    BLOCKS, MAIN, OFFICE, PACKAGE, compare_parity, load_aggregates,
    normalize_label, read_cells, tag,
)
from verify_workbook_structure import inspect_xlsx

ROOT = Path(__file__).resolve().parents[1]
PREFIX = rb"(?:[A-Za-z_][\w.-]*:)?"
NUMBER = rb"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"


def replace_number(xml: bytes, address: str, replacement: str) -> bytes:
    """Fail closed: exactly one existing simple numeric value, no formula or insertion."""
    if not re.fullmatch(r"[A-Z]+[1-9]\d*", address):
        raise ValueError("Invalid cell address")
    value = replacement.encode("ascii")
    if not re.fullmatch(NUMBER, value):
        raise ValueError("Invalid numeric payload")
    addr = re.escape(address.encode("ascii"))
    cell = re.compile(
        rb"(<" + PREFIX + rb"c\b(?=[^>]*\sr\s*=\s*['\"]" + addr + rb"['\"])"
        + rb"[^>]*(?<!/)>)(.*?)(</" + PREFIX + rb"c\s*>)", re.S
    )
    matches = list(cell.finditer(xml))
    if len(matches) != 1:
        raise ValueError(f"Expected one existing cell {address}, found {len(matches)}")
    m = matches[0]
    if re.search(rb"\st\s*=\s*['\"](?!n['\"])[^'\"]+['\"]", m.group(1)):
        raise ValueError(f"Non-numeric cell {address}")
    body = re.fullmatch(
        rb"(\s*<" + PREFIX + rb"v>)(" + NUMBER + rb")(</" + PREFIX + rb"v>\s*)",
        m.group(2), re.S
    )
    if body is None:
        raise ValueError(f"Unsupported numeric cell payload: {address}")
    return xml[:m.start(2)] + body.group(1) + value + body.group(3) + xml[m.end(2):]


def sheet_parts(archive):
    wb = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    refs = {e.get("Id"): e for e in rels.findall(tag(PACKAGE, "Relationship"))}
    parts = {}
    for entry in wb.findall("./" + tag(MAIN, "sheets") + "/" + tag(MAIN, "sheet")):
        rel = refs[entry.get(tag(OFFICE, "id"))]
        target = rel.get("Target")
        if not target or rel.get("TargetMode") == "External":
            raise ValueError("Invalid sheet relationship")
        part = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
        if not part.startswith("xl/worksheets/") or part in parts.values():
            raise ValueError("Unexpected or duplicate worksheet part")
        parts[entry.get("name")] = part
    return parts


def calculated_cells(sheets, reference):
    result = {}
    def put(sheet, address, value):
        if address in result.setdefault(sheet, {}):
            raise ValueError("Duplicate calculated cell")
        result[sheet][address] = str(value)
    def group(sheet, row, dimension):
        label = normalize_label(sheets[sheet]["A" + str(row)])
        n, a, _ = reference[(dimension, label)]
        if not n:
            raise ValueError("Empty group")
        for col, value in zip("BCD", (n, a, a / n)):
            put(sheet, col + str(row), value)
    for dimension, (sheet, rows) in BLOCKS.items():
        for row in rows:
            group(sheet, row, dimension)
    n, a, _ = reference[("Overall", "All employees")]
    for row, value in zip(range(5, 9), (n, a, a/n, len(BLOCKS))):
        put("Dashboard", "B" + str(row), value)
    for row in (13, 14):
        group("Dashboard", row, "OverTime")
    for row in range(18, 23):
        group("Dashboard", row, "JobRole")
    # Raw provenance is validated, not rewritten: this is the same historical source.
    if sum(map(len, result.values())) != 106:
        raise ValueError("Unexpected calculated-cell inventory")
    return result


def masked(xml, addresses):
    for address in sorted(addresses):
        xml = replace_number(xml, address, "0")
    return xml


def compare_packages(original, candidate, allowed):
    with zipfile.ZipFile(original) as a, zipfile.ZipFile(candidate) as b:
        if a.namelist() != b.namelist() or len(set(a.namelist())) != len(a.namelist()):
            raise ValueError("Package members changed or duplicated")
        if a.comment != b.comment or b.testzip():
            raise ValueError("Package comment changed or CRC invalid")
        for part in a.namelist():
            before, after = a.read(part), b.read(part)
            if part in allowed:
                before, after = masked(before, allowed[part]), masked(after, allowed[part])
            if before != after:
                raise ValueError("Non-metric workbook content changed: " + part)
        return len(a.namelist())


def rebuild(template, aggregate, raw, output):
    paths = (template, aggregate, raw)
    if output.is_symlink() or output.exists() or output.resolve() in {p.resolve() for p in paths}:
        raise ValueError("Output must be a new, distinct, non-symlink path")
    require_approved_template(template)
    original, csv_bytes, raw_bytes = (p.read_bytes() for p in paths)
    records = list(csv.DictReader(io.StringIO(raw_bytes.decode("utf-8-sig"), newline="")))
    reference = load_aggregates(aggregate)
    recalculated = {
        (str(r["dimension"]), normalize_label(r["group"])):
        (int(r["employee_count"]), int(r["attrition_count"]), float(r["attrition_rate_pct"]))
        for r in aggregate_rows(records)
    }
    if recalculated != reference:
        raise ValueError("Aggregate CSV differs from deterministic raw rebuild")
    sheets = read_cells(template)
    # Reject source drift rather than leaving static narrative/chart caches stale.
    compare_parity(sheets, recalculated, raw_bytes)
    values = calculated_cells(sheets, recalculated)
    with zipfile.ZipFile(io.BytesIO(original)) as archive:
        parts = sheet_parts(archive)
        allowed = {parts[sheet]: mapping for sheet, mapping in values.items()}
        candidate = io.BytesIO()
        with zipfile.ZipFile(candidate, "w") as rebuilt:
            rebuilt.comment = archive.comment
            for info in archive.infolist():
                data = archive.read(info.filename)
                for address, number in allowed.get(info.filename, {}).items():
                    data = replace_number(data, address, number)
                rebuilt.writestr(info, data)
    data = candidate.getvalue()
    with tempfile.TemporaryDirectory(prefix="hr-snapshot-") as directory:
        staged = Path(directory) / "candidate.xlsx"
        staged.write_bytes(data)
        inspect_xlsx(staged, 7, aggregate)
        if compare_parity(read_cells(staged), recalculated, raw_bytes) != 28:
            raise ValueError("Candidate parity incomplete")
        members = compare_packages(io.BytesIO(original), staged, allowed)
        if tuple(p.read_bytes() for p in paths) != (original, csv_bytes, raw_bytes):
            raise ValueError("Source changed during regeneration")
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open("xb") as stream:
            stream.write(data)
    print(f"PASS: regenerated historical snapshot; 106 computed cells, 28 groups, 7 mirrors; {members} package members preserved outside allowed numeric payloads.")
    print("Original/template/source SHA256 unchanged; candidate SHA256:", hashlib.sha256(data).hexdigest())
    print("LIMIT: no independent desktop Excel rendering or new-source refresh verified.")


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.xml = b'<worksheet><c r="B5" s="12"><v>1470</v></c><c r="C5"><v>237</v></c></worksheet>'
    def test_numeric_only(self):
        result = replace_number(self.xml, "B5", "1500")
        self.assertEqual(result, self.xml.replace(b">1470<", b">1500<"))
        self.assertEqual(masked(result, ["B5"]), masked(self.xml, ["B5"]))
    def test_formula_refused(self):
        with self.assertRaises(ValueError):
            replace_number(self.xml.replace(b"<v>1470", b"<f>A1</f><v>1470"), "B5", "1")
    def test_duplicate_refused(self):
        with self.assertRaises(ValueError):
            replace_number(self.xml + self.xml, "B5", "1")
    def test_missing_refused(self):
        with self.assertRaises(ValueError):
            replace_number(self.xml, "D5", "1")
    def test_string_refused(self):
        with self.assertRaises(ValueError):
            replace_number(self.xml.replace(b's="12"', b't="s" s="12"'), "B5", "1")
    def test_non_numeric_refused(self):
        with self.assertRaises(ValueError):
            replace_number(self.xml, "B5", "nan")
    def test_package_guard(self):
        def pack(xml, style):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                z.writestr("sheet.xml", xml)
                z.writestr("styles.xml", style)
            return out
        base = pack(self.xml, b"style")
        new = pack(replace_number(self.xml, "B5", "1"), b"style")
        self.assertEqual(compare_packages(base, new, {"sheet.xml": ["B5"]}), 2)
        with self.assertRaises(ValueError):
            compare_packages(base, pack(self.xml, b"changed"), {"sheet.xml": ["B5"]})
        with self.assertRaises(ValueError):
            compare_packages(base, pack(replace_number(self.xml, "C5", "1"), b"style"), {"sheet.xml": ["B5"]})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.self_test:
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(PackageTests)
        raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
    if not args.output:
        parser.error("--output required")
    rebuild(ROOT / "excel/HR_Attrition_Evidence_Dashboard.xlsx",
            ROOT / "excel/hr_dashboard_group_metrics.csv",
            ROOT / "data/raw/WA_Fn-UseC_-HR-Employee-Attrition.csv", args.output)


if __name__ == "__main__":
    main()
