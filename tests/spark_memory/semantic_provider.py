"""Deterministic test-only embedding provider for retrieval plumbing tests.

This provider is *not* used for the quality benchmark. It maps a small,
explicit academic vocabulary to fixed dimensions so exact/paraphrase/synonym
plumbing can be tested without a network call or a paid provider. The real
benchmark uses the configured self-hosted e5 model and reports separately.
"""

import hashlib
import math
from typing import List

from pwanimate.ai.embeddings.base import BaseEmbeddingProvider

CONCEPTS = {
    'integration': {'integration', 'integral', 'antiderivative', 'antiderivatives',
                    'parts', 'substitution', 'calculus'},
    'matrices': {'matrices', 'matrix', 'linear', 'algebra', 'determinants', 'equations'},
    'thermodynamics': {'thermodynamics', 'heat', 'energy', 'mechanics', 'kinematics'},
    'recursion': {'recursion', 'recursive', 'programming', 'algorithms', 'code', 'coding'},
    'probability': {'probability', 'statistics', 'stats', 'exam', 'geometry'},
    'biology': {'biology', 'cell', 'genetics', 'organic', 'chemistry', 'stoichiometry'},
    'preference_concise': {'concise', 'brief', 'short', 'length'},
    'preference_bullets': {'bullet', 'bullets', 'points', 'format'},
    'identifier': {'sta', '2100'},
    'unrelated': {'weather', 'today', 'hello', 'music'},
}
CONCEPT_INDEX = {name: index for index, name in enumerate(CONCEPTS)}
NOISE_START = len(CONCEPTS) + 1


class ConceptEmbeddingProvider(BaseEmbeddingProvider):
    model_name = 'test-concept-768'
    dimensions = 768

    def is_configured(self) -> bool:
        return True

    def get_dimensions(self) -> int:
        return self.dimensions

    def get_model_name(self) -> str:
        return self.model_name

    def _vector(self, text: str) -> List[float]:
        words = set(str(text or '').lower().replace(':', ' ').replace('.', ' ').split())
        vector = [0.0] * self.dimensions
        matched = False
        for concept, vocabulary in CONCEPTS.items():
            if words & vocabulary:
                vector[CONCEPT_INDEX[concept]] = 1.0
                matched = True
        if not matched:
            # Deterministic low-weight noise for unrelated text; cosine stays
            # well below the semantic threshold against concept vectors.
            digest = hashlib.sha256(str(text or '').encode()).digest()
            for index in range(NOISE_START, self.dimensions):
                byte = digest[index % len(digest)]
                vector[index] = ((byte / 255.0) * 2.0 - 1.0) * 0.02
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [round(value / norm, 6) for value in vector]

    def embed_texts(self, texts: List[str], task_type: str = 'RETRIEVAL_DOCUMENT') -> List[List[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str) -> List[float]:
        return self._vector(text)
