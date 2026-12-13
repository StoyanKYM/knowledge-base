"""Scan content/ and write content/index.json (navigation tree) and content/search.json (search data).
Also checks every link and image in the notes (link checker).

Run:  python scripts/build_index.py
No third-party packages needed. The GitHub Action runs this on every push:
if a link or image is broken, the script exits with an error and the site is NOT deployed.
"""
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
CONTENT = ROOT / "content"
WORDS_PER_MINUTE = 200
SKIP_DIRS = ("images", "media", "assets")

HEADING_RE = re.compile(r"^(#{2,4})\s+(.+?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
LINK_RE = re.compile(r"(!?)\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^)]*[\"'])?\s*\)")
SECTION_NUM_RE = re.compile(r"^\d+(?:\.\d+)*\.?$")


# ------------------------------------------------------------------ parsing

def parse_front_matter(text):
    """Split a Markdown file into (meta dict, body). Supports simple `key: value` lines.
    Values stay text; only true/false become booleans and `order` becomes a number."""
    meta = {}
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            for line in text[3:end].strip().splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if value.lower() in ("true", "false"):
                    meta[key] = value.lower() == "true"
                elif key == "order":
                    try:
                        meta[key] = float(value) if "." in value else int(value)
                    except ValueError:
                        pass  # invalid order -> ignored, normal sorting applies
                else:
                    meta[key] = value
            text = text[end + 4:]
    return meta, text.lstrip("\r\n")


def plain_text(md):
    """Rough Markdown -> plain text, used for word counts and search."""
    md = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", md)          # images
    md = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", md)        # links -> text
    md = re.sub(r"^```.*$", " ", md, flags=re.M)            # code fences
    md = re.sub(r"^\s*\|?\s*:?-{3,}.*$", " ", md, flags=re.M)  # table separators
    md = re.sub(r"[#*_>`|~]", " ", md)
    md = re.sub(r"^\s*[-+]\s+", " ", md, flags=re.M)        # list bullets
    return re.sub(r"\s+", " ", md).strip()


def heading_text(raw):
    """Heading Markdown -> the text the browser shows (links, code and emphasis markers removed)."""
    raw = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw)
    return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", raw)).strip()


def slugify(text):
    """Same rules as slugify() in js/markdown.js."""
    text = re.sub(r"[^\w\s-]|_", "", text.lower()).strip()
    return re.sub(r"\s+", "-", text)


def norm(text):
    """Same rules as norm() in findHeading() (js/app.js): slug with single hyphens."""
    return re.sub(r"-+", "-", slugify(text)).strip("-")


def section_number(text):
    """'12.7 📲 Технологии' -> '12.7'; None if the heading has no number."""
    first = text.split()[0] if text.split() else ""
    return first.rstrip(".") if SECTION_NUM_RE.match(first) else None


def split_sections(body):
    """Split a note into sections by ##/###/#### headings (code blocks are skipped).
    Returns [(heading text or "", markdown of the section)]."""
    sections = [["", []]]
    in_code = False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_code = not in_code
        m = None if in_code else HEADING_RE.match(line)
        if m:
            sections.append([heading_text(m.group(2)), []])
        else:
            sections[-1][1].append(line)
    return [(h, "\n".join(lines)) for h, lines in sections]


def strip_code(body):
    """Blank out fenced and inline code, so links inside code samples are not checked.
    Lines are kept (as empty lines), so line numbers in error messages stay correct."""
    out, in_code = [], False
    for line in body.splitlines():
        if FENCE_RE.match(line):
            in_code = not in_code
            out.append("")
        else:
            out.append("" if in_code else re.sub(r"`[^`]*`", "", line))
    return "\n".join(out)


def natural_key(name):
    """'9-a.md' before '10-b.md' (numbers compared as numbers, not as text)."""
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", name.lower())]


def sort_key(node):
    return (node.get("order", 9999), natural_key(node["_name"]))


def title_from_name(name):
    name = re.sub(r"^\d+[-_.]\s*", "", name)
    return name.replace("-", " ").replace("_", " ").strip().title()


# ------------------------------------------------------------ link checker

class Checker:
    """Collects every link/image in the notes and verifies it after all notes are read."""

    def __init__(self):
        self.links = []    # (source file, line no., target, is_image)
        self.anchors = {}  # file -> set of valid #anchors
        self.problems = []

    def add_note(self, path, body, line_offset=0):
        valid = set()
        used = set()
        for h, _ in split_sections(body)[1:]:
            num = section_number(h)
            if num:
                valid.add(num)
            base = "h-" + (slugify(h) or "section")  # heading id, same as js/markdown.js
            hid, i = base, 2
            while hid in used:
                hid, i = f"{base}-{i}", i + 1
            used.add(hid)
            valid.update({hid, norm(h)})
        self.anchors[path.resolve()] = valid

        for no, line in enumerate(strip_code(body).splitlines(), 1):
            for m in LINK_RE.finditer(line):
                self.links.append((path, no + line_offset, m.group(2), m.group(1) == "!"))

    def anchor_ok(self, file, anchor):
        valid = self.anchors.get(file.resolve(), set())
        a = anchor.strip()
        return a.rstrip(".") in valid or a in valid or norm(a) in valid

    def check(self):
        for src, no, target, is_image in self.links:
            where = f"{src.relative_to(ROOT).as_posix()}:{no}"
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("#/"):
                continue  # external link (https:, mailto: ...) or an in-app route
            path_part, _, anchor = target.partition("#")
            anchor = unquote(anchor)
            if not path_part:  # "#12.3" -> section of the same note
                if anchor and not self.anchor_ok(src, anchor):
                    self.problems.append(f"{where}  section '#{anchor}' not found in this note")
                continue
            dest = (src.parent / unquote(path_part)).resolve()
            kind = "image/video" if is_image else "link"
            if CONTENT.resolve() not in dest.parents:
                self.problems.append(f"{where}  {kind} '{target}' points outside content/ (it won't be on the site)")
            elif not exists_exact(dest):
                self.problems.append(f"{where}  {kind} '{target}' -> file not found (check the name and letter case)")
            elif dest.suffix == ".md" and anchor and not self.anchor_ok(dest, anchor):
                self.problems.append(f"{where}  section '#{anchor}' not found in {dest.name}")
        return self.problems


def exists_exact(path):
    """Like path.exists(), but also checks the letter case of every part.
    Windows ignores case, GitHub Pages does not: 'Image.PNG' != 'image.png' online."""
    if not path.exists():
        return False
    current = ROOT.resolve()
    try:
        parts = path.relative_to(current).parts
    except ValueError:
        return True
    for part in parts:
        if part not in os.listdir(current):
            return False
        current = current / part
    return True


# ------------------------------------------------------------------- build

def read_note(path, checker):
    full = path.read_text(encoding="utf-8")
    meta, body = parse_front_matter(full)
    checker.add_note(path, body, full[: len(full) - len(body)].count("\n"))  # offset -> real line numbers
    sections = []
    for h, md in split_sections(body):
        text = plain_text(md)
        if h or text:
            sections.append({"h": h, "a": (section_number(h) or norm(h)) if h else "", "t": text})
    words = sum(len(s["h"].split()) + len(s["t"].split()) for s in sections)
    note = {
        "type": "note",
        "id": path.relative_to(CONTENT).with_suffix("").as_posix(),
        "title": str(meta.get("title") or title_from_name(path.stem)),
        "description": str(meta.get("description", "")),
        "updated": str(meta.get("updated", "")),
        "words": words,
        "minutes": max(1, round(words / WORDS_PER_MINUTE)),
        "_name": path.name,
    }
    for key in ("order", "placeholder"):
        if key in meta:
            note[key] = meta[key]
    return note, sections


def is_note(child, checker):
    if child.suffix.lower() != ".md" or child.name.lower() == "_index.md":
        return False
    if child.suffix != ".md":
        checker.problems.append(f"{child.relative_to(ROOT).as_posix()}  rename to lowercase '.md' (GitHub Pages is case-sensitive)")
        return False
    return True


def read_folder(path, search, crumbs, checker):
    index = path / "_index.md"
    meta = parse_front_matter(index.read_text(encoding="utf-8"))[0] if index.exists() else {}
    folder = {
        "type": "folder",
        "id": path.relative_to(CONTENT).as_posix(),
        "title": str(meta.get("title") or title_from_name(path.name)),
        "_name": path.name,
    }
    for key in ("short", "description", "summary", "icon", "order", "homeExpand"):
        if key in meta:
            folder[key] = meta[key] if key in ("order", "homeExpand") else str(meta[key])

    children = []
    for child in path.iterdir():
        if child.is_dir() and child.name not in SKIP_DIRS and not child.name.startswith("."):
            sub = read_folder(child, search, crumbs + [folder["title"]], checker)
            if sub["children"]:
                children.append(sub)
        elif child.is_file() and is_note(child, checker):
            note, sections = read_note(child, checker)
            children.append(note)
            search.append({
                "id": note["id"],
                "title": note["title"],
                "path": " / ".join(crumbs + [folder["title"]]),
                "sections": sections,
            })
    folder["children"] = sorted(children, key=sort_key)
    return folder


def strip_private(node):
    node.pop("_name", None)
    for child in node.get("children", []):
        strip_private(child)
    return node


def write_json(path, data, **kw):
    """Write to a temp file and swap it in, so the local server never serves a half-written file."""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, **kw), encoding="utf-8")
    os.replace(tmp, path)


def main():
    """Builds the index files. Returns the list of problems found by the link checker."""
    checker = Checker()
    search, tree, pages = [], [], {}
    for child in CONTENT.iterdir():
        if child.is_dir() and not child.name.startswith(".") and child.name not in SKIP_DIRS:
            folder = read_folder(child, search, [], checker)
            if folder["children"]:
                tree.append(folder)
        elif child.is_file() and is_note(child, checker):
            # Top-level Markdown files (e.g. about.md) are standalone pages, not part of the tree.
            note, sections = read_note(child, checker)
            pages[note["id"]] = strip_private(note)
            search.append({"id": note["id"], "title": note["title"], "path": "Pages", "sections": sections})

    tree = [strip_private(f) for f in sorted(tree, key=sort_key)]
    index = {
        "generated": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "tree": tree,
        "pages": pages,
    }
    write_json(CONTENT / "index.json", index, indent=1)
    write_json(CONTENT / "search.json", search)
    print(f"Indexed {len(search)} notes -> content/index.json, content/search.json")

    problems = checker.check()
    if problems:
        print(f"\n⚠️  {len(problems)} broken link(s) / image(s):", file=sys.stderr)
        for p in problems:
            print("   " + p, file=sys.stderr)
    else:
        print(f"Links OK ({len(checker.links)} links and images checked)")
    return problems


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):  # emoji/Cyrillic in the Windows console
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    sys.exit(1 if main() else 0)
