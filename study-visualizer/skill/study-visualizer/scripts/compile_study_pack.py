#!/usr/bin/env python3
"""
compile_study_pack.py — Zero-dependency validator and deterministic dual-deliverable
compiler for `study-visualizer` (<slug>.study.json -> <slug>-workbench.html + <slug>-guide.md).

Validation, vocabulary and step semantics live in study_schema.py. This file only renders, so the
page and the manual always say the same thing. Python 3.10+, standard library only.
"""

from __future__ import annotations

import argparse
import base64
import html
import json
import re
import sys
from pathlib import Path
from typing import Any


sys.dont_write_bytecode = True  # keep the skill folder clean

from study_schema import (  # noqa: E402
    BASIS, BOUNDARIES, CLI_KINDS, CONNECTIONS, FACT_KINDS, PROTECTION_BADGES, REVIEW_QUESTIONS, REVIEW_RESULTS,
    SCENARIO_KINDS, SCENARIO_RESULTS, SHAPES, TRUST_BADGES, Report, beats, lint, normalize, norm_id, validate,
)

# --------------------------------------------------------------------------- themes

THEME_TOKENS = (
    "bg", "surface", "surface-2", "stage", "grid", "border", "line", "text", "muted",
    "accent", "accent-soft", "on-accent", "ok", "ok-soft", "warn", "warn-soft",
    "danger", "danger-soft", "crypto", "crypto-soft",
)
TYPE_FONTS = ("display", "body", "ui", "mono")
TYPE_TOKENS = (
    "title", "h2", "h3", "h4", "lead", "body", "small", "nav", "diagram-title", "diagram", "diagram-small", "badge",
    "table", "code", "payload", "inline-code", "title-weight", "heading-weight", "label-weight", "strong-weight",
    "body-leading", "heading-leading", "code-leading", "title-tracking", "heading-tracking", "measure",
)
# Reading text (text, muted) must reach WCAG AAA. Accents, badges and labels must reach AA.
MINIMUM_CONTRAST = {"text": 7.0, "muted": 7.0}
CONTRAST_PAIRS = (
    ("text", "bg"), ("text", "surface"), ("text", "surface-2"), ("text", "stage"), ("text", "accent-soft"),
    ("text", "warn-soft"), ("text", "danger-soft"), ("text", "ok-soft"), ("muted", "bg"), ("muted", "surface"),
    ("muted", "surface-2"), ("muted", "stage"), ("accent", "bg"), ("accent", "accent-soft"), ("on-accent", "accent"),
    ("ok", "stage"), ("ok", "ok-soft"), ("warn", "stage"), ("warn", "warn-soft"), ("danger", "stage"),
    ("danger", "danger-soft"), ("crypto", "stage"), ("crypto", "crypto-soft"),
)


def contrast(first: str, second: str) -> float:
    def luminance(color: str) -> float:
        channels = [int(color[i : i + 2], 16) / 255 for i in (1, 3, 5)]
        lin = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in channels]
        return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2]

    hi, lo = sorted((luminance(first), luminance(second)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def load_themes(folder: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Every *.json file in references/themes becomes a theme. No code change needed to add one."""
    r = Report()
    themes: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        where = f"theme {path.name}"
        try:
            theme = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            r.error(where, f"invalid JSON: {exc}")
            continue
        wanted = {"id": str, "label": str, "light": dict, "dark": dict}
        wrong = [k for k, kind in wanted.items() if not isinstance(theme, dict) or not isinstance(theme.get(k), kind)]
        if wrong:
            r.error(where, f"missing or malformed: {', '.join(wrong)}")
            continue
        if not re.fullmatch(r"[a-z0-9-]+", theme["id"]) or theme["id"] in {t["id"] for t in themes}:
            r.error(f"{where} id", "must be kebab-case and unique")
        for mode in ("light", "dark"):
            tokens = theme[mode]
            bad = [t for t in THEME_TOKENS if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(tokens.get(t, "")))]
            if bad:
                r.error(f"{where} {mode}", f"missing or not #rrggbb: {', '.join(bad)}")
                continue
            for fg, bg in CONTRAST_PAIRS:
                ratio, minimum = contrast(tokens[fg], tokens[bg]), MINIMUM_CONTRAST.get(fg, 4.5)
                if ratio < minimum:
                    level = "AAA" if minimum > 4.5 else "AA"
                    r.error(f"{where} {mode}", f"{fg} on {bg} has contrast {ratio:.2f}, WCAG {level} needs {minimum}")
        themes.append(theme)
    if not themes:
        r.error("themes", f"none found in {folder}")
    themes.sort(key=lambda t: (t.get("order", 100), t["id"]))
    return themes, r.errors


def theme_css(themes: list[dict[str, Any]]) -> str:
    out = []
    for t in themes:
        for mode in ("light", "dark"):
            tokens = "".join(f"--{k}:{t[mode][k]};" for k in THEME_TOKENS)
            out.append(f'[data-theme="{t["id"]}"][data-mode="{mode}"]{{color-scheme:{mode};{tokens}}}')
    return "\n".join(out)


def load_typography(references: Path, embed: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
    """Every *.json file in references/typography becomes a preset. Fonts are independent of the color theme."""
    r = Report()
    presets: list[dict[str, Any]] = []
    for path in sorted((references / "typography").glob("*.json")):
        where = f"typography {path.name}"
        try:
            preset = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as exc:
            r.error(where, f"invalid JSON: {exc}")
            continue
        wanted = {"id": str, "label": str, "description": str, "fonts": dict, "faces": list, "tokens": dict}
        wrong = [k for k, kind in wanted.items() if not isinstance(preset, dict) or not isinstance(preset.get(k), kind)]
        if wrong:
            r.error(where, f"missing or malformed: {', '.join(wrong)}")
            continue
        if not re.fullmatch(r"[a-z0-9-]+", preset["id"]) or preset["id"] in {t["id"] for t in presets}:
            r.error(f"{where} id", "must be kebab-case and unique")
        for font in TYPE_FONTS:
            if not preset["fonts"].get(font) or re.search(r"[{};<]|url\(", str(preset["fonts"][font])):
                r.error(f"{where} fonts.{font}", "must be a plain CSS font stack")
        bad = [k for k in TYPE_TOKENS if not re.fullmatch(r"-?[0-9.]+(px|em|ch|rem)?", str(preset["tokens"].get(k, "")))]
        if bad:
            r.error(f"{where} tokens", f"missing or not a CSS size: {', '.join(bad)}")
        for i, face in enumerate(preset["faces"]):
            if not isinstance(face, dict) or not re.fullmatch(r"[A-Za-z0-9 ]+", str(face.get("family", ""))) or face.get("weight") not in range(100, 1000):
                r.error(f"{where} faces[{i}]", "needs 'family', 'weight' and 'file'")
                continue
            file = references / "fonts" / str(face.get("file", ""))
            if not file.is_file() or file.read_bytes()[:4] != b"wOF2":
                r.error(f"{where} faces[{i}].file", f"no WOFF2 font at {file}")
            elif not (file.parent / "OFL.txt").is_file():
                r.error(f"{where} faces[{i}].file", f"the font has no licence file next to it: {file.parent / 'OFL.txt'}")
        if embed or not preset["faces"]:
            presets.append(preset)
    if not presets:
        r.error("typography", f"none found in {references / 'typography'}")
    presets.sort(key=lambda t: (t.get("order", 100), t["id"]))
    return presets, r.errors


def typography_css(references: Path, presets: list[dict[str, Any]]) -> str:
    """Fonts travel inside the page as data, so it needs no network and no installed fonts."""
    faces: dict[str, str] = {}
    for face in (f for t in presets for f in t["faces"]):
        data = base64.b64encode((references / "fonts" / face["file"]).read_bytes()).decode("ascii")
        faces[face["file"]] = (
            f'@font-face{{font-family:"{face["family"]}";font-style:normal;font-weight:{face["weight"]};font-display:swap;'
            f'src:url(data:font/woff2;base64,{data}) format("woff2")}}'
        )
    rules = [
        f'[data-type="{t["id"]}"]{{'
        + "".join(f"--font-{k}:{t['fonts'][k]};" for k in TYPE_FONTS) + "".join(f"--type-{k}:{t['tokens'][k]};" for k in TYPE_TOKENS) + "}"
        for t in presets
    ]
    return "\n".join([*faces.values(), *rules])


def font_licences(references: Path, presets: list[dict[str, Any]]) -> str:
    folders = sorted({(references / "fonts" / f["file"]).parent for t in presets for f in t["faces"]})
    return "\n\n".join((folder / "OFL.txt").read_text(encoding="utf-8").strip() for folder in folders)


def md_text(val: Any) -> str:
    """Authored prose. Tags such as <saml:Assertion> stay visible instead of becoming HTML."""
    parts = re.split(r"(`[^`]+`)", str(val if val is not None else ""))
    return "".join(p if i % 2 else re.sub(r"<(?=[A-Za-z/!?])", "&lt;", p) for i, p in enumerate(parts))


def md_cell(val: Any) -> str:
    """Applied once, by md_table. Escaping a pipe twice would split the cell."""
    return str(val if val is not None else "").replace("|", "\\|").replace("\n", "<br>")


def md_code(val: Any) -> str:
    """Inline code that survives values containing backticks."""
    text = str(val if val is not None else "").replace("\n", " ")
    if "`" not in text:
        return f"`{text}`"
    fence = "``" if "``" not in text else "```"
    return f"{fence} {text} {fence}"


def md_mixed(val: Any) -> str:
    """Prose that may already contain its own `code` spans: never wrap it again."""
    return md_text(val) if "`" in str(val) else md_code(val)


def md_fence(text: str, lang: str) -> list[str]:
    ticks = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", text)), default=0))
    return [f"{ticks}{lang}", text, ticks]


def mmd_quote(val: Any) -> str:
    """Safe inside a double-quoted Mermaid label. Markup characters become entity codes."""
    text = str(val if val is not None else "").replace("`", "").replace("**", "").replace("\n", " ")
    for raw, safe in (("#", "#35;"), ('"', "'"), ("<", "#lt;"), (">", "#gt;"), ("|", "#124;")):
        text = text.replace(raw, safe)
    return text


def mmd_seq(val: Any) -> str:
    """Sequence messages are unquoted, and a bare semicolon would end the statement."""
    text = str(val if val is not None else "").replace("`", "").replace("**", "").replace("\n", " ")
    text = text.replace("#", "\0").replace(";", "#59;").replace("\0", "#35;")
    return text.replace("<", "#lt;").replace(">", "#gt;")


def mmd_id(prefix: str, raw: str) -> str:
    return f"{prefix}_{norm_id(raw)}"


def mmd_node(prefix: str, item: dict[str, Any], text: str) -> str:
    _, _, left, right = SHAPES[item["shape"]]
    return f"{mmd_id(prefix, item['id'])}{left}{text}{right}"


def mermaid_blocks(pack: dict[str, Any]) -> str:
    bd = pack["blockDiagram"]
    out = ["flowchart TB"]
    for layer in bd["layers"]:
        out.append(f'  subgraph {mmd_id("l", layer["id"])}["{mmd_quote(layer["label"])} [{layer["_v"]["badge"]}]"]')
        for b in (b for b in bd["blocks"] if b["layer"] == layer["id"] and not b.get("parent")):
            kids = [k for k in bd["blocks"] if k.get("parent") == b["id"]]
            if kids:
                out.append(f'    subgraph {mmd_id("b", b["id"])}["{mmd_quote(b["label"])} ({SHAPES[b["shape"]][0]})"]')
                out += ["      " + mmd_node("b", k, mmd_quote(k["label"])) for k in kids]
                out.append("    end")
            else:
                out.append("    " + mmd_node("b", b, mmd_quote(b["label"])))
        out.append("  end")
    attacks = []
    for i, con in enumerate(bd["connections"]):
        out.append(f'  {mmd_id("b", con["from"])} {CONNECTIONS[con["kind"]][2]}|"{mmd_quote(con["label"])}"| {mmd_id("b", con["to"])}')
        if con["kind"] == "attack":
            attacks.append(str(i))
    if attacks:
        out.append(f"  linkStyle {','.join(attacks)} stroke:#b3203a,stroke-width:2px,stroke-dasharray:6 3")
    return "\n".join(out)


def mermaid_flow(pack: dict[str, Any]) -> str:
    fd = pack["flowDiagram"]
    out = ["flowchart TD"]
    phases = fd.get("phases") or [{"id": None, "label": ""}]
    for ph in phases:
        members = [n for n in fd["nodes"] if ph["id"] is None or n.get("phase") == ph["id"]]
        if ph["id"] is not None:
            out.append(f'  subgraph {mmd_id("p", ph["id"])}["{mmd_quote(ph["label"])}"]')
        out += ["    " + mmd_node("f", n, mmd_quote(n["label"])) for n in members]
        if ph["id"] is not None:
            out.append("  end")
    for e in fd["edges"]:
        branch = e.get("branch", "next")
        text = ": ".join(t for t in ({"yes": "Yes", "no": "No"}.get(branch, ""), e.get("label", "")) if t)
        arrow = {"retry": "-.->", "bypass": "--x"}.get(branch, "-->")
        middle = f'|"{mmd_quote(text)}"|' if text else ""
        out.append(f'  {mmd_id("f", e["from"])} {arrow}{middle} {mmd_id("f", e["to"])}')
    out.append("  classDef good stroke:#0b6b48,stroke-width:2px")
    out.append("  classDef bad stroke:#b3203a,stroke-width:2px")
    for css, wanted in (("good", ("grant",)), ("bad", ("reject", "bypass"))):
        ids = [mmd_id("f", n["id"]) for n in fd["nodes"] if n.get("outcome") in wanted]
        if ids:
            out.append(f"  class {','.join(ids)} {css}")
    return "\n".join(out)


def join_text(join: dict[str, Any]) -> str:
    return f"{join['label']}: {join['_count']} of {join['of']}, {join['need']} needed, {join['result']}"


def group_of(sc: dict[str, Any], beat: list[dict[str, Any]]) -> dict[str, Any] | None:
    return next((g for g in sc.get("groups", []) if g["id"] == beat[0].get("group")), None)


def mermaid_sequence(pack: dict[str, Any], sc: dict[str, Any]) -> str:
    out = ["sequenceDiagram"]
    out += [f'  participant {mmd_id("n", n["id"])} as {mmd_seq(n["label"])}' for n in pack["nodes"]]
    for beat in beats(sc):
        group = group_of(sc, beat)
        for i, st in enumerate(beat):
            if group:
                out.append(f"  {'and' if i else 'par'} {mmd_seq(st['id'] if i else group['label'])}")
            view, src, dst = st["_v"], mmd_id("n", st["from"]), mmd_id("n", st["to"])
            text = mmd_seq(f"{st['id']}: {st['packetLabel']}" + (f" [{view['tag']}]" if view["tag"] else ""))
            if st.get("wait"):
                out.append(f"  Note over {src}: waits {mmd_seq(st['wait'])}")
            if src == dst:
                out.append(f"  Note over {src}: {text}")
            else:
                # The cross means the message never arrived. A refused message did arrive.
                arrow = "-x" if view["halt"] else "-)" if view["delivery"] == "delayed" else "->>"
                out.append(f"  {src}{arrow}{dst}: {text}")
        if group:
            out.append("  end")
            if group.get("join"):
                out.append(f"  Note over {mmd_id('n', group['join']['node'])}: {mmd_seq(join_text(group['join']))}")
    return "\n".join(out)


def build_page(
    pack: dict[str, Any], references: Path, themes: list[dict[str, Any]], default: str,
    presets: list[dict[str, Any]], default_type: str,
) -> str:
    def script_json(value: Any) -> str:
        # "<" never appears in the output, so no payload can close the script tag.
        return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")

    mermaid = {"block": mermaid_blocks(pack), "flow": mermaid_flow(pack)}
    mermaid.update({f"seq:{sc['id']}": mermaid_sequence(pack, sc) for sc in pack["scenarios"]})
    vocab = {
        "trust": TRUST_BADGES, "boundary": BOUNDARIES, "protection": PROTECTION_BADGES, "kinds": SCENARIO_KINDS,
        "results": SCENARIO_RESULTS, "basis": BASIS, "cli": CLI_KINDS,
        "facts": FACT_KINDS, "questions": REVIEW_QUESTIONS, "reviewResults": REVIEW_RESULTS,
        "shapes": {k: v[:2] for k, v in SHAPES.items()}, "connections": {k: v[:2] for k, v in CONNECTIONS.items()},
    }
    vocab.update({"lifecycle": LIFECYCLE_COLUMNS, "trouble": TROUBLE_ROWS, "reviewNote": REVIEW_NOTE})
    values = {
        "/*__VOCAB_JSON__*/": script_json(vocab),
        "/*__THEME_CSS__*/": theme_css(themes),
        "__DEFAULT_THEME__": default,
        "/*__TYPE_CSS__*/": typography_css(references, presets),
        "__DEFAULT_TYPE__": default_type,
        "/*__TYPE_LIST_JSON__*/": script_json([{"id": t["id"], "label": t["label"], "note": t["description"], "families": sorted({f["family"] for f in t["faces"]})} for t in presets]),
        "__FONT_LICENCES__": html.escape(font_licences(references, presets)),
        "__PAGE_TITLE__": html.escape(pack["meta"]["title"]),
        "/*__THEME_LIST_JSON__*/": script_json([{"id": t["id"], "label": t["label"], "swatch": [t["light"][k] for k in ("accent", "ok", "warn")]} for t in themes]),
        "/*__MERMAID_JSON__*/": script_json(mermaid),
        "/*__STUDY_PACK_JSON__*/": script_json(pack),
    }
    shell = (references / "workbench-shell.html").read_text(encoding="utf-8")
    # One pass, so text inside the pack can never be mistaken for a placeholder.
    return re.sub("|".join(re.escape(k) for k in values), lambda m: values[m.group(0)], shell)


def md_table(columns: list[Any], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(md_cell(c) for c in columns) + " |", "|" + "---|" * len(columns)]
    return out + ["| " + " | ".join(md_cell(c) for c in row) + " |" for row in rows] + [""]


def md_body(item: dict[str, Any]) -> list[str]:
    kind = item["type"]
    if kind == "list":
        return [f"- {md_text(x)}" for x in item["items"]] + [""]
    if kind == "steps":
        return [f"{i}. {md_text(x)}" for i, x in enumerate(item["items"], 1)] + [""]
    if kind == "table":
        return md_table([md_text(c) for c in item["columns"]], [[md_text(c) for c in row] for row in item["rows"]])
    if kind == "code":
        caption = [f"**{md_text(item['caption'])}**", ""] if item.get("caption") else []
        return caption + md_fence(item["text"], item.get("lang", "text")) + [""]
    if kind == "note":
        return [f"> **Note:** {md_text(item['text'])}", ""]
    return [md_text(item["text"]), ""]


def md_refs(pack: dict[str, Any], item: dict[str, Any]) -> list[str]:
    if not item.get("refs"):
        return []
    by_id = {x["id"]: x for x in pack["sources"] if "id" in x}
    names = [by_id[ref["source"]]["title"] + (f", {ref['section']}" if ref.get("section") else "") for ref in item["refs"]]
    return [f"*Source: {md_text('; '.join(names))}*", ""]


LIFECYCLE_COLUMNS = (
    ("Object", "object"), ("Created by", "createdBy"), ("Stored in", "storedIn"), ("Used by", "usedBy"),
    ("Valid until", "validUntil"), ("Ended early by", "invalidatedBy"), ("What survives that", "survives"),
)
TROUBLE_ROWS = (
    ("Already proven to work", "proven"), ("Still uncertain", "uncertain"), ("Look next at", "inspect"),
    ("Evidence that settles it", "evidence"), ("Safest next action", "safeAction"),
)
REVIEW_NOTE = (
    "The build checked structure, references, state changes and the order of the gates. "
    "The answers below come from the AI agent that wrote this document, reading it again as a critic. "
    "Neither replaces a specialist, so confirm anything you depend on in the sources."
)


def md_change(change: dict[str, Any], labels: dict[str, str]) -> str:
    def shown(value: Any) -> str:
        return "not set" if value is None else str(value)

    kept = " (saved)" if change["kept"] else ""
    return f"{labels[change['node']]} {md_code(change['key'])}{kept}: {md_text(shown(change['before']))} → {md_text(shown(change['after']))}"


def md_step(pack: dict[str, Any], st: dict[str, Any], labels: dict[str, str], last: bool) -> list[str]:
    view, src, dst = st["_v"], labels[st["from"]], labels[st["to"]]
    hop = f"Inside {src}" if st["from"] == st["to"] else f"{src} to {dst}"
    flag = f" `{view['tag']}`" if view["tag"] else ""
    out = [f"#### {st['id']}. {st['title']}{flag}", "", f"*{hop}. {st['protocol']}. {st['boundaryCrossed']}*", ""]
    if st.get("wait"):
        out += [f"*Happens after: {md_text(st['wait'])}*", ""]
    out += [md_text(st["narrative"]), "", f"- **Outcome:** {view['facts']}"]
    out.append(f"- **{'What this step guarantees' if view['holds'] else 'The rule that breaks here'}:** {md_text(st['invariantCheck'])}")
    out.append(f"- **If that check is weak or missing:** {md_text(st['whatCouldGoWrong'])}")
    if last and st["_changes"]:
        out.append(f"- **{'State changes of these steps together' if st.get('group') else 'State changes'}:** {'; '.join(md_change(c, labels) for c in st['_changes'])}")
    out += ["", f"**{md_text(st['payload']['format'])}.** {md_text(st['payload']['summary'])}", ""]
    rows = []
    for f in st["payload"]["fields"]:
        key = f.get("keyOrAuthority", "")
        shield = f"`{f['protection'].upper()}` {'' if key.lower() == 'cleartext' else md_text(key)}".strip()
        rows.append([md_code(f["name"]), md_code(f["value"]), shield, md_text(f["note"]) + (f" ({BASIS[f['basis']]})" if f.get("basis") else "")])
    out += md_table(["Field", "Value", "Protection", "Meaning"], rows)
    if st.get("cliKind"):
        out += [f"{CLI_KINDS[st['cliKind']]}:", ""]
    return out + [*md_fence(st["cliVerify"], "text" if st.get("cliKind") == "pseudocode" else "bash"), "", *md_refs(pack, st)]


def build_markdown_guide(pack: dict[str, Any], html_filename: str) -> str:
    meta, fp, bd, fd = pack["meta"], pack["firstPrinciples"], pack["blockDiagram"], pack["flowDiagram"]
    zones = {z["id"]: z for z in pack["zones"]}
    layers = {x["id"]: x for x in bd["layers"]}
    blocks = {x["id"]: x for x in bd["blocks"]}
    flow = {x["id"]: x for x in fd["nodes"]}
    edges = {x["id"]: x for x in fd["edges"]}
    out: list[str] = []
    number = 0

    def section(title: str) -> None:
        nonlocal number
        number += 1
        out.extend([f"## {number}. {title}", ""])

    def bullets(items: list[str]) -> None:
        out.extend([f"- {md_text(x)}" for x in items] + [""])

    out += [f"# {meta['title']}", "", meta["subtitle"], ""]
    out += [f"- **Subject area:** {meta['archetype']}", f"- **Reading time:** about {meta.get('estimatedStudyMinutes', 20)} minutes"]
    if meta.get("tags"):
        out.append(f"- **Covers:** {', '.join(meta['tags'])}")
    out += [f"- **Interactive version:** [{html_filename}]({html_filename}), with the animated workflow and clickable diagrams", ""]

    section("The idea in one page")
    out += [md_text(fp["fundamentalProblem"]), "", f"> {md_text(fp['mentalModel'])}", ""]
    if fp.get("precise"):
        out += ["### More precisely", "", md_text(fp["precise"]), ""]
    if fp.get("limits"):
        out += ["### Where this picture stops being accurate", ""]
        bullets(fp["limits"])
    out += ["### What must always be true", ""]
    bullets(fp["invariants"])
    out += ["### What it does not do", ""]
    bullets(fp["nonGoals"])
    out += ["### Numbers worth remembering", ""]
    out += md_table(["Setting", "Value", "Why it matters"], [[f"**{k['label']}**", md_text(k["value"]), md_text(k["note"]) + (f" ({BASIS[k['basis']]})" if k.get("basis") else "")] for k in pack["keyNumbers"]])

    section("Architecture")
    out += [md_text(bd["summary"]), "", "```mermaid", mermaid_blocks(pack), "```", "", "### Diagram key", ""]
    used_shapes = {x["shape"] for x in (*bd["blocks"], *fd["nodes"], *pack["nodes"])}
    used_areas = {x["_v"]["key"] for x in (*bd["layers"], *pack["zones"])}
    used_protection = {x["protection"] for x in bd["connections"]} | {f["protection"] for sc in pack["scenarios"] for st in sc["steps"] for f in st["payload"]["fields"]}
    out += md_table(
        ["Symbol", "Name", "Meaning"],
        [["Shape", f"**{v[0]}**", v[1]] for k, v in SHAPES.items() if k in used_shapes]
        + [[f"Line {md_code(v[2])}", f"**{v[0]}**", v[1]] for k, v in CONNECTIONS.items() if k in {x["kind"] for x in bd["connections"]}]
        + [["Trust badge", f"`{v[0]}`", v[1]] for k, v in TRUST_BADGES.items() if k in used_areas]
        + [["Boundary badge", f"`{v[0]}`", v[1]] for k, v in BOUNDARIES.items() if k in used_areas]
        + [["Protection badge", f"`{v[0]}`", v[1]] for k, v in PROTECTION_BADGES.items() if k in used_protection],
    )
    out += ["### What each block owns", ""]
    for b in bd["blocks"]:
        inside = f", inside {blocks[b['parent']]['label']}" if b.get("parent") else ""
        out += [f"**{b['label']}** ({SHAPES[b['shape']][0]}{inside}, `{layers[b['layer']]['_v']['badge']}`)", "", md_text(b["detail"]), ""]
        for title, key in (("State", "ownedState"), ("Secrets", "secrets"), ("Interfaces", "interfaces")):
            if b.get(key):
                out.append(f"- {title}: {md_text('; '.join(b[key]))}")
        out += [f"- If it fails or falls: {md_text(b['blastRadius'])}", "", *md_refs(pack, b)]
    out += ["### Connections", ""]
    shielded = any(x["protection"] != "internal" for x in bd["connections"])  # a column that always says "internal" says nothing
    out += md_table(
        ["From", "To", "Carries", "Type", "Protection"][: 5 if shielded else 4],
        [[blocks[x["from"]]["label"], blocks[x["to"]]["label"], x["label"], CONNECTIONS[x["kind"]][0], f"`{x['protection'].upper()}`"][: 5 if shielded else 4] for x in bd["connections"]],
    )

    section("How it works, step by step")
    out += ["### Who takes part", ""]
    out += md_table(
        ["Actor", "Kind", "Zone", "Role"],
        [[f"**{n['label']}**", SHAPES[n["shape"]][0], f"{zones[n['zone']]['label']} `{zones[n['zone']]['_v']['badge']}`", md_text(n["role"])] for n in pack["nodes"]],
    )
    labels = {n["id"]: n["label"] for n in pack["nodes"]}
    for sc in pack["scenarios"]:
        kind = SCENARIO_KINDS[sc["kind"]] + (f". {SCENARIO_RESULTS[sc['result']]}" if sc.get("result") else "")
        out += [f"### {sc['label']}", "", f"*{kind}*", "", md_text(sc["summary"]), "", *([f"**Starting point.** {md_text(sc['startsWith'])}", ""] if sc.get("startsWith") else []), "```mermaid", mermaid_sequence(pack, sc), "```", ""]
        for beat in beats(sc):
            group = group_of(sc, beat)
            if group:
                join = f" {join_text(group['join'])}." if group.get("join") else ""
                out += [f"> **At the same time: {md_text(group['label'])}.** Steps {', '.join(st['id'] for st in beat)}, in any order.{join}", ""]
            for st in beat:
                out += md_step(pack, st, labels, last=st is beat[-1])

    section("Decision flow")
    out += [md_text(fd["summary"]), "", "```mermaid", mermaid_flow(pack), "```", "", "### Every gate and its exact check", ""]
    rows = []
    for n in fd["nodes"]:
        if n["shape"] == "decision":
            exits = {e["branch"]: flow[e["to"]]["label"] for e in fd["edges"] if e["from"] == n["id"] and e.get("branch") in ("yes", "no")}
            rows.append([f"**{n['label']}**", md_code(n["check"]), exits["yes"], exits["no"]])
    out += md_table(["Gate", "Check", "Yes goes to", "No goes to"], rows)
    out += ["### Paths through the flow", ""]
    for p in fd["highlightPaths"]:
        first = flow[edges[p["edges"][0]]["from"]]["label"]
        trail = [first]
        for eid in p["edges"]:
            e = edges[eid]
            if e.get("branch") in ("yes", "no"):
                trail[-1] += f" **{e['branch'].title()}**"
            trail.append(flow[e["to"]]["label"])
        out += [f"**{p['label']}.** {md_text(p['summary'])}", "", " → ".join(trail), ""]

    if pack.get("facts"):
        section("Facts and assumptions")
        out += md_table(
            ["Statement", "Kind", "Holds when"],
            [[md_text(f["statement"]), FACT_KINDS[f["kind"]], md_text(f.get("holdsWhen", ""))] for f in pack["facts"]],
        )
    if pack.get("lifecycles"):
        section("How long each thing lives")
        out += md_table([t for t, _ in LIFECYCLE_COLUMNS], [[md_text(x[k]) if i else f"**{md_text(x[k])}**" for i, (_, k) in enumerate(LIFECYCLE_COLUMNS)] for x in pack["lifecycles"]])

    for d in pack["deepDives"]:
        section(d["title"])
        out += [md_text(d["summary"]), ""]
        for item in d["body"]:
            out += md_body(item)
        out += md_refs(pack, d)

    section("What trips people up")
    for nu in pack["nuances"]:
        out += [f"### {nu['title']}", "", f"- **The assumption:** {md_text(nu['trap'])}", f"- **What really happens:** {md_text(nu['reality'])}", f"- **So do this:** {md_text(nu['implication'])}", "", *md_refs(pack, nu)]

    attacks = any(sc["kind"] == "attack" for sc in pack["scenarios"])
    section("Failures and attacks" if attacks else "Failures")
    out += md_table(
        ["Failure or attack" if attacks else "Failure", "What it breaks", "How you see it", "What to do"],
        [[f"**{md_text(f['vector'])}**", md_text(f["violatedInvariant"]), md_mixed(f["detection"]), md_text(f["mitigation"])] for f in pack["failureModes"]],
    )

    if pack.get("troubleshooting"):
        section("Finding the cause of a problem")
        for t in pack["troubleshooting"]:
            out += [f"### {md_text(t['symptom'])}", ""] + [f"- **{title}:** {md_text(t[key])}" for title, key in TROUBLE_ROWS] + ["", *md_refs(pack, t)]

    section("Compared with the alternatives")
    out += md_table(pack["tradeoffs"]["columns"], [[f"**{md_text(r[0])}**", *map(md_text, r[1:])] for r in pack["tradeoffs"]["rows"]])

    section("Before you run it in production")
    out += [f"- [ ] **{md_text(i['item'])}** ({i['category']}). {md_text(i['why'])}" for i in pack["readinessChecklist"]] + [""]

    if pack.get("checkpoints"):
        section("Test your understanding")
        for i, q in enumerate(pack["checkpoints"], 1):
            out += [f"<details><summary><b>{i}.</b> {html.escape(q['question'].replace('`', ''))}</summary>", "", md_text(q["answer"]), "", "</details>", ""]

    section("Terms")
    out += md_table(["Term", "Meaning"], [[f"**{md_text(g['term'])}**", md_text(g["meaning"])] for g in pack["glossary"]])

    section("Sources")
    bullets([(f"[{x['title']}]({x['url']})" if x.get("url") else x["title"]) + f". {x['covers']}" + ("" if "checked" not in x else " (Checked)" if x["checked"] else " (Not checked against the original)") for x in pack["sources"]])
    if pack.get("review"):
        section("How this document was checked")
        out += [REVIEW_NOTE, ""]
        out += md_table(["Question", "Result", "Note"], [[REVIEW_QUESTIONS[x["question"]], REVIEW_RESULTS[x["result"]], md_text(x["note"])] for x in pack["review"]["checks"]])
        if pack["review"].get("openPoints"):
            out += ["### Still open", ""]
            bullets(pack["review"]["openPoints"])
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate a .study.json spec and compile synchronized HTML Workbench + Markdown Guide."
    )
    parser.add_argument("spec", type=Path, help="Path to <slug>.study.json")
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=None,
        help="Output directory (defaults to the directory containing <spec>)",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Only validate the JSON schema and exit without writing files",
    )
    parser.add_argument("--review", action="store_true", help="List every claim and identifier the author still has to judge, then exit")
    parser.add_argument("--draft", action="store_true", help="Build before the content review exists, so that there is a manual to review")
    parser.add_argument("--theme", default=None, help="Theme id the page opens with (defaults to meta.theme, then the first theme)")
    parser.add_argument("--typography", default=None, help="Typography preset the page opens with (defaults to the first preset)")
    parser.add_argument("--system-fonts", action="store_true", help="Embed no fonts. The page is much smaller and offers only presets that use installed fonts")
    args = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # Windows consoles may not be UTF-8

    spec_path: Path = args.spec.resolve()
    if not spec_path.is_file():
        print(f"ERROR: Spec file not found: {spec_path}", file=sys.stderr)
        return 1

    try:
        pack = json.loads(spec_path.read_text(encoding="utf-8-sig"))
    except ValueError as exc:  # bad JSON or bad UTF-8
        print(f"ERROR: Invalid JSON in {spec_path}: {exc}", file=sys.stderr)
        return 1

    references = Path(__file__).resolve().parent.parent / "references"
    themes, theme_errors = load_themes(references / "themes")
    presets, type_errors = load_typography(references, embed=not args.system_fonts)
    report = validate(pack, draft=args.draft or args.review)  # --review comes before the review exists
    errors = report.errors + theme_errors + type_errors
    meta = pack.get("meta") if isinstance(pack, dict) and isinstance(pack.get("meta"), dict) else {}
    default_theme = args.theme or meta.get("theme") or (themes[0]["id"] if themes else "")
    if themes and default_theme not in {t.get("id") for t in themes}:
        errors.append(f"Theme '{default_theme}' does not exist. Available: {', '.join(t['id'] for t in themes)}")
    default_type = args.typography or (presets[0]["id"] if presets else "")
    if presets and default_type not in {t["id"] for t in presets}:
        errors.append(f"Typography '{default_type}' does not exist here. Available: {', '.join(t['id'] for t in presets)}")
    if errors:
        print(f"VALIDATION FAILED ({len(errors)} error(s)):", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    for warning in report.warnings:
        print(f"WARNING: {warning}")
    points = lint(pack)
    if args.review:
        for path, message in points:
            print(f"REVIEW: {path}: {message}")
        print(f"{len(points)} point(s) to judge. See references/content-review.md")
        return 0
    if points:
        print(f"REVIEW NEEDED: {len(points)} point(s) a machine cannot judge. List them with --review")
    pack = normalize(pack)
    slug = meta["slug"]
    print(
        f"VALIDATED OK: {slug} ({len(pack['scenarios'])} scenarios, {len(pack['blockDiagram']['blocks'])} blocks, "
        f"{len(pack['flowDiagram']['nodes'])} flow nodes, {len(pack['deepDives'])} deep dives, {len(themes)} theme(s))"
    )
    if args.validate_only:
        return 0

    out_dir = (args.out_dir or spec_path.parent).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    shell_path = references / "workbench-shell.html"
    if not shell_path.is_file():
        print(f"ERROR: Missing HTML shell template at {shell_path}", file=sys.stderr)
        return 1

    html_filename = f"{slug}-workbench.html"
    md_filename = f"{slug}-guide.md"

    html_out = out_dir / html_filename
    md_out = out_dir / md_filename

    html_out.write_text(build_page(pack, references, themes, default_theme, presets, default_type), encoding="utf-8", newline="\n")
    md_out.write_text(build_markdown_guide(pack, html_filename), encoding="utf-8", newline="\n")

    print(f"WROTE HTML: {html_out} ({html_out.stat().st_size // 1024} KB)")
    print(f"WROTE MD:   {md_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
