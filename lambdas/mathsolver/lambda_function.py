from __future__ import annotations

import ast
import json
import math
import operator
import re
from typing import Any


class InputError(ValueError):
    pass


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


def _integer(text: str) -> int:
    return int(text.replace(",", "").replace("_", "").strip())


def _fib_pair(n: int, modulus: int | None = None) -> tuple[int, int]:
    """Fast doubling: returns (F(n), F(n+1))."""
    if n == 0:
        return 0, 1

    a, b = _fib_pair(n // 2, modulus)
    c = a * ((2 * b) - a)
    d = (a * a) + (b * b)

    if modulus is not None:
        c %= modulus
        d %= modulus

    if n % 2 == 0:
        return c, d

    result = (d, c + d)
    if modulus is not None:
        return result[0] % modulus, result[1] % modulus
    return result


def fibonacci(n: int, modulus: int | None = None) -> int:
    if n < 0:
        raise InputError("Fibonacci index must be non-negative.")
    if modulus is not None and modulus <= 0:
        raise InputError("Modulus must be positive.")
    return _fib_pair(n, modulus)[0]


def count_primes(lower: int, upper: int) -> int:
    if lower > upper:
        lower, upper = upper, lower
    if upper < 2:
        return 0
    if upper > 10_000_000:
        raise InputError("Prime counting is limited to 10,000,000.")

    sieve = bytearray(b"\x01") * (upper + 1)
    sieve[0:2] = b"\x00\x00"
    limit = math.isqrt(upper)
    for value in range(2, limit + 1):
        if sieve[value]:
            start = value * value
            count = ((upper - start) // value) + 1
            sieve[start : upper + 1 : value] = b"\x00" * count

    lower = max(lower, 2)
    return sum(sieve[lower : upper + 1])


_ALLOWED_BINARY = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_ALLOWED_UNARY = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _safe_eval(expression: str) -> int | float:
    if len(expression) > 300:
        raise InputError("Expression is too long.")

    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise InputError("Invalid arithmetic expression.") from exc

    def evaluate(node: ast.AST) -> int | float:
        if isinstance(node, ast.Expression):
            return evaluate(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
                raise InputError("Only numeric constants are allowed.")
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _ALLOWED_UNARY:
            return _ALLOWED_UNARY[type(node.op)](evaluate(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _ALLOWED_BINARY:
            left = evaluate(node.left)
            right = evaluate(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 10_000:
                    raise InputError("Exponent is too large.")
                if isinstance(left, (int, float)) and abs(left) > 10**9:
                    raise InputError("Power base is too large.")
            result = _ALLOWED_BINARY[type(node.op)](left, right)
            if isinstance(result, int) and result.bit_length() > 200_000:
                raise InputError("Result is too large.")
            return result
        raise InputError("Unsupported expression.")

    return evaluate(tree)


def _nth_prime(n: int) -> int:
    if n < 1:
        raise InputError("Prime index must be at least 1.")
    if n > 200_000:
        raise InputError("Prime index is limited to 200,000.")

    # Rosser's bound gives a sieve limit that is always large enough.
    limit = 16 if n < 6 else int(n * (math.log(n) + math.log(math.log(n)))) + 10
    while True:
        sieve = bytearray(b"\x01") * (limit + 1)
        sieve[0:2] = b"\x00\x00"
        for value in range(2, math.isqrt(limit) + 1):
            if sieve[value]:
                start = value * value
                sieve[start : limit + 1 : value] = b"\x00" * (
                    ((limit - start) // value) + 1
                )
        primes = [i for i, flag in enumerate(sieve) if flag]
        if len(primes) >= n:
            return primes[n - 1]
        limit *= 2


def _is_prime(value: int) -> bool:
    if value < 2:
        return False
    for small in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if value % small == 0:
            return value == small

    witness = value - 1
    power = 0
    while witness % 2 == 0:
        witness //= 2
        power += 1

    for base in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        candidate = pow(base, witness, value)
        if candidate in (1, value - 1):
            continue
        for _ in range(power - 1):
            candidate = (candidate * candidate) % value
            if candidate == value - 1:
                break
        else:
            return False
    return True


def _normalise_math_text(question: str) -> str:
    """Turn an English maths question into something with digits and operators in it.

    The tool used to depend on the agent rewriting the words first. That works until the
    wording changes, and then a question the tool could have answered comes back as
    "unsupported" instead. Normalising here means the wording is this function's problem
    rather than the model's.
    """
    text = question.lower().strip()
    text = text.replace(",", "").replace("_", "")

    # "15% of 200" is a multiplication, not a modulo.
    #
    # The character sanitiser at the end of _solve_question keeps %, and
    # _safe_eval maps ast.Mod to the modulo operator, so this question used to
    # evaluate 15 % 200 and answer 15 instead of 30. No error was raised, which
    # by this file's own standard is the worst thing it can produce: a wrong
    # number that looks right, with nothing downstream able to tell.
    #
    # Rewritten here, before the sanitiser ever sees the percent sign. A bare
    # "17 % 5" is left alone, because there the symbol really does mean modulo.
    text = re.sub(
        r"(\d+(?:\.\d+)?)\s*(?:%|percent|per\s*cent)\s+of\s+",
        r"(\1/100)*",
        text,
    )

    # The instruction about how many digits to return is not part of the sum, and its
    # number must not be swept into the expression. "2 to the power 500? last 6 digits"
    # became "2**500 6", which parses as nothing at all.
    text = DIGIT_REQUEST_RE.sub(" ", text)

    # A remainder question is a modulo question. Rewrite it before "divided by" is turned
    # into a division sign, or the modulus becomes a fraction.
    text = re.sub(
        r"\bremainder\s+(?:when|of)\s+(.+?)\s+(?:is\s+)?divided\s+by\s+",
        r"\1 modulo ",
        text,
    )

    # "10 to the 9th", "10 to the power of 9", "10 raised to 9".
    # Covers "10 to the 9th", "2 to the power of 50", "2 to the power 100",
    # "7 to the 100th power" and "2 raised to 50". The words power and of are both
    # optional and both orders occur, which is why they are separate optional groups
    # rather than a list of fixed phrases.
    text = re.sub(
        r"(\d+)\s*(?:to the|raised to)\s+(?:the\s+)?(?:power\s+(?:of\s+)?)?"
        r"(\d+)\s*(?:st|nd|rd|th)?\s*(?:power)?",
        # The trailing space matters. Without it the optional suffix groups swallow the
        # gap before the next word and produce things like 2**50modulo, which hides the
        # modulus and silently answers the wrong question.
        r"\1**\2 ",
        text,
    )
    text = text.replace("^", "**")

    text = re.sub(r"\bplus\b", "+", text)
    text = re.sub(r"\bminus\b", "-", text)
    text = re.sub(r"\b(?:times|multiplied by)\b", "*", text)
    text = re.sub(r"\bdivided by\b", "/", text)

    return re.sub(r"\s+", " ", text).strip()


def _split_modulus(text: str) -> tuple[str, int | None]:
    """Separate a question from its modulus, evaluating the modulus as an expression.

    A modulus is often written as a sum, and taking only its first number produces a
    silently wrong answer rather than an error.
    """
    match = re.search(r"\b(?:modulo|mod)\b", text)

    if not match:
        return text, None

    left = text[: match.start()]
    right = text[match.end() :]
    expression = re.sub(r"[^0-9+\-*/%().\s]", " ", right).strip()

    if expression:
        try:
            return left, int(_safe_eval(expression))
        except (InputError, ZeroDivisionError, ValueError, TypeError):
            pass

    digits = re.findall(r"\d+", right)
    return left, int(digits[0]) if digits else None


def _factorial_mod(n: int, modulus: int) -> int:
    result = 1
    for value in range(2, n + 1):
        result = (result * value) % modulus
    return result


def _solve_question(question: str) -> int | float | str:
    text = _normalise_math_text(question)
    body, modulus = _split_modulus(text)

    if modulus is not None and modulus <= 0:
        raise InputError("Modulus must be positive.")

    # Fibonacci
    fib = re.search(r"(\d+)\s*(?:st|nd|rd|th)?\s+fibonacci", body)
    if fib:
        return fibonacci(int(fib.group(1)), modulus)

    # Sum of the digits of something
    digits_of = re.search(r"sum of (?:the )?digits of (.+)", body)
    if digits_of:
        expression = re.sub(r"[^0-9+\-*/%().\s]", " ", digits_of.group(1)).strip()
        value = int(_safe_eval(expression))
        total = sum(int(char) for char in str(abs(value)))
        return total % modulus if modulus else total

    # How many primes below / under / up to / less than N, or between A and B
    primes_between = re.search(
        r"prime.*?(?:between|from)\s+(-?\d+)\s+(?:and|to)\s+(-?\d+)", body
    )
    if primes_between and re.search(r"how many|count|number of", body):
        return count_primes(
            int(primes_between.group(1)), int(primes_between.group(2))
        )

    primes_below = re.search(
        r"prime.*?(?:below|under|less than|up to|at most|smaller than)\s+(\d+)", body
    )
    if primes_below and re.search(r"how many|count|number of", body):
        upper = int(primes_below.group(1))
        # "below N" excludes N itself; "up to" and "at most" include it.
        if re.search(r"below|under|less than|smaller than", body):
            upper -= 1
        return count_primes(2, upper)

    # The Nth prime
    nth_prime = re.search(r"(\d+)\s*(?:st|nd|rd|th)\s+prime", body)
    if nth_prime:
        result = _nth_prime(int(nth_prime.group(1)))
        return result % modulus if modulus else result

    # Is N prime
    #
    # Answered with int(...) until now, so the agent replied "1" to a yes/no
    # question. The prompt returns response.answer verbatim and is forbidden from
    # reformatting it, so the wording has to be right here.
    primality = re.search(r"\bis\s+(\d+)\s+(?:a\s+)?prime", body)
    if primality:
        return "Yes" if _is_prime(int(primality.group(1))) else "No"

    # Factorial, written either as N! or as "factorial of N"
    factorial = re.search(r"(\d+)\s*!", body) or re.search(
        r"factorial of (\d+)", body
    ) or re.search(r"(\d+)\s*factorial", body)
    if factorial:
        n = int(factorial.group(1))
        if n < 0:
            raise InputError("Factorial needs a non-negative number.")
        if modulus is not None:
            return _factorial_mod(n, modulus)
        if n > 5_000:
            raise InputError("Exact factorial is limited to 5,000.")
        return math.factorial(n)

    # Named sequences and number-theory functions.
    #
    # Added after the fallback answered a Bell number question with the index itself. Each
    # is computed rather than looked up, so any index works, and each is a branch of its
    # own so adding them cannot disturb the operations already covered.
    catalan = re.search(r"(\d+)\s*(?:st|nd|rd|th)?\s+catalan", body)
    if catalan:
        k = int(catalan.group(1))
        result = math.comb(2 * k, k) // (k + 1)
        return result % modulus if modulus else result

    bell = re.search(r"(\d+)\s*(?:st|nd|rd|th)?\s+bell", body)
    if bell:
        k = int(bell.group(1))
        if k > 2_000:
            raise InputError("Bell number index is limited to 2,000.")
        row = [1]
        for _ in range(k):
            nxt = [row[-1]]
            for value in row:
                nxt.append(nxt[-1] + value)
            row = nxt
        result = row[0]
        return result % modulus if modulus else result

    totient = re.search(r"(?:totient|phi)\D*(\d+)", body)
    if totient:
        k = int(totient.group(1))
        result, remaining, factor = k, k, 2
        while factor * factor <= remaining:
            if remaining % factor == 0:
                while remaining % factor == 0:
                    remaining //= factor
                result -= result // factor
            factor += 1
        if remaining > 1:
            result -= result // remaining
        return result % modulus if modulus else result

    divisors = re.search(
        r"(?:how many|number of|count)\s+(?:positive\s+)?divisors\D*(\d+)", body
    )
    divisor_sum = re.search(r"sum of (?:the )?(?:positive\s+)?divisors\D*(\d+)", body)
    if divisors or divisor_sum:
        k = int((divisors or divisor_sum).group(1))
        if k < 1 or k > 10**12:
            raise InputError("Divisor questions are limited to 1e12.")
        found: list[int] = []
        step = 1
        while step * step <= k:
            if k % step == 0:
                found.append(step)
                if step != k // step:
                    found.append(k // step)
            step += 1
        result = len(found) if divisors else sum(found)
        return result % modulus if modulus else result

    # Binomial coefficient
    choose = re.search(r"(\d+)\s*(?:choose|c)\s*(\d+)", body) or re.search(
        r"binomial(?:\s+coefficient)?\s+(?:of\s+)?(\d+)\D+(\d+)", body
    )
    if choose:
        result = math.comb(int(choose.group(1)), int(choose.group(2)))
        return result % modulus if modulus else result

    # Greatest common divisor and least common multiple, by name or abbreviation
    gcd = re.search(r"(?:\bgcd\b|greatest common (?:divisor|factor)).*?(\d+)\D+(\d+)", body)
    if gcd:
        return math.gcd(int(gcd.group(1)), int(gcd.group(2)))

    lcm = re.search(r"(?:\blcm\b|least common multiple).*?(\d+)\D+(\d+)", body)
    if lcm:
        return math.lcm(int(lcm.group(1)), int(lcm.group(2)))

    # Anything left that is arithmetic. Powers with a modulus go through pow so that a
    # huge exponent stays cheap.
    expression = re.sub(r"[^0-9+\-*/%().\s]", " ", body).strip()
    expression = re.sub(r"\s+", " ", expression)

    # A bare number is not a calculation.
    #
    # Without this the fallback answered "What is the 12th Bell number?" with 12: it threw
    # away every word it did not understand, found one number left over, and returned it.
    # An unrecognised operation must fail loudly. A wrong number that looks right is the
    # worst thing this tool can produce, because nothing downstream can tell.
    #
    # A lone number is still legitimate when a modulus was split off, as in "987654321
    # mod 12345", so that case is allowed through.
    has_operator = bool(re.search(r"[+\-*/%]", expression))

    if expression and not has_operator and modulus is None:
        raise InputError(
            "No arithmetic found. This question needs an operation the tool does not know."
        )

    if expression and re.search(r"\d", expression):
        power = re.fullmatch(r"\(?\s*(\d+)\s*\*\*\s*(\d+)\s*\)?", expression)

        if power and modulus is not None:
            return pow(int(power.group(1)), int(power.group(2)), modulus)

        try:
            value = _safe_eval(expression)
        except InputError:
            # Several loose numbers and no usable operator between them.
            raise InputError("Unsupported maths question.") from None

        if modulus is not None:
            return int(value) % modulus
        return value

    raise InputError("Unsupported maths question.")



# "return only the last 10 digits" and its variants.
#
# Both evaluation code challenges asked for a Fibonacci number's last ten digits and this
# tool returned all 209 of them. The number was right and the answer was wrong, which is
# the same failure as answering a different question. Worth 600 coins and a life each.
DIGIT_REQUEST_RE = re.compile(
    r"(?:last|final|trailing|lowest|rightmost)\s+(\d+)\s+digits"
    r"|(\d+)\s+(?:last|final|trailing)\s+digits"
    r"|return\s+only\s+(?:the\s+)?(\d+)\s+digits"
    r"|only\s+the\s+(?:last\s+)?(\d+)\s+digits",
    re.IGNORECASE,
)


def _keep_last_digits(result: int | float | str, question: str) -> int | float | str:
    match = DIGIT_REQUEST_RE.search(question)

    if not match:
        return result

    keep = next(int(group) for group in match.groups() if group)

    if keep < 1 or not isinstance(result, int):
        return result

    digits = str(abs(result))

    if len(digits) <= keep:
        return result

    # Sliced rather than taken modulo, so that a run of leading zeros inside the tail is
    # preserved. Modulo would silently shorten the answer.
    return digits[-keep:]


def _solve(data: dict[str, Any]) -> dict[str, str]:
    question = data.get("question", data.get("query"))
    if not isinstance(question, str) or not question.strip():
        raise InputError("question must be a non-empty string.")

    result = _solve_question(question)
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return {"answer": str(_keep_last_digits(result, question))}


def _response(payload: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    if "requestContext" in event or "httpMethod" in event:
        return {
            "statusCode": 200,
            "headers": {"content-type": "application/json"},
            "body": json.dumps(payload, separators=(",", ":")),
        }
    return payload


def _trace(data: dict[str, Any], payload: dict[str, Any]) -> None:
    """Write one line per calculation to CloudWatch.

    The evaluation publishes no combat log, and the pathfinding tool's logs have cleared
    everything it handles. This tool and the scraper are what remain unaccounted for.

    The normalised form is logged next to the original because that is where this tool
    fails: it once read a factorial modulo a sum as a factorial modulo the sum's first
    term and answered confidently with the wrong number.
    """
    try:
        question = str(data.get("question", data.get("query", "")))

        note: dict[str, Any] = {
            "AILEAGUE": "math",
            "asked": question[:160],
            "answer": payload.get("answer"),
            "error": payload.get("error"),
        }

        try:
            normalised = _normalise_math_text(question)
            body, modulus = _split_modulus(normalised)
            note["read_as"] = normalised[:160]
            note["modulus"] = modulus
        except Exception:
            pass

        print(json.dumps(note, separators=(",", ":")))
    except Exception:
        # Tracing must never be the thing that loses a run.
        pass


def lambda_handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    data: dict[str, Any] = {}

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
