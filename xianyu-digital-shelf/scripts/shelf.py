"""Local-only preparation and reconciliation. Requires Python 3.10+."""
import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

ALLOWED = {".pdf", ".docx", ".pptx", ".txt", ".md", ".epub", ".mp4", ".mov", ".webm", ".m4v"}
BLOCK = re.compile(
    r"论文|综述|文献|预印本|期刊|arxiv|biorxiv|medrxiv|\b(?:papers?|thesis|review|doi)\b|"
    r"学号|身份证|名单|通讯录|内部|私密|私人|成绩|评分|纳新|招新|考核|简历|仅卖家|"
    r"提取码|网盘链接|发货对照|来源清单|阅读说明|password|credential|cookie|secret|"
    r"助记词|密钥|私钥|密码|https?://|pan\.baidu|@|\d{7,}|(?:sk-|ghp_)[a-z0-9_-]{12,}", re.I)
CATEGORIES = [
    ("学习路线", "路线|入门|导读"), ("课程讲义", "课程|讲义|教材|课件"),
    ("项目实践", "实践|练习|实训|案例"), ("使用指南", "指南|手册|工具")]
SKU = re.compile(r"[A-Z][A-Z0-9-]{1,23}")
LINK = re.compile(r"https://pan\.baidu\.com/s/[a-zA-Z0-9_-]{6,}(?:\?pwd=([a-zA-Z0-9]{4}))?")
ITEM = re.compile(r"https://www\.goofish\.com/item\?id=([1-9]\d*)")
REQUIRED = ("文件名", "链接", "提取码", "有效期")


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2)
        f.write("\n")


def sha(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
        return h.hexdigest()


def special(path):
    s = path.lstat()
    return path.is_symlink() or bool(getattr(s, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def safe_label(s):
    require(isinstance(s, str) and re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff ·（）()-]{0,55}", s)
            and s == s.strip(),
            "请换用简短、不含路径或特殊符号的公开名称")
    require(not BLOCK.search(s) and not re.fullmatch(r"con|prn|aux|nul|(?:com|lpt)\d", s, re.I), "名称需复核")
    return s


def validate_source(root, name):
    require(isinstance(name, str) and name and "\\" not in name and ":" not in name, "来源路径异常")
    path = root
    for part in name.split("/"):
        require(part and not part.startswith((".", "~$")) and part == part.strip() and not part.endswith("."), "路径含隐藏或上级目录")
        path = path / part
        require(not special(path), "跳过符号链接和目录联接")
    require(path.is_file() and path.resolve().is_relative_to(root), "来源不在资料库")
    return path


def reason(path, rel):
    if not path.stat().st_size:
        return "空文件"
    if BLOCK.search(unicodedata.normalize("NFKC", rel)):
        return "名称或目录需隔离"
    if path.suffix.lower() not in ALLOWED:
        return "格式未纳入"
    if path.suffix.lower() in {".txt", ".md"}:
        require(path.stat().st_size < 16 * 1024 * 1024, "文本过大，请分开复核")
        if re.search(r"BEGIN [A-Z ]*PRIVATE KEY|ghp_\w{15,}|sk-[\w-]{15,}|(?:token|password|api_key)\s*[:=]|pan\.baidu\.com/s/|\b1[3-9]\d{9}\b", path.read_text(encoding="utf-8-sig"), re.I):
            return "文本疑似含隐私或凭据"
    return ""


def scan(root, plan):
    require(root.is_dir() and not plan.resolve().is_relative_to(root), "清单须放在资料库外")
    rows, seen = [], set()
    def fail(error):
        raise error
    for base, dirs, names in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".") and not special(Path(base) / d))
        for name in sorted(names):
            p = Path(base) / name
            rel = p.relative_to(root).as_posix()
            row = dict(source=rel, decision="hold", sha256="", category="其他", label="",
                       checked=False, rights="", sku="", title="", price_fen=0, reason="")
            rows.append(row)
            try:
                validate_source(root, rel)
                row["reason"] = reason(p, rel)
            except (ValueError, UnicodeError, OSError):
                row["reason"] = "需人工检查"
            if not row["reason"]:
                h = row["sha256"] = sha(p)
                if h in seen:
                    row["reason"] = "内容重复"
                seen.add(h)
                row["category"] = next((c for c, pat in CATEGORIES if re.search(pat, name)), "其他")
    write(plan, {"version": 1, "rows": rows})
    print(f"扫描 {len(rows)} 项，可复核 {sum(not r['reason'] for r in rows)} 项，全部暂缓")


def staged_files(data, root=None):
    require(data["version"] == 1, "清单版本不符")
    used, paths, products = set(), {}, {}
    for r in data["rows"]:
        action = r["decision"]
        if action == "hold":
            continue
        require(action in ("archive", "sell") and r["checked"] is True and not r["reason"], "存在未复核或隔离项")
        h = r["sha256"]
        require(re.fullmatch("[0-9a-f]{64}", h) and h not in used, "缺失或重复的摘要")
        used.add(h)
        ext = Path(r["source"]).suffix.lower()
        require(ext in ALLOWED and not BLOCK.search(r["source"]), "来源未通过复核")
        if root is not None:
            p = validate_source(root, r["source"])
            require(not reason(p, r["source"]) and sha(p) == h, "文件发生变化或需隔离，请重新扫描")
        filename = safe_label(r["label"]) + ext
        if action == "archive":
            require(r["rights"] in ("private", "commercial"), "请核实私存授权")
            relative = f"archive/{safe_label(r['category'])}/{filename}"
        else:
            require(r["rights"] == "commercial", "需确认商业分发权")
            sku, title, price = r["sku"], safe_label(r["title"]), r["price_fen"]
            require(SKU.fullmatch(sku) and type(price) is int and price > 0, "商品编码或分价错误")
            share = f"{sku}__{title}"
            prod = products.setdefault(sku, dict(sku=sku, title=title, price_fen=price, share=share, files=[]))
            require((title, price) == (prod["title"], prod["price_fen"]), "同一编码的标题或价格冲突")
            prod["files"].append(filename)
            relative = f"ready/{share}/{filename}"
        require(relative.casefold() not in paths, "输出文件重名")
        paths[relative.casefold()] = (relative, r["source"], h)
    require(paths, "没有选定文件")
    require(len({p["title"].casefold() for p in products.values()}) == len(products), "不同商品标题相同")
    return list(paths.values()), products


def stage(root, plan, out):
    out = out.absolute()
    require(root.is_dir() and not out.exists() and not out.resolve().is_relative_to(root)
            and not plan.resolve().is_relative_to(root), "请使用库外的新目录和清单")
    paths, products = staged_files(read(plan), root)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tmp:
        temp = Path(tmp) / "batch"
        for rel, src, expected in paths:
            target = temp / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            with validate_source(root, src).open("rb") as a, target.open("xb") as b:
                shutil.copyfileobj(a, b)
            require(sha(target) == expected, "复制后校验失败")
        write(temp / "products.json", list(products.values()))
        require(not out.exists(), "已有同名目录")
        temp.rename(out)
    print(f"本地准备 {len(paths)} 份，商品候选 {len(products)} 个，尚未上传或发布")


def verified(plan, batch):
    paths, products = staged_files(read(plan))
    require(not special(batch) and products and read(batch / "products.json") == list(products.values()), "批次不匹配或缺少商品")
    expected = {path: h for path, _, h in paths}
    allowed_dirs = {str(parent.as_posix()) for p in expected for parent in Path(p).parents}
    for p in batch.rglob("*"):
        rel = p.relative_to(batch).as_posix()
        require(not special(p), "输出含链接")
        if p.is_dir():
            require(rel in allowed_dirs, "存在额外目录")
        elif rel != "products.json":
            require(p.is_file() and rel in expected and sha(p) == expected.pop(rel), "出现额外或被改动的文件")
    require(not expected, "缺少交付文件")
    return products


def pairs(plan, batch, shares):
    products = verified(plan, batch)
    by_name = {r["share"]: r for r in products.values()}
    result, used = {}, set()
    with shares.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        names = reader.fieldnames or []
        require(set(REQUIRED) <= set(names) and len(set(names)) == len(names), "请核对分享 CSV 的列名")
        for r in reader:
            require(None not in r and r["文件名"] in by_name, "有未知分享或列错位")
            item = by_name[r["文件名"]]
            sku, code, link = item["sku"], r["提取码"], r["链接"]
            m = LINK.fullmatch(link)
            require(m and re.fullmatch("[a-zA-Z0-9]{4}", code) and m[1] in (None, code), "分享地址或提取码格式不符")
            key = urlsplit(link).path
            require(r["有效期"] in ("永久", "永久有效", "-1") and sku not in result and key not in used, "非永久分享或重复匹配")
            used.add(key)
            note = f"《{item['title']}》共 {len(item['files'])} 份\n百度网盘 {link}\n提取码 {code}"
            result[sku] = dict(sku=sku, note=note, item_url="", actual_price_fen=0,
                               share_checked=False, note_checked=False, paid_enabled=False,
                               live=False, auto_relist=False)
    require(result.keys() == products.keys(), "分享数量或名称不符")
    return result, products


def pair(plan, batch, shares, notes):
    require(not notes.resolve().is_relative_to(batch.resolve()), "私密记录必须置于批次外")
    result, _ = pairs(plan, batch, shares)
    write(notes, result)
    print(f"已配对 {len(result)} 个商品。请核验云端文件和提取码，再配置付款后发货")


def audit(plan, batch, shares, notes):
    result, products = pairs(plan, batch, shares)
    records = read(notes)
    require(records.keys() == result.keys(), "商品编码集合不一致")
    ids, relist = set(), 0
    errors = []
    for sku, wanted in result.items():
        try:
            row = records[sku]
            require(row["sku"] == sku and row["note"] == wanted["note"], "附言或编码不一致")
            m = ITEM.fullmatch(row["item_url"])
            require(m and m[1] not in ids, "闲鱼商品链接不合规范或重复")
            ids.add(m[1])
            require(type(row["actual_price_fen"]) is int and row["actual_price_fen"] == products[sku]["price_fen"], "价格不一致")
            require(all(row[k] is True for k in ("share_checked", "note_checked", "paid_enabled", "live")), "仍有未核验项")
            require(type(row["auto_relist"]) is bool, "请记录补架开关")
            relist += int(row["auto_relist"])
        except (KeyError, TypeError, ValueError) as exc:
            issue = str(exc) if isinstance(exc, ValueError) else "字段缺失或格式错误"
            errors.append(f"{sku} {issue}")
    require(not errors, " / ".join(errors))
    print(f"本地记录一致 {len(ids)} 项，记录已开补架 {relist} 项。未联网，未验证真实订单")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(required=True)
    for func, fields in [(scan, "root plan"), (stage, "root plan out"),
                         (pair, "plan batch shares notes"), (audit, "plan batch shares notes")]:
        parser = sub.add_parser(func.__name__)
        parser.set_defaults(func=func)
        for key in fields.split():
            parser.add_argument(key, type=Path)
    opts = vars(cli.parse_args())
    fn = opts.pop("func")
    if "root" in opts:
        require(not special(opts["root"]), "来源不能是目录链接")
        opts["root"] = opts["root"].resolve(strict=True)
    fn(**opts)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, AttributeError, OSError, csv.Error) as exc:
        print("未完成。", str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        sys.exit(1)
