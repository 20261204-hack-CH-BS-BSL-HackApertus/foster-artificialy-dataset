"""Prepare a private, issuer-separated decision-training corpus from organizer annotations."""
import argparse
from collections import Counter, defaultdict
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from invoice_schema import check, leaves, ledger_fields, printed
from ledger import Ledger, canonical, uid_key


SALT = "foster-artificialy-issuer-v1"
LABELS = {"pay", "not_pay"}


def sha(data):
    return hashlib.sha256(data).hexdigest()


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))


def fingerprint(group):
    return sha((SALT + "\x00" + group).encode())


def load_rows(train, schema, ledger):
    # Equivalent printed names, observed tax IDs and unique registry matches share one fold.
    # The representative and its hash are independent of CSV order.
    parents = {}
    def find(value):
        while parents[value] != value:
            parents[value] = parents[parents[value]]
            value = parents[value]
        return value
    provisional = []
    seen = set()
    with train.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["id", "extraction", "disposition"]:
            raise ValueError("Expected columns id, extraction and disposition.")
        for row in reader:
            identifier, label = row["id"], row["disposition"]
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,95}", identifier) or identifier in seen:
                raise ValueError("Expected unique safe invoice identifiers.")
            if label not in LABELS:
                raise ValueError("Unknown organizer disposition.")
            evidence = json.loads(row["extraction"])
            check(schema, schema, evidence)
            name = canonical(printed(evidence, "issuer.name"))
            uid = uid_key(printed(evidence, "issuer.uid"))
            fields = ledger_fields(evidence)
            resolved = ledger.matches(fields) if ledger else set()
            keys = set()
            if name:
                keys.add("name/" + name)
            if uid:
                keys.add("uid/" + uid)
            if len(resolved) == 1:
                keys.add("vendor/" + str(next(iter(resolved))))
            if not keys:
                keys.add("unknown/")
            for key in keys:
                parents.setdefault(key, key)
            roots = {find(key) for key in keys}
            representative = min(roots)
            for key in roots:
                parents[key] = representative
            registry = ledger.flags(fields) if ledger else None
            provisional.append((identifier, label, representative, {"printed":evidence, "registry":registry}))
            seen.add(identifier)
    for identifier, label, ref, evidence in sorted(provisional):
        root = find(ref)
        group = fingerprint(root.removeprefix("name/") if root.startswith("name/") else root)
        split = "validation" if int(group[:16], 16) % 5 == 0 else "train"
        yield identifier, label, group, split, evidence


def texts(evidence, layout, hold_label="not_pay"):
    request = "Using the printed invoice fields and available register evidence, choose pay or " + hold_label + "."
    if layout == "canonical":
        return request + "\n" + dump(evidence) + "\nDecision:"
    return json.dumps(evidence, ensure_ascii=False, indent=2, allow_nan=False) + "\n" + request + "\nDecision:"


def line(handle, record):
    handle.write(dump(record) + "\n")


def field_reviews(source_id, digest, split, evidence, paths):
    for field in paths:
        value = printed(evidence["printed"], field)
        if value is None:
            yield dict(source_sha256=digest, source_id=source_id, split=split, field=field, printed=value,
                       reason="missing organizer observation; inspect visible document", pdf="train/" + source_id + ".pdf")


def training_slice(records):
    buckets = defaultdict(list)
    for identifier, label, group, split, evidence in records:
        buckets[(split, label)].append((identifier, group, evidence))
    selected = []
    for split, limit in (("train", 32), ("validation", 16)):
        candidates = [buckets[(split, label)] for label in sorted(LABELS)]
        per_class = min(limit, *(len(bucket) for bucket in candidates))
        for label, bucket in zip(sorted(LABELS), candidates):
            ordered = sorted(bucket, key=lambda row: sha(("foster-one-slice-v1\x00" + row[0]).encode()))
            for identifier, group, evidence in ordered[:per_class]:
                selected.append(dict(id=identifier, issuer=group, language="en", split="eval" if split=="validation" else split,
                                     prompt=texts(evidence, "canonical", hold_label="hold"),
                                     label="pay" if label == "pay" else "hold"))
    return selected


def prepare(train, schema_path, ledger_path, destination):
    if destination.exists() or destination.is_symlink():
        raise ValueError("Choose a new output directory.")
    schema_bytes = schema_path.read_bytes()
    schema = json.loads(schema_bytes)
    ledger_hash = sha(ledger_path.read_bytes()) if ledger_path else None
    paths = dict(leaves(schema, schema))
    if not paths:
        raise ValueError("Empty extraction ontology.")
    source_hash = sha(train.read_bytes())
    rows = list(load_rows(train, schema, Ledger(ledger_path) if ledger_path else None))
    if not rows:
        raise ValueError("Empty training input.")
    csv_hash_after = sha(train.read_bytes())
    if csv_hash_after != source_hash or (ledger_path and sha(ledger_path.read_bytes()) != ledger_hash):
        raise ValueError("Training input changed during preparation.")

    names = defaultdict(set)
    uids = defaultdict(set)
    groups = defaultdict(set)
    cases = Counter()
    labels = defaultdict(Counter)
    output_labels = defaultdict(Counter)
    missing = Counter()
    source_complete = Counter()
    records = Counter()
    selected = training_slice(rows)
    temp = Path(tempfile.mkdtemp(prefix=".foster-dataset-", dir=destination.parent))
    try:
        with (temp/"sft.jsonl").open("x",encoding="utf-8") as sft, (temp/"lineage.jsonl").open("x",encoding="utf-8") as lineage, (temp/"review-queue.jsonl").open("x",encoding="utf-8") as queue:
            for identifier, label, group, split, evidence in rows:
                groups[split].add(group)
                if name := canonical(printed(evidence["printed"],"issuer.name")):
                    names[split].add(name)
                if uid := uid_key(printed(evidence["printed"],"issuer.uid")):
                    uids[split].add(uid)
                cases[split] += 1
                labels[split][label] += 1
                for path in paths:
                    source_complete[path] += int(printed(evidence["printed"], path) is not None)
                for item in field_reviews(identifier, source_hash, split, evidence, paths):
                    missing[item["field"]] += 1
                    line(queue, item)
                for layout in (("canonical", "indented") if split=="train" else ("canonical",)):
                    key = identifier + "-" + layout
                    line(sft, dict(id=key, split=split, group=group, prompt=texts(evidence,layout), completion=label))
                    line(lineage, dict(record_id=key, source_id=identifier, source_sha256=source_hash, split=split,
                                       issuer_group=group, layout=layout, evidence_sha256=sha(dump(evidence).encode()),
                                       label_source="organizer", human_review="pending"))
                    records[split] += 1
                    output_labels[split][label] += 1
        if groups["train"] & groups["validation"]:
            raise ValueError("Issuer overlap.")
        ontology = {"schema_sha256":sha(schema_bytes), "fields":[
            {"path":path, "schema":node, "observed":source_complete[path], "missing":len(rows)-source_complete[path]} for path,node in paths.items()
        ]}
        for name, doc in (("ontology.json",ontology),("training-slice.json",selected)):
            (temp/name).write_text(dump(doc)+"\n",encoding="utf-8")
        manifest = {
            "format":"foster-decision-corpus-v1", "source":"organizer annotated training CSV",
            "task":"Decision given organizer printed-field annotations and optional registry flags; English prompts",
            "augmentation":"Training only. Reformat the same evidence and reorder the instruction. No new underlying invoices.",
            "issuer_grouping":"Connected components of normalized printed names, tax identifiers and uniquely resolved registry vendors. Sources with no identity evidence share an unknown group.",
            "printed_name_overlap":len(names["train"] & names["validation"]),
            "printed_uid_overlap":len(uids["train"] & uids["validation"]),
            "split_salt":SALT, "source_invoices":len(rows), "source_sha256":source_hash,
            "schema_sha256":ontology["schema_sha256"], "ledger_sha256":ledger_hash,
            "split_invoices":dict(cases), "split_issuer_groups":{s:len(g) for s,g in groups.items()}, "issuer_overlap":0,
            "source_dispositions":dict(labels), "prepared_dispositions":dict(output_labels),
            "prepared_examples":dict(records), "augmentation_examples":cases["train"],
            "field_count":len(paths), "review_queue_items":sum(missing.values()), "review_queue_by_field":dict(missing),
            "field_observations":dict(source_complete), "training_slice":dict(Counter(r["split"] for r in selected)),
            "training_slice_sha256":sha((temp/"training-slice.json").read_bytes()),
            "heldout_ids_sha256":sha("\n".join(sorted(r[0] for r in rows if r[3]=="validation")).encode()),
        }
        (temp/"manifest.json").write_text(json.dumps(manifest,ensure_ascii=False,indent=2,sort_keys=True)+"\n",encoding="utf-8")
        if destination.exists() or destination.is_symlink():
            raise ValueError("Output directory now exists.")
        temp.rename(destination)
    finally:
        if temp.exists():
            shutil.rmtree(temp)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train-csv",type=Path,required=True)
    parser.add_argument("--schema",type=Path,required=True)
    parser.add_argument("--ledger",type=Path)
    parser.add_argument("--output-dir",type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    try:
        prepare(args.train_csv,args.schema,args.ledger,args.output_dir)
    except (ValueError,OSError,KeyError,TypeError) as exc:
        parser.exit(2,f"Preparation failed: {exc}\n")


if __name__ == "__main__":
    main()
