#!/usr/bin/env python3
"""Compare two Asciidoctor HTML renderings of a specification document.

Used by scripts/gen-docs.sh, which renders the old and the new version of a
document (e.g. specification.adoc of v1.3.0 and of v1.3.1-dev) with
`asciidoctor -s` and passes both files here. Two outputs:

  --tracked-out   the new document as HTML, with every change marked up like
                  "track changes" in a word processor: <ins>/<del> for changed
                  words, div.chg-added / div.chg-removed for whole sections.
                  Included in an Antora page through a passthrough block.
  --summary-out   an AsciiDoc fragment listing every changed section, with a
                  link into the tracked page, each changed table row as
                  "column: old → new", and each changed paragraph as a short
                  word-level excerpt.

How it works: both documents are split into their sections (Asciidoctor's
div.sectN elements). Sections are matched by id, then by title, then by
position between matched neighbours (so a retitled section with an
auto-generated id still counts as modified rather than removed and added).
Only the "own" content of a section (its blocks, not its subsections) is
compared, and a changed section is diffed on its own with
lxml.html.diff.htmldiff, which keeps the diff local and fast.

Section numbers (e.g. "6.18.") in headings and in internal links (e.g. "see
Section 3.2.2") are ignored when deciding whether a section changed, so adding one section does
not make every later section appear changed.

Requires lxml (Debian/Ubuntu: python3-lxml).
"""

import argparse
import difflib
import html
import re
import sys

try:
    import lxml.html
    from lxml.html.diff import htmldiff
except ImportError as exc:  # pragma: no cover
    sys.exit(f"spec-diff.py: lxml is required (apt install python3-lxml or pip install lxml): {exc}")

SECT_CLASS = re.compile(r"\bsect([0-5])\b")
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# A section number at the start of a heading or of an internal link's text,
# e.g. "6.18. " or "A. " (appendix).
NUMBERING = re.compile(r'(<h[1-6][^>]*>|<a href="#[^"]*">)\s*(?:[A-Z]\.|\d+\.)(?:\d+\.)*\s+')
# Section numbers inside internal links ("Section 3.2.2", "Chapter 5.").
XREF_TEXT = re.compile(r'(<a href="#[^"]*">)([^<]*)</a>')
XREF_NUM = re.compile(r"\b(?:[A-Z]|\d+)(?:\.\d+)*\.?(?=\W|$)")
WS = re.compile(r"\s+")
CONTEXT_WORDS = 6
MAX_RUN_WORDS = 40
SHORT_CELL = 60


# ----------------------------------------------------------------- sections

class Section:
    def __init__(self, el, level, parent):
        self.el = el
        self.level = level
        self.parent = parent
        self.heading = None
        self.container = el
        self.blocks = []
        self.children = []
        self.match = None
        if el is None:
            return
        for child in el:
            if child.tag in HEADING_TAGS and self.heading is None:
                self.heading = child
            elif child.tag == "div" and "sectionbody" in (child.get("class") or "").split():
                self.container = child
        self.id = self.heading.get("id") if self.heading is not None else el.get("id")

    @property
    def title(self):
        if self.heading is None:
            return ""
        text = norm_text(self.heading.text_content())
        return re.sub(r"^(?:[A-Z]\.|\d+\.)(?:\d+\.)*\s+", "", text)

    def own_html(self):
        return "".join(to_html(b) for b in self.blocks)

    def own_key(self):
        return norm_html(self.own_html())

    def ancestors(self):
        s = self.parent
        while s is not None:
            yield s
            s = s.parent


def sect_level(el):
    if el.tag != "div":
        return None
    m = SECT_CLASS.search(el.get("class") or "")
    return int(m.group(1)) if m else None


def collect(root):
    """Return (root section, all sections in document order)."""
    top = Section(None, -1, None)
    top.id = None
    top.container = root
    ordered = []

    def walk(sec):
        for child in sec.container:
            if not isinstance(child.tag, str):
                continue
            level = sect_level(child)
            if level is None:
                if child is not sec.heading:
                    sec.blocks.append(child)
                continue
            sub = Section(child, level, sec)
            sec.children.append(sub)
            ordered.append(sub)
            walk(sub)

    walk(top)
    return top, ordered


# ----------------------------------------------------------------- helpers

def to_html(el):
    return lxml.html.tostring(el, encoding="unicode")


def inner_html(el):
    out = html.escape(el.text or "", quote=False)
    for child in el:
        out += to_html(child)
    return out


def norm_html(s):
    s = NUMBERING.sub(r"\1", s)
    s = XREF_TEXT.sub(lambda m: m.group(1) + XREF_NUM.sub("#", m.group(2)) + "</a>", s)
    return WS.sub(" ", s).strip()


def norm_text(s):
    return WS.sub(" ", s or "").strip()


def esc(s):
    """Escape text for an AsciiDoc inline passthrough (+++...+++) holding HTML."""
    return html.escape(s, quote=False).replace("+++", "&#43;++")


def set_inner_html(el, markup):
    for child in list(el):
        el.remove(child)
    el.text = None
    frag = lxml.html.fragment_fromstring(markup or "", create_parent="div")
    el.text = frag.text
    for child in list(frag):
        el.append(child)


def wrap_inner(el, tag):
    """Wrap the whole content of el in <tag> (e.g. a heading in <ins>)."""
    w = lxml.html.Element(tag)
    w.text, el.text = el.text, None
    for child in list(el):
        w.append(child)
    el.append(w)


def add_class(el, cls):
    classes = (el.get("class") or "").split()
    if cls not in classes:
        el.set("class", " ".join(classes + [cls]))


# ----------------------------------------------------------------- block diff
#
# The tracked view keeps the document's block structure (tables, rows, cells,
# lists, listings) intact: children of a block are aligned with difflib, and
# only text-level elements (no block children) get a word-level diff with
# htmldiff. Running htmldiff on whole blocks instead splits table cells and
# collapses the whitespace of code listings.

BLOCK_TAGS = {"div", "p", "table", "thead", "tbody", "tfoot", "tr", "td", "th", "ul", "ol",
              "li", "dl", "dt", "dd", "colgroup", "col", "pre", "blockquote", "figure",
              "caption", "hr", "h1", "h2", "h3", "h4", "h5", "h6"}
ROW_LIKE = {"li", "dt", "dd"}
TOKENS = re.compile(r"\s+|[^\s]+")


def key_of(el):
    return norm_html(to_html(el).rstrip())


def is_text_level(el):
    return not any(isinstance(c.tag, str) and c.tag in BLOCK_TAGS for c in el)


def similarity(a, b):
    return difflib.SequenceMatcher(None, norm_text(a.text_content()), norm_text(b.text_content()),
                                   autojunk=False).ratio()


def pair_up(olds, news):
    """Monotonic pairing of the elements of a 'replace' run: same tag, similar text."""
    pairs, j = [], 0
    for i, o in enumerate(olds):
        for k in range(j, len(news)):
            n = news[k]
            if n.tag == o.tag and (len(olds) == len(news) or similarity(o, n) >= 0.5):
                pairs.append((i, k))
                j = k + 1
                break
    return pairs


def removed_copy(o, new_ids):
    copy = lxml.html.fragment_fromstring(to_html(o).rstrip())
    copy.tail = "\n"
    for el in copy.iter():
        if el.get("id") in new_ids:
            del el.attrib["id"]
    mark(copy, "removed")
    return copy


def mark(el, how):
    """Mark a whole element as added or removed."""
    add_class(el, f"chg-{how}")
    if el.tag in ("p", "th", "td") or el.tag in HEADING_TAGS or (el.tag in ROW_LIKE and is_text_level(el)):
        wrap_inner(el, "ins" if how == "added" else "del")


def diff_list(olds, news, new_ids):
    """Diff two lists of sibling elements; return the merged list (news edited in place)."""
    sm = difflib.SequenceMatcher(None, [key_of(e) for e in olds], [key_of(e) for e in news],
                                 autojunk=False)
    out = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            out.extend(news[j1:j2])
            continue
        os_, ns = olds[i1:i2], news[j1:j2]
        pairs = dict(pair_up(os_, ns))
        paired_new = {k: i for i, k in pairs.items()}
        oi = 0
        for k, n in enumerate(ns):
            if k in paired_new:
                # Removed elements before this pair keep their place.
                while oi < paired_new[k]:
                    if oi not in pairs:
                        out.append(removed_copy(os_[oi], new_ids))
                    oi += 1
                diff_el(os_[paired_new[k]], n, new_ids)
                oi = paired_new[k] + 1
            else:
                mark(n, "added")
            out.append(n)
        while oi < len(os_):
            if oi not in pairs:
                out.append(removed_copy(os_[oi], new_ids))
            oi += 1
    return out


def diff_el(o, n, new_ids):
    """Mark up the differences between the old element o and the new element n, in n."""
    if key_of(o) == key_of(n):
        return
    if n.tag == "pre":
        diff_pre(o, n)
    elif is_text_level(n) and is_text_level(o):
        diff_inline(o, n)
    else:
        olds = [c for c in o if isinstance(c.tag, str)]
        news = [c for c in n if isinstance(c.tag, str)]
        merged = diff_list(olds, news, new_ids)
        for c in news:
            n.remove(c)
        for c in merged:
            n.append(c)


def diff_inline(o, n):
    set_inner_html(n, htmldiff(inner_html(o), inner_html(n)))


def diff_pre(o, n):
    """Diff a code listing as plain text, keeping its whitespace (highlighting is dropped)."""
    a, b = TOKENS.findall(o.text_content()), TOKENS.findall(n.text_content())
    target = n.find("code") if n.find("code") is not None else n
    for c in list(target):
        target.remove(c)
    target.text = None
    last = None

    def add_text(t):
        nonlocal last
        if last is None:
            target.text = (target.text or "") + t
        else:
            last.tail = (last.tail or "") + t

    def add_el(tag, t):
        nonlocal last
        el = lxml.html.Element(tag)
        el.text = t
        target.append(el)
        last = el

    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            add_text("".join(b[j1:j2]))
            continue
        if i2 > i1:
            add_el("del", "".join(a[i1:i2]))
        if j2 > j1:
            add_el("ins", "".join(b[j1:j2]))


# ----------------------------------------------------------------- matching

def match_sections(old, new):
    old_by_id = {s.id: s for s in old if s.id}
    for s in new:
        o = old_by_id.get(s.id) if s.id else None
        if o is not None and o.match is None:
            s.match, o.match = o, s

    # By title, when the title is unique among the unmatched on both sides.
    def unique_titles(secs):
        counts = {}
        for s in secs:
            counts.setdefault((s.level, s.title), []).append(s)
        return {k: v[0] for k, v in counts.items() if len(v) == 1}

    old_t = unique_titles([s for s in old if s.match is None])
    new_t = unique_titles([s for s in new if s.match is None])
    for key, s in new_t.items():
        o = old_t.get(key)
        if o is not None:
            s.match, o.match = o, s

    # By position: an unmatched new section takes the first unmatched old
    # section of the same level between the same matched neighbours.
    old_index = {id(s): i for i, s in enumerate(old)}
    for j, s in enumerate(new):
        if s.match is not None:
            continue
        lo = -1
        for p in reversed(new[:j]):
            if p.match is not None:
                lo = old_index[id(p.match)]
                break
        hi = len(old)
        for n in new[j + 1:]:
            if n.match is not None:
                hi = old_index[id(n.match)]
                break
        for o in old[lo + 1:hi]:
            if o.match is None and o.level == s.level:
                s.match, o.match = o, s
                break


# ----------------------------------------------------------------- tracked HTML

def build_tracked(old_top, old_secs, new_top, new_secs):
    new_ids = {s.id for s in new_secs if s.id}
    for s in new_secs:
        o = s.match
        if o is None:
            if not any(a.match is None and a.el is not None for a in s.ancestors()):
                add_class(s.el, "chg-added")
                if s.heading is not None:
                    wrap_inner(s.heading, "ins")
            continue
        if s.heading is not None and o.heading is not None and s.title != o.title:
            diff_inline(o.heading, s.heading)
        if o.own_key() != s.own_key():
            replace_blocks(s, diff_list(o.blocks, s.blocks, new_ids))

    # The root's own content (before the first section).
    if old_top.own_key() != new_top.own_key():
        replace_blocks(new_top, diff_list(old_top.blocks, new_top.blocks, new_ids))

    # Removed sections: a copy of the old section, after its matched
    # predecessor (or at the start of its matched parent's subsections).
    placed = {}
    for o in old_secs:
        if o.match is not None:
            continue
        if any(a.match is None and a.el is not None for a in o.ancestors()):
            continue
        copy = lxml.html.fragment_fromstring(to_html(o.el))
        add_class(copy, "chg-removed")
        for el in copy.iter():
            if el.get("id") in new_ids:
                del el.attrib["id"]
        heading = next((c for c in copy if c.tag in HEADING_TAGS), None)
        if heading is not None:
            wrap_inner(heading, "del")
        siblings = o.parent.children if o.parent is not None else []
        prev = None
        for sib in siblings:
            if sib is o:
                break
            prev = sib
        if prev is not None and id(prev) in placed:
            placed[id(prev)].addnext(copy)
        elif prev is not None and prev.match is not None:
            prev.match.el.addnext(copy)
        else:
            parent_new = o.parent.match if o.parent is not None and o.parent.el is not None else new_top
            if parent_new is None:
                parent_new = new_top
            container = parent_new.container
            first_sub = next((c for c in container if isinstance(c.tag, str) and sect_level(c) is not None), None)
            if first_sub is not None:
                first_sub.addprevious(copy)
            else:
                container.append(copy)
        placed[id(o)] = copy


def replace_blocks(sec, new_blocks):
    container = sec.container
    if sec.blocks:
        anchor_index = list(container).index(sec.blocks[0])
    elif sec.heading is not None and sec.heading.getparent() is container:
        anchor_index = list(container).index(sec.heading) + 1
    else:
        anchor_index = 0
    for b in sec.blocks:
        container.remove(b)
    for i, b in enumerate(new_blocks):
        container.insert(anchor_index + i, b)
    sec.blocks = new_blocks


# ----------------------------------------------------------------- summary

def word_diff(old, new, context=CONTEXT_WORDS):
    """HTML excerpt of a word-level diff, with context around each change."""
    a, b = old.split(), new.split()
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ops = sm.get_opcodes()
    parts = []
    for k, (tag, i1, i2, j1, j2) in enumerate(ops):
        if tag == "equal":
            words = a[i1:i2]
            first, last = k == 0, k == len(ops) - 1
            if len(words) <= 2 * context or (first and len(words) <= context) or (last and len(words) <= context):
                parts.append(esc(" ".join(words)))
            else:
                head = [] if first else words[:context]
                tail = [] if last else words[-context:]
                parts.append(esc(" ".join(head)) + " … " + esc(" ".join(tail)))
            continue
        if i2 > i1:
            parts.append(f'<span class="chg-del">{esc(clip(a[i1:i2]))}</span>')
        if j2 > j1:
            parts.append(f'<span class="chg-ins">{esc(clip(b[j1:j2]))}</span>')
    return " ".join(p.strip() for p in parts if p.strip())


def clip(words):
    if len(words) <= MAX_RUN_WORDS:
        return " ".join(words)
    half = MAX_RUN_WORDS // 2
    return " ".join(words[:half]) + " … " + " ".join(words[-half:])


def excerpt(text, limit=MAX_RUN_WORDS):
    words = text.split()
    return esc(" ".join(words[:limit]) + (" …" if len(words) > limit else ""))


def table_of(block):
    if block.tag == "table":
        return block
    tables = block.xpath(".//table")
    return tables[0] if len(tables) == 1 and block.tag == "div" and "table" in (block.get("class") or "") else None


def table_rows(table):
    header = [norm_text(th.text_content()) for th in table.xpath("./thead/tr[1]/th")]
    rows = []
    for tr in table.xpath("./tbody/tr | ./tr"):
        cells = [norm_text(c.text_content()) for c in tr.xpath("./td|./th")]
        if cells:
            rows.append(cells)
    if not header and rows and table.xpath("./tbody/tr[1]/th"):
        header, rows = rows[0], rows[1:]
    return header, rows


def keyed(rows):
    out, seen = {}, {}
    for r in rows:
        k = r[0]
        n = seen.get(k, 0)
        seen[k] = n + 1
        out[(k, n)] = r
    return out


def table_changes(old_t, new_t, label):
    oh, orows = table_rows(old_t)
    nh, nrows = table_rows(new_t)
    header = nh or oh
    items = []
    if oh != nh and oh and nh:
        items.append(f"{label}header: {word_diff(' | '.join(oh), ' | '.join(nh))}")
    old_k, new_k = keyed(orows), keyed(nrows)
    for k, r in new_k.items():
        o = old_k.get(k)
        if o is None:
            items.append(f'{label}added row <span class="chg-ins">{esc(" | ".join(r))}</span>')
            continue
        changes = []
        for c in range(max(len(o), len(r))):
            ov = o[c] if c < len(o) else ""
            nv = r[c] if c < len(r) else ""
            if ov == nv:
                continue
            col = header[c] if c < len(header) and header[c] else f"column {c + 1}"
            if len(ov) <= SHORT_CELL and len(nv) <= SHORT_CELL:
                changes.append(f'{esc(col)}: <span class="chg-del">{esc(ov) or "(empty)"}</span> → '
                               f'<span class="chg-ins">{esc(nv) or "(empty)"}</span>')
            else:
                changes.append(f"{esc(col)}: {word_diff(ov, nv)}")
        if changes:
            items.append(f"{label}<strong>{esc(k[0])}</strong>: " + "; ".join(changes))
    for k, r in old_k.items():
        if k not in new_k:
            items.append(f'{label}removed row <span class="chg-del">{esc(" | ".join(r))}</span>')
    return items


def table_label(blocks, i):
    """A name for the table at blocks[i]: its caption, or a preceding 'Xxx:' line."""
    t = blocks[i]
    cap = t.xpath(".//caption")
    if cap:
        return norm_text(cap[0].text_content())
    if i > 0:
        prev = norm_text(blocks[i - 1].text_content())
        if prev.endswith(":") and len(prev) < 40:
            return prev[:-1]
    return ""


def block_kind(b):
    if table_of(b) is not None:
        return "table"
    cls = (b.get("class") or "").split()
    for kind in ("paragraph", "ulist", "olist", "dlist", "listingblock", "literalblock",
                 "imageblock", "admonitionblock", "exampleblock", "sidebarblock", "quoteblock"):
        if kind in cls:
            return {"ulist": "list", "olist": "list", "dlist": "list",
                    "listingblock": "listing", "literalblock": "listing",
                    "imageblock": "image", "admonitionblock": "note"}.get(kind, kind.replace("block", ""))
    return "block"


def describe_block(b):
    if block_kind(b) == "image":
        img = b.xpath(".//img")
        return "image " + esc(img[0].get("src", "")) if img else "image"
    return excerpt(norm_text(b.text_content()))


def section_changes(o_blocks, n_blocks):
    """Summary items for a section whose own content changed."""
    keys_o = [norm_html(to_html(b)) for b in o_blocks]
    keys_n = [norm_html(to_html(b)) for b in n_blocks]
    items = []
    sm = difflib.SequenceMatcher(None, keys_o, keys_n, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        pairs = list(zip(range(i1, i2), range(j1, j2))) if tag == "replace" else []
        for oi, ni in pairs:
            ob, nb = o_blocks[oi], n_blocks[ni]
            ot, nt = table_of(ob), table_of(nb)
            if ot is not None and nt is not None:
                label = table_label(n_blocks, ni)
                found = table_changes(ot, nt, f"{esc(label)} table, " if label else "table, ")
                items.extend(found or [f"{esc(label) or 'table'}: formatting changed"])
                continue
            otext, ntext = norm_text(ob.text_content()), norm_text(nb.text_content())
            if otext == ntext:
                items.append(f"{block_kind(nb)}: markup changed (same text)")
            else:
                items.append(f"{block_kind(nb)}: {word_diff(otext, ntext)}")
        n_pairs = len(pairs)
        for oi in range(i1 + n_pairs, i2):
            items.append(f'removed {block_kind(o_blocks[oi])}: <span class="chg-del">{describe_block(o_blocks[oi])}</span>')
        for ni in range(j1 + n_pairs, j2):
            items.append(f'added {block_kind(n_blocks[ni])}: <span class="chg-ins">{describe_block(n_blocks[ni])}</span>')
    return items


def build_summary(title, xref, parts, default_part, old_top, old_secs, new_top, new_secs):
    """Return the AsciiDoc summary of one document."""
    entries = []  # (part, adoc lines)

    def part_of(sec, secs_ids):
        for s in [sec] + list(sec.ancestors()):
            if s.id in secs_ids:
                return secs_ids[s.id]
        return default_part

    part_ids = dict(parts)

    def link(id_, text):
        target = f"{xref}#{id_}" if id_ else xref
        return f"xref:{target}[+++{esc(text) or '(untitled section)'}+++]"

    if old_top.own_key() != new_top.own_key():
        items = section_changes(old_top.blocks, new_top.blocks)
        entries.append((default_part, f"* {link(None, 'Document start')} (modified)", items))

    for s in new_secs:
        o = s.match
        if o is None:
            if any(a.match is None and a.el is not None for a in s.ancestors()):
                continue
            n_sub = sum(1 for x in new_secs if s in list(x.ancestors()))
            extra = f", with {n_sub} subsection{'s' if n_sub != 1 else ''}" if n_sub else ""
            entries.append((part_of(s, part_ids), f"* {link(s.id, s.title)} (added section{extra})", []))
            continue
        items = []
        if s.title != o.title:
            items.append(f"title: {word_diff(o.title, s.title)}")
        if o.own_key() != s.own_key():
            items.extend(section_changes(o.blocks, s.blocks))
        if items:
            entries.append((part_of(s, part_ids), f"* {link(s.id, s.title)}", items))

    for o in old_secs:
        if o.match is not None or any(a.match is None and a.el is not None for a in o.ancestors()):
            continue
        part = default_part
        for a in [o] + list(o.ancestors()):
            if a.id in part_ids:
                part = part_ids[a.id]
                break
            if a.match is not None and a.match.id in part_ids:
                part = part_ids[a.match.id]
                break
        entries.append((part, f"* {link(o.id, o.title)} (removed section)", []))

    out = [f"== {title}", "",
           f"xref:{xref}[Show all changes in context]", ""]
    part_names = [p for _, p in parts]
    if default_part not in part_names:
        part_names.insert(0, default_part)
    for part in part_names:
        if len(part_names) > 1:
            out += [f"=== {part}", ""]
        mine = [e for e in entries if e[0] == part]
        if not mine:
            out += ["No changes.", ""]
            continue
        n = len(mine)
        out += [f"{n} section{'s' if n != 1 else ''} changed.", ""]
        for _, line, items in mine:
            out.append(line)
            out += [f"** +++{item}+++" for item in items]
        out.append("")
    return "\n".join(out)


# ----------------------------------------------------------------- main

def load(path):
    if path is None:
        return lxml.html.fragment_fromstring("", create_parent="div")
    with open(path, encoding="utf-8") as f:
        return lxml.html.fragment_fromstring(f.read(), create_parent="div")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--old", help="old rendering (asciidoctor -s); omit if the document is new")
    ap.add_argument("--new", required=True, help="new rendering (asciidoctor -s)")
    ap.add_argument("--tracked-out", required=True, help="write the track-changes HTML here")
    ap.add_argument("--summary-out", required=True, help="write the AsciiDoc summary here")
    ap.add_argument("--title", required=True, help="document name, the summary's heading")
    ap.add_argument("--xref", required=True, help="Antora resource id of the tracked page, e.g. changes/x.adoc")
    ap.add_argument("--part", action="append", default=[], metavar="ID=NAME",
                    help="report the section with this id (and its subsections) under its own heading")
    ap.add_argument("--default-part", default="Main text", help="heading for everything else (with --part)")
    args = ap.parse_args()

    parts = []
    for p in args.part:
        id_, _, name = p.partition("=")
        if not name:
            ap.error(f"--part needs ID=NAME: {p}")
        parts.append((id_, name))

    old_root, new_root = load(args.old), load(args.new)
    old_top, old_secs = collect(old_root)
    new_top, new_secs = collect(new_root)
    match_sections(old_secs, new_secs)

    # Summary first: the tracked build changes the new tree in place.
    summary = build_summary(args.title, args.xref, parts, args.default_part,
                            old_top, old_secs, new_top, new_secs)
    build_tracked(old_top, old_secs, new_top, new_secs)

    new_root.set("class", "tracked-changes")
    with open(args.tracked_out, "w", encoding="utf-8") as f:
        f.write(to_html(new_root))
        f.write("\n")
    with open(args.summary_out, "w", encoding="utf-8") as f:
        f.write(summary)
        f.write("\n")


if __name__ == "__main__":
    main()
