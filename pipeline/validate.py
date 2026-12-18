"""
validate.py — Iran War Update, brief validation (failsafe stage)

Ported from the Korea/Japan digest guardrails. After the model drafts the brief,
this checks it against the collected input before anything ships. The digest step
regenerates (escalating to a stronger model) when a CRITICAL check fails.

CRITICAL (fail -> regenerate / escalate, then raise if still unresolved):
  - empty or stub-length brief (catches truncated / near-empty output)
  - a Markdown link whose URL was NOT in the collected input. This mechanically
    enforces SOURCE-OR-SKIP: the model may only link things it was given, never
    invent a URL. Matching ignores tracking params and a trailing slash, so a link the
    model copied faithfully but trimmed is accepted (and rewritten to the exact input URL).
  - fewer than half of the news bullets carrying a hyperlink. The no-fabricated-links check
    passes vacuously on a brief with NO links, which is how a link-free brief shipped on
    2026-12-18; every bullet is supposed to link its main verb.
  - missing the house-style header line

WARNING (logged, non-blocking):
  - top-level item count outside the 15-40 house target ("No developments reported."
    placeholder bullets do not count)
  - "claim" used as a reporting verb (house style avoids it to imply doubt)
  - no prestige-outlet items present in today's input (informational)

Stdlib only — no dependencies, so it runs in the dry path too.
"""

import re

# Thresholds
MIN_CHARS = 400            # below this the brief is almost certainly truncated
MIN_ITEMS_CRITICAL = 3     # fewer top-level bullets than this = incomplete
TARGET_MIN, TARGET_MAX = 15, 40   # house target; outside this is a (non-blocking) warning
# Share of news bullets that carry a hyperlink. A healthy brief links every bullet (measured
# 100% on 2026-12-17), so below half is a broken brief; below 90% is only worth a log line.
MIN_LINKED_FRACTION = 0.5
WARN_LINKED_FRACTION = 0.9

# Strong outlets we want represented when they reported a development. Matched
# (case-insensitively) against each item's `source` name.
PRESTIGE = [
    # tier one (CSIS input spec)
    "reuters", "al jazeera", "axios", "wall street journal", "wsj",
    "new york times", "nyt",
    # tier two
    "the national", "l'orient", "lorient", "times of israel", "haaretz",
    "treasury", "state department", "state.gov",
    # tier three
    "washington post", "asharq", "aawsat", "sana", "al-monitor", "al monitor",
    # other strong wires
    "associated press", "ap news", "financial times", "ft.com", "bloomberg",
    "the economist", "the guardian", "bbc", "npr",
]

_LINK_RE = re.compile(r"\[[^\]]+\]\((https?://[^)]+)\)")
_LINK_SUB_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")   # same link, text captured too
_TOP_BULLET_RE = re.compile(r"^[-*]\s+", re.MULTILINE)   # non-indented bullets only
_CLAIM_RE = re.compile(r"\bclaim(s|ed|ing)?\b", re.IGNORECASE)
_NO_NEWS_RE = re.compile(
    r"^[-*]\s+(No developments reported|Nothing to Report)\.?\s*$",
    re.IGNORECASE | re.MULTILINE)


def extract_urls(md):
    """Every Markdown-link URL in the text, in order."""
    return _LINK_RE.findall(md or "")


def _norm(url):
    """Same canonical form collect.py uses for dedupe (tracking params, www-less trailing slash,
    scheme and case dropped; content params like ?update= kept). Imported lazily so this module
    stays import-light."""
    from collect import _norm_url
    return _norm_url(url)


def _input_urls(items):
    """Map normalized URL -> the exact URL the collector gave us (first one wins)."""
    known = {}
    for it in items or []:
        u = (it.get("url") or "").strip()
        if u:
            known.setdefault(_norm(u), u)
    return known


def canonicalize_links(md, items):
    """Rewrite every link whose URL matches an input URL only after normalization (the model
    trimmed a ?utm_source=rss tail or a trailing slash) to the exact input URL, so what ships
    is the collector's own link. A URL that matches nothing is left alone for validation and
    repair to deal with."""
    known = _input_urls(items)

    def fix(m):
        exact = known.get(_norm(m.group(2)))
        return f"[{m.group(1)}]({exact})" if exact else m.group(0)

    return _LINK_SUB_RE.sub(fix, md or "")


def link_coverage(md):
    """(linked, total) over the top-level news bullets. The "Nothing to Report." placeholder
    is not news and is not counted; indented sub-bullets are not counted either."""
    linked = total = 0
    for line in (md or "").splitlines():
        if _TOP_BULLET_RE.match(line) and not _NO_NEWS_RE.match(line):
            total += 1
            if _LINK_RE.search(line):
                linked += 1
    return linked, total


def prestige_count(items):
    """How many collected items came from a prestige outlet."""
    n = 0
    for it in items:
        source = (it.get("source") or "").lower()
        if any(p in source for p in PRESTIGE):
            n += 1
    return n


def neutralize_claim(brief_md):
    """Enforce the house rule against "claim" (which implies doubt) by rewriting it to a
    neutral reporting verb. Targets only reporting-verb uses — the hyperlinked verb form
    [claimed](url) and "... claimed/claims that ..." — so genuine nouns ("territorial
    claims") and idioms ("claimed responsibility") are left untouched."""
    md = brief_md or ""
    md = re.sub(r"\[\s*claimed\s*\]", "[said]", md, flags=re.IGNORECASE)
    md = re.sub(r"\[\s*claims\s*\]", "[says]", md, flags=re.IGNORECASE)
    md = re.sub(r"\[\s*claiming\s*\]", "[saying]", md, flags=re.IGNORECASE)
    md = re.sub(r"\[\s*claim\s*\]", "[said]", md, flags=re.IGNORECASE)
    md = re.sub(r"\bclaimed that\b", "said that", md, flags=re.IGNORECASE)
    md = re.sub(r"\bclaims that\b", "says that", md, flags=re.IGNORECASE)
    return md


def repair_brief(brief_md, items):
    """Drop top-level bullets whose links are not in the input, keeping the rest.

    Used as a last resort after regeneration is exhausted: it upholds SOURCE-OR-SKIP
    (no fabricated links ship) without failing the whole brief over one bad bullet.
    A dropped bullet takes its indented sub-bullets with it.
    """
    known = _input_urls(items)
    lines = (brief_md or "").splitlines()
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if _TOP_BULLET_RE.match(line) and any(_norm(u) not in known for u in extract_urls(line)):
            i += 1
            # skip this bullet's indented sub-bullets
            while i < len(lines) and lines[i][:1] in (" ", "\t"):
                i += 1
            continue
        out.append(line)
        i += 1
    return "\n".join(out).strip()


def validate_brief(brief_md, items):
    """Check a drafted brief against the collected input.

    Returns (critical, warnings): two lists of human-readable strings. An empty
    `critical` list means the brief is safe to ship.
    """
    critical, warnings = [], []
    text = (brief_md or "").strip()

    if not text:
        return ["brief is empty"], warnings

    # Stub / truncation
    if len(text) < MIN_CHARS:
        critical.append(f"brief is only {len(text)} chars (< {MIN_CHARS}); likely truncated")

    # House header
    first_line = text.splitlines()[0]
    if "updates on the iran war" not in first_line.lower():
        critical.append(f"missing house header line (first line: {first_line[:60]!r})")

    # SOURCE-OR-SKIP: every linked URL must have come from the input (compared normalized, so
    # a faithfully copied link that lost its ?utm_source=rss tail is not "fabricated").
    known = _input_urls(items)
    unknown = [u for u in extract_urls(text) if _norm(u) not in known]
    if unknown:
        critical.append(
            f"{len(unknown)} link(s) not in the collected input (possible fabrication): "
            f"{unknown[:3]}"
        )

    # The check above passes vacuously on a brief with no links at all, so require them: every
    # news bullet should hyperlink its main verb. (2026-12-18 shipped with none.)
    linked, total = link_coverage(text)
    if total >= MIN_ITEMS_CRITICAL:
        share = linked / total
        if share < MIN_LINKED_FRACTION:
            critical.append(
                f"only {linked} of {total} news bullets carry a source hyperlink; every bullet "
                f"must link its main verb to its source URL"
            )
        elif share < WARN_LINKED_FRACTION:
            warnings.append(f"{linked} of {total} news bullets carry a hyperlink")

    # Item count (excluding "No developments reported." placeholders, which are not news)
    n_items = len(_TOP_BULLET_RE.findall(text)) - len(_NO_NEWS_RE.findall(text))
    if n_items < MIN_ITEMS_CRITICAL:
        critical.append(f"only {n_items} top-level item(s); brief looks incomplete")
    elif n_items < TARGET_MIN or n_items > TARGET_MAX:
        warnings.append(f"{n_items} items (house target is {TARGET_MIN}-{TARGET_MAX})")

    # Style
    if _CLAIM_RE.search(text):
        warnings.append('uses "claim" (house style avoids it to imply doubt)')

    # Prestige (informational only — freeform Markdown with redirect URLs cannot be
    # checked reliably, so enforcement lives in the prompt; this just flags the input)
    if prestige_count(items) == 0:
        warnings.append("no prestige-outlet items in today's input")

    return critical, warnings


# --- self-test (no API needed) --------------------------------------------
if __name__ == "__main__":
    good_items = [
        {"source": "Reuters", "url": "https://example.com/a"},
        {"source": "WSJ", "url": "https://example.com/b"},
    ]
    good = (
        "**Some updates on the Iran war (8/10):**\n\n"
        "**US**\n"
        "- On Monday, the US [said](https://example.com/a) talks continued.\n"
        "- On Monday, an official [reported](https://example.com/b) a deal was near.\n"
        + "- On Tuesday, sources [told](https://example.com/a) reporters more.\n" * 12
    )
    crit, warn = validate_brief(good, good_items)
    assert not crit, f"expected clean, got critical: {crit}"

    stub = "**Some updates on the Iran war (8/10):**"
    crit, warn = validate_brief(stub, good_items)
    assert any("truncated" in c for c in crit), crit

    fabricated = good + "- On Wed, X [said](https://fake.example/z) something.\n"
    crit, warn = validate_brief(fabricated, good_items)
    assert any("not in the collected input" in c for c in crit), crit

    no_header = "US\n- On Monday, the US [said](https://example.com/a) x.\n" * 5
    crit, warn = validate_brief(no_header, good_items)
    assert any("header" in c for c in crit), crit

    # repair drops only the bullet(s) with unknown links, keeps the rest
    mixed = (
        "**Some updates on the Iran war (8/10):**\n"
        "- On Monday, the US [said](https://example.com/a) a real thing.\n"
        "- On Monday, X [said](https://fake.example/z) a fabricated thing.\n"
        "  - a sub-bullet under the bad item\n"
        "- On Tuesday, Y [reported](https://example.com/b) another real thing.\n"
    )
    repaired = repair_brief(mixed, good_items)
    assert "fake.example" not in repaired, repaired
    assert "sub-bullet under the bad item" not in repaired, repaired
    assert "example.com/a" in repaired and "example.com/b" in repaired, repaired

    # neutralize_claim rewrites reporting-verb "claim" but leaves nouns/idioms alone
    nc = neutralize_claim(
        "- Netanyahu [claimed](u) that Iran struck.\n"
        "- Tehran claims that sanctions fail.\n"
        "- The Houthis claimed responsibility for the attack.\n"
        "- Iran renewed its territorial claims in the Gulf.\n")
    assert "[said]" in nc and "[claimed]" not in nc, nc
    assert "says that" in nc and "claims that" not in nc, nc
    assert "claimed responsibility" in nc, nc          # idiom untouched
    assert "territorial claims" in nc, nc              # noun untouched
    assert not _CLAIM_RE.search(nc.replace("claimed responsibility", "")
                                  .replace("territorial claims", "")), nc

    # --- 2026-12-18 regressions -------------------------------------------------------------
    # (1) A link-FREE brief used to pass: no links means nothing "fabricated". It must now fail.
    link_free = (
        "**Some updates on the Iran war (12/18):**\n\n**US**\n"
        + "- On Friday, Iran accused the United States of sheltering forces in hotels.\n" * 12)
    crit, warn = validate_brief(link_free, good_items)
    assert any("source hyperlink" in c for c in crit), crit
    assert link_coverage(link_free) == (0, 12), link_coverage(link_free)
    # ... while a fully linked brief, and a brief whose only gaps are placeholders, stay clean.
    assert link_coverage(good) == (14, 14), link_coverage(good)
    placeholder_ok = good + "**Lebanon**\n- Nothing to Report.\n"
    assert link_coverage(placeholder_ok) == (14, 14), link_coverage(placeholder_ok)
    assert not validate_brief(placeholder_ok, good_items)[0]
    # Mostly linked with a couple of gaps is only a warning, not a failure.
    gappy = good + "- On Friday, an unlinked bullet.\n" * 2
    crit, warn = validate_brief(gappy, good_items)
    assert not crit, crit
    assert any("carry a hyperlink" in w for w in warn), warn

    # (2) A link the model copied but trimmed (tracking tail dropped, trailing slash) is NOT
    # a fabrication, and is rewritten to the collector's exact URL.
    rss_items = [{"source": "Social News XYZ",
                  "url": "https://www.socialnews.xyz/2026/12/18/houthis-taiz/"
                         "?utm_source=rss&utm_medium=rss&utm_campaign=houthis-taiz"}]
    trimmed = ("**Some updates on the Iran war (12/18):**\n"
               "- On Friday, Houthis [said](https://www.socialnews.xyz/2026/12/18/houthis-taiz) x.\n" * 4)
    assert not [c for c in validate_brief(trimmed, rss_items)[0] if "not in the collected" in c]
    fixed = canonicalize_links(trimmed, rss_items)
    assert fixed.count("?utm_source=rss&utm_medium=rss&utm_campaign=houthis-taiz") == 4, fixed
    # A different outlet's address is still caught, and left untouched by canonicalize_links
    # (today's invented reuters.com URL for an item that was really an al-monitor.com one).
    am_items = [{"source": "Al-Monitor",
                 "url": "https://www.al-monitor.com/originals/2026/12/iraqi-leader-visits"}]
    invented = ("**Some updates on the Iran war (12/18):**\n"
                "- On Friday, Iraq's PM [visited](https://www.reuters.com/world/iraqi-leader-visits-2026-12-18/) it.\n" * 4)
    assert any("not in the collected" in c for c in validate_brief(invented, am_items)[0])
    assert canonicalize_links(invented, am_items) == invented
    # Repair uses the same matching: keeps the trimmed-but-real bullet, drops the invented one.
    both = trimmed.splitlines()[1] + "\n" + invented.splitlines()[1]
    rep = repair_brief(both, rss_items + am_items)
    assert "socialnews" in rep and "reuters.com" not in rep, rep

    print("validate.py self-test passed")
