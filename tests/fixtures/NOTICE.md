# Test fixtures

Small documents used by the adapter integration tests (`tests/test_cli.py`),
the CLI contract (`tests/cli-contract.json`) and the 4D host fixture.
Except where noted they are copied unmodified from the test corpus of the
pinned upstream source, [`docling.rs` v2.94.2](https://github.com/docling-project/docling.rs/tree/cf57df5ad9855ccbdf16fb08dd0c59858282c712/tests/data)
(MIT License, Copyright (c) 2026 Artem Kustikov and contributors), which in turn
collects them from the docling project's public test data.

| Fixture | Upstream source | Purpose |
| --- | --- | --- |
| `table.pdf` | `tests/data/pdf/sources/2305.03393v1-pg9.pdf` (arXiv 2305.03393, page 9) | Digital PDF with a table: layout + TableFormer |
| `scanned.pdf` | `tests/data/scanned/sources/ocr_test.pdf` | Bitmap-only page: OCR |
| `headers.docx` | `tests/data/docx/sources/unit_test_headers.docx` | Declarative Word input |
| `sheet.xlsx` | `tests/data/xlsx/sources/xlsx_merged_range.xlsx` | Declarative Excel input |
| `slides.pptx` | `tests/data/pptx/sources/powerpoint_sample.pptx` | Declarative PowerPoint input |
| `page.html` | `tests/data/html/sources/unit_test_01.html` | HTML input |
| `speech.wav` | `tests/data/audio/sources/sample_10s_audio-wav.wav` (LibriVox, public domain) | Whisper tiny ASR |
| `encrypted.pdf` | `tests/data/pdf_password/sources/2206.01062_pg3.pdf` (opening password `1234`) | Encrypted input must fail clearly (v1 has no password option) |
| `corrupt.pdf` | written for this repository | Damaged PDF must fail clearly |
| `notes.md` | written for this repository | Markdown input / stdin Text |
