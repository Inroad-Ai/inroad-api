"""Raw scraped/mechanical results to a synthesized CompanyProfile. One LLM
call, after every source in the Stage 1 fan-out has settled - this needs
their output as input, so it can't run alongside them."""

from __future__ import annotations

from app.core.llm.base import BaseLLMProvider, LLMInvalidResponseError
from app.schemas.dossier import (
    CompanyProfile,
    HiringResult,
    HomepageResult,
    LinkedInCompanyResult,
    NewsResult,
)

_PROMPT = (
    "Write a company profile from the research below. Use only what is "
    "given here - do not infer, guess, or invent anything not stated. "
    "Always write every field in English, even when the source material "
    "below is in another language - translate, do not transliterate or "
    "leave untranslated.\n\n"
    "Rules:\n"
    "- what_it_does and problem_solved: one or two plain sentences each, "
    "reflecting the company's own framing rather than generic marketing "
    "language.\n"
    "- introduction: two or three sentences of newcomer-friendly context "
    "(what kind of company, what stage, what industry).\n"
    "- tech_stack: technologies, frameworks, databases, or infra the "
    "company's own product is actually built with. Draw primarily from "
    "'Job posting requirements' if given - combine what is named across "
    "every posting listed there, since one posting only covers one team's "
    "stack, not the whole company's. Only fall back to something explicitly "
    "stated elsewhere (e.g. 'built on AWS', 'powered by Kubernetes') when no "
    "job postings are given. Never list a payment method or integration "
    "offered to the company's own customers (Apple Pay, Google Pay, Visa, "
    "PayPal are not tech stack, even when they appear on the page), and "
    "never a marketing, analytics, or support tool spotted on the homepage "
    "(HubSpot, Intercom, Segment, Google Tag Manager) unless a job posting "
    "names it as part of the engineering stack. Do not guess a stack from "
    "the company's category.\n"
    "- company_size and funding: only if explicitly stated somewhere in "
    "the input. Omit otherwise, do not estimate.\n"
    "- biggest_challenge: a concrete, specific challenge or priority the "
    "company appears to be facing right now, only if the input actually "
    "supports it - rapid hiring in one area signals scaling pressure, "
    "funding news states what it's earmarked for, a pivot is announced. Do "
    "not invent a generic challenge like 'competition' with nothing behind "
    "it - omit rather than guess.\n"
    "- why_reach_out_now: one sentence on why this company is worth "
    "contacting right now specifically - the hook an outreach message "
    "would open with (a funding round, a hiring push, a launch, expansion "
    "news). Omit if nothing in the input gives a real reason for 'now'.\n"
    "- Omit any field the input gives you no basis for.\n\n"
    "{sections}"
)

# Below this, too little was scraped for an empty profile to be evidence of
# anything. Above it, an empty profile means the model failed, not that
# there was nothing to say (same reasoning as resume_parse's threshold).
_MIN_INPUT_FOR_EMPTINESS_CHECK = 200


def _section(title: str, body: str) -> str:
    return f"## {title}\n{body}\n\n" if body else ""


def _build_sections(
    homepage: HomepageResult | None,
    linkedin: LinkedInCompanyResult | None,
    hiring: HiringResult | None,
    news: NewsResult | None,
) -> str:
    sections = ""
    if homepage:
        homepage_text = "\n".join(
            filter(None, [homepage.title, homepage.description, homepage.body_text])
        )
        sections += _section("Homepage", homepage_text)
    if linkedin:
        sections += _section("LinkedIn company page", linkedin.raw_text)
    if hiring and (hiring.is_hiring or hiring.sample_roles):
        roles = ", ".join(hiring.sample_roles) if hiring.sample_roles else "none listed"
        sections += _section("Hiring", f"Hiring: {hiring.is_hiring}. Sample roles: {roles}.")
        if hiring.sample_role_descriptions:
            sections += _section(
                "Job posting requirements",
                "\n".join(f"- {d}" for d in hiring.sample_role_descriptions),
            )
    if news and news.items:
        headlines = "\n".join(f"- {item.title}" for item in news.items)
        sections += _section("Recent news", headlines)
    return sections.strip()


async def synthesize_profile(
    *,
    homepage: HomepageResult | None,
    linkedin: LinkedInCompanyResult | None,
    hiring: HiringResult | None,
    news: NewsResult | None,
    provider: BaseLLMProvider,
) -> CompanyProfile | None:
    """None when there's too little scraped content to say anything - a
    normal outcome for a sparse or unreachable site, not a failure the
    caller needs to handle."""
    sections = _build_sections(homepage, linkedin, hiring, news)
    if not sections:
        return None

    profile = await provider.generate_structured(_PROMPT.format(sections=sections), CompanyProfile)
    if len(sections) >= _MIN_INPUT_FOR_EMPTINESS_CHECK and not profile.model_dump(
        exclude_defaults=True
    ):
        raise LLMInvalidResponseError(
            "Model produced an empty profile from substantial scraped content",
            details={"input_length": len(sections)},
        )
    return profile
