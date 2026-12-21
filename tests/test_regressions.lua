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

local cfg = { vocab = { terms = {}, maps = { { "yihuan", "异环" } } } }
check("vocab matches expanded flypy", llm._vocab_text(cfg, "yi huan"):find("异环", 1, true), "no match")
check("vocab still skips misses", llm._vocab_text(cfg, "ni hao") == "", "matched")

if #failures > 0 then io.stderr:write(table.concat(failures, "\n"), "\n"); os.exit(1) end
