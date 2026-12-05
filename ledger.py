"""Read a fixed snapshot of the sponsor's three ledger tables. Return evidence flags only."""
import re
import sqlite3
import unicodedata
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path


def canonical(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def uid_key(value):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"(mwst|tva|iva|vat)$", "", canonical(value)))


def account_key(value):
    return "".join(canonical(value).split())


def day(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


class Ledger:
    def __init__(self, snapshot: Path):
        self.suppliers = {}
        self.ids = defaultdict(set)
        self.names = defaultdict(set)
        self.accounts = defaultdict(set)
        self.blocked = set()
        self.paid = {}
        uri = snapshot.resolve(strict=True).as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            for key, name, uid, iban in db.execute("SELECT vendor_key, name, uid, iban FROM vendors"):
                name, uid, iban = canonical(name), uid_key(uid), account_key(iban)
                self.suppliers[key] = (name, uid, iban)
                for index, value in ((self.names, name), (self.ids, uid), (self.accounts, iban)):
                    if value:
                        index[value].add(key)
            for name, uid, iban in db.execute("SELECT name, uid, iban FROM blacklist"):
                for kind, value in (("name", canonical(name)), ("uid", uid_key(uid)), ("iban", account_key(iban))):
                    if value:
                        self.blocked.add((kind, value))
            for key, number, paid_on in db.execute("SELECT vendor_key, invoice_number, paid_on FROM paid_invoices"):
                self.paid[key, canonical(number)] = day(paid_on)

    def matches(self, extraction):
        issuer = extraction["issuer"]
        return (self.names.get(canonical(issuer["name"]), set())
                | self.ids.get(uid_key(issuer["uid"]), set())
                | self.accounts.get(account_key(extraction["payment"]["iban"]), set()))

    def flags(self, extraction):
        issuer = extraction["issuer"]
        name = canonical(issuer["name"])
        uid = uid_key(issuer["uid"])
        account = account_key(extraction["payment"]["iban"])
        number = canonical(extraction["number"])
        matches = self.matches(extraction)
        supplier = next(iter(matches)) if len(matches) == 1 else None
        supplied = {"name": name, "uid": uid, "iban": account}
        flags = {
            "vendor_match_count": len(matches),
            "blacklist_match": any((kind, value) in self.blocked for kind, value in supplied.items()),
            "paid_before_invoice_issue": None,
            "printed_uid_matches_vendor": None,
            "printed_name_matches_vendor": None,
            "printed_iban_matches_vendor": None,
        }
        if supplier is not None:
            known_name, known_uid, known_account = self.suppliers[supplier]
            for field, observed, known in (("name", name, known_name), ("uid", uid, known_uid),
                                           ("iban", account, known_account)):
                if observed and known:
                    flags[f"printed_{field}_matches_vendor"] = observed == known
            issued = day(extraction["issued_on"])
            if number and issued is not None:
                key = (supplier, number)
                if key not in self.paid:
                    flags["paid_before_invoice_issue"] = False
                else:
                    paid = self.paid[key]
                    if paid is not None and paid != issued:
                        flags["paid_before_invoice_issue"] = paid < issued
        return flags
