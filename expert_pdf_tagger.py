"""
Expert PDF Accessibility Tagger with Complete PDF/UA Taxonomy
Implements comprehensive structure tag classification and intelligent caching
"""

import os
import json
import hashlib
import logging
from typing import Dict, List, Tuple, Optional, Any, Iterable
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
import uuid
import re
from statistics import median

import pymupdf  # PyMuPDF (fitz)
import pdfplumber
import google.generativeai as genai
from dotenv import load_dotenv

# Import our taxonomy
from pdf_structure_taxonomy import (
    StructureTag, StructureAttributes, TagType, TaxonomyClassifier
)

# Load environment variables
try:
    load_dotenv()
except Exception as e:
    print(f"Warning: Could not load .env file: {e}")

# Configure logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# Cache directory
CACHE_DIR = Path("accessibility_cache")
CACHE_DIR.mkdir(exist_ok=True)


@dataclass
class TextSpan:
    """Represents a span of text with positional information"""
    text: str
    bbox: Tuple[float, float, float, float]
    font: Optional[str] = None
    size: Optional[float] = None
    color: Optional[int] = None
    start: Optional[int] = None
    end: Optional[int] = None
    matrix: Optional[List[float]] = None


@dataclass
class ExtractedElement:
    """Raw extracted element from PDF"""
    content: str
    detected_type: str  # 'paragraph', 'heading', 'table', etc.
    page: int
    bbox: Optional[Tuple[float, float, float, float]] = None
    spans: Optional[List[TextSpan]] = None
    metadata: Optional[Dict] = None


@dataclass
class StructureNode:
    """Hierarchical representation before classification"""
    node_id: str
    node_type: str
    content: str
    page: Optional[int]
    bbox: Optional[Tuple[float, float, float, float]] = None
    spans: List[TextSpan] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    children: List['StructureNode'] = field(default_factory=list)


@dataclass
class ClassifiedElement:
    """Element with PDF/UA structure classification"""
    tag_type: TagType
    content: str
    attributes: StructureAttributes
    page: Optional[int]
    children: List['ClassifiedElement'] = field(default_factory=list)
    bbox: Optional[Tuple[float, float, float, float]] = None
    spans: List[Dict[str, Any]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_structure_tag(self) -> StructureTag:
        """Convert to StructureTag"""
        return StructureTag(
            tag_type=self.tag_type,
            content=self.content,
            attributes=self.attributes,
            page=self.page,
            children=[c.to_structure_tag() for c in (self.children or [])]
        )


def _combine_bbox(spans: Iterable[TextSpan]) -> Optional[Tuple[float, float, float, float]]:
    """Compute bounding box that covers all spans."""
    spans = list(spans)
    if not spans:
        return None
    min_x0 = min(span.bbox[0] for span in spans)
    min_y0 = min(span.bbox[1] for span in spans)
    max_x1 = max(span.bbox[2] for span in spans)
    max_y1 = max(span.bbox[3] for span in spans)
    return (min_x0, min_y0, max_x1, max_y1)


def _span_to_dict(span: TextSpan) -> Dict[str, Any]:
    """Convert TextSpan dataclass to JSON-serializable dict."""
    return {
        "text": span.text,
        "bbox": span.bbox,
        "font": span.font,
        "size": span.size,
        "color": span.color,
        "start": span.start,
        "end": span.end,
        "matrix": span.matrix,
    }


def _spans_to_dict(spans: Optional[List[TextSpan]]) -> List[Dict[str, Any]]:
    """Convert list of spans to list of dicts."""
    if not spans:
        return []
    return [_span_to_dict(span) for span in spans]


def _make_short_title(text: Optional[str], limit: int = 120) -> Optional[str]:
    """Return a normalized, length-limited summary string suitable for tag titles."""
    if not isinstance(text, str):
        return None
    collapsed = " ".join(text.strip().split())
    if not collapsed:
        return None
    return collapsed[:limit]


def _ensure_textual_attributes(
    classified: "ClassifiedElement",
    node: "StructureNode",
    default_lang: str = "en",
) -> None:
    """Guarantee textual structure elements expose succinct names."""
    text_source: Optional[str] = classified.content or node.content
    if not text_source and node.metadata:
        text_source = node.metadata.get("original_text")
    short_title = _make_short_title(text_source)
    if not classified.attributes:
        classified.attributes = StructureAttributes(
            actualText=short_title or text_source or "",
            title=short_title,
            lang=default_lang,
        )
        return
    if not classified.attributes.actualText:
        classified.attributes.actualText = short_title or text_source or ""
    if not classified.attributes.title and short_title:
        classified.attributes.title = short_title
    if not classified.attributes.lang:
        classified.attributes.lang = default_lang


class ExpertTagGenerator:
    """Generate expert-level PDF accessibility tags with optional LLM support"""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "gemini-2.5-flash"):
        self.model_name = model
        self.model = None
        if api_key:
            genai.configure(api_key=api_key)
            self.model = genai.GenerativeModel(model)
        
    def generate_structure_tags(self, element: ExtractedElement) -> ClassifiedElement:
        """Generate complete PDF/UA structure tags for an element"""
        
        # First, classify the tag type
        tag_type = TaxonomyClassifier.classify_content(
            element.content,
            element.metadata.get("context", "") if element.metadata else "",
            element.detected_type
        )
        
        # Generate minimal attributes for succinct tag display
        text_value = (element.content or "").strip()
        short_title = _make_short_title(text_value)
        attributes = StructureAttributes(
            actualText=short_title or text_value,
            lang="en"
        )
        heading_tags = {
            TagType.H1,
            TagType.H2,
            TagType.H3,
            TagType.H4,
            TagType.H5,
            TagType.H6,
        }
        textual_name_tags = {
            TagType.P,
            TagType.LI,
            TagType.CAPTION,
            TagType.NOTE,
            TagType.QUOTE,
            TagType.SPAN,
        }
        if tag_type in heading_tags and short_title:
            attributes.title = short_title
        elif short_title and tag_type in textual_name_tags:
            attributes.title = short_title
        
        # Create classified element
        classified = ClassifiedElement(
            tag_type=tag_type,
            content=element.content,
            attributes=attributes,
            page=element.page,
            children=None
        )
        
        return classified
    
    def _generate_attributes(self, element: ExtractedElement, tag_type: TagType) -> StructureAttributes:
        """Generate PDF/UA attributes using LLM"""
        
        if not self.model:
            return self._default_attributes(element, tag_type)

        # Use LLM to generate descriptive attributes
        prompt = self._create_classification_prompt(element, tag_type)
        
        try:
            response = self.model.generate_content(
                prompt,
                generation_config={
                    "temperature": 0.3,
                    "max_output_tokens": 1024,
                }
            )
            
            if not response.text:
                logger.warning("Empty LLM response, using defaults")
                return self._default_attributes(element, tag_type)
            
            # Parse LLM response
            result_text = response.text.strip()
            
            # Try to extract JSON
            import re
            json_match = re.search(r'\{.*\}', result_text, re.DOTALL)
            if json_match:
                result = json.loads(json_match.group(0))
            else:
                # Try direct parsing
                result = json.loads(result_text)
            
            # Build attributes from LLM response
            return StructureAttributes(
                alt=result.get("alt"),
                lang=result.get("lang", "en"),
                actualText=result.get("actualText") or element.content,
                title=result.get("title"),
                summary=result.get("summary")
            )
            
        except Exception as e:
            logger.warning(f"Error generating attributes: {e}")
            return self._default_attributes(element, tag_type)
    
    def _create_classification_prompt(self, element: ExtractedElement, tag_type: TagType) -> str:
        """Create prompt for LLM classification with full PDF/UA taxonomy"""
        
        # Get all available tag types from taxonomy
        all_tag_types = [tag.value for tag in TagType]
        tag_types_description = "\n".join([f"- {tag}" for tag in sorted(all_tag_types)])
        
        prompt = f"""You are a PDF accessibility expert specializing in WCAG 2.1 AA and PDF/UA compliance.

Analyze the PDF content and classify it using the comprehensive PDF/UA structure taxonomy.

AVAILABLE PDF/UA TAG TYPES:
{tag_types_description}

CURRENT TAG TYPE: {tag_type.value}
CONTENT: {element.content[:500]}

DETECTED TYPE: {element.detected_type}

CLASSIFICATION INSTRUCTIONS:
1. For TAG TYPE "Title": Use when content is a document title, section title, or standalone title element
2. For TAG TYPES "H1-H6": Use for headings with appropriate hierarchy level
3. For TAG TYPE "H": Generic heading without specific level
4. For TAG TYPE "P": Use for paragraphs and body text
5. For TAG TYPE "Figure": Use for images, charts, diagrams with captions
6. For TAG TYPE "Caption": Use for descriptive text below figures/tables
7. For TAG TYPE "Formula": Use for mathematical equations
8. For TAG TYPE "Table": Use for tabular data structures
9. For TAG TYPE "L" and "LI": Use for lists and list items
10. For TAG TYPE "Quote": Use for quoted text
11. For TAG TYPE "Note": Use for notes, callouts, annotations
12. For TAG TYPE "Link": Use for hyperlinks
13. For TAG TYPE "TOC": Use for table of contents
14. For TAG TYPE "TOCI": Use for table of contents items

Generate a JSON object with these accessibility attributes:
- "actualText": "Full text as it appears for screen readers" (REQUIRED)
- "lang": "Language code (default: en)" (REQUIRED)
- "title": "Short descriptive title of the element"
- "summary": "Detailed summary explaining the purpose and meaning of this content"
- "alt": "Alternative text description (for figures, tables, formulas)"

IMPORTANT:
- Title elements: Use descriptive, concise titles that identify the purpose
- Headings: Preserve the heading level from DETECTED_TYPE if specified (h1, h2, etc.)
- Tables: Provide detailed alt text describing the table structure
- Figures: Provide descriptive alt text of visual content
- Ensure all text is accessible and meaningful for screen readers

Return ONLY valid JSON, no explanations, no markdown code blocks, just the JSON object:
"""
        return prompt
    
    def _default_attributes(self, element: ExtractedElement, tag_type: TagType) -> StructureAttributes:
        """Create default attributes when LLM fails"""
        return StructureAttributes(
            actualText=element.content,
            lang="en"
        )


class IntelligentCache:
    """Advanced caching with similarity detection"""
    
    def __init__(self, cache_dir: Path = CACHE_DIR):
        self.cache_dir = cache_dir
        self.cache_dir.mkdir(exist_ok=True)
        self.cache_index_file = cache_dir / "cache_index.json"
        self.index = self._load_index()
        
    def _load_index(self) -> Dict:
        """Load cache index"""
        if self.cache_index_file.exists():
            with open(self.cache_index_file, 'r') as f:
                return json.load(f)
        return {}
    
    def _save_index(self):
        """Save cache index"""
        with open(self.cache_index_file, 'w') as f:
            json.dump(self.index, f, indent=2)
    
    def get_cache_key(self, content: str, tag_type: TagType, page: int = None) -> str:
        """Generate cache key from content and type"""
        # Create a normalized key
        normalized_content = content.lower().strip()[:200]  # First 200 chars
        key_data = f"{normalized_content}::{tag_type.value}"
        if page:
            key_data += f"::page{page}"
        return hashlib.sha256(key_data.encode()).hexdigest()
    
    def get(self, cache_key: str) -> Optional[Dict]:
        """Get from cache"""
        if cache_key in self.index:
            cache_file = self.cache_dir / f"{cache_key}.json"
            if cache_file.exists():
                logger.info(f"Cache hit: {cache_key[:16]}...")
                with open(cache_file, 'r') as f:
                    return json.load(f)
        return None
    
    def set(self, cache_key: str, data: Any):
        """Save to cache"""
        cache_file = self.cache_dir / f"{cache_key}.json"
        
        # Convert to JSON-serializable format
        serializable_data = self._make_serializable(data)
        
        with open(cache_file, 'w') as f:
            json.dump(serializable_data, f, indent=2)
        
        self.index[cache_key] = {
            "created": datetime.now().isoformat(),
            "tag_type": serializable_data.get("tag_type", "unknown")
        }
        self._save_index()
        
        logger.info(f"Cached: {cache_key[:16]}...")
    
    def _make_serializable(self, obj: Any) -> Any:
        """Convert object to JSON-serializable format"""
        if isinstance(obj, TagType):
            return obj.value
        elif isinstance(obj, dict):
            return {k: self._make_serializable(v) for k, v in obj.items()}
        elif isinstance(obj, list):
            return [self._make_serializable(item) for item in obj]
        elif hasattr(obj, '__dict__'):
            # Handle dataclass
            result = {}
            for key, value in obj.__dict__.items():
                result[key] = self._make_serializable(value)
            return result
        else:
            return obj


class ExpertPDFTagger:
    """Expert PDF tagger with complete PDF/UA structure taxonomy"""
    
    def __init__(self, api_key: Optional[str] = None, model: str = "minimal"):
        self.tag_generator = ExpertTagGenerator(api_key, model)
        self.cache = IntelligentCache()
        
    def extract_and_classify(self, pdf_path: str, cache_key: Optional[str] = None) -> ClassifiedElement:
        """Extract hierarchical structure and classify into PDF/UA taxonomy"""
        logger.info(f"Extracting structure tree: {pdf_path}")
        
        structure_root = self._build_structure_tree(pdf_path)
        logger.info("Classifying structure tree with PDF/UA taxonomy")
        classified_root = self._classify_structure_node(structure_root)
        return classified_root
    
    def _build_structure_tree(self, pdf_path: str) -> StructureNode:
        """Create a hierarchical structure tree from PDF content."""
        doc = pymupdf.open(pdf_path)
        plumber_doc = pdfplumber.open(pdf_path)
        root = StructureNode(
            node_id=self._make_node_id(),
            node_type="document",
            content="",
            page=None,
            metadata={"role": "Document"}
        )
        
        try:
            for page_index in range(doc.page_count):
                page_number = page_index + 1
                page = doc[page_index]
                plumber_page = plumber_doc.pages[page_index]
                logger.info(f"Analyzing layout for page {page_number}")
                page_node = StructureNode(
                    node_id=self._make_node_id(),
                    node_type="page",
                    content=f"Page {page_number}",
                    page=page_number,
                    metadata={"role": "Sect", "page_number": page_number}
                )
                root.children.append(page_node)
                
                block_items = self._extract_page_blocks(page, plumber_page, page_number)
                self._assemble_page_hierarchy(page_node, block_items)
        finally:
            plumber_doc.close()
            doc.close()
        
        return root
    
    def _make_node_id(self) -> str:
        return f"node-{uuid.uuid4().hex}"
    
    def _extract_page_blocks(self, page, plumber_page, page_number: int, recognized_tables: Optional[List[Dict[str, Any]]] = None) -> List[Dict[str, Any]]:
        """Extract text blocks with spans and classify their roles."""
        raw_dict = page.get_text("rawdict")
        logger.info("Page %s rawdict keys: %s", page_number, list(raw_dict.keys()) if raw_dict else None)
        if not raw_dict:
            return []
        
        blocks_data: List[Dict[str, Any]] = []
        font_sizes: List[float] = []
        
        for block in raw_dict.get("blocks", []):
            logger.info("Processing block with type=%s", block.get("type"))
            if block.get("type") != 0:
                continue  # skip non-text blocks
            
            block_spans: List[TextSpan] = []
            text_fragments: List[str] = []
            char_offset = 0
            
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    text_value = span.get("text")
                    if text_value is None:
                        chars = span.get("chars") or []
                        text_value = "".join(ch.get("c", "") for ch in chars)
                    logger.info("Span text=%r", text_value)
                    text = text_value or ""
                    if not text:
                        char_offset += len(text)
                        continue
                    
                    bbox = tuple(span.get("bbox", [0, 0, 0, 0]))
                    size = span.get("size")
                    font = span.get("font")
                    color = span.get("color")
                    matrix = span.get("matrix")
                    
                    text_span = TextSpan(
                        text=text,
                        bbox=bbox,
                        font=font,
                        size=size,
                        color=color,
                        start=char_offset,
                        end=char_offset + len(text),
                        matrix=list(matrix) if matrix is not None else None
                    )
                    block_spans.append(text_span)
                    text_fragments.append(text)
                    char_offset += len(text)
                    
                    if size:
                        font_sizes.append(size)
            
            if not block_spans:
                continue
            
            original_text = "".join(text_fragments)
            logger.info("Detected raw block text: %r", original_text)
            normalized_text = self._normalize_text(original_text)
            bbox = _combine_bbox(block_spans)
            
            blocks_data.append({
                "page": page_number,
                "original_text": original_text,
                "text": normalized_text,
                "spans": block_spans,
                "bbox": bbox,
            })
        
        if not blocks_data:
            blocks_data = []
        
        body_font_size = median(font_sizes) if font_sizes else None
        
        for item in blocks_data:
            classification = self._classify_block(
                item["text"],
                item["original_text"],
                item["spans"],
                body_font_size
            )
            item.update(classification)
        
        blocks_data = [item for item in blocks_data if item.get("node_type") != "artifact"]
        
        table_items = self._extract_tables(plumber_page, page_number)
        figure_items = self._extract_figures(page, page_number)
        
        all_items = blocks_data + table_items + figure_items
        all_items.sort(key=lambda item: (item.get("bbox")[1] if item.get("bbox") else float("inf"), item.get("bbox")[0] if item.get("bbox") else float("inf")))
        return all_items

    def _extract_tables(self, plumber_page, page_number: int) -> List[Dict[str, Any]]:
        tables_data: List[Dict[str, Any]] = []
        try:
            tables = plumber_page.find_tables()
        except Exception as exc:
            logger.debug("Failed to detect tables on page %s: %s", page_number, exc)
            return tables_data
        
        for table_index, table in enumerate(tables):
            try:
                extracted_rows = table.extract()
            except Exception:
                extracted_rows = []
            cells = getattr(table, "cells", [])
            bbox = None
            if cells:
                xs0 = [cell[0] for cell in cells]
                ys0 = [cell[1] for cell in cells]
                xs1 = [cell[2] for cell in cells]
                ys1 = [cell[3] for cell in cells]
                bbox = (min(xs0), min(ys0), max(xs1), max(ys1))
            table_rows: List[List[Dict[str, Any]]] = []
            paragraph_items: List[Dict[str, Any]] = []
            for row_index, row in enumerate(extracted_rows):
                row_cells: List[Dict[str, Any]] = []
                text_cell_count = 0
                for col_index, cell_text in enumerate(row):
                    text_value = cell_text.strip() if cell_text else ""
                    if text_value:
                        text_cell_count += 1
                    row_cells.append({
                        "text": text_value,
                        "row": row_index,
                        "col": col_index,
                        "bbox": None,
                    })
                if text_cell_count <= 1:
                    for cell in row_cells:
                        cell_text = cell.get("text", "")
                        if not cell_text:
                            continue
                        for line in cell_text.splitlines():
                            stripped = line.strip()
                            if stripped:
                                paragraph_items.append({
                                    "page": page_number,
                                    "original_text": stripped,
                                    "text": stripped,
                                    "spans": [],
                                    "bbox": bbox,
                                    "node_type": "paragraph",
                                    "metadata": {"node_type": "paragraph"}
                                })
                else:
                    table_rows.append(row_cells)

            if paragraph_items:
                tables_data.extend(paragraph_items)
            if not table_rows:
                continue

            tables_data.append({
                "page": page_number,
                "original_text": "",
                "text": "",
                "spans": [],
                "bbox": bbox,
                "node_type": "table",
                "metadata": {
                    "table_rows": table_rows,
                    "has_header": bool(table_rows and all(cell["text"] for cell in table_rows[0])),
                    "table_index": table_index,
                },
            })
        return tables_data

    def _extract_figures(self, page, page_number: int) -> List[Dict[str, Any]]:
        figures: List[Dict[str, Any]] = []
        try:
            images = page.get_images(full=True)
        except Exception:
            images = []
        for image in images:
            xref = image[0]
            rects = page.get_image_rects(xref)
            for rect in rects:
                bbox = (rect.x0, rect.y0, rect.x1, rect.y1)
                figures.append({
                    "page": page_number,
                    "original_text": "",
                    "text": "",
                    "spans": [],
                    "bbox": bbox,
                    "node_type": "figure",
                    "metadata": {
                        "xref": xref,
                    },
                })
        return figures
    
    def _classify_block(
        self,
        text: str,
        original_text: str,
        spans: List[TextSpan],
        body_font_size: Optional[float],
    ) -> Dict[str, Any]:
        """Determine structural type for a block."""
        clean_text = text.strip()
        metadata: Dict[str, Any] = {
            "original_text": original_text,
            "average_font_size": None,
            "max_font_size": None,
            "min_font_size": None,
        }
        
        if not clean_text:
            return {"node_type": "artifact", "metadata": metadata}
        
        sizes = [span.size for span in spans if span.size]
        avg_size = sum(sizes) / len(sizes) if sizes else None
        max_size = max(sizes) if sizes else None
        min_size = min(sizes) if sizes else None
        metadata["average_font_size"] = avg_size
        metadata["max_font_size"] = max_size
        metadata["min_font_size"] = min_size
        
        is_list_item, list_text = self._detect_list_item(clean_text)
        if is_list_item:
            metadata["clean_text"] = list_text
            return {"node_type": "list_item", "metadata": metadata, "text": list_text}
        
        list_items = self._detect_list_group(clean_text, spans)
        if list_items:
            metadata["list_items"] = list_items["items"]
            metadata["list_lead"] = list_items["lead"]
            metadata["original_text"] = original_text
            return {"node_type": "list", "metadata": metadata}
        
        size_ratio = 1.0
        if avg_size and body_font_size and body_font_size > 0:
            size_ratio = avg_size / body_font_size
        
        heading_level = None
        if size_ratio >= 1.6:
            heading_level = 1
        elif size_ratio >= 1.35:
            heading_level = 2
        elif size_ratio >= 1.2:
            heading_level = 3
        elif len(clean_text) <= 60 and clean_text.isupper():
            heading_level = 2
        
        if heading_level:
            metadata["level"] = heading_level
            return {"node_type": f"heading{heading_level}", "metadata": metadata}
        
        metadata["level"] = None
        return {"node_type": "paragraph", "metadata": metadata}
    
    def _detect_list_item(self, text: str) -> Tuple[bool, str]:
        bullet_chars = ['•', '▪', '▫', '‣', '⁃', '◦', '○', '●', '\u2022', '-', '–', '*']
        stripped = text.lstrip()
        
        if not stripped:
            return False, text
        
        first_char = stripped[0]
        if first_char in bullet_chars:
            return True, stripped[1:].strip()
        
        import re
        if re.match(r'^(\d+[\.\)]|[a-zA-Z][\.\)]|[ivxlcdmIVXLCDM]+[\.\)])\s+', stripped):
            cleaned = re.sub(r'^(\d+[\.\)]|[a-zA-Z][\.\)]|[ivxlcdmIVXLCDM]+[\.\)])\s+', '', stripped)
            return True, cleaned.strip()
        
        return False, text
    
    def _detect_list_group(self, text: str, spans: List[TextSpan]) -> Optional[Dict[str, Any]]:
        bullet_pattern = re.compile(r'\u2022|•|\t•')
        if not bullet_pattern.search(text):
            return None
        raw_parts = bullet_pattern.split(text)
        if len(raw_parts) <= 1:
            return None
        lead = raw_parts[0].strip()
        items = [part.strip() for part in raw_parts[1:] if part.strip()]
        if not items:
            return None
        return {"lead": lead, "items": items}
    
    def _normalize_text(self, text: str) -> str:
        if not text:
            return ""
        return " ".join(text.replace("\r", " ").replace("\n", " ").split())
    
    def _assemble_page_hierarchy(self, page_node: StructureNode, block_items: List[Dict[str, Any]]):
        """Attach classified blocks to the page node with hierarchical grouping."""
        if not block_items:
            logger.info("No block items detected for page %s", page_node.page)
            return
        logger.info("Page %s: assembling %d block items", page_node.page, len(block_items))
        heading_stack: List[Tuple[int, StructureNode]] = []
        
        for item in block_items:
            node_type = item.get("node_type", "paragraph")
            text = item.get("text", "")
            logger.info("Block node_type=%s text_preview=%s", node_type, text[:80])
            metadata = item.get("metadata", {}).copy()
            metadata.setdefault("node_type", node_type)
            spans = item.get("spans") or []
            bbox = item.get("bbox")
            page_number = item.get("page")
            
            node = StructureNode(
                node_id=self._make_node_id(),
                node_type=node_type,
                content=text,
                page=page_number,
                bbox=bbox,
                spans=spans,
                metadata=metadata
            )
            
            if node_type.startswith("heading"):
                level = metadata.get("level") or 1
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                parent = heading_stack[-1][1] if heading_stack else page_node
                parent.children.append(node)
                heading_stack.append((level, node))
                continue
            
            if node_type == "list":
                lead_text = metadata.get("list_lead")
                list_items = metadata.get("list_items") or []
                parent = heading_stack[-1][1] if heading_stack else page_node
                if lead_text:
                    lead_node = StructureNode(
                        node_id=self._make_node_id(),
                        node_type="paragraph",
                        content=lead_text,
                        page=page_number,
                        bbox=bbox,
                        spans=[],
                        metadata={"node_type": "paragraph"}
                    )
                    parent.children.append(lead_node)
                list_metadata: Dict[str, Any] = {"role": "L"}
                if lead_text:
                    list_metadata["lead_text"] = lead_text
                if list_items:
                    list_metadata["items_preview"] = list_items[:3]
                list_node = StructureNode(
                    node_id=self._make_node_id(),
                    node_type="list",
                    content="",
                    page=page_number,
                    bbox=bbox,
                    spans=[],
                    metadata=list_metadata
                )
                for li_text in list_items:
                    li_node = StructureNode(
                        node_id=self._make_node_id(),
                        node_type="list_item",
                        content=li_text,
                        page=page_number,
                        bbox=bbox,
                        spans=[],
                        metadata={"node_type": "list_item"}
                    )
                    list_node.children.append(li_node)
                parent.children.append(list_node)
                continue
            
            if node_type == "table":
                parent = heading_stack[-1][1] if heading_stack else page_node
                parent.children.append(node)
                continue
            
            if node_type == "figure":
                parent = heading_stack[-1][1] if heading_stack else page_node
                parent.children.append(node)
                continue
            
            # default paragraphs or other text belong to current heading context
            parent = heading_stack[-1][1] if heading_stack else page_node
            parent.children.append(node)
    
    def _classify_structure_node(self, node: StructureNode) -> ClassifiedElement:
        """Recursively classify structure nodes into PDF/UA tags."""
        tag_type = self._map_node_type_to_tag(node)
        children = [self._classify_structure_node(child) for child in node.children]
        metadata = {"node_type": node.node_type}
        if node.metadata:
            metadata.update(node.metadata)
        
        spans_dict = _spans_to_dict(node.spans)
        bbox = node.bbox
        
        textual_tags = {
            TagType.P,
            TagType.H1,
            TagType.H2,
            TagType.H3,
            TagType.H4,
            TagType.H5,
            TagType.H6,
            TagType.LI,
            TagType.CAPTION,
            TagType.NOTE,
            TagType.QUOTE,
            TagType.SPAN,
        }
        
        if node.node_type == "table":
            table_info = node.metadata.get("table_rows", [])
            has_header = node.metadata.get("has_header", False)
            table_element = ClassifiedElement(
                tag_type=TagType.TABLE,
                content="",
                attributes=None,
                page=node.page,
                children=[],
                bbox=node.bbox,
                spans=[],
                metadata=metadata
            )
            table_title: Optional[str] = None
            if table_info:
                header_cells = [
                    (cell.get("text") or "").strip()
                    for cell in table_info[0]
                    if cell.get("text")
                ]
                table_title = _make_short_title(", ".join([val for val in header_cells if val]))
            if not table_title and node.metadata.get("table_index") is not None:
                index = node.metadata.get("table_index")
                table_title = _make_short_title(f"Table {index + 1}") if isinstance(index, int) else None
            if table_title:
                table_element.attributes = StructureAttributes(
                    actualText=table_title,
                    title=table_title,
                    lang="en"
                )
            else:
                table_element.attributes = StructureAttributes(
                    actualText="Table",
                    title="Table",
                    lang="en"
                )
            for row_index, row_cells in enumerate(table_info):
                tr_element = ClassifiedElement(
                    tag_type=TagType.TR,
                    content="",
                    attributes=None,
                    page=node.page,
                    children=[],
                    bbox=node.bbox,
                    spans=[],
                    metadata={"row_index": row_index}
                )
                row_values = [
                    (cell.get("text") or "").strip()
                    for cell in row_cells
                    if cell.get("text")
                ]
                row_label_parts: List[str] = []
                if row_values:
                    row_label_parts.append(", ".join(row_values))
                row_base = f"Row {row_index + 1}"
                row_title = _make_short_title(f"{row_base}: {row_label_parts[0]}" if row_label_parts else row_base)
                tr_element.attributes = StructureAttributes(
                    actualText=row_title or row_base,
                    title=row_title or row_base,
                    lang="en"
                )
                for cell_index, cell in enumerate(row_cells):
                    cell_text = cell.get("text", "")
                    cell_bbox = cell.get("bbox")
                    cell_tag = TagType.TH if has_header and row_index == 0 else TagType.TD
                    cell_element = ClassifiedElement(
                        tag_type=cell_tag,
                        content=cell_text,
                        attributes=StructureAttributes(
                            actualText=cell_text or "",
                            lang="en",
                            summary=None,
                            alt=None,
                            title=None,
                        ),
                        page=node.page,
                        children=[],
                        bbox=cell_bbox,
                        spans=[],
                        metadata={"row_index": row_index, "col_index": cell_index}
                    )
                    cell_title = _make_short_title(cell_text) or _make_short_title(cell_tag.value)
                    if cell_title:
                        cell_element.attributes.actualText = cell_title
                        cell_element.attributes.title = cell_title
                    split_lines = [line.strip() for line in cell_text.splitlines() if line.strip()]
                    if len(split_lines) > 1:
                        paragraph_children: List[ClassifiedElement] = []
                        for line in split_lines:
                            short_line = _make_short_title(line) or line
                            paragraph_children.append(
                                ClassifiedElement(
                                    tag_type=TagType.P,
                                    content=line,
                                    attributes=StructureAttributes(
                                        actualText=short_line,
                                        lang="en",
                                        title=short_line
                                    ),
                                    page=node.page,
                                    children=[],
                                    bbox=cell_bbox,
                                    spans=[],
                                    metadata={"row_index": row_index, "col_index": cell_index}
                                )
                            )
                        cell_element.children = paragraph_children
                    tr_element.children.append(cell_element)
                table_element.children.append(tr_element)
            return table_element
        
        if node.node_type == "figure":
            figure_element = ClassifiedElement(
                tag_type=TagType.FIGURE,
                content="",
                attributes=StructureAttributes(
                    alt="Figure",
                    actualText="Figure",
                    lang="en"
                ),
                page=node.page,
                children=[],
                bbox=node.bbox,
                spans=[],
                metadata=metadata
            )
            return figure_element
        
        if node.node_type == "list":
            list_element = ClassifiedElement(
                tag_type=TagType.L,
                content="",
                attributes=None,
                page=node.page,
                children=[],
                bbox=node.bbox,
                spans=[],
                metadata=metadata
            )
            for child in node.children:
                list_element.children.append(self._classify_structure_node(child))
            preview_source = metadata.get("lead_text")
            if not preview_source:
                preview_items = metadata.get("items_preview") or []
                if preview_items:
                    preview_source = ", ".join(preview_items)
            if not preview_source:
                child_texts = [child.content for child in list_element.children if child.content]
                if child_texts:
                    preview_source = ", ".join(child_texts[:3])
            if not preview_source:
                preview_source = "List"
            short_preview = _make_short_title(preview_source) or preview_source
            list_element.attributes = StructureAttributes(
                actualText=short_preview,
                title=short_preview,
                lang="en"
            )
            return list_element
        
        classified: ClassifiedElement
        if tag_type in textual_tags and node.content:
            extracted = ExtractedElement(
                content=node.content,
                detected_type=node.node_type,
                page=node.page,
                bbox=node.bbox,
                spans=node.spans,
                metadata=node.metadata
            )
            cache_key = self.cache.get_cache_key(extracted.content, tag_type, extracted.page)
            cached = self.cache.get(cache_key)
            if cached:
                attributes = StructureAttributes(**cached["attributes"]) if cached.get("attributes") else None
                classified = ClassifiedElement(
                    tag_type=TagType(cached["tag_type"]),
                    content=cached.get("content", ""),
                    attributes=attributes,
                    page=cached.get("page"),
                    children=[],
                    bbox=tuple(cached.get("bbox")) if cached.get("bbox") else None,
                    spans=cached.get("spans") or [],
                    metadata=cached.get("metadata") or {}
                )
                _ensure_textual_attributes(classified, node)
                self._cache_classification(cache_key, classified)
            else:
                classified = self.tag_generator.generate_structure_tags(extracted)
                classified.bbox = bbox
                classified.spans = spans_dict
                classified.metadata = metadata
                _ensure_textual_attributes(classified, node)
                self._cache_classification(cache_key, classified)
        else:
            attributes = None
            if node.content and tag_type not in {TagType.DOCUMENT, TagType.SECT, TagType.DIV, TagType.L, TagType.PART}:
                short_content = _make_short_title(node.content) or node.content
                attributes = StructureAttributes(
                    actualText=short_content,
                    lang="en",
                    title=short_content
                )
            classified = ClassifiedElement(
                tag_type=tag_type,
                content=node.content or "",
                attributes=attributes,
                page=node.page,
                children=[],
                bbox=bbox,
                spans=spans_dict,
                metadata=metadata
            )
        
        classified.children = children
        if not classified.metadata:
            classified.metadata = metadata
        return classified
    
    def _cache_classification(self, cache_key: str, classified: ClassifiedElement):
        """Store textual classification output for reuse."""
        payload = {
            "tag_type": classified.tag_type.value,
            "content": classified.content,
            "page": classified.page,
            "attributes": classified.attributes.to_dict() if classified.attributes else None,
            "bbox": classified.bbox,
            "spans": classified.spans,
            "metadata": classified.metadata,
        }
        self.cache.set(cache_key, payload)
    
    def _map_node_type_to_tag(self, node: StructureNode) -> TagType:
        mapping = {
            "document": TagType.DOCUMENT,
            "page": TagType.SECT,
            "section": TagType.SECT,
            "div": TagType.DIV,
            "heading1": TagType.H1,
            "heading2": TagType.H2,
            "heading3": TagType.H3,
            "heading4": TagType.H4,
            "heading5": TagType.H5,
            "heading6": TagType.H6,
            "paragraph": TagType.P,
            "list": TagType.L,
            "list_item": TagType.LI,
            "table": TagType.TABLE,
            "table_row": TagType.TR,
            "table_header": TagType.TH,
            "table_cell": TagType.TD,
            "caption": TagType.CAPTION,
            "table": TagType.TABLE,
            "figure": TagType.FIGURE,
            "list": TagType.L,
        }
        if node.node_type in mapping:
            return mapping[node.node_type]
        return TagType.P if node.content else TagType.SPAN
    
    def save_tags_json(self, root: ClassifiedElement, json_path: str, pdf_path: str, pdf_hash: Optional[str] = None):
        """Persist hierarchical structure tags (with spans and metadata) to JSON."""
        tags_data = {
            "document": {
                "version": "1.0",
                "created": datetime.now().isoformat(),
                "structure_tree": self._classified_to_dict(root)
            },
            "source": {
                "pdf_path": str(pdf_path),
                "pdf_hash": pdf_hash,
            },
        }
        
        with open(json_path, 'w', encoding='utf-8') as f:
            json.dump(tags_data, f, indent=2)
        
        logger.info(f"Saved hierarchical structure tree to {json_path}")
    
    def _classified_to_dict(self, element: ClassifiedElement) -> Dict[str, Any]:
        result: Dict[str, Any] = {
            "type": element.tag_type.value if isinstance(element.tag_type, TagType) else str(element.tag_type),
            "content": element.content,
            "page": element.page,
            "bbox": element.bbox,
            "spans": element.spans,
            "metadata": element.metadata or {},
        }
        if element.attributes:
            result["attributes"] = element.attributes.to_dict()
        if element.children:
            result["children"] = [self._classified_to_dict(child) for child in element.children]
        else:
            result["children"] = []
        return result


def compute_pdf_hash(pdf_path: str, chunk_size: int = 8192) -> Optional[str]:
    """Return MD5 hash of the PDF (used to validate cache)."""
    digest = hashlib.md5()
    try:
        with open(pdf_path, "rb") as f:
            while True:
                chunk = f.read(chunk_size)
                if not chunk:
                    break
                digest.update(chunk)
        return digest.hexdigest()
    except OSError as exc:
        logger.warning("Unable to compute hash for %s: %s", pdf_path, exc)
        return None


def main():
    """Main entry point"""
    import argparse
    
    parser = argparse.ArgumentParser(description="Expert PDF Accessibility Tagger")
    parser.add_argument("input_pdf", help="Input PDF file")
    parser.add_argument("output_name", help="Output PDF name (without .pdf)")
    parser.add_argument("--api-key", default=os.getenv("GEMINI_API_KEY"), 
                       help="Gemini API key")
    parser.add_argument("--model", default="gemini-2.5-flash", 
                       help="Model name")
    
    args = parser.parse_args()
    json_output = Path("accessibility_cache") / f"{args.output_name}_tags.json"
    pdf_hash = compute_pdf_hash(args.input_pdf)

    if json_output.exists():
        with open(json_output, "r", encoding="utf-8") as f:
            cached_data = json.load(f)
        cached_source = cached_data.get("source") or {}
        cached_hash = cached_source.get("pdf_hash")

        if cached_hash and pdf_hash and cached_hash == pdf_hash:
            logger.info("Found matching cached accessibility JSON. Skipping extraction/classification.")
            return

        if cached_hash and pdf_hash and cached_hash != pdf_hash:
            logger.info("Cached JSON hash mismatch. Regenerating accessibility data.")
        else:
            logger.info("Cached JSON missing hash metadata. Assuming match and updating cache.")
            cached_source["pdf_path"] = str(args.input_pdf)
            cached_source["pdf_hash"] = pdf_hash
            cached_data["source"] = cached_source
            with open(json_output, "w", encoding="utf-8") as f:
                json.dump(cached_data, f, indent=2)
            return
    
    if not args.api_key:
        logger.error("No API key provided")
        return
    
    # Initialize tagger
    tagger = ExpertPDFTagger(args.api_key, args.model)
    
    # Extract and classify
    root_element = tagger.extract_and_classify(args.input_pdf)
    
    # Persist JSON structure for downstream tagging workflow
    tagger.save_tags_json(root_element, str(json_output), args.input_pdf, pdf_hash)
    logger.info(f"Done! Saved hierarchical tags JSON to {json_output}")


if __name__ == "__main__":
    main()

