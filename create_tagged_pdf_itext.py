"""
PDF Accessibility Structure Injection with itextpy
"""

import argparse
import json
import logging
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Optional

import itextpy

itextpy.load()

from itextpy.util import disposing

from iText.Kernel.Pdf import (
    PdfArray,
    PdfBoolean,
    PdfDictionary,
    PdfDocument,
    PdfName,
    PdfReader,
    PdfString,
    PdfWriter,
)


logger = logging.getLogger(__name__)
if not logger.handlers:
    logging.basicConfig(level=logging.INFO)


def inject_tags_with_itext(
    input_pdf: str,
    json_tags_file: str,
    output_pdf: Optional[str] = None,
    create_backup: bool = True,
) -> Path:
    """Inject structure tags into an existing PDF using itextpy."""

    input_path = Path(input_pdf).resolve()
    json_path = Path(json_tags_file).resolve()

    if not input_path.exists():
        raise FileNotFoundError(f"Input PDF not found: {input_path}")

    if not json_path.exists():
        raise FileNotFoundError(f"JSON tag file not found: {json_path}")

    with open(json_path, "r", encoding="utf-8") as handle:
        data = json.load(handle)

    structure_tree = data.get("document", {}).get("structure_tree")
    if not structure_tree:
        raise ValueError("No structure_tree found in JSON data")

    logger.info("Loaded structure tree for document")
    total_nodes = count_nodes(structure_tree)
    logger.info("Structure nodes total: %s", total_nodes)

    inplace = output_pdf is None
    output_path = Path(output_pdf).resolve() if output_pdf else input_path

    backup_path: Optional[Path] = None
    temp_dir: Optional[Path] = None
    source_path = input_path

    if inplace:
        backup_path = input_path.with_suffix(input_path.suffix + ".bak")
        if backup_path.exists():
            logger.info("Removing existing backup: %s", backup_path)
            backup_path.unlink()
        logger.info("Creating backup: %s", backup_path)
        shutil.move(str(input_path), str(backup_path))
        source_path = backup_path
        temp_dir = Path(tempfile.mkdtemp(prefix="itextpy_tagging_"))
        output_path = temp_dir / input_path.name
    else:
        output_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        with disposing(PdfDocument(PdfReader(str(source_path)), PdfWriter(str(output_path)))) as pdf_doc:
            pdf_doc.SetTagged()
            apply_structure_tree(pdf_doc, structure_tree)
            logger.info("Structure tree injected (logical structure only)")

        if inplace:
            shutil.move(str(output_path), str(input_path))
            logger.info("Updated source PDF in place: %s", input_path)
            if backup_path and not create_backup:
                backup_path.unlink(missing_ok=True)
            elif backup_path:
                logger.info("Backup retained at: %s", backup_path)
        else:
            logger.info("Tagged PDF written to: %s", output_path)

        return input_path if inplace else output_path

    except Exception as exc:
        logger.error("Failed to inject tags: %s", exc)
        if inplace:
            if Path(input_path).exists():
                Path(input_path).unlink()
            if backup_path and backup_path.exists():
                shutil.move(str(backup_path), str(input_path))
                logger.info("Restored original PDF from backup")
        raise

    finally:
        if inplace and output_path.exists():
            # Ensure temporary file is removed if not moved
            try:
                output_path.unlink()
            except OSError:
                pass
        if temp_dir and temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)


def count_nodes(node: Dict) -> int:
    count = 1
    for child in node.get("children", []):
        count += count_nodes(child)
    return count


def apply_structure_tree(pdf_doc: PdfDocument, root_node: Dict) -> None:
    """Attach a structure tree to the PDF catalog."""

    struct_tree_root = PdfDictionary()
    struct_tree_root.Put(PdfName.Type, PdfName.StructTreeRoot)

    root_array = PdfArray()
    document_obj = create_structure_element(pdf_doc, root_node, None)
    root_array.Add(document_obj)
    struct_tree_root.Put(PdfName.K, root_array)

    parent_tree = PdfDictionary()
    parent_tree.Put(PdfName.Nums, PdfArray())
    struct_tree_root.Put(PdfName.ParentTree, parent_tree)

    pdf_doc.GetCatalog().Put(PdfName.StructTreeRoot, struct_tree_root)

    mark_info = PdfDictionary()
    mark_info.Put(PdfName.Marked, PdfBoolean(True))
    pdf_doc.GetCatalog().Put(PdfName.MarkInfo, mark_info)


def create_structure_element(
    pdf_doc: PdfDocument,
    tag_data: Dict,
    parent_obj: Optional[PdfDictionary],
) -> PdfDictionary:
    """Create a structure element and return its dictionary."""

    elem_dict = PdfDictionary()
    elem_dict.Put(PdfName.Type, PdfName.StructElem)

    tag_name = tag_data.get("type", "P")
    elem_dict.Put(PdfName.S, PdfName(tag_name))

    # Parent references require indirect objects; omit for now to avoid cycles

    page_number = tag_data.get("page")
    if page_number:
        try:
            page = pdf_doc.GetPage(int(page_number))
            elem_dict.Put(PdfName.Pg, page.GetPdfObject())
        except Exception:
            logger.debug("Unable to resolve page reference for %s", tag_name)

    attributes = tag_data.get("attributes") or {}
    add_attributes(elem_dict, attributes, tag_data)

    kids_array = PdfArray()
    elem_dict.Put(PdfName.K, kids_array)

    children = tag_data.get("children") or []
    for child in children:
        child_obj = create_structure_element(pdf_doc, child, elem_dict)
        kids_array.Add(child_obj)

    return elem_dict


def add_attributes(elem_dict: PdfDictionary, attributes: Dict, tag_data: Dict) -> None:
    """Populate accessibility attributes on a structure element."""

    attr_dict = PdfDictionary()
    has_attr = False

    fallback_content = tag_data.get("content")
    actual_text_source = attributes.get("actualText") or fallback_content
    actual_text = _shorten_text(actual_text_source)
    if actual_text:
        attr_dict.Put(PdfName.ActualText, PdfString(actual_text))
        has_attr = True

    alt_text = attributes.get("alt")
    if alt_text:
        elem_dict.Put(PdfName.Alt, PdfString(alt_text))

    title = attributes.get("title")
    if title:
        elem_dict.Put(PdfName.T, PdfString(_shorten_text(title)))
    else:
        tag_type = (tag_data.get("type") or "").upper()
        fallback_title = _shorten_text(fallback_content)
        textual_tags = {
            "P",
            "H1",
            "H2",
            "H3",
            "H4",
            "H5",
            "H6",
            "L",
            "LI",
            "LBL",
            "LBODY",
            "TABLE",
            "TR",
            "TH",
            "TD",
            "SPAN",
            "CAPTION",
            "NOTE",
            "QUOTE",
        }
        if fallback_title and tag_type in textual_tags:
            elem_dict.Put(PdfName.T, PdfString(fallback_title))

    lang = attributes.get("lang")
    if lang:
        elem_dict.Put(PdfName.Lang, PdfString(lang))

    if has_attr:
        elem_dict.Put(PdfName.A, attr_dict)


def build_hierarchy(tags: List[Dict]) -> List[Dict]:
    """Group list items under list containers."""

    structured: List[Dict] = []
    i = 0
    while i < len(tags):
        tag = dict(tags[i])

        if tag.get("type") == "LI":
            list_tag = {
                "type": "L",
                "content": "",
                "page": tag.get("page"),
                "attributes": dict(tag.get("attributes") or {}),
                "children": [],
            }

            while i < len(tags) and tags[i].get("type") == "LI":
                list_tag["children"].append(dict(tags[i]))
                i += 1

            structured.append(list_tag)
        else:
            structured.append(tag)
            i += 1

    return structured


def _shorten_text(text: Optional[str]) -> Optional[str]:
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    first_line = stripped.splitlines()[0]
    collapsed = " ".join(first_line.split())
    return collapsed[:120]


def main():
    parser = argparse.ArgumentParser(description="Inject accessibility tags into a PDF using itextpy")
    parser.add_argument("input_pdf", help="Path to source PDF")
    parser.add_argument("json_tags", help="Path to JSON file containing structure tags")
    parser.add_argument("output_pdf", nargs="?", default=None, help="Optional output PDF. If omitted, updates the source PDF in place.")
    parser.add_argument(
        "--no-backup",
        action="store_true",
        help="Do not keep a .bak backup when updating the source PDF in place",
    )

    args = parser.parse_args()

    output = inject_tags_with_itext(
        args.input_pdf,
        args.json_tags,
        output_pdf=args.output_pdf,
        create_backup=not args.no_backup,
    )

    print(f"Accessibility tags injected into: {output}")


if __name__ == "__main__":
    main()
