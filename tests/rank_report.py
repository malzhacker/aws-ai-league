"""Show how _rank_context scores a real page, ranked, with lengths.

The combat log records the single best line. When that line is wrong, this shows
why, and whether the right line was present but outranked.

    python3.12 tests/rank_report.py <url> "<question>"
"""
import importlib.util
import os
import re
import sys

BASE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "lambdas")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ws = load("ws", f"{BASE}/webscraper/lambda_function.py")


def sentences_of(text):
    raw = [ws._normalise_text(s)
           for s in re.split(r"(?<=[.!?])\s+|\s*[|\u2022]\s*", text)]
    out, seen = [], set()
    for s in raw:
        if len(s) < 20:
            continue
        fp = re.sub(r"[^a-z0-9]+", "", s.lower())
        if fp in seen:
            continue
        seen.add(fp)
        out.append(s)
    return out


def report(url, question, top=6):
    safe = ws._validate_public_url(url)
    final, body, charset = ws._download(safe, 15)
    parser = ws.VisibleTextParser()
    parser.feed(body.decode(charset, errors="replace"))

    combined = "\n".join(p for p in (
        ws._normalise_text(" ".join(parser.title_parts)),
        ws._normalise_text(parser.meta_description),
        ws._normalise_text(" ".join(parser.parts))) if p)

    sents = sentences_of(combined)
    keys = ws._keywords(question)

    df = {}
    for s in sents:
        for w in set(re.findall(r"[a-z0-9$%+]+", s.lower())) & keys:
            df[w] = df.get(w, 0) + 1
    total = len(sents) or 1

    scored = []
    for i, s in enumerate(sents):
        low = s.lower()
        words = set(re.findall(r"[a-z0-9$%+]+", low))
        weight = sum(total / df.get(k, total) for k in keys & words)
        score = (weight * 5) + sum(0.5 for k in keys if k in low) \
            + (1 if re.search(r"[$\u20ac\u00a3]?\d", s) else 0)
        if score:
            scored.append((score, -i, s))
    scored.sort(reverse=True)

    print("=" * 78)
    print("Q:", question)
    print(f"   {len(sents)} candidate sentences | question keywords: {sorted(keys)}")
    print("-" * 78)
    for rank, (score, negi, s) in enumerate(scored[:top], 1):
        norm = score / (len(s) ** 0.5)
        print(f"  #{rank}  raw={score:7.1f}  len={len(s):4d}  "
              f"norm={norm:6.2f}")
        print(f"       {s[:200]}")
    return scored


if __name__ == "__main__":
    if len(sys.argv) >= 3:
        report(sys.argv[1], sys.argv[2])
    else:
        report("https://aws.amazon.com/sagemaker/ai",
               "what feature can reduce training time by up to 40%")
        report("https://aws.amazon.com/sagemaker/ai",
               "feature reduces deployment time from months to hours "
               "across 80+ instance types")
