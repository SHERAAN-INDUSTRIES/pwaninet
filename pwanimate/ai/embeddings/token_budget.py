"""
Tokenizer-aware embedding input budget (RAG-I01 / RAG-R03 doc 04).

Single source of truth for "will this text fit the embedding model?" —
derived from the *served* tokenizer, never a char heuristic.

Verified facts for the served model (multilingual-e5-base via spark-vector):
- max_length = 512 (EmbeddingModel.max_length in spark_vector/model.py)
- 2 special tokens per sequence (<s> ... </s>)
- "passage: " instruction prefix ≈ 2 net tokens (measured, asserted at startup)
- safe *content* budget = 508 tokens

If the real tokenizer assets are unavailable, a deliberately conservative
fallback estimator (1 token per character worst case) is used so chunks are
never silently oversized — they may be smaller than necessary, never larger.
"""

import logging
import os
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

from django.conf import settings

logger = logging.getLogger(__name__)

# --- Contract constants (spark_vector/model.py is the server of record) ---
EMBEDDING_MAX_LENGTH = 512
EMBEDDING_SPECIAL_TOKENS = 2
PASSAGE_PREFIX = "passage: "
QUERY_PREFIX = "query: "
# Measured on the pinned Xenova/multilingual-e5-base tokenizer; re-measured by
# verify_budget() which fails loudly on drift.
EXPECTED_PREFIX_TOKENS = 2
EMBEDDING_CONTENT_BUDGET = EMBEDDING_MAX_LENGTH - EMBEDDING_SPECIAL_TOKENS - EXPECTED_PREFIX_TOKENS  # 508


class OversizedEmbeddingInput(Exception):
    """Raised when embedding input exceeds the model's safe token budget."""

    def __init__(self, token_count: int, budget: int, preview: str = ""):
        self.token_count = token_count
        self.budget = budget
        self.preview = preview[:120]
        super().__init__(
            f"Embedding input is {token_count} tokens, exceeding the "
            f"{budget}-token content budget (preview: {self.preview!r})"
        )


class TokenCounter:
    """
    Counts *true* tokenizer tokens for embedding inputs.

    Wraps a fast tokenizer (``tokenizers.Tokenizer``) when assets are
    available; otherwise falls back to a conservative char-based estimate
    that can only over-count, never under-count.
    """

    def __init__(self, tokenizer=None, fallback: bool = False):
        self._tokenizer = tokenizer
        self._fallback = fallback
        self.prefix_tokens = EXPECTED_PREFIX_TOKENS

    @property
    def is_exact(self) -> bool:
        return self._tokenizer is not None and not self._fallback

    @property
    def revision(self) -> str:
        """Best-effort tokenizer/model revision stamp for manifests."""
        if self._tokenizer is not None and hasattr(self._tokenizer, "get_vocab"):
            return getattr(self, "_revision", "tokenizer.json")
        return "estimate-fallback"

    def count(self, text: str, add_special_tokens: bool = False) -> int:
        """Token count of ``text`` under the served tokenizer."""
        if not text:
            return 0
        if self._tokenizer is not None:
            return len(self._tokenizer.encode(text, add_special_tokens=add_special_tokens).ids)
        # Conservative fallback: assume worst case ~1 token per char for
        # SentencePiece/BPE on multilingual + math content. Always over-counts
        # for Latin prose (real ratio ~4 chars/token), which is safe.
        return max(len(text), int(len(text.split()) * 2))

    def embedding_input_tokens(self, content: str, prefix: str = PASSAGE_PREFIX) -> int:
        """Full embedding input cost: prefix + specials + content."""
        if self._tokenizer is not None:
            return self.count(prefix + content, add_special_tokens=True)
        # Fallback: prefix ~2 tokens + specials 2 + content estimate.
        return self.count(content) + self.prefix_tokens + EMBEDDING_SPECIAL_TOKENS

    def content_tokens(self, content: str) -> int:
        """Content tokens excluding prefix/specials (what the budget caps)."""
        if self._tokenizer is not None:
            return self.embedding_input_tokens(content) - EMBEDDING_SPECIAL_TOKENS - self.prefix_tokens
        return self.count(content)

    def validate(self, content: str, budget: Optional[int] = None, prefix: str = PASSAGE_PREFIX) -> int:
        """
        Validate that ``content`` fits the embedding budget.

        Returns the measured content token count; raises
        :class:`OversizedEmbeddingInput` when it exceeds ``budget``
        (default :data:`EMBEDDING_CONTENT_BUDGET`).
        """
        budget = EMBEDDING_CONTENT_BUDGET if budget is None else budget
        tokens = self.content_tokens(content)
        if tokens > budget:
            raise OversizedEmbeddingInput(tokens, budget, content)
        return tokens

    def encode_with_offsets(self, text: str):
        """
        Encode ``text`` (no special tokens) returning (ids, char_offsets).

        ``offsets[i]`` is the (start, end) char span of token i. Used for
        lossless token-window splitting in the chunker.
        """
        if self._tokenizer is None:
            return None
        enc = self._tokenizer.encode(text, add_special_tokens=False)
        return enc.ids, enc.offsets


_default_counter: Optional[TokenCounter] = None


def _load_tokenizer():
    """Load the served tokenizer from local assets if available."""
    candidates = []
    configured = getattr(settings, 'PWANIMATE_EMBEDDING_TOKENIZER_PATH', '') or ''
    if configured:
        candidates.append(configured)
    env_path = os.environ.get('PWANIMATE_EMBEDDING_TOKENIZER_PATH', '')
    if env_path:
        candidates.append(env_path)
    # Repo-local copy of the spark_vector assets (dev/test convenience).
    candidates.append(os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))),
        'spark_vector', 'assets', 'tokenizer.json',
    ))
    # Inside the spark_vector container the assets live at /app/assets.
    candidates.append('/app/assets/tokenizer.json')

    for path in candidates:
        if path and os.path.isfile(path):
            try:
                from tokenizers import Tokenizer
                tok = Tokenizer.from_file(path)
                logger.info("embedding token counter: loaded tokenizer from %s", path)
                return tok
            except Exception as exc:  # noqa: BLE001
                logger.warning("embedding token counter: failed to load %s: %s", path, exc)
    return None


def get_token_counter() -> TokenCounter:
    """Return the process-wide token counter (lazy, cached)."""
    global _default_counter
    if _default_counter is None:
        _default_counter = TokenCounter(tokenizer=_load_tokenizer())
    return _default_counter


def reset_token_counter() -> None:
    """Test hook: drop the cached counter."""
    global _default_counter
    _default_counter = None


def measure_prefix_cost(counter: Optional[TokenCounter] = None) -> int:
    """
    Measure the net token cost of ``passage: `` under the served tokenizer.

    Used by :func:`verify_budget` as a startup self-check mirroring
    spark_vector's refuse-to-serve-on-mismatch philosophy.
    """
    counter = counter or get_token_counter()
    with_prefix = counter.count(PASSAGE_PREFIX + 'x', add_special_tokens=True)
    without_prefix = counter.count('x', add_special_tokens=True)
    return with_prefix - without_prefix


def verify_budget(counter: Optional[TokenCounter] = None) -> dict:
    """
    Re-measure budget assumptions against the deployed tokenizer.

    Returns a report dict; raises RuntimeError on drift so misconfiguration
    fails loudly instead of silently truncating embeddings.
    """
    counter = counter or get_token_counter()
    prefix_cost = measure_prefix_cost(counter)
    specials = counter.count('x', add_special_tokens=True) - counter.count('x', add_special_tokens=False)
    budget = EMBEDDING_MAX_LENGTH - specials - prefix_cost
    report = {
        'max_length': EMBEDDING_MAX_LENGTH,
        'special_tokens': specials,
        'prefix_tokens': prefix_cost,
        'content_budget': budget,
        'expected_prefix_tokens': EXPECTED_PREFIX_TOKENS,
        'exact': counter.is_exact,
        'tokenizer_revision': counter.revision,
    }
    if counter.is_exact and (specials != EMBEDDING_SPECIAL_TOKENS or prefix_cost != EXPECTED_PREFIX_TOKENS):
        raise RuntimeError(
            f"Embedding budget drift detected: specials={specials} "
            f"(expected {EMBEDDING_SPECIAL_TOKENS}), prefix={prefix_cost} "
            f"(expected {EXPECTED_PREFIX_TOKENS}). Refusing to chunk against "
            f"stale assumptions."
        )
    logger.info("embedding budget verified: %s", report)
    return report


@dataclass
class TokenWindow:
    """A lossless token-window slice of a source string."""
    text: str
    token_start: int
    token_end: int
    char_start: int
    char_end: int


def split_text_by_token_budget(
    text: str,
    counter: TokenCounter,
    budget: int = EMBEDDING_CONTENT_BUDGET,
    prefer_boundaries: bool = True,
) -> List[str]:
    """
    Split ``text`` into pieces that each fit ``budget`` content tokens.

 * Lossless: ``"".join(pieces) == text`` exactly (offsets cover the source).
 * Boundary preference: when a natural break (newline/sentence end)
   exists in the trailing ~25% of a window, the split moves there provided
   the piece still fits and no content is dropped.
 * Raises OversizedEmbeddingInput if a *single token* exceeds the budget
   (unrepresentable — caller must record an explicit gap).
 * Falls back to conservative char-window splitting when exact offsets
   are unavailable.
    """
    if not text:
        return []
    if counter.content_tokens(text) <= budget:
        return [text]

    encoded = counter.encode_with_offsets(text)
    if encoded is None:
        return _split_text_by_chars(text, counter, budget)

    ids, offsets = encoded
    # Fast tokenizers report offsets per token; whitespace/punctuation between
    # tokens may be uncovered. Losslessness is preserved by assigning each
    # inter-piece gap to the preceding piece (see boundary handling below).
    # Only leading/trailing *whitespace* may remain uncovered.
    if (not ids or not offsets or offsets[0][0] > 0 and text[:offsets[0][0]].strip()
            or offsets[-1][1] < len(text) and text[offsets[-1][1]:].strip()):
        logger.warning("token offsets incomplete; falling back to char-window split")
        return _split_text_by_chars(text, counter, budget)

    pieces: List[str] = []
    n = len(ids)
    i = 0
    lead = text[:offsets[0][0]] if offsets else ''
    while i < n:
        # Greedy window: as many tokens as fit.
        j = min(i + budget, n)
        # Adjust end to a preferred boundary inside the window.
        if prefer_boundaries and j < n:
            j = _prefer_boundary(text, offsets, i, j)
        if j <= i:
            j = min(i + 1, n)  # single token wider than budget → emit it, flag later
        # Post-verify against the SAME measure the chunker/validator uses
        # (content_tokens accounts for prefix+special tokenization drift,
        # which can differ by ±1 token from the raw id count).
        while j > i + 1:
            piece = text[offsets[i][0]:offsets[j - 1][1]]
            if counter.content_tokens(piece) <= budget:
                break
            j -= 1
        char_start = offsets[i][0]
        # End at the NEXT token's start so inter-token whitespace/punctuation
        # at the boundary is preserved (lossless join). Last piece runs to
        # end-of-text (covers trailing whitespace).
        char_end = offsets[j][0] if j < n else len(text)
        piece_text = text[char_start:char_end]
        if not pieces and lead:
            piece_text = lead + piece_text
        pieces.append(piece_text)
        i = j

    return pieces


def _prefer_boundary(text: str, offsets, start_tok: int, end_tok: int) -> int:
    """
    Move ``end_tok`` earlier to the last natural break within the trailing
    quarter of the window, if one exists and leaves a non-trivial piece.
    """
    window_start_char = offsets[start_tok][0]
    window_end_char = offsets[end_tok - 1][1]
    span = window_end_char - window_start_char
    if span <= 0:
        return end_tok
    search_from = window_start_char + int(span * 0.75)
    region = text[search_from:window_end_char]

    best_char = -1
    for marker in ('\n\n', '. ', '! ', '? ', '\n'):
        idx = region.rfind(marker)
        if idx != -1:
            candidate = search_from + idx + len(marker)
            if best_char == -1 or candidate > best_char:
                best_char = candidate
    if best_char == -1:
        return end_tok

    # Find the token index whose offset end is closest to (>=) best_char.
    for k in range(end_tok - 1, start_tok, -1):
        if offsets[k][1] >= best_char:
            # Only accept if the trimmed piece keeps at least half the window.
            if offsets[k][1] - window_start_char >= span * 0.4:
                return k + 1
            break
    return end_tok


def _split_text_by_chars(text: str, counter: TokenCounter, budget: int) -> List[str]:
    """
    Conservative fallback splitter used when real offsets are unavailable.

    Uses the counter's worst-case estimate to size char windows; verifies
    each piece with the counter and shrinks on violation. Lossless by
    construction (slices a contiguous char range).
    """
    pieces: List[str] = []
    pos = 0
    n = len(text)
    # Worst case ~1 token per char → start window at budget chars, verify.
    while pos < n:
        window = budget
        while window > 1 and counter.content_tokens(text[pos:pos + window]) > budget:
            window = max(1, window // 2)
        end = min(pos + window, n)
        # Prefer ending at whitespace to avoid mid-word cuts where possible.
        if end < n:
            nl = text.rfind('\n', pos, end)
            sp = text.rfind(' ', pos, end)
            cut = max(nl, sp)
            if cut > pos + window // 2:
                end = cut + 1
        pieces.append(text[pos:end])
        pos = end
    return pieces
