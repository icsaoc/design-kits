#!/usr/bin/env python3
"""Fill components/<slug>.json from what the preview actually renders.

Deterministic: every value comes from the preview's @component-css marker block
and its <body> markup. Nothing is invented; claims in the old spec that the
preview does not render are moved to provenance.replaced, not kept as contract.

Output shape follows the canonical schema (TRAEWork/components/alert.json).

Scaffold (preview-page chrome, never part of the contract):
  * / html / body, plus the classes (or bare element names, e.g. hr) declared for the kit
  in tools/contract-scaffold.json.
  The list is a reviewed decision, not inferred: preview chrome is copy-pasted with
  variations and shares names with real parts (.meta), so no rule separates it reliably.
  Classes defined in >= SCAFFOLD_MIN_PREVIEWS previews are printed as candidates only;
  --write is refused for a kit without a declared list.

States, named from their evidence (a state is kept only if the preview renders it):
  :hover -> hover   :focus / :focus-within -> focus   :focus-visible -> focus-visible
  :active -> pressed
  :disabled, .disabled, .is-disabled, [aria-disabled] -> disabled  (needs disabled markup)
  .active, .is-active, .current, [aria-current] -> active           (needs the class/attr)
  .selected, .is-selected, [aria-selected] -> selected
  :checked, .checked, [aria-checked] -> checked
  .open, .is-open, [aria-expanded] -> open
  .error, .is-error, :invalid, [aria-invalid] -> error
  a class found only on elements with aria-disabled / disabled / aria-current / aria-selected
    -> that state (a minified state class, e.g. .d on an aria-disabled sidebar)
  [data-filled] -> filled   (the class .filled stays a modifier: it is ambiguous with a filled style)

Usage:
  python tools/extract-contract.py KIT            dry run: summary + acceptance per spec
  python tools/extract-contract.py KIT --write    rewrite components/<slug>.json
"""
import argparse
import glob
import io
import json
import os
import re
import sys
from html.parser import HTMLParser

SCAFFOLD_MIN_PREVIEWS = 3
MARK_START = "/* @component-css-start */"
MARK_END = "/* @component-css-end */"
TOOL = "tools/extract-contract.py"

PSEUDO_STATES = {"hover": "hover", "focus": "focus", "focus-within": "focus",
                 "focus-visible": "focus-visible", "active": "pressed",
                 "disabled": "disabled", "checked": "checked", "invalid": "error"}
CLASS_STATES = {"disabled": "disabled", "is-disabled": "disabled",
                "active": "active", "is-active": "active", "current": "active", "is-current": "active",
                "selected": "selected", "is-selected": "selected",
                "checked": "checked", "open": "open", "is-open": "open",
                "error": "error", "is-error": "error", "row-selected": "selected"}
ATTR_STATES = {"aria-disabled": "disabled", "disabled": "disabled", "aria-current": "active",
               "aria-selected": "selected", "aria-checked": "checked", "checked": "checked",
               "aria-expanded": "open", "aria-invalid": "error", "data-filled": "filled"}
# Pseudo states that need markup to be visible; hover/focus/pressed only need the element.
# A class that names a state, bare or compound (.disabled, .is-open, .row-selected).
STATE_SHAPED = re.compile(r"^(?:[\w-]+-)?(?:is-)?(disabled|active|current|selected|checked|open|error)$")
NUMERIC_UTILITY = re.compile(r"^([a-z]{1,3})(\d{1,3})$")
PSEUDO_NEEDS_ATTR = {"disabled": ("disabled",), "checked": ("checked",), "invalid": ("aria-invalid", "required")}

FIXED_DO_NOT_INVENT = [
    "Do not add variants or states that are absent from the preview marker block without updating the component contract.",
    "Do not add visual states or component parts not present in the preview or components.css.",
    "Do not treat this inferred JSON as original Figma evidence.",
]
CANONICAL_ORDER = [
    "schemaVersion", "slug", "name", "category", "sourceKind", "confidence",
    "semanticTypeCandidates", "variantDimensions", "coverageMatrix", "sizeDeltas",
    "stateCoverage", "representativeVariants", "anatomy", "structurePatterns",
    "usageHints", "doNotInvent", "unknowns", "tokensConsumed", "domAnatomy",
    "provenance", "assetsConsumed",
]


# ---------------------------------------------------------------- parsing

class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.parent, self.children = tag, parent, []
        self.attrs = dict(attrs)
        self.classes = (self.attrs.get("class") or "").split()


class Markup(HTMLParser):
    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self):
        super().__init__()
        self.root = Node("#root", [], None)
        self.cur = self.root
        self.in_body = False

    def handle_starttag(self, tag, attrs):
        if tag == "body":
            self.in_body = True
            return
        if not self.in_body:
            return
        node = Node(tag, attrs, self.cur)
        self.cur.children.append(node)
        if tag not in self.VOID:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        if self.in_body:
            self.cur.children.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        if tag == "body":
            self.in_body = False
            return
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent


def walk(node):
    for c in node.children:
        yield c
        yield from walk(c)


def css_rules(css):
    """Flatten CSS into (selectors, body). @media contents are kept, other at-rules skipped."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    out, i, n = [], 0, len(css)
    while i < n:
        j = css.find("{", i)
        if j < 0:
            break
        head = css[i:j].strip()
        depth, k = 1, j + 1
        while k < n and depth:
            depth += {"{": 1, "}": -1}.get(css[k], 0)
            k += 1
        body = css[j + 1:k - 1]
        if head.startswith("@media") or head.startswith("@supports"):
            out.extend(css_rules(body))
        elif not head.startswith("@"):
            out.append(([s.strip() for s in head.split(",") if s.strip()], body))
        i = k
    return out


def classes_in(selector):
    return re.findall(r"\.(-?[_a-zA-Z][\w-]*)", selector)


# ---------------------------------------------------------------- preview model

TOKEN_SHEET = "colors_and_type.css"


class Preview:
    def __init__(self, path):
        self.path = path
        html = io.open(path, encoding="utf-8").read()
        styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
        a, b = styles.find(MARK_START), styles.find(MARK_END)
        self.has_markers = a >= 0 and b > a
        self.css = styles[a + len(MARK_START):b] if self.has_markers else styles
        self.rules = css_rules(self.css)
        m = Markup()
        m.feed(html)
        self.nodes = list(walk(m.root))
        self.html = html
        self.linked = []
        if not self.has_markers:
            self._add_linked_css()

    def _add_linked_css(self):
        """No marker block: the component CSS may live in a linked stylesheet (Volcengine).
        Take linked sheets except the token sheet and anything inside preview/ (preview chrome
        by location), and keep only selectors whose classes ALL appear in this preview's
        markup - a rule for a class the preview does not render never enters."""
        here = os.path.dirname(os.path.abspath(self.path))
        markup = self.markup_classes()
        for href in re.findall(r"<link\b[^>]*\bhref=\"([^\"]+\.css)\"", self.html):
            sheet = os.path.normpath(os.path.join(here, href))
            if os.path.basename(sheet) == TOKEN_SHEET or os.path.dirname(sheet) == here or not os.path.isfile(sheet):
                continue
            kept = []
            for sels, body in css_rules(io.open(sheet, encoding="utf-8").read()):
                ok = [s for s in sels if classes_in(s) and set(classes_in(s)) <= markup]
                if ok:
                    kept.append((ok, body))
            self.rules.extend(kept)
            self.css += "\n" + "\n".join(f"{','.join(s)}{{{b}}}" for s, b in kept)
            self.linked.append((os.path.relpath(sheet, here).replace(os.sep, "/"), len(kept)))

    def defined_classes(self):
        return {c for sels, _ in self.rules for s in sels for c in classes_in(s)}

    def markup_classes(self):
        return {c for n in self.nodes for c in n.classes}

    def has_attr(self, name):
        return any(name in n.attrs for n in self.nodes)


def scaffold_candidates(previews):
    counts = {}
    for p in previews:
        for c in p.defined_classes():
            counts[c] = counts.get(c, 0) + 1
    # State classes (.disabled, .active...) are shared by design, not page chrome.
    return {c for c, k in counts.items() if k >= SCAFFOLD_MIN_PREVIEWS and c not in CLASS_STATES}


def declared_scaffold(root, kit):
    """The kit's raw entry in tools/contract-scaffold.json, or None when absent."""
    path = os.path.join(root, "tools", "contract-scaffold.json")
    if not os.path.isfile(path):
        return None
    return json.load(io.open(path, encoding="utf-8")).get(kit)


def scaffold_resolver(entry, kit_dir):
    """Parse one kit entry. Returns (resolve, errors), resolve(preview_basename) -> set.

    Accepted shapes:
      ["row", "label"]                                   applies to every preview
      {"*": ["row", "label"], "component-x.html": [...]} per-file entries ADD to "*"
    A per-file entry can only add scaffold (restrict the contract), never replace "*",
    so it can never widen the contract back to "no scaffold". An entry that resolves to
    no class names, a dict without "*", or a key naming no preview file is an error.
    """
    def names(value, where):
        if not isinstance(value, list) or not value or not all(isinstance(v, str) and v.strip() for v in value):
            errors.append(f"{where}: must be a non-empty list of class/element names")
            return set()
        return set(value)

    errors, pending = [], set()
    if isinstance(entry, list):
        star, per_file = names(entry, "entry"), {}
    elif isinstance(entry, dict):
        if not entry:
            errors.append("entry: empty object")
        if "*" not in entry:
            errors.append('entry: object form requires a "*" list')
        star = names(entry.get("*"), '"*"') if "*" in entry else set()
        per_file = {}
        for key, value in entry.items():
            if key == "*":
                continue
            if not os.path.isfile(os.path.join(kit_dir, "preview", key)):
                errors.append(f'"{key}": no such file in preview/')
            if value == "pending":
                pending.add(key)  # reviewed list not approved yet: never written
                continue
            per_file[key] = names(value, f'"{key}"')
    else:
        errors.append(f"entry: expected a list or an object, got {type(entry).__name__}")
        star, per_file = set(), {}
    resolve = lambda basename: star | per_file.get(basename, set())
    resolve.pending = pending
    return resolve, errors


def is_scaffold_selector(sel, scaffold):
    # Anything rooted at the page (html.dark, body.x, :root) is preview chrome.
    if re.match(r"\s*(html|body|:root)\b", sel):
        return True
    bare = re.sub(r"::?[\w-]+(\([^)]*\))?", "", sel)
    tokens = re.findall(r"[.#]?[\w-]+|\*", bare)
    for t in tokens:
        if t.startswith("."):
            if t[1:] not in scaffold:
                return False
        elif t not in ("*", "html", "body", ":root") and t not in scaffold:
            return False
    return True


# ---------------------------------------------------------------- extraction

def extract(kit_dir, slug, prev, scaffold):
    rel_src = os.path.relpath(prev.path, kit_dir).replace(os.sep, "/")
    # A class that only ever rides on scaffold elements (.surface.dark) is scaffold here too.
    carriers = {}
    for n in prev.nodes:
        for c in n.classes:
            carriers.setdefault(c, []).append(n)
    declared = set(scaffold)
    riders = {c for c, ns in carriers.items()
              if all(set(n.classes) & declared for n in ns) and c not in CLASS_STATES and c not in declared}
    # ...unless the component CSS uses it to style a real part (.hovered .field on a demo
    # spec-card): then it is a wrapper-state class. It stays in the contract literally, it is
    # never derived as a component state, and unknowns names it (GoldenTime input, decision b).
    rule_classes = [set(classes_in(s)) for sels, _ in prev.rules for s in sels]
    wrapper_states = sorted(c for c in riders | {c for c, ns in carriers.items()
                                                 if all(set(n.classes) & declared for n in ns) and c in CLASS_STATES}
                            if any(c in cs and cs - declared - riders - {c} for cs in rule_classes))
    scaffold = declared | (riders - set(wrapper_states))
    all_rules = [(s, body) for sels, body in prev.rules for s in sels if not is_scaffold_selector(s, scaffold)]
    # Rules scoped by preview chrome (.state-mini .sidebar-demo) size the demo, not the component.
    comp_rules = [(s, b) for s, b in all_rules if not set(classes_in(s)) & scaffold]
    chrome_scoped = [s for s, _ in all_rules if set(classes_in(s)) & scaffold]
    # A rule naming a class or element the preview never renders styles nothing here: dead
    # CSS, not a part of the component (GoldenTime data-table .section-head, h4, button).
    # Read from the parsed nodes; functional pseudo arguments (:not(.x)) are not required.
    rendered_classes, rendered_tags = prev.markup_classes(), {n.tag for n in prev.nodes}

    def unrendered(sel):
        positive = re.sub(r"\[[^\]]*\]", "", re.sub(r":[\w-]+\([^()]*\)", "", sel))
        missing = ["." + c for c in dict.fromkeys(classes_in(positive)) if c not in rendered_classes]
        for compound in re.split(r"\s*[>+~]\s*|\s+", positive.strip()):
            tag = re.match(r"[a-zA-Z][\w-]*", compound)
            if tag and tag.group(0).lower() not in rendered_tags:
                missing.append(f"<{tag.group(0).lower()}>")
        return missing
    dead = [(s, unrendered(s), b) for s, b in comp_rules if unrendered(s)]
    comp_rules = [(s, b) for s, b in comp_rules if not unrendered(s)]
    selectors = list(dict.fromkeys(s for s, _ in comp_rules))
    markup = prev.markup_classes() - scaffold

    # A class that only ever appears on elements carrying a state attribute is that state
    # written as a class (Barbie: <aside class="s d" aria-disabled="true">, .d{opacity:.56}).
    ids = {n.attrs["id"]: n for n in prev.nodes if n.attrs.get("id")}

    def label_control(n):
        """The control a <label> labels: the one it wraps, or the element its for= names.
        Only this pairing counts - never 'some disabled element somewhere in the subtree'."""
        if n.tag != "label":
            return None
        if n.attrs.get("for"):
            return ids.get(n.attrs["for"])
        stack = list(n.children)
        while stack:
            d = stack.pop(0)
            if d.tag in ("input", "select", "textarea", "button"):
                return d
            stack.extend(d.children)
        return None

    def attr_state(n):
        a = n.attrs
        if a.get("aria-disabled") == "true" or "disabled" in a:
            return "disabled"
        if a.get("aria-current") not in (None, "false"):
            return "active"
        if a.get("aria-selected") == "true":
            return "selected"
        ctl = label_control(n)
        if ctl is not None and (ctl.attrs.get("aria-disabled") == "true" or "disabled" in ctl.attrs):
            return "disabled"
        return None
    bound = {}
    for c, ns in carriers.items():
        if c in scaffold or c in CLASS_STATES:
            continue
        kinds = {attr_state(n) for n in ns}
        # the class must add something: not also the element's own root class
        if len(kinds) == 1 and None not in kinds and all(n.classes and n.classes[0] != c for n in ns):
            kind = kinds.pop()
            # Both directions: every same-root element in that state must carry the class too.
            # Nerv .lg sits on 1 of 3 disabled .btn - a size that happens to be disabled once.
            roots = {n.classes[0] for n in ns}
            peers = [m for m in prev.nodes if m.classes and m.classes[0] in roots and attr_state(m) == kind]
            if all(c in m.classes for m in peers):
                bound[c] = kind
    class_states = {c: s for c, s in {**CLASS_STATES, **bound}.items() if c not in wrapper_states}

    # states
    states = {}
    for s in selectors:
        # :not(...) negates: .x:hover:not(:disabled) is hover evidence, never disabled evidence.
        scan = re.sub(r":not\([^()]*\)", "", s)
        for pseudo in re.findall(r"(?<!:):([\w-]+)", scan):
            name = PSEUDO_STATES.get(pseudo)
            if not name:
                continue
            needs = PSEUDO_NEEDS_ATTR.get(pseudo)
            if needs and not any(prev.has_attr(a) for a in needs):
                continue
            states.setdefault(name, []).append(s)
        for c in classes_in(scan):
            if c in class_states and c in markup:
                states.setdefault(class_states[c], []).append(s)
        for attr in re.findall(r"\[([\w-]+)", scan):
            if attr in ATTR_STATES and prev.has_attr(attr):
                states.setdefault(ATTR_STATES[attr], []).append(s)
    state_classes = set(class_states) | (set(CLASS_STATES) - set(wrapper_states))

    # anatomy: plain structural selectors, no state / pseudo / attribute
    anatomy = [s for s in selectors
               if not re.search(r"[:\[]", s) and not set(classes_in(s)) & state_classes]
    # Generated parts (::before/::after with content) are rendered parts too, e.g. an
    # active-tab indicator. Kept as written, state class included; no :pseudo-class or [attr].
    generated = [s for s, body in comp_rules
                 if re.search(r"::(before|after)$", s) and re.search(r"(^|;)\s*content\s*:", body)
                 and not re.search(r"(?<!:):(?!:)|\[", s)]
    anatomy += [s for s in dict.fromkeys(generated) if s not in anatomy]

    # variants: first class on an element is the root, co-classes with CSS rules are modifiers
    defined = {c for s in selectors for c in classes_in(s)}
    modifiers = {}
    for n in prev.nodes:
        cls = [c for c in n.classes if c not in scaffold]
        if len(cls) < 2 or cls[0] not in defined:
            continue
        for m in cls[1:]:
            if m in defined and m not in state_classes:
                modifiers.setdefault(cls[0], [])
                if m not in modifiers[cls[0]]:
                    modifiers[cls[0]].append(m)
    # A modifier named after a pseudo-state (Google .sheet.hover) is described by the rules it
    # drives, so it is not read as one more look of the root.
    pseudo_named = []
    for root, vals in modifiers.items():
        for m in vals:
            # bare (.hover) or compound (.is-hover, .has-focus, .is-focused): any hyphen
            # segment that names a pseudo-state makes it a forced/demo state, not a look
            segments = m.split("-")
            if m in PSEUDO_STATES or m in ("focus-visible", "focus-within") or any(
                    s.startswith(("hover", "focus", "active")) for s in segments):
                rules = "; ".join(f"{s} {{{b.strip()}}}" for s, b in comp_rules if m in classes_in(s))
                pseudo_named.append(f"Do not read .{m} on .{root} as another look of .{root}: it is named after "
                                    f"a pseudo-state and renders {rules or 'no own CSS'}.")

    # Modifiers live in variantDimensions; anatomy keeps structural parts only.
    modifier_classes = {m for vals in modifiers.values() for m in vals}

    def is_variant(sel):
        # .field.small: a root compounded with its own modifier on one element
        for compound in re.split(r"[\s>+~]+", sel):
            cs = set(classes_in(compound))
            if any(r in cs and cs & set(ms) for r, ms in modifiers.items()):
                return True
        # bare element selectors (table, th, textarea) have no classes: parts, not variants
        cs = set(classes_in(sel))
        return bool(cs) and cs <= modifier_classes

    anatomy = [s for s in anatomy if not is_variant(s)]
    # Numeric utility classes (c1..c5, h38..h76, sw1..sw5) are value scales, not variants:
    # grouped by letter prefix into "<root> <prefix>-scale". A root can own several
    # dimensions (Barbie .bar: c-scale and h-scale), so every dimension carries an explicit
    # "root"; consumers must key on (root, name), never on name.split()[0].
    variant_dims = []
    for root, vals in modifiers.items():
        plain = [v for v in vals if not NUMERIC_UTILITY.match(v)]
        if plain:
            variant_dims.append({"name": f"{root} modifier", "root": root, "values": plain,
                                 "evidence": f"Classes rendered together with .{root} in {rel_src} and styled in its marker block."})
        scales = {}
        for v in vals:
            m = NUMERIC_UTILITY.match(v)
            if m:
                scales.setdefault(m.group(1), []).append(v)
        for prefix, steps in scales.items():
            steps.sort(key=lambda v: int(NUMERIC_UTILITY.match(v).group(2)))
            variant_dims.append({"name": f"{root} {prefix}-scale", "root": root, "values": steps,
                                 "evidence": f"Numeric utility classes rendered with .{root} in {rel_src}; a value scale, not a variant set."})

    tokens = sorted({t for _, body in comp_rules for t in re.findall(r"var\((--[\w-]+)", body)})
    # tokensConsumed is a claim of the contract: a token that only dead rules used leaves it,
    # and the unknowns note names it so the removal stays traceable in the file.
    dead_tokens = sorted({t for _, _, body in dead for t in re.findall(r"var\((--[\w-]+)", body)} - set(tokens))
    assets = sorted(set(re.findall(r"(assets/[\w./-]+\.(?:svg|png|jpg|webp))", prev.html)))

    dni = list(FIXED_DO_NOT_INVENT)
    # Six kits ship no shared components.css: their component CSS lives only in each preview.
    has_components_css = os.path.isfile(os.path.join(kit_dir, "components.css"))
    if not has_components_css:
        dni[1] = "Do not add visual states or component parts not present in the preview."
    shaped = sorted(c for c in markup if STATE_SHAPED.match(c))
    # "Underived" means: no evidence selector proves it, not merely "missing from the vocabulary"
    # (a vocabulary class like .is-open with no CSS rule is still unproven).
    proven = {c for st, sels in states.items() for s in sels
              for c in classes_in(re.sub(r":not\([^()]*\)", "", s)) if class_states.get(c) == st}
    # wrapper classes are already named in unknowns as chrome, not as unproven component states
    underived = [c for c in shaped if c not in proven and c not in wrapper_states]
    # Bounded by evidence, true by construction: the list is what the preview proves, and the
    # rule says what any other state needs. No closed-world "do not add others" - a name-based
    # detector cannot see minified state classes (.err, .sel), so it cannot guard a closure.
    # The detector stays a diagnostic (unknowns), not a gate.
    needs = ("A state outside this list needs its own evidence in the preview "
             "(attribute, pseudo-class, or canonical class name) before it is used.")
    if states:
        dni.append(f"Rendered states are {', '.join(sorted(states))}. {needs}")
    elif not shaped:
        dni.append("The preview renders no interactive states. A state needs its own evidence in the preview "
                   "(attribute, pseudo-class, or canonical class name) before it is used.")

    # Qualifiers in a state family: .row-highlight next to the state .row-selected is
    # described by what it renders (the rule bodies that target it) and where it sits.
    patterns = []
    for st in shaped:
        stem = st.rsplit("-", 1)[0].removesuffix("-is") if "-" in st else ""
        if stem in ("", "is"):  # bare (.active) or is-prefixed (.is-open): no family
            continue
        prefix = stem + "-"
        for q in sorted(c for c in markup if c.startswith(prefix) and not STATE_SHAPED.match(c)):
            carriers_q = carriers.get(q, [])
            tags = sorted({n.tag for n in carriers_q})
            siblings = sum(1 for n in carriers_q for sib in (n.parent.children if n.parent else []) if sib.tag == n.tag)
            decls = "; ".join(f"{sel} {{{body.strip()}}}" for sel, body in comp_rules if q in classes_in(sel))
            patterns.append((q, f"Qualifier .{q} (family of state .{st}): carried by <{'/'.join(tags)}> "
                                f"({len(carriers_q)} of {siblings} same-tag siblings); renders {decls or 'no own CSS'}."))
    for v in variant_dims:
        root = v["root"]
        if v["name"].endswith("-scale"):
            # Deliberately not "allowed values": the steps may be ordinal (h1..h5) or data sizes (h38..h76).
            dni.append(f"The {v['name'].split()[1]} on .{root} ({', '.join('.' + x for x in v['values'])}) is a numeric utility scale "
                       f"rendered by the preview; its classes carry values, not variants. A step the preview lacks needs its utility class added to the preview first.")
        else:
            # Bounded by evidence, like the state sentence: the list is what the preview renders
            # with the root and styles; anything else needs that same evidence first.
            dni.append(f"Modifiers of .{root} are {', '.join('.' + x for x in v['values'])}. A modifier outside this list "
                       f"needs its own evidence in the preview (rendered with .{root} and styled in CSS) before it is used.")
    # Generated descriptions live in doNotInvent (derived), never appended to v1 structurePatterns.
    dni.extend(pseudo_named)
    used_scaffold = sorted((prev.markup_classes() | prev.defined_classes()) & scaffold)
    if used_scaffold:
        dni.append(f"Preview scaffold classes ({', '.join('.' + c for c in used_scaffold)}) are page chrome, not part of this component.")

    return {
        "source": rel_src,
        "selectors": selectors,
        "cssRuleCount": len(comp_rules),
        "states": states,
        "anatomy": anatomy,
        "variantDimensions": variant_dims,
        "modifiers": modifiers,
        "tokens": tokens,
        "assets": assets,
        "markupClasses": sorted(markup),
        "doNotInvent": dni,
        "hasMarkers": prev.has_markers,
        "componentsCss": has_components_css,
        "linkedCss": prev.linked,
        "underivedStateClasses": underived,
        "wrapperStates": [(c, sorted({n.tag + "." + ".".join(n.classes) for n in carriers[c]}),
                           sorted(s for s, _ in comp_rules if c in classes_in(s)))
                          for c in wrapper_states],
        "chromeScoped": chrome_scoped,
        "unrendered": list(dict.fromkeys((s, tuple(m)) for s, m, _ in dead)),
        "unrenderedTokens": dead_tokens,
        "pseudoNamedModifiers": pseudo_named,
        "familyPatterns": patterns,
    }


GEN_MARK = re.compile(r"^\[gen:([^\]\s]+)\] ")
# Generated lines written before identity markers existed, recognised by their fixed opening.
# Used only on contracts this tool produced (provenance.contractBasis), never on foreign
# files, where the same wording may be original v1 text that must survive verbatim.
LEGACY_GENERATED = [
    ("derived-from-preview", re.compile(r"^Original design evidence was not available; this contract is derived from the preview\.$")),
    ("no-markers", re.compile(r"^Preview has no @component-css markers;")),
    ("linked-css:{}", re.compile(r"^Component CSS also read from the linked stylesheet (\S+?):")),
    ("wrapper-state:{}", re.compile(r"^Wrapper class \.([\w-]+) sits on preview chrome")),
    ("dead-rules", re.compile(r"^CSS rules for classes or elements the preview does not render")),
    ("underived-states", re.compile(r"^State-shaped classes rendered without a derivable state:")),
    ("family:{}", re.compile(r"^Qualifier \.([\w-]+) \(family of state")),
    ("copy-markup", re.compile(r"^Copy component markup from ")),
    ("rendering-contract", re.compile(r"^Use colors_and_type\.css \+ components\.css as the executable rendering contract\.$")),
]


def generated_identity(line, ours):
    if not isinstance(line, str):
        return None
    m = GEN_MARK.match(line)
    if m:
        return m.group(1)
    if ours:
        for ident, pattern in LEGACY_GENERATED:
            m = pattern.match(line)
            if m:
                return ident.format(*m.groups())
    return None


def merge_generated(old_lines, generated, ours):
    """Old lines without a generator identity are kept, in order; every generated line is
    dropped and the current ones are appended once, marked [gen:<identity>]."""
    kept = [l for l in (old_lines or []) if generated_identity(l, ours) is None]
    return kept + [f"[gen:{ident}] {text}" for ident, text in dict(generated).items()]


def as_candidates(values):
    out = []
    for v in values or []:
        if isinstance(v, dict):
            out.append(v)
        else:
            out.append({"type": v, "evidence": "Carried over from the v1.0.0 spec."})
    return out


def build(old, slug, x):
    # Re-runs keep what an earlier run already set aside.
    replaced = {k: v for k, v in ((old.get("provenance") or {}).get("replaced") or {}).items() if k != "reason"}
    # A canonical key in a non-canonical shape (string lists, v1 dicts) is set aside.
    canonical_shape = {"anatomy": lambda v: isinstance(v, dict) and "selectors" in v,
                       # {name, values} without evidence is a v1 claim, not a derived dimension
                       "variantDimensions": lambda v: isinstance(v, list) and all(
                           isinstance(d, dict) and "evidence" in d for d in v)}
    for key, ok in canonical_shape.items():
        if old.get(key) and not ok(old[key]):
            replaced[key] = old[key]
    # Generated lines carry an identity marker and are REPLACED by identity on every run, so a
    # reworded note cannot stack on its older wording (string dedup cannot see that).
    # Unmarked wording is read as generated only in our own pre-marker files (a one-time
    # migration). Once a file carries markers, only markers count: an unmarked line is then
    # original text, kept. Without this, a foreign file changed again on its second run.
    ours = str((old.get("provenance") or {}).get("contractBasis", "")).startswith(f"Derived by {TOOL}")
    ours = ours and not any(isinstance(l, str) and GEN_MARK.match(l)
                            for k in ("unknowns", "usageHints", "structurePatterns") for l in old.get(k) or [])
    hints = merge_generated(old.get("usageHints"), [
        ("copy-markup", f"Copy component markup from {x['source']}; keep page/demo-only styles outside shared component CSS."),
        ("rendering-contract", "Use colors_and_type.css + components.css as the executable rendering contract."
         if x["componentsCss"] else
         f"Use colors_and_type.css for tokens. This kit has no components.css: the component CSS is the "
         f"<style> block of {x['source']}, so copy it together with the markup."),
    ], ours)
    notes = [("derived-from-preview", "Original design evidence was not available; this contract is derived from the preview.")]
    if not x["hasMarkers"]:
        notes.append(("no-markers", "Preview has no @component-css markers; the whole <style> block minus scaffold was used."))
    for sheet, n in x["linkedCss"]:
        if n:
            notes.append((f"linked-css:{sheet}",
                          f"Component CSS also read from the linked stylesheet {sheet}: {n} rule(s) whose classes all "
                          f"appear in this preview's markup; rules for classes the preview does not render were left out."))
    for cls, carriers_desc, rules in x["wrapperStates"]:
        notes.append((f"wrapper-state:{cls}",
                      f"Wrapper class .{cls} sits on preview chrome ({', '.join(carriers_desc)}) and styles the component "
                      f"from outside through {', '.join(rules) or 'no rule'}; it is not a property of the component, "
                      f"so copying the component alone does not carry it."))
    if x["unrendered"]:
        notes.append(("dead-rules",
                      "CSS rules for classes or elements the preview does not render were left out of the contract: "
                      + "; ".join(f"{s} (not in markup: {', '.join(m)})" for s, m in x["unrendered"]) + "."
                      + (f" Tokens used only by those rules were left out of tokensConsumed: {', '.join(x['unrenderedTokens'])}."
                         if x["unrenderedTokens"] else "")))
    if x["underivedStateClasses"]:
        notes.append(("underived-states", "State-shaped classes rendered without a derivable state: "
                      + ", ".join("." + c for c in x["underivedStateClasses"]) + "."))
    unknowns = merge_generated([u for u in (old.get("unknowns") or []) if isinstance(u, str)], notes, ours)

    reps = old.get("representativeVariants") or []
    if not reps:
        reps = [{"selector": f".{root}.{m}", "whySelected": "Modifier rendered in the preview.",
                 "traits": [], "childrenDigest": []}
                for root, mods in x["modifiers"].items() for m in mods]

    provenance = {
        "preview": x["source"],
        "source": x["source"],
        "css": {"file": "components.css", "marker": slug} if x["componentsCss"]
               else {"file": x["source"], "marker": slug if x["hasMarkers"] else None},
        "contractBasis": f"Derived by {TOOL} from the preview marker block and rendered markup; original design evidence was not available.",
    }
    if replaced:
        provenance["replaced"] = {**replaced, "reason": "v1.0.0 values not rendered by the preview; kept for traceability only."}

    new = {
        "schemaVersion": 2,
        "slug": slug,
        "name": old.get("name") or slug.replace("-", " ").title(),
        "category": old.get("category") or "component",
        "sourceKind": "preview-contract",
        "confidence": old.get("confidence") or "medium",
        "semanticTypeCandidates": as_candidates(old.get("semanticTypeCandidates")),
        "variantDimensions": x["variantDimensions"],
        "coverageMatrix": {"source": x["source"], "representativeSelectors": x["selectors"],
                           "cssRuleCount": x["cssRuleCount"]},
        "sizeDeltas": old.get("sizeDeltas") if isinstance(old.get("sizeDeltas"), list) else [],
        "stateCoverage": {"states": sorted(x["states"]),
                          "evidence": {k: list(dict.fromkeys(v)) for k, v in sorted(x["states"].items())}},
        "representativeVariants": reps,
        "anatomy": {"source": x["source"], "selectors": x["anatomy"]},
        "structurePatterns": merge_generated(old.get("structurePatterns"),
                                             [(f"family:{q}", p) for q, p in x["familyPatterns"]], ours),
        "usageHints": hints,
        "doNotInvent": x["doNotInvent"],
        "unknowns": unknowns,
        "tokensConsumed": x["tokens"],
        "domAnatomy": {"root": {"tag": "preview-fragment", "source": x["source"], "classes": x["markupClasses"]},
                       "componentCssMarker": {"start": MARK_START, "end": MARK_END} if x["hasMarkers"] else None},
        "provenance": provenance,
        "assetsConsumed": x["assets"],
    }
    out = {k: new[k] for k in CANONICAL_ORDER}
    # Keys outside the canonical schema are kept verbatim, fenced off from the contract,
    # so a legacy "states" or "variants" field cannot compete with stateCoverage.
    legacy = dict(old.get("legacy") or {})
    legacy.update({k: v for k, v in old.items() if k not in CANONICAL_ORDER and k != "legacy"})
    if legacy:
        legacy.pop("_note", None)
        out["legacy"] = {"_note": "v1.0.0 fields outside the canonical schema: descriptive only, not contract.", **legacy}
    return out


def acceptance(kit_dir, spec, prev):
    problems = []
    if len(spec["doNotInvent"]) < 2:
        problems.append("doNotInvent < 2")
    if not os.path.isfile(os.path.join(kit_dir, spec["coverageMatrix"]["source"])):
        problems.append("coverageMatrix.source missing")
    for state, sels in spec["stateCoverage"]["evidence"].items():
        if not sels:
            problems.append(f"state {state} without evidence")
    return problems


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("kit")
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--only", help="comma-separated slugs: write only these (dry-run still prints all)")
    args = ap.parse_args()
    root = os.path.abspath(args.root)
    kit_dir = os.path.join(root, args.kit)

    specs = sorted(p for p in glob.glob(os.path.join(kit_dir, "components", "*.json"))
                   if os.path.basename(p) != "index.json")
    previews, olds = {}, {}
    for p in specs:
        slug = os.path.splitext(os.path.basename(p))[0]
        old = json.load(io.open(p, encoding="utf-8"))
        cm = old.get("coverageMatrix")
        src = cm.get("source") if isinstance(cm, dict) and cm.get("source") else f"preview/component-{slug}.html"
        path = os.path.join(kit_dir, src)
        if not os.path.isfile(path):
            print(f"SKIP  {slug}: no preview at {src}")
            continue
        previews[slug], olds[slug] = Preview(path), old
    fmt = lambda cs: ", ".join("." + c for c in sorted(cs)) or "(none)"
    candidates = scaffold_candidates(list(previews.values()))
    declared = declared_scaffold(root, args.kit)
    print(f"{args.kit}: scaffold candidates (defined in >= {SCAFFOLD_MIN_PREVIEWS} previews) = {fmt(candidates)}")
    if declared is None:
        print(f"{args.kit}: no reviewed scaffold in tools/contract-scaffold.json; using candidates, --write refused\n")
        resolve, args.write = (lambda _b: candidates), False
    else:
        resolve, errors = scaffold_resolver(declared, kit_dir)
        if errors:
            for e in errors:
                print(f"SCAFFOLD ERROR  {args.kit}: {e}")
            print("--write refused: fix tools/contract-scaffold.json first")
            return 2
        star = resolve("")
        print(f"{args.kit}: declared scaffold = {fmt(star)}")
        for slug, prev in previews.items():
            extra = resolve(os.path.basename(prev.path)) - star
            if extra:
                print(f"{args.kit}: + {os.path.basename(prev.path)} = {fmt(extra)}")
        print()

    failed = 0
    for slug, prev in previews.items():
        scaffold = resolve(os.path.basename(prev.path))
        x = extract(kit_dir, slug, prev, scaffold)
        spec = build(olds[slug], slug, x)
        # A scaffold entry deletes contract content: show the reviewer exactly which rules.
        if x["chromeScoped"]:
            print(f"      {slug}: {len(x['chromeScoped'])} chrome-scoped rule(s) left out of the contract: "
                  + "; ".join(x["chromeScoped"]))
        for cls, where, rules in x["wrapperStates"]:
            print(f"      {slug}: wrapper-state .{cls} on {', '.join(where)} kept literally via {', '.join(rules)}")
        if x["unrendered"]:
            print(f"      {slug}: {len(x['unrendered'])} rule(s) render nothing in the preview, left out: "
                  + "; ".join(f"{s} [{', '.join(m)}]" for s, m in x["unrendered"])
                  + (f"; tokens dropped: {', '.join(x['unrenderedTokens'])}" if x["unrenderedTokens"] else ""))
        problems = acceptance(kit_dir, spec, prev)
        failed += bool(problems)
        mods = "; ".join(f".{v['root']} {v['name'].split()[-1]}: {', '.join(v['values'])}" for v in spec["variantDimensions"]) or "-"
        print(f"{'FAIL' if problems else 'ok  '}  {slug:<12} states=[{', '.join(spec['stateCoverage']['states'])}]"
              f"  modifiers=[{mods}]  selectors={len(spec['coverageMatrix']['representativeSelectors'])}"
              f"  tokens={len(spec['tokensConsumed'])}  doNotInvent={len(spec['doNotInvent'])}"
              + (f"  replaced={list(spec['provenance'].get('replaced', {}))[:-1]}" if "replaced" in spec["provenance"] else "")
              + (f"  <- {'; '.join(problems)}" if problems else ""))
        held = os.path.basename(prev.path) in getattr(resolve, "pending", set())
        if held:
            print(f"      {slug}: scaffold for {os.path.basename(prev.path)} is \"pending\" - not written")
        only = {s.strip() for s in args.only.split(",")} if args.only else None
        if args.write and not problems and not held and (only is None or slug in only):
            with io.open(os.path.join(kit_dir, "components", f"{slug}.json"), "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(spec, indent=2, ensure_ascii=False) + "\n")
    print(f"\n{len(previews)} specs | {failed} failing acceptance | {'written' if args.write else 'dry run'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
