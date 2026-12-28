"""Reference-document and DevDocs fetch vocabularies."""

from enum import Enum, StrEnum


class ReferencePageKind(str, Enum):
    """What a cached reference document is, from the fetcher's point of view.

    Raw DevDocs JSON rows ride the same cache as rendered pages; the kind is
    how a later reader tells them apart without sniffing the body.
    """

    PAGE = "page"
    INDEX = "index"
    CATALOG = "catalog"


class ReferenceCacheOutcome(StrEnum):
    """Where a reference payload's body came from.

    Present on *every* payload the fetch-through cache returns, failures
    included: without it a served-stale copy — a body and an error together —
    cannot be told apart from a success, and ``STALE_ERROR`` is the single
    deliberate case where both are non-empty.
    """

    #: Fetched over the network this call, or fetched and failed with nothing
    #: cached to fall back on. ``error`` discriminates the two.
    MISS = "miss"
    #: Served from a row still inside the TTL; no request was made.
    HIT = "hit"
    #: A conditional GET answered 304; the stored body stands, its age is reset.
    REVALIDATED = "revalidated"
    #: The refresh failed and a stale row was served instead of nothing.
    STALE_ERROR = "stale_error"


class ReferenceFetchError(StrEnum):
    """Why a reference fetch produced no fresh body.

    A payload's ``error`` contains exactly one of these values plus whatever
    detail the reason carries, so a caller can classify a failure without
    parsing prose — and so a string naming every kind at once classifies
    nothing and fails its assertion.
    """

    #: The URL, or a redirect hop, failed the SSRF guard.
    BLOCKED = "blocked"
    UNSUPPORTED_CONTENT_TYPE = "unsupported_content_type"
    TOO_LARGE = "too_large"
    #: The body arrived but extraction produced nothing; never cached, because
    #: caching an empty page would serve emptiness for a whole TTL.
    EXTRACTION_FAILED = "extraction_failed"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    #: Transport failure, timeout, or an HTTP error status.
    FETCH_ERROR = "fetch_error"
    #: An exception no path in the cache anticipated — a bug here, or an
    #: environment failure (the database refusing a commit) rather than the
    #: remote misbehaving. Kept distinct from ``FETCH_ERROR`` deliberately:
    #: flattening the two tells a caller to retry the URL when the thing that
    #: broke was us.
    INTERNAL_ERROR = "internal_error"


class DevDocsError(StrEnum):
    """Why a DevDocs search produced no results.

    Separate from ``ReferenceFetchError`` because these are the search's own
    failures, not the cache's: a docset that does not resolve is not a fetch
    problem, and flattening the two would tell a caller to retry a URL when the
    thing that failed was their argument. A transport failure underneath is
    still reported here, as ``*_UNAVAILABLE``, with the cache's own reason
    carried in the message.
    """

    #: No docset given, and the query alone cannot pick one.
    DOCSET_REQUIRED = "docset_required"
    #: A docset was named and matched nothing.
    DOCSET_UNRESOLVED = "docset_unresolved"
    #: A name matched several docsets; the caller has to choose.
    DOCSET_AMBIGUOUS = "docset_ambiguous"
    #: The catalog or index could not be fetched — the cache said why.
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    INDEX_UNAVAILABLE = "index_unavailable"
    #: The body arrived and was not the shape DevDocs documents. Never cached,
    #: for the same reason an empty page is not: a bad body kept for a TTL is a
    #: broken docset for a TTL.
    CATALOG_INVALID = "catalog_invalid"
    INDEX_INVALID = "index_invalid"
