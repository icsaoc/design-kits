#!/usr/bin/env python3
"""Audit components/<slug>.json contracts against the previews they claim to describe.

Independent of extract-contract.py on purpose: no shared code, so an extractor bug
cannot vouch for itself. Read-only. Exits 1 on any issue.

Checked for every spec with sourceKind "preview-contract":
  - coverageMatrix.source exists; doNotInvent has >= 2 rules
  - no two generated lines share an identity ([gen:<id>] marker or known unmarked wording)
    in unknowns / usageHints / structurePatterns
  - every state's evidence selector is literally in the preview CSS; disabled / active /
    selected also need matching markup; states == evidence keys
  - every modifier is rendered together with its root and has CSS
  - anatomy + representative selectors are in the CSS and carry no scaffold class
    (tools/contract-scaffold.json); domAnatomy carries no scaffold class
  - anatomy + representative selectors render: each class (outside :not()) is in the preview
    markup and each bare element occurs as <tag in the body
  - every tokensConsumed entry appears in the preview CSS
  - with --baseline: every non-empty v1.0.0 key survives, verbatim, as the same key,
    in legacy, or in provenance.replaced; confidence is never overwritten

Usage:
  python tools/audit-contracts.py [KIT ...] [--baseline PATH_TO_OLD_TREE]
"""
import argparse
import glob
import io
import json
import os
import re
import sys

MARK_START = "/* @component-css-start */"
MARK_END = "/* @component-css-end */"
IMMUTABLE_OK = ("schemaVersion", "sourceKind", "slug")
# Audit's own notion of a class that names a state (not shared with the extractor).
STATE_CLASS_NAME = re.compile(r"^(?:[\w-]+-)?(?:is-)?(?:disabled|active|current|selected|checked|open|error)$")
NEGATIVE_CLAIM = "renders no interactive states"
# What a selector must contain to count as evidence for a state (independent of the extractor).
# Pseudo-classes end at a real boundary: (?![\w-]) so ":hover-x" is not ":hover".
STATE_PSEUDO = {
    "hover": r":hover(?![\w-])",
    "focus": r":focus(?:-within)?(?![\w-])",
    "focus-visible": r":focus-visible(?![\w-])",
    "pressed": r"(?<!:):active(?![\w-])",
    "disabled": r":disabled(?![\w-])",
    "checked": r":checked(?![\w-])",
    "error": r":invalid(?![\w-])",
}
# Attribute evidence; an explicit ="false" negates the state and never counts.
STATE_ATTRS = {
    "disabled": ("aria-disabled", "disabled"),
    "active": ("aria-current",),
    "selected": ("aria-selected",),
    "checked": ("aria-checked",),
    "open": ("aria-expanded",),
    "error": ("aria-invalid",),
    "filled": ("data-filled",),
}
# A class asserts a state by its name, bare or compound (.row-selected, .is-open), as long as
# no hyphen-segment of the name negates it (.not-disabled, .is-not-selected, .non-active).
STATE_WORDS = {
    "disabled": ("disabled",), "active": ("active", "current"), "selected": ("selected",),
    "checked": ("checked",), "open": ("open",), "error": ("error",),
}
NEGATIONS = {"not", "no", "non", "un", "never", "without", "off"}


def class_asserts(cls, state):
    parts = cls.split("-")
    if parts[-1] not in STATE_WORDS.get(state, ()):
        return False
    return not (set(parts[:-1]) & NEGATIONS)


def asserts_state(selector, state):
    """True when the selector itself asserts the state (canonical form), outside :not()."""
    positive = re.sub(r":not\([^()]*\)", "", selector)
    if state in STATE_PSEUDO and re.search(STATE_PSEUDO[state], positive):
        return True
    for name, _, value in re.findall(r"\[([\w-]+)\s*(=\s*[\"']?([^\"'\]]*)[\"']?)?\]", positive):
        if name in STATE_ATTRS.get(state, ()) and value.strip().lower() != "false":
            return True
    return any(class_asserts(c, state) for c in re.findall(r"\.([\w-]+)", positive))


ALL_STATES = sorted(set(STATE_PSEUDO) | set(STATE_ATTRS) | set(STATE_WORDS))


def _candidates_mapped(old, new):
    """list[str] -> list[{type, evidence}]: every old string is the type of one new element."""
    if not (isinstance(old, list) and isinstance(new, list)):
        return False
    types = [e.get("type") for e in new if isinstance(e, dict)]
    return all((isinstance(x, str) and x in types) or (isinstance(x, dict) and x in new) for x in old)


def _hints_extended(old, new):
    """v1 hints kept element-wise, in order, with generated lines only appended after them."""
    return isinstance(old, list) and isinstance(new, list) and new[:len(old)] == old


# Identity of a generated line (audit's own reading): its [gen:<id>] marker, or for text written
# before markers existed, the fixed opening the generator used. Two lines with one identity in
# the same key are two layers of one generated fact - string dedup cannot see a reworded one.
GEN_MARKER = re.compile(r"^\[gen:([^\]\s]+)\] ")
UNMARKED_GENERATED = (
    (r"Original design evidence was not available", "derived-from-preview"),
    (r"Preview has no @component-css markers", "no-markers"),
    (r"Component CSS also read from the linked stylesheet (\S+?):", "linked-css:{}"),
    (r"Wrapper class \.([\w-]+) sits on preview chrome", "wrapper-state:{}"),
    (r"CSS rules for classes or elements the preview does not render", "dead-rules"),
    (r"State-shaped classes rendered without a derivable state", "underived-states"),
    (r"Qualifier \.([\w-]+) \(family of state", "family:{}"),
    (r"Copy component markup from ", "copy-markup"),
    (r"Use colors_and_type\.css \+ components\.css as the executable rendering contract", "rendering-contract"),
)


def line_identity(line):
    if not isinstance(line, str):
        return None
    m = GEN_MARKER.match(line)
    if m:
        return m.group(1)
    for pattern, ident in UNMARKED_GENERATED:
        m = re.match(pattern, line)
        if m:
            return ident.format(*m.groups())
    return None


# The only v1 keys allowed to survive in a changed shape, and how each is compared.
SHAPE_MAPPED = {"semanticTypeCandidates": _candidates_mapped, "usageHints": _hints_extended}


def marker_css(html, preview_path=None):
    """The CSS a contract may cite: the marker block when there is one; otherwise every <style>
    plus linked component stylesheets (not the token sheet, not sheets inside preview/),
    reduced to selectors whose classes all occur in this preview's markup. Own implementation."""
    styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    a, b = styles.find(MARK_START), styles.find(MARK_END)
    if a >= 0 and b > a:
        return styles[a:b]
    if not preview_path:
        return styles
    here = os.path.dirname(os.path.abspath(preview_path))
    body = html[html.find("<body"):]
    in_markup = {c for m in re.findall(r'class="([^"]*)"', body) for c in m.split()}
    extra = []
    for href in re.findall(r'<link\b[^>]*\bhref="([^"]+\.css)"', html):
        sheet = os.path.normpath(os.path.join(here, href))
        if os.path.basename(sheet) == "colors_and_type.css" or os.path.dirname(sheet) == here or not os.path.isfile(sheet):
            continue
        text = re.sub(r"/\*.*?\*/", "", io.open(sheet, encoding="utf-8").read(), flags=re.S)
        for head, rule_body in re.findall(r"([^{}]+)\{([^{}]*)\}", text):
            head = head.strip()
            if head.startswith("@") or head.startswith("from") or head.startswith("to") or head.endswith("%"):
                continue
            keep = [s.strip() for s in head.split(",")
                    if re.findall(r"\.([\w-]+)", s) and set(re.findall(r"\.([\w-]+)", s)) <= in_markup]
            if keep:
                extra.append(f"{','.join(keep)}{{{rule_body}}}")
    return styles + ("\n" + "\n".join(extra) if extra else "")


def css_selectors(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out = set()
    for head in re.findall(r"([^{}]+)\{", css):
        head = head.strip()
        if not head.startswith("@"):
            # @keyframes steps (from / to / 30%) are not selectors
            out.update(s.strip() for s in head.split(",")
                       if s.strip() not in ("from", "to") and not re.fullmatch(r"[\d.]+%", s.strip()))
    return out


CONTROL_DISABLED = re.compile(r"<(?:input|select|textarea|button)\b[^>]*?(?:\sdisabled(?:[\s=/>])|aria-disabled\s*=\s*[\"']?true)", re.I)


def label_control_disabled(body):
    """Own re-derivation of label <-> control: labels whose wrapped control, or the control
    named by for=, is disabled. Returns the set of such <label ...> opening-tag strings."""
    ids_disabled = {m.group(1) for m in re.finditer(r"<(?:input|select|textarea|button)\b[^>]*\bid=\"([^\"]+)\"[^>]*>", body)
                    if CONTROL_DISABLED.search(m.group(0))}
    out = set()
    for m in re.finditer(r"(<label\b[^>]*>)(.*?)</label>", body, re.S):
        opening, inner = m.group(1), m.group(2)
        for_id = re.search(r"\bfor=\"([^\"]+)\"", opening)
        if (for_id and for_id.group(1) in ids_disabled) or (not for_id and CONTROL_DISABLED.search(inner)):
            out.add(opening)
    return out


def markup_carriers(body):
    """class -> list of attribute dicts of the elements that carry it (own tag scan)."""
    out = {}
    labels_off = label_control_disabled(body)
    for tag in re.findall(r"<[a-zA-Z][^<>]*>", body):
        inner = tag[1:-1].rstrip("/").split(None, 1)
        attrs = {}
        # name="v" | name='v' | name=v | bare name
        for m in re.finditer(r'([\w:-]+)(?:\s*=\s*(?:"([^"]*)"|\'([^\']*)\'|([^\s"\'>]+)))?', inner[1] if len(inner) > 1 else ""):
            attrs[m.group(1).lower()] = next((g for g in m.groups()[1:] if g is not None), "")
        if tag in labels_off:
            attrs["__labelled_control_disabled"] = "true"
        for c in attrs.get("class", "").split():
            out.setdefault(c, []).append(attrs)
    return out


def markup_binds(carriers, cls, state):
    """True when the class and the state attribute coincide exactly within the class's root:
    every element carrying the class is in the state, and every same-root element in the
    state carries the class (one disabled .btn.lg among three disabled .btn is not binding)."""
    elements = carriers.get(cls, [])
    test = {
        "disabled": lambda a: (a.get("aria-disabled") == "true" or "disabled" in a
                               or a.get("__labelled_control_disabled") == "true"),
        "active": lambda a: "aria-current" in a and a["aria-current"] != "false",
        "selected": lambda a: a.get("aria-selected") == "true",
    }.get(state)
    if not elements or not test or not all(test(a) for a in elements):
        return False
    roots = {a.get("class", "").split()[0] for a in elements if a.get("class", "").split()}
    if cls in roots:
        return False
    peers = {id(a): a for r in roots for a in carriers.get(r, []) if a.get("class", "").split()[:1] == [r] and test(a)}
    return all(cls in a.get("class", "").split() for a in peers.values())


def parse_scaffold(entry, kit_dir):
    """Audit's own reading of a kit's scaffold entry (not shared with the extractor).
    Returns ({"*": set, "<file>": set, ...}, [errors]). Per-file sets are added to "*"."""
    problems, table = [], {}

    def as_names(value, where):
        ok = isinstance(value, list) and len(value) > 0 and all(isinstance(v, str) and v.strip() for v in value)
        if not ok:
            problems.append(f"scaffold {where}: not a non-empty list of names")
        return set(value) if ok else set()

    if entry is None:
        problems.append("scaffold: kit has no entry in tools/contract-scaffold.json")
    elif isinstance(entry, list):
        table["*"] = as_names(entry, "list")
    elif isinstance(entry, dict):
        if "*" not in entry:
            problems.append('scaffold: object without "*"')
        for key, value in entry.items():
            if key != "*" and not os.path.isfile(os.path.join(kit_dir, "preview", key)):
                problems.append(f'scaffold "{key}": no such preview file')
            if key != "*" and value == "pending":
                table.setdefault("__pending__", set()).add(key)
                continue
            table[key] = as_names(value, f'"{key}"')
    else:
        problems.append(f"scaffold: unsupported type {type(entry).__name__}")
    return table, problems


def scaffold_for(table, preview_path):
    return table.get("*", set()) | table.get(os.path.basename(preview_path), set())


def audit_spec(kit_dir, slug, new, old, scaffold, flag):
    src = new["coverageMatrix"]["source"]
    path = os.path.join(kit_dir, src)
    if not os.path.isfile(path):
        flag("coverageMatrix.source missing")
        return
    html = io.open(path, encoding="utf-8").read()
    css = marker_css(html, path)
    sels = css_selectors(css)
    body = html[html.find("<body"):]
    class_sets = [set(m.split()) for m in re.findall(r'class="([^"]*)"', body)]

    if len(new["doNotInvent"]) < 2:
        flag("doNotInvent < 2")
    # repeated entries mean a non-idempotent writer appended on re-run
    for key in ("doNotInvent", "unknowns", "usageHints", "structurePatterns"):
        items = [json.dumps(v, ensure_ascii=False) for v in new.get(key) or []]
        if len(items) != len(set(items)):
            flag(f"duplicate entries in {key}")
    for key in ("unknowns", "usageHints", "structurePatterns"):
        seen = {}
        for line in new.get(key) or []:
            ident = line_identity(line)
            if ident:
                seen[ident] = seen.get(ident, 0) + 1
        for ident, n in sorted(seen.items()):
            if n > 1:
                flag(f"{key}: {n} generated lines share identity [gen:{ident}] (a reworded note stacked on its older wording)")

    carriers = markup_carriers(body)

    cov = new["stateCoverage"]
    for state, evidence in cov.get("evidence", {}).items():
        for s in evidence:
            if s not in sels:
                flag(f"state {state}: evidence selector not in CSS: {s}")
            # Evidence must assert the state, not only negate it inside :not(...).
            # Canonical form in the selector, or else a class that the markup itself binds
            # to the state: every element carrying it has the matching ARIA attribute.
            if asserts_state(s, state):
                continue
            positive = re.sub(r":not\([^()]*\)", "", s)
            if not any(markup_binds(carriers, c, state) for c in re.findall(r"\.([\w-]+)", positive)):
                flag(f"state {state}: selector asserts it neither canonically nor via markup-bound class: {s}")
        if state == "disabled" and not re.search(r'\sdisabled[\s>=]|aria-disabled|class="[^"]*\b(is-)?disabled\b', body):
            flag("disabled without markup")
        if state in ("active", "selected") and not re.search(
                r'class="[^"]*\b(is-)?(active|current|selected)\b|aria-current|aria-selected', body):
            flag(f"{state} without markup")
    if sorted(cov["states"]) != sorted(cov.get("evidence", {})):
        flag("states != evidence keys")

    # State sentences must be bounded by evidence. A closed-world formula ("do not add others",
    # "do not add any", "include") cannot be guarded: names do not reveal minified state classes.
    for r in new["doNotInvent"]:
        if (r.startswith("Rendered states") or NEGATIVE_CLAIM in r) and (
                "do not add others" in r or "do not add any" in r or r.startswith("Rendered states include")):
            flag(f"closed-world state formula: {r[:70]}")
    states_line = [r for r in new["doNotInvent"] if r.startswith("Rendered states are ")]
    if states_line:
        listed = states_line[0][len("Rendered states are "):].split(".")[0]
        if sorted(x.strip() for x in listed.split(",")) != sorted(cov["states"]):
            flag(f"state sentence lists {listed!r} but stateCoverage.states is {cov['states']}")

    # A negative claim must hold against the same evidence this audit checks.
    if any(NEGATIVE_CLAIM in r for r in new["doNotInvent"]):
        named = sorted(c for c in carriers if STATE_CLASS_NAME.match(c) and c not in scaffold)
        if named:
            flag(f"negative state claim but markup carries state-named classes: {', '.join('.' + c for c in named)}")
        stateful = sorted(x for x in sels if not (set(re.findall(r"\.([\w-]+)", x)) & scaffold)
                          and any(asserts_state(x, st) for st in ALL_STATES))
        if stateful:
            flag(f"negative state claim but CSS styles states: {', '.join(stateful[:4])}")

    listed = {}  # root -> every value listed for it, across all of its dimensions
    seen_dims = set()
    for dim in new["variantDimensions"]:
        root = dim.get("root")
        if not root:
            flag(f"variant dimension without an explicit root: {dim.get('name')}")
            continue
        if not str(dim.get("name", "")).startswith(root + " "):
            flag(f"variant dimension name {dim.get('name')!r} does not start with its root .{root}")
        if (root, dim.get("name")) in seen_dims:
            flag(f"duplicate variant dimension ({root}, {dim.get('name')})")
        seen_dims.add((root, dim.get("name")))
        listed.setdefault(root, set()).update(dim["values"])
        for m in dim["values"]:
            if not any(root in c and m in c for c in class_sets):
                flag(f"modifier .{m} never rendered with .{root}")
            if not any(re.search(r"\." + re.escape(m) + r"(?![\w-])", s) for s in sels):
                flag(f"modifier .{m} has no CSS")

    for r in new["doNotInvent"]:
        if r.startswith("Modifiers of") and "do not add others" in r:
            flag(f"closed-world modifier formula: {r[:70]}")

    # Inverse control: a class rendered on the same element as a styled root, and styled in
    # CSS itself, must be listed for that root - unless it is a proven state class (in the
    # state evidence) or names a state canonically. Stops silent under-reporting like .lg.
    styled = lambda c: any(re.search(r"\." + re.escape(c) + r"(?![\w-])", s) for s in sels)
    state_cls = {c for st, ev in cov.get("evidence", {}).items() for s in ev
                 for c in re.findall(r"\.([\w-]+)", re.sub(r":not\([^()]*\)", "", s))}
    unlisted = set()
    for raw in re.findall(r'class="([^"]*)"', body):
        cls = [c for c in raw.split() if c not in scaffold]
        if len(cls) < 2 or not styled(cls[0]):
            continue
        for m in cls[1:]:
            # no exemption for canonical state names: a .disabled removed from the state
            # evidence must still be accounted for (measured: 0 FAIL on the written contracts)
            if not styled(m) or m in state_cls:
                continue
            if m not in listed.get(cls[0], set()):
                unlisted.add((cls[0], m))
    for root, m in sorted(unlisted):
        flag(f"rendered modifier .{m} on .{root} is styled but not listed")

    for s in new["anatomy"]["selectors"] + new["coverageMatrix"]["representativeSelectors"]:
        if s not in sels:
            flag(f"selector not in CSS: {s}")
        if set(re.findall(r"\.([\w-]+)", s)) & scaffold:
            flag(f"scaffold class in contract selector: {s}")
        # scaffold may also name bare elements (hr used as the demo divider)
        elements = re.findall(r"(?<![.#\w-])([a-z][\w-]*)", re.sub(r"::?[\w-]+(\([^)]*\))?|\[[^\]]*\]", "", s))
        if set(elements) & scaffold:
            flag(f"scaffold element in contract selector: {s}")
    # Rendering control: the CSS check above cannot see a dead rule - styled but never rendered
    # is not a part of the component. Every class a contract selector names (outside :not())
    # must be carried by the preview markup, and every bare element must occur as <tag in the
    # body. One flag per selector, naming the lists it sits in and what is missing.
    where = {}
    for key, items in (("anatomy", new["anatomy"]["selectors"]),
                       ("representativeSelectors", new["coverageMatrix"]["representativeSelectors"])):
        for s in items:
            where.setdefault(s, []).append(key)
    for s, keys in where.items():
        if s.lstrip().startswith("@"):
            continue  # an at-rule is not a selector; "selector not in CSS" above already names it
        positive = re.sub(r"::?[\w-]+(\([^)]*\))?|\[[^\]]*\]", "", s)
        gone = [f".{c}" for c in dict.fromkeys(re.findall(r"\.([\w-]+)", positive)) if c not in carriers]
        gone += [f"<{t}>" for t in dict.fromkeys(re.findall(r"(?<![.#\w-])([a-z][\w-]*)", positive))
                 if t != "html" and not re.search(r"<" + re.escape(t) + r"(?=[\s>/])", body, re.I)]
        if gone:
            flag(f"selector renders nothing in the preview ({', '.join(keys)}): {s} - not in markup: {', '.join(gone)}")

    for c in new["domAnatomy"]["root"]["classes"]:
        if c in scaffold:
            flag(f"scaffold class in domAnatomy: {c}")

    for t in new["tokensConsumed"]:
        if t not in css:
            flag(f"token not in preview CSS: {t}")

    if old is None:
        return
    for k, v in old.items():
        if v in ({}, [], None, "") or k in IMMUTABLE_OK:
            continue
        if k == "confidence":
            if v != new.get("confidence"):
                flag(f"confidence overwritten: {v} -> {new.get('confidence')}")
            continue
        # Exact survival: same key, legacy, or provenance.replaced. No substring matching.
        if new.get(k) == v or new.get("legacy", {}).get(k) == v \
                or new["provenance"].get("replaced", {}).get(k) == v:
            continue
        # Explicit, format-level exceptions (element-wise, never substring):
        if k in SHAPE_MAPPED and SHAPE_MAPPED[k](v, new.get(k)):
            continue
        flag(f'v1.0.0 key "{k}" not preserved: {json.dumps(v, ensure_ascii=False)[:90]}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kits", nargs="*", help="default: every kit listed in tools/contract-scaffold.json")
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    ap.add_argument("--baseline", help="old tree (e.g. an unzipped v1.0.0) for the no-data-loss check")
    args = ap.parse_args()
    root = os.path.abspath(args.root)

    scaffold_map = json.load(io.open(os.path.join(root, "tools", "contract-scaffold.json"), encoding="utf-8"))
    kits = args.kits or [k for k in scaffold_map if not k.startswith("_")]

    issues, checked = [], 0
    for kit in kits:
        kit_dir = os.path.join(root, kit)
        table, problems = parse_scaffold(scaffold_map.get(kit), kit_dir)
        if problems:
            # an unreadable scaffold is an error, never "no scaffold, everything passes"
            issues.extend(f"{kit}: {p}" for p in problems)
            continue
        for path in sorted(glob.glob(os.path.join(kit_dir, "components", "*.json"))):
            slug = os.path.splitext(os.path.basename(path))[0]
            if slug == "index":
                continue
            new = json.load(io.open(path, encoding="utf-8"))
            if new.get("sourceKind") != "preview-contract":
                continue
            old = None
            if args.baseline:
                old_path = os.path.join(args.baseline, kit, "components", f"{slug}.json")
                old = json.load(io.open(old_path, encoding="utf-8")) if os.path.isfile(old_path) else None
            checked += 1
            if os.path.basename(new["coverageMatrix"]["source"]) in table.get("__pending__", set()):
                issues.append(f"{kit}/{slug}: contract written although its scaffold entry is still \"pending\"")
                continue
            scaffold = scaffold_for(table, new["coverageMatrix"]["source"])
            audit_spec(kit_dir, slug, new, old, scaffold, lambda m: issues.append(f"{kit}/{slug}: {m}"))

    for i in issues:
        print(f"FAIL  {i}")
    print(f"\n{checked} contracts audited | {len(issues)} issues"
          + ("" if args.baseline else " | no-data-loss check skipped (no --baseline)"))
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
