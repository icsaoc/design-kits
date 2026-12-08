#!/usr/bin/env python3
"""Validate kit structure and README counts against what is on disk.

Read-only: nothing is generated or rewritten. Exits 1 on any FAIL, 0 otherwise.
WARN lines report known debt that is not yet policy (CDN use, thin contracts...).

Counting rules (the same ones the README kit index uses):
  components  components/*.json, minus index.json
  previews    preview/**/*.html            (preview-scaffold.css is not a preview)
  icons       assets/icons/**/*.svg        (brand marks elsewhere in assets/ are not icons)
  ui pages    ui_kits/*/index.html

Routing is derived through tools/audit-contracts.py (audit_passes), so it follows the audit's
version: a new or stricter audit control can relabel a kit preview-contract-unaudited, and fail
its routing, with no change to the kit's data. That is the gate working, not corruption; the
routing message names the cause (the kit's audit issue count).

Usage:
  python tools/validate-kits.py [--root PATH] [--strict-contract] [--quiet]
"""
import argparse
import glob
import hashlib
import json
import os
import re
import sys

EXPECTED_KITS = 16
CORE_FILES = ["README.md", "SKILL.md", "colors_and_type.css", "css.json", "components/index.json"]
TRIPLET = ["components.css", "metadata.json", "library-consumption.json"]
CONTRACT_KEYS = ["doNotInvent", "stateCoverage", "coverageMatrix"]
# Generator residue that must not ship. Matched as plain substrings in text files.
FORBIDDEN_STRINGS = ["fill-html-head.mjs", "extract-components-css.mjs", "zip structure repair", "zip-audit", "compat-repaired"]
# Preview-page chrome belongs above the @component-css-start marker, never in components.css.
SCAFFOLD_RULE = re.compile(r"^\s*(?:\*|html|body|\.preview|\.section|\.label)\s*\{", re.M)
FORBIDDEN_DIRS = ["linshi"]
CDN_HOSTS = ["unpkg.com", "code.iconify.design", "fonts.googleapis.com", "cdn.jsdelivr.net", "cdnjs.cloudflare.com"]
TEXT_EXT = (".md", ".json", ".css", ".html", ".js", ".mjs", ".sh")
# HTML element names (WHATWG, body content). A scaffold name from this set is read as a class
# by the extractor and as an element too by the audit, so it is flagged wherever it renders.
HTML_TAGS = set("""a abbr address area article aside audio b bdi bdo blockquote br button canvas caption
cite code col colgroup data datalist dd del details dfn dialog div dl dt em embed fieldset figcaption
figure footer form h1 h2 h3 h4 h5 h6 header hgroup hr i iframe img input ins kbd label legend li main
map mark menu meter nav noscript object ol optgroup option output p picture pre progress q rp rt ruby
s samp search section select slot small source span strong sub summary sup svg table tbody td template
textarea tfoot th thead time tr track u ul var video wbr""".split())

results = []  # (level, scope, message)


def report(level, scope, msg):
    results.append((level, scope, msg))


def rel(root, path):
    return os.path.relpath(path, root).replace(os.sep, "/")


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def find_kits(root):
    skip = {"tools"}
    return sorted(
        d for d in os.listdir(root)
        if os.path.isdir(os.path.join(root, d)) and not d.startswith(".") and d not in skip
    )


def disk_counts(kit_dir):
    specs = [p for p in glob.glob(os.path.join(kit_dir, "components", "*.json"))
             if os.path.basename(p) != "index.json"]
    return {
        "components": len(specs),
        "previews": len(glob.glob(os.path.join(kit_dir, "preview", "**", "*.html"), recursive=True)),
        "icons": len(glob.glob(os.path.join(kit_dir, "assets", "icons", "**", "*.svg"), recursive=True)),
        "pages": len(glob.glob(os.path.join(kit_dir, "ui_kits", "*", "index.html"))),
    }


# ---------------------------------------------------------------- README

def parse_readme(root):
    text = read(os.path.join(root, "README.md"))
    # Totals live in the Overview sentence, e.g. "**16 kits**, **150 component specs**".
    labels = {"kits": "kits", "component_specs": "component specs", "preview_pages": "preview pages",
              "ui_kit_pages": "UI kit pages", "svg_icons": "SVG icons"}
    badges = {}
    for key, label in labels.items():
        m = re.search(r"\*\*([\d,]+) " + re.escape(label) + r"\*\*", text)
        if m:
            badges[key] = int(m.group(1).replace(",", ""))
    rows = {}
    for m in re.finditer(r"^\| \[([^\]]+)\]\([^)]+/\) \|[^|]*\| (\d+) \| (\d+) \| (\d+) \| (.*) \|$", text, re.M):
        kit, comps, prevs, icons, pages_cell = m.groups()
        links = len(re.findall(r"\]\([^)]*index\.html\)", pages_cell))
        more = re.search(r"\+(\d+) more", pages_cell)
        rows[kit] = {
            "components": int(comps), "previews": int(prevs), "icons": int(icons),
            "pages": links + (int(more.group(1)) if more else 0),
        }
    return badges, rows


def check_readme(root, kits, counts):
    badges, rows = parse_readme(root)
    for kit in kits:
        if kit not in rows:
            report("FAIL", kit, "missing from README kit index")
            continue
        for field, want in rows[kit].items():
            have = counts[kit][field]
            if have != want:
                report("FAIL", kit, f"README {field} = {want}, disk = {have}")
    for kit in rows:
        if kit not in kits:
            report("FAIL", kit, "listed in README kit index but no such folder")
    totals = {
        "kits": len(kits),
        "component_specs": sum(c["components"] for c in counts.values()),
        "preview_pages": sum(c["previews"] for c in counts.values()),
        "ui_kit_pages": sum(c["pages"] for c in counts.values()),
        "svg_icons": sum(c["icons"] for c in counts.values()),
    }
    for badge, have in totals.items():
        want = badges.get(badge)
        if want is None:
            report("FAIL", "README", f"total '{badge}' not found in Overview")
        elif want != have:
            report("FAIL", "README", f"total {badge} = {want}, disk = {have}")


# ---------------------------------------------------------------- per kit

def check_core(root, kit):
    for f in CORE_FILES:
        if not os.path.isfile(os.path.join(root, kit, f)):
            report("FAIL", kit, f"core file missing: {f}")


def check_triplet(root, kit):
    present = [f for f in TRIPLET if os.path.isfile(os.path.join(root, kit, f))]
    state = "FULL" if len(present) == 3 else "ABSENT" if not present else "PARTIAL"
    report("INFO", kit, f"triplet {state} ({', '.join(present) or 'none'})")


def spec_preview(kit_dir, spec_path, spec):
    cm = spec.get("coverageMatrix")
    if isinstance(cm, dict) and cm.get("source"):
        return cm["source"]
    slug = spec.get("slug") or os.path.splitext(os.path.basename(spec_path))[0]
    return f"preview/component-{slug}.html"


def check_specs(root, kit, strict_contract):
    kit_dir = os.path.join(root, kit)
    no_preview, absent, empty = [], 0, 0
    specs = [p for p in sorted(glob.glob(os.path.join(kit_dir, "components", "*.json")))
             if os.path.basename(p) != "index.json"]
    for p in specs:
        try:
            spec = load_json(p)
        except ValueError as e:
            report("FAIL", kit, f"invalid JSON {rel(root, p)}: {e}")
            continue
        src = spec_preview(kit_dir, p, spec)
        if not os.path.isfile(os.path.join(kit_dir, src)):
            no_preview.append(os.path.basename(p))
        keys = [k for k in CONTRACT_KEYS if k in spec]
        if not keys:
            absent += 1
        elif all(not spec[k] for k in keys):
            empty += 1
    if no_preview:
        report("WARN", kit, f"spec without preview contract: {', '.join(no_preview)}")
    level = "FAIL" if strict_contract else "WARN"
    if empty:
        report(level, kit, f"contract keys present but empty in {empty}/{len(specs)} specs")
    if absent:
        report(level, kit, f"contract keys absent in {absent}/{len(specs)} specs")


def expand(pattern, kit_dir):
    """Resolve a consumption path: {slug}/{type} placeholders and * globs."""
    if "{slug}" in pattern:
        slugs = [os.path.splitext(os.path.basename(p))[0]
                 for p in glob.glob(os.path.join(kit_dir, "components", "*.json"))
                 if os.path.basename(p) != "index.json"]
        return [pattern.replace("{slug}", s) for s in slugs]
    if "{type}" in pattern:
        types = [os.path.basename(os.path.dirname(p))
                 for p in glob.glob(os.path.join(kit_dir, "ui_kits", "*", "index.html"))]
        return [pattern.replace("{type}", t) for t in types]
    return [pattern]


_AUDIT = None


def audit_passes(root, kit):
    """Gate: a kit's preview-contract label counts only if the kit is in the audited set
    (tools/contract-scaffold.json) and audit-contracts.py finds no issue in it. A sourceKind
    written in the JSON is self-report; the audit against the preview is the evidence.
    Returns (passed, why-not)."""
    global _AUDIT
    if _AUDIT is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("audit_contracts", os.path.join(root, "tools", "audit-contracts.py"))
        _AUDIT = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_AUDIT)
    path = os.path.join(root, "tools", "contract-scaffold.json")
    if not os.path.isfile(path):
        return False, "no tools/contract-scaffold.json"
    entry = load_json(path).get(kit)
    if entry is None:
        return False, "kit outside the audited set, no entry in tools/contract-scaffold.json"
    table, problems = _AUDIT.parse_scaffold(entry, os.path.join(root, kit))
    if problems:
        return False, f"scaffold entry unreadable: {problems[0]}"
    issues = []
    for p in glob.glob(os.path.join(root, kit, "components", "*.json")):
        if os.path.basename(p) == "index.json":
            continue
        new = load_json(p)
        if new.get("sourceKind") != "preview-contract":
            continue
        _AUDIT.audit_spec(os.path.join(root, kit), os.path.basename(p)[:-5], new, None,
                          _AUDIT.scaffold_for(table, new["coverageMatrix"]["source"]), issues.append)
    return not issues, (f"audit has {len(issues)} issue(s) in kit; see tools/audit-contracts.py {kit}"
                        if issues else None)


def derived_contract_kind(root, kit):
    """componentContractKind as the specs on disk make it: the one kind they share, or
    "mixed" with exact counts. A preview-contract spec outside the audited set, or in a kit
    whose audit fails, counts as "preview-contract-unaudited". Returns (kind, counts, why)."""
    counts = {}
    passed, why = None, None
    for p in glob.glob(os.path.join(root, kit, "components", "*.json")):
        if os.path.basename(p) == "index.json":
            continue
        try:
            kind = load_json(p).get("sourceKind") or "(none)"
        except ValueError:
            kind = "(invalid)"
        if kind == "preview-contract":
            if passed is None:
                passed, why = audit_passes(root, kit)
            if not passed:
                kind = "preview-contract-unaudited"
        counts[kind] = counts.get(kind, 0) + 1
    if len(counts) == 1:
        return next(iter(counts)), None, why
    return "mixed", dict(sorted(counts.items())), why


def check_routing(root, kit):
    """library-consumption.json must route by what components/*.json actually are."""
    path = os.path.join(root, kit, "library-consumption.json")
    if not os.path.isfile(path):
        return
    try:
        lc = load_json(path)
    except ValueError:
        return  # reported by check_consumption
    kind, counts, why = derived_contract_kind(root, kit)
    cause = f" (unaudited: {why})" if why else ""
    if kind == "preview-contract-unaudited" or (counts or {}).get("preview-contract-unaudited"):
        report("WARN", kit, f"preview-contract specs routed as preview-contract-unaudited{cause}")
    declared = lc.get("componentContractKind")
    enum_path = os.path.join(root, "tools", "contract-kinds.json")
    kinds = {k: v for k, v in load_json(enum_path).items() if not k.startswith("_")} if os.path.isfile(enum_path) else {}
    if declared is not None:
        if declared not in kinds:
            report("FAIL", kit, f"componentContractKind {declared!r} is not in tools/contract-kinds.json")
        elif lc.get("componentContractKindMeaning") != kinds[declared]:
            report("FAIL", kit, "componentContractKindMeaning is missing or differs from tools/contract-kinds.json")
        for k in (lc.get("componentContractKinds") or {}):
            if k not in kinds:
                report("FAIL", kit, f"componentContractKinds key {k!r} is not in tools/contract-kinds.json")
    if declared is None:
        report("WARN", kit, f"library-consumption.json has no componentContractKind; disk says {kind}"
                            + (f" {counts}" if counts else "") + cause)
        return
    if declared != kind:
        report("FAIL", kit, f"componentContractKind = {declared!r}, disk says {kind!r}"
                            + (f" {counts}" if counts else "") + cause)
    elif counts is not None and lc.get("componentContractKinds") != counts:
        report("FAIL", kit, f"componentContractKinds = {lc.get('componentContractKinds')}, disk says {counts}")


def check_consumption(root, kit):
    path = os.path.join(root, kit, "library-consumption.json")
    if not os.path.isfile(path):
        return
    kit_dir = os.path.join(root, kit)
    strings = []

    def walk(o):
        if isinstance(o, dict):
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str) and " " not in o and re.search(r"\.(html|css|json|svg|js|png)$", o):
            strings.append(o)

    try:
        walk(load_json(path))
    except ValueError as e:
        report("FAIL", kit, f"invalid JSON library-consumption.json: {e}")
        return
    missing = set()
    for s in strings:
        for candidate in expand(s, kit_dir):
            if "*" in candidate:
                if not glob.glob(os.path.join(kit_dir, candidate), recursive=True):
                    missing.add(candidate)
            elif not (os.path.exists(os.path.join(kit_dir, candidate))
                      or ("/" not in candidate and os.path.exists(os.path.join(kit_dir, "assets", "icons", candidate)))
                      # preview/component-{slug}.html is satisfied by preview/ui-{slug}.html
                      or (candidate.startswith("preview/component-")
                          and os.path.exists(os.path.join(kit_dir, candidate.replace("preview/component-", "preview/ui-", 1))))):
                missing.add(candidate)
    for m in sorted(missing):
        report("FAIL", kit, f"library-consumption.json points at missing path: {m}")


def check_doc_refs(root, kit):
    """Backticked kit-relative paths in README/SKILL must exist."""
    kit_dir = os.path.join(root, kit)
    for doc in ("README.md", "SKILL.md"):
        p = os.path.join(kit_dir, doc)
        if not os.path.isfile(p):
            continue
        for ref in sorted(set(re.findall(r"`((?:preview|components|ui_kits|assets)/[\w./-]+)`", read(p)))):
            if "*" in ref or not os.path.splitext(ref)[1]:
                continue
            if not os.path.exists(os.path.join(kit_dir, ref)):
                report("FAIL", kit, f"{doc} references missing file: {ref}")


def check_preview_pairs(root, kit):
    """Unprefixed preview/X.html next to preview/component-X.html is a pending dedup."""
    prev_dir = os.path.join(root, kit, "preview")
    names = {os.path.basename(p) for p in glob.glob(os.path.join(prev_dir, "*.html"))}
    dupes = sorted(n for n in names if not n.startswith("component-") and f"component-{n}" in names)
    if dupes:
        report("WARN", kit, f"{len(dupes)} unprefixed preview duplicates pending dedup: {', '.join(dupes)}")


def check_assets(root, kit, notice_svgs):
    kit_dir = os.path.join(root, kit)
    for p in glob.glob(os.path.join(kit_dir, "assets", "**", "*.svg"), recursive=True):
        r = rel(root, p)
        if "/assets/icons/" in r:
            continue
        if r not in notice_svgs:
            report("FAIL", kit, f"SVG outside assets/icons/ and not in NOTICE allowlist: {r}")
    for p in glob.glob(os.path.join(kit_dir, "*", "")):
        name = os.path.basename(os.path.dirname(p))
        if name in FORBIDDEN_DIRS:
            report("FAIL", kit, f"working directory shipped: {name}/")
    # A kit-root icons/ that only mirrors assets/icons/ is a flattened duplicate.
    root_icons = glob.glob(os.path.join(kit_dir, "icons", "*.svg"))
    if root_icons:
        canonical = {sha(p) for p in glob.glob(os.path.join(kit_dir, "assets", "icons", "**", "*.svg"), recursive=True)}
        mirrored = sum(1 for p in root_icons if sha(p) in canonical)
        report("WARN", kit, f"icons/ at kit root duplicates assets/icons/ ({mirrored}/{len(root_icons)} byte-identical)")


def check_components_css(root, kit):
    path = os.path.join(root, kit, "components.css")
    if not os.path.isfile(path):
        return
    hits = SCAFFOLD_RULE.findall(read(path))
    if hits:
        kinds = sorted({h.strip().rstrip("{").strip() for h in hits})
        report("WARN", kit, f"components.css carries preview-page scaffold ({len(hits)} rules: {', '.join(kinds)})")


def check_quality_reports(root, kit):
    for p in glob.glob(os.path.join(root, kit, "ui_kits", "*", "quality-report.json")):
        report("FAIL", kit, f"generator telemetry in showcase folder: {rel(root, p)} (belongs in .github/quality/)")


# ---------------------------------------------------------------- repo wide

def check_forbidden_strings(root, kits):
    hits = {}
    for kit in kits:
        for p in glob.glob(os.path.join(root, kit, "**", "*"), recursive=True):
            if not p.endswith(TEXT_EXT) or not os.path.isfile(p):
                continue
            text = read(p)
            for s in FORBIDDEN_STRINGS:
                if s in text:
                    hits.setdefault(s, []).append(rel(root, p))
    for s, files in hits.items():
        report("FAIL", "repo", f"'{s}' in {len(files)} file(s): {', '.join(files[:4])}{' ...' if len(files) > 4 else ''}")


def check_scaffold_tag_names(root, kits):
    """Diagnostic only, no behaviour change: a scaffold name that is also an HTML element and
    occurs as <name in any preview of the kit is ambiguous (GoldenTime: .label is chrome in
    button/card, <label> is a part of input). Listed with where it is declared and rendered.
    No exemptions, hr in Minimalist included: an exemption would be an unverified way to silence it."""
    path = os.path.join(root, "tools", "contract-scaffold.json")
    if not os.path.isfile(path):
        return
    table = load_json(path)
    for kit in kits:
        entry = table.get(kit)
        if isinstance(entry, list):
            entry = {"*": entry}
        if not isinstance(entry, dict):
            continue
        declared = {}
        for key, names in entry.items():
            for n in names if isinstance(names, list) else []:
                declared.setdefault(n, []).append(key)
        previews = sorted(glob.glob(os.path.join(root, kit, "preview", "**", "*.html"), recursive=True))
        for name in sorted(n for n in declared if n in HTML_TAGS):
            tag = re.compile(r"<" + re.escape(name) + r"(?=[\s>/])", re.I)
            hits = [rel(os.path.join(root, kit), p) for p in previews if tag.search(read(p))]
            if hits:
                report("WARN", kit, f"scaffold name '{name}' (declared in {', '.join(declared[name])}) is also an "
                                    f"HTML element rendered as <{name}> in: {', '.join(hits)}")


def check_cdn(root, kits):
    for kit in kits:
        hosts = set()
        for p in glob.glob(os.path.join(root, kit, "**", "*.html"), recursive=True):
            text = read(p)
            hosts.update(h for h in CDN_HOSTS if h in text)
        if hosts:
            report("WARN", kit, f"runtime CDN: {', '.join(sorted(hosts))}")


def notice_allowlist(root):
    path = os.path.join(root, "NOTICE.md")
    return set(re.findall(r"`([\w./-]+\.svg)`", read(path))) if os.path.isfile(path) else set()


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    ap.add_argument("--strict-contract", action="store_true", help="empty or absent spec contracts FAIL instead of WARN")
    ap.add_argument("--quiet", action="store_true", help="hide INFO lines")
    args = ap.parse_args()
    root = os.path.abspath(args.root)

    kits = find_kits(root)
    if len(kits) != EXPECTED_KITS:
        report("FAIL", "repo", f"expected {EXPECTED_KITS} kit folders, found {len(kits)}: {', '.join(kits)}")

    counts = {k: disk_counts(os.path.join(root, k)) for k in kits}
    notice_svgs = notice_allowlist(root)
    for kit in kits:
        check_core(root, kit)
        check_triplet(root, kit)
        check_specs(root, kit, args.strict_contract)
        check_consumption(root, kit)
        check_doc_refs(root, kit)
        check_preview_pairs(root, kit)
        check_assets(root, kit, notice_svgs)
        check_quality_reports(root, kit)
        check_components_css(root, kit)
        check_routing(root, kit)
    check_readme(root, kits, counts)
    check_forbidden_strings(root, kits)
    check_cdn(root, kits)
    check_scaffold_tag_names(root, kits)

    order = {"FAIL": 0, "WARN": 1, "INFO": 2}
    for level, scope, msg in sorted(results, key=lambda r: (order[r[0]], r[1])):
        if args.quiet and level == "INFO":
            continue
        print(f"{level:4}  {scope:<11} {msg}")
    fails = sum(1 for r in results if r[0] == "FAIL")
    warns = sum(1 for r in results if r[0] == "WARN")
    print(f"\n{len(kits)} kits | {fails} FAIL | {warns} WARN")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
