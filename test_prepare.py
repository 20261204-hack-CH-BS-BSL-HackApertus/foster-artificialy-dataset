"""Black-box tests of the Foster dataset preparer using invented invoices."""

import csv
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path


SCRIPT = Path(__file__).with_name("prepare.py").resolve()


def fixture_schema():
    string = {"anyOf": [{"type": "string"}, {"type": "null"}]}
    amount = {"anyOf": [{"type": "number"}, {"type": "null"}]}

    def obj(**properties):
        return {"type": "object", "properties": properties}

    def ref(name):
        return {"$ref": f"#/$defs/{name}"}

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {
            "ExtractedAddress": obj(street=string, house_number=string, zip=string,
                                    city=string, country=string),
            "ExtractedParty": obj(name=string, uid=string, address=ref("ExtractedAddress")),
            "ExtractedPayment": obj(iban=string, reference=string),
        },
        **obj(number=string, issued_on=string, due_on=string, currency=string, subtotal=amount,
              total=amount, issuer=ref("ExtractedParty"), payment=ref("ExtractedPayment")),
    }


def training_row(index, issuer_name, disposition):
    extraction = {
        "number": f"PRINTED-{index:04}", "issued_on": "2025-01-01", "due_on": None,
        "currency": "CHF", "subtotal": None, "total": 10.5 + index,
        "issuer": {
            "name": issuer_name, "uid": None,
            "address": dict.fromkeys(("street", "house_number", "zip", "city", "country")),
        },
        "payment": {"iban": None, "reference": f"PRINT-REF-{index:04}"},
    }
    return {"id": f"doc-{index:012x}", "extraction": json.dumps(extraction),
            "disposition": disposition}


def read_records(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def identity_row(index, name, uid=None, iban=None):
    row = training_row(index, name, "pay" if index % 2 else "not_pay")
    extraction = json.loads(row["extraction"])
    extraction["issuer"]["uid"] = uid
    extraction["payment"]["iban"] = iban
    row["extraction"] = json.dumps(extraction)
    return row


def prompt_evidence(prompt):
    decoder = json.JSONDecoder()
    for index, character in enumerate(prompt):
        if character == "{":
            try:
                value, _ = decoder.raw_decode(prompt, index)
            except json.JSONDecodeError:
                continue
            if isinstance(value, dict) and "printed" in value:
                return value
    raise AssertionError("Expected a structured evidence object in the prompt")


class PreparationTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(directory.cleanup)
        self.work = Path(directory.name).resolve()
        self.schema = self.work / "extraction.schema.json"
        self.schema.write_text(json.dumps(fixture_schema()), encoding="utf-8")
        self.training = self.work / "train.csv"
        self.rows = [
            training_row(1, "Sable Studio", "pay"),
            training_row(2, "  SABLE   STUDIO ", "not_pay"),
            training_row(3, "Café Alpina", "not_pay"),
            training_row(4, "CAFE\u0301  ALPINA", "pay"),
        ]
        self.save_rows(self.rows)

    def save_rows(self, rows):
        with self.training.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=["id", "extraction", "disposition"])
            writer.writeheader()
            writer.writerows(rows)

    def prepare(self, output, *options):
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--train-csv", str(self.training),
             "--schema", str(self.schema), "--output-dir", str(output), *options],
            capture_output=True, text=True, timeout=30, check=False,
        )

    def assignments(self, rows, name, *options):
        self.save_rows(rows)
        output = self.work / name
        run = self.prepare(output, *options)
        self.assertEqual(run.returncode, 0, run.stderr)
        result = {}
        for row in read_records(output / "lineage.jsonl"):
            pair = (row["issuer_group"], row["split"])
            self.assertEqual(result.setdefault(row["source_id"], pair), pair)
        return [result[row["id"]] for row in rows]

    def test_transitive_printed_identity_and_order_invariance(self):
        rows = [
            identity_row(11, "Sable Studio", "CHE-614.002.715 MWST"),
            identity_row(12, "Café Alpina", "CHE 614 002 715 TVA"),
            identity_row(13, "CAFÉ ALPINA", "CHE-482.015.932 IVA"),
            identity_row(14, "Quartz Atelier", "CHE482015932"),
            identity_row(15, "Independent Workshop"),
            identity_row(16, "Separate Workshop"),
        ]
        forward = self.assignments(rows, "forward")
        backward = self.assignments(rows[::-1], "backward")
        self.assertEqual(forward, backward[::-1])
        self.assertEqual((self.work / "forward" / "sft.jsonl").read_bytes(),
                         (self.work / "backward" / "sft.jsonl").read_bytes())
        self.assertEqual(len(set(forward[:4])), 1)
        self.assertEqual(len({pair[0] for pair in (forward[0], *forward[4:])}), 3)

    def test_unique_registry_matches_join_aliases(self):
        ledger = self.work / "register.sqlite"
        db = sqlite3.connect(ledger)
        try:
            with db:
                db.executescript("""
                    CREATE TABLE vendors (vendor_key INTEGER PRIMARY KEY, name TEXT, uid TEXT, iban TEXT);
                    CREATE TABLE blacklist (name TEXT, uid TEXT, iban TEXT);
                    CREATE TABLE paid_invoices (vendor_key INTEGER, invoice_number TEXT, paid_on TEXT);
                """)
                db.executemany("INSERT INTO vendors VALUES (?, ?, ?, ?)", [
                    (1, "Fictional Zeta Studio", "CHE-614.002.715", "CHDEMO0001"),
                    (2, "Fictional Rho Studio", "CHE-482.015.932", "CHDEMO0002"),
                ])
        finally:
            db.close()
        rows = [
            identity_row(21, "Fictional Zeta Studio"),
            identity_row(22, "Café Alpina", uid="CHE-614.002.715"),
            identity_row(23, "Sable Studio", iban="CHDEMO0001"),
            identity_row(24, "Fictional Rho Studio"),
            identity_row(25, "Unlisted Workshop"),
            identity_row(26, "Fictional Zeta Studio", iban="CHDEMO0002"),
        ]
        grouped = self.assignments(rows, "registry", "--ledger", str(ledger))
        self.assertEqual(len(set(grouped[:3])), 1)
        self.assertEqual(grouped[5], grouped[0])
        self.assertEqual(len({grouped[0][0], grouped[3][0], grouped[4][0]}), 3)

    def test_split_lineage_and_labels(self):
        source_bytes = self.training.read_bytes(), self.schema.read_bytes()
        output = self.work / "prepared"
        execution = self.prepare(output)
        self.assertEqual(execution.returncode, 0, execution.stderr)
        records = read_records(output / "sft.jsonl")
        lineage = read_records(output / "lineage.jsonl")
        by_id = {record["id"]: record for record in records}
        self.assertEqual(len(records), len(by_id))
        self.assertCountEqual(by_id.keys(), [item["record_id"] for item in lineage])
        self.assertEqual(Counter(item["source_id"] for item in lineage),
                         {row["id"]: 2 if i < 2 else 1 for i, row in enumerate(self.rows)})
        for index, row in enumerate(self.rows):
            siblings = [item for item in lineage if item["source_id"] == row["id"]]
            expected_split = "train" if index < 2 else "validation"
            self.assertEqual({item["split"] for item in siblings}, {expected_split})
            prompts = []
            for item in siblings:
                record = by_id[item["record_id"]]
                self.assertEqual(record["split"], expected_split)
                self.assertEqual(record["completion"], row["disposition"])
                evidence = prompt_evidence(record["prompt"])
                self.assertEqual(evidence["printed"], json.loads(row["extraction"]))
                self.assertNotIn("disposition", evidence)
                prompts.append(record["prompt"])
            self.assertEqual(len(set(prompts)), len(siblings))
        self.assertEqual(source_bytes, (self.training.read_bytes(), self.schema.read_bytes()))
        aggregate = (output / "manifest.json").read_text(encoding="utf-8")
        self.assertIsInstance(json.loads(aggregate), dict)
        for row in self.rows:
            self.assertNotIn(row["id"], aggregate)
            self.assertNotIn(json.loads(row["extraction"])["number"], aggregate)

    def test_invalid_label_and_duplicate_are_atomic(self):
        for case, bad_row in [
            ("invalid-label", training_row(5, "Sable Studio", "hold-maybe")),
            ("duplicate-id", self.rows[0]),
        ]:
            with self.subTest(case=case):
                self.save_rows([*self.rows, bad_row])
                source = self.training.read_bytes()
                output = self.work / case
                self.assertNotEqual(self.prepare(output).returncode, 0)
                self.assertFalse(output.exists())
                self.assertEqual(source, self.training.read_bytes())

    def test_existing_destination_is_preserved(self):
        output = self.work / "prepared"
        output.mkdir()
        sentinel = output / "existing.txt"
        sentinel.write_bytes(b"keep these bytes")
        self.assertNotEqual(self.prepare(output).returncode, 0)
        self.assertEqual(list(output.iterdir()), [sentinel])
        self.assertEqual(sentinel.read_bytes(), b"keep these bytes")


if __name__ == "__main__":
    unittest.main()
