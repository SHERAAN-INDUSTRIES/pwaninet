"""VREA-01 WP-0 safe topic taxonomy lexicon (DATA-MODEL §2.3a).

Reviewed content-descriptor vocabulary only — **no identity attributes**
(religion, politics, health, sexual orientation, ethnicity, etc. are
permanently excluded). ``other`` is the honest bucket; posts are never
force-fit. Topic extraction over ``content`` + ``video_transcript`` is a
WP-B deliverable; this file is the reviewed vocabulary it must use.
Expansion requires taxonomy review.
"""

CANONICAL_TOPICS = (
    'academic', 'careers', 'events', 'sports', 'music', 'arts', 'food',
    'memes', 'technology', 'design', 'news', 'community',
    'entrepreneurship', 'films', 'other',
)

# Reviewed keyword vocabulary per topic. Matching is case-insensitive
# substring/word matching performed by the WP-B extractor; keep terms
# content-descriptive and unambiguous.
TOPIC_KEYWORDS = {
    'academic': (
        'exam', 'exams', 'lecture', 'tutorial', 'assignment', 'deadline',
        'semester', 'course', 'courses', 'study', 'studying', 'revision',
        'library', 'scholarship', 'thesis', 'dissertation', 'gpa',
        'graduation', 'campus life', 'student',
    ),
    'careers': (
        'career', 'careers', 'job', 'jobs', 'hiring', 'interview',
        'resume', 'cv', 'internship', 'placement', 'vacancy', 'vacancies',
        'profession', 'professionals', 'workshop', 'mentorship',
    ),
    'events': (
        'event', 'events', 'concert', 'festival', 'gathering', 'meetup',
        'ceremony', 'graduation day', 'orientation', 'open day', 'fair',
        'lineup', 'tickets', 'venue',
    ),
    'sports': (
        'football', 'soccer', 'basketball', 'volleyball', 'athletics',
        'swimming', 'rugby', 'cricket', 'tennis', 'badminton', 'match',
        'tournament', 'league', 'score', 'goal', 'coach', 'fixture',
        'world cup', 'olympics',
    ),
    'music': (
        'music', 'song', 'songs', 'album', 'artist', 'band', 'concert',
        'playlist', 'lyrics', 'single', 'ep', 'genre', 'remix',
        'producer', 'dj', 'live set',
    ),
    'arts': (
        'art', 'arts', 'painting', 'draw', 'drawing', 'sketch', 'gallery',
        'exhibition', 'sculpture', 'pottery', 'photography', 'creative',
        'craft', 'illustration', 'mural',
    ),
    'food': (
        'food', 'recipe', 'recipes', 'cooking', 'bake', 'baking', 'meal',
        'restaurant', 'dish', 'snack', 'dessert', 'breakfast', 'lunch',
        'dinner', 'chef', 'cuisine', 'ingredients', 'vegetarian',
    ),
    'memes': (
        'meme', 'memes', 'funny', 'lol', 'lmao', 'joke', 'jokes',
        'comedy', 'skit', 'viral', 'trend', 'reaction', 'wholesome',
    ),
    'technology': (
        'technology', 'tech', 'software', 'hardware', 'app', 'apps',
        'coding', 'programming', 'developer', 'ai', 'machine learning',
        'data', 'database', 'cloud', 'cybersecurity', 'gadget', 'phone',
        'laptop', 'robotics', 'startup tech',
    ),
    'design': (
        'design', 'ui', 'ux', 'graphic', 'branding', 'logo', 'typography',
        'layout', 'wireframe', 'figma', 'poster', 'visual', 'aesthetic',
        'interior', 'fashion', 'architecture',
    ),
    'news': (
        'news', 'headline', 'breaking', 'report', 'reports', 'update',
        'announcement', 'press', 'journalist', 'bulletin', 'current affairs',
    ),
    'community': (
        'community', 'volunteer', 'volunteering', 'charity', 'fundraiser',
        'donation', 'outreach', 'club', 'society', 'association',
        'neighbourhood', 'local', 'initiative',
    ),
    'entrepreneurship': (
        'entrepreneur', 'entrepreneurship', 'startup', 'startups',
        'business', 'founder', 'funding', 'investor', 'pitch', 'venture',
        'market', 'revenue', 'small business', 'side hustle',
    ),
    'films': (
        'film', 'films', 'movie', 'movies', 'cinema', 'trailer', 'actor',
        'actress', 'series', 'episode', 'netflix', 'hollywood', 'nollywood',
        'screening', 'documentary',
    ),
    'other': (),
}

# Terms that must never appear in the lexicon — identity-attribute
# categories are permanently excluded from the safe taxonomy (DATA-MODEL
# §4.2 sensitive-inference prohibition). Used by tests as a guard.
FORBIDDEN_IDENTITY_TERMS = (
    'religion', 'religious', 'christian', 'muslim', 'islam', 'church',
    'mosque', 'politics', 'political', 'election', 'party', 'health',
    'medical', 'disease', 'diagnosis', 'mental health', 'sexuality',
    'gay', 'lesbian', 'transgender', 'lgbt', 'ethnicity', 'race',
    'tribe', 'tribal', 'disability', 'pregnancy', 'age', 'gender',
)


def taxonomy_topics():
    """Return the canonical topic vocabulary (excluding ``other``)."""
    return tuple(t for t in CANONICAL_TOPICS if t != 'other')
