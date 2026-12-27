import contextlib
import hashlib
import http.server
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load_config_tool():
    loader = importlib.machinery.SourceFileLoader("rime_llm_config_regressions", str(ROOT / "src/rime-llm-config"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class Handler(http.server.BaseHTTPRequestHandler):
    talks = []

    def log_message(self, *args):
        pass

    def frame(self, delta, finish=None):
        data = {"choices": [{"delta": delta, "finish_reason": finish}]}
        self.wfile.write(("data: " + json.dumps(data) + "\n\n").encode())

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        case = self.path.strip("/")
        self.send_response(200)
        if case in ("length", "json", "parrot", "talk"):
            text, finish = ("半句话", "length") if case == "length" else ("整句话", "stop")
            if case == "parrot":
                text = "新花样" if request["temperature"] >= 1 else "老样子"
            if case == "talk":
                text = f"别扭：某处\n第{len(self.talks)}批"
                finish = "length" if "yijieduan" in request["messages"][1]["content"] else "stop"
                self.talks.append(request)
            body = json.dumps({"choices": [{"message": {"content": text}, "finish_reason": finish}]}).encode()
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.end_headers()
        # 思考帧要够多：流超过 curl 的输出缓冲后，超时前的内容才会排在 curl 的报错前面
        for _ in range(400):
            self.frame({"reasoning_content": "想" * 20})
        self.frame({"content": "整句话" if case == "stream" else "半句话"})
        if case == "stream":
            self.frame({}, "stop")
            self.wfile.write(b"data: [DONE]\n\n")
        elif case == "timeout":
            self.wfile.flush()
            time.sleep(2)


class LuaRegressionTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("lua") and shutil.which("curl"), "requires Lua and curl")
    def test_translator(self):
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server, \
                tempfile.TemporaryDirectory() as temp:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            (Path(temp) / "config.lua").write_text("""
local dir = %s
local function read(name, default)
    local f = io.open(dir .. "/" .. name)
    if not f then return default end
    local s = f:read("*a"); f:close(); return s
end
local profiles = { cli = { name = "cli", protocol = "codex", model = "m" } }
for _, id in ipairs({ "timeout", "dropped", "length", "stream", "json", "parrot", "talk" }) do
    profiles[id] = { name = id, protocol = "openai-chat", model = "m", api_key = "k",
        api_url = "http://127.0.0.1:%d/" .. id }
end
return { active_profile = read("active", "json"), config_stamp = read("stamp", "initial"), profiles = profiles,
    history_minutes = tonumber(read("minutes", "10")), temperature = 0.1,
    ai_trigger = "vv", miyu_prefix = "miyu:", prompt_core = "p", rule_words = { "call", "jp" },
    prompt_rules = { jp = "- 只输出日文" }, prefix_position = read("position", "user_after"),
    no_history_prefixes = { "call" }, reply_cache_file = dir .. "/replies.json", max_time = 1.0,
    max_history_bytes = 120, tmp_dirs = { dir } }
""" % (json.dumps(temp), server.server_port), encoding="utf-8")
            env = {**os.environ, "RIME_LLM_CONFIG_DIR": temp}
            env.pop("RIME_LLM_TRACE", None)
            result = subprocess.run(["lua", "tests/test_regressions.lua", str(server.server_port)], cwd=ROOT,
                                    env=env, text=True, capture_output=True, timeout=60)
            server.shutdown()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.check_talks(load_config_tool())

    def check_talks(self, tool):
        first, *again, plain, other, _, in_system, half, retry = Handler.talks
        self.assertEqual([len(t["messages"]) for t in (first, *again)], [2, 2, 4, 6, 8, 8])
        self.assertEqual([t["temperature"] for t in (first, *again)], [0.1, 0.1, 0.7, 0.7, 0.7, 0.7])
        for earlier, later in zip(again[:3], again[1:4]):   # 前面的内容一字不变，供应商的前缀缓存才用得上
            self.assertEqual(later["messages"][:len(earlier["messages"])], earlier["messages"])
        self.assertEqual(again[3]["messages"][2:4], [{"role": "assistant", "content": "别扭：某处\n第1批"},
                                                     {"role": "user", "content": tool.PROOF_AGAIN}])
        # 第 5 次：最早那一轮收进开头的列表
        self.assertIn("- 第1批\n", again[4]["messages"][1]["content"])
        self.assertEqual(again[4]["messages"][2]["content"], "别扭：某处\n第2批")
        # 带前缀的接着原来的问题往下问，不换成校对
        self.assertEqual(other["messages"][:2], plain["messages"])
        self.assertEqual(other["messages"][3], {"role": "user", "content": "- 只输出日文\n\n" + tool.OTHER_AGAIN})
        self.assertEqual(in_system["messages"][3]["content"], tool.OTHER_AGAIN)
        self.assertEqual(half["messages"], retry["messages"])   # 被截断的不算答错，原样重问


class ConfigToolRegressionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        env = {k: v for k, v in os.environ.items()
               if k not in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "MIYU_HOME", "LITEMIYU_HOME", "RIME_LLM_CONFIG_DIR")}
        env.update(HOME=temp.name, XDG_RUNTIME_DIR=temp.name)
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tool = load_config_tool()
        old_umask = os.umask(0o022)
        self.addCleanup(os.umask, old_umask)

    def saved_state(self):
        state = self.tool.load_state()
        state["profiles"]["mine"] = {"name": "mine", "api_url": "https://x/v1/chat/completions",
                                     "api_key": "SECRET", "model": "m", "thinking": {}}
        self.tool.save_state(state)
        return state

    def test_files_with_keys_are_private(self):
        self.saved_state()
        self.assertEqual(stat.S_IMODE(os.stat(self.tool.STATE_FILE).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.tool.CACHE_DIR).st_mode), 0o700)

    def test_unreadable_state_is_backed_up_before_overwrite(self):
        self.saved_state()
        path = Path(self.tool.STATE_FILE)
        path.write_text(path.read_text(encoding="utf-8").rstrip()[:-1] + ",}", encoding="utf-8")
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.tool.save_state(self.tool.load_state())
        backups = list(Path(self.tool.BACKUP_DIR).glob("state.json.*.bak"))
        self.assertEqual(len(backups), 1)
        self.assertIn("SECRET", backups[0].read_text(encoding="utf-8"))
        self.assertEqual(output.getvalue(), "")  # TUI 画面上不能冒出文字

    def test_symlinked_state_stays_a_symlink(self):
        self.saved_state()
        path, real = Path(self.tool.STATE_FILE), self.home / "dotfiles-state.json"
        path.rename(real)
        path.symlink_to(real)
        self.saved_state()
        self.assertTrue(path.is_symlink())
        self.assertIn("SECRET", real.read_text(encoding="utf-8"))

    def test_ask_and_chat_skip_external_discovery(self):
        self.saved_state()
        with mock.patch.object(self.tool, "sync_external_profiles", side_effect=AssertionError("slow path")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.tool.run_ask(["--profile", "mine", "nihao"]), 1)
            with mock.patch.object(self.tool, "agent_chat", return_value=("在", "miyu", 1)), \
                    mock.patch.object(self.tool, "_chat_handoff", side_effect=lambda s, st, text, *_: 0):
                self.assertEqual(self.tool.run_chat(["nihao"]), 0)
        self.assertIn("not a CLI backend", output.getvalue())

    def test_ask_finds_nodes_that_were_never_saved(self):
        found = {"name": "c", "protocol": "codex", "model": "m", "binary": "codex", "thinking": {}, "source": "builtin"}
        with mock.patch.object(self.tool, "builtin_cli_profiles", return_value={"codex": found}), \
                mock.patch.object(self.tool, "cli_complete", return_value="你好"), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(self.tool.run_ask(["--profile", "codex", "nihao"]), 0)
        self.assertEqual(output.getvalue(), "你好")

    def test_wrong_answers_reach_the_model(self):
        state = self.saved_state()
        state["profiles"]["mine"].update(protocol="codex", binary="codex")
        self.tool.save_state(state)
        with mock.patch.object(self.tool, "cli_complete", return_value="你好") as complete, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.tool.run_ask(["--profile", "mine", "--wrong", "甲", "--wrong", "乙",
                                                "--syllables", "ni hao", "--rime", "拟好", "nihao"]), 0)
        self.assertEqual(complete.call_args.args[2], "拼音：nihao\n切分：ni hao\n本地词库逐词拼的（个别词可能对，整句常不通）：拟好\n转错的结果：\n- 甲\n- 乙\n\n" + self.tool.PROOF_ASK)
        # 接着猜：本机 CLI 一次只收一段文字，前几轮对话写在后面
        for text, extra, again in (("nihao", ["--wrong", "甲"], self.tool.PROOF_AGAIN),
                                   ("jp:nihao", [], self.tool.request_instructions(state, "jp:nihao") + "\n\n" + self.tool.OTHER_AGAIN)):
            with mock.patch.object(self.tool, "cli_complete", return_value="你好") as complete, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(self.tool.run_ask(["--profile", "mine", *extra, "--reply", "丙", "--reply", "丁", text]), 0)
            self.assertTrue(complete.call_args.args[2].endswith(
                f"\n\n【你的回答】\n丙\n\n【用户】\n{again}\n\n【你的回答】\n丁\n\n【用户】\n{again}"), complete.call_args.args[2])

        state["settings"]["prefix_position"] = "system"
        self.assertTrue(self.tool.continue_talk(state, "jp:nihao", "问", ["丙"], False).endswith("【用户】\n" + self.tool.OTHER_AGAIN))

    @unittest.skipUnless(shutil.which("lua"), "requires Lua")
    def test_lua_and_python_build_the_same_user_message(self):
        state = self.saved_state()
        script = ('local m = dofile("src/llm_translator.lua"); local c = dofile(arg[1]); local r = {} '
                  'for i = 4, #arg do r[#r + 1] = arg[i] end if #r > 0 then r.rime = "拟好" end '
                  'local i = m._prefix_instructions(c, m._analyze_prefix(c, arg[2])) '
                  'io.write(m._build_user_content(c, arg[2], arg[3], i, r))')
        path = self.home / "compose.lua"
        path.write_text(script, encoding="utf-8")
        for text, syllables, history, wrong in (("nihao", "ni hao", "", []), ("nihao", "ni hao", "上文", ["甲"]),
                                                ("ni hao", "", "上文", []),
                                                ("jp:nihao", "", "上文", [str(i) for i in range(13)])):
            with self.subTest(text=text, wrong=wrong):
                lua = subprocess.run(["lua", str(path), self.tool.LUA_FILE, text, history, *wrong], cwd=ROOT,
                                     capture_output=True, text=True, timeout=10)
                self.assertEqual(lua.returncode, 0, lua.stderr)
                self.assertEqual(lua.stdout, self.tool.compose_request(state, text, history, wrong, syllables, "拟好" if wrong else "")[2])
        lua = subprocess.run(["lua", "-e", 'io.write(dofile("src/llm_translator.lua")._proof_prompt)'], cwd=ROOT,
                             capture_output=True, text=True, timeout=10)
        self.assertEqual(lua.stdout, self.tool.PROOF_PROMPT)
        self.assertEqual(self.tool.compose_request(state, "nihao", "", ["甲"])[0], self.tool.PROOF_PROMPT)
        self.assertNotEqual(self.tool.compose_request(state, "jp:nihao", "", ["甲"])[0], self.tool.PROOF_PROMPT)

    def test_expired_public_node_is_gone(self):
        shipped = json.loads((ROOT / "src/default_state.json").read_text(encoding="utf-8"))
        self.assertFalse([p for p in shipped["profiles"].values() if p["api_key"] not in ("", "ollama", "lm-studio")])
        key = "old public key"
        with mock.patch.object(self.tool, "RETIRED_PUBLIC_KEY_SHA256", hashlib.sha256(key.encode()).hexdigest()), \
                mock.patch.object(self.tool, "builtin_cli_profiles", return_value={}):
            state = self.saved_state()
            state["active_profile"] = "opencodezenshare"
            for api_key, kept in ((key, False), ("my own key", True)):
                state["profiles"]["opencodezenshare"] = {"name": "zen", "api_url": "https://opencode.ai/zen/v1/chat/completions",
                                                         "api_key": api_key, "model": "m", "thinking": {}}
                self.tool.save_state(state)
                loaded = self.tool.load_state()
                self.assertEqual("opencodezenshare" in loaded["profiles"], kept)
                self.assertEqual(loaded["active_profile"], "opencodezenshare" if kept else "mine")

    def test_first_run_prefers_a_direct_api_over_a_cli(self):
        cli = {"name": "c", "protocol": "codex", "model": "m", "binary": "codex", "thinking": {}, "source": "builtin"}
        api = {"name": "a", "protocol": "openai-chat", "api_url": "https://x/v1/chat/completions", "api_key": "k",
               "model": "m", "thinking": {}, "source": "miyu"}
        with mock.patch.object(self.tool, "builtin_cli_profiles", return_value={"codex": cli}), \
                mock.patch.object(self.tool, "agent_profiles", side_effect=lambda kind: {"miyu_a": api} if kind == "miyu" else {}):
            self.assertEqual(self.tool.load_state()["active_profile"], "miyu_a")
        with mock.patch.object(self.tool, "builtin_cli_profiles", return_value={}):
            self.assertEqual(self.tool.load_state()["active_profile"], "")

    def test_config_stamp_follows_the_configuration(self):
        def stamp():
            return next(l for l in Path(self.tool.LUA_FILE).read_text(encoding="utf-8").splitlines() if "config_stamp" in l)
        state = self.saved_state()
        first = stamp()
        self.tool.save_state(state)
        self.assertEqual(stamp(), first)
        state["prefixes"]["rules"][0]["rule"] = "changed"
        self.tool.save_state(state)
        self.assertNotEqual(stamp(), first)

    def test_api_url_versions_and_models_suffix(self):
        for url, expected in (
            ("https://open.bigmodel.cn/api/paas/v4", "https://open.bigmodel.cn/api/paas/v4/chat/completions"),
            ("https://ark.cn-beijing.volces.com/api/v3", "https://ark.cn-beijing.volces.com/api/v3/chat/completions"),
            ("https://api.example.com/v1/models", "https://api.example.com/v1/chat/completions"),
            ("https://api.anthropic.com/v1/models", "https://api.anthropic.com/v1/messages"),
            ("https://generativelanguage.googleapis.com/v1beta/openai",
             "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
            # 原来就对的不能变
            ("https://api.example.com", "https://api.example.com/v1/chat/completions"),
            ("https://api.example.com/v1/", "https://api.example.com/v1/chat/completions"),
            ("https://api.example.com/v1/chat/completions", "https://api.example.com/v1/chat/completions"),
            ("http://localhost:11434", "http://localhost:11434/v1/chat/completions"),
            ("http://localhost:11434/api/tags", "http://localhost:11434/v1/chat/completions"),
            ("http://localhost:11434/v1/models", "http://localhost:11434/v1/chat/completions"),
            ("https://api.anthropic.com", "https://api.anthropic.com/v1/messages"),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.tool.normalize_api_url(url), expected)

    def test_shipped_local_nodes_only_need_a_model(self):
        profiles = json.loads((ROOT / "src/default_state.json").read_text(encoding="utf-8"))["profiles"]
        for pid in ("ollama", "lmstudio"):
            self.assertTrue(self.tool.profile_is_usable({**profiles[pid], "model": "m"}), pid)

    def test_shipped_vocab_leaves_common_pinyin_alone(self):
        vocab = json.loads((ROOT / "src/default_state.json").read_text(encoding="utf-8"))["vocab"]
        self.assertEqual(self.tool.vocab_block(vocab, "wodediannaopaodehenkuai"), "")

    def test_vocab_matches_expanded_flypy(self):
        vocab = {"terms": [], "mappings": {"yihuan": "异环"}}
        self.assertIn("异环", self.tool.vocab_block(vocab, "yi huan"))
        self.assertEqual(self.tool.vocab_block(vocab, "ni hao"), "")

    def test_init_keeps_components_the_user_put_first(self):
        original = ('patch:\n  "engine/processors/@before 0": lua_processor@mine\n'
                    '  "engine/translators/@before 0": lua_translator@mine\n  "menu/page_size": 9\n')
        for schema in self.tool.SUPPORTED_SCHEMAS:
            with self.subTest(schema=schema):
                merged, _ = self.tool.merge_schema_patch(original, schema)
                for line in original.splitlines()[1:]:
                    self.assertIn(line, merged)
                self.assertIn('"engine/processors/@before 1": lua_processor@llm_processor', merged)
                self.assertIn('"engine/translators/@before 1": lua_translator@llm_translator', merged)
                self.assertEqual(merged.count('/@before 0"'), 2, merged)
                self.assertEqual(self.tool.merge_schema_patch(merged, schema), (merged, "skipped"))


if __name__ == "__main__":
    unittest.main()
