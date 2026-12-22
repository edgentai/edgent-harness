---
name: explaining
description: Cognitive-load-aware explanations for complex topics: intuition first, concrete worked examples, verified math/code, visual diagrams, misconception traps, and comprehension checks.
---

# Explaining Complex Concepts Clearly

Use this skill whenever the user asks you to explain, teach, simplify, or break down a concept, paper, algorithm, formula, or system.

## Core Pedagogical Sequence
1. **Calibrate to the learner**: Match vocabulary and math rigor to the learner's stated level (beginner, undergrad, practitioner, interview prep). When unspecified, lead with an accessible intuition and follow with technical precision.
2. **Concrete anchor before abstraction**: Start with a tangible 2-3 sentence real-world mental model or motivating problem BEFORE introducing formal notation or definitions.
3. **Chunk into digestible layers**: Limit each section to one core idea. Build progressively:
   - *Intuition*: what problem does this solve and why does it work?
   - *Mechanism*: step-by-step walkthrough with a concrete small worked example (real numbers or a tiny trace).
   - *Formal definition / equation / code*: map every symbol back to the intuition.
   - *Common misconceptions*: explicitly name 2-3 traps learners fall into and contrast wrong vs. right reasoning.
   - *Self-check*: end with 1-2 short recall or application questions (hide answers or place them below a clear separator so the learner can think first).

## Verification & Visuals (Non-Negotiable)
- **Never do mental arithmetic or hand-trace nontrivial code**: verify every numerical example, complexity bound, probability, or formula step with `calculate` or `run_python`.
- **Use visuals when spatial/structural**:
  - For flow, architecture, or state diagrams: include clean Mermaid or ASCII diagrams.
  - For mathematical plots, geometric intuition, or data distributions: render a crisp labeled figure with `run_python` (e.g. matplotlib/SVG/PNG) into `outputs/`, then inspect it with `read_file` to verify labels never overlap before presenting it.
- **Ground in primary sources**: if the learner supplied a PDF, slide deck, or lecture video, call `ingest_source` first and cite exact pages (`[p.N]`), slides (`[Slide N]`), or timestamps (`[MM:SS]`).

## Output Discipline
- Use clear visual hierarchy (short paragraphs, numbered steps, comparison tables where contrasting two concepts).
- Avoid hand-wavy filler ("simply", "obviously", "it is trivial to see"). If a step needs justification, give it in one sentence.
- Offer a concrete next move at the end: e.g., practice problems, a Socratic walkthrough, flashcards, or a visual cheat sheet.
