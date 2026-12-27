-- Run by tests/test_regressions.py: arg[1] = 本地假服务器端口，RIME_LLM_CONFIG_DIR 指向临时目录。
local port, dir = arg[1], os.getenv("RIME_LLM_CONFIG_DIR")
local shift, real_time = 0, os.time
os.time = function(...) if select("#", ...) > 0 then return real_time(...) end return real_time() + shift end
local llm = dofile("src/llm_translator.lua")
local failures = {}
local function check(name, ok, detail)
    if not ok then failures[#failures + 1] = name .. ": " .. tostring(detail) end
end

local on_commit, got
local ctx = { get_property = function() return "" end, commit_notifier = {
    connect = function(_, f) on_commit = f; return { disconnect = function() end } end } }
local env = { engine = { context = ctx, schema = { schema_id = "rime_ice", config = { get_string = function() end } } } }
Candidate = function(_, _, _, text, comment) return { text = text, comment = comment } end
yield = function(cand) got = cand end
local function ask(pinyin)
    got = nil
    ctx.input = pinyin .. "vv"
    llm.func(ctx.input, { start = 0, _end = #ctx.input }, env)
    return got
end
local function commit(text) ctx.get_commit_text = function() return text end; on_commit(ctx) end
-- 换节点 / 改配置：写进 config.lua 会读的小文件，再拨快时钟越过 2 秒的配置缓存
local function set(name, value)
    local f = assert(io.open(dir .. "/" .. name, "w")); f:write(value); f:close()
    shift = shift + 3
end
local function on_disk(needle)
    local f = io.open(dir .. "/replies.json")
    if not f then return false end
    local raw = f:read("*a"); f:close()
    return raw:find(needle, 1, true) ~= nil
end
llm.init(env)

for _, case in ipairs({ "timeout", "dropped", "length" }) do
    set("active", case)
    local cand = ask("jintianxiawusandian")
    check(case .. " keeps the partial text", cand.text == "半句话", cand.text)
    check(case .. " is marked", cand.comment:find("不完整", 1, true), cand.comment)
    check(case .. " stays off disk", not on_disk("半句话"), "cached")
end
for _, case in ipairs({ "stream", "json" }) do
    set("active", case)
    local cand = ask("jintianxiawusandian")
    check(case .. " complete", cand.text == "整句话" and not cand.comment:find("不完整", 1, true), cand.comment)
end
check("complete replies reach the disk cache", on_disk("整句话"), "missing")

-- 以下不需要网络：接管 io.popen，数一数真的发了几次、带了什么
local calls, last, reply = 0, "", "ok"
local real_popen = io.popen
io.popen = function(cmd)
    calls, last = calls + 1, cmd
    return { read = function() return reply end, close = function() return true end }
end
local function sent(pinyin) calls = 0; ask(pinyin); return calls end
set("active", "cli")

commit("前一句")
commit(string.rep("长", 41))   -- 123 字节，超过 120 的容量
ask("nihaoya")
check("a long commit leaves its tail as history", last:find("'" .. string.rep("长", 40) .. "'", 1, true), last)

reply = "ERR: down"
check("chat failure asks once", sent("miyu:nihao") == 1, calls)
check("chat failure is not re-asked on rebuild", sent("miyu:nihao") == 0, calls)
shift = shift + 10
check("chat failure expires", sent("miyu:nihao") == 1, calls)

ask("aa"); shift = shift + 10; reply = "ok"; ask("aa")
for i = 1, 15 do ask("k" .. string.char(96 + i)) end
check("a recovered entry keeps its cache slot", sent("aa") == 0, calls)

ask("call:jidianle")
check("call: is cached while composing", sent("call:jidianle") == 0, calls)
commit("好")
check("call: is regenerated after a commit", sent("call:jidianle") == 1, calls)

ask("ceshi"); check("same config hits memory", sent("ceshi") == 0, calls)
set("stamp", "changed")
check("a config change drops memory entries", sent("ceshi") == 1, calls)

-- 上文过期：隔了 10 分钟就不再带
commit("刚打的字")
ask("jintianzenmeyang"); check("recent history is sent", last:find("刚打的字", 1, true), last)
shift = shift + 601
ask("mingtianzenmeyang"); check("old history is dropped", last:find("--history ''", 1, true), last)
set("minutes", "0"); commit("一直有效"); shift = shift + 86400
ask("houtianzenmeyang"); check("0 keeps history forever", last:find("一直有效", 1, true), last)

for text, want in pairs({
    xiezaimeiyixiangdebeizhuli = "xie zai mei yi xiang de bei zhu li",
    xianzaizuotian = "xian zai zuo tian", nvpengyou = "nv peng you",
    ["Bangwo,xieyigemd"] = "bang wo,xie yi ge m d", nbangwo = "n bang wo",
    nihoashijie = "ni hao shi jie", nizhidoama = "ni zhi dao ma", yidongugolai = "yi dong guo lai",
    shanhghai = "shang hai", xinazai = "xian zai", mrfz = "m r f z",
    ["ni hao shi jie"] = "", hao = "", ["jp:nihao"] = "", ["123"] = "",
}) do check("syllables of " .. text, llm._syllables_of(text) == want, llm._syllables_of(text)) end

-- 不对就换：答案出来以后再按触发键的最后一个键
local props = {}
ctx.get_property = function(_, name) return props[name] or "" end
ctx.set_property = function(_, name, value) props[name] = value end
ctx.is_composing = function() return true end
ctx.pop_input = function(self, n) self.input = self.input:sub(1, -n - 1); self.caret_pos = #self.input end
local shown
yield = function(cand) shown[#shown + 1] = cand end
local function retranslate()
    shown = {}
    llm.func(ctx.input, { start = 0, _end = #ctx.input }, env)
end
ctx.refresh_non_confirmed_composition = retranslate
local no = function() return false end
local function press(char)
    calls = 0
    return llm.processor.func({ keycode = string.byte(char), release = no, ctrl = no, alt = no, shift = no, super = no }, env)
end
local function arm(pinyin)
    ctx.input = pinyin .. "v"; ctx.caret_pos = #ctx.input
    assert(press("v") == 1); retranslate()
end
local function texts()
    local list = {}
    for i, cand in ipairs(shown) do list[i] = cand.text end
    return table.concat(list, "|")
end

reply = "甲"; arm("huanjigexinde")
check("first answer", texts() == "甲", texts())
check("a queued key is swallowed", press("v") == 1 and calls == 0 and ctx.input == "huanjigexinde", calls)
shift = shift + 1; reply = "别扭：“甲”不通\n1. 乙\n乙。\n- 丙\n《甲》\n\n丙\n丁\n戊"
check("again asks once", press("v") == 1 and calls == 1, calls)
check("the wrong answer is sent", last:find("--wrong '甲' ", 1, true), last)
check("the wrong answer leaves the list", texts() == "乙|丙|丁", texts())
check("and the cache; replacements are not stored yet", not on_disk('"甲"') and not on_disk('"乙"'), "cache")
calls = 0; retranslate(); check("a menu rebuild does not re-ask", calls == 0 and texts() == "乙|丙|丁", texts())
shift = shift + 1; reply = "己"; press("v")
check("the whole batch is replaced", texts() == "己" and last:find("--wrong '甲' --reply '别扭：“甲”不通", 1, true) and not last:find("--wrong '乙'", 1, true), last)
check("sentences that were never shown are not called wrong", last:find("丁' ", 1, true) and not last:find("戊", 1, true), last)
shift = shift + 1; reply = "甲\n己"; press("v")
local repeated = last
check("a CLI that only repeats itself is reported", calls == 1 and #shown == 1 and shown[1].comment:find("没有给出新的候选", 1, true), shown[1].comment)
shift = shift + 1; reply = "ERR: down"; press("v")
check("a failure is shown", shown[1].comment:find("down", 1, true), shown[1].comment)
shift = shift + 1; reply = "庚"; press("v")
check("and can be retried", texts() == "庚" and last:find("--reply '己' --reply '甲\n己' ", 1, true) and not repeated:find("--reply '甲\n己' ", 1, true), last)
-- 一直按下去：对话只留最近 3 轮，更早的收进开头的列表；说过不对的永远不再出现
for i, name in ipairs({ "辛", "壬", "癸" }) do shift = shift + 1; reply = "庚\n甲\n" .. name; press("v")
    check("round " .. i .. " only shows what is new", texts() == name, texts()) end
local _, replies = last:gsub("%-%-reply ", "")
check("only the last rounds stay in the talk", replies == 3 and last:find("--wrong '甲' --wrong '乙' --wrong '丙' --wrong '丁' --wrong '己' --reply '庚' --reply '庚\n甲\n辛' --reply '庚\n甲\n壬' ", 1, true), last)
shift = shift + 1; set("minutes", "10"); reply = "子"; commit("别处上屏"); arm("huanjigexinde"); shift = shift + 700; reply = "丑"; press("v")
check("the context stays put while a talk goes on", last:find("--history '别处上屏' --wrong", 1, true), last)
reply = "甲"; arm("huanjigexinde")
check("abandoned replacements leave nothing behind", texts() == "甲" and not last:find("--wrong", 1, true), texts())
shift = shift + 1; reply = "乙\n丙"; press("v"); commit("丙")
check("a committed replacement is remembered", on_disk('"丙"') and not on_disk('"甲"'), "cache")
calls = 0; arm("huanjigexinde"); check("and comes first next time", texts() == "丙" and calls == 0, texts())
commit("丙")

reply = "第一行\n第二行"; arm("sh:xieyigejiaoben"); shift = shift + 1; reply = "另一行\n又一行"; press("v")
check("prefixed results stay in one piece", texts() == "另一行\n又一行", texts())
reply = "甲"; arm("base:nihaoya"); shift = shift + 1; reply = "乙"; press("v")
check("base: encodes the replacements", texts() == llm._base64_encode("乙"), texts())

-- 真请求：假服务器平时只会重复说过不对的，温度提到 1 才给新的
local fake_popen = io.popen
io.popen = real_popen
set("active", "parrot"); arm("zongshichongfu"); check("parrot answers", texts() == "老样子", texts())
shift = shift + 1; press("v")
check("a reply that only repeats is asked again hotter", texts() == "新花样", texts())
-- 接着猜的请求是一段真正的多轮对话，test_regressions.py 里核对发出去的内容
set("active", "talk"); arm("yizhicaixiaqu"); for _ = 1, 5 do shift = shift + 1; press("v") end
check("every press continues the talk", texts() == "第5批", texts())
arm("jp:yizhicaixiaqu"); shift = shift + 1; press("v")
set("position", "system"); set("stamp", "position"); shift = shift + 3
arm("jp:lingyige"); shift = shift + 1; press("v"); set("position", "user_after"); shift = shift + 3
arm("yijieduan"); shift = shift + 1; press("v")
io.popen = fake_popen; set("active", "cli")
local claude = llm._build_body({}, { model = "m" }, "anthropic", "核心", "", llm._build_messages("问", { "答" }, true, ""), "wen", { count = 0 })
check("anthropic gets the same talk", #claude.messages == 3 and claude.messages[2].role == "assistant" and claude.messages[3].role == "user", #claude.messages)

-- Rime 自己拼的整句：只在用户说不对时查，另开的翻译器查完就得回收
local queried, opened = {}, setmetatable({}, { __mode = "k" })
function Set(list) return list end
function Segment(from, to) return { from, to } end
Component = { Translator = function() local rime = {
    query = function(_, code) queried[#queried + 1] = code
        return { iter = function() local done return function() if not done then done = true return { text = "每一项", _end = #code } end end end } end,
} opened[rime] = true return rime end }
reply = "甲"; arm("xiezaiemiyixiang"); check("not queried for a first answer", #queried == 0, #queried)
shift = shift + 1; reply = "乙"; press("v")
check("Rime is asked for the repaired pinyin", queried[1] == "xie'zai'mei'yi'xiang", queried[1])
check("its sentence is sent along", last:find("--rime '每一项' ", 1, true), last)
check("the extra translator is gone afterwards", next(opened) == nil, "still alive")
Component = nil

reply = "ERR: down"; arm("shibaizaishi"); shift = shift + 1; reply = "好了"; press("v")
check("again retries a failure at once", calls == 1 and texts() == "好了" and not last:find("--wrong", 1, true), last)
reply = "ERR: down"; arm("miyu:zaima"); shift = shift + 1; reply = "在"; press("v")
check("again retries a failed chat", calls == 1 and texts() == "在", texts())
shift = shift + 1
check("an answered chat is not repeated", press("v") == 2 and calls == 0, calls)
ctx.input = "l"; ctx.caret_pos = 1
check("v still types lv", press("v") == 2, "swallowed")

local long = { rounds = {} }
for i = 1, 50 do long[i] = string.rep("长", 100) .. i end
check("old answers are capped by size", #llm._split_rounds(long) == 4 and llm._split_rounds(long)[4] == long[50], #llm._split_rounds(long))
for i = 1, 50 do long[i] = "短" .. i end
check("and by number", #llm._split_rounds(long) == 30 and llm._split_rounds(long)[1] == "短21", #llm._split_rounds(long))

local cfg = { vocab = { terms = {}, maps = { { "yihuan", "异环" } } } }
check("vocab matches expanded flypy", llm._vocab_text(cfg, "yi huan"):find("异环", 1, true), "no match")
check("vocab still skips misses", llm._vocab_text(cfg, "ni hao") == "", "matched")

if #failures > 0 then io.stderr:write(table.concat(failures, "\n"), "\n"); os.exit(1) end
