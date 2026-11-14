SCHEMA_VERSION = 1

# About 250 pages. A 90-page arc is around 180,000 characters.
MAX_DOCUMENT_CHARS = 750_000
MAX_DOCUMENT_BYTES = 25 * 1024 * 1024
CHUNK_CHARS = 12_000
CHUNK_OVERLAP_CHARS = 1_000
CHUNK_CONCURRENCY = 4
# A section the model cut off is split in half and read again, this many times.
MAX_CHUNK_SPLITS = 2
MIN_SPLITTABLE_CHARS = 4_000

MAX_ROLES = 60
MAX_STORIES_PER_ROLE = 50
MAX_STORIES_TOTAL = 400

INTRO_MAX = 4_000
LOOKING_FOR_MAX = 2_000
TITLE_MAX = 200
SHORT_FIELD_MAX = 200
LONG_FIELD_MAX = 4_000
OVERVIEW_MAX = 4_000
STATEMENT_MAX = 500
SKILL_MAX = 60
LINK_MAX = 500

MAX_THEMES = 40
MAX_PRINCIPLES = 60
MAX_SKILLS = 200
MAX_STACK = 40
MAX_STORY_SKILLS = 30
MAX_LINKS = 10

ROLE_SHORT_FIELDS = ("organization", "role", "start_date", "end_date")
STORY_TEXT_FIELDS = (
    "situation",
    "my_role",
    "actions",
    "why",
    "trade_offs",
    "outcome",
    "limits",
    "lessons",
    "notes",
)

# Fields whose numbers must appear in the uploaded text. Dates, skills and
# links are excluded: they carry digits that mean nothing as a claim.
NUMBER_CHECKED_FIELDS = ("title", *STORY_TEXT_FIELDS)

ROLE_KINDS = (
    "job",
    "project",
    "open_source",
    "education",
    "organization",
    "volunteering",
    "giving",
    "other",
)
# Stories under these kinds stay out of outreach until the user turns them on.
PRIVATE_BY_DEFAULT_KINDS = ("giving", "other")
NON_TECHNICAL_KINDS = ("organization", "volunteering", "giving")
SOURCES = ("uploaded", "edited", "drafted")

PROJECT_STATUSES = ("live", "shipped", "in_progress", "paused", "retired")
OWNERSHIPS = ("solo", "led", "contributed")
MAX_TEAM_SIZE = 10_000
DETAIL_MAX = 500
ROLE_DETAIL_FIELDS = ("audience", "cause", "commitment", "reach")
# Role fields whose numbers must appear in the uploaded text.
ROLE_NUMBER_CHECKED_FIELDS = ("overview", *ROLE_DETAIL_FIELDS)

MAX_STRENGTHS = 40
STRENGTH_SKILL_MAX = 100
HOW_IT_SHOWS_MAX = 1_000
MAX_EVIDENCE = 6

MAX_RECOGNITION = 80
RECOGNITION_FIELD_MAX = 200
RECOGNITION_KINDS = ("award", "ranking", "certification", "talk", "writing", "other")

NOT_LOOKING_FOR_MAX = 2_000
WORKING_STYLE_KEYS = ("feedback", "communication", "decisions", "energizes", "drains")
WORKING_STYLE_MAX = 500
