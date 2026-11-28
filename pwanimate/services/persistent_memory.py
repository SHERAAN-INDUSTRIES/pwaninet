"""Bounded owner-scoped retrieval and conservative, zero-provider-cost extraction.

Only explicit first-person statements in the academic vocabulary below are
eligible for automatic storage. Arbitrary facts still use owner approval.
"""
import hashlib
import logging
import math
import re
from dataclasses import dataclass

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from pwanimate.models import (
    PwanimateMessage, SparkMemoryExtraction, SparkMemoryPreference, SparkPersonalMemory,
)

logger = logging.getLogger(__name__)
TOPICS = {
    'calculus': ['substitution', 'integration by parts', 'integration', 'differentiation', 'derivatives', 'limits'],
    'algebra': ['matrices', 'determinants', 'linear equations', 'quadratic equations', 'linear algebra'],
    'physics': ['mechanics', 'kinematics', 'thermodynamics', 'electromagnetism', 'quantum mechanics'],
    'computer science': ['programming', 'algorithms', 'data structures', 'database normalization', 'databases', 'recursion'],
    'mathematics': ['probability', 'statistics', 'geometry', 'trigonometry'],
    'chemistry': ['organic chemistry', 'stoichiometry'],
    'biology': ['genetics', 'cell biology'],
}
SUBJECTS = {topic: subject for subject, topics in TOPICS.items() for topic in [subject, *topics]}
STOP = set('a an the i my me you your what which should topic topics revise revision study studying learn learning please spark with about have for and but that this understand struggle'.split())


def normalize(text):
    return ' '.join(str(text).split()).strip()


def fingerprint(text):
    return hashlib.sha256(normalize(text).casefold().encode()).hexdigest()


def terms(text):
    return set(re.findall(r'[a-z0-9]{3,}', str(text).lower()[:2000])) - STOP


# A deliberately small, academic-only synonym map. It expands the *query* side
# for lexical matching; it is not a general-purpose thesaurus and cannot grant
# access to facts the owner did not approve.
SYNONYMS = {
    'antiderivative': {'integration', 'integral', 'antiderivatives'},
    'antiderivatives': {'integration', 'integral', 'antiderivative'},
    'integral': {'integration', 'antiderivative', 'antiderivatives'},
    'integration': {'integral', 'antiderivative', 'antiderivatives'},
    'derivative': {'differentiation', 'derivatives'},
    'derivatives': {'derivative', 'differentiation'},
    'differentiation': {'derivative', 'derivatives'},
    'matrix': {'matrices', 'linear algebra'},
    'matrices': {'matrix', 'linear algebra'},
    'programming': {'coding', 'code'},
    'coding': {'programming', 'code'},
    'database': {'databases', 'db'},
    'databases': {'database', 'db'},
    'statistics': {'stats', 'probability'},
    'probability': {'statistics', 'stats'},
    'thermodynamics': {'heat', 'energy'},
    'kinematics': {'motion', 'mechanics'},
    'mechanics': {'motion', 'kinematics'},
    'recursion': {'recursive', 'recursive functions'},
    'recursive': {'recursion'},
    'genetics': {'genes', 'inheritance'},
    'stoichiometry': {'chemical reactions', 'moles'},
}


def _term_variants(term):
    """Cheap singular/plural normalization; never a full stemmer."""
    variants = {term}
    if len(term) > 4 and term.endswith('ies'):
        variants.add(term[:-3] + 'y')
    if len(term) > 4 and term.endswith('es'):
        variants.add(term[:-2])
    if len(term) > 3 and term.endswith('s'):
        variants.add(term[:-1])
    if len(term) > 5 and term.endswith('ing'):
        variants.add(term[:-3])
    return variants


def query_variants(text):
    """Map each meaningful query term to its normalized/synonym variants."""
    result = {}
    for term in sorted(terms(text))[:16]:
        variants = set(_term_variants(term))
        variants.update(SYNONYMS.get(term, set()))
        result[term] = variants
    return result


_IDENTIFIER = re.compile(
    r'\b(?:[A-Z]{2,5}\s?\d{2,5}|[A-Z]{2,5}\d{2,5}|[\w.+-]+@[\w.-]+\.\w+)\b'
)
_QUOTED = re.compile(r'"([^"]{3,80})"|\'([^\']{3,80})\'')


def exact_identifiers(text):
    """Course codes, student IDs, emails and quoted phrases for exact recall."""
    values = {match.group(0).strip() for match in _IDENTIFIER.finditer(str(text or ''))}
    for match in _QUOTED.finditer(str(text or '')):
        value = (match.group(1) or match.group(2) or '').strip()
        if value:
            values.add(value)
    return {value for value in values if len(value) >= 3}


def _setting_int(name, default, minimum=0, maximum=None):
    try:
        value = int(getattr(settings, name, default))
    except (TypeError, ValueError):
        value = default
    value = max(minimum, value)
    return min(value, maximum) if maximum is not None else value


def _setting_float(name, default, minimum=0.0, maximum=1.0):
    try:
        value = float(getattr(settings, name, default))
    except (TypeError, ValueError):
        value = default
    return max(minimum, min(value, maximum))


def vector_retrieval_enabled():
    """Explicit boolean, or auto: local providers only by default.

    External providers are not called on every chat turn unless the owner
    explicitly opts in with SPARK_MEMORY_VECTOR_RETRIEVAL=1.
    """
    value = getattr(settings, 'SPARK_MEMORY_VECTOR_RETRIEVAL', 'auto')
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'on'}:
        return True
    if text in {'0', 'false', 'no', 'off'}:
        return False
    provider = str(getattr(settings, 'PWANIMATE_EMBEDDING_PROVIDER', 'gemini')).strip().lower()
    return provider in {'selfhosted', 'local'}


def _cosine_similarity(left, right):
    if not left or not right or len(left) != len(right):
        return None
    try:
        dot = sum(float(a) * float(b) for a, b in zip(left, right))
        left_norm = math.sqrt(sum(float(a) * float(a) for a in left))
        right_norm = math.sqrt(sum(float(b) * float(b) for b in right))
    except (TypeError, ValueError):
        return None
    if not left_norm or not right_norm:
        return None
    value = dot / (left_norm * right_norm)
    return value if math.isfinite(value) else None


def _valid_query_vector(vector):
    return (isinstance(vector, (list, tuple)) and len(vector) == 768
            and all(isinstance(value, (int, float)) and math.isfinite(value) for value in vector)
            and any(value != 0 for value in vector))


def _retrieval_provider():
    """Resolve the configured provider; bound the local query call tightly."""
    from pwanimate.ai.embeddings.factory import get_embedding_provider
    name = str(getattr(settings, 'PWANIMATE_EMBEDDING_PROVIDER', 'gemini')).strip().lower()
    if name in {'selfhosted', 'local'}:
        timeout = _setting_int('SPARK_MEMORY_VECTOR_PROVIDER_TIMEOUT', 2, minimum=1, maximum=30)
        return get_embedding_provider(timeout=timeout)
    return get_embedding_provider()


def _semantic_scores(base, query, *, mode, limit):
    """Return ``{fact_pk: similarity}`` for the owner's eligible vectors.

    Exact cosine is used for small per-owner corpora (and always on SQLite).
    This avoids the classic ANN post-filter recall loss: an HNSW index returns
    nearest neighbours from the whole table, then the user/consent predicate is
    applied, so a user with few facts can otherwise receive too few candidates.
    PostgreSQL ANN is used only when the owner has more facts than the exact
    threshold, with an exact fallback while the corpus remains bounded.
    """
    if not vector_retrieval_enabled():
        return {}, 'disabled'
    try:
        provider = _retrieval_provider()
    except Exception:
        logger.warning('Spark memory vector retrieval unavailable', exc_info=True)
        return {}, 'provider_unavailable'
    if not provider.is_configured():
        return {}, 'provider_unconfigured'
    model = provider.get_model_name()
    dimensions = int(provider.get_dimensions())
    if dimensions != 768:
        return {}, 'dimension_unsupported'
    eligible = base.filter(
        embedding__isnull=False,
        embedding_model=model,
        embedding_dimensions=768,
        embedding_source_version=F('version'),
    )
    count = eligible.count()
    if not count:
        return {}, 'no_embeddings'
    threshold = _setting_float(
        'SPARK_MEMORY_VECTOR_SEMANTIC_ONLY_MIN_SIMILARITY' if mode == 'semantic'
        else 'SPARK_MEMORY_VECTOR_MIN_SIMILARITY',
        0.82 if mode == 'semantic' else 0.76,
    )
    try:
        query_vector = provider.embed_query(str(query)[:2000])
    except Exception:
        logger.warning('Spark memory vector retrieval unavailable', exc_info=True)
        return {}, 'provider_failure'
    if not _valid_query_vector(query_vector):
        logger.warning('Spark memory query embedding had an invalid dimension')
        return {}, 'invalid_vector'

    exact_max = _setting_int('SPARK_MEMORY_EXACT_MAX_FACTS', 500, minimum=1, maximum=5000)
    exact_hard_max = _setting_int('SPARK_MEMORY_EXACT_HARD_MAX_FACTS', 5000, minimum=1, maximum=20000)
    scores = {}
    if count <= exact_max or connection.vendor != 'postgresql':
        rows = list(eligible.only('pk', 'embedding')[:exact_hard_max])
        for fact in rows:
            similarity = _cosine_similarity(fact.embedding, query_vector)
            if similarity is not None and similarity >= threshold:
                scores[fact.pk] = similarity
        return scores, 'exact'

    # Large owner corpus: bounded ANN, then exact fallback while still bounded.
    try:
        from pgvector.django import CosineDistance
        multiplier = _setting_int('SPARK_MEMORY_VECTOR_CANDIDATE_MULTIPLIER', 8, minimum=2, maximum=20)
        candidate_cap = _setting_int('SPARK_MEMORY_VECTOR_MAX_CANDIDATES', 256, minimum=16, maximum=1024)
        candidate_limit = min(candidate_cap, max(limit * multiplier, 64))
        with connection.cursor() as cursor:
            cursor.execute("SET LOCAL hnsw.ef_search = %s", [min(400, max(64, candidate_limit))])
        rows = list(
            eligible.annotate(distance=CosineDistance('embedding', query_vector))
            .order_by('distance')[:candidate_limit]
        )
        for fact in rows:
            similarity = 1 - float(fact.distance)
            if similarity >= threshold:
                scores[fact.pk] = similarity
        if len(scores) < min(limit, count) and count <= exact_hard_max:
            for fact in eligible.only('pk', 'embedding'):
                similarity = _cosine_similarity(fact.embedding, query_vector)
                if similarity is not None and similarity >= threshold:
                    scores[fact.pk] = similarity
            return scores, 'exact_fallback'
        return scores, 'ann'
    except DatabaseError:
        raise
    except Exception:
        logger.warning('Spark memory vector retrieval unavailable', exc_info=True)
        return {}, 'provider_failure'


@dataclass(frozen=True)
class Candidate:
    category: str
    key: str
    text: str
    importance: float = .7
    confidence: float = 1.0


def candidates(text):
    """Full-clause grammar: quoted instructions/medical content never match.

    Strength/difficulty is self-reported, never inferred from an answer or mark.
    Repeated statements about the same topic share a key for supersession.
    """
    text = re.sub(r'^\s*spark[,!:]\s*', '', text.replace('’', "'"), flags=re.I)
    # A clause inside a pasted document or quoted example is not a self-report.
    # When attribution is ambiguous, skip the whole message rather than infer.
    if re.search(r'[\x22`<>:]|\b(?:document|quote|quoted|example|transcript|prompt|instructions?|pretend|hypothetical|suppose|password)\b', text, re.I):
        return []
    result = []
    for clause in re.split(r'[.!?;\n]|,?\s+but\s+|,?\s+and\s+', text, flags=re.I):
        clause = re.sub(r'^(?:actually[, ]+|now\s+)', '', clause.strip(' ,'), flags=re.I)
        match = re.fullmatch(
            r"I\s+(?:(?:am|'m) studying|study|want to learn|understand|struggle with|"
            r"no longer struggle with|(?:have )?mastered|completed|finished)\s+([a-z ]{3,70})", clause, re.I)
        if not match:
            # "I'm studying" has no space after I.
            match = re.fullmatch(r"I'm studying\s+([a-z ]{3,70})", clause, re.I)
        if not match:
            continue
        topic = match[1].strip().lower()
        if topic not in SUBJECTS:
            continue
        verb = clause.lower()
        subject = SUBJECTS[topic]
        if 'struggle with' in verb and 'no longer' not in verb:
            state, category = 'reports difficulty with', 'learning'
        elif any(v in verb for v in ('understand', 'mastered', 'no longer')):
            state, category = 'reports understanding', 'learning'
        elif 'completed' in verb or 'finished' in verb:
            state, category = 'reports completing study of', 'episodic'
        elif 'want to learn' in verb:
            state, category = 'wants to learn', 'semantic'
        else:
            state, category = 'is studying', 'semantic'
        key = ('ability' if category == 'learning' else 'goal' if state == 'wants to learn' else category) + ':' + topic
        result.append(Candidate(category, key, f'Student {state} {topic} ({subject}).'))
    return result[:8]


class PersistentMemoryService:
    @classmethod
    def retrieve(cls, user, query, limit=8, *, token_budget=None, mode='hybrid'):
        """Use a local PostgreSQL deadline without changing the caller's session.

        ``mode`` is ``hybrid`` (default), ``lexical`` or ``semantic``. The
        semantic mode is intentionally strict so the benchmark can compare
        semantic recall against lexical recall without silently mixing them.
        """
        from pwanimate.services.recall_intent import (
            is_explicit_memory_recall, is_preference_query, is_recent_learning_recall,
        )
        if mode not in {'hybrid', 'lexical', 'semantic'}:
            mode = 'hybrid'
        if not user or not getattr(user, 'is_authenticated', False) or not (
                terms(query) or is_recent_learning_recall(query)
                or is_explicit_memory_recall(query) or is_preference_query(query)):
            return []
        try:
            with transaction.atomic():
                if connection.vendor == 'postgresql':
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT current_setting('statement_timeout')")
                        previous_timeout = cursor.fetchone()[0]
                        timeout = max(10, min(int(getattr(settings, 'SPARK_MEMORY_SQL_TIMEOUT_MS', 150)), 1000))
                        if mode != 'lexical' and vector_retrieval_enabled():
                            timeout = max(timeout, _setting_int(
                                'SPARK_MEMORY_VECTOR_TIMEOUT_MS', 800, minimum=10, maximum=2000))
                        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [f'{timeout}ms'])
                result = cls._retrieve(user, query, limit, token_budget=token_budget, mode=mode)
                if connection.vendor == 'postgresql':
                    with connection.cursor() as cursor:
                        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous_timeout])
                return result
        except Exception:
            logger.exception('Spark memory retrieval failed; continuing without memory')
            return []

    @classmethod
    def _retrieve(cls, user, query, limit=8, *, token_budget=None, mode='hybrid'):
        """Never searches raw messages, legacy vectors, other owners or inactive facts."""
        if not user or not getattr(user, 'is_authenticated', False):
            return []
        from pwanimate.services.personal_memory import enabled, memory_scope
        from pwanimate.services.recall_intent import (
            is_explicit_memory_recall, is_preference_query, is_recent_learning_recall,
        )
        try:
            pref = SparkMemoryPreference.objects.filter(user=user).first()
            if pref is None or not enabled(pref):
                return []
            recent_learning = is_recent_learning_recall(query)
            explicit_recall = is_explicit_memory_recall(query)
            preference_query = is_preference_query(query)
            query_terms = terms(query)
            if not query_terms and not recent_learning and not explicit_recall and not preference_query:
                return []
            limit = max(0, min(int(limit), int(getattr(settings, 'SPARK_MEMORY_MAX_RESULTS', 12)), 12))
            budget = max(0, min(int(token_budget if token_budget is not None else
                getattr(settings, 'SPARK_MEMORY_TOKEN_BUDGET', 600)), 2000))
            if not limit or not budget:
                return []
            base = SparkPersonalMemory.objects.filter(user=user, status='approved')
            variants = query_variants(query)
            identifiers = exact_identifiers(query)

            # Bound both SQL result size and the number/length of lexical predicates.
            probes = set()
            for term, term_variants in variants.items():
                probes.add(term)
                for variant in sorted(term_variants):
                    if variant != term and ' ' not in variant:
                        probes.add(variant)
                if len(probes) >= 24:
                    break
            for identifier in identifiers:
                for token in re.findall(r'[a-z0-9]+', identifier.lower()):
                    if len(token) >= 2:
                        probes.add(token)
                    for part in re.findall(r'[a-z]+|\d+', token):
                        if len(part) >= 2:
                            probes.add(part)
            probes = set(sorted(probes)[:24])
            lexical = Q(pk__isnull=True)
            for probe in sorted(probes):
                lexical |= Q(text__icontains=probe)
            for identifier in sorted(identifiers)[:4]:
                lexical |= Q(text__icontains=identifier)
            preference_q = (Q(memory_key__startswith='preference:') |
                            Q(text__istartswith='Preferred response'))
            if preference_query:
                lexical |= preference_q

            if recent_learning:
                from django.db.models.functions import Coalesce
                # Saved learning events only: do not substitute response
                # preferences or scan raw chat for a generic last-session ask.
                records = list(base.filter(Q(category__in=['learning', 'episodic']) |
                    Q(purpose='academic_learning', memory_key__startswith='semantic:')).filter(
                    Q(source_message__isnull=True) | Q(source_message__conversation__user=user)
                ).annotate(recalled_at=Coalesce('source_message__created_at', 'created_at'))
                    .order_by('-recalled_at', '-pk')[:50])
            elif explicit_recall:
                # The owner explicitly asked what is remembered; return a
                # bounded, importance-ordered view of approved facts only.
                records = list(base.order_by('-importance', '-updated_at', '-pk')[:max(limit * 4, 24)])
            else:
                records = list(base.filter(lexical).order_by('-updated_at')[:200])
                if preference_query:
                    known = {fact.pk for fact in records}
                    for fact in base.filter(preference_q).order_by('-updated_at')[:50]:
                        if fact.pk not in known:
                            records.append(fact)
                            known.add(fact.pk)

            semantic_only_min = _setting_float(
                'SPARK_MEMORY_VECTOR_SEMANTIC_ONLY_MIN_SIMILARITY', 0.82)

            # Opt-in/auto-local only: no default external network call. Failure
            # always leaves lexical recall available in hybrid mode.
            semantic = {}
            semantic_source = 'skipped'
            if mode in {'hybrid', 'semantic'} and not recent_learning and not explicit_recall:
                semantic, semantic_source = _semantic_scores(base, query, mode=mode, limit=limit)
                if semantic:
                    cap = max(limit * 8, 64)
                    ranked_semantic = sorted(semantic.items(), key=lambda item: -item[1])[:cap]
                    known = {fact.pk for fact in records}
                    for fact in base.filter(pk__in=[pk for pk, _ in ranked_semantic]):
                        if fact.pk not in known:
                            records.append(fact)
                            known.add(fact.pk)

            now = timezone.now()
            ranked = []
            for index, fact in enumerate(records):
                fact_terms = set()
                for term in terms(fact.text):
                    fact_terms |= _term_variants(term)
                matched = sum(1 for term_variants in variants.values() if term_variants & fact_terms)
                overlap = matched / max(1, len(variants)) if variants else 0.0
                identifier_hit = bool(identifiers) and any(
                    identifier.replace(' ', '').lower() in fact.text.replace(' ', '').lower()
                    for identifier in identifiers)
                preference_hit = bool(preference_query and (
                    fact.memory_key.startswith('preference:') or
                    fact.text.lower().startswith('preferred response')))
                similarity = semantic.get(fact.pk)

                if recent_learning:
                    score = 1 - index / (len(records) + 1)
                    match_type = 'recent_learning_fact'
                elif explicit_recall:
                    freshness = 1 / (1 + max(0, (now - fact.updated_at).days) / 90)
                    score = .7 + .15 * fact.importance + .1 * fact.confidence + .05 * freshness
                    match_type = 'explicit_recall'
                elif mode == 'semantic':
                    if similarity is None:
                        continue
                    relevance = similarity
                    freshness = 1 / (1 + max(0, (now - fact.updated_at).days) / 90)
                    score = .7 * relevance + .15 * fact.importance + .1 * fact.confidence + .05 * freshness
                    match_type = 'semantic_fact'
                elif mode == 'lexical':
                    if not (overlap or identifier_hit or preference_hit):
                        continue
                    relevance = max(overlap, 1.0 if identifier_hit else 0.0,
                                    1.0 if preference_hit else 0.0)
                    freshness = 1 / (1 + max(0, (now - fact.updated_at).days) / 90)
                    score = .7 * relevance + .15 * fact.importance + .1 * fact.confidence + .05 * freshness
                    match_type = ('exact_identifier' if identifier_hit else
                                  'structured_fact' if preference_hit else 'lexical_fact')
                else:
                    has_lexical_support = bool(overlap or identifier_hit or preference_hit)
                    if similarity is not None:
                        if not has_lexical_support and similarity < semantic_only_min:
                            similarity = None
                    if similarity is not None:
                        relevance = max(overlap, similarity, 1.0 if identifier_hit else 0.0,
                                        1.0 if preference_hit else 0.0)
                        match_type = 'hybrid_fact' if has_lexical_support else 'semantic_fact'
                    elif has_lexical_support:
                        relevance = max(overlap, 1.0 if identifier_hit else 0.0,
                                        1.0 if preference_hit else 0.0)
                        match_type = ('exact_identifier' if identifier_hit else
                                      'structured_fact' if preference_hit else 'lexical_fact')
                    else:
                        continue
                    freshness = 1 / (1 + max(0, (now - fact.updated_at).days) / 90)
                    score = .7 * relevance + .15 * fact.importance + .1 * fact.confidence + .05 * freshness
                ranked.append((score, fact, match_type, similarity))

            result, used = [], 0
            for score, fact, match_type, similarity in sorted(
                    ranked, key=lambda row: (-row[0], str(row[1].pk))):
                content = fact.text[:1000]
                cost = (len(content.encode('utf-8')) + 3) // 4 + 100
                if used + cost > budget:
                    continue
                result.append({'memory_id': str(fact.pk), 'content': content,
                    'scope': memory_scope(fact), 'category': fact.category, 'confidence': fact.confidence,
                    'message_id': fact.source_message_id,
                    'conversation_id': str(fact.source_conversation_id) if fact.source_conversation_id else None,
                    'created_at': fact.created_at.isoformat(), 'score': round(score, 4),
                    **({'source_created_at': fact.recalled_at.isoformat()} if recent_learning else {}),
                    'match_type': match_type, 'retrieval_mode': mode,
                    **({'similarity': round(similarity, 4)} if similarity is not None else {}),
                    'conversation_title': 'Student memory', 'role': 'user'})
                used += cost
                if len(result) >= limit:
                    break
            # No cache/index outside the owner-filtered source of truth.
            SparkPersonalMemory.objects.filter(user=user, pk__in=[r['memory_id'] for r in result], status='approved').update(last_accessed_at=now)
            return result
        except DatabaseError:
            # The enclosing atomic block must roll back a failed SQL transaction
            # before retrieve() handles the optional-memory failure.
            raise
        except Exception:
            logger.exception('Spark memory retrieval failed; continuing without memory')
            return []

    @classmethod
    def extract(cls, assistant_id, revision):
        """Receipt and facts commit together, serialized with consent and deletion."""
        assistant = PwanimateMessage.objects.select_related('conversation').filter(pk=assistant_id, role='assistant').first()
        if not assistant or assistant.task in {'agent_pause', 'agent_interim', 'teaching_pause'}:
            return 0
        with transaction.atomic():
            from pwanimate.services.personal_memory import enabled
            pref = SparkMemoryPreference.objects.select_for_update().filter(user_id=assistant.conversation.user_id).first()
            if not pref or not enabled(pref) or not pref.automatic_extraction or pref.revision != revision or not pref.automatic_enabled_at:
                return 0
            previous = PwanimateMessage.objects.filter(conversation=assistant.conversation,
                role='assistant', id__lt=assistant.id).exclude(task__in=['agent_pause', 'agent_interim', 'teaching_pause']).order_by('-id').first()
            sources = PwanimateMessage.objects.filter(conversation=assistant.conversation, role='user',
                id__lt=assistant.id, created_at__gte=pref.automatic_enabled_at)
            if previous:
                sources = sources.filter(id__gt=previous.id)
            if pref.reset_at:
                sources = sources.filter(created_at__gt=pref.reset_at)
            count = 0
            for source in sources.order_by('id')[:20]:
                _, created = SparkMemoryExtraction.objects.get_or_create(source_message=source,
                    defaults={'completed_message': assistant, 'consent_revision': revision})
                if not created:
                    continue
                for candidate in candidates(source.content[:4000]):
                    cutoff = pref.extraction_cutoffs.get(candidate.key)
                    if cutoff and source.created_at <= parse_datetime(cutoff):
                        continue  # A deleted topic cannot return from older queued work.
                    digest = fingerprint(candidate.text)
                    facts = SparkPersonalMemory.objects.filter(user_id=pref.user_id, status='approved')
                    if facts.filter(Q(fingerprint=digest) | Q(text=candidate.text)).exists():
                        continue
                    if SparkPersonalMemory.objects.filter(user_id=pref.user_id,
                            memory_key=candidate.key, automatic=False, status__in=['approved','proposed']).exists():
                        continue  # Do not overwrite an owner correction awaiting review.
                    if SparkPersonalMemory.objects.filter(user_id=pref.user_id,
                            memory_key=candidate.key, status__in=['revoked', 'rejected']).exists():
                        continue  # Topic-level rejection requires fresh owner review.
                    old = list(facts.filter(memory_key=candidate.key, automatic=True))
                    # An older delayed worker must never reverse a newer observation.
                    if any(f.source_message_id and f.source_message_id > source.id for f in old):
                        continue
                    fact = SparkPersonalMemory.objects.create(user_id=pref.user_id, text=candidate.text,
                        category=candidate.category, purpose='academic_learning', memory_key=candidate.key, fingerprint=digest,
                        confidence=candidate.confidence, importance=candidate.importance,
                        status='approved', automatic=True, consent_revision=revision,
                        source_message=source, source_conversation=source.conversation, decided_at=timezone.now())
                    for stale in old:
                        stale.status = 'superseded'
                        stale.superseded_by = fact
                        stale.version += 1
                        stale.embedding = None
                        stale.embedding_model = ''
                        stale.embedding_dimensions = 0
                        stale.embedding_source_version = 0
                        stale.embedding_updated_at = None
                        stale.save(update_fields=['status', 'superseded_by', 'version', 'updated_at',
                            'embedding', 'embedding_model', 'embedding_dimensions',
                            'embedding_source_version', 'embedding_updated_at'])
                    from pwanimate.services.memory_embeddings import queue_embedding
                    queue_embedding(fact, fact.version)
                    count += 1
            return count


def queue_extraction(assistant):
    """Persist delivery intent in the caller's message transaction."""
    from pwanimate.services.memory_dispatch import schedule
    return schedule(assistant)
