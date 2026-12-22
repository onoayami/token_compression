import asyncio
import json
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "vscode-extension" / "python"))
from contextkit_headroom import ShortenTests, rewrite, shorten  # noqa: E402

NOTE = "[Context Kit: omitted"


def tap(n, extra=""):
    return "".join(f"# Subtest: case {i}\nok {i} - case {i}\n  ---\n  duration_ms: 1.5\n  type: 'test'\n  ...\n" for i in range(1, n + 1)) \
        + extra + f"1..{n}\n# tests {n}\n# pass {n}\n# fail 0"


TAP = tap(20)
# Each: passing lines, then lines that must survive byte for byte, then the runner's summary.
RUNNERS = {
    "node spec": (["✔ works %d (1.2ms)"], ["✔ later # TODO", "✖ breaks (3ms)", "﹣ skipped # SKIP", "✓ built in 1.20s"],
                  ["ℹ pass 20", "ℹ fail 1", "✖ failing tests:", "  ✔ quoted in a failure (1ms)", "  AssertionError: boom"]),
    "jest": (["    ✓ works %d (3 ms)", "PASS src/a%d.test.ts"], ["    ✕ breaks (2 ms)", "    ○ skipped later", "  ● suite › breaks", "    ✓ quoted in a failure"],
             ["Tests:       1 failed, 20 passed, 21 total"]),
    "vitest": ([" ✓ src/a%d.test.ts (5 tests) 12ms"], [" ✓ src/b.test.ts (5 tests | 1 skipped) 12ms", " ❯ src/c.test.ts (1 test | 1 failed) 3ms", "stderr | src/a.test.ts"],
               ["      Tests  1 failed | 20 passed (21)"]),
    "mocha": (["    ✔ works %d"], ["    1) breaks", "    - pending"], ["  20 passing (30ms)", "  1 failing", "    ✔ quoted in a failure"]),
    "pytest": (["tests/a.py::test_%d PASSED   [ 10%%]"], ["tests/a.py::test_x FAILED [ 20%]", "tests/a.py::test_y SKIPPED (no db) [ 20%]", "tests/a.py::test_z XPASS [ 20%]"],
               ["=========== FAILURES ===========", "a.py::quoted PASSED", "E   assert 1 == 2", "===== 1 failed, 20 passed in 0.12s ====="]),
    "cargo": (["test a::works_%d ... ok"], ["test a::breaks ... FAILED", "test a::slow ... ignored", "warning: unused variable"],
              ["failures:", "test quoted ... ok", "thread 'a::breaks' panicked", "test result: FAILED. 20 passed; 1 failed;"]),
    "unittest": (["test_%d (m.C.test_1) ... ok"], ["test_x (m.C.test_x) ... FAIL", "test_y (m.C.test_y) ... skipped 'no db'"],
                 ["=" * 70, "FAIL: test_x (m.C.test_x)", "test_q (m.C.test_q) ... ok", "Ran 21 tests in 0.010s"]),
}


class Shorten(unittest.TestCase):
    def test_each_runner_drops_only_passing_lines(self):
        for name, (passing, kept, tail) in RUNNERS.items():
            with self.subTest(name):
                lines = [p % i for i in range(20) for p in passing]
                source = "\n".join(["$ run tests", *lines, *kept, *tail])
                body, note = shorten(source).rsplit("\n", 1)
                self.assertEqual(body.split("\n"), ["$ run tests", *kept, *tail])
                self.assertIn(f"{NOTE} {len(lines)} lines", note)

    def test_tap_keeps_failures_skips_diagnostics_and_unusual_details(self):
        extra = ("# Subtest: broken\nnot ok 21 - broken\n  ---\n  error: |-\n    ok 9 - quoted\n    boom\n  ...\n"
                 "ok 22 - later # SKIP no db\n# a diagnostic\nok 23 - noisy\n  ---\n  duration_ms: 1\n  note: keep me\n  ...\n")
        body = shorten(tap(20, extra)).rsplit("\n", 1)[0]
        self.assertEqual(body, extra + "1..20\n# tests 20\n# pass 20\n# fail 0")

    def test_go_keeps_failures_and_logs_next_to_their_test(self):
        passed = "".join(f"=== RUN   TestA{i}\n--- PASS: TestA{i} (0.00s)\n" for i in range(20))
        kept = "=== RUN   TestLog\n--- PASS: TestLog (0.00s)\n    a_test.go:5: useful\n=== RUN   TestB\n    b_test.go:9: boom\n--- FAIL: TestB (0.00s)\nFAIL\nFAIL\texample.com/x\t0.01s"
        self.assertEqual(shorten(passed + "building\n" + kept).rsplit("\n", 1)[0], "building\n" + kept)

    def test_unrecognised_short_or_unfinished_output_is_identical(self):
        for text in ("", "ok", "\n".join(f"ok {i} - x" for i in range(50)), "\n".join(f"  ✓ step {i}" for i in range(50)),
                     tap(2), TAP.split("1..20")[0], "\n".join(f"INFO line {i}" for i in range(50))):
            self.assertEqual(shorten(text), text)

    def test_colours_and_crlf_are_recognised_and_result_is_stable(self):
        source = "\r\n".join([*(f"\x1b[32m✔ t{i} \x1b[90m(1ms)\x1b[39m" for i in range(20)), "\x1b[31m✖ bad (1ms)\x1b[39m", "\x1b[34mℹ pass 20\x1b[39m"])
        once = shorten(source)
        self.assertTrue(once.startswith("\x1b[31m✖ bad (1ms)\x1b[39m\r\n"))
        self.assertEqual(shorten(once), once)


class Requests(unittest.TestCase):
    def test_all_three_api_shapes_and_only_terminal_tools(self):
        for tool, changed in (("run_in_terminal", True), ("runTests", True), ("read_file", False), ("mcp_x", False)):
            chat = {"messages": [{"role": "user", "content": TAP}, {"role": "assistant", "content": None, "tool_calls": [{"id": "a", "function": {"name": tool}}]},
                                 {"role": "tool", "tool_call_id": "a", "content": TAP}]}
            responses = {"input": [{"type": "function_call", "call_id": "a", "name": tool}, {"type": "function_call_output", "call_id": "a", "output": TAP}]}
            anthropic = {"messages": [{"role": "assistant", "content": [{"type": "tool_use", "id": "a", "name": tool}]},
                                      {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "a", "content": [{"type": "text", "text": TAP}]}]}]}
            for body in (chat, responses, anthropic):
                before = json.dumps(body)
                self.assertEqual(rewrite(body) > 0, changed)
                self.assertEqual(json.dumps(body) != before, changed)
            self.assertEqual(chat["messages"][0]["content"], TAP)
        orphan = {"input": [{"type": "function_call_output", "call_id": "?", "output": TAP}]}
        self.assertEqual(rewrite(orphan), 0)
        self.assertEqual(rewrite({"input": "text"}), 0)

    def call(self, raw, path="/p/x/chat/completions", headers=()):
        seen = {}

        async def app(scope, receive, send):
            data = b""
            while True:
                message = await receive()
                data += message["body"]
                if not message["more_body"]:
                    break
            seen.update(body=data, length=dict(scope["headers"])[b"content-length"], after=await receive())

        events = [{"type": "http.request", "body": raw[:9], "more_body": True}, {"type": "http.request", "body": raw[9:], "more_body": False}, {"type": "http.disconnect"}]

        async def receive():
            return events.pop(0)

        scope = {"type": "http", "method": "POST", "path": path, "headers": [(b"content-length", str(len(raw)).encode()), *headers]}
        asyncio.run(ShortenTests(app)(scope, receive, None))
        self.assertEqual(seen["after"]["type"], "http.disconnect")
        self.assertEqual(int(seen["length"]), len(seen["body"]))
        return seen["body"]

    def test_middleware_rewrites_or_forwards_exact_bytes(self):
        raw = json.dumps({"messages": [{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": "run_in_terminal"}}]},
                                       {"role": "tool", "tool_call_id": "a", "content": "日本語\n" + TAP}]}).encode()
        out = json.loads(self.call(raw))
        self.assertTrue(out["messages"][1]["content"].startswith("日本語\n1..20"))
        for args in ((b'{"messages": not json}',), (b'{"messages": [1, null], "x":  1.0}',), (b"[1, 2, 3, 4, 5]",), (raw, "/v1/embeddings"),
                     (raw, "/responses", [(b"content-encoding", b"gzip")]), (raw, "/responses", [(b"X-Headroom-Bypass", b"true")])):
            self.assertEqual(self.call(*args), args[0])


if __name__ == "__main__":
    unittest.main()
