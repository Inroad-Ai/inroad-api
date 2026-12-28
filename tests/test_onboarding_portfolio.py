"""The portfolio reader: a person's own site, the profiles it links to, a few of its
pages and a resume file it offers. Every page, file and model is a fake; nothing
leaves the machine."""

from __future__ import annotations

import asyncio
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.llm.base import LLMError
from app.core.security import create_access_token
from app.main import app
from app.routers.onboarding import get_link_resume_provider, get_link_site_provider
from app.schemas.resume import ResumeParseResult, WorkHistoryEntry
from app.services.onboarding import link
from app.services.onboarding.sources import portfolio, site_profile
from app.utils.resume_text import PDF_CONTENT_TYPE
from tests.test_resume_parse import LONG_RESUME_LINES, FakeProvider, build_pdf

HOME = "https://ada.example/"
DESCRIPTION = "Backend engineer building payment systems."
PDF = build_pdf(LONG_RESUME_LINES)
PARSED = ResumeParseResult(
    full_name="Ada Lovelace",
    location="Berlin, Germany",
    linkedin_url="linkedin.com/in/ada-lovelace",
    github_url="https://github.com/ada",
    portfolio_url="ada.example",
    skills=["Python", " ", "PostgreSQL"],
    work_history=[WorkHistoryEntry(company="Analytical Engines", title="Staff engineer")],
)


def page(body: str, description: str = DESCRIPTION) -> str:
    return (
        f'<html><head><meta name="description" content="{description}"></head>'
        f"<body>{body}</body></html>"
    )


def html(text: str) -> httpx.Response:
    return httpx.Response(200, text=text, headers={"content-type": "text/html"})


def pdf(data: bytes = PDF, content_type: str = PDF_CONTENT_TYPE) -> httpx.Response:
    return httpx.Response(200, content=data, headers={"content-type": content_type})


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def site(pages: dict[str, httpx.Response | str], seen: list[str] | None = None):
    """A site whose paths answer from `pages`; anything else is a 404. Only the
    person's own host may be asked."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "ada.example", f"must not fetch {request.url}"
        if seen is not None:
            seen.append(request.url.path)
        found = pages.get(request.url.path)
        if found is None:
            return httpx.Response(404)
        return html(found) if isinstance(found, str) else found

    return client(handler)


def unreachable(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"must not be fetched: {request.url}")


class Down:
    def __init__(self) -> None:
        self.calls = 0

    async def generate_structured(self, prompt, schema):
        self.calls += 1
        raise LLMError("model down")


def github_profile(seen: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "html_url": "https://github.com/ada",
                "name": "Ada Lovelace",
                "company": "@engines",
                "location": "London",
                "bio": "Writes compilers.",
            },
        )

    return client(handler)


# --- anchors and links ---


def test_anchors_are_absolute_http_links_with_their_visible_text():
    body = (
        '<a href="/about">About <b>me</b></a>'
        '<a href="projects.html">Projects</a>'
        '<a href="mailto:ada@example.com">Mail</a>'
        '<a href="javascript:void(0)">Menu</a>'
        '<a href="#top">Top</a>'
        '<a href="https://github.com/ada" aria-label="GitHub"><svg></svg></a>'
        '<a href="/about#team">About again</a>'
    )
    found = portfolio.anchors(page(body), "https://ada.example/work/")
    assert [(a.url, a.text) for a in found] == [
        ("https://ada.example/about", "About me"),
        ("https://ada.example/work/projects.html", "Projects"),
        ("https://ada.example/work/", "Top"),
        ("https://github.com/ada", "GitHub"),
    ]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/ada", ("github", "https://github.com/ada")),
        ("https://www.github.com/ada/engine", ("github", "https://github.com/ada")),
        ("https://github.com/orgs/engines", None),
        ("https://github.com/features/actions", None),
        ("https://github.com/topics/python", None),
        ("https://github.com/sponsors/ada", None),
        ("https://github.com/login", None),
        ("https://linkedin.com/in/ada-l", ("linkedin", "https://www.linkedin.com/in/ada-l")),
        ("https://uk.linkedin.com/in/ada/", ("linkedin", "https://www.linkedin.com/in/ada")),
        ("https://www.linkedin.com/company/engines", None),
        ("https://x.com/ada", ("x", "https://x.com/ada")),
        ("https://mobile.twitter.com/ada_l", ("x", "https://x.com/ada_l")),
        ("https://twitter.com/intent/tweet", None),
        ("https://www.youtube.com/@ada", ("youtube", "https://www.youtube.com/@ada")),
        (
            "https://youtube.com/channel/UC123",
            ("youtube", "https://www.youtube.com/channel/UC123"),
        ),
        ("https://m.youtube.com/c/AdaTalks", ("youtube", "https://www.youtube.com/c/AdaTalks")),
        ("https://youtube.com/user/ada", ("youtube", "https://www.youtube.com/user/ada")),
        ("https://www.youtube.com/watch?v=abc", None),
        ("https://www.threads.net/@ada", ("threads", "https://www.threads.net/@ada")),
        ("https://threads.com/@ada", ("threads", "https://www.threads.com/@ada")),
        ("https://ada.example/about", None),
    ],
)
def test_profile_links_are_recognised(url, expected):
    assert portfolio.profile_link(url) == expected


def test_same_site_pages_put_about_and_resume_first_and_stop_at_three():
    found = portfolio.anchors(
        page(
            '<a href="/blog">Blog</a>'
            '<a href="/contact">Say hello</a>'
            '<a href="/work">Selected work</a>'
            '<a href="https://other.example/about">About them</a>'
            '<a href="/files/cv.pdf">CV</a>'
            '<a href="https://www.ada.example/me">About</a>'
            '<a href="/resume/">Resume</a>'
            '<a href="/#about">About</a>'
            '<a href="/projects">Projects</a>'
        ),
        HOME,
    )
    assert portfolio.pick_pages(found, HOME) == [
        "https://www.ada.example/me",
        "https://ada.example/resume/",
        "https://ada.example/contact",
    ]


def test_the_resume_link_needs_a_document_and_a_resume_word():
    found = portfolio.anchors(
        page(
            '<a href="/talk.pdf">Slides</a>'
            '<a href="https://linkedin.com/in/ada/cv.pdf">CV</a>'
            '<a href="/files/latest.docx">Download my Résumé</a>'
            '<a href="/Ada_CV.pdf">CV</a>'
        ),
        HOME,
    )
    assert portfolio.pick_resume(found) == "https://ada.example/files/latest.docx"


# --- reading the site ---


async def test_profile_links_on_the_pages_become_rows_first_one_wins():
    web = site(
        {
            "/": page(
                '<a href="https://github.com/ada/engine">Engine</a>'
                '<a href="https://github.com/someone-else">Friend</a>'
                '<a href="/about">About</a>'
            ),
            "/about": page(
                '<a href="https://www.linkedin.com/in/ada">LinkedIn</a>'
                '<a href="https://x.com/ada">X</a>'
                '<a href="https://www.youtube.com/@ada">Talks</a>'
                '<a href="https://www.threads.net/@ada">Threads</a>'
            ),
        }
    )
    out = await portfolio.read(HOME, web_http=web)
    rows = {r.key: r for r in out.rows}
    assert {k: r.value for k, r in rows.items()} == {
        "website": HOME,
        "github": "https://github.com/ada",
        "linkedin": "https://www.linkedin.com/in/ada",
        "x": "https://x.com/ada",
        "youtube": "https://www.youtube.com/@ada",
        "threads": "https://www.threads.net/@ada",
    }
    assert rows["github"].source_url == HOME
    assert rows["linkedin"].source_url == "https://ada.example/about"
    assert all(r.source == "public" and r.source_name == "Your website" for r in out.rows)
    assert out.about == DESCRIPTION and out.resume is None


async def test_no_more_than_three_extra_pages_are_read():
    seen: list[str] = []
    links = "".join(f'<a href="/about-{n}">About</a>' for n in range(6))
    await portfolio.read(HOME, web_http=site({"/": page(links)}, seen))
    assert sorted(seen) == ["/", "/about-0", "/about-1", "/about-2"]


async def test_social_links_are_never_fetched():
    web = site(
        {
            "/": page(
                '<a href="https://www.linkedin.com/in/ada/about">About</a>'
                '<a href="https://x.com/ada/resume.pdf">Resume</a>'
                '<a href="https://www.youtube.com/@ada/cv.docx">My CV</a>'
            )
        }
    )
    out = await portfolio.read(
        HOME, web_http=web, resume_provider=FakeProvider(PARSED), github_http=client(unreachable)
    )
    assert {r.key for r in out.rows} == {"website", "linkedin", "x", "youtube"}
    assert out.resume is None


async def test_role_and_employer_are_read_once_over_all_pages():
    provider = FakeProvider(
        site_profile._SiteRead(
            role="Staff engineer",
            role_evidence="Staff engineer at Analytical Engines",
            company="Analytical Engines",
            company_evidence="Analytical Engines",
        )
    )
    web = site(
        {
            "/": page('<p>Welcome to my corner of the web.</p><a href="/about">About</a>'),
            "/about": page("<p>I am a Staff engineer at Analytical Engines, building tools.</p>"),
        }
    )
    out = await portfolio.read(HOME, web_http=web, site_provider=provider)
    assert {r.key: r.value for r in out.rows} == {
        "website": HOME,
        "role": "Staff engineer",
        "company": "Analytical Engines",
    }
    assert len(provider.prompts) == 1
    assert "Welcome" in provider.prompts[0] and "Staff engineer at" in provider.prompts[0]


async def test_a_github_link_on_the_page_reads_that_profile():
    seen: list[str] = []
    web = site({"/": page('<a href="https://github.com/ada">Code</a>')})
    out = await portfolio.read(HOME, web_http=web, github_http=github_profile(seen))
    assert seen == ["/users/ada", "/users/ada/social_accounts"]
    rows = {r.key: r for r in out.rows}
    assert rows["github"].source_name == "Your website"
    assert rows["company"].value == "engines" and rows["location"].value == "London"
    assert out.name == "Ada Lovelace" and out.about == DESCRIPTION


# --- the resume file ---


async def test_a_linked_resume_is_downloaded_parsed_and_fills_the_profile():
    provider = FakeProvider(PARSED)
    web = site(
        {
            "/": page('<a href="/files/Ada_Lovelace.pdf">Download my CV</a>'),
            "/files/Ada_Lovelace.pdf": pdf(),
        }
    )
    seen: list[str] = []
    out = await portfolio.read(
        HOME, web_http=web, github_http=github_profile(seen), resume_provider=provider
    )
    file_url = "https://ada.example/files/Ada_Lovelace.pdf"
    assert len(provider.prompts) == 1 and "Ada Lovelace" in provider.prompts[0]
    assert out.resume is not None
    assert out.resume.skills == ["Python", "PostgreSQL"]
    assert out.resume.work_history[0].company == "Analytical Engines"
    rows = {r.key: r for r in out.rows}
    assert rows["linkedin"].value == "https://www.linkedin.com/in/ada-lovelace"
    assert rows["linkedin"].source_name == "Your resume"
    assert rows["linkedin"].source_url == file_url
    # The portfolio itself is the website, ahead of the one the resume names.
    assert rows["website"].value == HOME
    assert rows["website"].source_name == "Your website"
    # The resume named a GitHub profile the site did not, so that profile is read too,
    # but the resume's own GitHub link and location outrank it.
    assert seen == ["/users/ada", "/users/ada/social_accounts"]
    assert rows["github"].source_name == "Your resume"
    assert rows["location"].value == "Berlin, Germany"
    assert rows["company"].value == "engines"
    assert out.name == "Ada Lovelace"


async def test_the_resume_location_fills_an_empty_place():
    web = site({"/": page('<a href="/cv.pdf">CV</a>'), "/cv.pdf": pdf()})
    out = await portfolio.read(HOME, web_http=web, resume_provider=FakeProvider(PARSED))
    rows = {r.key: r for r in out.rows}
    assert rows["location"].value == "Berlin, Germany"
    assert rows["location"].source_url == "https://ada.example/cv.pdf"
    assert rows["github"].value == "https://github.com/ada"


async def test_a_resume_past_five_megabytes_is_not_parsed():
    big = b"%PDF" + b"0" * portfolio.MAX_RESUME_BYTES

    async def chunks():
        for start in range(0, len(big), 1024 * 1024):
            yield big[start : start + 1024 * 1024]

    for response in (
        pdf(big),
        httpx.Response(200, content=chunks(), headers={"content-type": PDF_CONTENT_TYPE}),
    ):
        provider = FakeProvider(PARSED)
        web = site({"/": page('<a href="/resume.pdf">Resume</a>'), "/resume.pdf": response})
        out = await portfolio.read(HOME, web_http=web, resume_provider=provider)
        assert out.resume is None and provider.prompts == []
        assert out.about == DESCRIPTION


@pytest.mark.parametrize(
    "response",
    [
        html("<html>not a file</html>"),
        pdf(content_type="image/png"),
        pdf(b"plain text pretending", content_type="application/octet-stream"),
        httpx.Response(404),
    ],
)
async def test_a_file_that_is_not_a_pdf_or_docx_is_ignored(response):
    provider = FakeProvider(PARSED)
    web = site({"/": page('<a href="/resume.pdf">Resume</a>'), "/resume.pdf": response})
    out = await portfolio.read(HOME, web_http=web, resume_provider=provider)
    assert out.resume is None and provider.prompts == []


async def test_a_pdf_sent_as_a_generic_download_is_read_by_its_extension():
    response = pdf(content_type="application/octet-stream")
    web = site({"/": page('<a href="/resume.pdf">Resume</a>'), "/resume.pdf": response})
    out = await portfolio.read(HOME, web_http=web, resume_provider=FakeProvider(PARSED))
    assert out.resume is not None


async def test_a_model_failure_keeps_everything_else():
    site_model, resume_model = Down(), Down()
    web = site(
        {
            "/": page(
                "<p>I am a Staff engineer at Analytical Engines, building tools.</p>"
                '<a href="https://github.com/ada">Code</a><a href="/cv.pdf">CV</a>'
            ),
            "/cv.pdf": pdf(),
        }
    )
    out = await portfolio.read(
        HOME, web_http=web, site_provider=site_model, resume_provider=resume_model
    )
    assert (site_model.calls, resume_model.calls) == (1, 1)
    assert [r.key for r in out.rows] == ["website", "github"]
    assert out.about == DESCRIPTION and out.resume is None


async def test_a_resume_that_cannot_be_read_keeps_the_rest():
    provider = FakeProvider(PARSED)
    web = site(
        {
            "/": page('<a href="https://x.com/ada">X</a><a href="/cv.pdf">CV</a>'),
            "/cv.pdf": pdf(build_pdf([])),
        }
    )
    out = await portfolio.read(HOME, web_http=web, resume_provider=provider)
    assert provider.prompts == []
    assert [r.key for r in out.rows] == ["website", "x"] and out.resume is None


async def test_a_slow_part_is_dropped_and_the_rest_kept():
    class Slow:
        async def generate_structured(self, prompt, schema):
            await asyncio.sleep(10)

    web = site(
        {
            "/": page(
                "<p>I am a Staff engineer at Analytical Engines, building tools.</p>"
                '<a href="https://x.com/ada">X</a>'
            )
        }
    )
    out = await portfolio.read(HOME, web_http=web, site_provider=Slow(), parts_seconds=0.01)
    assert [r.key for r in out.rows] == ["website", "x"] and out.about == DESCRIPTION


async def test_the_portfolio_is_the_website_even_when_github_gives_a_blog():
    def profile(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "html_url": "https://github.com/ada",
                "name": "Ada Lovelace",
                "blog": "https://github.blog",
            },
        )

    web = site({"/": page('<a href="https://github.com/ada">Code</a>')})
    out = await portfolio.read(HOME, web_http=web, github_http=client(profile))
    websites = [r for r in out.rows if r.key == "website"]
    assert [(r.value, r.source_name, r.source_url) for r in websites] == [
        (HOME, "Your website", HOME)
    ]
    assert out.rows[0].key == "website"


async def test_a_resume_name_and_location_outrank_github():
    def profile(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "html_url": "https://github.com/ada",
                "name": "A. L.",
                "location": "London",
                "company": "@engines",
            },
        )

    web = site(
        {
            "/": page('<a href="https://github.com/ada">Code</a><a href="/cv.pdf">CV</a>'),
            "/cv.pdf": pdf(),
        }
    )
    out = await portfolio.read(
        HOME,
        web_http=web,
        github_http=client(profile),
        resume_provider=FakeProvider(PARSED),
    )
    rows = {r.key: r for r in out.rows}
    assert out.name == "Ada Lovelace"
    assert rows["location"].value == "Berlin, Germany"
    assert rows["location"].source_name == "Your resume"
    # GitHub still fills what the site and resume left empty.
    assert rows["company"].value == "engines"
    assert rows["github"].source_name == "Your website"


async def test_a_site_that_gives_nothing_gives_an_empty_read():
    out = await portfolio.read(HOME, web_http=site({}))
    assert out.rows == [] and out.url is None and out.about is None


# --- a pasted link ---


async def test_a_pasted_site_returns_rows_name_and_resume_as_verified():
    web = site({"/": page('<a href="/cv.pdf">CV</a>'), "/cv.pdf": pdf()})
    out = await link.read_link(
        "ada.example",
        github_http=client(lambda r: httpx.Response(404)),
        web_http=web,
        resume_provider=FakeProvider(PARSED),
    )
    assert out.name == "Ada Lovelace" and out.about == DESCRIPTION
    assert out.resume is not None and out.resume.skills == ["Python", "PostgreSQL"]
    assert all(r.basis == "verified" for r in out.rows)
    assert {r.key for r in out.rows} == {"linkedin", "github", "website", "location"}


@pytest.fixture
def api():
    app.dependency_overrides[get_link_site_provider] = lambda: None
    app.dependency_overrides[get_link_resume_provider] = lambda: FakeProvider(PARSED)
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def test_the_link_route_returns_the_resume(api, monkeypatch):
    from app.routers import onboarding as route

    pages = {"/": page('<a href="/cv.pdf">CV</a>'), "/cv.pdf": pdf()}
    monkeypatch.setattr(route, "get_client", lambda: client(lambda r: httpx.Response(404)))
    monkeypatch.setattr(route, "get_public_web_client", lambda: site(pages))
    response = api.post(
        "/api/onboarding/lookup/link",
        json={"url": "https://ada.example"},
        headers={"Authorization": f"Bearer {create_access_token(UUID(int=1))}"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["about"] == DESCRIPTION and body["name"] == "Ada Lovelace"
    assert body["resume"]["skills"] == ["Python", "PostgreSQL"]
    assert body["resume"]["work_history"][0]["title"] == "Staff engineer"
    location = next(r for r in body["rows"] if r["key"] == "location")
    assert location["value"] == "Berlin, Germany" and location["basis"] == "verified"
