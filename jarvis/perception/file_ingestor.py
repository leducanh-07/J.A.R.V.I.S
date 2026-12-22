"""
J.A.R.V.I.S. 2.0 Universal Structured File & Clipboard Ingestor
Parses .xmind diagrams, Office documents (.docx, .xlsx, .pdf), structured data (.json, .csv),
and source files into clean hierarchical data for planning and execution.
"""
from __future__ import annotations

import csv
import json
import logging
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, List

import pyperclip

from jarvis.core.tool_registry import registry
from jarvis.schemas.files import ClipboardReadSchema, FileParseSchema

logger = logging.getLogger("jarvis.perception.file_ingestor")


def _extract_xmind_json_node(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Recursively converts an XMind content.json topic object into a normalized dict."""
    children_list: List[Dict[str, Any]] = []
    raw_children = raw.get("children") or {}
    if isinstance(raw_children, dict):
        for group_key in ("attached", "detached", "callout"):
            for child in raw_children.get(group_key) or []:
                if isinstance(child, dict):
                    children_list.append(_extract_xmind_json_node(child))

    notes_raw = raw.get("notes", {})
    notes_txt = ""
    if isinstance(notes_raw, dict):
        plain = notes_raw.get("plain")
        if isinstance(plain, dict):
            notes_txt = str(plain.get("content", "")).strip()

    node: Dict[str, Any] = {"title": str(raw.get("title", "")).strip(), "children": children_list}
    if notes_txt:
        node["notes"] = notes_txt
    labels = raw.get("labels")
    if isinstance(labels, list) and labels:
        node["labels"] = [str(x) for x in labels]
    return node


def _extract_xmind_xml_node(elem: ET.Element) -> Dict[str, Any]:
    """Fallback recursive parser for legacy XMind 8 content.xml archives."""
    title_el = next((c for c in elem if c.tag.split("}")[-1] == "title"), None)
    title = (title_el.text if title_el is not None and title_el.text else "").strip()
    children: List[Dict[str, Any]] = []
    for child in elem:
        if child.tag.split("}")[-1] == "children":
            for topics_grp in child:
                for topic in topics_grp:
                    if topic.tag.split("}")[-1] == "topic":
                        children.append(_extract_xmind_xml_node(topic))
    return {"title": title, "children": children}


def _count_tree_nodes(node: Dict[str, Any]) -> int:
    return 1 + sum(_count_tree_nodes(c) for c in node.get("children", []))


def format_tree_outline(node: Dict[str, Any], depth: int = 0) -> str:
    """Formats a normalized mindmap tree as an indented Unicode outline."""
    indent = "  " * depth
    lines = [f"{indent}- {node.get('title', '')}"]
    for child in node.get("children", []):
        lines.append(format_tree_outline(child, depth + 1))
    return "\n".join(lines)


def parse_xmind_tree(path: Path) -> Dict[str, Any]:
    """Parses any .xmind archive cleanly into normalized sheets, node counts, and hierarchy."""
    if not path.is_file():
        raise FileNotFoundError(f"XMind file not found: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        names = set(zf.namelist())
        sheets: List[Dict[str, Any]] = []

        if "content.json" in names:
            raw_sheets = json.loads(zf.read("content.json").decode("utf-8"))
            if isinstance(raw_sheets, dict):
                raw_sheets = [raw_sheets]
            for s in raw_sheets:
                root_raw = s.get("rootTopic") or {}
                tree = _extract_xmind_json_node(root_raw)
                sheets.append({
                    "sheet_title": str(s.get("title") or tree.get("title") or "Mindmap"),
                    "node_count": _count_tree_nodes(tree),
                    "tree": tree,
                })
        elif "content.xml" in names:
            xml_root = ET.fromstring(zf.read("content.xml"))
            for sheet_el in xml_root:
                if sheet_el.tag.split("}")[-1] != "sheet":
                    continue
                topic_el = next((c for c in sheet_el if c.tag.split("}")[-1] == "topic"), None)
                if topic_el is not None:
                    tree = _extract_xmind_xml_node(topic_el)
                    sheets.append({
                        "sheet_title": tree.get("title") or "Mindmap",
                        "node_count": _count_tree_nodes(tree),
                        "tree": tree,
                    })
        else:
            raise ValueError("Archive does not contain content.json or content.xml.")

    primary = sheets[0] if sheets else {"sheet_title": "Empty", "node_count": 0, "tree": {"title": "", "children": []}}
    return {
        "format": "xmind",
        "file_path": str(path.resolve()),
        "sheet_count": len(sheets),
        "primary_sheet": primary,
        "sheets": sheets,
    }


def _parse_pdf(path: Path, max_chars: int) -> str:
    from pypdf import PdfReader
    reader = PdfReader(str(path))
    parts: List[str] = []
    for idx, page in enumerate(reader.pages, 1):
        txt = (page.extract_text() or "").strip()
        if txt:
            parts.append(f"[Page {idx}]\n{txt}")
        if sum(len(p) for p in parts) >= max_chars:
            break
    return "\n\n".join(parts)[:max_chars]


def _parse_docx(path: Path, max_chars: int) -> str:
    import docx
    doc = docx.Document(str(path))
    lines = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
    for tbl in doc.tables:
        for row in tbl.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                lines.append(" | ".join(cells))
    return "\n".join(lines)[:max_chars]


def _parse_xlsx(path: Path, max_chars: int) -> str:
    import openpyxl
    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    parts: List[str] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        parts.append(f"=== Sheet: {sheet_name} ===")
        for row in ws.iter_rows(values_only=True):
            vals = ["" if v is None else str(v) for v in row]
            if any(v.strip() for v in vals):
                parts.append(" | ".join(vals))
            if sum(len(x) for x in parts) >= max_chars:
                break
    wb.close()
    return "\n".join(parts)[:max_chars]


def _parse_csv(path: Path, max_chars: int) -> str:
    lines: List[str] = []
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        for row in csv.reader(f):
            if any(c.strip() for c in row):
                lines.append(" | ".join(row))
            if sum(len(x) for x in lines) >= max_chars:
                break
    return "\n".join(lines)[:max_chars]


def _parse_plaintext(path: Path, max_chars: int) -> str:
    return path.read_text(encoding="utf-8", errors="replace")[:max_chars]


def _parse_zip(path: Path, max_chars: int) -> str:
    with zipfile.ZipFile(path, "r") as zf:
        infos = [f"{info.filename} ({info.file_size} bytes)" for info in zf.infolist()[:120]]
    return ("ZIP Archive Contents:\n" + "\n".join(infos))[:max_chars]


_TEXT_EXTS = {".txt", ".md", ".json", ".yaml", ".yml", ".py", ".cs", ".js", ".ts", ".html", ".xml", ".log", ".csv"}
_BINARY_PARSERS: Dict[str, Callable[[Path, int], str]] = {
    ".pdf": _parse_pdf,
    ".docx": _parse_docx,
    ".xlsx": _parse_xlsx,
    ".xlsm": _parse_xlsx,
    ".zip": _parse_zip,
}


def parse_structured_file(file_path: str, max_chars: int = 12000) -> Dict[str, Any]:
    """Reads any supported local file into a structured dictionary with outline/text summary."""
    p = Path(file_path.strip().strip("\"'"))
    if not p.is_absolute():
        p = Path.cwd() / p
    if not p.is_file():
        return {"ok": False, "error": f"File not found: {p}"}

    ext = p.suffix.lower()
    try:
        if ext == ".xmind":
            data = parse_xmind_tree(p)
            primary = data["primary_sheet"]
            outline = format_tree_outline(primary["tree"])
            return {
                "ok": True,
                "format": "xmind",
                "file_path": str(p.resolve()),
                "node_count": primary["node_count"],
                "tree": primary["tree"],
                "content": outline[:max_chars],
            }
        if ext == ".csv":
            txt = _parse_csv(p, max_chars)
            return {"ok": True, "format": "csv", "file_path": str(p.resolve()), "content": txt}
        if ext in _BINARY_PARSERS:
            txt = _BINARY_PARSERS[ext](p, max_chars)
            return {"ok": True, "format": ext.lstrip("."), "file_path": str(p.resolve()), "content": txt}
        if ext in _TEXT_EXTS or p.stat().st_size <= 512_000:
            txt = _parse_plaintext(p, max_chars)
            return {"ok": True, "format": ext.lstrip(".") or "text", "file_path": str(p.resolve()), "content": txt}
        return {"ok": False, "error": f"Unsupported binary extension '{ext}'."}
    except Exception as e:
        logger.warning(f"Failed parsing '{p}': {e}")
        return {"ok": False, "error": str(e)}


@registry.register(name="parse_file", schema_cls=FileParseSchema)
async def handle_parse_file(params: FileParseSchema) -> str:
    """Parses a local or Telegram-uploaded document (.xmind, .pdf, .docx, .xlsx, code, JSON) cleanly."""
    res = parse_structured_file(params.file_path, max_chars=params.max_chars)
    if not res.get("ok"):
        return f"Could not read file '{params.file_path}': {res.get('error')}, sir."

    if res.get("format") == "xmind":
        return (
            f"Parsed XMind diagram ({res.get('node_count')} nodes total) from '{res['file_path']}':\n"
            f"{res['content']}"
        )
    return f"Extracted {res.get('format', 'file')} content from '{res['file_path']}':\n{res['content']}"


@registry.register(name="read_clipboard", schema_cls=ClipboardReadSchema)
async def handle_read_clipboard(params: ClipboardReadSchema) -> str:
    """Reads the current text content of the Windows clipboard."""
    try:
        txt = (pyperclip.paste() or "").strip()
        if not txt:
            return "The Windows clipboard is currently empty, sir."
        return f"Current clipboard content:\n{txt[:params.max_chars]}"
    except Exception as e:
        return f"Unable to inspect clipboard: {e}"
