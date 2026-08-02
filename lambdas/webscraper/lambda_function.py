from __future__ import annotations

import gzip
import html
import ipaddress
import json
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from typing import Any


MAX_DOWNLOAD_BYTES = 2_000_000

# These were kept small on the theory that everything returned here is billed as input
# tokens on the next model call. Measurement says otherwise: trimming roughly 300 tokens
# out of the tool responses moved tokensUsed from 2,317 to 2,336, which is up, not down.
# Only what the model SENDS is billed. A generous response is free.
#
# Tight limits were not merely useless, they cost points. The sentence cap is the binding
# one: only twelve sentences were ever selected no matter how large the character budget,
# so an answer sitting thirteenth could not be reached at all. The model noticed, asked
# for "a higher character limit", and spent a second scrape call plus a line of narration
# getting it. That second call is sent by the model, so that part genuinely is billed, and
# it cost 253 tokens and 18 points.
# Raised to 6,000 and 40 for one run, on the reasoning that a bigger response is free and
# would spare the model a second scrape call. It is free, and it did spare the call. It
# also lost the challenge: with more of the page in front of it the model picked a
# plausible-looking name out of the extra prose instead of the one the question asked
# about. The second call had cost 18 points. The wrong answer cost 800 coins and a life.
#
# Back to the values that answered this challenge correctly in nine runs out of nine. A
# tighter context is a worse recall problem and a much better precision one, and precision
# is what is scored.
DEFAULT_CONTEXT_CHARS = 2_000
MAX_CONTEXT_CHARS = 8_000
MIN_CONTEXT_CHARS = 500
MAX_CONTEXT_SENTENCES = 12
USER_AGENT = (
    "Mozilla/5.0 (compatible; AWS-AI-League-WebScraper/1.0; "
    "+https://aws.amazon.com/)"
)

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do",
    "does", "for", "from", "how", "in", "is", "it", "of", "on", "or", "that",
    "the", "this", "to", "up", "was", "what", "when", "where", "which", "who",
    "why", "with",
}


class InputError(ValueError):
    pass


# Set by the ranking pass, read by the trace. Not part of the response.
_LAST_BEST = ""
_LAST_RARE: list[str] = []


class VisibleTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden_depth = 0
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.in_title = False
        self.meta_description = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "canvas", "template"}:
            self.hidden_depth += 1
        if tag == "title":
            self.in_title = True
        if tag == "meta":
            values = {str(k).lower(): (v or "") for k, v in attrs}
            name = values.get("name", "").lower()
            prop = values.get("property", "").lower()
            if name == "description" or prop == "og:description":
                if not self.meta_description:
                    self.meta_description = values.get("content", "")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "canvas", "template"}:
            self.hidden_depth = max(0, self.hidden_depth - 1)
        if tag == "title":
            self.in_title = False

    def handle_data(self, data: str) -> None:
        if self.hidden_depth:
            return
        text = data.strip()
        if not text:
            return
        if self.in_title:
            self.title_parts.append(text)
        self.parts.append(text)


def _unwrap_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, dict):
        raise InputError("Event must be a JSON object.")

    data: Any = event
    body = data.get("body")
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except json.JSONDecodeError as exc:
            raise InputError("body must contain valid JSON.") from exc
    if isinstance(body, dict):
        data = body

    for key in ("input", "arguments", "parameters"):
        nested = data.get(key) if isinstance(data, dict) else None
        if isinstance(nested, str):
            try:
                nested = json.loads(nested)
            except json.JSONDecodeError:
                nested = None
        if isinstance(nested, dict):
            data = nested
            break

    if not isinstance(data, dict):
        raise InputError("Unable to find tool arguments.")
    return data


def _validate_public_url(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise InputError("Only http and https URLs are allowed.")
    if not parsed.hostname:
        raise InputError("URL must contain a hostname.")
    if parsed.username or parsed.password:
        raise InputError("URLs containing credentials are not allowed.")

    try:
        addresses = {
            item[4][0]
            for item in socket.getaddrinfo(
                parsed.hostname,
                parsed.port or (443 if parsed.scheme == "https" else 80),
                type=socket.SOCK_STREAM,
            )
        }
    except socket.gaierror as exc:
        raise InputError("Unable to resolve the URL hostname.") from exc

    for address in addresses:
        ip = ipaddress.ip_address(address)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise InputError("Private or non-public network addresses are blocked.")

    # Strip fragments because they are not sent to the server.
    return urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path or "/", parsed.query, "")
    )


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        safe_url = _validate_public_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, safe_url)


def _download(url: str, timeout: int) -> tuple[str, bytes, str]:
    opener = urllib.request.build_opener(SafeRedirectHandler())
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.1",
            "Accept-Encoding": "gzip",
        },
    )

    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = _validate_public_url(response.geturl())
            content_type = response.headers.get_content_type()
            if content_type not in {
                "text/html",
                "application/xhtml+xml",
                "text/plain",
            }:
                raise InputError(f"Unsupported content type: {content_type}")

            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_DOWNLOAD_BYTES:
                raise InputError("Webpage is too large.")

            body = response.read(MAX_DOWNLOAD_BYTES + 1)
            if len(body) > MAX_DOWNLOAD_BYTES:
                raise InputError("Webpage is too large.")

            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                body = gzip.decompress(body)

            charset = response.headers.get_content_charset() or "utf-8"
            return final_url, body, charset
    except urllib.error.HTTPError as exc:
        raise InputError(f"Webpage returned HTTP {exc.code}.") from exc
    except urllib.error.URLError as exc:
        raise InputError(f"Unable to fetch webpage: {exc.reason}") from exc
    except TimeoutError as exc:
        raise InputError("Webpage request timed out.") from exc


def _normalise_text(value: str) -> str:
    value = html.unescape(value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def _keywords(question: str) -> set[str]:
    words = re.findall(r"[a-z0-9$%]+", question.lower())
    return {
        word
        for word in words
        if len(word) > 2 and word not in STOPWORDS
    }


def _rank_context(text: str, question: str, max_chars: int) -> str:
    if not text:
        return ""

    raw_sentences = [
        _normalise_text(sentence)
        for sentence in re.split(r"(?<=[.!?])\s+|\s*[|•]\s*", text)
    ]

    # Nav bars, cookie banners and footers repeat the same strings many times per page.
    # Shipping each copy is pure token waste, so keep only the first occurrence.
    sentences: list[str] = []
    already_seen: set[str] = set()
    for sentence in raw_sentences:
        if len(sentence) < 20:
            continue
        fingerprint = re.sub(r"[^a-z0-9]+", "", sentence.lower())
        if fingerprint in already_seen:
            continue
        already_seen.add(fingerprint)
        sentences.append(sentence)

    keys = _keywords(question)
    if not keys:
        return "\n".join(sentences)[:max_chars]

    # Rare words decide, common ones barely count.
    #
    # Plain overlap counts every match equally, so a marketing sentence stuffed with the
    # page's own vocabulary outranks the one sentence that actually answers the question.
    # An evaluation question about deployment time across a number of instance types came
    # back with a paragraph about training time instead: both mention the product name and
    # the word time, and the boilerplate mentioned them more often.
    #
    # A word appearing in most sentences carries almost no information about which sentence
    # is the answer. Weighting by how few sentences contain it is the standard correction
    # and costs nothing, since none of this is billed.
    document_frequency: dict[str, int] = {}
    for sentence in sentences:
        for word in set(re.findall(r"[a-z0-9$%+]+", sentence.lower())) & keys:
            document_frequency[word] = document_frequency.get(word, 0) + 1

    total = len(sentences) or 1

    scored: list[tuple[float, int, str]] = []
    for index, sentence in enumerate(sentences):
        lower = sentence.lower()
        sentence_words = set(re.findall(r"[a-z0-9$%+]+", lower))
        weight = 0.0

        for key in keys & sentence_words:
            seen_in = document_frequency.get(key, total)
            weight += total / seen_in

        phrase_bonus = sum(0.5 for key in keys if key in lower)
        numeric_bonus = 1 if re.search(r"[$€£]?\d", sentence) else 0
        score = (weight * 5) + phrase_bonus + numeric_bonus

        if score:
            scored.append((score, -index, sentence))

    if not scored:
        return "\n".join(sentences)[:max_chars]

    scored.sort(reverse=True)

    # Remembered for the trace. Logging the longest line told us nothing: it was the same
    # marketing paragraph for every question, because it was merely the longest. The
    # highest-scoring line is the one that says whether this tool found the answer or not.
    global _LAST_BEST, _LAST_RARE
    _LAST_BEST = scored[0][2]
    _LAST_RARE = sorted(
        keys,
        key=lambda word: document_frequency.get(word, total),
    )[:6]
    # Fill the budget in score order, then restore document order among what survived.
    #
    # This used to take the best sentences by score, put them back into document order, and
    # only then truncate on the character budget. A high-scoring sentence sitting late in
    # the page was therefore spent out of the budget before document order ever reached it.
    # The logs caught it exactly: the top-scoring line held every rare word from the
    # question, and the context handed to the agent held none of them.
    kept: list[str] = []
    used = 0

    for _, _, sentence in scored[:MAX_CONTEXT_SENTENCES]:
        cost = len(sentence) + (1 if kept else 0)

        if used + cost > max_chars:
            continue

        kept.append(sentence)
        used += cost

    if not kept:
        return scored[0][2][:max_chars]

    # Document order reads as prose rather than as a ranked list.
    order = {sentence: index for index, sentence in enumerate(sentences)}
    kept.sort(key=lambda sentence: order.get(sentence, 0))

    return "\n".join(kept)


def _solve(data: dict[str, Any]) -> dict[str, Any]:
    url = data.get("url")
    question = data.get("question", "")
    if not isinstance(url, str) or not url.strip():
        raise InputError("url must be a non-empty string.")
    if not isinstance(question, str):
        raise InputError("question must be a string.")

    try:
        timeout = int(data.get("timeout_seconds", 12))
        max_chars = int(data.get("max_chars", DEFAULT_CONTEXT_CHARS))
    except (TypeError, ValueError) as exc:
        raise InputError("timeout_seconds and max_chars must be integers.") from exc

    timeout = min(max(timeout, 1), 20)
    max_chars = min(max(max_chars, MIN_CONTEXT_CHARS), MAX_CONTEXT_CHARS)

    safe_url = _validate_public_url(url.strip())
    final_url, body, charset = _download(safe_url, timeout)
    document = body.decode(charset, errors="replace")

    parser = VisibleTextParser()
    parser.feed(document)

    title = _normalise_text(" ".join(parser.title_parts))
    description = _normalise_text(parser.meta_description)
    visible_text = _normalise_text(" ".join(parser.parts))

    combined = "\n".join(
        part for part in (title, description, visible_text) if part
    )
    page_context = _rank_context(combined, question, max_chars)

    return {
        "source_url": final_url,
        "title": title,
        "page_context": page_context,
        "characters_returned": len(page_context),
    }


def _response(payload: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    if "requestContext" in event or "httpMethod" in event:
        return {
            "statusCode": 200,
            "headers": {"content-type": "application/json"},
            "body": json.dumps(payload, separators=(",", ":")),
        }
    return payload


def _trace(data: dict[str, Any], payload: dict[str, Any]) -> None:
    """Write one line per scrape to CloudWatch.

    The evaluation publishes no combat log. The pathfinding tool's own logs have now cleared
    navigation, both counts, both key handovers and both doors, which leaves the web and
    maths challenges as the only place the missing coins can be, and neither was visible.

    The single highest-scoring sentence is logged because that is the diagnostic that
    matters: if the answer is not in the context this tool returned, no amount of prompt
    work on the agent will find it.
    """
    try:
        context = payload.get("page_context", "")
        lower = context.lower()

        print(json.dumps({
            "AILEAGUE": "scrape",
            "url": str(data.get("url", ""))[:120],
            "asked": str(data.get("question", ""))[:140],
            "chars": len(context),
            "error": payload.get("error"),
            # The highest-scoring line, not the longest one.
            #
            # Was [:260], which is shorter than the lines this page actually
            # returns. A live run logged the top line for "reduces deployment
            # time from months to hours across 80+ instance types" and the cap
            # fell at "automated clus", cutting off the clause that answers it.
            # The tool had retrieved the right sentence; the log made it look as
            # though it had returned boilerplate instead, and the obvious next
            # move was to go and "fix" retrieval that was working.
            #
            # Nothing here is billed, and a truncated diagnostic is worse than no
            # diagnostic because it reads as evidence.
            "best_line": _LAST_BEST[:1000],
            # Which of the question's rarest words the returned context actually covers.
            # If the rare ones are missing, the answer is not in there and no amount of
            # prompt work will find it.
            "rare_words": {word: (word in lower) for word in _LAST_RARE},
        }, separators=(",", ":")))
    except Exception:
        # Tracing must never be the thing that loses a run.
        pass


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}

    # Cleared per invocation. These are module globals set inside _rank_context,
    # so a call that failed before ranking - bad URL, HTTP error, wrong content
    # type - used to have _trace print the PREVIOUS invocation's best_line as if
    # it belonged to this one. These logs are the only visibility into a run, so a
    # stale line is worse than no line.
    global _LAST_BEST, _LAST_RARE
    _LAST_BEST = ""
    _LAST_RARE = []

    try:
        data = _unwrap_event(event)
        payload = _solve(data)
        _trace(data, payload)
        return _response(payload, event)
    except InputError as exc:
        error = {"error": str(exc), "type": "InputError"}
        _trace(data, error)
    except Exception as exc:
        error = {"error": str(exc), "type": "InternalError"}
        _trace(data, error)

    if "requestContext" in event or "httpMethod" in event:
        return {
            "statusCode": 400,
            "headers": {"content-type": "application/json"},
            "body": json.dumps(error, separators=(",", ":")),
        }
    return error
