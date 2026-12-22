---
name: study-materials
description: Convert PDFs, lecture slides (PPTX), Word docs (DOCX), EPUBs, videos, or topics into structured study guides, Anki spaced-repetition flashcards, Bloom-graded problem sets with verified solutions, and printable cheat sheets.
---

# Producing High-Impact Study Materials

Use this skill when asked to build study guides, revision notes, flashcards (Anki/Quizlet), practice exams, worksheets, syllabus summaries, or cheat sheets from raw source materials or a curriculum topic.

## Step 1: Ingest & Map All Source Material
- For any PDF, DOCX, PPTX, EPUB, audio lecture, or video recording, call `ingest_source(path=...)` first.
- Inspect `summary`, `structure`, and `text` / `transcript` views via `fetch_artifact_view`. Never invent facts absent from the source; flag missing/unreadable pages honestly.
- Extract a concept dependency map (prerequisites -> core concepts -> formulas/definitions -> edge cases -> applications) before drafting deliverables.

## Step 2: Deliverable Standards
Write deliverables cleanly into `outputs/` (one clear file per artifact):

1. **Structured Study Guide (`outputs/study_guide.md`)**
   - Executive overview & learning objectives.
   - Concept-by-concept breakdown with Intuition, Formal Rule, Worked Example, Common Traps, and Source Citation (`[p.N]`, `[Slide N]`, or `[MM:SS]`).
   - Summary comparison tables for easily confused concepts.
2. **Spaced-Repetition Flashcards (`outputs/flashcards_anki.tsv` + `outputs/flashcards.md`)**
   - Strictly follow **minimum-information principle**: one atomic fact, distinction, or formula per card (no wall-of-text answers).
   - Mix card types: *Definition/Concept*, *Cloze deletion* (`{{c1::...}}`), *Why/Mechanism*, *Contrast* ("X vs Y"), and *Mini-application*.
   - TSV format ready for direct Anki import: `Front<TAB>Back<TAB>Tags` (no unescaped tabs/newlines inside fields).
3. **Graded Practice Set & Verified Answer Key (`outputs/practice_problems.md` & `outputs/solutions.md`)**
   - Span Bloom's taxonomy: Recall (30%), Application (40%), Analysis/Edge-Case/Transfer (30%).
   - Include a clear grading rubric for open-ended questions.
   - **Verify every numeric calculation, code snippet, and MCQ key with `run_python` or `calculate`** before saving. Confirm distractors in MCQs represent plausible misconceptions rather than silly throwaways.
4. **One-Page Cheat Sheet (`outputs/cheat_sheet.md` or printable `outputs/cheat_sheet.html`)**
   - High-density formula sheet, decision trees, and mental checklists formatted for clean printing (optional PDF via `pandoc` if available in `bash`).

## Step 3: Quality Audit
- Before finishing, optionally spawn `spawn_subagent(role="examiner", ...)` or `reviewer` to audit `outputs/solutions.md` and `outputs/flashcards_anki.tsv` for arithmetic slips, ambiguous wording, or unsupported claims.
