"""Is a contact message a sales pitch?

What the form gets is mostly SEO, guest posts, traffic, domain renewals and
web design, sold to whoever owns the site. A message is spam only when it
both names one of those and pitches it to the reader, and even then needs
more signs to reach the limit. A real enquiry marked as spam is far worse
than spam in the inbox, so signs that somebody is asking for work, hiring or
studying count against it.
"""
import re
import unicodedata

LIMIT = 5


def _any(*patterns):
    return re.compile("|".join(patterns), re.IGNORECASE)


# What is being sold. Without one of these a message is never spam.
_TOPICS = [
    # "Seo" is also a Korean name, so the lower case word needs company.
    re.compile(
        r"\bSEO\b"
        r"|(?i:\bseo (?:services?|experts?|audit|packages?|report|agency|company|strategy"
        r"|plans?)\b)"
        r"|(?i:\bsearch engine (?:optimi[sz]ation|rankings?|submission)\b)"
    ),
    _any(r"\b(?:rank|ranking|rankings)\b[^.!?\n]{0,30}\bgoogle\b",
         r"\bgoogle(?:'s)? (?:search )?(?:rank|ranking|rankings)\b",
         r"\b(?:first|top|1st) page\b[^.!?\n]{0,20}\bgoogle\b"),
    _any(r"\bback ?links?\b", r"\blink[- ](?:building|insertions?|exchange)\b",
         r"\bdo-?follow\b", r"\bdomain authority\b"),
    _any(r"\bguest (?:post|posts|posting|article|articles|blogging)\b",
         r"\bsponsored (?:post|article|content)\b"),
    _any(r"\b(?:web ?site|web|organic|targeted|boost your|increase your) (?:traffic|visitors)\b"),
    _any(r"\byour domain\b[^!?\n]{0,60}\b(?:expir\w+|renew\w*)\b",
         r"\brenew your domain\b", r"\bdomain (?:name )?(?:renewal|expiration)\b"),
    _any(r"\bweb ?(?:site)? (?:re)?(?:design|development)\b", r"\bredesign your (?:web ?)?site\b"),
    _any(r"\bdigital marketing\b"),
]

# What a pitch says it will improve. Not just "your": friends offer to improve
# your slides.
_GAINS = (r"your (?:\w+ ){0,2}(?:rank\w*|traffic|visibility|seo|google|search|web ?site|site|domain"
          r"|business|sales|revenue|leads|online)\b")

# The sender will do something to the reader's site or its numbers, or sells
# what nobody with an honest enquiry sells. Without one of these a message is
# never spam: honest senders have an agency, a price and a link too. Kept to
# the words of the trade: "we can get you a ticket" is not a pitch.
_PITCH = _any(
    r"\b(?:i|we)(?:'ll| can| could| will|'d like to|'d love to| would like to| would love to"
    r"| want to) (?:also )?(?:help you (?:to )?)?(?:(?:improve|boost|increase|rank|grow|redesign) "
    + _GAINS +
    r"|reach the (?:first|top)\b|build you a\b|get you (?:more|high|real|quality|targeted)\b)",
    # "They will" is somebody passing on a pitch they were sent.
    r"(?<!\bthey )\bwill (?:boost|increase|improve|grow) " + _GAINS,
    # Plural, so "a guest post fee" is not one.
    r"\b(?:i|we) (?:offer|provide|sell) (?:\w+ ){0,3}(?:guest post(?:s|ing)|back ?links|link insertions?"
    r"|traffic(?! data)|search engine submission)\b",
    r"\bwith (?:a|one) do-?follow (?:back ?)?link\b",
    r"\b(?:visitors|traffic) to your (?:web ?)?site (?:for|at) (?:only |just )?[$\u20ac\u00a3]",
    r"\bsend you a free (?:\w+ )?(?:audit|report|analysis)\b",
    r"\bfinal notice\b[^\n]{0,40}\byour domain\b", r"\byour domain\b[^\n]{0,80}\bfinal notice\b",
)
# Weaker: plenty of honest senders have an agency too.
_SERVICES = _any(
    r"\bour (?:services|packages|agency|company|plans)\b", r"\b(?:we|i) (?:offer|provide|speciali[sz]e)\b",
    r"\bwe are an? [^.!?\n]{0,40}\b(?:company|agency)\b", r"\bi am an? [^.!?\n]{0,20}\bexpert\b",
    r"\b(?:guest|sponsored) (?:posts?|articles?|posting)\b[^.!?\n]{0,40}\b(?:on|for) your (?:web ?site|site|blog)\b",
)
_YOUR_SITE = _any(r"\byour (?:web ?site|site|domain|web ?page|blog|business)\b", r"\bsites like yours\b")

# How pitches close. Each counts once, up to two.
_SALES_TALK = [
    _any(r"\bfree (?:seo |website |site )?(?:audit|report|quote|consultation|analysis|proposal)\b",
         r"\bfree of cost\b", r"\bno obligation\b"),
    # A bare amount is not a sign: people offering work name one too.
    _any(r"\b(?:for|from|at|only|just) [$\u20ac\u00a3] ?\d", r"\b(?:low|fixed) (?:price|cost)s?\b",
         r"\baffordable\b", r"\d ?% off\b", r"\bpric(?:es|ing)\b", r"\bpay per post\b"),
    _any(r"\bguaranteed?\b", r"\bmoney back\b", r"\bwithin \d+ (?:days|hours|weeks)\b"),
    _any(r"\b(?:order|pay|act|buy) now\b", r"\bfinal notice\b", r"\bclick here\b",
         r"\breply (?:yes|stop)\b", r"\bunsubscribe\b", r"\bopt[- ]?out\b", r"\bwhats ?app\b"),
    _any(r"\b(?:unique|high[- ]quality) (?:content|articles?)\b", r"\bhigh[- ]authority\b",
         r"\bhow much do you charge for\b"),
]

_LINK = _any(r"\bhttps?://", r"(?<![/.\w])www\.")

# Somebody asking for the owner's time, not selling theirs.
_ASKING = _any(
    r"\b(?:we|i) need\b", r"\b(?:i'm|i am|we're|we are|are) looking for\b",
    r"\b(?:can|could) you (?:help (?:us|me)|build)\b", r"\byour (?:usual )?(?:rates?|availability)\b",
    r"\bdo you take on\b", r"\bhire (?:you|an?|someone)\b", r"\boffer you\b", r"\bwe pay\b", r"\binvite you\b",
    r"\b(?:for|on) our [^.!?\n]{0,20}\bblog\b", r"\bhow much would you\b", r"\bour (?:web ?site|site) is\b",
)
_WORK_OR_STUDY = _any(
    r"\brecruit(?:er|ers|ing|ment)\b", r"\binterview\b", r"\bresume\b", r"\br\u00e9sum\u00e9\b", r"\bcv\b",
    r"\bjob (?:description|opening|posting)\b", r"\bhiring\b", r"\b(?:the|a|this|our|senior|junior) role\b",
    r"\brole:", r"\bfreelancer\b", r"\bintern(?:ship)?\b", r"\bstudents?\b",
    r"\bprofessor\b", r"\bthesis\b", r"\btutorial\b", r"\byour paper\b", r"\bconference\b",
)


def looks_like_spam(name, email, message):
    # The name and address are not scored: "marketing" in an address says
    # where somebody works, and "Seo" is a surname.
    text = unicodedata.normalize("NFKC", message).replace("\u2019", "'")

    topics = sum(1 for topic in _TOPICS if topic.search(text))
    # Writing about SEO, or working in it, is not selling it.
    if not topics or not _PITCH.search(text):
        return False
    selling = (
        2
        + (1 if _SERVICES.search(text) else 0)
        + min(sum(1 for talk in _SALES_TALK if talk.search(text)), 2)
        # One point however many: people send their portfolio and a job post.
        + (1 if _LINK.search(text) else 0)
    )
    score = 2 + min(topics - 1, 2) + selling
    score += 1 if _YOUR_SITE.search(text) else 0
    score -= 3 if _ASKING.search(text) else 0
    score -= 2 if _WORK_OR_STUDY.search(text) else 0
    return score >= LIMIT
