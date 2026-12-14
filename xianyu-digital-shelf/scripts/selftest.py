"""Offline integration tests with generated, non-sensitive fixtures."""
import csv
import json
import tempfile
import unittest
from pathlib import Path

import shelf


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.src = self.base / "source"
        self.src.mkdir()
        self.plan, self.batch, self.csv, self.notes = [self.base / n for n in
                                                       ("plan.json", "batch", "shares.csv", "notes.json")]
        for i, name in enumerate(["甲.txt", "乙.txt", "丙.txt", "丁.txt", "论文.txt", "空.txt"]):
            (self.src / name).write_text(str(i) if i != 5 else "", encoding="utf-8")
        (self.src / "重复.txt").write_text("0", encoding="utf-8")
        shelf.scan(self.src, self.plan)
        self.data = shelf.read(self.plan)
        self.rows = [r for r in self.data["rows"] if not r["reason"]]
        self.assertEqual(len(self.rows), 4)
        self.assertTrue(all(r["decision"] == "hold" for r in self.data["rows"]))
        for i, row in enumerate(self.rows):
            sku = "DEMO-A" if i < 2 else "DEMO-B"
            row.update(checked=True, rights="commercial", label="演示" + str(i),
                       decision="sell", sku=sku, title="练习" + sku[-1], price_fen=100)
        self.rows[-1].update(decision="archive", rights="private")
        self.save()
        self.args = self.plan, self.batch, self.csv, self.notes
        self.links = [["DEMO-" + c + "__练习" + c, "https://pan.baidu.com/s/" + "test_only_" + c, "0" + c + "23", "-1"] for c in "BA"]

    def save(self):
        self.plan.write_text(json.dumps(self.data), encoding="utf-8")

    def stage(self):
        shelf.stage(self.src, self.plan, self.batch)

    def pair(self):
        with self.csv.open("w", encoding="utf-8-sig", newline="") as out:
            csv.writer(out).writerows([shelf.REQUIRED] + self.links)
        shelf.pair(*self.args)

    def test_complete(self):
        self.stage()
        self.assertEqual(len(list((self.batch / "archive").rglob("*.txt"))), 1)
        self.pair()
        notes = shelf.read(self.notes)
        self.assertIn("0A23", notes["DEMO-A"]["note"])
        self.assertIn("共 2 份", notes["DEMO-A"]["note"])
        with self.assertRaises(ValueError):
            shelf.audit(*self.args)
        for i, row in enumerate(notes.values(), 1):
            row.update(item_url="https://www.goofish.com/item?id=" + str(i),
                       actual_price_fen=100, live=True, share_checked=True,
                       note_checked=True, paid_enabled=True)
        self.notes.write_text(json.dumps(notes), encoding="utf-8")
        shelf.audit(*self.args)
        original = notes["DEMO-A"]["item_url"]
        notes["DEMO-A"]["item_url"] = original.replace("id=", "id=0")
        self.notes.write_text(json.dumps(notes), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "DEMO-A"):
            shelf.audit(*self.args)
        notes["DEMO-A"]["item_url"] = original
        notes["DEMO-A"]["note"] = notes["DEMO-B"]["note"]
        self.notes.write_text(json.dumps(notes), encoding="utf-8")
        with self.assertRaises(ValueError):
            shelf.audit(*self.args)

    def test_protection(self):
        row = self.rows[0]
        for field, value in [("checked", False), ("label", "../test"), ("source", "../escape.txt"),
                             ("rights", "private"), ("price_fen", -1), ("title", "冲突")]:
            old, row[field] = row[field], value
            self.save()
            with self.assertRaises(ValueError):
                self.stage()
            row[field] = old
        self.save()
        (self.src / row["source"]).write_text("changed", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.stage()

    def test_shares(self):
        self.stage()
        with self.assertRaises(ValueError):
            self.stage()
        for idx, bad in [(3, "7"), (0, "未知目录"), (1, self.links[1][1]),
                         (1, self.links[0][1] + "?pwd=0000"), (2, "x")]:
            old, self.links[0][idx] = self.links[0][idx], bad
            with self.assertRaises(ValueError):
                self.pair()
            self.links[0][idx] = old
        self.links.pop()
        with self.assertRaises(ValueError):
            self.pair()

    def test_untracked(self):
        self.stage()
        (self.batch / "ready" / "extra.txt").write_text("unexpected", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.pair()


if __name__ == "__main__":
    unittest.main()
