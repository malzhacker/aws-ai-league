"""Check the answers in a combat log against independently computed values.

Run after a live run to confirm the tool was right, not merely confident.

    python3.12 tests/verify_log.py
"""
import importlib.util
import math
import os
import sys

BASE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "lambdas")


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


ms = load("ms", f"{BASE}/mathsolver/lambda_function.py")

MOD = 10**9 + 7


def fib(n):
    a, b = 0, 1
    for _ in range(n):
        a, b = b, a + b
    return a


print("=" * 74)
print("Independent values, computed here without the tool")

f2024 = 1
for i in range(2, 2025):
    f2024 = (f2024 * i) % MOD
print(f"  2024! mod (10**9+7)          = {f2024}")
print(f"  2024! mod  10**9  then +7    = {math.factorial(2024) % 10**9 + 7}")

f1000, f223 = fib(1000), fib(223)
print(f"  F(1000) digits               = {len(str(f1000))}, last10 = {str(f1000)[-10:]}")
print(f"  F(223)  digits               = {len(str(f223))}, last10 = {str(f223)[-10:]}")

f100 = 1
for i in range(2, 101):
    f100 = (f100 * i) % MOD
print(f"  100! mod (10**9+7)           = {f100}")

print("=" * 74)
print("What the log recorded, replayed through the tool")

CASES = [
    ("What is 2024 factorial modulo (10 to the 9th) + 7?", "773946817"),
    ("2024 factorial modulo (10 to the 9th) + 7", "773946817"),
    ("100! modulo 1,000,000,007", "437918130"),
    ("What is 100! modulo 1,000,000,007?", "437918130"),
    ("What is the 1000th Fibonacci number? (return only the last 10 digits)",
     "6849228875"),
    ("what's the 223 fibonacci number (return only 10 digits)", "7087428957"),
]

expected = {
    "773946817": str(f2024),
    "437918130": str(f100),
    "6849228875": str(f1000)[-10:],
    "7087428957": str(f223)[-10:],
}

for question, logged in CASES:
    out = ms.lambda_handler({"question": question}, None)
    got = out.get("answer", "ERROR " + str(out.get("error")))
    truth = expected[logged]
    mark = "OK  " if got == logged == truth else "BAD "
    print(f"  {mark} {question[:56]!r:58} log={logged} tool={got} truth={truth}")
