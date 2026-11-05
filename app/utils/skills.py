"""One name per technology, so "postgres" on a resume meets "PostgreSQL" in a
posting. Canonical names are the ones inroad-sourcing gives a posting's
skills (its app/discovery/posting_skills.py)."""

from __future__ import annotations

# Spellings a resume or an extracted tech stack uses, folded onto the
# canonical names sourcing gives a posting's skills.
ALIASES = {
    "postgres": "postgresql",
    "node": "node.js",
    "nodejs": "node.js",
    "js": "javascript",
    "ts": "typescript",
    "golang": "go",
    "k8s": "kubernetes",
    "react.js": "react",
    "reactjs": "react",
    "nextjs": "next.js",
    "vuejs": "vue",
    "vue.js": "vue",
    "mongo": "mongodb",
    "ruby on rails": "rails",
    "ror": "rails",
    "dotnet": ".net",
    "amazon web services": "aws",
    "google cloud": "gcp",
    "google cloud platform": "gcp",
    "pyspark": "spark",
    "rest": "rest apis",
    "rest api": "rest apis",
    "restful": "rest apis",
    "github": "git",
    "llm": "llms",
}


def skill_key(skill: str) -> str:
    text = " ".join(skill.lower().split())
    return ALIASES.get(text, text)


# A skill a posting asks for that another one already shows: someone who
# uses PostgreSQL writes SQL. Keys are skill_key()s.
IMPLIED_BY: dict[str, frozenset[str]] = {
    "sql": frozenset({"postgresql", "mysql", "sqlite", "sql server", "oracle", "bigquery"}),
    "javascript": frozenset({"typescript"}),
}
