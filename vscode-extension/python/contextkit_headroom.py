"""Headroom proxy extension: drop the lines of a test run that only say "passed".

Runs before the output first reaches the model, so the provider's prompt cache is not disturbed. Every rule removes
lines that positively identify a passing test, and only when the same output also carries that runner's summary.
Failures, skips, todos, retries, captured output, totals and anything unrecognised are left exactly as they were.
Standard library only; any error leaves the request untouched.
"""
import json
import logging
import re
from functools import lru_cache

log = logging.getLogger("contextkit.tests")
NAME = "contextkit_tests"
PATHS = ("/chat/completions", "/responses", "/messages")
# Terminal and test tools only. File reads are never shortened, which is also how the full output can be recovered.
TOOLS = frozenset({
    "run_in_terminal", "get_terminal_output", "terminal_last_command", "run_task", "create_and_run_task",
    "get_task_output", "runTests", "run_tests", "run_vscode_command", "bash", "Bash",
})
MIN_LINES = 10
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
NOT_PLAIN_PASS = re.compile(r"#\s*(?:SKIP|TODO)\b|\([^)]*\b(?:skipped|failed|todo|retry|repeat)\b[^)]*\)", re.I)

TAP_SUMMARY = re.compile(r"^# pass \d+$", re.M)
TAP_OK = re.compile(r"^(\s*)ok \d+ - (.*)$")
TAP_NOT_OK = re.compile(r"^(\s*)not ok \d+\b")
TAP_SUBTEST = re.compile(r"^(\s*)# Subtest: (.*)$")
TAP_DETAIL = re.compile(r"^\s+(?:duration_ms: [\d.]+|type: '(?:test|suite)')$")
CHECK_SUMMARY = re.compile(
    r"^(?:ℹ pass \d+|\s*Tests:?\s+.*\b\d+ (?:passed|total)\b.*|\s*\d+ passing \([\d.]+\s*m?s\))\s*$", re.M)
# A bare "✓ built in 1.2s" is a build log, so an unindented check mark needs a test-style duration or test count.
CHECK_OK = re.compile(
    r"^(?:\s*[✓✔√] .* \([\d.]+ ?m?s\)|\s*[✓✔√] .*\(\d+ tests?\)(?: [\d.]+ ?m?s)?|\s{2,}[✓✔√] \S.*|PASS \S+(?: \([\d.]+ m?s\))?)$")
GO_SUMMARY = re.compile(r"^(?:ok|FAIL)\s+\S+\s+(?:[\d.]+s|\(cached\))", re.M)
GO_EVENT = re.compile(r"^(?:=== (?:RUN|PAUSE|CONT)\s+|\s*--- PASS: )(\S+)(?: \([\d.]+s\))?$")
GO_PASS = re.compile(r"^\s*--- PASS: (\S+) \([\d.]+s\)$", re.M)
# (runner summary, passing line, start of failure details, end of failure details). Nothing between the last two is
# touched: a failure may quote text that looks like a passing line.
LINE_RULES = (
    (CHECK_SUMMARY, CHECK_OK, re.compile(r"^\s*(?:● |✖ failing tests|\d+ failing\b|⎯⎯)"), re.compile(r"^(?:PASS|FAIL) \S")),
    (re.compile(r"^=+ .*\b\d+ (?:passed|failed)\b.* in [\d.]+s.*=+$", re.M),
     re.compile(r"^\S+::\S+ PASSED(?:\s+\[\s*\d+%\])?$"), re.compile(r"^=+ (?:FAILURES|ERRORS) =+$"), None),
    (re.compile(r"^test result: (?:ok|FAILED)\.", re.M), re.compile(r"^test \S+(?: - should panic)? \.\.\. ok$"),
     re.compile(r"^failures:$"), re.compile(r"^running \d+ tests?$")),
    (re.compile(r"^Ran \d+ tests? in [\d.]+s$", re.M), re.compile(r"^\w+ \([\w.]+\) \.\.\. ok$"),
     re.compile(r"^={20,}$"), None),
)


def _tap(lines, drop):
    failure_end = None
    for i, line in enumerate(lines):
        if failure_end is not None:
            failure_end = None if line == failure_end else failure_end
            continue
        if (failed := TAP_NOT_OK.match(line)) and i + 1 < len(lines) and lines[i + 1].strip() == "---":
            failure_end = f"{failed.group(1)}  ..."
            continue
        match = TAP_OK.match(line)
        if not match or NOT_PLAIN_PASS.search(line):
            continue
        end = i + 1
        if end < len(lines) and lines[end].strip() == "---":
            end += 1
            while end < len(lines) and TAP_DETAIL.match(lines[end]):
                end += 1
            if end >= len(lines) or lines[end].strip() != "...":
                continue  # The passing test carries extra details: keep all of it.
            end += 1
        drop.update(range(i, end))
        title = TAP_SUBTEST.match(lines[i - 1]) if i else None
        if title and title.groups() == match.groups():
            drop.add(i - 1)


def _go(lines, text, drop):
    passed = set(GO_PASS.findall(text))
    i = 0
    while i < len(lines):
        end = i
        while end < len(lines) and (match := GO_EVENT.match(lines[end])) and match.group(1) in passed:
            end += 1
        # An indented line after the group is the log of one of these tests; keep them together.
        if end > i and not (end < len(lines) and lines[end][:1] in (" ", "\t")):
            drop.update(range(i, end))
        i = max(end, i + 1)


@lru_cache(maxsize=64)
def shorten(text):
    """Return ``text`` without lines that only report a passing test, or ``text`` itself."""
    raw = text.split("\n")
    if len(raw) < MIN_LINES:
        return text
    lines = [ANSI.sub("", line).rstrip() for line in raw]
    clean = "\n".join(lines)
    drop = set()
    if TAP_SUMMARY.search(clean):
        _tap(lines, drop)
    if GO_SUMMARY.search(clean):
        _go(lines, clean, drop)
    for summary, passing, failure, resume in LINE_RULES:
        if not summary.search(clean):
            continue
        in_failure = False
        for i, line in enumerate(lines):
            if failure.match(line):
                in_failure = True
            elif in_failure and resume and resume.match(line):
                in_failure = False
            if not in_failure and passing.match(line) and not NOT_PLAIN_PASS.search(line):
                drop.add(i)
    if len(drop) < MIN_LINES:
        return text
    note = (f"[Context Kit: omitted {len(drop)} lines that only reported passing tests. Everything else is unchanged. "
            "If you need them, save the test output to a file and read that file.]")
    kept = "\n".join(line for i, line in enumerate(raw) if i not in drop).rstrip("\n")
    result = f"{kept}\n{note}"
    return result if len(result) < len(text) else text


def _content(value):
    """Shorten a tool result given as a string or as a list of text parts."""
    if isinstance(value, str):
        return shorten(value)
    if isinstance(value, list):
        return [{**part, "text": shorten(part["text"])}
                if isinstance(part, dict) and isinstance(part.get("text"), str) else part for part in value]
    return value


def rewrite(body):
    """Return the number of characters removed from terminal/test tool results in ``body`` (changed in place)."""
    saved = 0
    names = {}

    def apply(holder, key, call_id):
        nonlocal saved
        if names.get(call_id) not in TOOLS:
            return
        before = holder.get(key)
        after = _content(before)
        if after != before:
            size = lambda v: len(v) if isinstance(v, str) else sum(len(p.get("text") or "") for p in v if isinstance(p, dict))
            saved += size(before) - size(after)
            holder[key] = after

    for item in [*(body.get("messages") or []), *(body["input"] if isinstance(body.get("input"), list) else [])]:
        if not isinstance(item, dict):
            continue
        for call in item.get("tool_calls") or []:
            names[call.get("id")] = (call.get("function") or {}).get("name")
        if item.get("type") == "function_call":
            names[item.get("call_id")] = item.get("name")
        elif item.get("type") == "function_call_output":
            apply(item, "output", item.get("call_id"))
        elif item.get("role") == "tool":
            apply(item, "content", item.get("tool_call_id"))
        elif isinstance(item.get("content"), list):
            for block in item["content"]:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "tool_use":
                    names[block.get("id")] = block.get("name")
                elif block.get("type") == "tool_result":
                    apply(block, "content", block.get("tool_use_id"))
    return saved


class ShortenTests:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        headers = {k.lower(): v for k, v in scope.get("headers") or []}
        if (scope["type"] != "http" or scope.get("method") != "POST" or not scope["path"].endswith(PATHS)
                or headers.get(b"content-encoding", b"identity") != b"identity"
                or headers.get(b"x-headroom-bypass", b"").lower() == b"true"):
            return await self.app(scope, receive, send)
        pending, chunks = [], []
        while True:
            message = await receive()
            pending.append(message)
            if message["type"] != "http.request":
                break
            chunks.append(message.get("body", b""))
            if not message.get("more_body"):
                try:
                    raw = b"".join(chunks)
                    body = json.loads(raw)
                    saved = rewrite(body)
                    if saved:
                        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                        scope = {**scope, "headers": [
                            (k, str(len(data)).encode() if k.lower() == b"content-length" else v)
                            for k, v in scope["headers"]]}
                        pending = [{"type": "http.request", "body": data, "more_body": False}]
                        log.info("omitted %d characters of passing-test output", saved)
                except Exception as error:  # Never block a request because of this optimisation.
                    log.warning("test output left unchanged: %s", type(error).__name__)
                break

        async def replay():
            return pending.pop(0) if pending else await receive()

        await self.app(scope, replay, send)


def install(app, config):
    app.add_middleware(ShortenTests)
