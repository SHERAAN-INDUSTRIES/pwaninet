"""
Lightweight academic element classification (RAG-I01).

Heuristic, conservative classifiers that upgrade generic paragraph/heading
blocks into typed academic elements (equations, lists, captions, theorem
blocks, footnotes). Classification is *flagging only* — it never fabricates
content; uncertain regions are marked ``ElementType.UNKNOWN`` with an
explicit uncertainty note rather than guessed.
"""

import re
from typing import Optional

from .types import ElementType

# Display/inline math signals. Conservative: requires explicit math markup
# or dense symbolic content, not merely the presence of a single symbol.
_LATEX_RE = re.compile(
    r'\$\$|\\\[|\\\(|\\frac|\\sum|\\int|\\prod|\\lim|\\sqrt|\\alpha|\\beta|'
    r'\\times|\\div|\\pm|\\leq|\\geq|\\neq|\\infty|\\partial|\\nabla|'
    r'\\begin\{|\\end\{|\\mathbb|\\mathcal'
)
_SYMBOL_DENSE_RE = re.compile(r'[=+\-*/^{}()\[\]|<>≤≥≈∑∫√∞±×÷∂∇]')
_FIGURE_CAPTION_RE = re.compile(
    r'^\s*(figure|fig\.?|table|listing|algorithm)\s+\d+', re.IGNORECASE)
_FOOTNOTE_RE = re.compile(r'^\s*(\*|†|‡|\[\d+\]|footnote)\b')
_LIST_MARKER_RE = re.compile(r'^\s*(?:[-*•▪◦]|\d+[.)]|[a-zA-Z][.)])\s+\S')
_ACADEMIC_BLOCK_RE = re.compile(
    r'^\s*(definition|theorem|lemma|corollary|proposition|proof|example|'
    r'exercise|question|remark|axiom|conjecture|derivation)\b[:\s]',
    re.IGNORECASE)
_DERIVATION_RE = re.compile(r'^\s*(derivation|deriving|it follows that|'
                            r'step\s*\d+|∴|⇒|⟹)\b', re.IGNORECASE)


def classify_element_text(text: str, base_type: ElementType,
                           metadata: Optional[dict] = None) -> ElementType:
    """
    Upgrade ``base_type`` to a more specific academic element type when the
    text carries unambiguous structural signals. Returns the base type when
    nothing confident is detected — never guesses.
    """
    if not text:
        return base_type
    stripped = text.strip()
    first_line = stripped.split('\n', 1)[0]

    if _FIGURE_CAPTION_RE.match(first_line):
        return ElementType.CAPTION
    if _FOOTNOTE_RE.match(first_line):
        return ElementType.FOOTNOTE
    if base_type == ElementType.HEADING:
        return base_type
    if _ACADEMIC_BLOCK_RE.match(first_line):
        keyword = first_line.split()[0].lower().rstrip(':')
        mapping = {
            'definition': ElementType.DEFINITION,
            'theorem': ElementType.THEOREM,
            'lemma': ElementType.THEOREM,
            'corollary': ElementType.THEOREM,
            'proposition': ElementType.THEOREM,
            'axiom': ElementType.DEFINITION,
            'conjecture': ElementType.THEOREM,
            'proof': ElementType.PROOF,
            'example': ElementType.EXAMPLE,
            'exercise': ElementType.EXERCISE,
            'question': ElementType.QUESTION,
            'remark': ElementType.TEXT,
        }
        return mapping.get(keyword, ElementType.TEXT)
    if _DERIVATION_RE.match(first_line):
        return ElementType.DERIVATION
    if _LATEX_RE.search(stripped) or (
        _SYMBOL_DENSE_RE.search(stripped)
        and len(_SYMBOL_DENSE_RE.findall(stripped)) >= max(4, len(stripped) // 25)
    ):
        return ElementType.EQUATION
    if _LIST_MARKER_RE.match(first_line) and '\n' in stripped:
        # Multi-line list block.
        return ElementType.LIST
    return base_type


def mark_uncertain(element_metadata: dict, reason: str) -> dict:
    """Flag an element/region as explicitly uncertain."""
    element_metadata = dict(element_metadata or {})
    element_metadata['uncertain'] = True
    element_metadata['uncertainty_reason'] = reason
    return element_metadata
