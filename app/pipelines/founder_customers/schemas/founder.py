"""The founder's onboarding profile (the pipeline's whole input) and the run
it returns: competitors and customers in one response."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StringConstraints,
    model_validator,
)

from app.pipelines.founder_customers.schemas.facts import CompanyFacts, Funding, SocialLink
from app.pipelines.founder_customers.schemas.fit import CheckResult, Fit
from app.schemas.pipeline import PipelineRunStatus

ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
CountryCode = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[A-Z]{2}$")]
TypeId = Annotated[
    str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")
]

ProductKind = Literal["software", "physical", "service"]
CustomerKind = Literal["company", "place", "community", "person"]
ExcludeKind = Literal["giants", "chains", "agencies", "competitors", "government"]

MAX_CUSTOMER_TYPES = 6


class _Strict(BaseModel):
    # A misspelt field is an error, not silently dropped: the founder would
    # think it was used.
    model_config = ConfigDict(extra="forbid")


class FounderProduct(_Strict):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
    # None for a product with no site, e.g. a physical product.
    website: HttpUrl | None = None
    one_liner: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)
    ]
    description: LongText
    category: ShortText
    features: list[ShortText] = Field(default_factory=list, max_length=30)
    works_with: list[ShortText] = Field(default_factory=list, max_length=30)
    price: ShortText | None = None
    kind: ProductKind


class CustomerType(_Strict):
    id: TypeId
    kind: CustomerKind
    name: ShortText
    description: LongText
    # What shows this kind of customer needs the product now.
    signals: list[ShortText] = Field(min_length=1, max_length=10)
    # Who to reach; for a community or a person this may name the role, e.g.
    # "Organizer", or "The creator".
    buyer_titles: list[ShortText] = Field(default_factory=list, max_length=10)


def _unique_ids(customer_types: list[CustomerType]) -> list[CustomerType]:
    ids = [customer_type.id for customer_type in customer_types]
    if len(ids) != len(set(ids)):
        raise ValueError("each customer type needs its own id")
    return customer_types


CustomerTypes = Annotated[
    list[CustomerType], Field(max_length=MAX_CUSTOMER_TYPES), AfterValidator(_unique_ids)
]


class Where(_Strict):
    scope: Literal["worldwide", "countries", "cities"]
    countries: list[CountryCode] = Field(default_factory=list, max_length=30)
    cities: list[ShortText] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def _matches_scope(self) -> Where:
        if self.scope == "countries" and not self.countries:
            raise ValueError("scope 'countries' needs at least one country code")
        if self.scope == "cities" and not self.cities:
            raise ValueError("scope 'cities' needs at least one city")
        if self.scope == "cities" and not self.countries:
            # A city name alone is ambiguous: London, GB or London, CA.
            raise ValueError("scope 'cities' needs the country code of those cities")
        return self


class Exclude(_Strict):
    companies: list[ShortText] = Field(default_factory=list, max_length=100)
    kinds: list[ExcludeKind] = Field(default_factory=list)


NotAFitReason = Literal[
    "too_big",
    "chain",
    "agency",
    "competitor",
    "government",
    "already_customer",
    "wrong_kind",
    "wrong_place",
    "other",
]


class NotAFit(_Strict):
    """A company the founder said is wrong, and why."""

    name: ShortText
    reason: NotAFitReason


class FounderProfile(_Strict):
    """Everything the pipeline needs, finished at onboarding. Competitors are
    not part of it: the pipeline finds them."""

    product: FounderProduct
    customer_types: CustomerTypes = Field(min_length=1)
    where: Where
    exclude: Exclude = Field(default_factory=Exclude)


class Proof(BaseModel):
    """An exact sentence and where it was read. Never written by a model."""

    quote: str
    url: str
    date: str | None = None


class RuleAnswer(BaseModel):
    """What a customer's own pages say about one of the founder's rules, in
    the exact words that were read."""

    id: str
    answer: Literal["yes", "no"]
    quote: str
    url: str | None = None
    date: str | None = None


# all: competitors, investors and customers. The others look for one thing.
SearchTask = Literal["all", "competitors", "investors", "check"]


class Competitor(BaseModel):
    """Found by web search, not researched: a name, its website and one line."""

    name: str
    website: str
    about: str
    facts: CompanyFacts | None = None
    # The searches that found it, newest first. Filled when a run is read.
    found_in: list[UUID] = Field(default_factory=list)


class InvestorBacking(BaseModel):
    """One competitor an investor backs, and where sourcing read it: a funding
    news result (with the words that name the investor) or the investor's own
    portfolio page."""

    competitor: str
    round: str | None = None
    source: Literal["news", "portfolio"]
    url: str
    quote: str | None = None


class Investor(BaseModel):
    """An investor that backs one or more of the founder's competitors."""

    name: str
    # angel: one person investing their own money; firm: a fund or company.
    kind: Literal["firm", "angel"] = "firm"
    backs: list[InvestorBacking]
    found_in: list[UUID] = Field(default_factory=list)


class ContactPerson(BaseModel):
    name: str
    title: str | None = None
    source_url: str
    own_site: bool
    links: list[SocialLink] = Field(default_factory=list)
    # From the founder's own Apollo account, or the public picture of the
    # GitHub page their company links to.
    headline: str | None = None
    place: str | None = None
    photo_url: str | None = None


class CompanyPerson(ContactPerson):
    """Someone at the company worth writing to, best first. `email` is only an
    address the company publishes itself."""

    email: str | None = None


class ContactEmail(BaseModel):
    value: str | None = None
    status: Literal["verified", "risky", "not_found", "not_checked"]
    # An inbox such as info@, not the person's own address.
    shared_inbox: bool = False
    # Whose answer it is. None: nobody was asked, or nobody knew.
    found_by: Literal["website", "apollo", "hunter"] | None = None


class Contact(BaseModel):
    # "phone": call the customer's listed number. "none": nothing found; the
    # founder can still reach out by hand.
    route: Literal["email", "contact_form", "join_link", "profile", "phone", "none"]
    person: ContactPerson | None = None
    email: ContactEmail | None = None
    link: str | None = None
    # The person the search chose to write to (as the people tables know them),
    # and whether anyone was found on the company's own site. The defaults keep
    # results saved before these existed readable.
    buyer_id: UUID | None = None
    people_found: bool = False


class FoundWith(BaseModel):
    """One source and the exact query or word that found a customer."""

    source: str
    query: str


class Customer(BaseModel):
    kind: CustomerKind
    name: str
    url: str | None = None
    customer_type: str
    why: str
    rank: int
    proof: list[Proof]
    # Found by a running search and not researched yet: name, website and which
    # search found it. A finished search's result never has one.
    checking: bool = False
    # False: found, but nobody read its pages and decided. A new search with
    # the "check" task does that.
    checked: bool = True
    rules: list[RuleAnswer] = Field(default_factory=list)
    # Which sources found it (job_posts, hn_posts, company_discovery,
    # web_search, competitor_customers, github, yc, betalist, overture).
    found_by: list[str] = Field(default_factory=list)
    # Which query found it, for each source.
    found_with: list[FoundWith] = Field(default_factory=list)
    # A place's listed address and business phone.
    address: str | None = None
    phone: str | None = None
    # An estimate of how many people work there, 0 when unknown.
    staff: int = 0
    funding: Funding | None = None
    # What a startup directory files it under.
    tags: list[str] = Field(default_factory=list)
    contact: Contact
    # Everyone on its own site who could decide, the contact's person first.
    people: list[CompanyPerson] = Field(default_factory=list)
    # Read from its home page; None when nobody could read it.
    facts: CompanyFacts | None = None
    # The searches that found it, newest first, and when the first of them
    # finished. Filled when a run is read.
    found_in: list[UUID] = Field(default_factory=list)
    found_at: datetime | None = None
    # Worked out when a run is read (services/fit.py), never stored by a search.
    fit: Fit | None = None
    checks: list[CheckResult] = Field(default_factory=list)


class Removed(BaseModel):
    competitors: int = 0
    chains: int = 0
    giants: int = 0
    agencies: int = 0
    closed: int = 0
    excluded: int = 0
    # Already in the founder's list from an earlier search.
    already_found: int = 0
    duplicates: int = 0
    own_product: int = 0
    not_companies: int = 0
    government: int = 0
    wrong_place: int = 0
    not_a_fit: int = 0
    # Good customers cut only because there are enough of their kind to show.
    over_the_limit: int = 0


class RunStats(BaseModel):
    candidates: int = 0
    removed: Removed = Field(default_factory=Removed)
    seconds: int | None = None
    olostep_credits: int = 0
    llm_calls: int = 0


class FounderRunProduct(BaseModel):
    name: str


class FounderResultBody(BaseModel):
    """What a finished run found: stored in founder_results, returned in
    FounderRun."""

    competitors: list[Competitor] = Field(default_factory=list)
    # Who funded those competitors, most competitors backed first.
    investors: list[Investor] = Field(default_factory=list)
    customers: list[Customer] = Field(default_factory=list)
    stats: RunStats = Field(default_factory=RunStats)
    # Why a list may be short or empty, in words for the founder.
    notes: list[str] = Field(default_factory=list)

    def decided(self) -> list[Customer]:
        """Without the ones nobody read yet: those may fit, so no count calls them found."""
        return [c for c in self.customers if c.checked]


class SearchSummary(BaseModel):
    """One finished search of the product, for the "which search" filter."""

    run_id: UUID
    finished_at: datetime | None = None
    task: SearchTask = "all"
    customers: int
    competitors: int
    investors: int


class FounderRun(FounderResultBody):
    """The one response: the run's status, and once it is done, competitors
    and customers together."""

    run_id: UUID
    status: PipelineRunStatus
    error: str | None = None
    error_code: str | None = None
    created_at: datetime
    finished_at: datetime | None = None
    product: FounderRunProduct
    # What this search was asked for.
    task: SearchTask = "all"
    # Companies the founder said are not a fit. They are left out of `customers`.
    left_out: list[NotAFit] = Field(default_factory=list)
    # While the search runs: what it is doing, stage by stage (founder_progress).
    progress: list[dict[str, Any]] = Field(default_factory=list)
    # Every finished search of the product up to this one, newest first. The
    # lists above are all of them together; found_in says which found what.
    searches: list[SearchSummary] = Field(default_factory=list)
