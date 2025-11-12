# PDF Accessibility Tagger

Automated PDF accessibility tagging with LLM-powered structure detection and intelligent caching.

## Quick Start

```bash
# Tag any PDF
python auto_tag_pdf.py "path/to/input.pdf" "output_name"
```

**Output:** `output/output_name_<timestamp>.pdf`

## Features

✅ **LLM-Powered Classification** - Uses Google Gemini to identify content types  
✅ **Complete Taxonomy** - 41 tag types across 9 categories  
✅ **Intelligent Cache** - Skips LLM calls when JSON is already cached (PDF hash match)  
✅ **Structure Tree** - Creates proper PDF/UA structure hierarchy  
✅ **Intelligent Cache** - Skips LLM calls when JSON is already cached (PDF hash match)  

## Installation

```bash
pip install -r requirements.txt
```

Create `.env` file:
```
GEMINI_API_KEY=your_key_here
```

## Usage

### Basic Tagging

```bash
python auto_tag_pdf.py "input.pdf" "my_document"
```

Creates:
- `output/my_document_<timestamp>.pdf` – Tagged PDF copy (source PDF left untouched)
- `accessibility_cache/my_document_tags.json` – Hierarchical structure JSON (reused on next run if the PDF hash matches)

### Main Scripts

- **`auto_tag_pdf.py`** – Orchestrates extraction, caching, and tagging
- **`expert_pdf_tagger.py`** – Builds the hierarchical JSON (skips LLM if cache/hash matches)
- **`create_tagged_pdf_itext.py`** – Injects the structure tree into a PDF using itextpy
- **`pdf_structure_taxonomy.py`** – Defines the PDF/UA taxonomy and helper classes

## Tag Structure

The system creates proper PDF accessibility tags:

```
Document (Root)
  ├── P: "FIBER MONTHLY STATEMENT..."
  ├── Table: "Previous Dues / Payments..."
  ├── Table: "This Month's Summary..."
  └── ...
```

Each tag shows:
- **Type**: P, Table, H1, etc.
- **Title**: First 80 chars of content

## Output

Open in Adobe Acrobat Pro → View → Tags to see structure tree.

Tags display with:
- Proper tag names (P, Table, H1, etc.)
- Content descriptions
- Hierarchical structure
- MCID references

## Requirements

- Python 3.8+
- Google Gemini API key
- PyMuPDF, itextpy, pdfplumber, google-generativeai

## Support
For issues or questions, see USAGE_GUIDE.md
